"""The email rules: few emails, never miss an opportunity."""
from datetime import datetime, timezone

import pytest

from conftest import FakeFinnhub, FakeMassive, FakeSecClient
from scanner import digest, jobs, moat, notify
from scanner.log import Problems
from scanner.storage import read_json

MON_10AM = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)
MON_11AM = datetime(2026, 12, 7, 16, 0, tzinfo=timezone.utc)
MON_440PM = datetime(2026, 12, 7, 21, 40, tzinfo=timezone.utc)
MON_3PM = datetime(2026, 12, 7, 20, 0, tzinfo=timezone.utc)
TUE_10AM = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)
FRI_10AM = datetime(2026, 12, 11, 15, 0, tzinfo=timezone.utc)

STOCK = {"ticker": "ROST", "name": "Ross Stores", "cik": 745732, "intrinsic_value": 93.18, "buy_below": 65.23,
         "metrics": {"years_of_data": 10, "loss_years": 0, "avg_roe_5y": 0.41, "negative_fcf_years": 0,
                     "debt_to_earnings": 1.2},
         "moat": {"score": 84, "label": "strong", "parts": {"roe_level": 1.0, "fcf_steadiness": 1.0,
                                                           "margin_stability": 0.4}, "missing": []}}


def flag(ticker="ROST", reason="below_buy", price=60.0, bb=65.23, **kw):
    f = {"ticker": ticker, "name": f"{ticker} Inc", "reason": reason, "price": price, "buy_below": bb,
         "intrinsic_value": 93.18, "vs_buy_below": round(price / bb - 1, 4), "detail": "test",
         "source": "intraday", "timestamp": "2026-12-07 10:00 EST", "cik": 745732,
         "quality": jobs.flags._quality(STOCK)}
    f.update(kw)
    return f


@pytest.fixture
def sent(monkeypatch, tmp_path):
    for var in ("GITHUB_TOKEN", "GITHUB_REPOSITORY", "GITHUB_REPOSITORY_OWNER"):
        monkeypatch.delenv(var, raising=False)
    out = []
    monkeypatch.setattr(notify.github_issues, "open_issue", lambda t, b: out.append((t, b)) or True)
    return out


def run(tmp_path, flags, when, settings):
    return notify.process_run(tmp_path, [dict(f) for f in flags], when, settings)


def test_two_reasons_for_one_stock_share_a_block(tmp_path, settings, sent):
    run(tmp_path, [], MON_10AM, settings)
    run(tmp_path, [flag("KO", "down_1d", 70), flag("KO", "near_buy", 70)], MON_11AM, settings)
    notify.send_watch_email(tmp_path, MON_3PM, settings)
    body = sent[0][1]
    assert body.count("### KO") == 1 and "- **Also:**" in body
    assert sent[0][0].startswith("Watch list Mon Dec 7: 1 stock dropped or getting close: KO")


def test_tiers():
    assert notify.tier(flag()) == "act_now"
    assert notify.tier(flag(reason="down_1d", price=80)) == "watch"
    assert notify.tier(flag(reason="near_buy", price=70)) == "watch"
    # A drop that is already below buy-below is covered by its own act-now email.
    assert notify.tier(flag(reason="down_1d", price=60)) == "digest"


def test_first_run_is_one_starting_point_email(tmp_path, settings, sent):
    r = run(tmp_path, [flag("ROST"), flag("ADBE"), flag("KO", "down_1d", 80)], MON_10AM, settings)
    assert r["baseline"] and len(sent) == 1
    assert sent[0][0].startswith("Starting point: 2 stocks already at or below buy-below")
    assert r["queued"] == []           # watch items at the start don't email


def test_one_email_per_run_with_all_new_items(tmp_path, settings, sent):
    run(tmp_path, [], MON_10AM, settings)                       # starting point, nothing flagged
    run(tmp_path, [flag("ROST"), flag("ADBE", price=50.0)], MON_11AM, settings)
    assert len(sent) == 1
    title, body = sent[0]
    assert title == "2 stocks at or below buy-below: ADBE, ROST"   # closest to a bargain first
    assert body.index("### ADBE") < body.index("### ROST")
    assert "- **Why:** At or below its buy-below price" in body
    assert "- **Quality:** profitable 10 of 10 years, return on equity 41%" in body
    assert "- **Moat footprint:** 84/100 (strong), a numbers-only proxy" in body
    assert "SEC filings" in body and "ALERTS.md" in body


