"""Decides what gets emailed, so you get few emails but never miss an opportunity.

Each email is a GitHub Issue (GitHub emails it to you). Three tiers:

  act_now  - one email per run, only for NEW items: at or below buy-below,
             a report that changes grade or price, or the scanner itself breaking.
  watch    - collected and sent in one email at set times (midday and after the
             close), only if something is new: big drops still above buy-below, stocks getting
             close to buy-below, new reports from quality companies, insider buying,
             Berkshire buying a quality-list stock.
  digest   - everything else, in the Sunday digest.

The same stock + reason is never emailed twice while it lasts. It "resolves"
once it hasn't shown up for a few trading days; if it comes back, it emails again.
State lives in data/notify_state.json.
"""
from __future__ import annotations

import os
from datetime import date, datetime
from pathlib import Path

from . import describe, github_issues, moat
from .flags import REASON_TEXT
from .log import get_logger
from .market_calendar import NY, is_trading_day, previous_trading_day
from .storage import read_json, write_json

log = get_logger()

ACT_NOW = {"below_buy", "filing_change", "health"}
# Insider buying and Berkshire's trades are supporting evidence, never a reason to buy
# on their own, so they never go out as "act now".
WATCH = {"down_1d", "down_1m", "near_buy", "new_report", "insider_buy", "insider_buy_after_drop",
         "berkshire_buy"}
TIER_TEXT = {"act_now": "Emailed right away", "watch": "Daily watch email",
             "digest": "Sunday digest"}
STATE_FILE = "notify_state.json"


def tier(flag: dict) -> str:
    reason = flag["reason"]
    if reason in ACT_NOW:
        return "act_now"
    if reason in WATCH:
        bb, price = flag.get("buy_below"), flag.get("price")
        if reason in ("down_1d", "down_1m") and bb and price is not None and price <= bb:
            return "digest"    # already covered by its own "at or below buy-below" email
        return "watch"
    return "digest"


def key(flag: dict) -> str:
    k = f"{flag['ticker']}|{flag['reason']}"
    return f"{k}|{flag['key_suffix']}" if flag.get("key_suffix") else k


def _money(v) -> str:
    return "n/a" if v is None else f"${v:,.2f}"


def _pct(v) -> str:
    return "n/a" if v is None else f"{v:+.1%}"


def load_state(data_dir: Path) -> dict:
    st = read_json(data_dir / STATE_FILE, {})
    st.setdefault("baseline_done", False)
    st.setdefault("active", {})
    st.setdefault("watch_queue", [])
    st.setdefault("last_watch_email", None)
    return st


def save_state(data_dir: Path, st: dict) -> None:
    write_json(data_dir / STATE_FILE, st)


def _cutoff(today: date, n: int, extra) -> date:
    d = today
    for _ in range(n):
        d = previous_trading_day(d, extra)
    return d


def resolve_old(st: dict, today: date, settings: dict, extra=frozenset()) -> list[str]:
    """Forget items not seen for `resolve_after_trading_days` trading days."""
    cut = _cutoff(today, settings["alerts"]["resolve_after_trading_days"], extra).isoformat()
    gone = [k for k, e in st["active"].items() if e["last_seen"] < cut and e["tier"] != "health"]
    for k in gone:
        del st["active"][k]
    st["watch_queue"] = [k for k in st["watch_queue"] if k in st["active"]]
    return gone


def _owner(settings: dict) -> str | None:
    return os.environ.get("GITHUB_REPOSITORY_OWNER") if settings["alerts"]["mention_owner"] else None


REASON_SENTENCE = {
    "below_buy": "at or below its buy-below price, which already includes the 30% margin of safety",
    "near_buy": "getting close to its buy-below price",
    "down_1d": "fell sharply in one day; worth asking whether the business got worse or just the price",
    "down_1m": "fell sharply over about a month; worth asking whether the business got worse or just the price",
    "health": "part of the scanner stopped working",
    "new_report": "the company just filed a report",
    "filing_change": "its new report changes the scanner's grade or value",
    "insider_buy": ("an insider bought shares with their own money on the open market; supporting "
                    "evidence only, never a reason to buy on its own"),
    "insider_buy_after_drop": ("an insider bought shares with their own money on the open market after the "
                               "price fell; supporting evidence only, never a reason to buy on its own"),
    "berkshire_buy": "Berkshire Hathaway bought more",
    "berkshire_sell": "Berkshire Hathaway sold",
}


