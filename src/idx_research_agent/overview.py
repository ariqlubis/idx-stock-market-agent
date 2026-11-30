from typing import Any

from idx_research_agent import live
from idx_research_agent.analytics.summary import price_summary
from idx_research_agent.feed import Loaded
from idx_research_agent.models import PriceHistory, Quote


def stock_rows(
    symbols: tuple[str, ...],
    histories: dict[str, Loaded[PriceHistory]],
    quotes: dict[str, Loaded[Quote]],
) -> list[dict[str, Any]]:
    """One row per stock; a stock without prices stays in the list as not available."""
    rows: list[dict[str, Any]] = []
    for symbol in symbols:
        history = histories[symbol].value
        if history is None:
            rows.append({"symbol": symbol, "available": False, "error": histories[symbol].error})
            continue
        summary = price_summary(history)
        rows.append(
            {
                "symbol": symbol,
                "available": True,
                "name": history.company_name,
                "history": history,
                "summary": summary,
                "shown": live.shown_price(history, quotes[symbol].value, summary["Return 1D (%)"]),
                "error": histories[symbol].error or quotes[symbol].error,
            }
        )
    return rows


def market_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Headline numbers for the LQ45 list; skips stocks whose values are missing.

    Changes are counted only for stocks whose price is from the newest trading day, so a
    live change is never averaged with another day's.
    """
    shown = [(r["symbol"], r["shown"]) for r in rows if r["available"]]
    newest = max((price.day for _, price in shown), default=None)
    day = [(s, p) for s, p in shown if p.day == newest and p.change is not None]
    changes = [price.change for _, price in day]
    volume = [
        (r["symbol"], r["summary"]["Volume vs 20d average (%)"]) for r in rows if r["available"]
    ]
    volume = [(s, v) for s, v in volume if v is not None]
    rsi = [(r["symbol"], r["summary"]["RSI 14"]) for r in rows if r["available"]]
    rsi = [(s, v) for s, v in rsi if v is not None]
    return {
        "up": sum(1 for v in changes if v > 0),
        "down": sum(1 for v in changes if v < 0),
        "counted": len(changes),
        "total": len(rows),
        "live": any(price.quote for _, price in day),
        "corporate_action": [symbol for symbol, price in day if price.note],
        "average_day": sum(changes) / len(changes) if changes else None,
        "most_active": max(volume, key=lambda item: item[1]) if volume else None,
        "highest_rsi": max(rsi, key=lambda item: item[1]) if rsi else None,
    }
