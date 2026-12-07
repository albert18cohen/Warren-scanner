"""The long market-hours watcher, run against a fake clock."""
from datetime import datetime, timedelta, timezone

from conftest import FakeFinnhub, FakeMassive
from scanner import jobs, notify, watch
from scanner.log import Problems
from test_alerts_and_jobs import weekly


class Clock:
    def __init__(self, start):
        self.now = start

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += timedelta(seconds=seconds)


def test_watch_runs_from_open_to_close(tmp_path, settings, monkeypatch):
    for var in ("GITHUB_TOKEN", "GITHUB_REPOSITORY", "GITHUB_REPOSITORY_OWNER"):
        monkeypatch.delenv(var, raising=False)
    (tmp_path / "data").mkdir()
    weekly(tmp_path, settings)
    sent = []
    monkeypatch.setattr(notify.github_issues, "open_issue", lambda t, b: sent.append(t) or True)
    saves = []
    clock = Clock(datetime(2026, 12, 7, 13, 23, tzinfo=timezone.utc))     # Mon 8:23 AM New York
    done = watch.run_watch(settings, tmp_path / "data", tmp_path, FakeFinnhub(), clock=clock,
                           sleep=clock.sleep, save=lambda m: saves.append(m) or True)
    # Prices 9:25 AM to about 1:58 PM (335 minutes after the 8:23 start), every 10 minutes
    assert 25 <= done["price_checks"] <= 30
    assert clock.now <= datetime(2026, 12, 7, 18, 59, tzinfo=timezone.utc)   # 335 minutes
    assert saves and saves[-1].startswith("Scanner: watcher finished")
    # The second run carries on to the close and sends the 4:30 PM watch email slot.
    clock2 = Clock(clock.now + timedelta(minutes=1))
    done2 = watch.run_watch(settings, tmp_path / "data", tmp_path, FakeFinnhub(), clock=clock2,
                            sleep=clock2.sleep, save=lambda m: True)
    assert done2["price_checks"] >= 13
    assert clock2.now.astimezone(notify.NY).strftime("%H:%M") >= "16:30"


def test_watch_does_nothing_on_holidays(tmp_path, settings):
    christmas = datetime(2026, 12, 25, 15, 0, tzinfo=timezone.utc)
    done = watch.run_watch(settings, tmp_path, tmp_path, FakeFinnhub(), clock=lambda: christmas,
                           sleep=lambda s: None, save=lambda m: True)
    assert sum(done.values()) == 0


def test_watch_keeps_going_when_a_pass_fails(tmp_path, settings, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    (tmp_path / "data").mkdir()
    weekly(tmp_path, settings)
    clock = Clock(datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc))
    broken = FakeFinnhub(fail={"STDY"})
    done = watch.run_watch(settings, tmp_path / "data", tmp_path, broken, clock=clock,
                           sleep=clock.sleep, save=lambda m: True)
    assert done["price_checks"] > 10
    st = notify.load_state(tmp_path / "data")
    assert "SCANNER-intraday|health" in st["active"]


def test_nightly_backup_run_does_nothing_if_already_done(tmp_path, settings):
    (tmp_path / "data").mkdir()
    weekly(tmp_path, settings)
    sat_1am = datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc)
    assert jobs.run_nightly(settings, tmp_path / "data", tmp_path, FakeMassive(), sat_1am, Problems()) is not None
    assert jobs.run_nightly(settings, tmp_path / "data", tmp_path, FakeMassive(), sat_1am, Problems()) is None
    assert jobs.run_nightly(settings, tmp_path / "data", tmp_path, FakeMassive(), sat_1am, Problems(),
                            force=True) is not None
