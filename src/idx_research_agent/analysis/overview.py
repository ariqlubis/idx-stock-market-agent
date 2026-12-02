from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from idx_research_agent.analysis.metrics import live_change_pct, previous_bar, price_summary
from idx_research_agent.analysis.quality import JUMP_PCT, has_stopped_trading
from idx_research_agent.data.feed import Loaded
from idx_research_agent.insights import jam, rupiah_per_share, tanggal, umur
from idx_research_agent.market import JAKARTA, Session, session
from idx_research_agent.models import PriceBar, PriceHistory, Quote

STALE_AFTER = timedelta(minutes=30)
TRADING: tuple[Session, ...] = ("session 1", "session 2", "closing")
PHASE_NAMES: dict[Session, str] = {
    "pre-open": "Pra-pembukaan",
    "session 1": "Sesi 1",
    "break": "Istirahat siang",
    "session 2": "Sesi 2",
    "closing": "Penutupan",
    "closed": "Bursa tutup",
}


@dataclass(frozen=True)
class ShownPrice:
    """The price to show for one stock: the quote, or the last close if that is as recent."""

    price: float
    change: float | None  # percent
    day: date  # the trading day the price belongs to
    quote: Quote | None  # None when this is a settled closing price
    previous: PriceBar | None  # what a live change is compared with
    note: str | None  # corporate action that distorts the change
    ex_dividend: bool = False


def shown_price(history: PriceHistory, quote: Quote | None, return_1d: float | None) -> ShownPrice:
    bar = history.bars[-1]
    if quote is None or quote.trade_date <= bar.trade_date:
        same_day = quote if quote and quote.trade_date == bar.trade_date else None
        return ShownPrice(
            price=float(bar.close),
            change=return_1d,
            day=bar.trade_date,
            quote=None,
            previous=None,
            note=settled_note(same_day) if same_day else None,
            ex_dividend=bool(same_day and same_day.ex_dividend and not same_day.split),
        )
    change = live_change_pct(quote, history)
    return ShownPrice(
        price=float(quote.price),
        change=change,
        day=quote.trade_date,
        quote=quote,
        previous=previous_bar(quote, history),
        note=live_note(quote, change),
        ex_dividend=bool(quote.ex_dividend and not quote.split),
    )


def live_note(quote: Quote, change: float | None) -> str | None:
    if quote.split:
        return (
            f"Stock split {quote.split} berlaku {tanggal(quote.trade_date)}. Penutupan "
            "sebelumnya mungkin belum disesuaikan, jadi perubahan % bisa salah."
        )
    if quote.ex_dividend:
        return (
            f"Ex-dividen {rupiah_per_share(float(quote.ex_dividend))} per saham pada "
            f"{tanggal(quote.trade_date)}. Perubahan dihitung dari penutupan sebelumnya tanpa "
            "dikurangi dividen, jadi sebagian penurunan bisa berasal dari dividen."
        )
    if change is not None and abs(change) > JUMP_PCT:
        return (
            f"Perubahan lebih dari {JUMP_PCT:.0f}% tidak wajar untuk satu hari. Kemungkinan "
            "stock split atau aksi korporasi lain; cek keterbukaan informasi emiten."
        )
    return None


def settled_note(quote: Quote) -> str | None:
    if quote.split:
        return (
            f"Stock split {quote.split} berlaku {tanggal(quote.trade_date)}. "
            "Cek bagian kualitas data sebelum memakai perubahan %."
        )
    if quote.ex_dividend:
        return (
            f"Ex-dividen {rupiah_per_share(float(quote.ex_dividend))} per saham pada "
            f"{tanggal(quote.trade_date)}. Perubahan 1 hari memakai harga disesuaikan dividen "
            "jika sumber menyediakannya, jadi bisa berbeda dari perubahan harga live tadi."
        )
    return None


@dataclass(frozen=True)
class Status:
    level: str  # "live", "idle" or "warn"
    failed: bool
    phase: str
    price_time: str | None  # e.g. "14:16 WIB", with the date when it is not today
    traded_at: datetime | None
    age: str
    notes: tuple[str, ...]
    reason: str | None  # why the refresh failed


