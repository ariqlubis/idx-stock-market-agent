from dataclasses import dataclass
from functools import lru_cache
from operator import ge, gt, le, lt

import pandas as pd

from idx_research_agent.insights import range_position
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


def sma(closes: pd.Series, window: int) -> float | None:
    if len(closes) < window:
        return None
    return float(closes.iloc[-window:].mean())


def rsi_wilder(closes: pd.Series, period: int = 14) -> float | None:
    """Latest RSI with Wilder's smoothing, seeded with the mean of the first `period` changes.

    Returns None with fewer than period + 1 closes, or when prices never moved (RSI undefined).
    """
    if len(closes) < period + 1:
        return None
    changes = closes.diff().iloc[1:]
    gains, losses = changes.clip(lower=0), -changes.clip(upper=0)
    avg_gain, avg_loss = gains.iloc[:period].mean(), losses.iloc[:period].mean()
    for gain, loss in zip(gains.iloc[period:], losses.iloc[period:], strict=True):
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_gain == 0 and avg_loss == 0:
        return None
    if avg_loss == 0:
        return 100.0
    return float(100 - 100 / (1 + avg_gain / avg_loss))


def macd(
    closes: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[float, float, float] | None:
    """Latest (MACD line, signal line, histogram).

    EMAs are seeded with the first close (pandas adjust=False), so we require
    slow + signal bars before reporting to keep the seed's influence small.
    """
    if len(closes) < slow + signal:
        return None
    line = closes.ewm(span=fast, adjust=False).mean() - closes.ewm(span=slow, adjust=False).mean()
    signal_line = line.ewm(span=signal, adjust=False).mean()
    return (
        float(line.iloc[-1]),
        float(signal_line.iloc[-1]),
        float(line.iloc[-1] - signal_line.iloc[-1]),
    )


# Every page view needs all stocks of an index, but their histories rarely change. Read-only:
# the callers share the returned dict.
@lru_cache(maxsize=200)  # twice the largest list
def price_summary(history: PriceHistory) -> dict[str, float | None]:
    """Metric name -> value; None where data is not enough. All values are as of history.as_of."""
    frame = to_frame(history)
    closes = frame["close"]
    # Adjusted close removes dividend/split drops from returns. Only a source without any gets the
    # close instead: switching over one missing value would change every return unnoticed.
    has_adjusted = frame["adjusted_close"].notna().any()
    returns_on = frame["adjusted_close"] if has_adjusted else closes

    summary: dict[str, float | None] = {"Latest close": float(closes.iloc[-1])}
    for label, sessions in RETURN_PERIODS.items():
        summary[f"Return {label} (%)"] = return_pct(returns_on, sessions)
    has_year = len(frame) >= 252
    summary["52-week high"] = float(frame["high"].iloc[-252:].max()) if has_year else None
    summary["52-week low"] = float(frame["low"].iloc[-252:].min()) if has_year else None
    summary["Average volume 20d"] = average_volume(frame["volume"], 20)
    summary["Volume vs 20d average (%)"] = volume_vs_average_pct(frame["volume"], 20)
    for window in (20, 50, 200):
        summary[f"SMA {window}"] = sma(closes, window)
    summary["RSI 14"] = rsi_wilder(closes, 14)
    lines = macd(closes)
    summary["MACD line"], summary["MACD signal"], summary["MACD histogram"] = lines or (None,) * 3
    return summary


# Metric id used by the agent -> key in glossary.ALL_TERMS, where its formula is.
METRICS = {
    "close": "Latest close",
    **{f"return_{label.lower()}_pct": f"Return {label} (%)" for label in RETURN_PERIODS},
    "rsi_14": "RSI 14",
    "macd_histogram_pct": "MACD histogram (% of close)",
    **{f"pct_above_sma_{n}": f"Price vs SMA {n} (%)" for n in (20, 50, 200)},
    "volume_pct_above_avg_20d": "Volume vs 20d average (%)",
    "average_volume_20d": "Average volume 20d",
    "position_52w_pct": "52-week position (%)",
}
OPERATORS = {">": gt, ">=": ge, "<": lt, "<=": le}


@dataclass(frozen=True)
class Condition:
    metric: str
    operator: str
    value: float


@dataclass(frozen=True)
class Screen:
    matched: list[str]  # symbols in the requested order
    missing: list[str]  # symbols without one of the figures needed, so neither match nor not


def metric_values(summary: dict[str, float | None]) -> dict[str, float | None]:
    close = summary["Latest close"]
    derived = {
        f"Price vs SMA {n} (%)": percent_above(close, summary[f"SMA {n}"]) for n in (20, 50, 200)
    }
    # In rupiah the histogram grows with the share price, so it cannot be ranked between stocks.
    histogram = summary["MACD histogram"]
    derived["MACD histogram (% of close)"] = (
        None if histogram is None or not close else histogram / close * 100
    )
    derived["52-week position (%)"] = (
        None
        if close is None
        else range_position(close, summary["52-week low"], summary["52-week high"])
    )
    available = summary | derived
    return {metric: available[term] for metric, term in METRICS.items()}


def percent_above(value: float | None, reference: float | None) -> float | None:
    """(value / reference - 1) * 100, or None if either is missing."""
    if value is None or not reference:
        return None
    return (value / reference - 1) * 100


def screen(
    stocks: dict[str, dict[str, float | None]],
    conditions: list[Condition],
    sort_by: str,
    descending: bool,
) -> Screen:
    """Stocks that meet every condition, sorted; equal values in alphabetical order."""
    needed = {sort_by, *(condition.metric for condition in conditions)}
    matched: list[tuple[float, str]] = []
    missing = []
    for symbol, values in sorted(stocks.items()):
        known = {metric: value for metric in needed if (value := values[metric]) is not None}
        if len(known) < len(needed):
            missing.append(symbol)
        elif all(OPERATORS[c.operator](known[c.metric], c.value) for c in conditions):
            matched.append((known[sort_by], symbol))
    matched.sort(key=lambda item: -item[0] if descending else item[0])
    return Screen([symbol for _, symbol in matched], missing)
