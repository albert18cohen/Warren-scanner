"""Builds the small, made-up sample files in tests/sample_data/ that the tests use.
They copy the SHAPE of the real SEC, Finnhub and Massive responses, with invented
companies and numbers. Run: python tests/make_sample_data.py"""
import json
from pathlib import Path

OUT = Path(__file__).parent / "sample_data"
YEARS = list(range(2016, 2026))
M = 1_000_000

# Invented companies. Values in millions of dollars per year (2016..2025).
COMPANIES = {
    # A steady compounder: passes every test. Uses the "newer" revenue tag and the
    # "noncurrent" debt tag to prove tag variations are handled.
    101: dict(name="Steady Compounder Inc", ticker="STDY",
              ni=[100, 108, 117, 126, 136, 147, 159, 171, 185, 200],
              equity=[600, 640, 690, 740, 800, 860, 930, 1000, 1080, 1160],
              ocf=[130, 140, 150, 162, 175, 189, 204, 220, 238, 257],
              capex=[30, 32, 34, 36, 38, 41, 44, 47, 51, 55],
              revenue_tag="RevenueFromContractWithCustomerExcludingAssessedTax",
              revenue=[1000, 1080, 1160, 1250, 1350, 1460, 1580, 1700, 1840, 1990],
              debt_tag="LongTermDebtNoncurrent", debt=[300] * 10,
              # Buffett's extra tests: a steady share count (in millions of shares), 40%
              # of profit paid as dividends, and market value (public float) that grew by
              # more than the earnings it kept. 2016 is in pre-split shares (a 4-for-1
              # split in 2017 that SEC never restated), which must not look like dilution.
              shares=[25, 100, 100, 99, 99, 98, 98, 97, 97, 96],
              dividends=[40, 43, 47, 50, 54, 59, 64, 68, 74, 80],
              float_q2=[None] * 4 + [2000, None, None, None, None, 3000]),
    # Lost money in 2019 and 2020: fails the profit-consistency test.
    102: dict(name="Bumpy Cyclical Corp", ticker="BMPY",
              ni=[80, 90, 70, -20, -40, 90, 110, 130, 150, 170],
              equity=[500] * 10, ocf=[100] * 10, capex=[20] * 10,
              revenue_tag="Revenues", revenue=[900] * 10,
              debt_tag="LongTermDebt", debt=[100] * 10),
    # Great returns but debt is 10x earnings: fails the debt test.
    103: dict(name="Leveraged Holdings Co", ticker="LEVR",
              ni=[50, 55, 60, 66, 72, 79, 87, 95, 104, 115],
              equity=[250, 270, 290, 320, 350, 380, 410, 450, 490, 530],
              ocf=[70, 75, 80, 88, 95, 104, 114, 125, 137, 150],
              capex=[10] * 10, revenue_tag="Revenues", revenue=[700] * 10,
              debt_tag="LongTermDebt", debt=[1150] * 10),
    # Only 5 years of data (recent listing): not enough history.
    104: dict(name="Young Listing Ltd", ticker="YUNG",
              ni=[None] * 5 + [40, 50, 60, 70, 80], equity=[None] * 5 + [200] * 5,
              ocf=[None] * 5 + [50] * 5, capex=[None] * 5 + [5] * 5,
              revenue_tag="Revenues", revenue=[None] * 5 + [400] * 5,
              debt_tag="LongTermDebt", debt=[None] * 5 + [0] * 5),
    # The compounder's numbers, but it issues 6% more shares every year: fails only the
    # share-count test (a near miss).
    106: dict(name="Share Printer Corp", ticker="PRNT",
              ni=[100, 108, 117, 126, 136, 147, 159, 171, 185, 200],
              equity=[600, 640, 690, 740, 800, 860, 930, 1000, 1080, 1160],
              ocf=[130, 140, 150, 162, 175, 189, 204, 220, 238, 257],
              capex=[30, 32, 34, 36, 38, 41, 44, 47, 51, 55],
              revenue_tag="Revenues",
              revenue=[1000, 1080, 1160, 1250, 1350, 1460, 1580, 1700, 1840, 1990],
              debt_tag="LongTermDebt", debt=[300] * 10,
              shares=[round(100 * 1.06 ** i, 1) for i in range(10)]),
    # Passes the numbers but has no ticker in SEC's list (e.g. delisted): skipped.
    105: dict(name="Gone Private Inc", ticker=None,
              ni=[100 + 10 * i for i in range(10)], equity=[500] * 10, ocf=[150] * 10,
              capex=[10] * 10, revenue_tag="Revenues", revenue=[1000] * 10,
              debt_tag="LongTermDebt", debt=[0] * 10),
}

CONCEPT_FIELDS = [
    ("NetIncomeLoss", "ni", "duration"),
    ("StockholdersEquity", "equity", "instant"),
    ("NetCashProvidedByUsedInOperatingActivities", "ocf", "duration"),
    ("PaymentsToAcquirePropertyPlantAndEquipment", "capex", "duration"),
]


