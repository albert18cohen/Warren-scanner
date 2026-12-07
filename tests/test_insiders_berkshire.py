"""Insider open-market buys (Form 4, code P) and Berkshire Hathaway's 13F changes."""
from datetime import datetime, timedelta, timezone

from conftest import FakeFinnhub, FakeSecClient, atom_feed
from scanner import berkshire, insiders, jobs, notify
from scanner.log import Problems
from scanner.storage import read_json, write_json

SUNDAY_NIGHT = datetime(2026, 12, 7, 4, 0, tzinfo=timezone.utc)
MON_4PM = datetime(2026, 12, 7, 21, 10, tzinfo=timezone.utc)
MON_5PM = datetime(2026, 12, 7, 22, 0, tzinfo=timezone.utc)
ACC = "0001234567-26-000042"
ARCH = "https://www.sec.gov/Archives/edgar/data/101/000123456726000042/"


def form4(code="P", shares=20000, price=40.0, owner="Doe Jane", title="Chief Executive Officer"):
    return f"""<?xml version="1.0"?><ownershipDocument>
<issuer><issuerCik>0000000101</issuerCik><issuerTradingSymbol>STDY</issuerTradingSymbol></issuer>
<reportingOwner><reportingOwnerId><rptOwnerName>{owner}</rptOwnerName></reportingOwnerId>
<reportingOwnerRelationship><isDirector>1</isDirector><isOfficer>1</isOfficer>
<officerTitle>{title}</officerTitle></reportingOwnerRelationship></reportingOwner>
<nonDerivativeTable>
<nonDerivativeTransaction><transactionDate><value>2026-12-04</value></transactionDate>
<transactionCoding><transactionCode>{code}</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>{shares}</value></transactionShares>
<transactionPricePerShare><value>{price}</value></transactionPricePerShare>
<transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode></transactionAmounts>
</nonDerivativeTransaction>
<nonDerivativeTransaction><transactionDate><value>2026-12-04</value></transactionDate>
<transactionCoding><transactionCode>M</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>99999</value></transactionShares>
<transactionPricePerShare><value>1</value></transactionPricePerShare>
<transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode></transactionAmounts>
</nonDerivativeTransaction>
</nonDerivativeTable></ownershipDocument>"""


def setup(tmp_path, settings, monkeypatch):
    for var in ("GITHUB_TOKEN", "GITHUB_REPOSITORY", "GITHUB_REPOSITORY_OWNER"):
        monkeypatch.delenv(var, raising=False)
    (tmp_path / "data").mkdir()
    jobs.run_weekly(settings, tmp_path / "data", tmp_path, FakeSecClient(), FakeFinnhub(), SUNDAY_NIGHT, Problems())
    sent = []
    monkeypatch.setattr(notify.github_issues, "open_issue", lambda t, b: sent.append((t, b)) or True)
    notify.process_run(tmp_path / "data", [], SUNDAY_NIGHT, settings)
    jobs.run_filings(settings, tmp_path / "data", tmp_path, FakeSecClient(), MON_4PM, Problems())  # start
    return sent


def insider_sec(xml):
    feed = atom_feed([("4", 101, ACC, "STEADY COMPOUNDER INC", "Issuer"),
                      ("4", 7777, ACC, "DOE JANE", "Reporting")])
    return FakeSecClient(feeds={"4": feed}, archives={
        ARCH + "index.json": {"directory": {"item": [{"name": "0001234567-26-000042.txt"},
                                                       {"name": "wf-form4_1.xml"}]}},
        ARCH + "wf-form4_1.xml": xml})


def test_parse_form4_keeps_only_open_market_buys():
    f = insiders.parse_form4(form4())
    assert f["owners"] == ["Doe Jane"] and f["roles"] == ["Chief Executive Officer", "director"]
    assert len(f["buys"]) == 1 and f["buys"][0]["value"] == 800000
    assert insiders.parse_form4(form4(code="S"))["buys"] == []


def test_insider_buy_goes_to_watch_email(tmp_path, settings, monkeypatch):
    sent = setup(tmp_path, settings, monkeypatch)
    # Bought at $70, close to the 52-week high of $75.50: worth watching, not urgent.
    found = jobs.run_filings(settings, tmp_path / "data", tmp_path, insider_sec(form4(price=70.0)), MON_5PM,
                             Problems())
    assert [f["reason"] for f in found] == ["insider_buy"]
    assert "Doe Jane (Chief Executive Officer, director) bought 20,000 shares" in found[0]["detail"]
    assert sent == [] and notify.load_state(tmp_path / "data")["watch_queue"]


