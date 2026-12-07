from scanner import grading, sec
from conftest import FakeSecClient
from scanner.log import Problems

YEARS = list(range(2016, 2026))


def company(ni, equity=None, ocf=None, capex=None, debt=None, revenue=None):
    h = {}
    for i, y in enumerate(YEARS):
        d = {}
        for key, vals in (("net_income", ni), ("equity", equity), ("operating_cash_flow", ocf),
                          ("capex", capex), ("long_term_debt", debt), ("revenue", revenue)):
            if vals is not None and vals[i] is not None:
                d[key] = vals[i] * 1e6
        h[y] = d
    return h


GOOD = dict(ni=[100, 108, 117, 126, 136, 147, 159, 171, 185, 200],
            equity=[600, 640, 690, 740, 800, 860, 930, 1000, 1080, 1160],
            ocf=[130, 140, 150, 162, 175, 189, 204, 220, 238, 257],
            capex=[30, 32, 34, 36, 38, 41, 44, 47, 51, 55],
            debt=[300] * 10, revenue=[1000] * 10)


def test_good_company_passes(settings):
    g = grading.grade_company(company(**GOOD), YEARS, settings["quality"])
    assert g.passed, g.failures
    # ROE last 5 years: 147/860, 159/930, 171/1000, 185/1080, 200/1160
    expected = (147/860 + 159/930 + 171/1000 + 185/1080 + 200/1160) / 5
    assert abs(g.metrics["avg_roe"] - expected) < 1e-4
    assert g.metrics["debt_to_earnings"] == 1.5


def test_two_loss_years_fail(settings):
    c = dict(GOOD, ni=[100, 108, -5, 126, -1, 147, 159, 171, 185, 200])
    g = grading.grade_company(company(**c), YEARS, settings["quality"])
    assert not g.passed and any("lost money in 2 years" in f for f in g.failures)


def test_one_loss_year_is_allowed(settings):
    c = dict(GOOD, ni=[100, 108, -5, 126, 136, 147, 159, 171, 185, 200])
    assert grading.grade_company(company(**c), YEARS, settings["quality"]).passed


def test_low_roe_fails(settings):
    c = dict(GOOD, equity=[5000] * 10)
    g = grading.grade_company(company(**c), YEARS, settings["quality"])
    assert any("return on equity" in f for f in g.failures)


def test_negative_equity_fails_by_default(settings):
    c = dict(GOOD, equity=[600] * 8 + [-50, -60])
    g = grading.grade_company(company(**c), YEARS, settings["quality"])
    assert any("negative" in f for f in g.failures)


def test_negative_fcf_years(settings):
    c = dict(GOOD, capex=[200, 200, 200, 36, 38, 41, 44, 47, 51, 55])   # 3 negative FCF years
    g = grading.grade_company(company(**c), YEARS, settings["quality"])
    assert g.metrics["negative_fcf_years"] == 3
    assert any("free cash flow negative in 3 years" in f for f in g.failures)


def test_debt_over_four_times_earnings_fails(settings):
    c = dict(GOOD, debt=[801] * 10)    # latest NI is 200 -> limit 800
    g = grading.grade_company(company(**c), YEARS, settings["quality"])
    assert any("long-term debt" in f for f in g.failures)
    c = dict(GOOD, debt=[800] * 10)
    assert grading.grade_company(company(**c), YEARS, settings["quality"]).passed


def test_shrinking_earnings_fail(settings):
    c = dict(GOOD, ni=list(reversed(GOOD["ni"])))
    g = grading.grade_company(company(**c), YEARS, settings["quality"])
    assert any("not growing" in f for f in g.failures)


def test_not_enough_years(settings):
    c = dict(GOOD, ni=[None, None, None] + GOOD["ni"][3:])
    g = grading.grade_company(company(**c), YEARS, settings["quality"])
    assert not g.passed and "only 7 years" in g.failures[0]


def test_eight_years_is_enough(settings):
    c = dict(GOOD, ni=[None, None] + GOOD["ni"][2:])
    assert grading.grade_company(company(**c), YEARS, settings["quality"]).passed


def test_stale_company_fails(settings):
    c = dict(GOOD, ni=GOOD["ni"][:8] + [None, None])
    g = grading.grade_company(company(**c), YEARS, settings["quality"])
    assert any("no net income reported since" in f for f in g.failures)


def test_missing_capex_counts_as_zero(settings):
    c = dict(GOOD, capex=None)
    g = grading.grade_company(company(**c), YEARS, settings["quality"])
    assert g.metrics["fcf_by_year"]["2025"] == 257e6
    q = dict(settings["quality"], treat_missing_capex_as_zero=False)
    g = grading.grade_company(company(**c), YEARS, q)
    assert any("free cash flow data" in f for f in g.failures)


def test_missing_debt_counts_as_zero(settings):
    c = dict(GOOD, debt=None)
    g = grading.grade_company(company(**c), YEARS, settings["quality"])
    assert g.passed and g.metrics["debt_reported"] is False


def test_tiny_revenue_fails(settings):
    c = dict(GOOD, revenue=[50] * 10)
    assert not grading.grade_company(company(**c), YEARS, settings["quality"]).passed


def test_tag_variations_merge_best_tag_first():
    """NetIncomeLoss beats ProfitLoss; the newer revenue tag and the noncurrent debt tag fill in."""
    hist = sec.fetch_market_history(FakeSecClient(), YEARS, Problems())
    steady = hist.companies[101]
    assert steady[2025]["net_income"] == 200e6          # not ProfitLoss's 1e6
    assert steady[2025]["revenue"] == 1990e6            # RevenueFromContractWithCustomer...
    assert steady[2025]["long_term_debt"] == 300e6      # LongTermDebtNoncurrent
    assert steady[2025]["equity"] == 1160e6             # instant CY2025Q4I frame


def test_ticker_map_keeps_first_share_class():
    m = sec.ticker_map(FakeSecClient())
    assert m[101]["ticker"] == "STDY"
    assert 105 not in m
