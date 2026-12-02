import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Protocol

from idx_research_agent.data.yahoo import ProviderError
from idx_research_agent.models import (
    FinancialPeriod,
    Financials,
    IndexValue,
    PriceBar,
    PriceHistory,
    Quote,
)

Document = dict[str, Any]


class StoreError(Exception):
    pass


@dataclass
class Usage:
    """Billed operations, to compare with Firestore's free daily quota."""

    reads: int = 0
    writes: int = 0


class Documents(Protocol):
    """The few document operations the repository needs. Paths are 'collection/id[/...]'."""

    usage: Usage

    def get(self, paths: Sequence[str]) -> list[Document | None]: ...

    def put(self, documents: Mapping[str, Document]) -> None:
        """Write all documents or none of them."""

    def add(self, collection: str, document: Document) -> str: ...


@dataclass(frozen=True)
class PriceHead:
    """What is stored for one stock, without the bars: one cheap read shows what changed."""

    symbol: str
    company_name: str | None
    currency: str
    source_name: str
    source_url: str
    retrieved_at: datetime  # when the stored figures were fetched
    is_delayed: bool
    limitations: tuple[str, ...]
    versions: dict[int, str]  # year -> fingerprint of that year's bars


@dataclass(frozen=True)
class Report:
    created_at: datetime
    question: str
    text: str
    sources: tuple[str, ...]
    warnings: tuple[str, ...]
    symbols: tuple[str, ...]
    model: str
    app_version: str


def by_year(bars: Iterable[PriceBar]) -> dict[int, tuple[PriceBar, ...]]:
    years: dict[int, list[PriceBar]] = defaultdict(list)
    for bar in bars:
        years[bar.trade_date.year].append(bar)
    return {year: tuple(years[year]) for year in sorted(years)}


def bar_to_doc(bar: PriceBar) -> Document:
    # Doubles hold prices of 4 decimals exactly enough to read the same Decimal back.
    return {
        "date": bar.trade_date.isoformat(),
        "open": float(bar.open),
        "high": float(bar.high),
        "low": float(bar.low),
        "close": float(bar.close),
        "adjusted_close": None if bar.adjusted_close is None else float(bar.adjusted_close),
        "volume": bar.volume,
    }


def price_from_doc(value: float) -> Decimal:
    # Firestore and Parquet give back 2640.0 or 2640; float() makes both the same Decimal.
    return Decimal(str(float(value)))


def bar_from_doc(row: Mapping[str, Any]) -> PriceBar:
    price = price_from_doc
    adjusted = row["adjusted_close"]
    return PriceBar(
        trade_date=date.fromisoformat(row["date"]),
        open=price(row["open"]),
        high=price(row["high"]),
        low=price(row["low"]),
        close=price(row["close"]),
        adjusted_close=None if adjusted is None else price(adjusted),
        volume=int(row["volume"]),
    )


AMOUNTS = (
    "revenue",
    "net_income",
    "total_assets",
    "total_liabilities",
    "equity",
)


def period_to_doc(period: FinancialPeriod) -> Document:
    doc = asdict(period) | {"period_end": period.period_end.isoformat()}
    # Text, because a double cannot hold every rupiah figure exactly.
    for key in AMOUNTS:
        if doc[key] is not None:
            doc[key] = str(doc[key])
    return doc


def period_from_doc(doc: Mapping[str, Any]) -> FinancialPeriod:
    fields = dict(doc) | {"period_end": date.fromisoformat(doc["period_end"])}
    for key in AMOUNTS:
        if fields[key] is not None:
            fields[key] = Decimal(fields[key])
    return FinancialPeriod(**fields)


def version(bars: Sequence[PriceBar]) -> str:
    return fingerprint(json.dumps([bar_to_doc(bar) for bar in bars], sort_keys=True))


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def head_of(history: PriceHistory) -> PriceHead:
    versions = {year: version(bars) for year, bars in by_year(history.bars).items()}
    return PriceHead(
        symbol=history.symbol,
        company_name=history.company_name,
        currency=history.currency,
        source_name=history.source_name,
        source_url=history.source_url,
        retrieved_at=history.retrieved_at,
        is_delayed=history.is_delayed,
        limitations=history.limitations,
        versions=versions,
    )


def history_of(head: PriceHead, bars: Iterable[PriceBar]) -> PriceHistory:
    return PriceHistory(
        symbol=head.symbol,
        company_name=head.company_name,
        currency=head.currency,
        bars=tuple(bars),
        source_name=head.source_name,
        source_url=head.source_url,
        retrieved_at=head.retrieved_at,
        is_delayed=head.is_delayed,
        limitations=head.limitations,
    )


def head_to_doc(head: PriceHead) -> Document:
    return asdict(head) | {
        "limitations": list(head.limitations),
        "versions": {str(year): fingerprint for year, fingerprint in head.versions.items()},
    }


def head_from_doc(doc: Mapping[str, Any]) -> PriceHead:
    fields = dict(doc) | {
        "limitations": tuple(doc["limitations"]),
        # Firestore returns map keys in any order; the bars must come out by date.
        "versions": {int(year): doc["versions"][year] for year in sorted(doc["versions"])},
    }
    return PriceHead(**fields)


