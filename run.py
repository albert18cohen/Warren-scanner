"""Run one scanner job:

    python run.py weekly      # Job 1: grade the whole market (every night; Sunday's also sends the digest)
    python run.py nightly     # Job 2: whole-market drop check (about 1 AM New York)
    python run.py intraday    # Job 3: market-hours check (every 30 minutes)
    python run.py watch       # all day: new reports, live prices, nightly check, watch emails
    python run.py filings     # one look for new reports from quality companies
    python run.py notify      # send a due "watch" email now (normally the watcher does it)

Add --force to run the market-hours check even when the market is closed.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from scanner import finnhub as finnhub_mod
from scanner import jobs, notify, sec
from scanner import massive as massive_mod
from scanner.config import ROOT, load_settings, secret
from scanner.log import Problems, get_logger

log = get_logger()


def _summary(lines: list[str]) -> None:
    """Show problems on the GitHub run page too."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("job", choices=["weekly", "nightly", "intraday", "watch", "filings", "notify"])
    parser.add_argument("--force", action="store_true", help="intraday: run even if the market is closed")
    args = parser.parse_args(argv)

    settings = load_settings()
    data_dir = ROOT / "data"
    now = datetime.now(timezone.utc)
    problems = Problems()

    try:
        if args.job == "weekly":
            ua = secret("SEC_USER_AGENT")
            if not ua or "@" not in ua:
                raise jobs.JobFailed("SEC_USER_AGENT secret is missing. It should look like: "
                                     "Your Name your@email.com")
            fh_key = secret("FINNHUB_API_KEY")
            if not fh_key:
                problems.add("FINNHUB_API_KEY is missing: no industry or 52-week high, "
                             "share counts from SEC instead")
            mkey = secret("MASSIVE_API_KEY")
            result = jobs.run_weekly(settings, data_dir, ROOT, sec.make_client(ua, settings),
                                     finnhub_mod.make_client(fh_key, settings) if fh_key else None,
                                     now, problems,
                                     massive=massive_mod.make_client(mkey, settings) if mkey else None)
            nt = result.get("newer_tests") or {}
            headline = (f"Quality grading done: {result['count']} quality companies out of "
                        f"{result['companies_graded']} graded ({nt.get('kept_off_list', 0)} more would pass "
                        "without Buffett's newer cash, spending and share-count tests).")
        elif args.job == "nightly":
            key = secret("MASSIVE_API_KEY")
            if not key:
                raise jobs.JobFailed("MASSIVE_API_KEY secret is missing.")
            new = jobs.run_nightly(settings, data_dir, ROOT, massive_mod.make_client(key, settings), now,
                                   problems, force=args.force)
            # Backup for the after-close watch email, in case the watcher didn't run.
            notify.send_watch_email(data_dir, now, settings)
            headline = ("Nightly check: already done for these prices." if new is None
                        else f"Nightly check done: {len(new)} current flags (see ALERTS.md).")
        elif args.job == "watch":
            from scanner import watch
            key, ua, mkey = secret("FINNHUB_API_KEY"), secret("SEC_USER_AGENT"), secret("MASSIVE_API_KEY")
            if not key:
                raise jobs.JobFailed("FINNHUB_API_KEY secret is missing.")
            done = watch.run_watch(settings, data_dir, ROOT, finnhub_mod.make_client(key, settings),
                                   sec.make_client(ua, settings) if ua and "@" in ua else None,
                                   massive_mod.make_client(mkey, settings) if mkey else None)
            headline = (f"Watcher done: {done['price_checks']} price checks, {done['filing_checks']} "
                        f"report checks, nightly check {'done' if done['nightly'] else 'not run'}.")
        elif args.job == "filings":
            ua = secret("SEC_USER_AGENT")
            if not ua or "@" not in ua:
                raise jobs.JobFailed("SEC_USER_AGENT secret is missing.")
            found = jobs.run_filings(settings, data_dir, ROOT, sec.make_client(ua, settings), now, problems)
            headline = f"Reports check done: {len(found)} new items from quality companies."
        elif args.job == "notify":
            sent = jobs.run_notify(settings, data_dir, now, force=args.force)
            headline = ("No watch email (not time yet, already sent, or not a trading day)." if sent is None
                        else f"Watch email: {sent} new items." if sent else "Nothing new to watch; no email.")
        else:
            key = secret("FINNHUB_API_KEY")
            if not key:
                raise jobs.JobFailed("FINNHUB_API_KEY secret is missing.")
            new = jobs.run_intraday(settings, data_dir, ROOT, finnhub_mod.make_client(key, settings),
                                    now, problems, force=args.force)
            headline = "Market closed; nothing checked." if new is None else f"Market-hours check done: {len(new)} current flags (see ALERTS.md)."
    except jobs.JobFailed as exc:
        log.error("STOPPED: %s", exc)
        _summary([f"## {args.job}: stopped", "", str(exc)] + [f"- {p}" for p in problems.items])
        # One "act now" email until this job works again. If that email went out (or went out
        # earlier), finish quietly so GitHub doesn't send a second "run failed" email too.
        handled = notify.health_failed(data_dir, args.job, str(exc), now, settings)
        return 0 if handled and os.environ.get("GITHUB_TOKEN") else 1

    if args.job not in ("notify", "watch"):
        notify.health_ok(data_dir, args.job)

    log.info(headline)
    lines = [f"## {headline}"]
    if problems:
        lines += ["", "Problems (the run kept going):"] + [f"- {p}" for p in problems.items[:100]]
        log.info("%d problems during the run (listed above).", len(problems.items))
    _summary(lines)
    return 0


if __name__ == "__main__":
    sys.exit(main())
