"""Decides which quality stocks to flag. Pure math, easy to test."""
from __future__ import annotations

REASON_TEXT = {
    "below_buy": "At or below buy-below price",
    "down_1d": "Down sharply in one day",
    "down_1m": "Down sharply over about a month",
    "near_buy": "Within reach of buy-below price",
    "new_report": "New report filed",
    "filing_change": "New report changes the grade or value",
    "insider_buy": "Insider bought shares",
    "insider_buy_after_drop": "Insider bought shares after a drop",
    "berkshire_buy": "Berkshire Hathaway bought",
    "berkshire_sell": "Berkshire Hathaway sold",
    "health": "Scanner problem",
}


def _near(stock: dict, price: float, s: dict, extra: dict, verb: str) -> list[dict]:
    bb = stock.get("buy_below")
    near = s.get("near_buy_below", 0)
    if not bb or not near or price <= bb or price > bb * (1 + near):
        return []
    return [{**_base(stock, price), **extra, "reason": "near_buy",
             "detail": f"{verb} ${price:,.2f}, {price / bb - 1:.1%} above buy-below ${bb:,.2f}"}]


def _pct(new: float, old: float) -> float | None:
    if not old:
        return None
    # Rounded so that an exact 10.00% drop counts as 10% (avoids tiny float errors).
    return round(new / old - 1.0, 8)


def _base(stock: dict, price: float) -> dict:
    iv = stock.get("intrinsic_value")
    bb = stock.get("buy_below")
    return {
        "ticker": stock["ticker"],
        "name": stock.get("name", ""),
        "price": round(price, 2),
        "intrinsic_value": iv,
        "buy_below": bb,
        # Positive = price is below intrinsic value by this much.
        "discount_to_value": round(1 - price / iv, 4) if iv else None,
        # Negative = price is below the buy-below price by this much.
        "vs_buy_below": round(price / bb - 1, 4) if bb else None,
        "cik": stock.get("cik"),
        "valuation_note": stock.get("valuation_note"),
        "latest_report": (stock.get("latest_report") or {}).get("summary"),
        "report_warnings": (stock.get("latest_report") or {}).get("warnings") or [],
        "quality": _quality(stock),
    }


def _quality(stock: dict) -> dict:
    """The few quality numbers an email shows in one line."""
    m = stock.get("metrics") or {}
    out = {k: m.get(k) for k in ("years_of_data", "loss_years", "avg_roe_5y", "negative_fcf_years",
                                 "debt_to_earnings", "growth_used", "rules", "book_value_growth",
                                 "equity_to_assets")}
    out["moat"] = stock.get("moat")
    # Buffett's signal tests that came out "warn" (the $1 test, steady margins).
    checks = stock.get("buffett_checks") or {}
    out["buffett_warnings"] = [c["text"] for c in checks.values() if c.get("status") == "warn"]
    return out


def nightly_flags(stock: dict, close: float | None, prev_close: float | None,
                  month_close: float | None, s: dict) -> list[dict]:
    """`s` is the [nightly] section of settings.toml."""
    if close is None:
        return []
    out = []
    d1 = _pct(close, prev_close) if prev_close else None
    d30 = _pct(close, month_close) if month_close else None
    extra = {"change_1d": None if d1 is None else round(d1, 4),
             "change_1m": None if d30 is None else round(d30, 4)}
    if d1 is not None and d1 <= -s["one_day_drop"]:
        out.append({**_base(stock, close), **extra, "reason": "down_1d",
                    "detail": f"closed {d1:.1%} vs previous close ${prev_close:,.2f}"})
    if d30 is not None and d30 <= -s["one_month_drop"]:
        out.append({**_base(stock, close), **extra, "reason": "down_1m",
                    "detail": f"closed {d30:.1%} vs ${month_close:,.2f} about a month earlier"})
    bb = stock.get("buy_below")
    if s["flag_below_buy_price"] and bb and close <= bb:
        out.append({**_base(stock, close), **extra, "reason": "below_buy",
                    "detail": f"closed at ${close:,.2f}, at or below buy-below ${bb:,.2f}"})
    out += _near(stock, close, s, extra, "closed at")
    return out


def intraday_flags(stock: dict, quote: dict, s: dict) -> list[dict]:
    """`quote` is a Finnhub quote {c, pc, dp, t}; `s` is the [intraday] section."""
    price, prev = float(quote["c"]), float(quote["pc"])
    change = _pct(price, prev)
    extra = {"change_1d": None if change is None else round(change, 4)}
    out = []
    if change is not None and change <= -s["one_day_drop"]:
        out.append({**_base(stock, price), **extra, "reason": "down_1d",
                    "detail": f"trading {change:.1%} vs yesterday's close ${prev:,.2f}"})
    bb = stock.get("buy_below")
    if s["flag_below_buy_price"] and bb and price <= bb:
        out.append({**_base(stock, price), **extra, "reason": "below_buy",
                    "detail": f"trading at ${price:,.2f}, at or below buy-below ${bb:,.2f}"})
    out += _near(stock, price, s, extra, "trading at")
    return out
