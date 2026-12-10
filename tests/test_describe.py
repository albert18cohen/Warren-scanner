"""The plain 'What it does' sentence on every stock in the emails, the digest and ALERTS.md."""
from datetime import date, datetime, timezone

import pytest

from scanner import alerts, describe, digest, jobs, notify
from scanner.http import HttpError
from scanner.log import Problems
from scanner.storage import read_json, write_json

MON_10AM = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)
MON_11AM = datetime(2026, 12, 7, 16, 0, tzinfo=timezone.utc)
MON_3PM = datetime(2026, 12, 7, 20, 0, tzinfo=timezone.utc)


@pytest.fixture
def sent(monkeypatch):
    for var in ("GITHUB_TOKEN", "GITHUB_REPOSITORY", "GITHUB_REPOSITORY_OWNER"):
        monkeypatch.delenv(var, raising=False)
    out = []
    monkeypatch.setattr(notify.github_issues, "open_issue", lambda t, b: out.append((t, b)) or True)
    return out


def flag(ticker, reason="below_buy", price=60.0, bb=65.0):
    return {"ticker": ticker, "name": f"{ticker} Inc", "reason": reason, "price": price, "buy_below": bb,
            "intrinsic_value": 93.0, "vs_buy_below": round(price / bb - 1, 4), "detail": "test",
            "source": "intraday", "timestamp": "2026-12-07 10:00 EST", "cik": 1}


class FakeProfiles:
    def __init__(self, texts):
        self.texts, self.asked = texts, []

    def ticker_description(self, t):
        self.asked.append(t)
        if t not in self.texts:
            raise HttpError("Massive: HTTP 404", 404)
        return self.texts[t]


def test_hand_written_lines_are_short_plain_sentences():
    mine = describe.curated()
    assert len(mine) >= 250      # the whole quality list of Dec 10, 2026
    for t, text in mine.items():
        assert len(text.split()) <= 25, t
        assert text.endswith("."), t
    assert mine["ZTS"] == "Makes medicines and vaccines for pets and farm animals."


def test_act_now_email_says_what_the_business_does(tmp_path, settings, sent):
    notify.process_run(tmp_path, [], MON_10AM, settings)
    notify.process_run(tmp_path, [flag("ZTS")], MON_11AM, settings)
    body = sent[0][1]
    assert "- **What it does:** Makes medicines and vaccines for pets and farm animals." in body
    # It comes first, right under the stock's name.
    assert body.index("What it does") < body.index("**Why:**")


def test_watch_email_uses_the_cache_for_companies_not_written_by_hand(tmp_path, settings, sent):
    write_json(tmp_path / "descriptions.json",
               {"NEWCO": {"text": "Makes widgets.", "source": "massive", "as_of": "2026-12-01"}})
    notify.process_run(tmp_path, [], MON_10AM, settings)
    notify.process_run(tmp_path, [flag("NEWCO", "down_1d", 80), flag("KO", "near_buy", 70)], MON_11AM, settings)
    notify.send_watch_email(tmp_path, MON_3PM, settings)
    body = sent[0][1]
    assert "- **What it does:** Makes widgets." in body
    assert "- **What it does:** Makes Coca-Cola" in body


def test_hand_written_line_wins_over_the_cache(tmp_path):
    write_json(tmp_path / "descriptions.json", {"KO": {"text": "Something else.", "source": "massive"}})
    assert describe.load(tmp_path)["KO"].startswith("Makes Coca-Cola")


def test_no_line_when_nothing_is_known(tmp_path, settings, sent):
    notify.process_run(tmp_path, [], MON_10AM, settings)
    notify.process_run(tmp_path, [flag("UNKNOWN")], MON_11AM, settings)
    assert "What it does" not in sent[0][1]


def test_first_sentence_and_shortening():
    text = ("Zoetis Inc. is the world's largest producer of medicine and vaccinations for pets and "
            "livestock. The company was spun off from Pfizer in 2013.")
    assert describe.shorten(text) == ("Zoetis Inc. is the world's largest producer of medicine and "
                                      "vaccinations for pets and livestock.")
    assert describe.first_sentence("Sells to the U.S. Army. More.") == "Sells to the U.S. Army."
    long = "Acme makes " + ", ".join(f"thing {i}" for i in range(30)) + " for everyone."
    short = describe.shorten(long, max_words=20)
    assert len(short.split()) <= 20 and short.endswith(".")
    assert describe.shorten("no full stop here") == "no full stop here."


def test_sec_industry_in_plain_words():
    assert describe.plain_industry("Retail-Family Clothing Stores") == "family clothing stores"
    assert describe.plain_industry("Services-Business Services, NEC") == "business services"
    assert describe.plain_industry("Soap, Detergents, Cleang Preparations, Perfumes, Cosmetics") == \
        "soap, detergents, cleaning preparations, perfumes, cosmetics"
    assert describe.plain_industry("Steel Works, Blast Furnaces & Rolling Mills (Coke Ovens)") == \
        "steel works, blast furnaces and rolling mills"
    assert describe.industry_sentence({"sic_description": "Retail-Grocery Stores"}) == \
        "Industry (from SEC): grocery stores."


