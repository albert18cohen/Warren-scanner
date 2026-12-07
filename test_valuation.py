import pytest

from scanner import valuation


def test_dcf_matches_hand_calculation():
    # 100 a year, no growth, 10% discount, 3% forever after year 10.
    by_hand = sum(100 / 1.1 ** t for t in range(1, 11)) + (100 * 1.03 / 0.07) / 1.1 ** 10
    assert valuation.dcf_value(100, 0.0, 10, 0.03, 0.10) == pytest.approx(by_hand)
    assert by_hand == pytest.approx(1181.76, abs=0.01)


def test_dcf_with_growth():
    oe, g = 100, 0.08
    by_hand = sum(oe * (1 + g) ** t / 1.1 ** t for t in range(1, 11))
    by_hand += oe * (1 + g) ** 10 * 1.03 / 0.07 / 1.1 ** 10
    assert valuation.dcf_value(oe, g, 10, 0.03, 0.10) == pytest.approx(by_hand)


def test_discount_rate_must_exceed_terminal_growth():
    with pytest.raises(ValueError):
        valuation.dcf_value(100, 0.05, 10, 0.10, 0.10)


def test_growth_is_capped_at_8_percent_and_buy_below_is_70_percent(settings):
    fcf = {2016 + i: v * 1e6 for i, v in enumerate([100, 108, 116, 126, 137, 148, 160, 173, 187, 202])}
    val = valuation.value_company(fcf, fcf, 100e6, settings["valuation"])
    oe = (173 + 187 + 202) / 3 * 1e6
    assert val.owner_earnings == pytest.approx(oe)
    # historical growth: (187.33/108)^(1/7) - 1 = about 8.2%, so the 8% cap applies
    assert val.historical_growth == pytest.approx((oe / 108e6) ** (1 / 7) - 1, abs=1e-4)
    assert val.growth_used == 0.08
    expected = valuation.dcf_value(oe, 0.08, 10, 0.03, 0.10) / 100e6
    assert val.intrinsic_value_per_share == pytest.approx(expected, abs=0.01)
    assert val.buy_below == pytest.approx(expected * 0.70, abs=0.01)


def test_slow_grower_uses_its_own_rate(settings):
    fcf = {2016 + i: 100e6 * 1.02 ** i for i in range(10)}
    val = valuation.value_company(fcf, fcf, 1e6, settings["valuation"])
    assert val.growth_used == pytest.approx(0.02, abs=1e-3)


def test_shrinking_business_floors_at_zero_growth(settings):
    fcf = {2016 + i: 100e6 * 0.95 ** i for i in range(10)}
    val = valuation.value_company(fcf, fcf, 1e6, settings["valuation"])
    assert val.growth_used == 0.0


def test_negative_start_falls_back_to_earnings_growth(settings):
    fcf = {2016 + i: v for i, v in enumerate([-10, -5, 20, 30, 40, 50, 60, 70, 80, 90])}
    ni = {2016 + i: 100 * 1.04 ** i for i in range(10)}
    val = valuation.value_company(fcf, ni, 1.0, settings["valuation"])
    assert val.growth_used == pytest.approx(0.04, abs=1e-3)


def test_no_value_without_shares_or_with_negative_owner_earnings(settings):
    fcf = {2016 + i: 100.0 for i in range(10)}
    assert valuation.value_company(fcf, fcf, 0, settings["valuation"]) is None
    neg = {2016 + i: -1.0 for i in range(10)}
    assert valuation.value_company(neg, neg, 100, settings["valuation"]) is None
