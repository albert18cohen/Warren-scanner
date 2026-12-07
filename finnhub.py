"""Finnhub (free key): company profile, 52-week high, and live quotes."""
from __future__ import annotations

from .http import Client, RateLimiter

BASE = "https://finnhub.io/api/v1"


def make_client(api_key: str, settings: dict) -> "Finnhub":
    lim = settings["limits"]
    client = Client("Finnhub", RateLimiter(lim["finnhub_calls_per_minute"], 60.0),
                    max_retries=lim["max_retries"], timeout=lim["timeout_seconds"])
    return Finnhub(client, api_key)


def symbol_for(ticker: str) -> str:
    """SEC writes share classes as BRK-B; Finnhub and Massive use BRK.B."""
    return ticker.replace("-", ".")


class Finnhub:
    def __init__(self, client: Client, api_key: str) -> None:
        self.client = client
        self.api_key = api_key

    def _get(self, path: str, **params):
        params["token"] = self.api_key
        return self.client.get_json(f"{BASE}{path}", params=params)

    def profile(self, ticker: str) -> dict:
        """Returns {} when Finnhub doesn't know the symbol.
        shareOutstanding is reported in MILLIONS of shares."""
        return self._get("/stock/profile2", symbol=symbol_for(ticker)) or {}

    def week52_high(self, ticker: str) -> float | None:
        data = self._get("/stock/metric", symbol=symbol_for(ticker), metric="all") or {}
        value = (data.get("metric") or {}).get("52WeekHigh")
        return float(value) if value else None

    def quote(self, ticker: str) -> dict | None:
        """{c: current, pc: previous close, dp: % change today, t: unix time}.
        Finnhub answers all zeros for symbols it doesn't cover; we return None then."""
        data = self._get("/quote", symbol=symbol_for(ticker)) or {}
        if not data.get("c") or not data.get("pc"):
            return None
        return data
