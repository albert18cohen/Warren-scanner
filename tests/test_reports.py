"""Quarterly results and same-day report reading, on sample data."""
import json
from datetime import datetime, timezone

from conftest import SAMPLE, FakeFinnhub, FakeMassive, FakeSecClient, atom_feed
from scanner import filings, jobs, notify, quarterly, watch
from scanner.log import Problems
from scanner.storage import read_json

SUNDAY_NIGHT = datetime(2026, 12, 7, 4, 0, tzinfo=timezone.utc)
MON_4PM = datetime(2026, 12, 7, 21, 10, tzinfo=timezone.utc)
MON_5PM = datetime(2026, 12, 7, 22, 0, tzinfo=timezone.utc)


def companyfacts(cik=101, q3_ni=(180e6, 150e6), q3_rev=(1.5e9, 1.4e9)):
    """Build a companyfacts file from the sample frames, plus a Q3 2026 10-Q and FY2025 10-K."""
    frames = json.loads((SAMPLE / "sec_frames.json").read_text())
    facts: dict = {}
    for key, payload in frames.items():
        tag, period = key.split("/")
        for d in payload["data"]:
            if d["cik"] == cik:
                e = {"end": d["end"], "val": d["val"], "accn": d["accn"], "fy": int(period[2:6]),
                     "fp": "FY", "form": "10-K", "filed": f"{int(period[2:6]) + 1}-02-20", "frame": period}
                if "start" in d:
                    e["start"] = d["start"]
                facts.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(e)

    def add(tag, start, end, val, accn, form, fy, fp, filed):
        facts.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(
            {"start": start, "end": end, "val": val, "accn": accn, "form": form, "fy": fy, "fp": fp, "filed": filed})

    acc = "0000000101-26-000003"
    for tag, (cur, prior) in (("NetIncomeLoss", q3_ni), ("Revenues", q3_rev)):
        add(tag, "2026-01-01", "2026-09-30", cur, acc, "10-Q", 2026, "Q3", "2026-12-07")
        add(tag, "2025-01-01", "2025-09-30", prior, acc, "10-Q", 2026, "Q3", "2026-12-07")
    return {"cik": cik, "entityName": "Steady Compounder Inc", "facts": {"us-gaap": facts}}


def test_latest_report_ttm_and_change():
    rep = quarterly.latest_report(companyfacts())
    assert rep["form"] == "10-Q" and rep["period_end"] == "2026-09-30" and rep["ytd_days"] == 272
    ni = rep["metrics"]["net_income"]
    assert ni["change"] == 0.2
    fy2025 = next(e["val"] for e in companyfacts()["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"]
                  if e.get("frame") == "CY2025")
    assert ni["ttm"] == fy2025 + 180e6 - 150e6
    assert quarterly.deterioration(rep, {"net_income_drop": 0.25, "revenue_drop": 0.10}) == []
    assert "net income +20%" in quarterly.summary(rep)


def test_deterioration_warnings():
    rep = quarterly.latest_report(companyfacts(q3_ni=(90e6, 150e6), q3_rev=(1.2e9, 1.4e9)))
    w = quarterly.deterioration(rep, {"net_income_drop": 0.25, "revenue_drop": 0.10})
    assert w == ["net income down 40% vs a year earlier (3 quarter(s) so far)",
                 "revenue down 14% vs a year earlier (3 quarter(s) so far)"]
    rep = quarterly.latest_report(companyfacts(q3_ni=(-5e6, 150e6)))
    assert "turned to a loss" in quarterly.deterioration(rep, {"net_income_drop": 0.25, "revenue_drop": 0.10})[0]


def test_annual_history_matches_weekly_frames():
    hist = quarterly.annual_history(companyfacts(), list(range(2016, 2026)))
    assert len(hist) == 10 and hist[2025]["net_income"] > 0 and "equity" in hist[2025]


def test_parse_feed():
    text = atom_feed([("10-Q", 101, "0000000101-26-000003", "STEADY COMPOUNDER INC"),
                      ("8-K", 320193, "0000320193-26-000009", "APPLE INC")])
    got = filings.parse_feed(text)
    assert got[0] == {"form": "10-Q", "cik": 101, "accession": "0000000101-26-000003",
                      "updated": "2026-12-07T16:05:12-05:00", "title": got[0]["title"], "link": got[0]["link"]}
    assert got[1]["cik"] == 320193 and got[0]["link"].endswith("-index.htm")


def setup(tmp_path, settings, monkeypatch, **sec_kw):
    for var in ("GITHUB_TOKEN", "GITHUB_REPOSITORY", "GITHUB_REPOSITORY_OWNER"):
        monkeypatch.delenv(var, raising=False)
    (tmp_path / "data").mkdir()
    jobs.run_weekly(settings, tmp_path / "data", tmp_path, FakeSecClient(), FakeFinnhub(), SUNDAY_NIGHT, Problems())
    sent = []
    monkeypatch.setattr(notify.github_issues, "open_issue", lambda t, b: sent.append((t, b)) or True)
    notify.process_run(tmp_path / "data", [], SUNDAY_NIGHT, settings)      # email starting point
    return sent


