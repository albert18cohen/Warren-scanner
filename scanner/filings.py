"""Reads new SEC reports from quality-list companies the moment they're filed.

Every few minutes it reads EDGAR's "latest filings" feed (one request per form type)
for 10-Q, 10-K, 8-K and Form 4 filings. For a quality-list company:
  - 8-K with Item 2.02 (an earnings press release): noted right away. Press releases
    aren't in SEC's structured data, so the numbers arrive with the 10-Q/10-K.
  - 10-Q / 10-K: downloads the company's structured data, compares this year to date
    with a year earlier, regrades it and recomputes its value and buy-below price.
  - Form 4: open-market purchases by insiders (see insiders.py).
It also checks Berkshire Hathaway's 13F filings about once an hour (see berkshire.py).
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime

from . import financials, grading, quarterly, valuation
from .http import HttpError
from .log import Problems, get_logger
from .market_calendar import NY
from .sec import SUBMISSIONS_URL

log = get_logger()

FEED_URL = "https://www.sec.gov/cgi-bin/browse-edgar"
ATOM = "{http://www.w3.org/2005/Atom}"
FORMS = ("10-Q", "10-K", "8-K", "4")


def feed_params(form: str, start: int = 0) -> dict:
    return {"action": "getcurrent", "type": form, "company": "", "dateb": "", "owner": "include",
            "start": str(start), "count": "100", "output": "atom"}


def parse_feed(xml_text: str) -> list[dict]:
    root = ET.fromstring(xml_text)
    out = []
    for entry in root.iter(f"{ATOM}entry"):
        title = entry.findtext(f"{ATOM}title") or ""
        cat = entry.find(f"{ATOM}category")
        form = cat.get("term") if cat is not None else title.split(" - ")[0].strip()
        m = re.search(r"\((\d{10})\)", title)
        acc = re.search(r"accession-number=([\d-]+)", entry.findtext(f"{ATOM}id") or "")
        link = entry.find(f"{ATOM}link")
        if not m or not acc:
            continue
        out.append({"form": form, "cik": int(m.group(1)), "accession": acc.group(1),
                    "updated": entry.findtext(f"{ATOM}updated") or "",
                    "title": title, "link": link.get("href") if link is not None else ""})
    return out


def fetch_new(client, seen: set[str], problems: Problems, max_pages: int = 5,
              forms: tuple[str, ...] = FORMS) -> list[dict]:
    """New filings (not in `seen`) of the watched form types, newest first.
    For Form 4 (insider trades) only the company's own entry is kept (each Form 4 is
    listed twice: once for the company, once for the insider)."""
    out = []
    for form in forms:
        pages = max_pages * 2 if form == "4" else max_pages
        for page in range(pages):
            try:
                text = client.get_text(FEED_URL, feed_params(form, page * 100))
            except HttpError as exc:
                problems.add(f"SEC latest-filings feed ({form}): {exc}")
                break
            raw = parse_feed(text)
            entries = [e for e in raw if e["form"] in (form, form + "/A")
                       and (form != "4" or "(Issuer)" in e["title"])]
            fresh = [e for e in entries if e["accession"] not in seen]
            out += fresh
            # The feed can mix in other form types that start the same way; page on
            # until a page is short or reaches filings we've already seen.
            if len(raw) < 100 or len(fresh) < len(entries):
                break
    return out


def earnings_items(client, cik: int, accession: str, problems: Problems) -> str | None:
    """The 8-K's item numbers (like '2.02,9.01'), from the company's submissions file."""
    try:
        sub = client.get_json(SUBMISSIONS_URL.format(cik=cik))
    except HttpError as exc:
        problems.add(f"SEC submissions for CIK {cik}: {exc}")
        return None
    recent = (sub.get("filings") or {}).get("recent") or {}
    for acc, items in zip(recent.get("accessionNumber") or [], recent.get("items") or []):
        if acc == accession:
            return items or ""
    return None


def reassess(stock: dict, facts: dict, settings: dict, years: list[int]) -> dict:
    """Regrade and revalue one company from its newest structured data."""
    q, v = settings["quality"], settings["valuation"]
    hist = quarterly.annual_history(facts, years)
    # Banks, insurers and brokers are regraded on their own rules, as in the nightly grading.
    financial = str((stock.get("metrics") or {}).get("rules", "")).startswith("financial")
    if financial:
        g = financials.grade_financial(hist, years, stock.get("financial_kind") or "bank", q,
                                       settings.get("financials", {}))
    else:
        g = grading.grade_company(hist, years, q)
    report = quarterly.latest_report(facts)
    res = {"report": report, "passed": g.passed, "failures": g.failures,
           "warnings": quarterly.deterioration(report, settings["quarterly"]),
           "intrinsic_value": None, "buy_below": None}
    if g.passed and stock.get("buy_below") and stock.get("shares_outstanding"):
        fcf = {int(y): x for y, x in g.metrics["fcf_by_year"].items()}
        ni = {int(y): x for y, x in g.metrics["net_income_by_year"].items()}
        if financial:
            val = financials.value_financial(ni, stock["shares_outstanding"], v, settings["financials"],
                                             q["growth_compare_years"])
        else:
            val = valuation.value_company(fcf, ni, stock["shares_outstanding"], v, q["growth_compare_years"])
        if val:
            res["intrinsic_value"], res["buy_below"] = val.intrinsic_value_per_share, val.buy_below
    return res


def report_flags(stock: dict, filing: dict, res: dict | None, settings: dict, now: datetime) -> list[dict]:
    """Turn one new filing into flags: 'new_report' (watch) and, when the grade or the
    buy-below price changes meaningfully, 'filing_change' (act now)."""
    stamp = now.astimezone(NY).strftime("%Y-%m-%d %H:%M %Z")
    base = {"ticker": stock["ticker"], "name": stock.get("name", ""), "cik": stock.get("cik"),
            "price": None, "intrinsic_value": stock.get("intrinsic_value"), "buy_below": stock.get("buy_below"),
            "vs_buy_below": None, "timestamp": stamp, "source": "filings",
            "key_suffix": filing["accession"], "filing_link": filing.get("link"),
            "valuation_note": stock.get("valuation_note")}
    if filing["form"].startswith("8-K"):
        return [{**base, "reason": "new_report",
                 "detail": f"earnings press release (8-K) filed {filing['updated'][:16].replace('T', ' ')}; "
                           "full numbers come with the 10-Q/10-K"}]
    if res is None:
        return [{**base, "reason": "new_report", "detail": f"{filing['form']} filed; couldn't read its numbers yet"}]
    detail = quarterly.summary(res["report"]) or f"{filing['form']} filed"
    if res["warnings"]:
        detail += ". Worse than a year ago: " + "; ".join(res["warnings"])
    out = [{**base, "reason": "new_report", "detail": detail, "quarterly": res["report"]}]
    change = []
    if not res["passed"]:
        change.append("no longer passes the quality tests (" + "; ".join(res["failures"][:2]) + ")")
    old, new = stock.get("buy_below"), res["buy_below"]
    if old and new and abs(new / old - 1) >= settings["quarterly"]["buy_below_change_alert"]:
        change.append(f"buy-below price moved from ${old:,.2f} to ${new:,.2f} ({new / old - 1:+.0%})")
    if change:
        out.append({**base, "reason": "filing_change", "detail": "; ".join(change) + ". " + detail,
                    "new_buy_below": new, "new_intrinsic_value": res["intrinsic_value"]})
    return out
