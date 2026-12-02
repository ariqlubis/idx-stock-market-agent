import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from itertools import pairwise
from pathlib import Path

import httpx
import pyarrow as pa
import pyarrow.parquet as pq

from idx_research_agent.data import yahoo
from idx_research_agent.data.indices import YAHOO_TICKERS
from idx_research_agent.market import JAKARTA
from idx_research_agent.models import Financials, IndexValue, PriceBar, PriceHistory
from idx_research_agent.storage.store import (
    Store,
    StoreError,
    bar_from_doc,
    bar_to_doc,
    head_from_doc,
    head_of,
    head_to_doc,
    history_of,
)

MAX_LOST_SESSIONS = 5  # more than a correction: the answer is probably incomplete
PAUSE_SECONDS = 1.0  # between symbols, to stay polite to an unofficial endpoint
KEPT_PERIODS_NOTE = "Periods Yahoo no longer returns are kept from earlier runs."

Fetch = Callable[[str, date, date], PriceHistory]


class IncompleteHistory(Exception):
    """The source returned far fewer sessions than are already stored."""


@dataclass(frozen=True)
class Ingested:
    symbol: str
    sessions: int
    first: date
    last: date
    filler_sessions: int  # zero volume and no price change: possibly no real session


def start_date(years: int, today: date) -> date:
    """1 January, so that the oldest year stays the same document from one day to the next."""
    return date(today.year - years, 1, 1)


def check_complete(old: PriceHistory, new: PriceHistory) -> None:
    lost = {bar.trade_date for bar in old.bars} - {bar.trade_date for bar in new.bars}
    if len(lost) > MAX_LOST_SESSIONS:
        raise IncompleteHistory(
            f"{len(lost)} stored sessions are missing from the new data "
            f"({min(lost)} to {max(lost)}). Nothing was overwritten; use --force to accept it."
        )


def count_filler(bars: Sequence[PriceBar]) -> int:
    return sum(
        bar.volume == 0 and bar.open == bar.high == bar.low == bar.close == previous.close
        for previous, bar in pairwise(bars)
    )


def ingest_symbol(
    symbol: str,
    years: int,
    folder: Path,
    store: Store | None,
    now: datetime,
    fetch: Fetch,
    force: bool = False,
) -> Ingested:
    local = read_cache(folder, symbol)
    old = local if store is None else stored_history(store, symbol, local)

    today = now.astimezone(JAKARTA).date()
    start = start_date(years, today)
    for known in (old, local):
        # All adjusted closes must come from one request, so never fetch less than is stored.
        if known:
            start = min(start, date(known.bars[0].trade_date.year, 1, 1))
    new = fetch(symbol, start, today)
    new = replace(
        new,
        # True only at the moment of fetching; stored, it would be wrong tomorrow.
        limitations=tuple(note for note in new.limitations if note != yahoo.UNFINISHED_NOTE),
    )
    if old and not force:
        check_complete(old, new)
    if store:
        store.save_prices(new)
    write_cache(folder, new)  # after Firestore, so a failed save is tried again
    return Ingested(
        symbol=symbol,
        sessions=len(new.bars),
        first=new.bars[0].trade_date,
        last=new.bars[-1].trade_date,
        filler_sessions=count_filler(new.bars),
    )


def ingest(
    symbols: Sequence[str],
    years: int,
    folder: Path,
    store: Store | None,
    now: datetime,
    fetch: Fetch,
    force: bool = False,
    report: Callable[[str, Ingested | str], None] = lambda symbol, outcome: None,
) -> tuple[list[Ingested], dict[str, str]]:
    """Ingest all symbols. Returns the results and, per failed symbol, the reason."""
    done: list[Ingested] = []
    failed: dict[str, str] = {}
    for number, symbol in enumerate(symbols):
        if number:
            time.sleep(PAUSE_SECONDS)
        try:
            result = ingest_symbol(symbol, years, folder, store, now, fetch, force)
        except httpx.HTTPStatusError as error:
            failed[symbol] = str(error)
            report(symbol, failed[symbol])
            if error.response.status_code == 429:
                # Going on would only extend the block. What is done stays done: run it again.
                failed |= dict.fromkeys(symbols[number + 1 :], "not tried, Yahoo limits requests")
                break
            continue
        except (yahoo.ProviderError, httpx.HTTPError, IncompleteHistory) as error:
            failed[symbol] = str(error)
            report(symbol, failed[symbol])
            continue
        except StoreError as error:
            # Bad credentials or a used-up quota would fail for every other symbol too.
            failed[symbol] = str(error)
            report(symbol, failed[symbol])
            failed |= dict.fromkeys(symbols[number + 1 :], "not tried, Firestore failed")
            break
        done.append(result)
        report(symbol, result)
    return done, failed


