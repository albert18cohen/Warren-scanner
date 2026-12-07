"""What Berkshire Hathaway bought and sold, from its quarterly 13F filings.

Berkshire (SEC CIK 1067983) lists its US stock holdings about 45 days after each
quarter ends (mid February, May, August and November). The scanner compares each new
13F with the one before and records new positions, additions, reductions and exits.
A 13F-HR/A amendment often reveals a position Berkshire was allowed to keep secret for
a while; those count as newly disclosed.

Matching a holding to a quality-list stock uses the company name (13Fs give names and
CUSIP codes, not tickers), so an unusual name can be missed. Pure parsing is easy to test.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from .http import HttpError
from .insiders import ARCHIVE_FILE, ARCHIVE_INDEX
from .log import Problems
from .sec import SUBMISSIONS_URL

BERKSHIRE_CIK = 1067983
SUFFIXES = {"INC", "CORP", "CORPORATION", "CO", "COMPANY", "LTD", "PLC", "HLDGS", "HOLDINGS",
            "GROUP", "THE", "NEW", "DEL", "COM", "CL", "CLASS", "A", "B", "C", "NV", "SA", "AG",
            "LP", "LLC", "INCORPORATED", "LIMITED", "INTL", "INTERNATIONAL", "HLDG", "HOLDING"}


def norm_name(name: str) -> str:
    words = re.sub(r"[^A-Z0-9 ]", " ", (name or "").upper().replace("&", " AND ")).split()
    while words and words[-1] in SUFFIXES:
        words.pop()
    while words and words[0] == "THE":
        words.pop(0)
    return " ".join(words)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_infotable(xml_text: str) -> dict[str, dict]:
    """Holdings by CUSIP: {cusip: {name, shares, value}} (rows for the same stock held
    by different Berkshire managers are added together; options are skipped)."""
    root = ET.fromstring(xml_text)
    out: dict[str, dict] = {}
    for row in root.iter():
        if _local(row.tag) != "infoTable":
            continue
        vals = {}
        for el in row.iter():
            t = _local(el.tag)
            if t in ("nameOfIssuer", "cusip", "value", "sshPrnamt", "sshPrnamtType", "putCall"):
                vals[t] = (el.text or "").strip()
        if vals.get("putCall") or vals.get("sshPrnamtType", "SH") != "SH" or not vals.get("cusip"):
            continue
        h = out.setdefault(vals["cusip"], {"name": vals.get("nameOfIssuer", ""), "shares": 0.0, "value": 0.0})
        h["shares"] += float(vals.get("sshPrnamt") or 0)
        h["value"] += float(vals.get("value") or 0)
    return out


def latest_13f_filings(client, problems: Problems, count: int = 2) -> list[dict]:
    """Berkshire's most recent 13F-HR / 13F-HR/A filings, newest first."""
    try:
        sub = client.get_json(SUBMISSIONS_URL.format(cik=BERKSHIRE_CIK))
    except HttpError as exc:
        problems.add(f"Berkshire's SEC filing list: {exc}")
        return []
    r = (sub.get("filings") or {}).get("recent") or {}
    out = []
    forms, accs, dates = r.get("form", []), r.get("accessionNumber", []), r.get("filingDate", [])
    periods = r.get("reportDate") or []
    for i, form in enumerate(forms):
        if form in ("13F-HR", "13F-HR/A"):
            out.append({"form": form, "accession": accs[i], "filed": dates[i],
                        "period": periods[i] if i < len(periods) else ""})
            if sum(1 for f in out if f["form"] == "13F-HR") >= count:
                break
    return out


def fetch_holdings(client, accession: str, problems: Problems) -> dict[str, dict] | None:
    acc = accession.replace("-", "")
    try:
        idx = client.get_json(ARCHIVE_INDEX.format(cik=BERKSHIRE_CIK, acc=acc))
        names = [i.get("name", "") for i in (idx.get("directory") or {}).get("item", [])]
        xmls = [n for n in names if n.lower().endswith(".xml") and n.lower() != "primary_doc.xml"]
        if not xmls:
            problems.add(f"Berkshire 13F {accession}: no holdings table found")
            return None
        return parse_infotable(client.get_text(ARCHIVE_FILE.format(cik=BERKSHIRE_CIK, acc=acc, name=xmls[0])))
    except (HttpError, ET.ParseError) as exc:
        problems.add(f"Berkshire 13F {accession}: {exc}")
        return None


def compare(old: dict[str, dict], new: dict[str, dict], min_change: float = 0.05) -> list[dict]:
    """Changes from one full 13F to the next: new, added, reduced, sold (all of it)."""
    out = []
    for cusip, h in new.items():
        o = old.get(cusip)
        if not o:
            out.append({"cusip": cusip, "name": h["name"], "change": "new", "shares": h["shares"],
                        "old_shares": 0, "pct": None})
        elif o["shares"] and abs(h["shares"] / o["shares"] - 1) >= min_change:
            pct = h["shares"] / o["shares"] - 1
            out.append({"cusip": cusip, "name": h["name"], "change": "added" if pct > 0 else "reduced",
                        "shares": h["shares"], "old_shares": o["shares"], "pct": round(pct, 4)})
    for cusip, o in old.items():
        if cusip not in new:
            out.append({"cusip": cusip, "name": o["name"], "change": "sold", "shares": 0,
                        "old_shares": o["shares"], "pct": -1.0})
    order = {"new": 0, "added": 1, "reduced": 2, "sold": 3}
    return sorted(out, key=lambda c: (order[c["change"]], c["name"]))


def describe(c: dict) -> str:
    if c["change"] == "new":
        return f"new position: {c['shares']:,.0f} shares"
    if c["change"] == "disclosed":
        return f"newly disclosed position (kept confidential until now): {c['shares']:,.0f} shares"
    if c["change"] == "sold":
        return f"sold the whole position ({c['old_shares']:,.0f} shares)"
    return (f"{c['change']} its position by {abs(c['pct']):.0%}, "
            f"from {c['old_shares']:,.0f} to {c['shares']:,.0f} shares")


def match_quality(changes: list[dict], stocks: list[dict]) -> dict[str, dict]:
    """{ticker: change} for changes whose company name matches a quality-list stock."""
    by_name = {}
    for s in stocks:
        n = norm_name(s.get("name", ""))
        if n:
            by_name.setdefault(n, s)
    out = {}
    for c in changes:
        s = by_name.get(norm_name(c["name"]))
        if s:
            out[s["ticker"]] = c
    return out
