import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from functools import partial
from threading import Lock
from typing import Protocol

import httpx

from idx_research_agent.data import yahoo
from idx_research_agent.data.indices import YAHOO_TICKERS
from idx_research_agent.insights import jam
from idx_research_agent.market import POLL_UNTIL, SESSION_SETTLED, last_weekday_at, should_poll
from idx_research_agent.models import IndexValue, PriceHistory, Quote

logger = logging.getLogger(__name__)

# 253 bars cover the 1Y return and SMA 200; 400 calendar days comfortably hold them.
LOOKBACK_DAYS = 400
QUOTE_TTL = timedelta(seconds=55)  # just under the browser's 60 s poll
# For the other stocks on the page: every third poll. With 45 of them, every poll would mean
# 2,700 requests per hour, and the quotes are about 10 minutes old anyway.
LIST_QUOTE_TTL = timedelta(seconds=175)
PRICES_TTL = timedelta(minutes=15)  # settled bars rarely change, but Yahoo can revise them
RETRY_AFTER = timedelta(seconds=55)
# Room for every IDX stock (about 960, 0.14 MB each), but not for endless made-up codes.
MAX_STOCKS = 1000
RATE_LIMIT_PAUSE = timedelta(minutes=5)
# Without this, every symbol in turn would wait for its own timeout while offline.
OFFLINE_PAUSE = timedelta(seconds=20)


@dataclass(frozen=True)
class Loaded[T]:
    value: T | None  # the last good value, possibly from before `error`
    error: str | None  # why the latest refresh failed
    fetched_at: datetime | None = None
    tried_at: datetime | None = None


def prices_fresh(fetched_at: datetime, now: datetime) -> bool:
    # A history fetched before 16:30 WIB lacks today's session, however recent it is.
    settled = last_weekday_at(SESSION_SETTLED, now)
    return fetched_at >= settled and now - fetched_at < PRICES_TTL


def quote_fresh(fetched_at: datetime, now: datetime, ttl: timedelta = QUOTE_TTL) -> bool:
    if should_poll(now):
        return now - fetched_at < ttl
    return fetched_at >= last_weekday_at(POLL_UNTIL, now)  # no trades until the next session


def retry_delay(response: httpx.Response, now: datetime) -> timedelta:
    """Yahoo's Retry-After (seconds or an HTTP date), but at least RATE_LIMIT_PAUSE."""
    value = response.headers.get("Retry-After", "")
    asked = timedelta(0)
    if value.isdigit():
        asked = timedelta(seconds=int(value))
    elif value:
        try:
            asked = parsedate_to_datetime(value) - now
        except (ValueError, TypeError):  # not a date, or one without a timezone
            logger.warning("Ignoring unreadable Retry-After %r", value)
    return max(asked, RATE_LIMIT_PAUSE)


class PriceSource(Protocol):
    """yahoo.py, or the made-up market of the evaluation."""

    def fetch_daily_prices(self, symbol: str, start: date, end: date) -> PriceHistory: ...

    def fetch_quote(self, symbol: str) -> Quote: ...

    def fetch_index_value(self, name: str) -> IndexValue: ...