def test_first_feed_look_is_a_starting_point(tmp_path, settings, monkeypatch):
    setup(tmp_path, settings, monkeypatch)
    sec = FakeSecClient(feeds={"10-Q": atom_feed([("10-Q", 101, "0000000101-26-000003", "STEADY")])},
                        companyfacts={101: companyfacts()})
    assert jobs.run_filings(settings, tmp_path / "data", tmp_path, sec, MON_4PM, Problems()) == []
    # Seen now, so the next look doesn't report it either.
    assert jobs.run_filings(settings, tmp_path / "data", tmp_path, sec, MON_5PM, Problems()) == []


def test_new_10q_is_read_and_queued_for_the_watch_email(tmp_path, settings, monkeypatch):
    sent = setup(tmp_path, settings, monkeypatch)
    jobs.run_filings(settings, tmp_path / "data", tmp_path, FakeSecClient(), MON_4PM, Problems())   # start
    sec = FakeSecClient(feeds={"10-Q": atom_feed([("10-Q", 101, "0000000101-26-000003", "STEADY"),
                                                  ("10-Q", 999, "0000000999-26-000001", "NOT ON LIST")])},
                        companyfacts={101: companyfacts()})
    found = jobs.run_filings(settings, tmp_path / "data", tmp_path, sec, MON_5PM, Problems())
    assert [f["reason"] for f in found] == ["new_report"]
    assert "net income +20%" in found[0]["detail"]
    stock = read_json(tmp_path / "data" / "quality_list.json", {})["stocks"][0]
    assert "net income +20%" in stock["latest_report"]["summary"]
    assert "STDY" in (tmp_path / "ALERTS.md").read_text()
    assert notify.load_state(tmp_path / "data")["watch_queue"]           # waits for the watch email
    assert sent == []


def test_report_that_breaks_the_grade_is_act_now(tmp_path, settings, monkeypatch):
    sent = setup(tmp_path, settings, monkeypatch)
    jobs.run_filings(settings, tmp_path / "data", tmp_path, FakeSecClient(), MON_4PM, Problems())
    facts = companyfacts(q3_ni=(-50e6, 150e6))
    for e in facts["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"]:
        if e.get("frame") in ("CY2024", "CY2025"):
            e["val"] = -1e6                                                  # two loss years now
    sec = FakeSecClient(feeds={"10-Q": atom_feed([("10-Q", 101, "0000000101-26-000003", "STEADY")])},
                        companyfacts={101: facts})
    found = jobs.run_filings(settings, tmp_path / "data", tmp_path, sec, MON_5PM, Problems())
    assert sorted(f["reason"] for f in found) == ["filing_change", "new_report"]
    assert len(sent) == 1 and "STDY" in sent[0][0]
    assert "no longer passes" in sent[0][1] and "turned to a loss" in sent[0][1]


def test_earnings_8k_needs_item_2_02(tmp_path, settings, monkeypatch):
    setup(tmp_path, settings, monkeypatch)
    jobs.run_filings(settings, tmp_path / "data", tmp_path, FakeSecClient(), MON_4PM, Problems())
    feed = atom_feed([("8-K", 101, "0000000101-26-000010", "STEADY"), ("8-K", 101, "0000000101-26-000011", "STEADY")])
    subs = {101: {"filings": {"recent": {"accessionNumber": ["0000000101-26-000011", "0000000101-26-000010"],
                                         "items": ["5.02", "2.02,9.01"]}}}}
    found = jobs.run_filings(settings, tmp_path / "data", tmp_path,
                             FakeSecClient(feeds={"8-K": feed}, submissions=subs), MON_5PM, Problems())
    assert len(found) == 1 and "earnings press release" in found[0]["detail"]


def test_watcher_reads_reports_and_runs_nightly(tmp_path, settings, monkeypatch):
    setup(tmp_path, settings, monkeypatch)

    class Clock:
        now = datetime(2026, 12, 7, 23, 0, tzinfo=timezone.utc)       # Mon 6 PM New York

        def __call__(self):
            return self.now

        def sleep(self, s):
            from datetime import timedelta
            self.now += timedelta(seconds=s)

    clock = Clock()
    massive = FakeMassive()
    massive.days["2026-12-07"] = massive.days["2026-12-04"]            # Monday's prices
    done = watch.run_watch(settings, tmp_path / "data", tmp_path, FakeFinnhub(), FakeSecClient(), massive,
                           clock=clock, sleep=clock.sleep, save=lambda m: True)
    assert done["nightly"] == 1 and done["filing_checks"] >= 20 and done["price_checks"] == 0
    assert read_json(tmp_path / "data" / "alerts.json", {})["nightly"]["price_date"] == "2026-12-07"
    assert clock.now.astimezone(notify.NY).strftime("%H:%M") >= "22:00"
