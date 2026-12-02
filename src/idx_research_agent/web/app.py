import hashlib
import logging
import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from pydantic import BaseModel

from idx_research_agent import insights
from idx_research_agent.analysis import glossary, overview, quality
from idx_research_agent.analysis.metrics import price_summary, to_frame
from idx_research_agent.assistant import disclosures, recorded
from idx_research_agent.assistant.agent import Answer, Turn, ask
from idx_research_agent.assistant.llm import LLMError
from idx_research_agent.config import Settings, configure_logging, shown_path
from idx_research_agent.data import feed, indices
from idx_research_agent.market import JAKARTA, should_poll
from idx_research_agent.models import PriceHistory, Quote, normalize_symbol
from idx_research_agent.storage.store import StoredPrices

logger = logging.getLogger(__name__)

POLL_SECONDS, POLL_SECONDS_CLOSED = 60, 300
HERE = Path(__file__).parent
CODE_HASH = hashlib.sha256(
    b"".join(path.read_bytes() for path in sorted(HERE.parent.rglob("*.py")))
).hexdigest()  # of all the code this process is running, so read once

MARKET_SECTIONS = ("status", "indices", "stats", "watchlist")
STOCK_SECTIONS = (
    "price",
    "price-formula",
    "headline",
    "chart-legend",
    "chart-data",
    "chart-live",
    "metric-returns",
    "metric-trend",
    "metric-rsi",
    "metric-range",
    "metric-macd",
    "metric-volume",
    "quality",
    "disclosure-form",
    "disclosure-files",
    "sources",
    "chat-chips",
)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # With --reload the app runs in a child process that never went through cli.main().
    settings = Settings()
    configure_logging(settings.log_level, settings.log_format)
    if settings.public:
        use_stored_prices(settings)
    yield


def use_stored_prices(settings: Settings) -> None:
    """A public server reads what the daily ingest saved: Yahoo refuses cloud servers."""
    # Imported here: the Firestore client takes seconds to load, and only this mode needs it.
    from idx_research_agent.storage.firestore import open_store

    store = open_store(settings)
    if store is None:
        logger.error("Public mode without IDX_AGENT_FIRESTORE_CREDENTIALS: no prices to show")
    feed.price_feed = feed.Feed(StoredPrices(store), keep_for=feed.STORED_TTL)


