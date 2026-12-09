"""Quarterly results from one company's SEC "companyfacts" file.

Each 10-Q holds the year-to-date numbers for this year AND the same period last year,
so we can tell whether the business is doing better or worse than a year ago, and
build trailing-12-month (TTM) figures: last full fiscal year + this year-to-date -
last year's year-to-date. (There's no separate Q4 report: Q4 is inside the 10-K.)

The same file also rebuilds the 10-year yearly history, so a company can be regraded
and revalued the moment a new report lands. Pure parsing, easy to test.
"""
from __future__ import annotations

from datetime import date

from .sec import CONCEPTS, period_codes, source

COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
REPORT_FORMS = {"10-Q", "10-K", "10-Q/A", "10-K/A"}


def _d(s: str) -> date:
    return date.fromisoformat(s)


def _entries(facts: dict, tag: str, taxonomy: str = "us-gaap", unit: str = "USD") -> list[dict]:
    units = ((facts.get("facts") or {}).get(taxonomy) or {}).get(tag, {}).get("units", {})
    return units.get(unit, [])


def annual_history(facts: dict, years: list[int]) -> dict[int, dict[str, float]]:
    """{year: {metric: value}} using the same calendar-year 'frames' and tag order as the
    weekly whole-market download, so a regrade matches the weekly grade."""
    out: dict[int, dict[str, float]] = {}
    for metric, (tags, kind) in CONCEPTS.items():
        taxonomy, unit = source(metric)
        for tag in tags:
            by_frame = {e["frame"]: e["val"] for e in _entries(facts, tag, taxonomy, unit) if e.get("frame")}
            for y in years:
                for frame in period_codes(y, kind):
                    if frame in by_frame and metric not in out.get(y, {}):
                        out.setdefault(y, {})[metric] = float(by_frame[frame])
    return out


def _year_earlier(d: date) -> date:
    return d.replace(year=d.year - 1, day=min(d.day, 28) if d.month == 2 else d.day)


def _duration_days(e: dict) -> int:
    return (_d(e["end"]) - _d(e["start"])).days if e.get("start") else 0


def _pick_tag(facts: dict, metric: str) -> list[dict]:
    """Entries of the first tag (best first) that has 10-Q/10-K data, newest period wins."""
    tags, _ = CONCEPTS[metric]
    best, best_end = [], ""
    for tag in tags:
        es = [e for e in _entries(facts, tag) if e.get("form") in REPORT_FORMS and e.get("start")]
        if es:
            end = max(e["end"] for e in es)
            if end > best_end:
                best, best_end = es, end
    return best


def latest_report(facts: dict) -> dict | None:
    """The latest 10-Q or 10-K's year-to-date figures vs the same period a year earlier."""
    ni = _pick_tag(facts, "net_income")
    if not ni:
        return None
    latest_end = max(e["end"] for e in ni)
    at_end = [e for e in ni if e["end"] == latest_end]
    # Newest filing for that period (an amendment replaces the original).
    filed = max(e.get("filed", "") for e in at_end)
    cur = max((e for e in at_end if e.get("filed", "") == filed), key=_duration_days)
    accn, form, fy, fp = cur.get("accn"), cur.get("form"), cur.get("fy"), cur.get("fp")
    days = _duration_days(cur)
    out = {"form": form, "fiscal_year": fy, "fiscal_period": fp, "period_end": latest_end,
           "filed": filed, "accession": accn, "ytd_days": days, "metrics": {}}

    for metric in ("net_income", "revenue", "operating_cash_flow"):
        es = ni if metric == "net_income" else _pick_tag(facts, metric)
        cur_m = [e for e in es if e["end"] == latest_end and abs(_duration_days(e) - days) <= 10]
        if not cur_m:
            continue
        c = max(cur_m, key=lambda e: e.get("filed", ""))
        prior_end = _year_earlier(_d(latest_end))
        prior = [e for e in es if abs((_d(e["end"]) - prior_end).days) <= 10
                 and abs(_duration_days(e) - days) <= 10]
        p = max(prior, key=lambda e: e.get("filed", "")) if prior else None
        m = {"ytd": c["val"], "ytd_prior": p["val"] if p else None, "change": None, "ttm": None}
        if p and p["val"] and p["val"] > 0:
            m["change"] = round(c["val"] / p["val"] - 1, 4)
        elif p and p["val"] is not None and p["val"] <= 0 < c["val"]:
            m["change"] = None     # from a loss to a profit: a ratio means nothing
        # TTM: the latest full fiscal year that ended before this period + YTD - prior YTD.
        if days >= 350:
            m["ttm"] = c["val"]
        elif p:
            fys = [e for e in es if 350 <= _duration_days(e) <= 380 and e["end"] < latest_end
                   and _d(e["end"]) >= prior_end]
            if fys:
                fy_e = max(fys, key=lambda e: (e["end"], e.get("filed", "")))
                m["ttm"] = fy_e["val"] + c["val"] - p["val"]
        out["metrics"][metric] = m
    return out


def deterioration(report: dict | None, q: dict) -> list[str]:
    """Plain-English warnings when this year-to-date is clearly worse than last year's."""
    if not report:
        return []
    out = []
    period = "full year" if report["ytd_days"] >= 350 else f"{round(report['ytd_days'] / 91)} quarter(s) so far"
    ni = report["metrics"].get("net_income") or {}
    rev = report["metrics"].get("revenue") or {}
    if ni.get("ytd") is not None and ni.get("ytd_prior") is not None:
        if ni["ytd_prior"] > 0 and ni["ytd"] <= 0:
            out.append(f"net income turned to a loss ({period})")
        elif ni.get("change") is not None and ni["change"] <= -q["net_income_drop"]:
            out.append(f"net income down {abs(ni['change']):.0%} vs a year earlier ({period})")
    if rev.get("change") is not None and rev["change"] <= -q["revenue_drop"]:
        out.append(f"revenue down {abs(rev['change']):.0%} vs a year earlier ({period})")
    return out


def summary(report: dict | None) -> str:
    if not report:
        return ""
    bits = []
    for metric, label in (("revenue", "revenue"), ("net_income", "net income")):
        m = report["metrics"].get(metric) or {}
        if m.get("change") is not None:
            bits.append(f"{label} {m['change']:+.0%}")
    period = "full year" if report["ytd_days"] >= 350 else "year to date"
    head = f"{report['form']} for the period ending {report['period_end']} (filed {report['filed']})"
    return head + (f": {period} {', '.join(bits)} vs a year earlier" if bits else "")
