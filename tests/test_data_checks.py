"""Rules that keep bad data and ill-fitting valuations out of the alerts."""
from datetime import datetime, timezone

from conftest import FakeFinnhub, FakeSecClient
from scanner import grading, jobs, sec
from scanner.log import Problems
from scanner.storage import read_json

YEARS = list(range(2016, 2026))


def good_company(override=None):
    h = {y: {"net_income": 100.0 + 10 * i, "revenue": 1000.0 + 50 * i, "operating_cash_flow": 150.0 + 10 * i,
             "capex": 30.0, "equity": 500.0, "long_term_debt": 100.0} for i, y in enumerate(YEARS)}
    for y, vals in (override or {}).items():
        h[y].update(vals)
    return h


def test_scale_error_is_rejected(settings):
    h = good_company({2022: {"net_income": 16.3e9}})      # like a figure filed in the wrong units
    g = grading.grade_company(h, YEARS, settings["quality"])
    assert not g.passed and "data looks wrong" in g.failures[0]


def test_roe_capped_per_year(settings):
    # Equity nearly wiped out by buybacks in two years: ROE 2000% each, capped at 100%.
    h = good_company({2024: {"equity": 10.0}, 2025: {"equity": 10.0}})
    g = grading.grade_company(h, YEARS, settings["quality"])
    assert g.metrics["avg_roe"] <= 1.0
    q = dict(settings["quality"], max_roe_per_year=float("inf"))
    assert grading.grade_company(h, YEARS, q).metrics["avg_roe"] > 5


def test_parse_submissions():
    bank = {"sic": "6022", "sicDescription": "State commercial banks",
            "filings": {"recent": {"form": ["8-K", "10-Q", "10-K"], "filingDate": ["2026-11-01", "2026-10-30", "2026-02-20"]}}}
    p = sec.parse_submissions(bank)
    assert p["financial"] and not p["foreign_filer"] and p["sic"] == 6022
    adr = {"sic": "5961", "filings": {"recent": {"form": ["6-K", "20-F"], "filingDate": ["2026-11-20", "2026-04-20"]}}}
    p = sec.parse_submissions(adr)
    assert p["foreign_filer"] and not p["financial"]
    assert sec.is_financial(6798) and sec.is_financial(6331) and not sec.is_financial(5961)


def weekly(tmp_path, submissions):
    (tmp_path / "data").mkdir(exist_ok=True)
    jobs.run_weekly(load(), tmp_path / "data", tmp_path, FakeSecClient(submissions=submissions), FakeFinnhub(),
                    datetime(2026, 12, 7, 4, 0, tzinfo=timezone.utc), Problems())
    return read_json(tmp_path / "data" / "quality_list.json", {})["stocks"][0]


def load():
    from conftest import test_settings
    return test_settings()


def test_reits_get_no_buy_below(tmp_path):
    s = weekly(tmp_path, {101: {"sic": "6798", "sicDescription": "Real estate investment trusts",
                               "filings": {"recent": {"form": ["10-K"], "filingDate": ["2026-02-20"]}}}})
    assert s["financial"] and s["buy_below"] is None and "Financial company" in s["valuation_note"]


def test_insurer_is_graded_and_valued_on_its_own_rules(tmp_path):
    s = weekly(tmp_path, {101: {"sic": "6331", "sicDescription": "Fire, marine & casualty insurance",
                               "filings": {"recent": {"form": ["10-K"], "filingDate": ["2026-02-20"]}}}})
    assert s["financial_kind"] == "insurer" and s["metrics"]["rules"] == "financial (insurer)"
    assert s["buy_below"] and s["valuation_note"] is None


def bank(override=None):
    """A steady bank: ROE about 13% (below the ordinary 15% bar), negative free cash flow
    (loan growth shows up as investing outflows), big 'debt', growing book value."""
    h = {}
    for i, y in enumerate(YEARS):
        eq = 1000.0 * 1.06 ** i
        h[y] = {"net_income": eq * 0.13, "equity": eq, "assets": eq * 10,
                "operating_cash_flow": -50.0, "capex": 10.0, "long_term_debt": eq * 3}
    for y, vals in (override or {}).items():
        h[y].update(vals)
    return h


def test_bank_fails_ordinary_tests_only_on_excused_ones(settings):
    g = grading.grade_company(bank(), YEARS, settings["quality"])
    assert not g.passed and set(g.codes) <= jobs.FINANCIAL_EXCUSED


