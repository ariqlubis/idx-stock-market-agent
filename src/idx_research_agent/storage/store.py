import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Protocol

from idx_research_agent.models import PriceBar, PriceHistory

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


def bar_from_doc(row: Mapping[str, Any]) -> PriceBar:
    def price(value: float) -> Decimal:
        # Firestore and Parquet give back 2640.0 or 2640; float() makes both the same Decimal.
        return Decimal(str(float(value)))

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

    def price_history(self, head: PriceHead) -> PriceHistory:
        paths = [f"prices/{head.symbol}/years/{year}" for year in head.versions]
        bars: list[PriceBar] = []
        for year, doc in zip(head.versions, self.documents.get(paths), strict=True):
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

    def save_report(self, report: Report) -> str:
        # Firestore stores lists, not tuples.
        document = {
            key: list(value) if isinstance(value, tuple) else value
            for key, value in asdict(report).items()
        }
        return self.documents.add("reports", document)
