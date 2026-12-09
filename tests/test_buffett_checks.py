"""Buffett's five extra number tests, the nightly grading and the weekly digest."""
from datetime import datetime, timezone

import pytest

from conftest import FakeFinnhub, FakeSecClient
from scanner import digest, financials, grading, jobs, moat, notify, quarterly
from scanner.flags import _quality
from scanner.log import Problems
from scanner.storage import read_json

YEARS = list(range(2016, 2026))


@pytest.fixture
def sent(monkeypatch):
    for var in ("GITHUB_TOKEN", "GITHUB_REPOSITORY", "GITHUB_REPOSITORY_OWNER"):
        monkeypatch.delenv(var, raising=False)
    out = []
    monkeypatch.setattr(notify.github_issues, "open_issue", lambda t, b: out.append((t, b)) or True)
    return out


def company(**over):
    """A company that passes everything, in millions. Pass lists to override a metric."""
    base = dict(
        net_income=[100, 108, 117, 126, 136, 147, 159, 171, 185, 200],
        equity=[600, 640, 690, 740, 800, 860, 930, 1000, 1080, 1160],
        operating_cash_flow=[130, 140, 150, 162, 175, 189, 204, 220, 238, 257],
        capex=[30, 32, 34, 36, 38, 41, 44, 47, 51, 55],
        long_term_debt=[300] * 10,
        revenue=[1000, 1080, 1160, 1250, 1350, 1460, 1580, 1700, 1840, 1990],
        operating_income=[150, 162, 174, 188, 203, 219, 237, 255, 276, 299],
        diluted_shares=[100, 100, 99, 99, 98, 98, 97, 97, 96, 96],
        dividends=[40] * 10,
        public_float=[None] * 4 + [2000] + [None] * 4 + [3000],
    )
    base.update(over)
    h = {}
    for i, y in enumerate(YEARS):
        h[y] = {k: v[i] * 1e6 for k, v in base.items() if v is not None and v[i] is not None}
    return h


def grade(settings, **over):
    return grading.grade_company(company(**over), YEARS, settings["quality"])


def status(g):
    return {k: c["status"] for k, c in g.metrics["buffett_checks"].items()}


def test_good_company_passes_all_five(settings):
    g = grade(settings)
    assert g.passed, g.failures
    assert set(status(g).values()) == {"pass"}


def test_profits_that_dont_turn_into_cash_fail(settings):
    g = grade(settings, operating_cash_flow=[70, 75, 80, 85, 90, 95, 100, 105, 110, 115],
              capex=[10] * 10)
    assert not g.passed and g.codes == ["accruals"]
    assert "cash from operations was only 64% of reported net income" in g.failures[0]


def test_capital_hungry_business_fails_even_with_positive_free_cash_flow(settings):
    g = grade(settings, capex=[100, 105, 112, 120, 130, 140, 150, 165, 180, 195])
    assert g.metrics["negative_fcf_years"] == 0          # the old test is happy...
    assert not g.passed and g.codes == ["capex_heavy"]   # ...the new one isn't
    assert "capital spending took 75%" in g.failures[0]


def test_dilution_fails_and_buybacks_pass(settings):
    g = grade(settings, diluted_shares=[round(100 * 1.04 ** i, 2) for i in range(10)])
    assert g.codes == ["dilution"] and "grew 4.0% a year" in g.failures[0]
    g = grade(settings, diluted_shares=[round(100 * 0.97 ** i, 2) for i in range(10)])
    assert g.passed and "shrank 3.0% a year" in g.metrics["buffett_checks"]["share_count"]["text"]


def test_splits_are_not_dilution(settings):
    # A 10-for-1 split in 2021 that SEC's older years don't reflect, and a 1-for-5 reverse split.
    g = grade(settings, diluted_shares=[100, 100, 100, 100, 100, 1000, 1000, 1000, 200, 200])
    assert g.passed, g.failures
    assert "skipped 2021, 2024 as likely stock splits" in g.metrics["buffett_checks"]["share_count"]["text"]


def test_missing_data_never_fails(settings):
    g = grade(settings, diluted_shares=None, public_float=None, operating_income=None, dividends=None)
    assert g.passed, g.failures
    st = status(g)
    assert st["share_count"] == "no data" and st["dollar_test"] == "no data"
    assert st["steady_margins"] == "pass"     # falls back to the net margin
    assert "net margin" in g.metrics["buffett_checks"]["steady_margins"]["text"]


def test_dollar_test_is_a_signal_not_a_fail(settings):
    # Market value rose $200M while the company kept $862M - $200M = $662M of earnings.
    g = grade(settings, public_float=[None] * 4 + [2000] + [None] * 4 + [2200])
    assert g.passed
    c = g.metrics["buffett_checks"]["dollar_test"]
    assert c["status"] == "warn" and c["value"] == round(200 / 662, 2)
    # Paying out everything leaves nothing retained to judge.
    g = grade(settings, dividends=[250] * 10)
    assert g.metrics["buffett_checks"]["dollar_test"]["status"] == "not used"


def test_unsteady_or_shrinking_margins_warn_but_pass(settings):
    swing = [x * r for x, r in zip([1000, 1080, 1160, 1250, 1350, 1460, 1580, 1700, 1840, 1990],
                                   [0.25, 0.05, 0.22, 0.04, 0.24, 0.06, 0.20, 0.05, 0.23, 0.08])]
    g = grade(settings, operating_income=swing)
    assert g.passed and status(g)["steady_margins"] == "warn"
    assert "operating margin swung" in g.metrics["buffett_checks"]["steady_margins"]["text"]
    shrink = [x * r for x, r in zip([1000, 1080, 1160, 1250, 1350, 1460, 1580, 1700, 1840, 1990],
                                    [0.20, 0.20, 0.19, 0.18, 0.17, 0.16, 0.15, 0.14, 0.13, 0.12])]
    g = grade(settings, operating_income=shrink)
    assert g.passed and "operating margin fell from 19.7% to 13.0%" in \
        g.metrics["buffett_checks"]["steady_margins"]["text"]