def _quality_line(q: dict | None) -> str:
    if not q or not q.get("years_of_data"):
        return ""
    yrs = q["years_of_data"]
    parts = [f"profitable {yrs - (q.get('loss_years') or 0)} of {yrs} years"]
    if q.get("avg_roe_5y") is not None:
        parts.append(f"return on equity {q['avg_roe_5y']:.0%} (5-year average)")
    if q.get("negative_fcf_years") is not None:
        parts.append(f"free cash flow positive {yrs - q['negative_fcf_years']} of {yrs} years")
    if q.get("debt_to_earnings") is not None:
        parts.append(f"long-term debt {q['debt_to_earnings']:.1f}x a year's earnings")
    if q.get("book_value_growth") is not None:
        parts.append(f"book value growing {q['book_value_growth']:.0%} a year")
    if q.get("equity_to_assets") is not None:
        parts.append(f"owners' equity {q['equity_to_assets']:.0%} of assets")
    line = ", ".join(parts)
    if q.get("buffett_warnings"):
        line += ". Worth a look: " + "; ".join(q["buffett_warnings"])
    rules = q.get("rules") or ""
    if rules.startswith("financial"):
        kind = rules[rules.find("(") + 1:-1] if "(" in rules else "financial company"
        line = f"graded on Buffett's {kind} rules: " + line
    return line


def _links(f: dict) -> str:
    out = []
    if f.get("cik"):
        out.append(f"[SEC filings](https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany"
                   f"&CIK={int(f['cik']):010d}&type=&dateb=&owner=include&count=40)")
    repo = os.environ.get("GITHUB_REPOSITORY")
    out.append(f"[ALERTS.md](https://github.com/{repo}/blob/main/ALERTS.md)" if repo else "ALERTS.md")
    return "Links: " + " · ".join(out)


def _why(f: dict) -> str:
    text = REASON_SENTENCE.get(f["reason"], REASON_TEXT.get(f["reason"], f["reason"]))
    if f["reason"] != "below_buy" and f.get("detail"):
        text += f" ({f['detail']})"
    return text[0].upper() + text[1:] + "."


def _block(f: dict, also: list[dict] = (), what: str = "") -> list[str]:
    """One short, plain block per stock. GitHub joins plain lines into one paragraph,
    so the facts go in a bulleted list. `what` = one plain sentence on what the business does."""
    name = f.get("name") or ""
    lines = [f"### {f['ticker']}" + (f", {name}" if name else ""), ""]
    price, bb, iv, vs = f.get("price"), f.get("buy_below"), f.get("intrinsic_value"), f.get("vs_buy_below")
    value = f" (scanner's value estimate {_money(iv)})" if iv else ""
    if price is not None:
        where = ""
        if bb and vs is not None:
            where = (f", {abs(vs):.1%} below its buy-below price of {_money(bb)}" if vs <= 0
                     else f", {vs:.1%} above its buy-below price of {_money(bb)}")
        lines += [f"**{_money(price)}**{where}{value}.", ""]
    elif bb:
        lines += [f"Buy-below price before this report: **{_money(bb)}**{value}.", ""]
    facts = ([f"- **What it does:** {what}"] if what else []) + \
        [f"- **Why:** {_why(f)}"] + [f"- **Also:** {_why(o)}" for o in also]
    if not bb and f.get("valuation_note"):
        facts.append(f"- **No buy-below price:** {f['valuation_note']}.")
    q = _quality_line(f.get("quality"))
    if q:
        facts.append(f"- **Quality:** {q}.")
    mo = moat.describe((f.get("quality") or {}).get("moat"))
    if mo:
        facts.append(f"- **Moat footprint:** {mo.removeprefix('Moat footprint ')}")
    if f.get("latest_report") and f["reason"] not in ("new_report", "filing_change"):
        warn = f.get("report_warnings") or []
        facts.append(f"- **Latest report:** {f['latest_report']}." + (
            f" Worse than a year ago: {'; '.join(warn)}." if warn else ""))
    src = SOURCE_TEXT.get(f.get("source"), f.get("source", ""))
    facts.append(f"- **Seen:** {f.get('timestamp', '')}" + (f" ({src})" if src else ""))
    links = _links(f)
    if f.get("filing_link"):
        links += f" · [The filing]({f['filing_link']})"
    facts.append(f"- **{links.split(': ', 1)[0]}:** {links.split(': ', 1)[1]}")
    return lines + facts + [""]


