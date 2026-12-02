import re
from dataclasses import dataclass
from datetime import date

from idx_research_agent.analysis.metrics import RETURN_PERIODS
from idx_research_agent.models import PriceHistory


@dataclass(frozen=True)
class Term:
    name: str  # Indonesian display name
    meaning: str  # what it tells a reader, one or two sentences
    formula: str
    function: str  # the tested function that computes it
    bars: int | None  # trading days used; None = the whole history (recursive indicators)
    minimum_bars: int
    price: str  # which price series is used


PERIOD_NAMES = {
    "1D": "1 hari",
    "1W": "1 minggu",
    "1M": "1 bulan",
    "3M": "3 bulan",
    "6M": "6 bulan",
    "1Y": "1 tahun",
}

TERMS: dict[str, Term] = {
    "Latest close": Term(
        "Harga penutupan terakhir",
        "Harga penutupan pada hari bursa terakhir yang sudah selesai. Sesi hari ini baru "
        "dihitung setelah selesai (16:30 WIB).",
        "close pada bar terakhir",
        "analytics.prices.to_frame(history)['close'].iloc[-1]",
        1,
        1,
        "harga penutupan (belum disesuaikan)",
    ),
    **{
        f"Return {key} (%)": Term(
            f"Perubahan harga {PERIOD_NAMES[key]}",
            f"Berapa persen harga berubah dalam {sessions} hari bursa terakhir.",
            "(P_t / P_(t-n) - 1) x 100",
            f"analytics.prices.return_pct(prices, {sessions})",
            sessions + 1,
            sessions + 1,
            "harga penutupan disesuaikan dividen/split (tidak tersedia jika kosong di awal atau "
            "akhir periode); harga penutupan biasa hanya jika sumber tidak menyediakannya",
        )
        for key, sessions in RETURN_PERIODS.items()
    },
    "52-week high": Term(
        "Tertinggi 52 minggu",
        "Harga tertinggi harian dalam sekitar satu tahun bursa.",
        "max(high) atas 252 hari bursa terakhir",
        "analytics.summary.price_summary (frame['high'].iloc[-252:].max())",
        252,
        252,
        "harga tertinggi harian",
    ),
    "52-week low": Term(
        "Terendah 52 minggu",
        "Harga terendah harian dalam sekitar satu tahun bursa.",
        "min(low) atas 252 hari bursa terakhir",
        "analytics.summary.price_summary (frame['low'].iloc[-252:].min())",
        252,
        252,
        "harga terendah harian",
    ),
    "Average volume 20d": Term(
        "Rata-rata volume 20 hari",
        "Jumlah lembar saham yang biasanya diperdagangkan per hari belakangan ini.",
        "mean(volume) atas 20 hari bursa terakhir",
        "analytics.prices.average_volume(volume, 20)",
        20,
        20,
        "volume (lembar)",
    ),
    "Volume vs 20d average (%)": Term(
        "Volume dibanding rata-rata",
        "Seberapa ramai hari bursa terakhir yang selesai dibanding 20 hari bursa sebelumnya.",
        "(V_t / mean(V_(t-20) .. V_(t-1)) - 1) x 100",
        "analytics.prices.volume_vs_average_pct(volume, 20)",
        21,
        21,
        "volume (lembar)",
    ),
    **{
        f"SMA {n}": Term(
            f"Rata-rata bergerak {n} hari (MA{n})",
            f"Harga penutupan rata-rata {n} hari bursa terakhir. Harga di atasnya sering "
            "dibaca sebagai tren naik, di bawahnya tren turun.",
            f"mean(close) atas {n} hari bursa terakhir",
            f"analytics.technical.sma(closes, {n})",
            n,
            n,
            "harga penutupan (belum disesuaikan)",
        )
        for n in (20, 50, 200)
    },
    "RSI 14": Term(
        "RSI 14 (Wilder)",
        "Mengukur seberapa cepat harga naik atau turun belakangan ini, skala 0 sampai 100. "
        "Di atas 70 sering disebut jenuh beli, di bawah 30 jenuh jual.",
        "100 - 100 / (1 + rata-rata kenaikan / rata-rata penurunan), penghalusan Wilder 14 hari",
        "analytics.technical.rsi_wilder(closes, 14)",
        None,
        15,
        "harga penutupan (belum disesuaikan)",
    ),
    "MACD line": Term(
        "Garis MACD",
        "Selisih rata-rata eksponensial cepat dan lambat; positif berarti harga jangka "
        "pendek di atas jangka menengah.",
        "EMA12(close) - EMA26(close)",
        "analytics.technical.macd(closes, 12, 26, 9)[0]",
        None,
        35,
        "harga penutupan (belum disesuaikan)",
    ),
    "MACD signal": Term(
        "Garis sinyal MACD",
        "Rata-rata eksponensial 9 hari dari garis MACD.",
        "EMA9(garis MACD)",
        "analytics.technical.macd(closes, 12, 26, 9)[1]",
        None,
        35,
        "harga penutupan (belum disesuaikan)",
    ),
    "MACD histogram": Term(
        "Histogram MACD",
        "Garis MACD dikurangi garis sinyal. Positif berarti dorongan jangka pendek menguat.",
        "garis MACD - garis sinyal",
        "analytics.technical.macd(closes, 12, 26, 9)[2]",
        None,
        35,
        "harga penutupan (belum disesuaikan)",
    ),
}

