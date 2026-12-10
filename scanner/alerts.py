"""Writes ALERTS.md and data/alerts.json; hands flags to notify.py, which decides what gets emailed."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from . import describe, notify
from .flags import REASON_TEXT
from .log import Problems, get_logger
from .market_calendar import NY
from .storage import read_json, write_json

log = get_logger()

SOURCES = {
    "nightly": "Nightly whole-market check (Massive end-of-day prices)",
    "intraday": "Market-hours check (Finnhub quotes)",
    "filings": "New reports (SEC EDGAR, last 3 days)",
}


def _money(v) -> str:
    return "n/a" if v is None else f"${v:,.2f}"


def _pct(v) -> str:
    return "n/a" if v is None else f"{v:+.1%}"


def render_markdown(alerts: dict, berkshire_state: dict | None = None,
                    descriptions: dict | None = None) -> str:
    updated = alerts.get("updated_at", "never")
    lines = [
        "# Warren scanner alerts",
        "",
        f"Last updated: {updated}",
        "",
        "Research flags from a mechanical screen of the US market, not buy recommendations.",
        "Prices: nightly = closing price from Massive; market hours = live quote from Finnhub.",
        "\"Discount\" = how far the price is below the scanner's intrinsic value estimate.",
        "\"Email\" = how you hear about it: right away, in the daily watch email after the close, "
        "or in the Sunday digest. Each stock + reason is emailed once while it lasts.",
        "",
    ]
    all_flags = []
    for key in SOURCES:
        section = alerts.get(key) or {}
        for f in section.get("flags", []):
            all_flags.append((key, section.get("run_at", ""), f))
    if not all_flags:
        lines += ["## Current flags", "", "No current flags. Nothing on the quality list has dropped sharply "
                  "or reached its buy-below price.", ""]
    else:
        lines += ["## Current flags", "",
                  "| Ticker | Name | What it does | Price | Buy-below | Intrinsic value | Discount | Reason | Detail | Email | Source | Timestamp |",
                  "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        all_flags.sort(key=lambda t: -(t[2].get("discount_to_value") or -9))
        for key, run_at, f in all_flags:
            name = (f.get("name") or "").replace("|", "/")
            lines.append(
                f"| {f['ticker']} | {name} | {describe.cell((descriptions or {}).get(f['ticker']))} | {_money(f['price'])} | {_money(f.get('buy_below'))} | "
                f"{_money(f.get('intrinsic_value'))} | {_pct(f.get('discount_to_value'))} | "
                f"{REASON_TEXT[f['reason']]} | {f.get('detail', '')} | "
                f"{notify.TIER_TEXT.get(f.get('tier') or notify.tier(f), '')} | {key} | {f.get('timestamp', run_at)} |")
        lines.append("")
    lines += berkshire_lines(berkshire_state)
    lines += ["## Last runs", ""]
    for key, label in SOURCES.items():
        section = alerts.get(key) or {}
        if not section:
            lines.append(f"- {label}: has not run yet")
            continue
        extra = f", prices from {section['price_date']}" if section.get("price_date") else ""
        lines.append(f"- {label}: {section.get('run_at', '?')}{extra}, "
                     f"{section.get('checked', 0)} stocks checked, {len(section.get('flags', []))} flagged")
        for p in section.get("problems", []):
            lines.append(f"  - Problem: {p}")
    ql = alerts.get("quality_list") or {}
    if ql:
        lines += ["", f"Quality list: {ql.get('count', 0)} companies, graded {ql.get('generated_at', '?')}."]
    lines.append("")
    return "\n".join(lines)


def berkshire_lines(st: dict | None, limit: int = 25) -> list[str]:
    """Berkshire Hathaway's latest 13F changes, for ALERTS.md and the digest."""
    from . import berkshire
    if not st or not st.get("filing"):
        return []
    f = st["filing"]
    ch = st.get("changes") or []
    out = [f"## Berkshire Hathaway's latest 13F", "",
           f"Quarter ending {f.get('period') or '?'}, filed {f.get('filed', '?')} "
           f"({len(st.get('holdings') or {})} US stock holdings). Source: SEC EDGAR, Berkshire's 13F.", ""]
    if not ch:
        out += ["No changes of 5% or more from the quarter before.", ""]
        return out
    out += [f"- **{c['name'].title()}:** {berkshire.describe(c)}" for c in ch[:limit]]
    if len(ch) > limit:
        out.append(f"- and {len(ch) - limit} more (data/berkshire.json)")
    return out + [""]


def record_run(data_dir: Path, root: Path, source: str, flags: list[dict], *, checked: int,
               problems: Problems, now: datetime, settings: dict, price_date: str | None = None,
               extra_closed=frozenset()) -> list[dict]:
    """Save this run's flags as the current ones for `source`, rewrite ALERTS.md,
    and let notify.py email what's new. Returns this run's flags (each with its email tier)."""
    stamp = now.astimezone(NY).strftime("%Y-%m-%d %H:%M %Z")
    for f in flags:
        f.setdefault("timestamp", stamp)
        f["source"] = source

    alerts_path = data_dir / "alerts.json"
    alerts = read_json(alerts_path, {})
    alerts[source] = {"run_at": stamp, "price_date": price_date, "checked": checked,
                      "flags": flags, "problems": problems.items}
    alerts["updated_at"] = stamp
    quality = read_json(data_dir / "quality_list.json", {})
    alerts["quality_list"] = {"generated_at": quality.get("generated_at"), "count": quality.get("count", 0)}

    result = notify.process_run(data_dir, flags, now, settings, extra_closed)
    write_json(alerts_path, alerts)
    (root / "ALERTS.md").write_text(render_markdown(alerts, read_json(data_dir / "berkshire.json", {}),
                                                         describe.load(data_dir)),
                                    encoding="utf-8")
    log.info("%s: %d flags, %d emailed now, %d queued for the next watch email%s; %d stocks checked",
             source, len(flags), len(result["emailed"]), len(result["queued"]),
             " (first run: starting point)" if result["baseline"] else "", checked)
    return flags