SOURCE_TEXT = {"nightly": "closing price, Massive", "intraday": "live quote, Finnhub",
               "filings": "SEC EDGAR"}


def _blocks(rows: list[dict], descriptions: dict | None = None) -> list[str]:
    """One block per stock, in the order given; a second reason for the same stock is
    added to its block instead of repeating it."""
    groups: dict[str, list[dict]] = {}
    for f in rows:
        groups.setdefault(f["ticker"], []).append(f)
    out = []
    for t, fl in groups.items():
        out += _block(fl[0], fl[1:], (descriptions or {}).get(t, ""))
    return out


def _names(rows: list[dict]) -> str:
    tickers = list(dict.fromkeys(f["ticker"] for f in rows))
    return ", ".join(tickers[:5]) + (f" and {len(tickers) - 5} more" if len(tickers) > 5 else "")


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _footer(owner: str | None) -> list[str]:
    lines = ["---", "Research flags from a mechanical screen, not recommendations to buy. "
             "ALERTS.md lists every current flag."]
    if owner:
        lines += ["", f"@{owner}"]
    return lines


def _send(title: str, body: str, settings: dict) -> bool | None:
    """True = sent, False = failed on GitHub (retry later), None = emails are off / not on GitHub."""
    if not settings["alerts"]["open_github_issues"]:
        log.info("Emails are off in settings; would have sent: %s", title)
        return None
    ok = github_issues.open_issue(title, body)
    if not ok and os.environ.get("GITHUB_TOKEN"):
        return False
    return True if ok else None


def process_run(data_dir: Path, flags: list[dict], now: datetime, settings: dict,
                extra=frozenset()) -> dict:
    """Record this run's flags, email new act-now items in ONE issue, queue new watch items.
    Sets flag['tier'] on every flag. Returns {"emailed": [...], "queued": [...], "baseline": bool}."""
    st = load_state(data_dir)
    local = now.astimezone(NY)
    today = local.date()
    stamp = local.strftime("%Y-%m-%d %H:%M %Z")
    resolve_old(st, today, settings, extra)
    baseline = not st["baseline_done"]

    queued = []
    for f in flags:
        t = tier(f)
        f["tier"] = t
        k = key(f)
        e = st["active"].get(k)
        if e:
            e["last_seen"] = today.isoformat()
            e["flag"] = f
            e["tier"] = t
            continue
        e = {"tier": t, "first_seen": today.isoformat(), "last_seen": today.isoformat(),
             "emailed": None, "flag": f}
        st["active"][k] = e
        if baseline:
            if t != "act_now":
                e["emailed"] = "baseline"
        elif t == "watch":
            st["watch_queue"].append(k)
            queued.append(f)
        elif t == "digest":
            e["emailed"] = "digest"

    # Every act-now item not yet emailed (new now, or a send that failed last time).
    pending = [k for k, e in st["active"].items() if e["tier"] == "act_now" and e["emailed"] is None]
    emailed = []
    if pending:
        rows = [st["active"][k]["flag"] for k in pending]
        rows.sort(key=lambda f: f.get("vs_buy_below") if f.get("vs_buy_below") is not None else 9)
        all_buy = all(f["reason"] == "below_buy" for f in rows)
        what = "at or below buy-below" if all_buy else "to look at now"
        if baseline:
            title = f"Starting point: {_plural(len({f['ticker'] for f in rows}), 'stock')} already at or below buy-below: {_names(rows)}"
            intro = ("Email alerts just started. These were already at or below their buy-below price, "
                     "so you hear about them once here. From now on you're only emailed about new ones.")
        else:
            title = f"{_plural(len({f['ticker'] for f in rows}), 'stock')} {what}: {_names(rows)}"
            intro = "New since the last check, closest to a bargain first." if all_buy \
                else "New since the last check."
            if len(rows) >= settings["alerts"]["unusual_act_now_count"]:
                intro += ("\n\n**That's unusually many at once.** With Buffett's approach this should be rare, "
                          "so it may mean bad data or a market-wide drop. Check each one before acting.")
                log.warning("Unusually many act-now items in one run: %d", len(rows))
        body = "\n".join([intro, ""] + _blocks(rows, describe.load(data_dir)) + _footer(_owner(settings)))
        result = _send(title, body, settings)
        if result is not False:
            mark = stamp if result else "off"
            for k in pending:
                st["active"][k]["emailed"] = mark
            emailed = rows if result else []
    st["baseline_done"] = True
    save_state(data_dir, st)
    return {"emailed": emailed, "queued": queued, "baseline": baseline}


