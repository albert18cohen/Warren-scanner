"""The three jobs. Each one keeps going when a single data source or stock fails,
and lists every problem at the end."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from . import alerts, describe, digest, financials, flags, grading, moat, valuation
from .finnhub import symbol_for
from .http import HttpError
from .log import Problems, get_logger
from .market_calendar import (NY, in_market_hours, is_trading_day, parse_extra_closed,
                              previous_trading_day, trading_day_on_or_before)
from .massive import NotAvailableYet
from .storage import read_json, write_json

log = get_logger()

# Ordinary tests a bank or insurer may fail without that meaning anything: cash flow and
# debt work differently for them, and their return-on-equity bar is set separately.
FINANCIAL_EXCUSED = {"fcf", "fcf_data", "debt", "roe"} | grading.NOT_FOR_FINANCIALS


class JobFailed(Exception):
    """Raised when a job can't produce anything useful (nothing is overwritten)."""


def latest_complete_fiscal_year(now: datetime) -> int:
    """Annual reports for a calendar year are mostly filed by the end of March."""
    local = now.astimezone(NY)
    return local.year - 1 if local.month >= 4 else local.year - 2


# --------------------------------------------------------------------------- Job 1
# Quality grading. It runs every night (the name "weekly" is kept so existing settings,
# buttons and saved state keep working); the Sunday-night run also writes the digest.
def run_weekly(settings: dict, data_dir: Path, root: Path, sec_client, finnhub, now: datetime,
               problems: Problems, massive=None) -> dict:
    from . import sec   # local import keeps the pure modules import-light for tests

    q, v = settings["quality"], settings["valuation"]
    latest = latest_complete_fiscal_year(now)
    years = list(range(latest - q["years_of_history"] + 1, latest + 1))
    log.info("Quality grading: fiscal years %d-%d", years[0], years[-1])

    try:
        tickers = sec.ticker_map(sec_client)
    except HttpError as exc:
        raise JobFailed(f"Could not download SEC's ticker list: {exc}") from exc

    history = sec.fetch_market_history(sec_client, years, problems)
    missing_critical = [m for m in sec.CRITICAL if m in history.failed_metrics]
    if missing_critical:
        raise JobFailed(f"SEC data unavailable for {', '.join(missing_critical)}; "
                        "keeping the previous quality list")
    h = settings["health"]
    ni_counts = {y: sum(1 for c in history.companies.values() if "net_income" in c.get(y, {})) for y in years}
    thin = [y for y, n in ni_counts.items() if n < h["min_companies_per_year"]]
    if len(thin) > len(years) // 2:
        raise JobFailed(f"SEC returned net income for too few companies in {len(thin)} of {len(years)} years "
                        f"(fewest: {min(ni_counts.values())}); keeping the previous quality list")
    for y in thin:
        problems.add(f"SEC returned net income for only {ni_counts[y]} companies for {y}")

    fin = settings.get("financials", {})
    passed, near_misses, graded, fin_candidates = [], [], 0, []
    # Companies that failed ONLY Buffett's newer hard tests (cash, spending, share count),
    # to count how much those tests change the list.
    extra_only: dict[int, list[str]] = {}
    for cik, company in history.companies.items():
        if cik not in tickers:
            continue          # no longer trades under a ticker SEC knows
        g = grading.grade_company(company, years, q)
        if g.metrics.get("years_of_data", 0) >= q["min_years_of_data"]:
            graded += 1
        if g.passed:
            passed.append((cik, g))
        else:
            if g.codes and set(g.codes) <= grading.EXTRA_CODES:
                extra_only[cik] = list(g.codes)
            # Banks and insurers fail the cash-flow and debt tests by nature; if those are
            # the ONLY failures, check whether it's a financial company and grade it on
            # its own rules below.
            if fin.get("enabled") and g.codes and set(g.codes) <= FINANCIAL_EXCUSED:
                fin_candidates.append((cik, g))
            if len(g.failures) == 1 and g.metrics.get("years_of_data", 0) >= q["min_years_of_data"]:
                near_misses.append({"ticker": tickers[cik]["ticker"], "name": tickers[cik]["name"],
                                    "failed": g.failures[0]})
    log.info("Graded %d companies with enough history; %d passed", graded, len(passed))

    # Company profiles (SEC industry code etc.) for everything that passed, and for the
    # possible banks/insurers. Banks, insurers and brokers are then graded on their own
    # rules, whichever way the ordinary tests went.
    profiles: dict[int, dict] = {}
    final, fin_passed = [], 0
    for cik, g in passed + fin_candidates:
        prof = sec.company_profile(sec_client, cik, problems) or {}
        profiles[cik] = prof
        kind = prof.get("financial_kind")
        if fin.get("enabled") and kind and kind != "reit":
            fg = financials.grade_financial(history.companies[cik], years, kind, q, fin)
            if fg.passed:
                final.append((cik, fg))
                fin_passed += 1
            elif fg.codes and set(fg.codes) <= grading.EXTRA_CODES:
                extra_only[cik] = list(fg.codes)
            else:
                extra_only.pop(cik, None)
        elif g.passed:
            final.append((cik, g))
    passed = final
    log.info("%d banks/insurers/brokers passed their own rules; %d on the list in all",
             fin_passed, len(passed))
    on_list = {cik for cik, _ in passed}
    removed_by: dict[str, int] = {}
    for cik, cs in extra_only.items():
        if cik not in on_list:
            for c in cs:
                removed_by[c] = removed_by.get(c, 0) + 1
    removed = sum(1 for cik in extra_only if cik not in on_list)
    log.info("Buffett's newer hard tests kept %d companies off the list (%s)", removed,
             ", ".join(f"{k}: {v}" for k, v in sorted(removed_by.items())) or "none")

    shares_fallback = None
    stocks = []
    for cik, g in sorted(passed, key=lambda t: tickers[t[0]]["ticker"]):
        info = tickers[cik]
        ticker = info["ticker"]
        profile, high = {}, None
        if finnhub is not None:
            try:
                profile = finnhub.profile(ticker)
                high = finnhub.week52_high(ticker)
            except HttpError as exc:
                problems.add(f"Finnhub profile/metrics for {ticker}: {exc}")
        shares = (profile.get("shareOutstanding") or 0) * 1_000_000
        shares_source = "Finnhub profile2"
        if not shares:
            if shares_fallback is None:
                shares_fallback = sec.fetch_shares_fallback(sec_client, now.astimezone(NY).year, problems)
            shares = shares_fallback.get(cik, 0)
            shares_source = "SEC cover page (dei)"
        fcf = {int(y): val for y, val in g.metrics["fcf_by_year"].items()}
        ni = {int(y): val for y, val in g.metrics["net_income_by_year"].items()}
        prof = profiles.get(cik) or {}
        latest_report = None
        if settings["quarterly"]["read_in_weekly"]:
            from . import quarterly
            try:
                rep = quarterly.latest_report(sec_client.get_json(quarterly.COMPANYFACTS_URL.format(cik=cik)))
                if rep:
                    latest_report = {"summary": quarterly.summary(rep),
                                     "warnings": quarterly.deterioration(rep, settings["quarterly"]),
                                     "form": rep["form"], "period_end": rep["period_end"],
                                     "filed": rep["filed"], "accession": rep["accession"],
                                     "ttm_net_income": (rep["metrics"].get("net_income") or {}).get("ttm"),
                                     "ttm_revenue": (rep["metrics"].get("revenue") or {}).get("ttm")}
            except HttpError as exc:
                if exc.status != 404:
                    problems.add(f"SEC company facts for {ticker}: {exc}")
        rules = g.metrics.get("rules", "ordinary")
        if rules != "ordinary":
            val = financials.value_financial(ni, shares, v, fin, q["growth_compare_years"])
        else:
            val = valuation.value_company(fcf, ni, shares, v, q["growth_compare_years"])
        note = None
        if rules == "ordinary" and prof.get("financial") and not v["value_financials_with_fcf"]:
            note = (f"Financial company ({prof.get('sic_description') or 'SIC ' + str(prof.get('sic'))}): "
                    "free cash flow doesn't measure its earnings, so Warren values it")
        elif prof.get("foreign_filer") and not v["value_foreign_filers"]:
            note = ("Foreign filer (20-F/40-F, usually an ADR): share count and currency may not match "
                    "the US price, so Warren values it")
        elif val is not None and high and shares and g.metrics["latest_net_income"] > 0:
            pe_at_high = high * shares / g.metrics["latest_net_income"]
            if pe_at_high < v["min_believable_pe"]:
                note = (f"Numbers don't add up (P/E at the 52-week high would be {pe_at_high:.1f}). "
                        "Usually a wrong share count or a one-time gain, so no buy-below price; "
                        "Warren checks it")
        if note:
            val = None
        elif val is None:
            note = "no share count" if not shares else "owner earnings not positive"
            problems.add(f"{ticker}: passed grading but has no valuation ({note})")
        m = g.metrics
        stocks.append({
            "ticker": ticker,
            "name": profile.get("name") or info["name"],
            "industry": profile.get("finnhubIndustry") or "",
            "cik": cik,
            "intrinsic_value": val.intrinsic_value_per_share if val else None,
            "buy_below": val.buy_below if val else None,
            "week52_high": high,
            "valuation_note": note,
            "latest_report": latest_report,
            "sic": prof.get("sic"),
            "sic_description": prof.get("sic_description"),
            "financial": prof.get("financial", False),
            "financial_kind": prof.get("financial_kind"),
            "foreign_filer": prof.get("foreign_filer", False),
            "moat": moat.moat_score(history.companies[cik], years, q["treat_missing_capex_as_zero"],
                                 financial=rules != "ordinary"),
            "shares_outstanding": round(shares) if shares else None,
            "shares_source": shares_source if shares else None,
            "metrics": {
                "years_of_data": m["years_of_data"],
                "loss_years": m["loss_years"],
                "avg_roe_5y": m["avg_roe"],
                "negative_fcf_years": m["negative_fcf_years"],
                "latest_fiscal_year": m["latest_year"],
                "latest_net_income": m["latest_net_income"],
                "latest_revenue": m["latest_revenue"],
                "long_term_debt": m["long_term_debt"],
                "debt_reported": m["debt_reported"],
                "debt_to_earnings": m["debt_to_earnings"],
                "owner_earnings": round(val.owner_earnings) if val else None,
                "historical_growth": val.historical_growth if val else None,
                "growth_used": val.growth_used if val else None,
                "rules": rules,
                "book_value_growth": m.get("book_value_growth"),
                "equity_to_assets": m.get("equity_to_assets"),
                "good_roe_years": m.get("good_roe_years"),
            },
            "buffett_checks": m.get("buffett_checks"),
            "net_income_by_year": m["net_income_by_year"],
            "fcf_by_year": m["fcf_by_year"],
            "sec_filings": f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik:010d}&type=10-K",
        })

    stamp = now.astimezone(NY).strftime("%Y-%m-%d %H:%M %Z")
    out = {
        "generated_at": stamp,
        "fiscal_years": [years[0], years[-1]],
        "source": "SEC EDGAR XBRL frames (financials), Finnhub (shares, industry, 52-week high)",
        "companies_with_ticker": sum(1 for c in history.companies if c in tickers),
        "companies_graded": graded,
        "count": len(stocks),
        # How many companies passed every older test but failed one of Buffett's newer hard
        # tests (honest earnings = accruals, light spending = capex_heavy, share count = dilution).
        "newer_tests": {"kept_off_list": removed, "by_test": removed_by,
                        "list_size_without_them": len(stocks) + removed},
        "settings": {"quality": q, "valuation": v},
        "problems": problems.items[:50],
        "stocks": stocks,
    }
    previous = read_json(data_dir / "quality_list.json", {})
    before = previous.get("count") or 0
    if before >= 20 and len(stocks) < before * (1 - settings["health"]["max_quality_list_drop"]):
        raise JobFailed(f"The quality list would shrink from {before} to {len(stocks)} companies since the last "
                        "grading, which usually means missing data; keeping the previous list. If it's real, "
                        "raise max_quality_list_drop in settings.toml and run the weekly job again.")
    write_json(data_dir / "quality_list.json", out)
    write_json(data_dir / "near_misses.json",
               {"generated_at": stamp, "note": "Companies that failed exactly one quality test.",
                "count": len(near_misses), "stocks": sorted(near_misses, key=lambda s: s["ticker"])})
    try:   # a plain sentence on what each business does, for the emails (never stops the job)
        describe.refresh(data_dir, stocks, massive, settings, problems, now.astimezone(NY).date())
    except Exception as exc:  # noqa: BLE001
        problems.add(f"Business descriptions: {exc}")
    digest.write_and_send(root, data_dir, out, previous, now, settings)
    return out


