import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from idx_research_agent.analysis.glossary import LIVE_TERM, TERMS, data_window
from idx_research_agent.analysis.metrics import (
    live_change_pct,
    previous_bar,
    price_summary,
)
from idx_research_agent.analysis.overview import live_note
from idx_research_agent.analysis.quality import check_prices
from idx_research_agent.assistant import disclosures
from idx_research_agent.assistant.disclosures import Passage
from idx_research_agent.config import shown_path
from idx_research_agent.data import feed
from idx_research_agent.data.feed import LOOKBACK_DAYS, Loaded
from idx_research_agent.data.yahoo import QUOTE_DELAY_MINUTES
from idx_research_agent.insights import jam, local_time
from idx_research_agent.market import JAKARTA, session
from idx_research_agent.models import IndexValue, PriceHistory, Quote, normalize_symbol


@dataclass(frozen=True)
class ToolResult:
    """What one tool call gives: an answer for the model, and what the code needs to check and
    cite the model's text."""

    content: dict[str, Any]  # what the model sees
    sources: dict[str, str] = field(default_factory=dict)
    quotes: tuple[Quote, ...] = ()  # live prices shown one by one, each with its own time
    group_quotes: tuple[Quote, ...] = ()  # those of an overview: one time for many stocks
    index_values: tuple[IndexValue, ...] = ()
    passages: tuple[Passage, ...] = ()  # document text the model was shown


def describe_history(history: PriceHistory) -> str:
    return (
        f"{history.symbol}: {history.source_name}, {history.source_url} "
        f"(retrieved {local_time(history.retrieved_at)}, data as of {history.as_of})"
    )


