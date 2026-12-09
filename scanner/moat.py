"""A numbers-only MOAT FOOTPRINT score (0-100) from SEC data.

A real moat (brand, network, cost advantage, switching costs) can't be read from a
spreadsheet; that's Warren's judgment. But durable moats leave footprints in the numbers:
high returns on equity year after year, steady gross and operating margins (pricing
power), profits that rarely fall hard, steady free cash flow, and light capital spending
(most of the cash a business makes is left over). This scores those footprints.
It is a proxy, not a judgment. Pure math, easy to test.
"""
from __future__ import annotations

from statistics import median, pstdev

from .grading import fcf_series, operating_margins, series

# weight, plain-English name
PARTS = {
    "roe_level": (25, "high return on equity (10-year median)"),
    "roe_consistency": (15, "return on equity above 15% year after year"),
    "margin_stability": (15, "steady gross margin (pricing power)"),
    "op_margin_stability": (10, "steady operating margin"),
    "profit_steadiness": (15, "profits that rarely fall hard"),
    "fcf_steadiness": (10, "free cash flow positive year after year"),
    "light_capex": (10, "light capital spending"),
}
# Parts that don't fit banks, insurers and brokers.
NOT_FOR_FINANCIALS = {"fcf_steadiness", "light_capex", "op_margin_stability"}


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def gross_margins(history: dict, years: list[int]) -> dict[int, float]:
    out = {}
    for y in years:
        d = history.get(y) or {}
        rev = d.get("revenue")
        if not rev or rev <= 0:
            continue
        if "gross_profit" in d:
            gm = d["gross_profit"] / rev
        elif "cost_of_revenue" in d:
            gm = (rev - abs(d["cost_of_revenue"])) / rev
        else:
            continue
        if -1.0 <= gm <= 1.0:       # ignore obvious data errors
            out[y] = gm
    return out


def moat_score(history: dict, years: list[int], missing_capex_is_zero: bool = True,
               financial: bool = False) -> dict:
    """financial=True for banks, insurers and brokers: their return-on-equity bars are
    lower (8% median earns nothing, 18% full marks, 'good year' = 12%), and free cash
    flow is left out because it doesn't measure what they earn."""
    years = sorted(years)
    ni = series(history, "net_income", years)
    eq = series(history, "equity", years)
    parts: dict[str, float] = {}

    roes = [ni[y] / eq[y] for y in years if y in ni and y in eq and eq[y] > 0]
    if len(roes) >= 3:
        # 10% median earns nothing, 25% or more earns full marks (8% and 18% for banks).
        lo, hi, good = (0.08, 0.18, 0.12) if financial else (0.10, 0.25, 0.15)
        parts["roe_level"] = _clamp((median(roes) - lo) / (hi - lo))
        parts["roe_consistency"] = sum(r >= good for r in roes) / len(roes)

    gms = gross_margins(history, years)
    if len(gms) >= 5:
        # A spread of 1 point or less earns full marks; 10 points or more earns nothing.
        parts["margin_stability"] = _clamp(1 - (pstdev(gms.values()) - 0.01) / 0.09)

    ordered = [ni[y] for y in sorted(ni)]
    if len(ordered) >= 3:
        steady = sum(1 for a, b in zip(ordered, ordered[1:]) if b > 0 and (a <= 0 or b >= 0.8 * a))
        parts["profit_steadiness"] = steady / (len(ordered) - 1)

    fcf = {} if financial else fcf_series(history, years, missing_capex_is_zero)
    if len(fcf) >= 3:
        parts["fcf_steadiness"] = sum(v > 0 for v in fcf.values()) / len(fcf)

    if not financial:
        oms, _ = operating_margins(history, years)
        if len(oms) >= 5:
            # Same scale as the gross margin: 1 point of spread or less = full marks.
            parts["op_margin_stability"] = _clamp(1 - (pstdev(oms.values()) - 0.01) / 0.09)
        ys = [y for y in years if (history.get(y) or {}).get("operating_cash_flow") is not None
              and (missing_capex_is_zero or "capex" in history[y])]
        total_ocf = sum(history[y]["operating_cash_flow"] for y in ys)
        if len(ys) >= 3:
            if total_ocf <= 0:
                parts["light_capex"] = 0.0
            else:
                ratio = sum(abs(history[y].get("capex") or 0.0) for y in ys) / total_ocf
                # Capital spending of 25% of operating cash or less = full marks; 70% or more = none.
                parts["light_capex"] = _clamp(1 - (ratio - 0.25) / 0.45)

    if not parts:
        return {"score": None, "label": "not enough data", "parts": {}, "missing": list(PARTS)}
    total_w = sum(PARTS[k][0] for k in parts)
    score = round(100 * sum(PARTS[k][0] * v for k, v in parts.items()) / total_w)
    label = "strong" if score >= 75 else "moderate" if score >= 55 else "weak"
    return {"score": score, "label": label,
            "parts": {k: round(v, 3) for k, v in parts.items()},
            "median_roe": round(median(roes), 4) if roes else None,
            "gross_margin_spread": round(pstdev(gms.values()), 4) if len(gms) >= 5 else None,
            "missing": [k for k in PARTS if k not in parts and not (financial and k in NOT_FOR_FINANCIALS)],
            "financial_rules": financial}


def describe(m: dict | None) -> str:
    """One line for emails: 'Moat footprint 82/100 (strong): ...'"""
    if not m or m.get("score") is None:
        return ""
    best = sorted(m["parts"].items(), key=lambda kv: -kv[1])
    strong = [PARTS[k][1] for k, v in best if v >= 0.8][:2]
    weak = [PARTS[k][1] for k, v in best if v < 0.5][:2]
    bits = []
    if strong:
        bits.append("strong on " + " and ".join(strong))
    if weak:
        bits.append("weak on " + " and ".join(weak))
    if "margin_stability" in m.get("missing", []):
        bits.append("no gross-margin data")
    return (f"Moat footprint {m['score']}/100 ({m['label']}), a numbers-only proxy, not a judgment"
            + (": " + "; ".join(bits) if bits else "") + ".")
