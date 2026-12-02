from datetime import date, datetime

from idx_research_agent.market import JAKARTA


def pct(value: float) -> str:
    """+4,2% style, Indonesian decimal comma."""
    return f"{value:+.1f}%".replace(".", ",")


def poin(value: float) -> str:
    """5476.18 -> '5.476,18' (index points)."""
    return f"{value:,.2f}".translate(str.maketrans(",.", ".,"))


def rupiah(value: float) -> str:
    """Rp 12.016 style, Indonesian thousands separator."""
    return "Rp " + f"{value:,.0f}".replace(",", ".")


def rupiah_per_share(value: float) -> str:
    """Rp 208,4 style: dividends per share can have decimals, which rupiah() would round away."""
    text = f"{value:,.2f}".rstrip("0").rstrip(".")
    return "Rp " + text.translate(str.maketrans(",.", ".,"))


def headline(summary: dict[str, float | None]) -> str:
    """One sentence on the medium-term move and the long-term trend."""
    close, sma200 = summary["Latest close"], summary["SMA 200"]
    for label, period in (("3M", "3 bulan"), ("1M", "1 bulan"), ("1W", "1 minggu")):
        change = summary[f"Return {label} (%)"]
        if change is not None:
            direction = "naik" if change >= 0 else "turun"
            sentence = f"Dalam {period} harga {direction} {pct(abs(change))[1:]}"
            break
    else:
        return "Data harga belum cukup untuk diringkas."
    if close is None or sma200 is None:
        return sentence + "."
    if close >= sma200:
        return sentence + " dan berada di atas rata-rata 200 hari, tanda tren jangka panjang naik."
    return sentence + " dan berada di bawah rata-rata 200 hari, tanda tren jangka panjang melemah."


def trend_note(
    price: float, sma50: float | None, sma200: float | None, label: str = "Harga"
) -> str:
    if sma50 is None or sma200 is None:
        return "Butuh minimal 200 hari bursa untuk membaca tren jangka panjang."
    if price >= sma50 and price >= sma200:
        return f"{label} di atas kedua rata-rata: biasanya dibaca sebagai tren naik."
    if price < sma50 and price < sma200:
        return f"{label} di bawah kedua rata-rata: biasanya dibaca sebagai tren turun."
    return f"{label} di antara kedua rata-rata: arah tren belum jelas."


def rsi_note(rsi: float | None) -> str:
    if rsi is None:
        return "Belum tersedia: riwayat terlalu pendek atau harga tidak bergerak."
    if rsi > 70:
        return "Di atas 70: harga naik cepat belakangan ini, sebagian orang menyebutnya jenuh beli."
    if rsi < 30:
        return (
            "Di bawah 30: harga turun cepat belakangan ini, sebagian orang menyebutnya jenuh jual."
        )
    return "Antara 30 dan 70: belum di zona ekstrem."


def range_position(close: float, low: float | None, high: float | None) -> float | None:
    """Where the price sits in the 52-week range: 0 = yearly low, 100 = yearly high.

    A live price can fall outside 0 to 100, because the range covers finished sessions only.
    """
    if low is None or high is None or high == low:
        return None
    return (close - low) / (high - low) * 100


def macd_note(histogram: float | None) -> str:
    if histogram is None:
        return "Belum tersedia: butuh minimal 35 hari bursa."
    if histogram >= 0:
        return "Garis MACD di atas garis sinyal: dorongan harga jangka pendek sedang menguat."
    return "Garis MACD di bawah garis sinyal: dorongan harga jangka pendek sedang melemah."


def volume_note(change: float | None) -> str:
    if change is None:
        return "Belum tersedia: butuh minimal 21 hari bursa."
    if change >= 50:
        return "Jauh lebih ramai dari biasanya."
    if change <= -50:
        return "Jauh lebih sepi dari biasanya."
    return "Tidak jauh dari keramaian biasanya."


DAYS = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]


def tanggal(day: date) -> str:
    """Jumat 28 Nov 2026."""
    return f"{DAYS[day.weekday()]} {day.day} {MONTHS[day.month - 1]} {day.year}"


def tanggal_pendek(day: date) -> str:
    """28 Nov."""
    return f"{day.day} {MONTHS[day.month - 1]}"


def jam(moment: datetime) -> str:
    """14:16 WIB."""
    return f"{moment.astimezone(JAKARTA):%H:%M} WIB"


def hari_jam(moment: datetime) -> str:
    """'Selasa 1 Des 2026 16:00 WIB'"""
    return f"{tanggal(moment.astimezone(JAKARTA).date())} {jam(moment)}"


def local_time(moment: datetime) -> str:
    """2026-11-30 14:16 WIB, for the agent."""
    return f"{moment.astimezone(JAKARTA):%Y-%m-%d} {jam(moment)}"


def umur(seconds: float) -> str:
    """'10 menit lalu', or empty when it is a day or older and the date says more.

    static/live.js repeats this rule to keep the text current between updates.
    """
    minutes = int(seconds // 60)
    if minutes < 1:
        return "baru saja"
    if minutes < 60:
        return f"{minutes} menit lalu"
    if minutes < 24 * 60:
        return f"{minutes // 60} jam lalu"
    return ""