def _load_quality(data_dir: Path) -> list[dict]:
    ql = read_json(data_dir / "quality_list.json", {})
    return ql.get("stocks", [])


# --------------------------------------------------------------------------- Job 2
def _closes_for(massive, day, extra_closed, problems: Problems, step_back: int = 3):
    """Grouped daily closes for `day`, stepping back to earlier trading days if a day
    is not available. Returns (day_used, closes) or (None, {})."""
    for _ in range(step_back + 1):
        try:
            closes = massive.grouped_closes(day)
        except NotAvailableYet:
            log.info("Massive: %s not available (HTTP 403); trying the trading day before", day)
            closes = {}
        except HttpError as exc:
            problems.add(f"Massive grouped daily {day}: {exc}")
            closes = {}
        if closes:
            return day, closes
        day = previous_trading_day(day, extra_closed)
    return None, {}


def run_nightly(settings: dict, data_dir: Path, root: Path, massive, now: datetime,
                problems: Problems, force: bool = False) -> list[dict] | None:
    extra = parse_extra_closed(settings["calendar"]["extra_closed_days"])
    stocks = _load_quality(data_dir)
    if not stocks:
        raise JobFailed("The quality list is empty. Run the weekly grading job first.")

    local = now.astimezone(NY)
    ready = local.hour > 20 or (local.hour == 20 and local.minute >= 15)
    target = local.date() if (ready and is_trading_day(local.date(), extra)) \
        else previous_trading_day(local.date(), extra)
    done = (read_json(data_dir / "alerts.json", {}).get("nightly") or {}).get("price_date")
    if done == target.isoformat() and not force:
        log.info("Prices for %s were already checked (this is the backup run). Nothing to do.", target)
        return None

    latest_day, latest = _closes_for(massive, target, extra, problems)
    if latest_day is None:
        raise JobFailed("Massive returned no prices for the last few trading days")
    if len(latest) < settings["health"]["min_massive_tickers"]:
        raise JobFailed(f"Massive returned prices for only {len(latest)} stocks for {latest_day} "
                        "(usually 10,000+), so the data looks incomplete")
    prev_day, prev = _closes_for(massive, previous_trading_day(latest_day, extra), extra, problems)
    month_target = trading_day_on_or_before(
        latest_day - timedelta(days=settings["nightly"]["month_lookback_days"]), extra)
    month_day, month = _closes_for(massive, month_target, extra, problems)
    log.info("Prices: latest %s, previous %s, month-ago %s", latest_day, prev_day, month_day)

    found, checked = [], 0
    for s in stocks:
        sym = symbol_for(s["ticker"]).upper()
        close = latest.get(sym)
        if close is None:
            continue
        checked += 1
        for f in flags.nightly_flags(s, close, prev.get(sym), month.get(sym), settings["nightly"]):
            f["price_date"] = latest_day.isoformat()
            found.append(f)
    write_json(data_dir / "prices.json", {
        "date": latest_day.isoformat(), "source": "Massive grouped daily (adjusted closes)",
        "closes": {s["ticker"]: latest[symbol_for(s["ticker"]).upper()] for s in stocks
                   if symbol_for(s["ticker"]).upper() in latest}})
    missing = len(stocks) - checked
    if missing:
        log.info("%d quality stocks had no Massive close for %s", missing, latest_day)
    return alerts.record_run(data_dir, root, "nightly", found, checked=checked, problems=problems,
                             now=now, settings=settings, price_date=latest_day.isoformat(),
                             extra_closed=extra)


