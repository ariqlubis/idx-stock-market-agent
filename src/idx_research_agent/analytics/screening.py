from dataclasses import dataclass
from operator import ge, gt, le, lt

from idx_research_agent.analytics.prices import RETURN_PERIODS
from idx_research_agent.insights import range_position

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
    """The METRICS of one stock, from its price_summary."""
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
