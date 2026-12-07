"""Insiders buying their own company's stock on the open market (SEC Form 4, code P).

Buffett pays attention when the people who know a business best put their own money
in, above all after the price has fallen. Grants, option exercises and sales are
ignored: only open-market purchases (transaction code "P") count.

The filings sweep reads EDGAR's latest Form 4 filings; for a quality-list company it
downloads the filing's XML and reads the purchases. Pure parsing is easy to test.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime

from .http import HttpError
from .log import Problems
from .market_calendar import NY

ARCHIVE_INDEX = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/index.json"
ARCHIVE_FILE = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{name}"


def _num(text) -> float:
    try:
        return float(text)
    except (TypeError, ValueError):
        return 0.0


def _yes(text) -> bool:
    return (text or "").strip().lower() in ("1", "true")


def parse_form4(xml_text: str) -> dict:
    """Who filed, their role, and every open-market purchase in the filing."""
    doc = ET.fromstring(xml_text)
    owners, roles = [], []
    for o in doc.iterfind("reportingOwner"):
        name = (o.findtext("reportingOwnerId/rptOwnerName") or "").strip()
        if name:
            owners.append(name)
        rel = o.find("reportingOwnerRelationship")
        if rel is not None:
            title = (rel.findtext("officerTitle") or "").strip()
            if _yes(rel.findtext("isOfficer")):
                roles.append(title or "officer")
            if _yes(rel.findtext("isDirector")):
                roles.append("director")
            if _yes(rel.findtext("isTenPercentOwner")):
                roles.append("10% owner")
    buys = []
    for t in doc.iterfind("nonDerivativeTable/nonDerivativeTransaction"):
        if (t.findtext("transactionCoding/transactionCode") or "").strip() != "P":
            continue
        if (t.findtext("transactionAmounts/transactionAcquiredDisposedCode/value") or "A").strip() != "A":
            continue
        shares = _num(t.findtext("transactionAmounts/transactionShares/value"))
        price = _num(t.findtext("transactionAmounts/transactionPricePerShare/value"))
        if shares <= 0:
            continue
        buys.append({"date": (t.findtext("transactionDate/value") or "")[:10],
                     "shares": shares, "price": price, "value": round(shares * price, 2)})
    return {"issuer_cik": int(_num(doc.findtext("issuer/issuerCik"))) or None,
            "ticker": (doc.findtext("issuer/issuerTradingSymbol") or "").strip(),
            "owners": owners, "roles": list(dict.fromkeys(roles)), "buys": buys}


def fetch_form4(client, cik: int, accession: str, problems: Problems) -> dict | None:
    """Download and parse one Form 4. None if it can't be read."""
    acc = accession.replace("-", "")
    try:
        idx = client.get_json(ARCHIVE_INDEX.format(cik=cik, acc=acc))
        names = [i.get("name", "") for i in (idx.get("directory") or {}).get("item", [])]
        xml_name = next((n for n in names if n.lower().endswith(".xml")), None)
        if not xml_name:
            problems.add(f"Form 4 {accession}: no XML document in the filing")
            return None
        return parse_form4(client.get_text(ARCHIVE_FILE.format(cik=cik, acc=acc, name=xml_name)))
    except (HttpError, ET.ParseError) as exc:
        problems.add(f"Form 4 {accession}: {exc}")
        return None


def summarize(form: dict) -> dict | None:
    """Totals across the filing's purchases, or None if it has none."""
    buys = form["buys"]
    if not buys:
        return None
    shares = sum(b["shares"] for b in buys)
    value = sum(b["value"] for b in buys)
    return {"shares": shares, "value": value, "avg_price": round(value / shares, 2) if shares else None,
            "first_date": min(b["date"] for b in buys), "last_date": max(b["date"] for b in buys)}


def flags_for(stock: dict, filing: dict, form: dict, s: dict, price: float | None,
              dropped: bool, now: datetime) -> list[dict]:
    """One flag per filing with purchases worth at least the minimum.

    'insider_buy_after_drop' when the stock is well below its 52-week high or already
    flagged for a drop or for being near/below buy-below; otherwise 'insider_buy'.
    Both go in the daily watch email: supporting evidence, never a reason on their own."""
    tot = summarize(form)
    if not tot or tot["value"] < s["min_purchase_value"]:
        return []
    ref = price if price is not None else tot["avg_price"]
    high = stock.get("week52_high")
    below_high = (1 - ref / high) if (ref and high) else None
    after_drop = dropped or (below_high is not None and below_high >= s["drop_from_high"])
    who = " and ".join(form["owners"][:2]) or "an insider"
    role = ", ".join(form["roles"][:2])
    dates = tot["first_date"] if tot["first_date"] == tot["last_date"] else f"{tot['first_date']} to {tot['last_date']}"
    detail = (f"{who}{f' ({role})' if role else ''} bought {tot['shares']:,.0f} shares on the open market "
              f"at about ${tot['avg_price']:,.2f}, ${tot['value']:,.0f} in all, on {dates}")
    if below_high is not None and below_high > 0:
        detail += f"; the stock is {below_high:.0%} below its 52-week high of ${high:,.2f}"
    bb = stock.get("buy_below")
    iv = stock.get("intrinsic_value")
    stamp = now.astimezone(NY).strftime("%Y-%m-%d %H:%M %Z")
    from .flags import _quality
    return [{"ticker": stock["ticker"], "name": stock.get("name", ""), "cik": stock.get("cik"),
             "price": round(ref, 2) if ref else None, "intrinsic_value": iv, "buy_below": bb,
             "vs_buy_below": round(ref / bb - 1, 4) if (ref and bb) else None,
             "discount_to_value": round(1 - ref / iv, 4) if (ref and iv) else None,
             "valuation_note": stock.get("valuation_note"),
             "latest_report": (stock.get("latest_report") or {}).get("summary"),
             "report_warnings": (stock.get("latest_report") or {}).get("warnings") or [],
             "quality": _quality(stock), "timestamp": stamp, "source": "filings",
             "reason": "insider_buy_after_drop" if after_drop else "insider_buy",
             "detail": detail, "key_suffix": filing["accession"], "filing_link": filing.get("link"),
             "insider": {**tot, "owners": form["owners"], "roles": form["roles"]}}]