class Store:
    """Everything the app keeps, as documents:

    prices/{symbol}                         provenance and year fingerprints
    prices/{symbol}/years/{year}            that year's daily bars
    index_values/{name}                     the latest value of an index, e.g. IHSG
    financials/{symbol}                     reported figures per year and quarter
    reports/{id}                            saved answers with their sources
    """

    def __init__(self, documents: Documents) -> None:
        self.documents = documents

    @property
    def usage(self) -> Usage:
        return self.documents.usage

    def price_head(self, symbol: str) -> PriceHead | None:
        [doc] = self.documents.get([f"prices/{symbol}"])
        return None if doc is None else head_from_doc(doc)

    def price_history(self, head: PriceHead, from_year: int | None = None) -> PriceHistory:
        """All stored years, or only those from `from_year`: each year is one billed read."""
        years = [year for year in head.versions if from_year is None or year >= from_year]
        paths = [f"prices/{head.symbol}/years/{year}" for year in years]
        bars: list[PriceBar] = []
        for year, doc in zip(years, self.documents.get(paths), strict=True):
            # Years of two different saves must not be mixed: their adjusted closes differ.
            if doc is None or doc["version"] != head.versions[year]:
                raise StoreError(f"{head.symbol} {year} changed while it was read; try again.")
            bars += [bar_from_doc(row) for row in doc["bars"]]
        return history_of(head, bars)

    def save_prices(self, history: PriceHistory) -> None:
        """Save the head and every year in one batch."""
        head = head_of(history)
        documents: dict[str, Document] = {f"prices/{history.symbol}": head_to_doc(head)}
        for year, bars in by_year(history.bars).items():
            documents[f"prices/{history.symbol}/years/{year}"] = {
                "symbol": history.symbol,
                "year": year,
                "currency": history.currency,
                "source_name": history.source_name,
                "source_url": history.source_url,
                "retrieved_at": history.retrieved_at,
                "version": head.versions[year],
                "bars": [bar_to_doc(bar) for bar in bars],
            }
        self.documents.put(documents)

    def index_value(self, name: str) -> IndexValue | None:
        [doc] = self.documents.get([f"index_values/{name}"])
        if doc is None:
            return None
        return IndexValue(
            **doc
            | {
                "value": price_from_doc(doc["value"]),
                "previous_close": price_from_doc(doc["previous_close"]),
            }
        )

    def save_index_value(self, value: IndexValue) -> None:
        document = asdict(value) | {
            "value": float(value.value),
            "previous_close": float(value.previous_close),
        }
        self.documents.put({f"index_values/{value.name}": document})

    def financials(self, symbol: str) -> Financials | None:
        [doc] = self.documents.get([f"financials/{symbol}"])
        if doc is None:
            return None
        return Financials(
            symbol=doc["symbol"],
            periods=tuple(period_from_doc(period) for period in doc["periods"]),
            source_name=doc["source_name"],
            source_url=doc["source_url"],
            retrieved_at=doc["retrieved_at"],
            limitations=tuple(doc["limitations"]),
        )

    def save_financials(self, financials: Financials) -> None:
        document = asdict(financials) | {
            "periods": [period_to_doc(period) for period in financials.periods],
            "limitations": list(financials.limitations),
        }
        self.documents.put({f"financials/{financials.symbol}": document})

    def save_report(self, report: Report) -> str:
        # Firestore stores lists, not tuples.
        document = {
            key: list(value) if isinstance(value, tuple) else value
            for key, value in asdict(report).items()
        }
        return self.documents.add("reports", document)


class StoredPrices:
    """The prices the daily ingest saved, for a public server that must not call Yahoo itself."""

    def __init__(self, store: Store | None) -> None:
        self.store = store  # None when the server has no Firestore key

    def fetch_daily_prices(self, symbol: str, start: date, end: date) -> PriceHistory:
        store = self._configured()
        try:
            head = store.price_head(symbol)
            if head is None:
                raise ProviderError(f"{symbol} belum tersimpan di Firestore.")
            history = store.price_history(head, from_year=start.year)
        except StoreError as error:
            raise ProviderError(str(error)) from error
        bars = tuple(bar for bar in history.bars if start <= bar.trade_date <= end)
        return replace(history, bars=bars)

    def fetch_index_value(self, name: str) -> IndexValue:
        store = self._configured()
        try:
            value = store.index_value(name)
        except StoreError as error:
            raise ProviderError(str(error)) from error
        if value is None:
            raise ProviderError(f"Nilai {name} belum tersimpan di Firestore.")
        return value

    def fetch_quote(self, symbol: str) -> Quote:
        raise ProviderError("Harga live hanya ada di versi pribadi.")

    def _configured(self) -> Store:
        if self.store is None:
            raise ProviderError("Firestore belum diatur: IDX_AGENT_FIRESTORE_CREDENTIALS kosong.")
        return self.store
