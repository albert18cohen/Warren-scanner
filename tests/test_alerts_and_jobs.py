import json
from datetime import datetime, timezone

import pytest

from conftest import FakeFinnhub, FakeMassive, FakeSecClient
from scanner import alerts, jobs, valuation
from scanner.log import Problems, redact
from scanner.storage import read_json

# Sunday Dec 6 2026, 11 PM New York (= Dec 7 04:00 UTC): weekly grading time.
SUNDAY_NIGHT = datetime(2026, 12, 7, 4, 0, tzinfo=timezone.utc)
# Saturday Dec 5 2026, 1 AM New York: nightly run that checks Friday Dec 4.
SATURDAY_1AM = datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc)
# Monday Dec 7 2026, 10:00 AM New York.
MONDAY_10AM = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for var in ("GITHUB_TOKEN", "GITHUB_REPOSITORY", "GITHUB_REPOSITORY_OWNER"):
        monkeypatch.delenv(var, raising=False)
    (tmp_path / "data").mkdir()
    return tmp_path


def weekly(repo, settings, **kw):
    return jobs.run_weekly(settings, repo / "data", repo, kw.get("sec", FakeSecClient()),
                           kw.get("finnhub", FakeFinnhub()), SUNDAY_NIGHT, kw.get("problems", Problems()))


def test_weekly_end_to_end(repo, settings):
    out = weekly(repo, settings)
    saved = read_json(repo / "data" / "quality_list.json", {})
    assert saved["fiscal_years"] == [2016, 2025]
    assert [s["ticker"] for s in saved["stocks"]] == ["STDY"]
    s = saved["stocks"][0]
    assert s["industry"] == "Industrial Machinery"
    assert s["week52_high"] == 75.5
    assert s["shares_outstanding"] == 100_000_000
    fcf = {int(y): v for y, v in s["fcf_by_year"].items()}
    expected = valuation.value_company(fcf, fcf, 100e6, settings["valuation"])
    assert s["intrinsic_value"] == expected.intrinsic_value_per_share
    assert s["buy_below"] == expected.buy_below
    assert out["companies_graded"] == 3      # BMPY, LEVR and STDY have enough years; YUNG doesn't
    near = read_json(repo / "data" / "near_misses.json", {})
    assert {n["ticker"] for n in near["stocks"]} == {"BMPY", "LEVR"}


def test_weekly_keeps_going_when_finnhub_fails(repo, settings):
    problems = Problems()
    weekly(repo, settings, finnhub=FakeFinnhub(fail={"STDY"}), problems=problems)
    s = read_json(repo / "data" / "quality_list.json", {})["stocks"][0]
    assert s["intrinsic_value"] is None          # no share count from Finnhub or SEC sample
    assert any("Finnhub" in p for p in problems.items)


def test_weekly_stops_without_overwriting_when_sec_is_down(repo, settings):
    (repo / "data" / "quality_list.json").write_text(json.dumps({"stocks": [{"ticker": "OLD"}]}))
    with pytest.raises(jobs.JobFailed):
        weekly(repo, settings, sec=FakeSecClient(fail_tags={"NetIncomeLoss", "ProfitLoss",
                                                            "NetIncomeLossAvailableToCommonStockholdersBasic"}))
    assert read_json(repo / "data" / "quality_list.json", {})["stocks"][0]["ticker"] == "OLD"


def test_weekly_keeps_going_when_one_tag_fails(repo, settings):
    problems = Problems()
    weekly(repo, settings, sec=FakeSecClient(fail_tags={"SalesRevenueNet"}), problems=problems)
    assert read_json(repo / "data" / "quality_list.json", {})["count"] == 1
    assert len(problems.items) == 10      # one per year for the failing tag


def test_nightly_end_to_end(repo, settings):
    weekly(repo, settings)
    massive = FakeMassive()
    new = jobs.run_nightly(settings, repo / "data", repo, massive, SATURDAY_1AM, Problems())
    assert massive.requested == ["2026-12-04", "2026-12-03", "2026-11-04"]
    assert sorted(f["reason"] for f in new) == ["down_1d", "down_1m"]   # 30 vs 34, 30 vs 40
    md = (repo / "ALERTS.md").read_text()
    assert "STDY" in md and "Down sharply in one day" in md and "prices from 2026-12-04" in md
    data = read_json(repo / "data" / "alerts.json", {})
    assert len(data["nightly"]["flags"]) == 2


