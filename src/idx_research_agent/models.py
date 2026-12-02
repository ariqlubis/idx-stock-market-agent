import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from idx_research_agent.market import JAKARTA

# All datetimes are timezone-aware and in UTC.
IDX_CODE = re.compile(r"[A-Z]{4}")


def normalize_symbol(raw: str) -> str:
    """'bbca', 'BBCA.JK' or 'IDX:BBCA' -> 'BBCA'. Only ordinary shares (four letters) for now."""
    code = raw.strip().upper().removeprefix("IDX:").removesuffix(".JK")
    if not IDX_CODE.fullmatch(code):
        raise ValueError(f"{raw!r} is not an IDX share code (expected e.g. BBCA or BBCA.JK)")
    return code


@dataclass(frozen=True)
class PriceBar:
    trade_date: date  # trading date in Asia/Jakarta
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    adjusted_close: Decimal | None  # source's dividend/split-adjusted close, if provided
    volume: int  # shares


@dataclass(frozen=True)
class PriceHistory:
    """Daily bars for one stock, ascending by date, plus where they came from."""

    symbol: str
    company_name: str | None
    currency: str
    bars: tuple[PriceBar, ...]
    source_name: str
    source_url: str
    retrieved_at: datetime
    is_delayed: bool
    limitations: tuple[str, ...]

    @property
    def as_of(self) -> date | None:
        return self.bars[-1].trade_date if self.bars else None


@dataclass(frozen=True)
class IndexValue:
    name: str
    value: Decimal
    previous_close: Decimal  # of the session before
    traded_at: datetime
    retrieved_at: datetime
    source_name: str
    source_url: str

    @property
    def change_pct(self) -> float:
        return float((self.value / self.previous_close - 1) * 100)


@dataclass(frozen=True)
class Quote:
    """The latest traded price the source knows. Never a closing price: the session may be open."""

    symbol: str
    price: Decimal  # `currency` per share
    volume: int | None  # shares traded so far in that session
    traded_at: datetime  # time of the last trade
    currency: str
    source_name: str
    source_url: str
    retrieved_at: datetime
    is_delayed: bool
    limitations: tuple[str, ...]
    # Corporate actions that take effect on the trade date and distort the day's change.
    ex_dividend: Decimal | None = None  # `currency` per share
    split: str | None = None  # new:old shares, e.g. "5:1"

    @property
    def trade_date(self) -> date:
        return self.traded_at.astimezone(JAKARTA).date()


@dataclass(frozen=True)
class FinancialPeriod:
    """Figures of one financial report. Amounts are in `currency`, shares are a count."""

    period_end: date
    months: int  # 12 for a full year, 3 for a quarter
    currency: str  # some IDX companies report in USD
    revenue: Decimal | None
    net_income: Decimal | None  # attributable to owners of the parent
    total_assets: Decimal | None
    total_liabilities: Decimal | None
    equity: Decimal | None  # attributable to owners of the parent
    shares_outstanding: int | None


@dataclass(frozen=True)
class Financials:
    """Reported figures of one company, oldest period first, plus where they came from."""

    symbol: str
    periods: tuple[FinancialPeriod, ...]
    source_name: str
    source_url: str
    retrieved_at: datetime
    limitations: tuple[str, ...]