SYMBOL_PARAM = {
    "type": "string",
    "description": "IDX share code, e.g. BBCA, TLKM or BBRI.JK",
}
TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_price_summary",
            "description": (
                "Latest close, returns (1D to 1Y), 52-week high/low, volume statistics, "
                "SMA 20/50/200, RSI 14 and MACD for one IDX stock, computed from "
                "finished daily sessions; today is left out until it has settled."
            ),
            "parameters": {
                "type": "object",
                "properties": {"symbol": SYMBOL_PARAM},
                "required": ["symbol"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_quote",
            "description": (
                "The latest traded price (delayed, not real-time) of one IDX stock and its change "
                "from the previous session's close. Use it for the price now or today's move."
            ),
            "parameters": {
                "type": "object",
                "properties": {"symbol": SYMBOL_PARAM},
                "required": ["symbol"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_disclosures",
            "description": (
                "Search the disclosure documents (keterbukaan informasi) saved for one IDX "
                "stock. Returns matching passages with file name and page. Use words that "
                "would appear in the document; try Indonesian and English terms."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": SYMBOL_PARAM,
                    "query": {"type": "string", "description": "Search words, e.g. dividen"},
                },
                "required": ["symbol", "query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_daily_prices",
            "description": (
                "Daily close and volume of finished sessions for one IDX stock over the last "
                "N days."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": SYMBOL_PARAM,
                    "days": {"type": "integer", "minimum": 1, "maximum": LOOKBACK_DAYS},
                },
                "required": ["symbol", "days"],
            },
        },
    },
]


def run(name: str, arguments: str, disclosure_dir: Path, now: datetime) -> ToolResult:
    """Run one tool call. The model's arguments are untrusted input, so problems are
    returned to it as an error it can read instead of crashing the conversation."""
    try:
        args = json.loads(arguments)
        symbol = normalize_symbol(str(args["symbol"]))
        if name == "get_daily_prices":
            days = min(max(int(args["days"]), 1), LOOKBACK_DAYS)
        elif name == "search_disclosures":
            query = str(args["query"])
    except (ValueError, KeyError, TypeError, OverflowError) as error:  # overflow: days = Infinity
        return ToolResult({"error": f"invalid arguments: {error}"})
    match name:
        case "get_price_summary":
            return get_price_summary(symbol, now)
        case "get_daily_prices":
            return get_daily_prices(symbol, days, now)
        case "get_quote":
            return get_quote(symbol, now)
        case "search_disclosures":
            return search_disclosures(symbol, query, disclosure_dir)
    return ToolResult({"error": f"unknown tool {name}"})


def get_price_summary(symbol: str, now: datetime) -> ToolResult:
    loaded = feed.yahoo_feed.prices(symbol, now)
    history = loaded.value
    if history is None:
        return prices_unavailable(symbol, loaded)
    metrics = {}
    for metric, value in price_summary(history).items():
        window = data_window(history, metric)
        metrics[metric] = {
            "value": None if value is None else round(value, 2),
            "formula": TERMS[metric].formula,
            "data_from": window[0] if window else None,
            "data_to": window[1] if window else None,
            "trading_days": window[2] if window else None,
        }
    return price_result(history, loaded.error, now, {"metrics": metrics})


def get_daily_prices(symbol: str, days: int, now: datetime) -> ToolResult:
    loaded = feed.yahoo_feed.prices(symbol, now)
    if loaded.value is None:
        return prices_unavailable(symbol, loaded)
    first_day = now.astimezone(JAKARTA).date() - timedelta(days=days)
    recent = tuple(bar for bar in loaded.value.bars if bar.trade_date >= first_day)
    if not recent:
        return ToolResult({"error": f"no finished sessions of {symbol} since {first_day}"})
    bars = [{"date": bar.trade_date, "close": bar.close, "volume": bar.volume} for bar in recent]
    return price_result(loaded.value, loaded.error, now, {"bars": bars})


def prices_unavailable(symbol: str, loaded: Loaded[PriceHistory]) -> ToolResult:
    return ToolResult({"error": f"price data unavailable for {symbol}: {loaded.error}"})


def price_result(
    history: PriceHistory, refresh_error: str | None, now: datetime, figures: dict[str, Any]
) -> ToolResult:
    today = now.astimezone(JAKARTA).date()
    content = {
        "symbol": history.symbol,
        "company_name": history.company_name,
        "currency": history.currency,
        "as_of": history.as_of,
        "source": history.source_name,
        "limitations": history.limitations,
        "quality_flags": [asdict(flag) for flag in check_prices(history, today)],
        "refresh_error": refresh_error,  # not null: older prices, kept because the update failed
    }
    return ToolResult(content | figures, {history.source_url: describe_history(history)})


def get_quote(symbol: str, now: datetime) -> ToolResult:
    loaded = feed.yahoo_feed.quote(symbol, now)
    quote = loaded.value
    if quote is None:
        return ToolResult({"error": f"no current price for {symbol}: {loaded.error}"})
    history = feed.yahoo_feed.prices(symbol, now).value
    previous = previous_bar(quote, history) if history else None
    change = live_change_pct(quote, history) if history else None
    content = {
        "symbol": symbol,
        "price": quote.price,
        "currency": quote.currency,
        "traded_at": local_time(quote.traded_at),
        "minutes_since_trade": int((now - quote.traded_at).total_seconds() // 60),
        "delayed_by_about_minutes": QUOTE_DELAY_MINUTES,
        "market_phase_now": session(now),
        "volume_so_far": quote.volume,
        "change_pct": None if change is None else round(change, 2),
        "change_formula": LIVE_TERM.formula,
        "previous_close": previous.close if previous else None,
        "previous_close_date": previous.trade_date if previous else None,
        "corporate_action": live_note(quote, change),
        "refresh_error": loaded.error,  # not null: an older price, kept because the update failed
        "source": quote.source_name,
        "limitations": quote.limitations,
    }
    return ToolResult(
        content, sources={f"quote {quote.symbol}": describe_quote(quote)}, quotes=(quote,)
    )


def describe_quote(quote: Quote) -> str:
    return (
        f"{quote.symbol}: {quote.source_name}, {quote.source_url} (price traded "
        f"{local_time(quote.traded_at)}, delayed by about {QUOTE_DELAY_MINUTES} minutes, "
        f"retrieved {jam(quote.retrieved_at)})"
    )


def search_disclosures(symbol: str, query: str, folder: Path) -> ToolResult:
    files = disclosures.document_files(folder, symbol)
    if not files:
        saved_in = shown_path(folder / symbol)
        error = f"no disclosure documents saved in {saved_in}"
        return ToolResult({"symbol": symbol, "error": error})
    try:
        hits = disclosures.search(disclosures.load_passages(folder, symbol), query)
    except disclosures.DocumentError as problem:
        error = f"could not read the saved documents: {problem}"
        return ToolResult({"symbol": symbol, "error": error})
    except ValueError as problem:  # the query has no searchable words
        return ToolResult({"symbol": symbol, "error": str(problem)})
    content = {
        "symbol": symbol,
        "documents_searched": [path.name for path in files],
        "hits": [
            {"file": hit.passage.file, "page": hit.passage.page, "text": hit.passage.text}
            for hit in hits
        ],
    }
    return ToolResult(content, passages=tuple(hit.passage for hit in hits))


def describe_passage(passage: disclosures.Passage, folder: Path) -> str:
    saved_in = shown_path(folder / passage.symbol)
    return f"{passage.symbol}: {passage.file}, page {passage.page} (saved in {saved_in})"
