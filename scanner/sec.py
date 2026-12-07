"""SEC EDGAR: whole-market yearly financials from the free XBRL "frames" API.

One request returns one number per company for one concept and one calendar
period, for EVERY company that reported it. We ask for each concept, each
tag variation and each year, then merge them into a per-company history.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .http import Client, HttpError, RateLimiter
from .log import Problems, get_logger

log = get_logger()

FRAMES_URL = "https://data.sec.gov/api/xbrl/frames/{taxonomy}/{concept}/{unit}/{period}.json"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"

# For each metric: the XBRL tags companies use for it, best first, and whether it
# is a full-year amount ("duration") or a year-end balance ("instant").
# When a company reports more than one tag for the same year, the first one wins.
CONCEPTS: dict[str, tuple[list[str], str]] = {
    "net_income": (["NetIncomeLoss", "ProfitLoss",
                    "NetIncomeLossAvailableToCommonStockholdersBasic"], "duration"),
    "revenue": (["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                 "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet"], "duration"),
    "operating_cash_flow": (["NetCashProvidedByUsedInOperatingActivities",
                             "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"], "duration"),
    "capex": (["PaymentsToAcquirePropertyPlantAndEquipment",
               "PaymentsToAcquireProductiveAssets"], "duration"),
    "equity": (["StockholdersEquity",
                "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"], "instant"),
    "long_term_debt": (["LongTermDebt", "LongTermDebtNoncurrent",
                        "LongTermDebtAndCapitalLeaseObligations"], "instant"),
    # Only for the moat score (gross-margin stability). Optional.
    "gross_profit": (["GrossProfit"], "duration"),
    "cost_of_revenue": (["CostOfRevenue", "CostOfGoodsAndServicesSold"], "duration"),
}

# Metrics without which a run is pointless: if every request for these fails,
# the weekly job stops instead of overwriting a good list with an empty one.
CRITICAL = ("net_income", "operating_cash_flow")


def period_code(year: int, kind: str) -> str:
    return f"CY{year}" if kind == "duration" else f"CY{year}Q4I"


def make_client(user_agent: str, settings: dict) -> Client:
    lim = settings["limits"]
    return Client(
        "SEC",
        RateLimiter(lim["sec_requests_per_second"], 1.0),
        headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
        max_retries=lim["max_retries"],
        timeout=lim["timeout_seconds"],
    )


def ticker_map(client: Client) -> dict[int, dict]:
    """CIK number -> {"ticker", "name"}. Keeps the first ticker SEC lists for a CIK
    (SEC lists the main share class first)."""
    raw = client.get_json(TICKERS_URL)
    out: dict[int, dict] = {}
    for row in raw.values():
        cik = int(row["cik_str"])
        if cik not in out:
            out[cik] = {"ticker": row["ticker"].upper(), "name": row["title"]}
    return out


def parse_frame(payload: dict) -> dict[int, float]:
    """{cik: value} from one frames response."""
    out: dict[int, float] = {}
    for item in payload.get("data", []):
        try:
            out[int(item["cik"])] = float(item["val"])
        except (KeyError, TypeError, ValueError):
            continue
    return out


@dataclass
class MarketHistory:
    years: list[int]
    # cik -> year -> metric -> value
    companies: dict[int, dict[int, dict[str, float]]] = field(default_factory=dict)
    names: dict[int, str] = field(default_factory=dict)
    failed_metrics: set[str] = field(default_factory=set)

    def add(self, metric: str, year: int, values: dict[int, float]) -> int:
        """Merge one frame. Earlier (better) tags win, so only fill gaps."""
        added = 0
        for cik, val in values.items():
            year_data = self.companies.setdefault(cik, {}).setdefault(year, {})
            if metric not in year_data:
                year_data[metric] = val
                added += 1
        return added


def fetch_market_history(client: Client, years: list[int], problems: Problems) -> MarketHistory:
    history = MarketHistory(years=list(years))
    for metric, (tags, kind) in CONCEPTS.items():
        ok_requests = 0
        for tag in tags:
            for year in years:
                url = FRAMES_URL.format(taxonomy="us-gaap", concept=tag, unit="USD",
                                        period=period_code(year, kind))
                try:
                    payload = client.get_json(url)
                except HttpError as exc:
                    if exc.status == 404:
                        # No company used this tag for this period: normal.
                        ok_requests += 1
                        continue
                    problems.add(f"SEC {tag} {period_code(year, kind)}: {exc}")
                    continue
                ok_requests += 1
                for item in payload.get("data", []):
                    cik = int(item.get("cik", 0) or 0)
                    if cik and cik not in history.names and item.get("entityName"):
                        history.names[cik] = item["entityName"]
                added = history.add(metric, year, parse_frame(payload))
                log.info("SEC %-55s %s: %5d values (%d new)", tag, period_code(year, kind),
                         len(payload.get("data", [])), added)
        if ok_requests == 0:
            history.failed_metrics.add(metric)
    return history


def fetch_shares_fallback(client: Client, year: int, problems: Problems) -> dict[int, float]:
    """Shares outstanding from the cover page of filings (dei taxonomy).
    Used only when Finnhub has no share count for a company."""
    shares: dict[int, float] = {}
    for y, q in [(year, 4), (year, 3), (year, 2), (year, 1), (year - 1, 4)]:
        url = FRAMES_URL.format(taxonomy="dei", concept="EntityCommonStockSharesOutstanding",
                                unit="shares", period=f"CY{y}Q{q}I")
        try:
            values = parse_frame(client.get_json(url))
        except HttpError as exc:
            if exc.status != 404:
                problems.add(f"SEC share counts CY{y}Q{q}I: {exc}")
            continue
        for cik, val in values.items():
            shares.setdefault(cik, val)   # newest quarter wins
    return shares
