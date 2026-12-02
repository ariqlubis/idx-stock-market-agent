import random
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from idx_research_agent.analysis.metrics import metric_values, price_summary
from idx_research_agent.data import indices
from idx_research_agent.data.yahoo import ProviderError
from idx_research_agent.market import JAKARTA
from idx_research_agent.models import IndexValue, PriceBar, PriceHistory, Quote

NOW = datetime(2026, 11, 30, 14, 26, tzinfo=JAKARTA)  # Monday, second session
TRADED_AT = NOW - timedelta(minutes=10)
LAST_SESSION = date(2026, 11, 27)
SESSIONS = 275
STOPPED = "ADHI"  # has not traded for 70 sessions
UNKNOWN = "ZZZZ"  # the source does not know it
SOURCE_NAME = "Synthetic evaluation data"


class SyntheticMarket:
    """Made-up prices, the same in every run. They differ from the real ones on purpose: a figure
    the model recalls instead of asking a tool is then wrong."""

    def __init__(self) -> None:
        symbols = (*indices.ALL_MEMBERS, STOPPED)
        self.histories = {symbol: make_history(symbol) for symbol in symbols}

    def fetch_daily_prices(self, symbol: str, start: date, end: date) -> PriceHistory:
        if symbol not in self.histories:
            raise ProviderError(f"{symbol}.JK not found on Yahoo Finance")
        return self.histories[symbol]

    def fetch_quote(self, symbol: str) -> Quote:
        history = self.fetch_daily_prices(symbol, LAST_SESSION, LAST_SESSION)
        if symbol == STOPPED:
            bar = next(bar for bar in reversed(history.bars) if bar.volume)
            traded_at = datetime.combine(bar.trade_date, TRADED_AT.time(), JAKARTA)
            return make_quote(history, bar.close, traded_at)
        move = Decimal(random.Random(f"live {symbol}").choice([-3, -2, -1, 1, 2, 3]))  # noqa: S311
        return make_quote(history, history.bars[-1].close + move * 5, TRADED_AT)

    def fetch_index_value(self, name: str) -> IndexValue:
        previous = Decimal(random.Random(f"index {name}").randrange(200, 8000))  # noqa: S311
        return IndexValue(
            name=name,
            value=previous + 3,
            previous_close=previous,
            traded_at=TRADED_AT.astimezone(UTC),
            retrieved_at=NOW.astimezone(UTC),
            source_name=SOURCE_NAME,
            source_url=f"https://example.test/{name}",
        )

    def metric(self, symbol: str, name: str) -> float:
        """A figure as the tools report it, computed by the tested functions."""
        value = price_summary(self.histories[symbol])[name]
        if value is None:
            raise ValueError(f"{symbol} has no {name}")
        return value

    def live_change_pct(self, symbol: str) -> float:
        close = self.histories[symbol].bars[-1].close
        price = self.fetch_quote(symbol).price
        return float((price / close - 1) * 100)

    def ranked(self, metric: str, highest_first: bool) -> list[str]:
        values = {
            symbol: metric_values(price_summary(self.histories[symbol]))[metric]
            for symbol in indices.LQ45.members
        }
        known = {symbol: value for symbol, value in values.items() if value is not None}
        return sorted(known, key=lambda symbol: known[symbol], reverse=highest_first)

    def count_above_zero(self, metric: str) -> int:
        summaries = [price_summary(self.histories[symbol]) for symbol in indices.LQ45.members]
        values = [metric_values(summary)[metric] for summary in summaries]
        return sum(value is not None and value > 0 for value in values)

    def count_live(self, rising: bool) -> int:
        changes = [self.live_change_pct(symbol) for symbol in indices.LQ45.members]
        return sum(change > 0 if rising else change < 0 for change in changes)


def make_history(symbol: str) -> PriceHistory:
    chance = random.Random(symbol)  # noqa: S311 - repeatable, not secret
    close = Decimal(chance.randrange(400, 2000) * 5)
    drift = chance.choice([-1, 0, 1])
    bars = []
    for number, day in enumerate(weekdays(SESSIONS, LAST_SESSION)):
        silent = symbol == STOPPED and number >= SESSIONS - 70
        if not silent:
            step = round(float(close) * chance.gauss(drift * 0.001, 0.015) / 5) * 5
            close = max(close + step, Decimal(100))
        bars.append(
            PriceBar(
                trade_date=day,
                open=close,
                high=close if silent else close + 5 * chance.randrange(1, 6),
                low=close if silent else close - 5 * chance.randrange(1, 6),
                close=close,
                adjusted_close=close,
                volume=0 if silent else chance.randrange(20_000, 90_000) * 100,
            )
        )
    return PriceHistory(
        symbol=symbol,
        company_name=f"PT {symbol} Sintetis Tbk",
        currency="IDR",
        bars=tuple(bars),
        source_name=SOURCE_NAME,
        source_url=f"https://example.test/{symbol}",
        retrieved_at=NOW.astimezone(UTC),
        is_delayed=True,
        limitations=("Synthetic data for evaluation.",),
    )


def make_quote(history: PriceHistory, price: Decimal, traded_at: datetime) -> Quote:
    return Quote(
        symbol=history.symbol,
        price=price,
        volume=1_234_500,
        traded_at=traded_at.astimezone(UTC),
        currency="IDR",
        source_name=SOURCE_NAME,
        source_url=history.source_url,
        retrieved_at=NOW.astimezone(UTC),
        is_delayed=True,
        limitations=history.limitations,
    )


def weekdays(count: int, last: date) -> list[date]:
    days: list[date] = []
    day = last
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    return days[::-1]
