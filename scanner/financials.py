"""Buffett-style rules for banks, insurers and brokers.

Their free cash flow and debt don't mean what they mean for other businesses
(deposits and insurance float are part of how they earn), so the normal tests and
the cash-flow valuation don't fit. Buffett judges them on:
  - steady, high returns on equity, year after year,
  - growing book value (shareholders' equity),
  - sensible leverage (enough owners' money behind the balance sheet),
  - profits that rarely turn to losses and grow over time.
They're valued on earnings instead of free cash flow, more conservatively. REITs are left to Warren.
Pure math, easy to test.
"""
from __future__ import annotations

from statistics import mean, median

from .grading import Grade, buffett_checks, series
from .valuation import Valuation, dcf_value, historical_growth


def grade_financial(history: dict, years: list[int], kind: str, q: dict, f: dict) -> Grade:
    years = sorted(years)
    failures, codes, m = [], [], {}
    ni = series(history, "net_income", years)
    eq = series(history, "equity", years)
    m["years_of_data"] = len(ni)
    m["net_income_by_year"] = {str(y): v for y, v in ni.items()}
    m["fcf_by_year"] = {}
    m["rules"] = f"financial ({kind})"

    def fail(code, text):
        codes.append(code)
        failures.append(text)

    if len(ni) < q["min_years_of_data"]:
        fail("history", f"only {len(ni)} years of net income data")
        return Grade(False, failures, m, codes)
    if max(ni) < years[-1] - 1:
        fail("stale", f"no net income reported since {max(ni)}")
        return Grade(False, failures, m, codes)

    losses = [y for y, v in ni.items() if v <= 0]
    m["loss_years"] = len(losses)
    if len(losses) > q["max_loss_years"]:
        fail("losses", f"lost money in {len(losses)} years")

    roes = {y: min(ni[y] / eq[y], q.get("max_roe_per_year", 1.0)) for y in ni if y in eq and eq[y] > 0}
    recent = [roes[y] for y in years[-q["roe_years"]:] if y in roes]
    m["avg_roe"] = round(mean(recent), 4) if recent else None
    if len(recent) < max(1, q["roe_years"] - 2):
        fail("roe_data", "not enough years with equity data")
    elif m["avg_roe"] < f["min_avg_roe"]:
        fail("roe", f"average return on equity {m['avg_roe']:.1%} is below {f['min_avg_roe']:.0%}")
    good = sum(1 for r in roes.values() if r >= f["min_roe_each_year"])
    m["good_roe_years"] = good
    if roes and good / len(roes) < f["min_share_of_good_roe_years"]:
        fail("roe_consistency", f"return on equity reached {f['min_roe_each_year']:.0%} in only "
                                f"{good} of {len(roes)} years")

    eq_years = sorted(eq)
    if len(eq_years) >= 5 and eq[eq_years[0]] > 0:
        span = eq_years[-1] - eq_years[0]
        growth = (eq[eq_years[-1]] / eq[eq_years[0]]) ** (1 / span) - 1 if eq[eq_years[-1]] > 0 else -1
        m["book_value_growth"] = round(growth, 4)
        if growth < f["min_book_value_growth"]:
            fail("book_growth", f"book value grew only {growth:.1%} a year")
    else:
        fail("book_data", "not enough years of book value")

    assets = series(history, "assets", years)
    if assets and eq_years:
        y = max(set(assets) & set(eq)) if set(assets) & set(eq) else None
        if y:
            ratio = eq[y] / assets[y] if assets[y] else 0
            m["equity_to_assets"] = round(ratio, 4)
            need = f["min_equity_to_assets"].get(kind, 0.08)
            if ratio < need:
                fail("leverage", f"owners' equity is only {ratio:.1%} of assets (need {need:.0%})")
    else:
        m["equity_to_assets"] = None

    n = q["growth_compare_years"]
    ordered = [ni[y] for y in sorted(ni)]
    early, late = mean(ordered[:n]), mean(ordered[-n:])
    if late <= early:
        fail("growth", "earnings are not growing (latest 3-year average not above earliest)")

    # Buffett's extra tests that fit a bank or insurer: the share count (hard) and the $1
    # test (signal). Cash-conversion, capital-spending and margin tests don't apply.
    checks, hard = buffett_checks(history, years, q, financial=True)
    m["buffett_checks"] = checks
    for code, text in hard:
        fail(code, text)

    latest = max(ni)
    m.update(latest_year=latest, latest_net_income=ni[latest], negative_fcf_years=None,
             long_term_debt=None, debt_reported=False, debt_to_earnings=None,
             latest_revenue=None, net_income_early_avg=early, net_income_late_avg=late)
    return Grade(not failures, failures, m, codes)


def value_financial(ni_by_year: dict[int, float], shares: float, v: dict, f: dict,
                    growth_compare_years: int = 3) -> Valuation | None:
    """Like the normal valuation, but more conservative, because a bank's or insurer's
    earnings are leveraged and can swing: owner earnings = the MIDDLE (median) net
    income of the last 3 years, so one-time gains don't count; growth capped lower; and
    a higher return demanded (the [financials] discount rate)."""
    if not shares or shares <= 0:
        return None
    ys = sorted(ni_by_year)
    recent = [ni_by_year[y] for y in ys[-v["owner_earnings_years"]:]]
    if not recent or median(recent) <= 0:
        return None
    oe = median(recent)
    hist = historical_growth(ni_by_year, growth_compare_years)
    g = min(max(hist if hist is not None else 0.0, v["min_growth_rate"]), f["max_growth_rate"])
    total = dcf_value(oe, g, v["growth_years"], v["terminal_growth_rate"],
                      f.get("discount_rate", v["discount_rate"]))
    per_share = total / shares
    return Valuation(owner_earnings=oe, historical_growth=hist, growth_used=g,
                     intrinsic_value_total=total, intrinsic_value_per_share=round(per_share, 2),
                     buy_below=round(per_share * (1 - v["margin_of_safety"]), 2))