def send_watch_email(data_dir: Path, now: datetime, settings: dict, extra=frozenset(),
                     force: bool = False) -> int | None:
    """The one daily 'watch' email. Returns how many items it listed, or None if not sent."""
    st = load_state(data_dir)
    local = now.astimezone(NY)
    today = local.date()
    slots = sorted(settings["alerts"]["watch_email_times"])
    due = [t for t in slots if local.strftime("%H:%M") >= t]
    slot = f"{today.isoformat()} {due[-1]}" if due else None
    if not force:
        if slot is None:
            log.info("Too early for a watch email (%s New York).", local.strftime("%H:%M"))
            return None
        if st.get("last_watch_slot") == slot:
            log.info("The %s watch email was already handled.", due[-1])
            return None
    resolve_old(st, today, settings, extra)
    keys = [k for k in dict.fromkeys(st["watch_queue"]) if k in st["active"]
            and st["active"][k]["tier"] == "watch"]
    if not keys:
        log.info("Nothing new to watch; no email.")
        st["watch_queue"] = []
        st["last_watch_slot"] = slot or st.get("last_watch_slot")
        save_state(data_dir, st)
        return 0
    rows = [st["active"][k]["flag"] for k in keys]
    rows.sort(key=lambda f: f.get("vs_buy_below") if f.get("vs_buy_below") is not None else 9)
    when = local.strftime("%a %b %-d")
    what = "dropped or getting close" if all(f["reason"] in ("down_1d", "down_1m", "near_buy") for f in rows) \
        else "to watch"
    title = f"Watch list {when}: {_plural(len({f['ticker'] for f in rows}), 'stock')} {what}: {_names(rows)}"
    intro = ("Not at buy-below yet, but worth knowing about: new since the last watch email, "
             "closest to buy-below first.")
    body = "\n".join([intro, ""] + _blocks(rows, describe.load(data_dir)) + _footer(_owner(settings)))
    result = _send(title, body, settings)
    if result is False:
        save_state(data_dir, st)
        return None
    stamp = local.strftime("%Y-%m-%d %H:%M %Z")
    for k in keys:
        st["active"][k]["emailed"] = stamp if result else "off"
    st["watch_queue"] = []
    st["last_watch_email"] = today.isoformat()
    st["last_watch_slot"] = slot or st.get("last_watch_slot")
    save_state(data_dir, st)
    return len(rows)


def health_failed(data_dir: Path, job: str, message: str, now: datetime, settings: dict) -> bool:
    """A job broke. Email once (act now) until that job works again. Returns True if handled
    (emailed now or already emailed), False if the email could not be sent."""
    st = load_state(data_dir)
    local = now.astimezone(NY)
    k = f"SCANNER-{job}|health"
    e = st["active"].get(k)
    if e and e["emailed"]:
        e["last_seen"] = local.date().isoformat()
        e["flag"]["detail"] = message
        save_state(data_dir, st)
        return True
    stamp = local.strftime("%Y-%m-%d %H:%M %Z")
    flag = {"ticker": f"SCANNER-{job}", "name": f"{job} job", "reason": "health", "detail": message,
            "timestamp": stamp, "source": job}
    title = f"Scanner problem: {job.replace('-', ' ')} check stopped working"
    body = "\n".join([f"The {job} check stopped on {stamp}:", "", f"> {message}", "",
                      "You won't get another email about this until it works again and then breaks "
                      "again. The run page on the Actions tab has the details."]
                     + _footer(_owner(settings))[2:])
    result = _send(title, body, settings)
    st["active"][k] = {"tier": "health", "first_seen": local.date().isoformat(),
                       "last_seen": local.date().isoformat(),
                       "emailed": (stamp if result else "off") if result is not False else None,
                       "flag": flag}
    save_state(data_dir, st)
    return result is not False


def health_ok(data_dir: Path, job: str) -> None:
    st = load_state(data_dir)
    if st["active"].pop(f"SCANNER-{job}|health", None) is not None:
        save_state(data_dir, st)