def test_insider_buy_after_drop_is_watch_not_act_now(tmp_path, settings, monkeypatch):
    sent = setup(tmp_path, settings, monkeypatch)
    ql = read_json(tmp_path / "data" / "quality_list.json", {})
    ql["stocks"][0]["week52_high"] = 80.0                   # bought at $40, half the high
    write_json(tmp_path / "data" / "quality_list.json", ql)
    found = jobs.run_filings(settings, tmp_path / "data", tmp_path, insider_sec(form4()), MON_5PM, Problems())
    assert [f["reason"] for f in found] == ["insider_buy_after_drop"]
    assert sent == []                                       # supporting evidence only
    st = notify.load_state(tmp_path / "data")
    assert st["watch_queue"] == ["STDY|insider_buy_after_drop|" + ACC]
    assert "50% below its 52-week high" in st["active"][st["watch_queue"][0]]["flag"]["detail"]


def test_small_insider_buys_are_ignored(tmp_path, settings, monkeypatch):
    setup(tmp_path, settings, monkeypatch)
    sec = insider_sec(form4(shares=100))
    assert jobs.run_filings(settings, tmp_path / "data", tmp_path, sec, MON_5PM, Problems()) == []


# ------------------------------------------------------------------------- Berkshire
def infotable(rows):
    body = "".join(
        f"<infoTable><nameOfIssuer>{n}</nameOfIssuer><cusip>{c}</cusip><value>{v}</value>"
        f"<shrsOrPrnAmt><sshPrnamt>{s}</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt></infoTable>"
        for n, c, s, v in rows)
    return f'<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">{body}</informationTable>'


def test_compare_13f():
    old = berkshire.parse_infotable(infotable([("APPLE INC", "037833100", 300, 1), ("APPLE INC", "037833100", 100, 1),
                                               ("CHEVRON CORP NEW", "166764100", 100, 1),
                                               ("HP INC", "40434L105", 50, 1)]))
    assert old["037833100"]["shares"] == 400
    new = berkshire.parse_infotable(infotable([("APPLE INC", "037833100", 200, 1),
                                               ("CHEVRON CORP NEW", "166764100", 102, 1),
                                               ("CHUBB LIMITED", "H1467J104", 30, 1)]))
    ch = {c["name"]: c["change"] for c in berkshire.compare(old, new)}
    assert ch == {"CHUBB LIMITED": "new", "APPLE INC": "reduced", "HP INC": "sold"}   # Chevron +2%: ignored
    assert berkshire.norm_name("The Coca-Cola Co.") == berkshire.norm_name("COCA COLA CO")


def berkshire_sec(filings_, tables):
    subs = {berkshire.BERKSHIRE_CIK: {"filings": {"recent": {
        "form": [f[0] for f in filings_], "accessionNumber": [f[1] for f in filings_],
        "filingDate": ["2026-11-14"] * len(filings_), "reportDate": ["2026-09-30"] * len(filings_)}}}}
    arch = {}
    for acc, rows in tables.items():
        base = f"https://www.sec.gov/Archives/edgar/data/1067983/{acc.replace('-', '')}/"
        arch[base + "index.json"] = {"directory": {"item": [{"name": "primary_doc.xml"}, {"name": "46994.xml"}]}}
        arch[base + "46994.xml"] = infotable(rows)
    return FakeSecClient(submissions=subs, archives=arch)


def test_berkshire_first_look_is_quiet_then_a_buy_is_flagged(tmp_path, settings, monkeypatch):
    sent = setup(tmp_path, settings, monkeypatch)
    q2, q3, q4 = "0000950123-26-000001", "0000950123-26-000002", "0000950123-26-000003"
    sec = berkshire_sec([("13F-HR", q3), ("13F-HR", q2)],
                        {q2: [("APPLE INC", "037833100", 400, 1)],
                         q3: [("APPLE INC", "037833100", 300, 1), ("OTHER CO", "000000000", 5, 1)]})
    assert jobs.check_berkshire(settings, tmp_path / "data", sec, [], MON_4PM, Problems()) == []
    st = read_json(tmp_path / "data" / "berkshire.json", {})
    assert {c["change"] for c in st["changes"]} == {"reduced", "new"}
    # A new 13F where Berkshire starts buying a quality-list stock (STEADY COMPOUNDER INC).
    sec = berkshire_sec([("13F-HR", q4), ("13F-HR", q3)],
                        {q4: [("APPLE INC", "037833100", 300, 1), ("STEADY COMPOUNDER INC", "111111111", 9, 1)]})
    stocks = read_json(tmp_path / "data" / "quality_list.json", {})["stocks"]
    later = MON_4PM + timedelta(hours=2)
    found = jobs.check_berkshire(settings, tmp_path / "data", sec, stocks, later, Problems())
    assert [(f["ticker"], f["reason"]) for f in found] == [("STDY", "berkshire_buy")]
    assert "new position" in found[0]["detail"]
    # Within the hour: not checked again.
    assert jobs.check_berkshire(settings, tmp_path / "data", sec, stocks, later + timedelta(minutes=5),
                                Problems()) == []
    from scanner.alerts import berkshire_lines
    assert "Steady Compounder Inc" in "\n".join(berkshire_lines(read_json(tmp_path / "data" / "berkshire.json", {})))
    assert sent == []