# Optional extras: (tag, field, kind, unit, taxonomy)
EXTRA_FIELDS = [
    ("WeightedAverageNumberOfDilutedSharesOutstanding", "shares", "duration", "shares", "us-gaap"),
    ("PaymentsOfDividends", "dividends", "duration", "USD", "us-gaap"),
    ("EntityPublicFloat", "float_q2", "q2", "USD", "dei"),
]


def frame(tag, period, rows, unit="USD", taxonomy="us-gaap"):
    return {"taxonomy": taxonomy, "tag": tag, "ccp": period, "uom": unit,
            "label": tag, "description": "sample", "pts": len(rows), "data": rows}


def row(cik, name, year, val, kind):
    r = {"accn": f"0000000000-{year % 100:02d}-{cik:06d}", "cik": cik, "entityName": name,
         "loc": "US-XX", "end": f"{year}-12-31", "val": val}
    if kind == "duration":
        r["start"] = f"{year}-01-01"
    return r


def build():
    OUT.mkdir(exist_ok=True)
    frames = {}
    for cik, c in COMPANIES.items():
        fields = CONCEPT_FIELDS + [(c["revenue_tag"], "revenue", "duration"),
                                   (c["debt_tag"], "debt", "instant")]
        for tag, key, kind in fields:
            for year, v in zip(YEARS, c[key]):
                if v is None:
                    continue
                period = f"CY{year}" if kind == "duration" else f"CY{year}Q4I"
                frames.setdefault((tag, period), []).append(row(cik, c["name"], year, v * M, kind))
    payload = {f"{tag}/{period}": frame(tag, period, rows) for (tag, period), rows in frames.items()}
    extra = {}
    for cik, c in COMPANIES.items():
        for tag, key, kind, unit, taxonomy in EXTRA_FIELDS:
            for year, v in zip(YEARS, c.get(key) or []):
                if v is None:
                    continue
                period = {"duration": f"CY{year}", "q2": f"CY{year}Q2I"}[kind]
                r = row(cik, c["name"], year, v * M, "duration" if kind == "duration" else "instant")
                if kind == "q2":
                    r["end"] = f"{year}-06-30"
                extra.setdefault((tag, period, unit, taxonomy), []).append(r)
    for (tag, period, unit, taxonomy), rows in extra.items():
        payload[f"{tag}/{period}"] = frame(tag, period, rows, unit, taxonomy)
    # Steady Compounder ALSO reports a lower "ProfitLoss" number: NetIncomeLoss must win.
    payload["ProfitLoss/CY2025"] = frame("ProfitLoss", "CY2025", [row(101, "Steady Compounder Inc", 2025, 1 * M, "duration")])
    (OUT / "sec_frames.json").write_text(json.dumps(payload, indent=1))

    tickers = {}
    i = 0
    for cik, c in COMPANIES.items():
        if c["ticker"]:
            tickers[str(i)] = {"cik_str": cik, "ticker": c["ticker"], "title": c["name"].upper()}
            i += 1
    # A second share class for the compounder: the first listed must be kept.
    tickers[str(i)] = {"cik_str": 101, "ticker": "STDY-B", "title": "STEADY COMPOUNDER INC"}
    (OUT / "company_tickers.json").write_text(json.dumps(tickers, indent=1))

    finnhub = {
        "profile2": {
            "STDY": {"name": "Steady Compounder Inc", "finnhubIndustry": "Industrial Machinery",
                     "shareOutstanding": 100.0, "ticker": "STDY"},
        },
        "metric": {"STDY": {"metric": {"52WeekHigh": 75.5, "52WeekLow": 40.1}, "symbol": "STDY"}},
        "quote": {"STDY": {"c": 21.0, "d": -2.9, "dp": -12.13, "h": 24.0, "l": 20.5,
                           "o": 23.8, "pc": 23.9, "t": 1765213200}},
    }
    (OUT / "finnhub.json").write_text(json.dumps(finnhub, indent=1))

    def grouped(day, closes):
        return {"adjusted": True, "queryCount": len(closes), "resultsCount": len(closes),
                "status": "OK", "request_id": "sample",
                "results": [{"T": t, "c": c, "o": c, "h": c, "l": c, "v": 1000, "vw": c,
                             "t": 1765213200000, "n": 10} for t, c in closes.items()]}
    massive = {
        "2026-12-04": grouped("2026-12-04", {"STDY": 30.0, "AAPL": 190.0}),
        "2026-12-03": grouped("2026-12-03", {"STDY": 34.0, "AAPL": 191.0}),
        "2026-11-04": grouped("2026-11-04", {"STDY": 40.0, "AAPL": 180.0}),
    }
    (OUT / "massive_grouped.json").write_text(json.dumps(massive, indent=1))


if __name__ == "__main__":
    build()
    print("Wrote", sorted(p.name for p in OUT.iterdir()))
