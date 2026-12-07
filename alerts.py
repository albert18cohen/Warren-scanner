"""Writes ALERTS.md and data/alerts.json, and opens issues for NEW flags only."""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

from . import github_issues
from .flags import REASON_TEXT
from .log import Problems, get_logger
from .market_calendar import NY
from .storage import read_json, write_json

log = get_logger()

SOURCES = {
    "nightly": "Nightly whole-market check (Massive end-of-day prices)",
    "intraday": "Market-hours check (Finnhub quotes)",
}


def _money(v) -> str:
    return "n/a" if v is None else f"${v:,.2f}"


def _pct(v) -> str:
    return "n/a" if v is None else f"{v:+.1%}"


def render_markdown(alerts: dict) -> str:
    updated = alerts.get("updated_at", "never")
    lines = [
        "# Warren scanner alerts",
        "",
        f"Last updated: {updated}",
        "",
        "Research flags from a mechanical screen of the US market, not buy recommendations.",
        "Prices: nightly = closing price from Massive; market hours = live quote from Finnhub.",
        "\"Discount\" = how far the price is below the scanner's intrinsic value estimate.",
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
                  "| Ticker | Name | Price | Buy-below | Intrinsic value | Discount | Reason | Detail | Source | Timestamp |",
                  "|---|---|---|---|---|---|---|---|---|---|"]
        all_flags.sort(key=lambda t: -(t[2].get("discount_to_value") or -9))
        for key, run_at, f in all_flags:
            name = (f.get("name") or "").replace("|", "/")
            lines.append(
                f"| {f['ticker']} | {name} | {_money(f['price'])} | {_money(f.get('buy_below'))} | "
                f"{_money(f.get('intrinsic_value'))} | {_pct(f.get('discount_to_value'))} | "
                f"{REASON_TEXT[f['reason']]} | {f.get('detail', '')} | {key} | {f.get('timestamp', run_at)} |")
        lines.append("")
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


def record_run(data_dir: Path, root: Path, source: str, flags: list[dict], *, checked: int,
               problems: Problems, now: datetime, settings: dict, price_date: str | None = None,
               ) -> list[dict]:
    """Save this run's flags as the current ones for `source`, rewrite ALERTS.md,
    and open issues for flags not already alerted today. Returns the new flags."""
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

    new = _new_flags(data_dir, flags, now, settings, source)
    write_json(alerts_path, alerts)
    (root / "ALERTS.md").write_text(render_markdown(alerts), encoding="utf-8")
    log.info("%s: %d flags (%d new), %d stocks checked", source, len(flags), len(new), checked)
    return new


def _new_flags(data_dir: Path, flags: list[dict], now: datetime, settings: dict, source: str) -> list[dict]:
    """Same ticker + same reason alerts at most once per New York calendar day."""
    hist_path = data_dir / "alert_history.json"
    history: dict = read_json(hist_path, {})
    today = now.astimezone(NY).date()
    cutoff = (today - timedelta(days=14)).isoformat()
    history = {d: v for d, v in history.items() if d >= cutoff}
    seen = set(history.get(today.isoformat(), []))

    a = settings["alerts"]
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER") if a["mention_owner"] else None
    new, opened = [], 0
    for f in flags:
        key = f"{f['ticker']}|{f['reason']}"
        if key in seen:
            continue
        new.append(f)
        if a["open_github_issues"]:
            if opened >= a["max_issues_per_run"]:
                log.warning("Issue limit (%d) reached; %s will be retried next run", a["max_issues_per_run"], key)
                continue
            ok = github_issues.open_issue(github_issues.issue_title(f),
                                          github_issues.issue_body(f, source, f["timestamp"], owner))
            opened += 1
            if not ok and os.environ.get("GITHUB_TOKEN"):
                continue   # on GitHub but failed: try again next run
        seen.add(key)
    history[today.isoformat()] = sorted(seen)
    write_json(hist_path, history)
    return new
