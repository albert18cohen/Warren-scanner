"""The all-day watcher. One long run per stretch of the day that, every few minutes:

  - reads new SEC reports from quality-list companies (all day, 6 AM to 10 PM New York),
  - checks a live price for every quality stock (while the market is open),
  - sends the watch emails at their set times,
  - runs the nightly whole-market check once the day's prices are ready (about 8:15 PM).

It doesn't depend on GitHub starting a run on time. GitHub stops a run after 6 hours,
so each run stops itself before that and the next scheduled run carries on.
"""
from __future__ import annotations

import time as _time
from datetime import datetime, timedelta, timezone

from . import gitsave, jobs, notify
from .http import HttpError
from .log import Problems, get_logger
from .market_calendar import NY, in_market_hours, is_trading_day, parse_extra_closed
from .massive import NotAvailableYet
from .storage import read_json

log = get_logger()


def _at(day, hhmm: str) -> datetime:
    hh, mm = (int(x) for x in hhmm.split(":"))
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=NY)


def run_watch(settings: dict, data_dir, root, finnhub, sec_client=None, massive=None, *,
              clock=None, sleep=_time.sleep, save=gitsave.save) -> dict:
    """Returns counts of what it did."""
    clock = clock or (lambda: datetime.now(timezone.utc))
    w = settings["watch"]
    extra = parse_extra_closed(settings["calendar"]["extra_closed_days"])
    grace = settings["intraday"]["grace_minutes_after_close"]
    start = clock()
    deadline = start + timedelta(minutes=w["max_run_minutes"])
    today = start.astimezone(NY).date()
    done = {"price_checks": 0, "filing_checks": 0, "nightly": 0}
    if not is_trading_day(today, extra):
        log.info("Market closed today; nothing to watch.")
        return done
    day_start, day_end = _at(today, w["day_start"]), _at(today, w["day_end"])
    nightly_after = _at(today, w["nightly_after"])
    last_nightly_try = None

    jobs.check_staleness(settings, data_dir, start)
    last_keys, last_save = None, start
    while True:
        now = clock()
        if now >= deadline:
            log.info("Stopping before GitHub's 6-hour limit; the next scheduled run carries on.")
            break
        if now >= day_end:
            break
        if now < day_start:
            wait = (day_start - now).total_seconds()
            if wait > w["max_wait_for_start_minutes"] * 60:
                log.info("Too early; the watch starts in %.0f minutes.", wait / 60)
                break
            sleep(min(wait, 600))
            continue
        began = now
        changed = False

        # 1. Live prices while the market is open.
        if in_market_hours(now, grace, extra):
            problems = Problems()
            try:
                flags = jobs.run_intraday(settings, data_dir, root, finnhub, now, problems)
                notify.health_ok(data_dir, "intraday")
                keys = sorted(notify.key(f) for f in (flags or []))
                changed |= keys != last_keys
                last_keys = keys
            except jobs.JobFailed as exc:
                log.error("Price check failed: %s", exc)
                notify.health_failed(data_dir, "intraday", str(exc), now, settings)
            done["price_checks"] += 1

        # 2. New SEC reports, all day.
        if sec_client is not None:
            problems = Problems()
            try:
                found = jobs.run_filings(settings, data_dir, root, sec_client, clock(), problems)
                notify.health_ok(data_dir, "filings")
                changed |= bool(found)
            except (jobs.JobFailed, HttpError) as exc:
                log.error("Filings check failed: %s", exc)
                notify.health_failed(data_dir, "filings", str(exc), clock(), settings)
            done["filing_checks"] += 1

        # 3. The nightly whole-market check, once today's prices are ready.
        t = clock()
        if massive is not None and t >= nightly_after and \
                (last_nightly_try is None or t - last_nightly_try >= timedelta(minutes=30)):
            last_nightly_try = t
            nightly = (read_json(data_dir / "alerts.json", {}).get("nightly") or {})
            if nightly.get("price_date") != today.isoformat():
                try:
                    if massive.grouped_closes(today):
                        jobs.run_nightly(settings, data_dir, root, massive, t, Problems())
                        notify.health_ok(data_dir, "nightly")
                        done["nightly"] += 1
                        changed = True
                except NotAvailableYet:
                    log.info("Today's closing prices aren't ready yet; trying again in 30 minutes.")
                except (jobs.JobFailed, HttpError) as exc:
                    log.error("Nightly check failed: %s", exc)

        # 4. Watch emails at their set times.
        sent = notify.send_watch_email(data_dir, clock(), settings, extra)
        changed |= bool(sent)

        if changed or clock() - last_save >= timedelta(minutes=w["save_every_minutes"]):
            save("Scanner: watcher " + clock().astimezone(NY).strftime("%Y-%m-%d %H:%M %Z"))
            last_save = clock()
        elapsed = (clock() - began).total_seconds()
        left = (deadline - clock()).total_seconds()
        sleep(max(1.0, min(w["interval_minutes"] * 60 - elapsed, left)))
    save("Scanner: watcher finished " + clock().astimezone(NY).strftime("%Y-%m-%d %H:%M %Z"))
    return done
