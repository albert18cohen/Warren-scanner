"""The Sunday digest: DIGEST.md plus ONE email with everything that didn't need an
email during the week. Written after Sunday night's grading (the list is regraded every
night; the digest compares it with the list in last Sunday's digest)."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from . import describe, notify
from .flags import REASON_TEXT
from .market_calendar import NY
from .storage import read_json, write_json

STATE = "digest_state.json"


def _money(v) -> str:
    return "n/a" if v is None else f"${v:,.2f}"


def build(data_dir: Path, quality: dict, previous: dict, now: datetime, settings: dict) -> tuple[str, str, str]:
    """Returns (markdown, email title, email body)."""
    local = now.astimezone(NY)
    stamp = local.strftime("%Y-%m-%d %H:%M %Z")
    stocks = {s["ticker"]: s for s in quality.get("stocks", [])}
    what = describe.load(data_dir)       # one plain sentence on what each business does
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

    md = ["# Warren weekly digest", "", f"Written {stamp}, after Sunday night's grading.", "",
          "Research flags from a mechanical screen, not recommendations to buy.", "",
          "## Quality list", "",
          f"{quality.get('count', 0)} companies passed out of {quality.get('companies_graded', 0)} graded "
          f"(fiscal years {quality.get('fiscal_years', ['?', '?'])[0]}-{quality.get('fiscal_years', ['?', '?'])[-1]})."]
    if before:
        for label, group in (("Joined", joined), ("Left", left)):
            md.append(f"{label} this week ({len(group)}): {', '.join(group) if group else 'none'}.")
            if group:
                md += [""] + [f"- **{t}**" + (f", {stocks.get(t, {}).get('name')}" if stocks.get(t, {}).get("name") else "")
                              + (f": {what[t]}" if what.get(t) else "") for t in group] + [""]
    else:
        md.append("This is the first list, so there's nothing to compare with yet.")
    when = f"closing prices from {prices.get('date')}" if prices.get("date") else "no closing prices yet"
    md += ["", f"## At or below buy-below ({when})", ""]
    if at_or_below:
        md += ["| Ticker | Name | What it does | Close | Buy-below | vs buy-below |", "|---|---|---|---|---|---|"]
        md += [f"| {t} | {(s.get('name') or '').replace('|', '/')} | {describe.cell(what.get(t))} | {_money(c)} | {_money(s['buy_below'])} | {g:+.1%} |"
               for g, t, s, c in at_or_below]
    else:
        md.append("None.")
    md += ["", "## Closest to buy-below", ""]
    if closest:
        md += ["| Ticker | Name | What it does | Close | Buy-below | Above buy-below by |", "|---|---|---|---|---|---|"]
        md += [f"| {t} | {(s.get('name') or '').replace('|', '/')} | {describe.cell(what.get(t))} | {_money(c)} | {_money(s['buy_below'])} | {g:.1%} |"
               for g, t, s, c in closest]
    else:
        md.append("No prices yet.")
    md += ["", "## Everything currently flagged", ""]
    if active:
        md += ["| Ticker | What it does | Why | Email | First seen | Last seen |", "|---|---|---|---|---|---|"]
        for e in active:
            f = e["flag"]
            md.append(f"| {f['ticker']} | {describe.cell(what.get(f['ticker']))} | {REASON_TEXT.get(f['reason'], f['reason'])}: {f.get('detail', '')} | "
                      f"{notify.TIER_TEXT.get(e['tier'], 'Emailed right away')} | {e['first_seen']} | {e['last_seen']} |")
    else:
        md.append("Nothing.")
    from .alerts import berkshire_lines
    bl = berkshire_lines(read_json(data_dir / "berkshire.json", {}))
    if bl:
        md += [""] + bl[:-1]
    problems = quality.get("problems") or []
    md += ["", "## Scanner health", "",
           f"Tonight's grading reported {len(problems)} problems." if problems else "No problems reported."]
    md.append("")
    text = "\n".join(md)

    title = (f"Warren weekly digest, {local.strftime('%b %-d')}: {quality.get('count', 0)} quality companies, "
             f"{len(at_or_below)} at or below buy-below")
    owner = notify._owner(settings)
    body = text.split("\n", 2)[2] + ("\n\n@" + owner if owner else "")
    return text, title, body


def digest_sunday(now: datetime):
    """The Sunday this run's digest belongs to, or None if it isn't digest time. Sunday
    night's grading sometimes starts after midnight, so early Monday still counts."""
    local = now.astimezone(NY)
    if local.weekday() == 6:
        return local.date()
    if local.weekday() == 0 and local.hour < 6:
        return local.date() - timedelta(days=1)
    return None


def write_and_send(root: Path, data_dir: Path, quality: dict, previous: dict, now: datetime,
                   settings: dict) -> bool | None:
    """Only Sunday night's grading writes DIGEST.md and emails it, once per week. The
    other nights' gradings leave the digest alone, so nothing is emailed twice."""
    sunday = digest_sunday(now)
    if sunday is None:
        return None
    state = read_json(data_dir / STATE, {})
    week = sunday.isoformat()
    if state.get("week_of") == week:
        baseline = state.get("baseline")          # a rerun this Sunday: same comparison
    else:
        baseline = state.get("tickers")           # the list in last Sunday's digest
    if baseline is None:                          # first digest since nightly grading began
        baseline = [s["ticker"] for s in previous.get("stocks", [])] if previous.get("stocks") else []
    md, title, body = build(data_dir, quality, {"stocks": [{"ticker": t} for t in baseline]}, now, settings)
    (root / "DIGEST.md").write_text(md, encoding="utf-8")
    already = state.get("week_of") == week and state.get("emailed")
    sent = None
    if settings["alerts"]["weekly_digest"] and not already:
        sent = notify._send(title, body, settings)
    write_json(data_dir / STATE, {"week_of": week, "baseline": baseline,
                                  "tickers": sorted(s["ticker"] for s in quality.get("stocks", [])),
                                  "emailed": bool(already or sent)})
    return sent