def test_nightly_steps_back_when_day_not_ready(repo, settings):
    weekly(repo, settings)
    massive = FakeMassive(not_ready={"2026-12-07"})
    # Monday 9 PM New York: Monday's bars "not ready" -> uses Friday Dec 4
    when = datetime(2026, 12, 8, 2, 0, tzinfo=timezone.utc)
    jobs.run_nightly(settings, repo / "data", repo, massive, when, Problems())
    assert massive.requested[:2] == ["2026-12-07", "2026-12-04"]


def test_same_alert_only_once_per_day(repo, settings, monkeypatch):
    weekly(repo, settings)
    opened = []
    monkeypatch.setattr(alerts.github_issues, "open_issue", lambda t, b: opened.append(t) or True)
    first = jobs.run_nightly(settings, repo / "data", repo, FakeMassive(), SATURDAY_1AM, Problems())
    second = jobs.run_nightly(settings, repo / "data", repo, FakeMassive(), SATURDAY_1AM, Problems())
    assert len(first) == 2 and second == [] and len(opened) == 2
    # Still listed as current flags in ALERTS.md on the second run
    assert len(read_json(repo / "data" / "alerts.json", {})["nightly"]["flags"]) == 2


def test_issue_limit_per_run(repo, settings, monkeypatch):
    weekly(repo, settings)
    opened = []
    monkeypatch.setattr(alerts.github_issues, "open_issue", lambda t, b: opened.append(t) or True)
    settings = dict(settings, alerts=dict(settings["alerts"], max_issues_per_run=1))
    jobs.run_nightly(settings, repo / "data", repo, FakeMassive(), SATURDAY_1AM, Problems())
    assert len(opened) == 1
    hist = read_json(repo / "data" / "alert_history.json", {})
    assert len(hist["2026-12-05"]) == 1     # the other one will be retried next run


def test_intraday_end_to_end(repo, settings):
    weekly(repo, settings)
    new = jobs.run_intraday(settings, repo / "data", repo, FakeFinnhub(), MONDAY_10AM, Problems())
    assert sorted(f["reason"] for f in new) == ["below_buy", "down_1d"]     # $21.00, -12.1%
    assert "intraday" in (repo / "ALERTS.md").read_text()


def test_intraday_skips_when_market_closed(repo, settings):
    weekly(repo, settings)
    saturday = datetime(2026, 12, 5, 16, 0, tzinfo=timezone.utc)
    assert jobs.run_intraday(settings, repo / "data", repo, FakeFinnhub(), saturday, Problems()) is None
    assert not (repo / "ALERTS.md").exists()
    assert jobs.run_intraday(settings, repo / "data", repo, FakeFinnhub(), saturday, Problems(), force=True)


def test_intraday_needs_quality_list(repo, settings):
    with pytest.raises(jobs.JobFailed):
        jobs.run_intraday(settings, repo / "data", repo, FakeFinnhub(), MONDAY_10AM, Problems())


def test_empty_alerts_render(repo):
    md = alerts.render_markdown({})
    assert "No current flags" in md and "has not run yet" in md


def test_issue_text(repo):
    from scanner import github_issues
    f = {"ticker": "STDY", "name": "Steady", "price": 21.0, "buy_below": 26.5, "intrinsic_value": 37.9,
         "discount_to_value": 0.446, "reason": "below_buy", "detail": "trading at $21.00"}
    assert github_issues.issue_title(f).startswith("Warren alert: STDY")
    body = github_issues.issue_body(f, "intraday", "2026-12-07 10:00 EST", "albert")
    assert "@albert" in body and "not a recommendation" in body


def test_keys_never_logged(monkeypatch):
    monkeypatch.setenv("FINNHUB_API_KEY", "supersecretkey123")
    text = redact("GET https://finnhub.io/api/v1/quote?symbol=X&token=supersecretkey123 failed")
    assert "supersecretkey123" not in text
    assert "apiKey=***" in redact("https://api.massive.com/x?adjusted=true&apiKey=abc123")
