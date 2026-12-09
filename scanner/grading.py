"""Buffett-style quality grading. Pure math: no internet, easy to test.

Input for one company: {year: {"net_income": .., "revenue": .., "operating_cash_flow": ..,
"capex": .., "equity": .., "long_term_debt": ..}} with any metric possibly missing.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from math import prod
from statistics import mean, pstdev


@dataclass
class Grade:
    passed: bool
    failures: list[str] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    # Short codes for the failed tests, e.g. ["fcf", "debt"], so other rules can tell
    # WHICH tests failed (banks and insurers fail the cash-flow and debt tests by nature).
    codes: list[str] = field(default_factory=list)


def free_cash_flow(year_data: dict, missing_capex_is_zero: bool) -> float | None:
    ocf = year_data.get("operating_cash_flow")
    if ocf is None:
        return None
    capex = year_data.get("capex")
    if capex is None:
        if not missing_capex_is_zero:
            return None
        capex = 0.0
    # Companies report capital spending as a positive "payment".
    return ocf - abs(capex)


def series(history: dict, metric: str, years: list[int]) -> dict[int, float]:
    return {y: history[y][metric] for y in years if y in history and metric in history[y]}


def fcf_series(history: dict, years: list[int], missing_capex_is_zero: bool) -> dict[int, float]:
    out = {}
    for y in years:
        if y in history:
            fcf = free_cash_flow(history[y], missing_capex_is_zero)
            if fcf is not None:
                out[y] = fcf
    return out


def grade_company(history: dict, years: list[int], q: dict) -> Grade:
    """Grade one company over the window `years` (oldest first) with settings `q`
    (the [quality] section of settings.toml)."""
    years = sorted(years)
    failures: list[str] = []
    codes: list[str] = []
    m: dict = {}

    ni = series(history, "net_income", years)
    m["years_of_data"] = len(ni)
    m["net_income_by_year"] = {str(y): v for y, v in ni.items()}

    # 1. Enough history, and recent.
    if len(ni) < q["min_years_of_data"]:
        codes.append("history"); failures.append(f"only {len(ni)} years of net income data (need {q['min_years_of_data']})")
        return Grade(False, failures, m, codes)
    if max(ni) < years[-1] - 1:
        codes.append("stale"); failures.append(f"no net income reported since {max(ni)}")
        return Grade(False, failures, m, codes)

    # 1b. Data sanity: net income far larger than revenue means a reporting/scale error
    #     in SEC's data (for example a figure filed in thousands as if in dollars).
    rev_all = series(history, "revenue", years)
    limit = q.get("max_net_income_to_revenue")
    if limit:
        bad = [y for y in ni if rev_all.get(y, 0) > 0 and abs(ni[y]) > limit * rev_all[y]]
        if bad:
            codes.append("data"); failures.append(f"data looks wrong: net income is more than {limit:g}x revenue in "
                            f"{', '.join(map(str, bad))}")
            return Grade(False, failures, m, codes)

    # 2. Consistent profits.
    loss_years = [y for y, v in ni.items() if v <= 0]
    m["loss_years"] = len(loss_years)
    if len(loss_years) > q["max_loss_years"]:
        codes.append("losses"); failures.append(f"lost money in {len(loss_years)} years ({', '.join(map(str, loss_years))})")

    # 3. Return on equity, recent years.
    eq = series(history, "equity", years)
    roe_window = years[-q["roe_years"]:]
    roes, negative_equity = [], False
    for y in roe_window:
        if y in ni and y in eq:
            if eq[y] <= 0:
                negative_equity = True
                continue
            # A sliver of equity (after big buybacks) makes ROE explode; cap each year
            # so one odd year can't carry the 5-year average.
            roes.append(min(ni[y] / eq[y], q.get("max_roe_per_year", float("inf"))))
    if negative_equity and not q["allow_negative_equity"]:
        codes.append("neg_equity"); failures.append("shareholders' equity is zero or negative (return on equity can't be judged)")
    needed = max(1, q["roe_years"] - 2)
    if len(roes) < needed:
        codes.append("roe_data"); failures.append(f"only {len(roes)} recent years with equity data (need {needed})")
        m["avg_roe"] = None
    else:
        m["avg_roe"] = round(mean(roes), 4)
        if m["avg_roe"] <= q["min_avg_roe"]:
            codes.append("roe"); failures.append(f"average return on equity {m['avg_roe']:.1%} is not above {q['min_avg_roe']:.0%}")

    # 4. Free cash flow.
    fcf = fcf_series(history, years, q["treat_missing_capex_as_zero"])
    m["fcf_by_year"] = {str(y): v for y, v in fcf.items()}
    neg_fcf = [y for y, v in fcf.items() if v <= 0]
    m["negative_fcf_years"] = len(neg_fcf)
    if len(fcf) < q["min_years_of_data"]:
        codes.append("fcf_data"); failures.append(f"only {len(fcf)} years of free cash flow data (need {q['min_years_of_data']})")
    elif len(neg_fcf) > q["max_negative_fcf_years"]:
        codes.append("fcf"); failures.append(f"free cash flow negative in {len(neg_fcf)} years")

    # 5. Debt vs earnings (latest year).
    latest_year = max(ni)
    latest_ni = ni[latest_year]
    debt_years = [y for y in years if y in history and "long_term_debt" in history[y] and y >= latest_year - 1]
    debt = history[max(debt_years)]["long_term_debt"] if debt_years else 0.0
    m["latest_year"] = latest_year
    m["latest_net_income"] = latest_ni
    m["long_term_debt"] = debt
    m["debt_reported"] = bool(debt_years)
    if latest_ni <= 0:
        codes.append("latest_loss"); failures.append("latest year's net income is not positive")
        m["debt_to_earnings"] = None
    else:
        m["debt_to_earnings"] = round(debt / latest_ni, 2)
        if debt > q["max_debt_to_earnings"] * latest_ni:
            codes.append("debt"); failures.append(f"long-term debt is {m['debt_to_earnings']}x net income (max {q['max_debt_to_earnings']}x)")

    # 6. Growing earnings.
    n = q["growth_compare_years"]
    ordered = [ni[y] for y in sorted(ni)]
    early, late = mean(ordered[:n]), mean(ordered[-n:])
    m["net_income_early_avg"], m["net_income_late_avg"] = early, late
    if late <= early:
        codes.append("growth"); failures.append("earnings are not growing (latest 3-year average not above earliest)")

    # 7. Size filter (skipped when the company reports no revenue tag, e.g. many banks).
    rev = series(history, "revenue", years)
    m["latest_revenue"] = rev[max(rev)] if rev else None
    if rev and rev[max(rev)] < q["min_latest_revenue"]:
        codes.append("size"); failures.append(f"latest revenue ${rev[max(rev)]:,.0f} is below the minimum")

    # 8. Buffett's extra tests: honest earnings, light spending and share count are hard
    #    tests; the $1 test and steady margins are signals (shown and scored, never a fail).
    checks, hard = buffett_checks(history, years, q)
    m["buffett_checks"] = checks
    for code, text in hard:
        codes.append(code); failures.append(text)

    return Grade(not failures, failures, m, codes)


# Codes of the hard tests that come from buffett_checks (so other rules can tell them apart).
EXTRA_CODES = {"accruals", "capex_heavy", "dilution"}
# Of those, the ones that don't apply to banks, insurers and brokers.
NOT_FOR_FINANCIALS = {"accruals", "capex_heavy"}


def _check(status: str, text: str, value=None) -> dict:
    return {"status": status, "value": value, "text": text}


def share_growth(shares: dict[int, float], split_jump: float) -> tuple[float | None, list[int]]:
    """Average yearly change in the diluted share count, and the years skipped as likely
    stock splits. SEC's older years aren't restated for later splits, so a jump of more
    than `split_jump` in one year (up or down) is treated as a split, not as dilution."""
    ys = sorted(y for y, v in shares.items() if v and v > 0)
    kept, splits = [], []
    for a, b in zip(ys, ys[1:]):
        per_year = (shares[b] / shares[a]) ** (1 / (b - a))
        if per_year > 1 + split_jump or per_year < 1 / (1 + split_jump):
            splits.append(b)
            continue
        kept.append((shares[b] / shares[a], b - a))
    span = sum(gap for _, gap in kept)
    if span < 4:
        return None, splits
    return prod(r for r, _ in kept) ** (1 / span) - 1, splits


def operating_margins(history: dict, years: list[int]) -> tuple[dict[int, float], str]:
    """Operating income / revenue by year; net income / revenue if no operating income."""
    for metric, label in (("operating_income", "operating"), ("net_income", "net")):
        out = {}
        for y in years:
            d = history.get(y) or {}
            rev, x = d.get("revenue"), d.get(metric)
            if rev and rev > 0 and x is not None and -1.0 <= x / rev <= 1.0:
                out[y] = x / rev
        if len(out) >= 5:
            return out, label
    return {}, ""


def buffett_checks(history: dict, years: list[int], q: dict, financial: bool = False
                   ) -> tuple[dict, list[tuple[str, str]]]:
    """Five more of Buffett's number tests. Returns ({name: {status, value, text}}, hard
    failures as [(code, text)]). Status is "pass", "fail" (hard tests), "warn" (signals),
    "no data" or "not used". Missing data never fails a company."""
    years = sorted(years)
    ni = series(history, "net_income", years)
    ocf = series(history, "operating_cash_flow", years)
    checks: dict[str, dict] = {}
    hard: list[tuple[str, str]] = []

    # 1. Honest earnings: cash from operations should broadly match reported profit.
    if financial:
        checks["honest_earnings"] = _check("not used", "not used for banks, insurers and brokers "
                                           "(their operating cash flow mixes in deposits and float)")
    else:
        both = [y for y in ni if y in ocf]
        total_ni = sum(ni[y] for y in both)
        if len(both) < 5 or total_ni <= 0:
            checks["honest_earnings"] = _check("no data", "not enough years of cash flow and profit to compare")
        else:
            ratio = round(sum(ocf[y] for y in both) / total_ni, 2)
            need = q["min_cash_to_earnings"]
            if ratio < need:
                text = (f"cash from operations was only {ratio:.0%} of reported net income over {len(both)} "
                        f"years (need {need:.0%}): profits not turning into cash")
                checks["honest_earnings"] = _check("fail", text, ratio)
                hard.append(("accruals", text))
            else:
                checks["honest_earnings"] = _check(
                    "pass", f"cash from operations was {ratio:.0%} of net income over {len(both)} years", ratio)

    # 2. Light spending: capital spending a modest share of cash from operations.
    if financial:
        checks["light_spending"] = _check("not used", "not used for banks, insurers and brokers")
    else:
        ys = [y for y in ocf if q["treat_missing_capex_as_zero"] or "capex" in history[y]]
        total_ocf = sum(ocf[y] for y in ys)
        total_capex = sum(abs(history[y].get("capex") or 0.0) for y in ys)
        limit = q["max_capex_to_cash"]
        if len(ys) < 5:
            checks["light_spending"] = _check("no data", "not enough years of cash flow data")
        elif total_ocf <= 0:
            text = f"cash from operations was negative over {len(ys)} years, so capital spending ate everything"
            checks["light_spending"] = _check("fail", text)
            hard.append(("capex_heavy", text))
        else:
            ratio = round(total_capex / total_ocf, 2)
            if ratio > limit:
                text = (f"capital spending took {ratio:.0%} of cash from operations over {len(ys)} years "
                        f"(max {limit:.0%}): a capital-hungry business")
                checks["light_spending"] = _check("fail", text, ratio)
                hard.append(("capex_heavy", text))
            else:
                checks["light_spending"] = _check(
                    "pass", f"capital spending took {ratio:.0%} of cash from operations over {len(ys)} years", ratio)

    # 3. Share count: shrinking or flat, not growing from dilution.
    shares = series(history, "diluted_shares", years)
    growth, splits = share_growth(shares, q["share_split_jump"])
    note = f" (skipped {', '.join(map(str, splits))} as likely stock splits)" if splits else ""
    if growth is None:
        checks["share_count"] = _check("no data", "not enough years of share counts" + note)
    else:
        growth = round(growth, 4)
        word = "shrank" if growth < -0.0005 else "grew" if growth > 0.0005 else "stayed flat"
        desc = f"diluted share count {word}" + (f" {abs(growth):.1%} a year" if word != "stayed flat" else "") + note
        if growth > q["max_share_growth"]:
            text = f"{desc} (max {q['max_share_growth']:.0%} a year): owners are being diluted"
            checks["share_count"] = _check("fail", text, growth)
            hard.append(("dilution", text))
        else:
            checks["share_count"] = _check("pass", desc, growth)

    # 4. The $1 test (signal): each $1 of retained earnings should have added at least $1
    #    of market value. Market value = the public float from the 10-K cover page (stock
    #    held by outside investors), the only market-value history in SEC's free data.
    n = q["dollar_test_years"]
    floats = series(history, "public_float", years)
    end = max((y for y in floats if y >= years[-1] - 1), default=None)
    start = end - n if end else None
    if end is None or start not in floats:
        checks["dollar_test"] = _check("no data", "no market-value (public float) history to test with")
    elif any(y not in ni for y in range(start + 1, end + 1)):
        checks["dollar_test"] = _check("no data", "missing a year of net income")
    else:
        retained = sum(ni[y] - abs((history[y].get("dividends") or 0.0)) - abs((history[y].get("buybacks") or 0.0))
                       for y in range(start + 1, end + 1))
        gained = floats[end] - floats[start]
        if retained <= 0:
            checks["dollar_test"] = _check("not used", f"paid out all its earnings {start + 1}-{end} (dividends "
                                           "and buybacks), so nothing was retained to test")
        else:
            ratio = round(gained / retained, 2)
            status = "pass" if ratio >= q["dollar_test_min"] else "warn"
            checks["dollar_test"] = _check(
                status, f"each $1 retained in {start + 1}-{end} added ${ratio:.2f} of market value "
                        f"(public float, need ${q['dollar_test_min']:.2f})", ratio)

    # 5. Steady margins (signal): a sign of pricing power.
    margins, kind = ({}, "") if financial else operating_margins(history, years)
    if not margins:
        checks["steady_margins"] = _check("not used" if financial else "no data",
                                          "not used for banks, insurers and brokers" if financial
                                          else "not enough years of revenue and profit")
    else:
        spread = round(pstdev(margins.values()), 4)
        vals = [margins[y] for y in sorted(margins)]
        early, late = mean(vals[:3]), mean(vals[-3:])
        problems = []
        if spread > q["max_margin_spread"]:
            problems.append(f"{kind} margin swung by {spread:.1%} (points) from year to year")
        if early > 0 and late < early * (1 - q["max_margin_decline"]):
            problems.append(f"{kind} margin fell from {early:.1%} to {late:.1%}")
        text = "; ".join(problems) if problems else f"{kind} margin steady around {mean(vals):.1%} (spread {spread:.1%})"
        checks["steady_margins"] = _check("warn" if problems else "pass", text, spread)
    return checks, hard
