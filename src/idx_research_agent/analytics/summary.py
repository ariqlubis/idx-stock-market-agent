from idx_research_agent.analytics import prices, technical
from idx_research_agent.models import PriceHistory

# 253 bars cover the 1Y return and SMA 200; 400 calendar days comfortably hold them.
LOOKBACK_DAYS = 400


def price_summary(history: PriceHistory) -> dict[str, float | None]:
    """Metric name -> value; None where data is not enough. All values are as of history.as_of."""
    frame = prices.to_frame(history)
    closes = frame["close"]
    # Adjusted close removes dividend/split drops from returns. Only a source without any gets the
    # close instead: switching over one missing value would change every return unnoticed.
    has_adjusted = frame["adjusted_close"].notna().any()
    returns_on = frame["adjusted_close"] if has_adjusted else closes

    summary: dict[str, float | None] = {"Latest close": float(closes.iloc[-1])}
    for label, sessions in prices.RETURN_PERIODS.items():
        summary[f"Return {label} (%)"] = prices.return_pct(returns_on, sessions)
    has_year = len(frame) >= 252
    summary["52-week high"] = float(frame["high"].iloc[-252:].max()) if has_year else None
    summary["52-week low"] = float(frame["low"].iloc[-252:].min()) if has_year else None
    summary["Average volume 20d"] = prices.average_volume(frame["volume"], 20)
    summary["Volume vs 20d average (%)"] = prices.volume_vs_average_pct(frame["volume"], 20)
    for window in (20, 50, 200):
        summary[f"SMA {window}"] = technical.sma(closes, window)
    summary["RSI 14"] = technical.rsi_wilder(closes, 14)
    macd = technical.macd(closes)
    summary["MACD line"], summary["MACD signal"], summary["MACD histogram"] = macd or (None,) * 3
    return summary