def status(selected: str, quotes: dict[str, Loaded[Quote]], now: datetime) -> Status:
    """Summary for the status pill: market phase, age of the price, and any failure."""
    phase = session(now)
    today = now.astimezone(JAKARTA).date()
    values = [loaded.value for loaded in quotes.values() if loaded.value is not None]
    newest = max(values, key=lambda quote: quote.traded_at, default=None)
    own = quotes.get(selected)
    shown = own.value if own is not None and own.value is not None else newest

    errors = {symbol: loaded.error for symbol, loaded in quotes.items() if loaded.error}
    failed = selected in errors or (bool(errors) and len(errors) == len(quotes))
    notes = []
    stale = False
    if newest is not None and phase in TRADING:
        # The source is about 10 minutes behind, so give each session time to show up.
        running = session(now - STALE_AFTER) in TRADING
        stale = running and now - newest.traded_at > STALE_AFTER
        if newest.trade_date < today:
            notes.append("belum ada transaksi hari ini")
    if errors and not failed:
        notes.append(f"{len(errors)} saham gagal diperbarui")

    price_time = None
    if shown is not None:
        price_time = jam(shown.traded_at)
        if shown.trade_date != today:
            price_time = f"{tanggal(shown.trade_date)} {price_time}"
    return Status(
        level="warn" if errors or stale else "live" if phase in TRADING else "idle",
        failed=failed,
        phase=PHASE_NAMES[phase],
        price_time=price_time,
        traded_at=shown.traded_at if shown else None,
        age=umur((now - shown.traded_at).total_seconds()) if shown else "",
        notes=tuple(notes),
        reason=next(iter([errors[selected]] if selected in errors else errors.values()), None),
    )


@dataclass(frozen=True)
class StockRow:
    symbol: str
    history: PriceHistory
    summary: dict[str, float | None]  # from price_summary
    shown: ShownPrice
    error: str | None  # why the latest refresh failed
    available = True

    @property
    def is_trading(self) -> bool:
        # A live price is newer than the history: the stock trades again today.
        return self.shown.quote is not None or not has_stopped_trading(self.history)


@dataclass(frozen=True)
class UnavailableStock:
    symbol: str
    error: str | None
    available = False


@dataclass(frozen=True)
class MarketStats:
    up: int
    down: int
    counted: int
    total: int
    live: bool
    corporate_action: list[str]  # counted stocks whose change a corporate action distorts
    average_day: float | None  # percent
    most_active: tuple[str, float] | None  # symbol and volume vs its 20-day average (%)
    highest_rsi: tuple[str, float] | None


def stock_rows(
    symbols: Sequence[str],
    histories: dict[str, Loaded[PriceHistory]],
    quotes: dict[str, Loaded[Quote]],
) -> list[StockRow | UnavailableStock]:
    """One row per stock; a stock without prices stays in the list as not available."""
    rows: list[StockRow | UnavailableStock] = []
    for symbol in symbols:
        history = histories[symbol].value
        if history is None:
            rows.append(UnavailableStock(symbol, histories[symbol].error))
            continue
        summary = price_summary(history)
        rows.append(
            StockRow(
                symbol=symbol,
                history=history,
                summary=summary,
                shown=shown_price(history, quotes[symbol].value, summary["Return 1D (%)"]),
                error=histories[symbol].error or quotes[symbol].error,
            )
        )
    return rows


def counted_rows(rows: Sequence[StockRow | UnavailableStock]) -> list[StockRow]:
    """The stocks whose change belongs to the newest trading day, so that a live change is never
    averaged with another day's, and a stock that does not trade never counts as unchanged."""
    trading = [row for row in rows if isinstance(row, StockRow) and row.is_trading]
    newest = max((row.shown.day for row in trading), default=None)
    return [row for row in trading if row.shown.day == newest and row.shown.change is not None]


def market_stats(rows: Sequence[StockRow | UnavailableStock]) -> MarketStats:
    counted = counted_rows(rows)
    changes = [row.shown.change for row in counted if row.shown.change is not None]
    current = [
        row for row in rows if isinstance(row, StockRow) and not has_stopped_trading(row.history)
    ]
    return MarketStats(
        up=sum(change > 0 for change in changes),
        down=sum(change < 0 for change in changes),
        counted=len(changes),
        total=len(rows),
        live=any(row.shown.quote for row in counted),
        corporate_action=[row.symbol for row in counted if row.shown.note],
        average_day=sum(changes) / len(changes) if changes else None,
        most_active=highest(current, "Volume vs 20d average (%)"),
        highest_rsi=highest(current, "RSI 14"),
    )


def highest(rows: Sequence[StockRow], metric: str) -> tuple[str, float] | None:
    values = [(row.symbol, value) for row in rows if (value := row.summary[metric]) is not None]
    return max(values, key=lambda item: item[1], default=None)
