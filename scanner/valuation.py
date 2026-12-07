"""Conservative intrinsic value (two-stage discounted owner earnings). Pure math."""
from __future__ import annotations

from dataclasses import dataclass
from statistics import mean


@dataclass
class Valuation:
    owner_earnings: float          # dollars per year, whole company
    historical_growth: float | None
    growth_used: float
    intrinsic_value_total: float
    intrinsic_value_per_share: float
    buy_below: float


def cagr(start: float, end: float, years: float) -> float | None:
    if start <= 0 or end <= 0 or years <= 0:
        return None
    return (end / start) ** (1.0 / years) - 1.0


def historical_growth(values_by_year: dict[int, float], n: int) -> float | None:
    """Growth from the average of the earliest n years to the average of the latest n
    years, per year, measured between the middles of those two windows."""
    years = sorted(values_by_year)
    if len(years) < 2 * n:
        n = max(1, len(years) // 2)
    if len(years) < 2:
        return None
    early_years, late_years = years[:n], years[-n:]
    if any(values_by_year[y] <= 0 for y in early_years + late_years):
        return None   # growth from a loss or negative cash flow isn't meaningful
    span = mean(late_years) - mean(early_years)
    return cagr(mean(values_by_year[y] for y in early_years),
                mean(values_by_year[y] for y in late_years), span)


def dcf_value(owner_earnings: float, growth: float, growth_years: int,
              terminal_growth: float, discount_rate: float) -> float:
    """Value today of owner earnings that grow at `growth` for `growth_years`, then at
    `terminal_growth` forever, discounted at `discount_rate`."""
    if discount_rate <= terminal_growth:
        raise ValueError("discount rate must be above the terminal growth rate")
    value, cash = 0.0, owner_earnings
    for year in range(1, growth_years + 1):
        cash *= 1 + growth
        value += cash / (1 + discount_rate) ** year
    terminal = cash * (1 + terminal_growth) / (discount_rate - terminal_growth)
    value += terminal / (1 + discount_rate) ** growth_years
    return value


def value_company(fcf_by_year: dict[int, float], ni_by_year: dict[int, float],
                  shares: float, v: dict, growth_compare_years: int = 3) -> Valuation | None:
    """`v` is the [valuation] section of settings.toml. Returns None when owner
    earnings are not positive or the share count is unknown."""
    if not shares or shares <= 0 or not fcf_by_year:
        return None
    recent = [fcf_by_year[y] for y in sorted(fcf_by_year)[-v["owner_earnings_years"]:]]
    owner_earnings = mean(recent)
    if owner_earnings <= 0:
        return None
    hist = historical_growth(fcf_by_year, growth_compare_years)
    if hist is None:   # free cash flow started negative: fall back to earnings growth
        hist = historical_growth(ni_by_year, growth_compare_years)
    growth = v["min_growth_rate"] if hist is None else hist
    growth = max(v["min_growth_rate"], min(v["max_growth_rate"], growth))
    total = dcf_value(owner_earnings, growth, v["growth_years"],
                      v["terminal_growth_rate"], v["discount_rate"])
    per_share = total / shares
    return Valuation(
        owner_earnings=owner_earnings,
        historical_growth=None if hist is None else round(hist, 4),
        growth_used=round(growth, 4),
        intrinsic_value_total=total,
        intrinsic_value_per_share=round(per_share, 2),
        buy_below=round(per_share * (1 - v["margin_of_safety"]), 2),
    )
