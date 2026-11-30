import pandas as pd

from idx_research_agent.models import PriceBar, PriceHistory, Quote

RETURN_PERIODS = {"1D": 1, "1W": 5, "1M": 21, "3M": 63, "6M": 126, "1Y": 252}


def to_frame(history: PriceHistory) -> pd.DataFrame:
    """Bars as floats indexed by trade date. Decimal is kept in records, float is fine for stats."""
    frame = pd.DataFrame(
        {
            "close": [float(b.close) for b in history.bars],
            "adjusted_close": [
                float(b.adjusted_close) if b.adjusted_close is not None else None
                for b in history.bars
            ],
            "high": [float(b.high) for b in history.bars],
            "low": [float(b.low) for b in history.bars],
            "volume": [float(b.volume) for b in history.bars],
        },
        index=[b.trade_date for b in history.bars],
        dtype="float64",
    )
    return frame


def return_pct(prices: pd.Series, sessions: int) -> float | None:
    """(P_t / P_(t-n) - 1) * 100, or None if either price is missing."""
    if len(prices) < sessions + 1:
        return None
    start, end = prices.iloc[-sessions - 1], prices.iloc[-1]
    if pd.isna(start) or pd.isna(end):
        return None
    return float((end / start - 1) * 100)


def average_volume(volume: pd.Series, sessions: int = 20) -> float | None:
    if len(volume) < sessions:
        return None
    return float(volume.iloc[-sessions:].mean())


def volume_vs_average_pct(volume: pd.Series, sessions: int = 20) -> float | None:
    """Latest volume against the mean of the previous `sessions` bars, in percent."""
    if len(volume) < sessions + 1:
        return None
    previous_mean = volume.iloc[-sessions - 1 : -1].mean()
    if previous_mean == 0:  # no trading in the window: the ratio is undefined
        return None
    return float((volume.iloc[-1] / previous_mean - 1) * 100)


def previous_bar(quote: Quote, history: PriceHistory) -> PriceBar | None:
    """The last finished session before the quote's own trading day.

    Comparing dates keeps this right after the close and on holidays, when the history
    already contains the quote's session.
    """
    earlier = [bar for bar in history.bars if bar.trade_date < quote.trade_date]
    return earlier[-1] if earlier else None


def live_change_pct(quote: Quote, history: PriceHistory) -> float | None:
    """(live price / close of the previous session - 1) * 100, on unadjusted prices."""
    bar = previous_bar(quote, history)
    if bar is None or bar.close == 0:
        return None
    return float((quote.price / bar.close - 1) * 100)
