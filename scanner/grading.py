"""Buffett-style quality grading. Pure math: no internet, easy to test.

Input for one company: {year: {"net_income": .., "revenue": .., "operating_cash_flow": ..,
"capex": .., "equity": .., "long_term_debt": ..}} with any metric possibly missing.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from statistics import mean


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

    return Grade(not failures, failures, m, codes)