def test_bank_passes_financial_rules_and_gets_valued(settings):
    from scanner import financials
    f = settings["financials"]
    g = financials.grade_financial(bank(), YEARS, "bank", settings["quality"], f)
    assert g.passed, g.failures
    assert g.metrics["equity_to_assets"] == 0.1 and g.metrics["book_value_growth"] > 0.05
    ni = {int(y): v for y, v in g.metrics["net_income_by_year"].items()}
    val = financials.value_financial(ni, 100.0, settings["valuation"], f)
    assert val.growth_used <= f["max_growth_rate"] and val.buy_below < val.intrinsic_value_per_share
    from scanner import moat
    m = moat.moat_score(bank(), YEARS, financial=True)
    assert "fcf_steadiness" not in m["parts"] and m["parts"]["roe_level"] == 0.5


def test_financial_rules_catch_weak_banks(settings):
    from scanner import financials
    f, q = settings["financials"], settings["quality"]
    # Too leveraged: equity only 4% of assets.
    thin = bank({y: {"assets": 25000.0 * 1.06 ** i} for i, y in enumerate(YEARS)})
    g = financials.grade_financial(thin, YEARS, "bank", q, f)
    assert "leverage" in g.codes
    # 4% is below the brokers' 5% bar too.
    assert "leverage" in financials.grade_financial(thin, YEARS, "broker", q, f).codes
    # Returns only good in a few years.
    lumpy = bank({y: {"net_income": 20.0} for y in YEARS[:4]})
    assert "roe_consistency" in financials.grade_financial(lumpy, YEARS, "bank", q, f).codes
    # Book value shrinking.
    shrink = bank({y: {"equity": 2000.0 - 50 * i, "assets": (2000.0 - 50 * i) * 10}
                   for i, y in enumerate(YEARS)})
    assert "book_growth" in financials.grade_financial(shrink, YEARS, "bank", q, f).codes


def test_foreign_filers_get_no_buy_below(tmp_path):
    s = weekly(tmp_path, {101: {"sic": "5961", "filings": {"recent": {"form": ["20-F"], "filingDate": ["2026-04-20"]}}}})
    assert s["foreign_filer"] and s["buy_below"] is None and "Foreign filer" in s["valuation_note"]


def test_normal_company_keeps_buy_below_and_gets_moat(tmp_path):
    s = weekly(tmp_path, {101: {"sic": "3560", "filings": {"recent": {"form": ["10-K"], "filingDate": ["2026-02-20"]}}}})
    assert s["buy_below"] and s["valuation_note"] is None
    assert s["moat"]["score"] is not None


def test_health_checks_refuse_silent_empties(tmp_path, settings):
    import json
    import pytest
    from conftest import FakeMassive
    (tmp_path / "data").mkdir()
    real = dict(settings, health=dict(settings["health"], min_companies_per_year=1000))
    with pytest.raises(jobs.JobFailed, match="too few companies"):
        jobs.run_weekly(real, tmp_path / "data", tmp_path, FakeSecClient(), FakeFinnhub(),
                        datetime(2026, 12, 7, 4, 0, tzinfo=timezone.utc), Problems())
    # A quality list that would collapse from 100 to 1 is not saved.
    (tmp_path / "data" / "quality_list.json").write_text(json.dumps({"count": 100, "stocks": []}))
    with pytest.raises(jobs.JobFailed, match="shrink"):
        jobs.run_weekly(settings, tmp_path / "data", tmp_path, FakeSecClient(), FakeFinnhub(),
                        datetime(2026, 12, 7, 4, 0, tzinfo=timezone.utc), Problems())
    assert read_json(tmp_path / "data" / "quality_list.json", {})["count"] == 100
    # Massive returning a handful of prices is treated as broken, not as "no drops".
    (tmp_path / "data" / "quality_list.json").unlink()
    jobs.run_weekly(settings, tmp_path / "data", tmp_path, FakeSecClient(), FakeFinnhub(),
                    datetime(2026, 12, 7, 4, 0, tzinfo=timezone.utc), Problems())
    real = dict(settings, health=dict(settings["health"], min_massive_tickers=3000))
    with pytest.raises(jobs.JobFailed, match="incomplete"):
        jobs.run_nightly(real, tmp_path / "data", tmp_path, FakeMassive(),
                         datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc), Problems())
