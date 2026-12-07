"""The market-hours watcher: one long run that checks every quality stock every few
minutes from the open to the close, instead of relying on GitHub to start a new run
every 30 minutes (GitHub often starts scheduled runs late or skips them).

GitHub stops a run after 6 hours, so each run stops itself before that and the next
scheduled run carries on. It also sends the watch emails at their set times.
"""
from __future__ import annotations

import time as _time
from datetime import datetime, timedelta, timezone

from . import gitsave, jobs, notify
from .log import Problems, get_logger
from .market_calendar import NY, REGULAR_OPEN, close_time, in_market_hours, is_trading_day, parse_extra_closed

log = get_logger()


def run_watch(settings: dict, data_dir, root, finnhub, *, clock=None, sleep=_time.sleep,
              save=gitsave.save) -> int:
    """Returns the number of passes made."""
    clock = clock or (lambda: datetime.now(timezone.utc))
    w = settings["watch"]
    extra = parse_extra_closed(settings["calendar"]["extra_closed_days"])
    grace = settings["intraday"]["grace_minutes_after_close"]
    start = clock()
    deadline = start + timedelta(minutes=w["max_run_minutes"])
    today = start.astimezone(NY).date()
    if not is_trading_day(today, extra):
        log.info("Market closed today; nothing to watch.")
        return 0
    opens = datetime.combine(today, REGULAR_OPEN, NY) - timedelta(minutes=5)
    closes = datetime.combine(today, close_time(today), NY) + timedelta(minutes=grace)
    last_slot = max(settings["alerts"]["watch_email_times"])
    hh, mm = (int(x) for x in last_slot.split(":"))
    finish = max(closes, datetime.combine(today, datetime.min.time(), NY) + timedelta(hours=hh, minutes=mm + 2))

    passes, last_keys, last_save = 0, None, start
    while True:
        now = clock()
        if now >= deadline:
            log.info("Stopping before GitHub's 6-hour limit; the next scheduled run carries on.")
            break
        if now >= finish:
            break
        if now < opens:
            wait = (opens - now).total_seconds()
            if wait > w["max_wait_for_open_minutes"] * 60:
                log.info("Too early; the open is %.0f minutes away.", wait / 60)
                break
            sleep(min(wait, 600))
            continue
        began = now
        problems = Problems()
        flags = None
        if in_market_hours(now, grace, extra):
            try:
                flags = jobs.run_intraday(settings, data_dir, root, finnhub, now, problems)
                notify.health_ok(data_dir, "intraday")
            except jobs.JobFailed as exc:
                log.error("Pass failed: %s", exc)
                notify.health_failed(data_dir, "intraday", str(exc), now, settings)
            passes += 1
        sent = notify.send_watch_email(data_dir, clock(), settings, extra)
        keys = sorted(f"{f['ticker']}|{f['reason']}" for f in (flags or []))
        due = (clock() - last_save) >= timedelta(minutes=w["save_every_minutes"])
        if flags is not None and (keys != last_keys or due or sent):
            stamp = clock().astimezone(NY).strftime("%Y-%m-%d %H:%M %Z")
            save(f"Scanner: market-hours check {stamp}")
            last_keys, last_save = keys, clock()
        elif sent:
            save("Scanner: watch email sent")
        elapsed = (clock() - began).total_seconds()
        left = (deadline - clock()).total_seconds()
        sleep(max(1.0, min(w["interval_minutes"] * 60 - elapsed, left)))
    save("Scanner: market-hours watch finished")
    return passes