def test_warnings_show_in_emails(settings):
    g = grade(settings, public_float=[None] * 4 + [2000] + [None] * 4 + [2200])
    stock = {"metrics": {"years_of_data": 10, "loss_years": 0}, "buffett_checks": g.metrics["buffett_checks"]}
    line = notify._quality_line(_quality(stock))
    assert "Worth a look: each $1 retained in 2021-2025 added $0.30 of market value" in line


def test_banks_skip_cash_and_spending_tests_but_not_dilution(settings):
    bank = {y: {"net_income": (80 + 5 * i) * 1e6, "equity": (500 + 30 * i) * 1e6, "assets": 5000e6,
                "operating_cash_flow": -900e6, "diluted_shares": 100e6}
            for i, y in enumerate(YEARS)}
    q, f = settings["quality"], settings["financials"]
    g = financials.grade_financial(bank, YEARS, "bank", q, f)
    assert g.passed, g.failures
    assert status(g)["honest_earnings"] == "not used" and status(g)["light_spending"] == "not used"
    for i, y in enumerate(YEARS):
        bank[y]["diluted_shares"] = 100e6 * 1.05 ** i
    g = financials.grade_financial(bank, YEARS, "bank", q, f)
    assert not g.passed and g.codes == ["dilution"]
    # On the ordinary rules, failing the cash test still sends a bank to its own rules.
    assert {"accruals", "capex_heavy"} <= jobs.FINANCIAL_EXCUSED


def test_moat_footprint_scores_light_spending_and_operating_margin():
    years = YEARS
    light = company()
    m = moat.moat_score(light, years)
    assert m["parts"]["light_capex"] == 1.0 and m["parts"]["op_margin_stability"] == 1.0
    heavy = company(capex=[100, 105, 112, 120, 130, 140, 150, 165, 180, 195])
    assert moat.moat_score(heavy, years)["parts"]["light_capex"] < 0.2
    bank = moat.moat_score(light, years, financial=True)
    assert "light_capex" not in bank["parts"] and "light_capex" not in bank["missing"]


def test_regrade_after_a_report_reads_the_new_fields():
    facts = {"facts": {
        "us-gaap": {"WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": [
            {"frame": "CY2024", "val": 97e6}, {"frame": "CY2025", "val": 96e6}]}}},
        "dei": {"EntityPublicFloat": {"units": {"USD": [{"frame": "CY2025Q2I", "val": 3e9}]}}}}}
    h = quarterly.annual_history(facts, YEARS)
    assert h[2025]["diluted_shares"] == 96e6 and h[2025]["public_float"] == 3e9


# --------------------------------------------------------------------------- schedule
def run(tmp_path, settings, when):
    (tmp_path / "data").mkdir(exist_ok=True)
    jobs.run_weekly(settings, tmp_path / "data", tmp_path, FakeSecClient(), FakeFinnhub(), when, Problems())


def test_weeknight_grading_sends_no_digest(tmp_path, settings, sent):
    run(tmp_path, settings, datetime(2026, 12, 10, 4, 0, tzinfo=timezone.utc))    # Wed 11 PM New York
    assert read_json(tmp_path / "data" / "quality_list.json", {})["count"] == 1
    assert not (tmp_path / "DIGEST.md").exists() and sent == []


def test_digest_goes_once_a_week_and_compares_with_last_sundays_list(tmp_path, settings, sent):
    data = tmp_path / "data"
    data.mkdir()
    # Last Sunday's digest listed OLD and STDY.
    (data / digest.STATE).write_text('{"week_of": "2026-12-06", "baseline": [], "tickers": ["OLD", "STDY"], '
                                     '"emailed": true}')
    for day in (8, 9, 10, 11, 12, 13):        # every night of the week
        run(tmp_path, settings, datetime(2026, 12, day, 4, 0, tzinfo=timezone.utc))
    assert sent == []
    run(tmp_path, settings, datetime(2026, 12, 14, 5, 30, tzinfo=timezone.utc))   # Mon 12:30 AM New York: a late Sunday-night run
    assert len(sent) == 1
    md = (tmp_path / "DIGEST.md").read_text()
    assert "Left this week (1): OLD" in md and "Joined this week (0): none" in md
    run(tmp_path, settings, datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc))    # rerun by hand
    assert len(sent) == 1
    assert "Left this week (1): OLD" in (tmp_path / "DIGEST.md").read_text()


def test_late_sunday_run_after_midnight_still_sends_the_digest():
    assert str(digest.digest_sunday(datetime(2026, 12, 14, 7, 30, tzinfo=timezone.utc))) == "2026-12-13"
    assert digest.digest_sunday(datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)) is None
    assert digest.digest_sunday(datetime(2026, 12, 12, 4, 0, tzinfo=timezone.utc)) is None


def test_stale_list_warning_after_three_days(tmp_path, settings, sent):
    (tmp_path / "quality_list.json").write_text('{"generated_at": "2026-12-05 22:20 EST", "stocks": []}')
    msgs = jobs.check_staleness(settings, tmp_path, datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc))
    assert any("last graded 2026-12-05" in m for m in msgs)
