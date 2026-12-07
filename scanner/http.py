"""Polite HTTP: a rate limiter per service plus retries with back-off."""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

import requests

from .log import get_logger, redact

log = get_logger()


class RateLimiter:
    """Spaces calls evenly so we never exceed `max_calls` per `period` seconds."""

    def __init__(self, max_calls: float, period: float,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        if max_calls <= 0:
            raise ValueError("max_calls must be positive")
        self.interval = period / max_calls
        self._clock = clock
        self._sleep = sleep
        self._next_allowed = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = self._clock()
            if now < self._next_allowed:
                self._sleep(self._next_allowed - now)
                now = self._next_allowed
            self._next_allowed = now + self.interval


class HttpError(Exception):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(redact(message))
        self.status = status


# Status codes that mean "try again later".
RETRY_STATUSES = {429, 500, 502, 503, 504}


class Client:
    def __init__(self, name: str, limiter: RateLimiter, *, headers: dict | None = None,
                 max_retries: int = 4, timeout: float = 60,
                 session: requests.Session | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.name = name
        self.limiter = limiter
        self.session = session or requests.Session()
        if headers:
            self.session.headers.update(headers)
        self.max_retries = max_retries
        self.timeout = timeout
        self._sleep = sleep

    def get_json(self, url: str, params: dict | None = None,
                 no_retry_statuses: tuple[int, ...] = (400, 401, 403, 404)) -> Any:
        """GET a URL and return parsed JSON. Raises HttpError after all retries fail."""
        return self._get(url, params, no_retry_statuses, as_json=True)

    def get_text(self, url: str, params: dict | None = None,
                 no_retry_statuses: tuple[int, ...] = (400, 401, 403, 404)) -> str:
        """GET a URL and return its text (for feeds that aren't JSON)."""
        return self._get(url, params, no_retry_statuses, as_json=False)

    def _get(self, url, params, no_retry_statuses, as_json: bool):
        last_error = "unknown error"
        status = None
        for attempt in range(self.max_retries + 1):
            self.limiter.wait()
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout)
                status = resp.status_code
                if status == 200:
                    return resp.json() if as_json else resp.text
                last_error = f"HTTP {status}"
                if status in no_retry_statuses or status not in RETRY_STATUSES:
                    break
                wait = _retry_after(resp) or min(60.0, 2.0 * (2 ** attempt))
            except (requests.ConnectionError, requests.Timeout, ValueError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                status = None
                wait = min(60.0, 2.0 * (2 ** attempt))
            if attempt < self.max_retries:
                log.info("%s: %s, retrying in %.0fs (attempt %d of %d)",
                         self.name, redact(last_error), wait, attempt + 1, self.max_retries)
                self._sleep(wait)
        raise HttpError(f"{self.name} request to {url} failed: {last_error}", status)


def _retry_after(resp: requests.Response) -> float | None:
    value = resp.headers.get("Retry-After")
    try:
        return min(120.0, float(value)) if value else None
    except ValueError:
        return None
