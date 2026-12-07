from scanner import flags

STOCK = {"ticker": "STDY", "name": "Steady", "intrinsic_value": 40.0, "buy_below": 28.0}


def reasons(fl):
    return sorted(f["reason"] for f in fl)


def test_nightly_one_day_drop(settings):
    fl = flags.nightly_flags(STOCK, 35.9, 40.0, 36.0, settings["nightly"])   # -10.25% in a day
    assert reasons(fl) == ["down_1d"]


def test_nightly_exactly_ten_percent_counts(settings):
    assert reasons(flags.nightly_flags(STOCK, 36.0, 40.0, 36.0, settings["nightly"])) == ["down_1d"]


def test_nightly_month_drop_and_below_buy(settings):
    fl = flags.nightly_flags(STOCK, 27.0, 27.5, 40.0, settings["nightly"])
    assert reasons(fl) == ["below_buy", "down_1m"]
    f = fl[0]
    assert f["discount_to_value"] == round(1 - 27 / 40, 4)
    assert f["vs_buy_below"] == round(27 / 28 - 1, 4)


def test_nightly_quiet_day(settings):
    assert flags.nightly_flags(STOCK, 39.0, 39.5, 41.0, settings["nightly"]) == []


def test_nightly_missing_prices(settings):
    assert flags.nightly_flags(STOCK, None, 40.0, 40.0, settings["nightly"]) == []
    # No previous closes: no drop flags, only "getting close" ($30 is 7% above $28).
    assert reasons(flags.nightly_flags(STOCK, 30.0, None, None, settings["nightly"])) == ["near_buy"]


def test_near_buy_below(settings):
    assert reasons(flags.nightly_flags(STOCK, 30.8, 31.0, 31.0, settings["nightly"])) == ["near_buy"]   # +10.0%
    assert flags.nightly_flags(STOCK, 30.9, 31.0, 31.0, settings["nightly"]) == []                      # +10.4%
    assert reasons(flags.intraday_flags(STOCK, {"c": 28.1, "pc": 28.2}, settings["intraday"])) == ["near_buy"]


def test_no_buy_below_means_drop_flags_only(settings):
    s = dict(STOCK, buy_below=None, intrinsic_value=None)
    fl = flags.nightly_flags(s, 10.0, 20.0, 20.0, settings["nightly"])
    assert reasons(fl) == ["down_1d", "down_1m"]
    assert fl[0]["discount_to_value"] is None


def test_intraday(settings):
    q = {"c": 27.5, "pc": 31.0, "dp": -11.3}
    assert reasons(flags.intraday_flags(STOCK, q, settings["intraday"])) == ["below_buy", "down_1d"]
    q = {"c": 39.0, "pc": 40.0}
    assert flags.intraday_flags(STOCK, q, settings["intraday"]) == []


def test_thresholds_come_from_settings(settings):
    s = dict(settings["intraday"], one_day_drop=0.02)
    assert reasons(flags.intraday_flags(STOCK, {"c": 39.0, "pc": 40.0}, s)) == ["down_1d"]
