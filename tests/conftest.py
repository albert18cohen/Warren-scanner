import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
SAMPLE = Path(__file__).parent / "sample_data"

from scanner.config import load_settings  # noqa: E402
from scanner.http import HttpError  # noqa: E402


def test_settings():
    """The real settings, with the health minimums scaled down to the tiny sample data."""
    s = load_settings(ROOT / "settings.toml")
    s["health"].update(min_companies_per_year=1, min_massive_tickers=1)
    return s


@pytest.fixture
def settings():
    return test_settings()


def load_sample(name):
    return json.loads((SAMPLE / name).read_text())


class FakeSecClient:
    """Answers like data.sec.gov, from tests/sample_data. Unknown frames -> 404."""

    def __init__(self, fail_tags=(), submissions=None, companyfacts=None, feeds=None, archives=None):
        self.submissions = submissions or {}
        self.archives = archives or {}     # full URL -> dict (JSON) or str (text)
        self.companyfacts = companyfacts or {}
        self.feeds = feeds or {}          # form type -> atom text
        self.frames = load_sample("sec_frames.json")
        self.tickers = load_sample("company_tickers.json")
        self.fail_tags = set(fail_tags)
        self.calls = []

    def get_json(self, url, params=None):
        self.calls.append(url)
        if "/Archives/" in url:
            if url in self.archives:
                return self.archives[url]
            raise HttpError("not found: HTTP 404", 404)
        if url.endswith("company_tickers.json"):
            return self.tickers
        if "/companyfacts/" in url:
            cik = int(url.rsplit("CIK", 1)[1].removesuffix(".json"))
            if cik in self.companyfacts:
                return self.companyfacts[cik]
            raise HttpError("not found: HTTP 404", 404)
        if "/submissions/" in url:
            cik = int(url.rsplit("CIK", 1)[1].removesuffix(".json"))
            if cik in self.submissions:
                return self.submissions[cik]
            raise HttpError("not found: HTTP 404", 404)
        parts = url.split("/")
        tag, period = parts[-3], parts[-1].removesuffix(".json")
        if tag in self.fail_tags:
            raise HttpError(f"SEC {tag} failed: HTTP 503", 503)
        key = f"{tag}/{period}"
        if key in self.frames:
            return self.frames[key]
        raise HttpError("not found: HTTP 404", 404)


    def get_text(self, url, params=None):
        self.calls.append(url)
        if "/Archives/" in url:
            if url in self.archives:
                return self.archives[url]
            raise HttpError("not found: HTTP 404", 404)
        if params and params.get("start", "0") != "0":
            return EMPTY_FEED
        return self.feeds.get(params["type"], EMPTY_FEED)


EMPTY_FEED = '<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"></feed>'


def atom_feed(entries):
    """entries: (form, cik, accession, company[, role])"""
    entries = [e if len(e) == 5 else (*e, "Filer") for e in entries]
    body = "".join(
        f'<entry><title>{form} - {name} ({cik:010d}) ({role})</title>'
        f'<link rel="alternate" type="text/html" href="https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace("-", "")}/{acc}-index.htm"/>'
        f'<summary type="html">Filed: 2026-12-07 AccNo: {acc}</summary>'
        f'<updated>2026-12-07T16:05:12-05:00</updated>'
        f'<category scheme="https://www.sec.gov/" label="form type" term="{form}"/>'
        f'<id>urn:tag:sec.gov,2008:accession-number={acc}</id></entry>'
        for form, cik, acc, name, role in entries)
    return f'<?xml version="1.0" encoding="ISO-8859-1" ?><feed xmlns="http://www.w3.org/2005/Atom"><title>Latest Filings</title>{body}</feed>'


class FakeFinnhub:
    def __init__(self, quote_overrides=None, fail=()):
        data = load_sample("finnhub.json")
        self.profiles, self.metrics, self.quotes = data["profile2"], data["metric"], dict(data["quote"])
        self.quotes.update(quote_overrides or {})
        self.fail = set(fail)

    def profile(self, t):
        if t in self.fail:
            raise HttpError("Finnhub: HTTP 500", 500)
        return self.profiles.get(t, {})

    def week52_high(self, t):
        return (self.metrics.get(t) or {}).get("metric", {}).get("52WeekHigh")

    def quote(self, t):
        if t in self.fail:
            raise HttpError("Finnhub: HTTP 500", 500)
        return self.quotes.get(t)


class FakeMassive:
    def __init__(self, not_ready=()):
        from scanner.massive import parse_grouped
        self.days = {d: parse_grouped(p) for d, p in load_sample("massive_grouped.json").items()}
        self.not_ready = set(not_ready)
        self.requested = []

    def grouped_closes(self, day):
        from scanner.massive import NotAvailableYet
        self.requested.append(day.isoformat())
        if day.isoformat() in self.not_ready:
            raise NotAvailableYet("HTTP 403")
        return self.days.get(day.isoformat(), {})