# Calculated from TERMS so that stocks can be compared; see analytics/screening.py.
DERIVED_TERMS: dict[str, Term] = {
    **{
        f"Price vs SMA {n} (%)": Term(
            f"Jarak harga dari MA{n}",
            f"Berapa persen harga penutupan di atas (positif) atau di bawah (negatif) rata-rata "
            f"{n} hari.",
            f"(close / SMA {n} - 1) x 100",
            "analytics.screening.percent_above(close, sma)",
            n,
            n,
            "harga penutupan (belum disesuaikan)",
        )
        for n in (20, 50, 200)
    },
    "MACD histogram (% of close)": Term(
        "Histogram MACD dibanding harga",
        "Histogram MACD dalam persen harga penutupan, supaya saham murah dan mahal bisa "
        "dibandingkan. Tandanya sama dengan histogram MACD.",
        "histogram MACD / close x 100",
        "analytics.screening.metric_values(summary)",
        None,
        35,
        "harga penutupan (belum disesuaikan)",
    ),
    "52-week position (%)": Term(
        "Posisi dalam 52 minggu",
        "Letak harga penutupan dalam rentang setahun: 0 berarti di titik terendah, 100 di titik "
        "tertinggi.",
        "(close - terendah 52 minggu) / (tertinggi - terendah 52 minggu) x 100",
        "insights.range_position(close, low, high)",
        252,
        252,
        "harga penutupan, tertinggi dan terendah harian (belum disesuaikan)",
    ),
}
ALL_TERMS = TERMS | DERIVED_TERMS

# Shown while a session is running. Not part of price_summary: it never feeds an indicator.
LIVE_TERM = Term(
    "Perubahan harga live",
    "Perubahan harga terakhir (tertunda) dibanding penutupan hari bursa sebelumnya. Tidak "
    "dipakai untuk RSI, MACD, rata-rata bergerak, return atau volume.",
    "(harga live / penutupan sebelumnya - 1) x 100",
    "analytics.prices.live_change_pct(quote, history)",
    2,
    1,
    "harga live dan harga penutupan (belum disesuaikan dividen)",
)


def anchor(metric: str) -> str:
    """URL fragment for a metric on the glossary page, e.g. 'RSI 14' -> 'rsi-14'."""
    return re.sub(r"[^a-z0-9]+", "-", metric.lower()).strip("-")


def data_window(history: PriceHistory, metric: str) -> tuple[date, date, int] | None:
    """First date, last date and number of trading days a metric used, or None if too short."""
    term = TERMS[metric]
    if len(history.bars) < term.minimum_bars:
        return None
    used = history.bars if term.bars is None else history.bars[-term.bars :]
    return used[0].trade_date, used[-1].trade_date, len(used)
