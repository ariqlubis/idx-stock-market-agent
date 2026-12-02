from dataclasses import dataclass
from datetime import date, timedelta
from itertools import pairwise

from idx_research_agent.models import PriceBar, PriceHistory

STALE_AFTER_WEEKDAYS = 3  # allows a weekend plus a holiday before calling data stale
GAP_WEEKDAYS = 7  # longer than the Lebaran break; usually a suspension or missing data
JUMP_PCT = 35.0  # wider than IDX's normal auto-rejection limits, so rarely a real one-day move
# Yahoo keeps sending rows without volume for suspended and even delisted stocks.
NO_TRADES_SESSIONS = 5
# Daily closes that match a common split or reverse-split ratio, e.g. 1:2 -> -50%, 1:5 -> -80%.
SPLIT_RATIOS = (2, 3, 4, 5, 10, 20, 25, 50, 100)


@dataclass(frozen=True)
class Flag:
    level: str  # "warning" (could change conclusions) or "info"
    title: str
    detail: str


def weekdays_between(start: date, end: date) -> int:
    """Mon-Fri days after start up to and including end."""
    days = (end - start).days
    return sum(1 for i in range(1, days + 1) if (start + timedelta(days=i)).weekday() < 5)


def sessions_without_trades(history: PriceHistory) -> int:
    sessions = 0
    for bar in reversed(history.bars):
        if bar.volume > 0:
            break
        sessions += 1
    return sessions


def has_stopped_trading(history: PriceHistory) -> bool:
    """Whether the latest price and every indicator are old figures that only look current."""
    return sessions_without_trades(history) >= NO_TRADES_SESSIONS


def stopped_trading_note(history: PriceHistory) -> str | None:
    if not has_stopped_trading(history):
        return None
    sessions = sessions_without_trades(history)
    if sessions == len(history.bars):
        since = "seluruh data yang diambil"
    else:
        since = f"transaksi terakhir {history.bars[-sessions - 1].trade_date}"
    return (
        f"Tidak ada transaksi selama {sessions} sesi terakhir ({since}). Kemungkinan suspensi, "
        "delisting, atau saham sangat sepi. Harga dan indikatornya angka lama."
    )


def check_prices(history: PriceHistory, today: date) -> list[Flag]:
    flags = []
    bars = history.bars
    if not bars:
        return [Flag("warning", "Tidak ada data", "Sumber tidak mengembalikan harga.")]

    behind = weekdays_between(bars[-1].trade_date, today)
    if behind > STALE_AFTER_WEEKDAYS:
        flags.append(
            Flag(
                "warning",
                "Data mungkin basi",
                f"Data terakhir {bars[-1].trade_date}, {behind} hari kerja sebelum hari ini. "
                "Bisa karena libur bursa panjang, suspensi, atau sumber terlambat.",
            )
        )

    stopped = stopped_trading_note(history)
    if stopped:
        flags.append(Flag("warning", "Tidak ada transaksi", stopped))

    for previous, bar in pairwise(bars):
        gap = weekdays_between(previous.trade_date, bar.trade_date) - 1
        if gap > GAP_WEEKDAYS:
            flags.append(
                Flag(
                    "warning",
                    "Celah data",
                    f"Tidak ada harga selama {gap} hari kerja antara {previous.trade_date} dan "
                    f"{bar.trade_date}. Kemungkinan suspensi atau data hilang.",
                )
            )

        jump = _jump_flag(previous, bar)
        if jump:
            flags.append(jump)

    inconsistent = [b.trade_date for b in bars if not b.low <= b.close <= b.high]
    if inconsistent:
        flags.append(
            Flag(
                "warning",
                "Data harian tidak konsisten",
                f"{len(inconsistent)} hari dengan harga penutupan di luar rentang "
                "tertinggi-terendah, "
                f"pertama {inconsistent[0]}.",
            )
        )

    no_trades = sum(1 for b in bars if b.volume == 0)
    if no_trades:
        flags.append(
            Flag(
                "info",
                "Hari tanpa transaksi",
                f"{no_trades} dari {len(bars)} hari bursa tanpa volume. Saham kurang likuid; "
                "indikator bisa kurang bermakna.",
            )
        )
    return flags


def _jump_flag(previous: PriceBar, bar: PriceBar) -> Flag | None:
    change = (float(bar.close) / float(previous.close) - 1) * 100
    if abs(change) <= JUMP_PCT:
        return None
    adjusted_change = None
    if bar.adjusted_close is not None and previous.adjusted_close is not None:
        adjusted_change = (float(bar.adjusted_close) / float(previous.adjusted_close) - 1) * 100
    if adjusted_change is not None and abs(adjusted_change) <= JUMP_PCT:
        return Flag(
            "info",
            "Aksi korporasi sudah disesuaikan",
            f"Harga penutupan {bar.trade_date} berubah {change:+.1f}%, tetapi harga "
            f"disesuaikan hanya {adjusted_change:+.1f}%. Kemungkinan stock split atau "
            "sejenisnya; perhitungan return memakai harga disesuaikan.",
        )
    if _looks_like_split(change):
        return Flag(
            "warning",
            "Kemungkinan stock split belum disesuaikan",
            f"Harga {bar.trade_date} berubah {change:+.1f}%, "
            "cocok dengan rasio split umum. "
            "Rata-rata, RSI dan return di sekitar tanggal ini bisa salah. "
            "Cek keterbukaan informasi emiten.",
        )
    return Flag(
        "warning",
        "Lonjakan harga tidak wajar",
        f"Harga {bar.trade_date} berubah {change:+.1f}% dalam satu hari, melebihi "
        f"{JUMP_PCT:.0f}%. Cek ulang ke sumber resmi sebelum memakai angka ini.",
    )


def _looks_like_split(change_pct: float) -> bool:
    ratio = 1 + change_pct / 100
    candidates = [1 / r for r in SPLIT_RATIOS] + [float(r) for r in SPLIT_RATIOS]
    return any(abs(ratio / c - 1) < 0.03 for c in candidates)
