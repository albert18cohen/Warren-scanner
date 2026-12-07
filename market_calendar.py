"""US stock market (NYSE/Nasdaq) trading days, holidays and hours, New York time."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
REGULAR_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
EARLY_CLOSE = time(13, 0)


def _easter(year: int) -> date:
    """Gregorian Easter Sunday (anonymous algorithm)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    d = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d: date) -> date | None:
    """Saturday holidays move to Friday, Sunday holidays to Monday.
    (New Year's Day on a Saturday is NOT moved back into December.)"""
    if d.weekday() == 5:
        return None if (d.month, d.day) == (1, 1) else d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def holidays(year: int) -> set[date]:
    days = [
        _observed(date(year, 1, 1)),
        _nth_weekday(year, 1, 0, 3),            # Martin Luther King Jr. Day
        _nth_weekday(year, 2, 0, 3),            # Presidents' Day
        _easter(year) - timedelta(days=2),      # Good Friday
        _last_weekday(year, 5, 0),              # Memorial Day
        _observed(date(year, 7, 4)),            # Independence Day
        _nth_weekday(year, 9, 0, 1),            # Labor Day
        _nth_weekday(year, 11, 3, 4),           # Thanksgiving
        _observed(date(year, 12, 25)),          # Christmas
    ]
    if year >= 2022:
        days.append(_observed(date(year, 6, 19)))   # Juneteenth
    # New Year's Day of NEXT year can be observed on Dec 31 of this year only if it
    # falls on a Saturday, which NYSE does not do, so nothing to add.
    return {d for d in days if d is not None}


def is_trading_day(d: date, extra_closed: set[date] | frozenset = frozenset()) -> bool:
    return d.weekday() < 5 and d not in holidays(d.year) and d not in extra_closed


def close_time(d: date) -> time:
    """1 PM on the usual half days, otherwise 4 PM."""
    july3 = date(d.year, 7, 3)
    christmas_eve = date(d.year, 12, 24)
    day_after_thanksgiving = _nth_weekday(d.year, 11, 3, 4) + timedelta(days=1)
    if d in (july3, christmas_eve, day_after_thanksgiving):
        return EARLY_CLOSE
    return REGULAR_CLOSE


def previous_trading_day(d: date, extra_closed=frozenset()) -> date:
    d -= timedelta(days=1)
    while not is_trading_day(d, extra_closed):
        d -= timedelta(days=1)
    return d


def trading_day_on_or_before(d: date, extra_closed=frozenset()) -> date:
    while not is_trading_day(d, extra_closed):
        d -= timedelta(days=1)
    return d


def in_market_hours(now: datetime, grace_minutes: int = 0, extra_closed=frozenset()) -> bool:
    local = now.astimezone(NY)
    if not is_trading_day(local.date(), extra_closed):
        return False
    opens = datetime.combine(local.date(), REGULAR_OPEN, NY) - timedelta(minutes=5)
    closes = datetime.combine(local.date(), close_time(local.date()), NY) + timedelta(minutes=grace_minutes)
    return opens <= local <= closes


def parse_extra_closed(values) -> frozenset:
    return frozenset(date.fromisoformat(v) for v in values or [])