# --------------------------------------------------------------------------- Job 3
def run_intraday(settings: dict, data_dir: Path, root: Path, finnhub, now: datetime,
                 problems: Problems, force: bool = False) -> list[dict] | None:
    extra = parse_extra_closed(settings["calendar"]["extra_closed_days"])
    s = settings["intraday"]
    if not force and not in_market_hours(now, s["grace_minutes_after_close"], extra):
        log.info("Market is closed (%s New York time). Nothing to do.",
                 now.astimezone(NY).strftime("%a %Y-%m-%d %H:%M"))
        return None
    stocks = _load_quality(data_dir)
    if not stocks:
        raise JobFailed("The quality list is empty. Run the weekly grading job first.")

    found, checked, failures = [], 0, 0
    for st in stocks:
        try:
            quote = finnhub.quote(st["ticker"])
        except HttpError as exc:
            failures += 1
            if failures <= 10:
                problems.add(f"Finnhub quote {st['ticker']}: {exc}")
            continue
        if quote is None:
            continue
        checked += 1
        found.extend(flags.intraday_flags(st, quote, s))
    if failures > 10:
        problems.add(f"...and {failures - 10} more Finnhub quote failures")
    if checked == 0:
        raise JobFailed("Finnhub returned no quotes")
    if checked < len(stocks) * settings["health"]["min_quote_share"]:
        raise JobFailed(f"Finnhub returned quotes for only {checked} of {len(stocks)} quality stocks")
    return alerts.record_run(data_dir, root, "intraday", found, checked=checked, problems=problems,
                             now=now, settings=settings, extra_closed=extra)


