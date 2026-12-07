"""The Sunday digest: DIGEST.md plus ONE email with everything that didn't need an
email during the week. Written after the weekly grading."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from . import notify
from .flags import REASON_TEXT
from .market_calendar import NY
from .storage import read_json


def _money(v) -> str:
    return "n/a" if v is None else f"${v:,.2f}"


def build(data_dir: Path, quality: dict, previous: dict, now: datetime, settings: dict) -> tuple[str, str, str]:
    """Returns (markdown, email title, email body)."""
    local = now.astimezone(NY)
    stamp = local.strftime("%Y-%m-%d %H:%M %Z")
    stocks = {s["ticker"]: s for s in quality.get("stocks", [])}
    before = {s["ticker"]: s for s in previous.get("stocks", [])}
    joined = sorted(set(stocks) - set(before)) if before else []
    left = sorted(set(before) - set(stocks)) if before else []

    prices = read_json(data_dir / "prices.json", {})
    closes = prices.get("closes", {})
    rows = []
    for t, s in stocks.items():
        bb, c = s.get("buy_below"), closes.get(t)
        if bb and c:
            rows.append((c / bb - 1, t, s, c))
    rows.sort()
    at_or_below = [r for r in rows if r[0] <= 0]
    closest = [r for r in rows if r[0] > 0][: settings["alerts"]["digest_closest"]]

    st = notify.load_state(data_dir)
    active = sorted(st["active"].values(), key=lambda e: (e["tier"], e["flag"]["ticker"]))

    md = ["# Warren weekly digest", "", f"Written {stamp}, after the weekly grading.", "",
          "Research flags from a mechanical screen, not recommendations to buy.", "",
          "## Quality list", "",
          f"{quality.get('count', 0)} companies passed out of {quality.get('companies_graded', 0)} graded "
          f"(fiscal years {quality.get('fiscal_years', ['?', '?'])[0]}-{quality.get('fiscal_years', ['?', '?'])[-1]})."]
    if before:
        md.append(f"Joined this week ({len(joined)}): {', '.join(joined) if joined else 'none'}.")
        md.append(f"Left this week ({len(left)}): {', '.join(left) if left else 'none'}.")
    else:
        md.append("This is the first list, so there's nothing to compare with yet.")
    when = f"closing prices from {prices.get('date')}" if prices.get("date") else "no closing prices yet"
    md += ["", f"## At or below buy-below ({when})", ""]
    if at_or_below:
        md += ["| Ticker | Name | Close | Buy-below | vs buy-below |", "|---|---|---|---|---|"]
        md += [f"| {t} | {(s.get('name') or '').replace('|', '/')} | {_money(c)} | {_money(s['buy_below'])} | {g:+.1%} |"
               for g, t, s, c in at_or_below]
    else:
        md.append("None.")
    md += ["", "## Closest to buy-below", ""]
    if closest:
        md += ["| Ticker | Name | Close | Buy-below | Above buy-below by |", "|---|---|---|---|---|"]
        md += [f"| {t} | {(s.get('name') or '').replace('|', '/')} | {_money(c)} | {_money(s['buy_below'])} | {g:.1%} |"
               for g, t, s, c in closest]
    else:
        md.append("No prices yet.")
    md += ["", "## Everything currently flagged", ""]
    if active:
        md += ["| Ticker | Why | Email | First seen | Last seen |", "|---|---|---|---|---|"]
        for e in active:
            f = e["flag"]
            md.append(f"| {f['ticker']} | {REASON_TEXT.get(f['reason'], f['reason'])}: {f.get('detail', '')} | "
                      f"{notify.TIER_TEXT.get(e['tier'], 'Emailed right away')} | {e['first_seen']} | {e['last_seen']} |")
    else:
        md.append("Nothing.")
    from .alerts import berkshire_lines
    bl = berkshire_lines(read_json(data_dir / "berkshire.json", {}))
    if bl:
        md += [""] + bl[:-1]
    problems = quality.get("problems") or []
    md += ["", "## Scanner health", "",
           f"Weekly grading reported {len(problems)} problems." if problems else "No problems reported."]
    md.append("")
    text = "\n".join(md)

    title = (f"Warren weekly digest, {local.strftime('%b %-d')}: {quality.get('count', 0)} quality companies, "
             f"{len(at_or_below)} at or below buy-below")
    owner = notify._owner(settings)
    body = text.split("\n", 2)[2] + ("\n\n@" + owner if owner else "")
    return text, title, body


def write_and_send(root: Path, data_dir: Path, quality: dict, previous: dict, now: datetime,
                   settings: dict) -> bool | None:
    md, title, body = build(data_dir, quality, previous, now, settings)
    (root / "DIGEST.md").write_text(md, encoding="utf-8")
    # Only the Sunday-night run emails it; a weekly run started by hand on another day
    # just refreshes DIGEST.md.
    if not settings["alerts"]["weekly_digest"] or now.astimezone(NY).weekday() != 6:
        return None
    return notify._send(title, body, settings)