def ingest_index_values(
    store: Store, fetch: Callable[[str], IndexValue]
) -> tuple[list[str], dict[str, str]]:
    """The latest value of every index, e.g. IHSG. Returns the names saved and, per failure, why."""
    done: list[str] = []
    failed: dict[str, str] = {}
    for number, name in enumerate(YAHOO_TICKERS):
        if number:
            time.sleep(PAUSE_SECONDS)
        try:
            store.save_index_value(fetch(name))
        except (yahoo.ProviderError, httpx.HTTPError, StoreError) as error:
            failed[name] = str(error)
            continue
        done.append(name)
    return done, failed


def with_older_periods(new: Financials, stored: Financials | None) -> Financials:
    """Yahoo keeps only recent years and quarters: periods it has dropped stay stored."""
    if stored is None:
        return new
    answered = {(period.period_end, period.months) for period in new.periods}
    older = [p for p in stored.periods if (p.period_end, p.months) not in answered]
    if not older:
        return new
    periods = sorted([*older, *new.periods], key=lambda period: (period.period_end, period.months))
    return replace(
        new,
        periods=tuple(periods),
        limitations=(*new.limitations, KEPT_PERIODS_NOTE),
    )


def ingest_financials(
    store: Store, symbols: Sequence[str], fetch: Callable[[str], Financials]
) -> tuple[list[str], dict[str, str]]:
    """Reported figures of all symbols. Returns the symbols saved and, per failure, why."""
    done: list[str] = []
    failed: dict[str, str] = {}
    for number, symbol in enumerate(symbols):
        if number:
            time.sleep(PAUSE_SECONDS)
        try:
            store.save_financials(with_older_periods(fetch(symbol), store.financials(symbol)))
        except httpx.HTTPStatusError as error:
            failed[symbol] = str(error)
            if error.response.status_code == 429:
                failed |= dict.fromkeys(symbols[number + 1 :], "not tried, Yahoo limits requests")
                break
            continue
        except (yahoo.ProviderError, httpx.HTTPError) as error:
            failed[symbol] = str(error)
            continue
        except StoreError as error:
            failed[symbol] = str(error)
            failed |= dict.fromkeys(symbols[number + 1 :], "not tried, Firestore failed")
            break
        done.append(symbol)
    return done, failed


logger = logging.getLogger(__name__)

META = b"idx_research_agent"
SCHEMA = pa.schema(
    [
        ("date", pa.string()),
        ("open", pa.float64()),
        ("high", pa.float64()),
        ("low", pa.float64()),
        ("close", pa.float64()),
        ("adjusted_close", pa.float64()),
        ("volume", pa.int64()),
    ]
)


def cache_path(folder: Path, symbol: str) -> Path:
    return folder / "prices" / f"{symbol}.parquet"


def write_cache(folder: Path, history: PriceHistory) -> None:
    """A local copy, so that a run compares with Firestore in one read per stock."""
    head = head_to_doc(head_of(history)) | {"retrieved_at": history.retrieved_at.isoformat()}
    meta = json.dumps({"head": head})
    table = pa.Table.from_pylist(
        [bar_to_doc(bar) for bar in history.bars], SCHEMA.with_metadata({META: meta.encode()})
    )
    path = cache_path(folder, history.symbol)
    path.parent.mkdir(parents=True, exist_ok=True)
    # A run stopped halfway must not leave a broken file behind.
    unfinished = path.with_suffix(".tmp")
    pq.write_table(table, unfinished)
    unfinished.replace(path)


def read_cache(folder: Path, symbol: str) -> PriceHistory | None:
    path = cache_path(folder, symbol)
    if not path.exists():
        return None
    try:
        # ParquetFile, because read_table() would treat the path as a dataset to discover.
        with pq.ParquetFile(path) as file:
            table = file.read()
        meta = json.loads(table.schema.metadata[META])
        doc = meta["head"]
        doc["retrieved_at"] = datetime.fromisoformat(doc["retrieved_at"])
        bars = [bar_from_doc(row) for row in table.to_pylist()]
        return history_of(head_from_doc(doc), bars)
    except (pa.ArrowException, LookupError, TypeError, ValueError) as error:
        # Only a cache: whatever cannot be read is loaded again.
        logger.warning("Ignoring unreadable price cache %s: %s", path, error)
        return None


def stored_history(store: Store, symbol: str, cached: PriceHistory | None) -> PriceHistory | None:
    """What Firestore holds. One read shows whether the local copy already has the same bars."""
    head = store.price_head(symbol)
    if head is None:
        return None
    if cached and head_of(cached).versions == head.versions:
        return history_of(head, cached.bars)
    return store.price_history(head)