# --------------------------------------------------------------------------- daily watch email
def run_notify(settings: dict, data_dir: Path, now: datetime, force: bool = False) -> int | None:
    from . import notify
    extra = parse_extra_closed(settings["calendar"]["extra_closed_days"])
    if not force and not is_trading_day(now.astimezone(NY).date(), extra):
        log.info("Not a trading day; the watch email waits for the next one.")
        return None
    return notify.send_watch_email(data_dir, now, settings, extra, force=force)


# --------------------------------------------------------------------------- new reports
def run_filings(settings: dict, data_dir: Path, root: Path, sec_client, now: datetime,
                problems: Problems) -> list[dict]:
    """Read new 10-Q/10-K/8-K filings from quality-list companies. Returns new flags."""
    from . import filings, insiders, quarterly

    qpath = data_dir / "quality_list.json"
    ql = read_json(qpath, {})
    by_cik = {s["cik"]: s for s in ql.get("stocks", []) if s.get("cik")}
    if not by_cik:
        raise JobFailed("The quality list is empty. Run the weekly grading job first.")
    spath = data_dir / "filings_state.json"
    st = read_json(spath, {})
    seen = set(st.get("seen", []))
    first = not st.get("started")

    new = filings.fetch_new(sec_client, seen, problems)
    stamp = now.astimezone(NY).strftime("%Y-%m-%d %H:%M %Z")
    found = []
    if first:
        log.info("First look at the filings feed: %d recent filings noted as the starting point.", len(new))
    else:
        latest = latest_complete_fiscal_year(now)
        years = list(range(latest - settings["quality"]["years_of_history"] + 1, latest + 1))
        closes = read_json(data_dir / "prices.json", {}).get("closes") or {}
        active = read_json(data_dir / "notify_state.json", {}).get("active") or {}
        for f in new:
            stock = by_cik.get(f["cik"])
            if not stock or f["form"].endswith("/A"):
                continue
            if f["form"] == "4":
                ins = settings.get("insiders", {})
                if not ins.get("enabled"):
                    continue
                form = insiders.fetch_form4(sec_client, f["cik"], f["accession"], problems)
                if form:
                    t = stock["ticker"]
                    dropped = any(k.startswith(t + "|") and k.split("|")[1] in DROP_REASONS for k in active)
                    found += insiders.flags_for(stock, f, form, ins, closes.get(t), dropped, now)
                continue
            if f["form"].startswith("8-K"):
                items = filings.earnings_items(sec_client, f["cik"], f["accession"], problems)
                if items is None or "2.02" not in items:
                    continue
                found += filings.report_flags(stock, f, None, settings, now)
                continue
            try:
                facts = sec_client.get_json(quarterly.COMPANYFACTS_URL.format(cik=f["cik"]))
                res = filings.reassess(stock, facts, settings, years)
            except HttpError as exc:
                problems.add(f"SEC company facts for {stock['ticker']}: {exc}")
                res = None
            flags_ = filings.report_flags(stock, f, res, settings, now)
            found += flags_
            if res:
                stock["latest_report"] = {"summary": quarterly.summary(res["report"]),
                                          "warnings": res["warnings"], "seen": stamp,
                                          "accession": f["accession"], "form": f["form"]}
                if res["buy_below"]:
                    stock["intrinsic_value"], stock["buy_below"] = res["intrinsic_value"], res["buy_below"]
                    stock["valued_from"] = f"{f['form']} filed {stamp}"
                if not res["passed"]:
                    stock["quality_warning"] = "; ".join(res["failures"][:2]) + f" (after {f['form']}, {stamp})"
        if found:
            write_json(qpath, ql)

    if not first:
        found += check_berkshire(settings, data_dir, sec_client, ql.get("stocks", []), now, problems)

    st["started"] = st.get("started") or stamp
    st["last_run"] = stamp
    st["seen"] = ([f["accession"] for f in new] + st.get("seen", []))[:8000]
    write_json(spath, st)

    # ALERTS.md lists new reports for 3 days; each one is emailed once.
    alerts_now = read_json(data_dir / "alerts.json", {})
    cutoff = (now - timedelta(days=3)).astimezone(NY).strftime("%Y-%m-%d")
    keep = [f for f in (alerts_now.get("filings") or {}).get("flags", []) if f.get("timestamp", "") >= cutoff]
    alerts.record_run(data_dir, root, "filings", keep + found, checked=len(by_cik), problems=problems,
                      now=now, settings=settings)
    return found


