import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from idx_research_agent.market import JAKARTA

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
    retrieved_at: datetime  # timezone-aware, UTC
    is_delayed: bool
    limitations: tuple[str, ...]

    @property
    def as_of(self) -> date | None:
        return self.bars[-1].trade_date if self.bars else None


@dataclass(frozen=True)
class Quote:
    """The latest traded price the source knows. Never a closing price: the session may be open."""

    symbol: str
    price: Decimal  # `currency` per share
    volume: int | None  # shares traded so far in that session
    traded_at: datetime  # time of the last trade, timezone-aware, UTC
    currency: str
    source_name: str
    source_url: str
    retrieved_at: datetime  # timezone-aware, UTC
    is_delayed: bool
    limitations: tuple[str, ...]
    # Corporate actions that take effect on the trade date and distort the day's change.
    ex_dividend: Decimal | None = None  # `currency` per share
    split: str | None = None  # new:old shares, e.g. "5:1"

    @property
    def trade_date(self) -> date:
        return self.traded_at.astimezone(JAKARTA).date()


@dataclass(frozen=True)
class FinancialStatement:
    """Selected statement values for one reporting period, as reported.

    Monetary fields are in `currency` times `unit_multiplier` (e.g. IDR millions = 1_000_000).
    `net_income` and `total_equity` are the amounts attributable to owners of the parent.
    Fields are None when the company does not report them (banks have no gross profit).
    """

    symbol: str
    period_end: date
    period_type: Literal["annual", "ttm", "quarterly", "ytd"]
    currency: str
    unit_multiplier: int
    shares_outstanding: int | None
    revenue: Decimal | None = None
    gross_profit: Decimal | None = None
    operating_income: Decimal | None = None
    net_income: Decimal | None = None
    total_liabilities: Decimal | None = None
    total_equity: Decimal | None = None
