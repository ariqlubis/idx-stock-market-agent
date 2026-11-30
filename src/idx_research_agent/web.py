import hashlib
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

from idx_research_agent import disclosures, feed, glossary, insights, live, lq45, overview, quality
from idx_research_agent.agent import ask
from idx_research_agent.analytics.prices import to_frame
from idx_research_agent.analytics.summary import price_summary
from idx_research_agent.config import Settings
from idx_research_agent.llm import LLMError
from idx_research_agent.logging_config import configure_logging
from idx_research_agent.market import JAKARTA, should_poll
from idx_research_agent.models import PriceHistory, Quote, normalize_symbol

POLL_SECONDS, POLL_SECONDS_CLOSED = 60, 300
HERE = Path(__file__).parent
CODE_HASH = hashlib.sha256(
    b"".join(path.read_bytes() for path in sorted(HERE.rglob("*.py")))
).hexdigest()  # of the code this process is running, so read once

MARKET_SECTIONS = ("status", "stats", "watchlist")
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
    yield


app = FastAPI(title="IDX Riset", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")


def asset_url(name: str) -> str:
    """URL that changes with the file, so browsers never run an old cached script or style."""
    return f"/static/{name}?v={(HERE / 'static' / name).stat().st_mtime_ns}"


templates.env.globals["asset_url"] = asset_url
templates.env.filters["pct"] = insights.pct
templates.env.filters["rupiah"] = insights.rupiah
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


def stock_detail(
    history: PriceHistory, loaded_quote: feed.Loaded[Quote], now: datetime
) -> dict[str, Any]:
    summary = price_summary(history)
    frame = to_frame(history)
    shown = live.shown_price(history, loaded_quote.value, summary["Return 1D (%)"])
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
        "quality": quality.check_prices(history, now.astimezone(JAKARTA).date()),
        "windows": {metric: glossary.data_window(history, metric) for metric in glossary.TERMS},
        "chart": chart,
        "chart_live": marker,
    }


def disclosure_files(folder: Path, symbol: str, query: str) -> dict[str, Any]:
    files = [path.name for path in disclosures.document_files(folder, symbol)]
    return {"folder": folder / symbol, "files": files, "query": query}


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


def page_context(symbol: str, query: str, now: datetime) -> dict[str, Any]:
    """Everything the sections show, except the results of a disclosure search."""
    settings = Settings()
    error = code = None
    try:
        code = normalize_symbol(symbol)
    except ValueError as invalid:
        error = str(invalid)
    symbols = list(dict.fromkeys([*lq45.MEMBERS, *([code] if code else [])]))
    histories, quotes = feed.load_market(symbols, code, now)
    # A stock that has no data at all must not turn the whole status amber.
    followed = {
        s: replace(quote, error=quote.error or histories[s].error)
        for s, quote in quotes.items()
        if histories[s].value is not None
    }
    rows = overview.stock_rows(lq45.MEMBERS, histories, quotes)
    for row in rows:
        if row["available"]:
            row["spark"] = sparkline_points(row["history"])
    context: dict[str, Any] = {
        "rows": rows,
        "stats": overview.market_stats(rows),
        "status": live.status(code or "", followed or quotes, now),
        "query": symbol,
        "code": code,
        "agent_ready": settings.llm_api_key is not None,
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
        html = templates.get_template(f"sections/{name}.html").render(context).strip()
        version = hashlib.sha256(html.encode()).hexdigest()[:12]
        sections[name] = {"version": version, "html": html}
    return sections


def poll_seconds(now: datetime) -> int:
    return POLL_SECONDS if should_poll(now) else POLL_SECONDS_CLOSED


@app.get("/", response_class=HTMLResponse)
def index(request: Request, symbol: str = "BBCA", cari: str = "") -> HTMLResponse:
    now = datetime.now(tz=UTC)
    context = page_context(symbol, cari, now)
    context["sections"] = {
        # Safe to insert as is: the section templates already escaped every value.
        name: {"version": section["version"], "html": Markup(section["html"])}  # noqa: S704
        for name, section in render_sections(context).items()
    }
    if context["detail"]:
        context["search"] = disclosure_search(Settings().disclosure_dir, context["code"], cari)
    today = now.astimezone(JAKARTA).date()
    context["list_note"] = lq45.validity_note(today)
    context["list_expired"] = lq45.expired(today)
    context["poll_seconds"] = poll_seconds(now)
    context["app_version"] = app_version()
    return templates.TemplateResponse(request, "index.html", context)


@app.get("/api/live")
def live_update(symbol: str = "BBCA", cari: str = "", have: str = "") -> JSONResponse:
    """The sections that differ from `have`, which lists the browser's as "name:version,..."."""
    now = datetime.now(tz=UTC)
    context = page_context(symbol, cari, now)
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


@app.get("/glosarium", response_class=HTMLResponse)
def glossary_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "glossary.html", {})


class Question(BaseModel):
    question: str


@app.post("/api/ask")
def ask_agent(body: Question) -> JSONResponse:
    try:
        answer = ask(body.question, Settings())
    except (LLMError, httpx.HTTPError) as error:
        return JSONResponse({"error": str(error)}, status_code=502)
    return JSONResponse(
        {"answer": answer.text, "sources": list(answer.sources), "warnings": list(answer.warnings)}
    )