def test_same_stock_same_reason_never_emails_twice_while_it_lasts(tmp_path, settings, sent):
    run(tmp_path, [], MON_10AM, settings)
    for when in (MON_11AM, MON_3PM, TUE_10AM):
        run(tmp_path, [flag("ROST")], when, settings)
    assert len(sent) == 1


def test_it_emails_again_after_it_resolves_and_comes_back(tmp_path, settings, sent):
    run(tmp_path, [], MON_10AM, settings)
    run(tmp_path, [flag("ROST")], MON_11AM, settings)
    run(tmp_path, [], TUE_10AM, settings)      # gone Tuesday...
    run(tmp_path, [flag("ROST")], FRI_10AM, settings)   # ...and Wednesday, Thursday; back Friday
    assert len(sent) == 2


def test_new_reason_for_same_stock_still_emails(tmp_path, settings, sent):
    run(tmp_path, [], MON_10AM, settings)
    run(tmp_path, [flag("ROST", "near_buy", 70)], MON_11AM, settings)     # watch, no email now
    run(tmp_path, [flag("ROST", "below_buy", 64)], MON_3PM, settings)     # now at buy-below
    assert len(sent) == 1 and sent[0][0].startswith("1 stock at or below buy-below: ROST")


def test_unusually_many_says_so_but_still_sends_everything(tmp_path, settings, sent):
    run(tmp_path, [], MON_10AM, settings)
    run(tmp_path, [flag(f"T{i}") for i in range(9)], MON_11AM, settings)
    assert len(sent) == 1 and "unusually many" in sent[0][1]
    assert sent[0][0].endswith("and 4 more")


def test_watch_items_wait_for_one_daily_email(tmp_path, settings, sent):
    run(tmp_path, [], MON_10AM, settings)
    run(tmp_path, [flag("KO", "down_1d", 80), flag("PEP", "near_buy", 70)], MON_11AM, settings)
    assert sent == []
    assert notify.send_watch_email(tmp_path, MON_10AM, settings) is None    # before noon
    assert notify.send_watch_email(tmp_path, MON_3PM, settings) == 2         # the noon slot
    assert sent[0][0].startswith("Watch list Mon Dec 7: 2 stocks dropped or getting close: PEP, KO")
    assert notify.send_watch_email(tmp_path, MON_3PM, settings) is None      # once per slot
    assert notify.send_watch_email(tmp_path, MON_440PM, settings) == 0       # 4:30 slot: nothing new
    run(tmp_path, [flag("KO", "down_1d", 80)], TUE_10AM, settings)          # still the same drop
    assert notify.send_watch_email(tmp_path, datetime(2026, 12, 8, 21, 40, tzinfo=timezone.utc),
                                   settings) == 0                          # nothing new: no email
    assert len(sent) == 1


def test_emails_off_still_updates_state(tmp_path, settings, sent):
    s = dict(settings, alerts=dict(settings["alerts"], open_github_issues=False))
    run(tmp_path, [], MON_10AM, s)
    run(tmp_path, [flag("ROST")], MON_11AM, s)
    assert sent == []
    assert read_json(tmp_path / "notify_state.json", {})["active"]["ROST|below_buy"]["emailed"] == "off"