DROP_REASONS = {"down_1d", "down_1m", "near_buy", "below_buy"}


def check_berkshire(settings: dict, data_dir: Path, sec_client, stocks: list[dict], now: datetime,
                    problems: Problems) -> list[dict]:
    """About once an hour, look for a new Berkshire 13F. Returns flags for quality-list
    stocks Berkshire bought (watch email) or sold (Sunday digest)."""
    from . import berkshire
    b = settings.get("berkshire", {})
    if not b.get("enabled"):
        return []
    path = data_dir / "berkshire.json"
    st = read_json(path, {})
    last = st.get("checked_at")
    if last and (now - datetime.fromisoformat(last)).total_seconds() < b["check_every_minutes"] * 60:
        return []
    st["checked_at"] = now.isoformat()
    filings_ = berkshire.latest_13f_filings(sec_client, problems)
    stamp = now.astimezone(NY).strftime("%Y-%m-%d %H:%M %Z")
    if not filings_ or filings_[0]["accession"] == st.get("latest_accession"):
        write_json(path, st)
        return []
    newest = filings_[0]
    found: list[dict] = []
    if not st.get("holdings"):
        # First look: compare the latest two full 13Fs, as a starting point (no email).
        full = [f for f in filings_ if f["form"] == "13F-HR"]
        if not full:
            write_json(path, st)
            return []
        cur = berkshire.fetch_holdings(sec_client, full[0]["accession"], problems)
        prev = berkshire.fetch_holdings(sec_client, full[1]["accession"], problems) if len(full) > 1 else None
        if cur is None:
            write_json(path, st)
            return []
        changes = berkshire.compare(prev, cur, b["min_change"]) if prev is not None else []
        st.update(holdings=cur, changes=changes, filing=full[0], baseline=True)
    else:
        cur = berkshire.fetch_holdings(sec_client, newest["accession"], problems)
        if cur is None:
            write_json(path, st)
            return []
        if newest["form"] == "13F-HR/A":
            changes = [{"cusip": c, "name": h["name"], "change": "disclosed", "shares": h["shares"],
                        "old_shares": 0, "pct": None} for c, h in cur.items() if c not in st["holdings"]]
            st["holdings"] = {**st["holdings"], **cur}
        else:
            changes = berkshire.compare(st["holdings"], cur, b["min_change"])
            st["holdings"] = cur
        st.update(changes=changes, filing=newest, baseline=False)
        link = (f"https://www.sec.gov/Archives/edgar/data/{berkshire.BERKSHIRE_CIK}/"
                f"{newest['accession'].replace('-', '')}/")
        from .flags import _quality
        for ticker, c in berkshire.match_quality(changes, stocks).items():
            stock = next(s for s in stocks if s["ticker"] == ticker)
            buy = c["change"] in ("new", "added", "disclosed")
            found.append({"ticker": ticker, "name": stock.get("name", ""), "cik": stock.get("cik"),
                          "price": None, "intrinsic_value": stock.get("intrinsic_value"),
                          "buy_below": stock.get("buy_below"), "vs_buy_below": None,
                          "valuation_note": stock.get("valuation_note"), "quality": _quality(stock),
                          "timestamp": stamp, "source": "filings",
                          "reason": "berkshire_buy" if buy else "berkshire_sell",
                          "detail": (f"Berkshire Hathaway {berkshire.describe(c)}, in its 13F for the "
                                     f"quarter ending {newest['period']} (filed {newest['filed']})"),
                          "key_suffix": newest["accession"], "filing_link": link})
    st["latest_accession"] = newest["accession"]
    st["updated_at"] = stamp
    write_json(path, st)
    log.info("Berkshire 13F %s: %d changes, %d on the quality list", newest["accession"],
             len(st.get("changes", [])), len(found))
    return found


