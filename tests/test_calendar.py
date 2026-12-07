from datetime import date, datetime, timezone

from scanner import market_calendar as mc


def test_2026_holidays():
    assert mc.holidays(2026) == {
        date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3),
        date(2026, 5, 25), date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7),
        date(2026, 11, 26), date(2026, 12, 25)}


def test_weekend_rules():
    assert date(2027, 12, 24) in mc.holidays(2027)      # Christmas on Saturday -> Friday
    assert date(2022, 12, 26) in mc.holidays(2022)      # Christmas on Sunday -> Monday
    assert date(2021, 12, 31) not in mc.holidays(2021)  # New Year's on Saturday: not moved back
    assert mc.is_trading_day(date(2021, 12, 31))


def test_good_friday_2027():
    assert date(2027, 3, 26) in mc.holidays(2027)


def test_previous_trading_day_skips_weekend_and_holiday():
    assert mc.previous_trading_day(date(2026, 12, 28)) == date(2026, 12, 24)   # skips Xmas + weekend
    assert mc.trading_day_on_or_before(date(2026, 11, 26)) == date(2026, 11, 25)


def test_market_hours_across_daylight_saving():
    # 14:45 UTC on a winter Monday = 9:45 AM New York: open
    assert mc.in_market_hours(datetime(2026, 12, 7, 14, 45, tzinfo=timezone.utc))
    # 13:45 UTC in winter = 8:45 AM New York: closed
    assert not mc.in_market_hours(datetime(2026, 12, 7, 13, 45, tzinfo=timezone.utc))
    # 13:45 UTC in summer = 9:45 AM New York: open
    assert mc.in_market_hours(datetime(2026, 7, 7, 13, 45, tzinfo=timezone.utc))
    # 21:10 UTC in winter = 4:10 PM: open only with the grace period
    late = datetime(2026, 12, 7, 21, 10, tzinfo=timezone.utc)
    assert not mc.in_market_hours(late) and mc.in_market_hours(late, grace_minutes=20)


def test_closed_on_holiday_weekend_and_extra_days():
    assert not mc.in_market_hours(datetime(2026, 12, 25, 16, 0, tzinfo=timezone.utc))
    assert not mc.in_market_hours(datetime(2026, 12, 5, 16, 0, tzinfo=timezone.utc))   # Saturday
    extra = mc.parse_extra_closed(["2026-12-08"])
    assert not mc.in_market_hours(datetime(2026, 12, 8, 16, 0, tzinfo=timezone.utc), extra_closed=extra)


def test_half_day_close():
    assert mc.close_time(date(2026, 11, 27)).hour == 13
    assert mc.close_time(date(2026, 12, 24)).hour == 13
    assert mc.close_time(date(2026, 12, 23)).hour == 16
