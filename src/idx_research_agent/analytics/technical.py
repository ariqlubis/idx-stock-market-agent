import pandas as pd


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