# --------------------------------------------------------------------------- stale data
def check_staleness(settings: dict, data_dir: Path, now: datetime) -> list[str]:
    """Problems with data that should have been refreshed by now (one email each, via notify)."""
    from . import notify
    extra = parse_extra_closed(settings["calendar"]["extra_closed_days"])
    today = now.astimezone(NY).date()
    found = []
    nightly = (read_json(data_dir / "alerts.json", {}).get("nightly") or {})
    oldest_ok = today
    for _ in range(settings["health"]["stale_after_trading_days"] + 1):
        oldest_ok = previous_trading_day(oldest_ok, extra)
    pd = nightly.get("price_date")
    if pd and pd < oldest_ok.isoformat():
        found.append(("nightly-prices", f"the nightly check's latest prices are from {pd}"))
    gen = read_json(data_dir / "quality_list.json", {}).get("generated_at", "")
    if gen and gen[:10] < (today - timedelta(days=settings["health"].get("stale_list_after_days", 3))).isoformat():
        found.append(("weekly-list", f"the quality list was last graded {gen[:10]}"))
    for job, msg in found:
        notify.health_failed(data_dir, job, msg + ", so it hasn't been refreshed on schedule", now, settings)
    for job in {"nightly-prices", "weekly-list"} - {j for j, _ in found}:
        notify.health_ok(data_dir, job)
    return [m for _, m in found]