def test_nightly_refresh_asks_massive_once_and_falls_back_to_sec(tmp_path, settings):
    stocks = [{"ticker": "ZTS", "sic_description": "Pharmaceutical Preparations"},
              {"ticker": "NEWCO", "sic_description": "Retail-Grocery Stores"},
              {"ticker": "NOPROF", "sic_description": "Retail-Grocery Stores"}]
    fake = FakeProfiles({"NEWCO": "NewCo runs grocery stores in Ohio. It was founded in 1950."})
    today = date(2026, 12, 7)
    describe.refresh(tmp_path, stocks, fake, settings, Problems(), today)
    cache = read_json(tmp_path / "descriptions.json", {})
    assert fake.asked == ["NEWCO", "NOPROF"]           # hand-written ZTS is never asked about
    assert cache["NEWCO"] == {"text": "NewCo runs grocery stores in Ohio.", "source": "massive",
                              "as_of": "2026-12-07"}
    assert cache["NOPROF"]["text"] == "Industry (from SEC): grocery stores."
    # The next night: nothing is asked again (found, or tried less than a month ago).
    describe.refresh(tmp_path, stocks, fake, settings, Problems(), date(2026, 12, 8))
    assert fake.asked == ["NEWCO", "NOPROF"]
    # A month later, the one Massive didn't know is asked again.
    describe.refresh(tmp_path, stocks, fake, settings, Problems(), date(2027, 1, 10))
    assert fake.asked == ["NEWCO", "NOPROF", "NOPROF"]


def test_nightly_refresh_respects_the_nightly_cap_and_works_without_massive(tmp_path, settings):
    settings["descriptions"]["max_fetch_per_run"] = 2
    stocks = [{"ticker": f"T{i}", "sic_description": "Retail-Grocery Stores"} for i in range(5)]
    fake = FakeProfiles({f"T{i}": f"T{i} sells food." for i in range(5)})
    describe.refresh(tmp_path, stocks, fake, settings, Problems(), date(2026, 12, 7))
    cache = read_json(tmp_path / "descriptions.json", {})
    assert len(fake.asked) == 2 and cache["T4"]["source"] == "sec_industry"
    describe.refresh(tmp_path, stocks, fake, settings, Problems(), date(2026, 12, 8))
    assert len(fake.asked) == 4
    describe.refresh(tmp_path / "x", stocks, None, settings, Problems(), date(2026, 12, 8))
    assert read_json(tmp_path / "x" / "descriptions.json", {})["T0"]["source"] == "sec_industry"


def test_a_massive_error_is_noted_not_fatal(tmp_path, settings):
    class Broken:
        def ticker_description(self, t):
            raise HttpError("Massive: HTTP 500", 500)
    p = Problems()
    describe.refresh(tmp_path, [{"ticker": "NEWCO", "sic_description": "Retail-Grocery Stores"}],
                     Broken(), settings, p, date(2026, 12, 7))
    assert any("NEWCO" in x for x in p.items)
    assert read_json(tmp_path / "descriptions.json", {})["NEWCO"]["source"] == "sec_industry"


def test_digest_and_alerts_show_what_it_does(tmp_path, settings):
    write_json(tmp_path / "prices.json", {"date": "2026-12-04", "closes": {"ZTS": 100.0, "KO": 50.0}})
    q = {"count": 2, "companies_graded": 9, "fiscal_years": [2016, 2025],
         "stocks": [{"ticker": "ZTS", "name": "Zoetis Inc", "buy_below": 90.0},
                    {"ticker": "KO", "name": "Coca-Cola Co", "buy_below": 60.0}]}
    md, _, body = digest.build(tmp_path, q, {"stocks": [{"ticker": "KO"}, {"ticker": "CAT"}]},
                               datetime(2026, 12, 14, 4, 0, tzinfo=timezone.utc), settings)
    assert "| Ticker | Name | What it does |" in md
    assert "| ZTS | Zoetis Inc | Makes medicines and vaccines for pets and farm animals. |" in md
    assert "- **ZTS**, Zoetis Inc: Makes medicines and vaccines" in md       # joined
    assert "- **CAT**: Makes bulldozers" in md                               # left
    assert "What it does" in body
    page = alerts.render_markdown({"nightly": {"run_at": "x", "flags": [flag("ZTS")]}}, {},
                                  describe.load(tmp_path))
    assert "| ZTS | ZTS Inc | Makes medicines and vaccines for pets and farm animals. |" in page


def test_nightly_grading_fills_the_cache(tmp_path, settings, sent):
    from conftest import FakeFinnhub, FakeSecClient
    (tmp_path / "data").mkdir()
    fake = FakeProfiles({"STDY": "Steady Compounder makes steady things. More text."})
    jobs.run_weekly(settings, tmp_path / "data", tmp_path, FakeSecClient(), FakeFinnhub(),
                    datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc), Problems(), massive=fake)
    assert read_json(tmp_path / "data" / "descriptions.json", {})["STDY"]["text"] == \
        "Steady Compounder makes steady things."
