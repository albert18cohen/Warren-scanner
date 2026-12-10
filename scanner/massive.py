"""Massive (formerly Polygon.io), free key: every US stock's daily bar in one call."""
from __future__ import annotations

from datetime import date

from .http import Client, HttpError, RateLimiter

BASE = "https://api.massive.com"
GROUPED_PATH = "/v2/aggs/grouped/locale/us/market/stocks/{day}"
DETAILS_PATH = "/v3/reference/tickers/{ticker}"


def make_client(api_key: str, settings: dict) -> "Massive":
    lim = settings["limits"]
    client = Client("Massive", RateLimiter(lim["massive_calls_per_minute"], 60.0),
                    max_retries=lim["max_retries"], timeout=lim["timeout_seconds"])
    return Massive(client, api_key)


class NotAvailableYet(Exception):
    """The free plan only serves a day after about 8:15 PM New York time."""


class Massive:
    def __init__(self, client: Client, api_key: str) -> None:
        self.client = client
        self.api_key = api_key

    def grouped_closes(self, day: date) -> dict[str, float]:
        """{ticker: closing price} for every US stock on `day`.
        Empty dict for a day with no trading. Raises NotAvailableYet on HTTP 403."""
        url = BASE + GROUPED_PATH.format(day=day.isoformat())
        try:
            payload = self.client.get_json(url, params={"adjusted": "true", "apiKey": self.api_key})
        except HttpError as exc:
            if exc.status == 403:
                raise NotAvailableYet(str(exc)) from exc
            raise
        return parse_grouped(payload)

    def ticker_description(self, ticker: str) -> str | None:
        """The company profile's description (a paragraph), or None if Massive has none."""
        url = BASE + DETAILS_PATH.format(ticker=ticker.replace("-", "."))
        payload = self.client.get_json(url, params={"apiKey": self.api_key}) or {}
        text = ((payload.get("results") or {}).get("description") or "").strip()
        return text or None


def parse_grouped(payload: dict) -> dict[str, float]:
    out: dict[str, float] = {}
    for bar in payload.get("results") or []:
        try:
            out[str(bar["T"]).upper()] = float(bar["c"])
        except (KeyError, TypeError, ValueError):
            continue
    return out