app = FastAPI(title="IDX Riset", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")


def asset_url(name: str) -> str:
    """URL that changes with the file, so browsers never run an old cached script or style."""
    return f"/static/{name}?v={(HERE / 'static' / name).stat().st_mtime_ns}"


templates.env.globals["asset_url"] = asset_url
templates.env.filters["pct"] = insights.pct
templates.env.filters["rupiah"] = insights.rupiah
templates.env.filters["poin"] = insights.poin
templates.env.filters["hari_jam"] = insights.hari_jam
templates.env.filters["tanggal"] = insights.tanggal
templates.env.filters["tanggal_pendek"] = insights.tanggal_pendek
templates.env.filters["jam"] = insights.jam
templates.env.globals["terms"] = glossary.ALL_TERMS
templates.env.globals["live_term"] = glossary.LIVE_TERM
templates.env.filters["anchor"] = glossary.anchor


def app_version() -> str:
    """Changes when the running code or a file sent to the browser changes."""
    files = [*(HERE / "templates").rglob("*.html"), *(HERE / "static").iterdir()]
    stamps = sorted(f"{path.name} {path.stat().st_mtime_ns}" for path in files)
    return hashlib.sha256("\n".join([CODE_HASH, *stamps]).encode()).hexdigest()[:12]


def sparkline_points(history: PriceHistory, width: int = 56, height: int = 22) -> str:
    """SVG polyline points for the last 30 closes, scaled to the box."""
    closes = [float(bar.close) for bar in history.bars[-30:]]
    low, high = min(closes), max(closes)
    span = (high - low) or 1
    step = width / max(len(closes) - 1, 1)
    return " ".join(
        f"{i * step:.1f},{height - 1 - (c - low) / span * (height - 2):.1f}"
        for i, c in enumerate(closes)
    )


templates.env.filters["sparkline"] = sparkline_points
SECTIONS = templates.get_template("sections.html")


def stock_detail(
    history: PriceHistory, loaded_quote: feed.Loaded[Quote], now: datetime
) -> dict[str, Any]:
    summary = price_summary(history)
    frame = to_frame(history)
    shown = overview.shown_price(history, loaded_quote.value, summary["Return 1D (%)"])
    position = insights.range_position(shown.price, summary["52-week low"], summary["52-week high"])
    # Rolling means for drawing only; the reported SMA figures come from analytics.
    chart = {
        "dates": [d.isoformat() for d in frame.index],
        "close": _json_numbers(frame["close"]),
        "ma50": _json_numbers(frame["close"].rolling(50).mean()),
        "ma200": _json_numbers(frame["close"].rolling(200).mean()),
    }
    marker = None
    if shown.quote is not None:
        marker = {"price": shown.price, "time": insights.jam(shown.quote.traded_at)}
    return {
        "history": history,
        "summary": summary,
        "shown": shown,
        "quote_error": loaded_quote.error,
        "headline": insights.headline(summary),
        "trend_note": insights.trend_note(
            shown.price,
            summary["SMA 50"],
            summary["SMA 200"],
            label="Harga live" if shown.quote else "Harga",
        ),
        "rsi_note": insights.rsi_note(summary["RSI 14"]),
        "macd_note": insights.macd_note(summary["MACD histogram"]),
        "volume_note": insights.volume_note(summary["Volume vs 20d average (%)"]),
        "range_position": position,
        "stopped_trading": None if shown.quote else quality.stopped_trading_note(history),
        "quality": quality.check_prices(history, now.astimezone(JAKARTA).date()),
        "windows": {metric: glossary.data_window(history, metric) for metric in glossary.TERMS},
        "chart": chart,
        "chart_live": marker,
    }


def disclosure_files(folder: Path, symbol: str, query: str) -> dict[str, Any]:
    files = [path.name for path in disclosures.document_files(folder, symbol)]
    return {"folder": shown_path(folder / symbol), "files": files, "query": query}


def disclosure_search(folder: Path, symbol: str, query: str) -> dict[str, Any]:
    """Quotes matching the query, if one is given and the stock has documents."""
    result: dict[str, Any] = {"hits": [], "error": None, "ran": False}
    if not (query.strip() and disclosures.document_files(folder, symbol)):
        return result
    result["ran"] = True
    try:
        result["hits"] = disclosures.search(disclosures.load_passages(folder, symbol), query)
    except disclosures.DocumentError as error:
        result["error"] = f"Dokumen tidak bisa dibaca: {error}"
    except ValueError:
        result["error"] = "Kata pencarian terlalu umum. Coba kata yang lebih spesifik."
    return result


def _json_numbers(series: pd.Series) -> list[float | None]:
    """Rounded values with NaN (the warm-up of a rolling mean) as null for JSON."""
    return [None if math.isnan(v) else round(v, 2) for v in series.tolist()]


def page_context(symbol: str, query: str, index_name: str, now: datetime) -> dict[str, Any]:
    """Everything the sections show, except the results of a disclosure search."""
    settings = Settings()
    index = indices.LISTS.get(index_name, indices.LQ45)
    error = code = None
    try:
        code = normalize_symbol(symbol)
    except ValueError as invalid:
        error = str(invalid)
    if settings.public and code and code not in indices.ALL_MEMBERS:
        # The daily ingest saves only these, so there is nothing else to read.
        error = f"{code} tidak tersedia. Situs ini hanya memuat saham {', '.join(indices.LISTS)}."
        code = None
    recording = recorded.load(recorded.PATH) if settings.public else None
    symbols = list(dict.fromkeys([*index.members, *([code] if code else [])]))
    histories, quotes = feed.load_market(symbols, code, now, with_quotes=not settings.public)
    # A stock that has no data at all must not turn the whole status amber.
    followed = {
        s: replace(quote, error=quote.error or histories[s].error)
        for s, quote in quotes.items()
        if histories[s].value is not None
    }
    rows = overview.stock_rows(index.members, histories, quotes)
    status = overview.status(code or "", followed or quotes, now)
    if settings.public:
        # Saved closing prices: never "live", even while the market trades.
        status = replace(status, level="warn" if status.reason else "idle")
    days = [h.value.as_of for h in histories.values() if h.value and h.value.as_of]
    context: dict[str, Any] = {
        "index": index,
        "lists": indices.LISTS,
        "index_values": feed.load_index_values(now),
        "rows": rows,
        "stats": overview.market_stats(rows),
        "status": status,
        "closing_date": max(days, default=None),
        "query": symbol,
        "code": code,
        "public": settings.public,
        "recording": recording,
        "agent_ready": bool(recording) if settings.public else settings.llm_api_key is not None,
        "model": settings.llm_model,
        "error": error,
        "detail": None,
    }
    if code is None:
        return context
    history = histories[code].value
    if history is None:
        context["error"] = f"Data harga untuk {code} tidak bisa diambil: {histories[code].error}"
        return context
    context["detail"] = stock_detail(history, quotes[code], now)
    context["prices_error"] = histories[code].error
    context["disclosures"] = disclosure_files(settings.disclosure_dir, code, query)
    retrieved = history.retrieved_at.astimezone(JAKARTA)
    context["retrieved"] = f"{insights.tanggal(retrieved.date())} {insights.jam(retrieved)}"
    return context


def render_sections(context: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Section name -> its HTML and a version that changes whenever the HTML does."""
    names = MARKET_SECTIONS + (STOCK_SECTIONS if context["detail"] else ())
    sections = {}
    for name in names:
        block = SECTIONS.blocks[name.replace("-", "_")]
        html = "".join(block(SECTIONS.new_context(context))).strip()
        version = hashlib.sha256(html.encode()).hexdigest()[:12]
        sections[name] = {"version": version, "html": html}
    return sections


def poll_seconds(now: datetime) -> int:
    return POLL_SECONDS if should_poll(now) else POLL_SECONDS_CLOSED


@app.get("/", response_class=HTMLResponse)
def home(
    request: Request, symbol: str = "BBCA", cari: str = "", index: str = "LQ45"
) -> HTMLResponse:
    now = datetime.now(tz=UTC)
    context = page_context(symbol, cari, index, now)
    context["sections"] = {
        # Safe to insert as is: the section templates already escaped every value.
        name: {"version": section["version"], "html": Markup(section["html"])}  # noqa: S704
        for name, section in render_sections(context).items()
    }
    if context["detail"]:
        context["search"] = disclosure_search(Settings().disclosure_dir, context["code"], cari)
    today = now.astimezone(JAKARTA).date()
    context["list_note"] = context["index"].validity_note(today)
    context["list_expired"] = context["index"].expired(today)
    context["poll_seconds"] = poll_seconds(now)
    context["app_version"] = app_version()
    return templates.TemplateResponse(request, "index.html", context)


@app.get("/api/live")
def live_update(
    symbol: str = "BBCA", cari: str = "", index: str = "LQ45", have: str = ""
) -> JSONResponse:
    """The sections that differ from `have`, which lists the browser's as "name:version,..."."""
    now = datetime.now(tz=UTC)
    context = page_context(symbol, cari, index, now)
    known = dict(item.split(":", 1) for item in have.split(",") if ":" in item)
    changed = {
        name: section
        for name, section in render_sections(context).items()
        if known.get(name) != section["version"]
    }
    return JSONResponse(
        {
            "app_version": app_version(),
            "has_detail": context["detail"] is not None,
            "poll_seconds": poll_seconds(now),
            "sections": changed,
        },
        headers={"Cache-Control": "no-store"},
    )


@app.get("/healthz")
def health() -> dict[str, str]:
    """For the host's health check, so it must not need Yahoo."""
    return {"status": "ok"}


@app.get("/glosarium", response_class=HTMLResponse)
def glossary_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "glossary.html", {})


class PastTurn(BaseModel):
    question: str
    symbols: list[str] = []


class Question(BaseModel):
    question: str
    history: list[PastTurn] = []


@app.post("/api/ask")
def ask_agent(body: Question) -> JSONResponse:
    settings = Settings()
    if settings.public:
        return recorded_answer(body.question)
    history = [Turn(turn.question, tuple(turn.symbols)) for turn in body.history]
    try:
        answer = ask(body.question, settings, history=history)
    except (LLMError, httpx.HTTPError) as error:
        return JSONResponse({"error": str(error)}, status_code=502)
    return answer_response(answer)


def recorded_answer(question: str) -> JSONResponse:
    recording = recorded.load(recorded.PATH)
    if recording is None or question not in recording.answers:
        error = "Versi publik hanya menjawab pertanyaan yang tersedia."
        return JSONResponse({"error": error}, status_code=404)
    answer = recording.answers[question]
    return answer_response(replace(answer, sources=(f"{recording.note}.", *answer.sources)))


def answer_response(answer: Answer) -> JSONResponse:
    return JSONResponse(
        {
            "answer": answer.text,
            "sources": list(answer.sources),
            "warnings": list(answer.warnings),
            "symbols": list(answer.symbols),
        }
    )