class Feed:
    def __init__(self, source: PriceSource = yahoo) -> None:
        self._source = source
        self._prices: dict[str, Loaded[PriceHistory]] = {}
        self._quotes: dict[str, Loaded[Quote]] = {}
        self._index_values: dict[str, Loaded[IndexValue]] = {}
        self._locks: dict[str, Lock] = {}
        self._keep_lock = Lock()
        self._paused_until = datetime.min.replace(tzinfo=UTC)
        self._pause_reason = ""

    def prices(self, symbol: str, now: datetime) -> Loaded[PriceHistory]:
        end = now.astimezone(UTC).date()

        def fetch() -> PriceHistory:
            return self._source.fetch_daily_prices(symbol, end - timedelta(days=LOOKBACK_DAYS), end)

        return self._load(self._prices, symbol, "prices", now, prices_fresh, fetch)

    def quote(self, symbol: str, now: datetime, ttl: timedelta = QUOTE_TTL) -> Loaded[Quote]:
        def fetch() -> Quote:
            return self._source.fetch_quote(symbol)

        return self._load(self._quotes, symbol, "quote", now, partial(quote_fresh, ttl=ttl), fetch)

    def index_value(self, name: str, now: datetime) -> Loaded[IndexValue]:
        def fetch() -> IndexValue:
            return self._source.fetch_index_value(name)

        fresh = partial(quote_fresh, ttl=LIST_QUOTE_TTL)
        return self._load(self._index_values, name, "index", now, fresh, fetch)

    def _load[T](
        self,
        store: dict[str, Loaded[T]],
        symbol: str,
        kind: str,
        now: datetime,
        is_fresh: Callable[[datetime, datetime], bool],
        fetch: Callable[[], T],
    ) -> Loaded[T]:
        # One lock per symbol and kind, so two tabs never fetch the same thing twice.
        with self._locks.setdefault(f"{kind} {symbol}", Lock()):
            last: Loaded[T] = store.get(symbol, Loaded(None, None))
            if last.fetched_at and is_fresh(last.fetched_at, now):
                return self._keep(store, symbol, replace(last, error=None))
            if last.error and last.tried_at and now - last.tried_at < RETRY_AFTER:
                return last
            if now < self._paused_until:
                return replace(last, error=self._pause_reason)
            try:
                loaded = Loaded(fetch(), None, fetched_at=now, tried_at=now)
            except (yahoo.ProviderError, httpx.HTTPError) as error:
                logger.warning("Could not refresh %s of %s: %s", kind, symbol, error)
                loaded = replace(last, error=self._explain(error, now), tried_at=now)
            return self._keep(store, symbol, loaded)

    def _keep[T](self, store: dict[str, Loaded[T]], symbol: str, loaded: Loaded[T]) -> Loaded[T]:
        """Stores it as the most recently used, and drops the least recently used stocks."""
        with self._keep_lock:
            store.pop(symbol, None)
            store[symbol] = loaded
            while len(store) > MAX_STOCKS:
                del store[next(iter(store))]
        return loaded

    def has_prices(self, symbol: str) -> bool:
        loaded = self._prices.get(symbol)
        return loaded is not None and loaded.value is not None

    def _explain(self, error: Exception, now: datetime) -> str:
        """The reason to show, pausing all requests when Yahoo refuses or cannot be reached."""
        if isinstance(error, httpx.HTTPStatusError) and error.response.status_code == 429:
            self._paused_until = now + retry_delay(error.response, now)
            self._pause_reason = (
                f"Yahoo membatasi permintaan, dicoba lagi setelah {jam(self._paused_until)}"
            )
            return self._pause_reason
        if isinstance(error, httpx.TransportError):
            self._paused_until = max(self._paused_until, now + OFFLINE_PAUSE)
            self._pause_reason = "Yahoo tidak bisa dihubungi"
            return self._pause_reason
        return str(error)


yahoo_feed = Feed()
_pool = ThreadPoolExecutor(max_workers=4)  # few enough to stay polite to Yahoo


def load_histories(symbols: list[str], now: datetime) -> dict[str, Loaded[PriceHistory]]:
    """Histories of all symbols, fetched in parallel where the cache is too old."""
    loaded = _pool.map(lambda symbol: yahoo_feed.prices(symbol, now), symbols)
    return dict(zip(symbols, loaded, strict=True))


def load_market(
    symbols: list[str], selected: str | None, now: datetime
) -> tuple[dict[str, Loaded[PriceHistory]], dict[str, Loaded[Quote]]]:
    """Histories and quotes of all symbols, fetched in parallel where the cache is too old.

    The selected stock's quote is renewed at every poll, the others' less often.
    """

    def quote(symbol: str) -> Loaded[Quote]:
        ttl = QUOTE_TTL if symbol == selected else LIST_QUOTE_TTL
        return yahoo_feed.quote(symbol, now, ttl)

    histories = load_histories(symbols, now)
    return histories, dict(zip(symbols, _pool.map(quote, symbols), strict=True))


def load_index_values(now: datetime) -> dict[str, Loaded[IndexValue]]:
    loaded = _pool.map(lambda name: yahoo_feed.index_value(name, now), YAHOO_TICKERS)
    return dict(zip(YAHOO_TICKERS, loaded, strict=True))