def test_failed_send_is_retried_next_run(tmp_path, settings, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    calls = []
    monkeypatch.setattr(notify.github_issues, "open_issue", lambda t, b: calls.append(t) or len(calls) > 1)
    run(tmp_path, [], MON_10AM, settings)
    run(tmp_path, [flag("ROST")], MON_11AM, settings)     # fails
    run(tmp_path, [flag("ROST")], MON_3PM, settings)      # succeeds
    run(tmp_path, [flag("ROST")], TUE_10AM, settings)     # already sent
    assert len(calls) == 2


def test_health_emails_once_until_fixed(tmp_path, settings, sent):
    assert notify.health_failed(tmp_path, "nightly", "Massive returned no prices", MON_10AM, settings)
    assert notify.health_failed(tmp_path, "nightly", "Massive returned no prices", TUE_10AM, settings)
    assert len(sent) == 1 and sent[0][0] == "Scanner problem: nightly check stopped working"
    notify.health_ok(tmp_path, "nightly")
    notify.health_failed(tmp_path, "nightly", "again", FRI_10AM, settings)
    assert len(sent) == 2


def test_notify_job_waits_for_trading_day(tmp_path, settings, sent):
    saturday = datetime(2026, 12, 12, 21, 40, tzinfo=timezone.utc)
    assert jobs.run_notify(settings, tmp_path, saturday) is None


def test_weekly_digest(tmp_path, settings, sent):
    (tmp_path / "data").mkdir()
    jobs.run_weekly(settings, tmp_path / "data", tmp_path, FakeSecClient(), FakeFinnhub(),
                    datetime(2026, 12, 7, 4, 0, tzinfo=timezone.utc), Problems())
    md = (tmp_path / "DIGEST.md").read_text()
    assert "1 companies passed" in md and "first list" in md
    assert len(sent) == 1 and sent[0][0].startswith("Warren weekly digest")   # Sunday 11 PM
    jobs.run_weekly(settings, tmp_path / "data", tmp_path, FakeSecClient(), FakeFinnhub(),
                    datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc), Problems())   # by hand, Tuesday
    assert len(sent) == 1      # DIGEST.md refreshed, no extra email
    # After a nightly run there are prices, and the next digest compares lists.
    jobs.run_nightly(settings, tmp_path / "data", tmp_path, FakeMassive(),
                     datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc), Problems())
    q = read_json(tmp_path / "data" / "quality_list.json", {})
    md2, title, _ = digest.build(tmp_path / "data", q, {"stocks": [{"ticker": "OLD"}]},
                                 datetime(2026, 12, 14, 4, 0, tzinfo=timezone.utc), settings)
    assert "Joined this week (1): STDY" in md2 and "Left this week (1): OLD" in md2
    assert "| STDY |" in md2.split("## Closest to buy-below")[1]


def test_moat_score():
    years = list(range(2016, 2026))
    great = {y: {"net_income": 100 + 10 * i, "equity": 400, "revenue": 1000 + 50 * i,
                 "gross_profit": (1000 + 50 * i) * 0.45, "operating_cash_flow": 130 + 10 * i, "capex": 20}
             for i, y in enumerate(years)}
    m = moat.moat_score(great, years)
    assert m["score"] == 100 and m["label"] == "strong"
    bumpy = {y: {"net_income": [100, 40, 120, 30, 110, 50, 90, 20, 100, 60][i], "equity": 1000,
                 "revenue": 1000, "gross_profit": [300, 200, 350, 150, 320, 180, 330, 120, 300, 250][i],
                 "operating_cash_flow": [50, -10, 60, -20, 40, 10, 30, -5, 20, 10][i]}
             for i, y in enumerate(years)}
    m2 = moat.moat_score(bumpy, years)
    assert m2["label"] == "weak" and m2["score"] < 40
    assert "weak on" in moat.describe(m2)
    no_margin = {y: {k: v for k, v in d.items() if k != "gross_profit"} for y, d in great.items()}
    m3 = moat.moat_score(no_margin, years)
    assert "margin_stability" in m3["missing"] and "no gross-margin data" in moat.describe(m3)


def test_stale_data_emails_once(tmp_path, settings, sent):
    import json
    (tmp_path / "alerts.json").write_text(json.dumps({"nightly": {"price_date": "2026-12-01"}}))
    (tmp_path / "quality_list.json").write_text(json.dumps({"generated_at": "2026-12-06 22:30 EST"}))
    assert jobs.check_staleness(settings, tmp_path, TUE_10AM) == [
        "the nightly check's latest prices are from 2026-12-01"]
    jobs.check_staleness(settings, tmp_path, TUE_10AM)
    assert len(sent) == 1 and "nightly prices" in sent[0][0]
