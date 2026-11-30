import json
import logging
import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from idx_research_agent import feed, lq45
from idx_research_agent.analytics.screening import (
    METRICS,
    OPERATORS,
    Condition,
    metric_values,
    screen,
)
from idx_research_agent.analytics.summary import price_summary
from idx_research_agent.glossary import ALL_TERMS, LIVE_TERM
from idx_research_agent.insights import jam, local_time
from idx_research_agent.market import JAKARTA, session
from idx_research_agent.models import PriceHistory, Quote, normalize_symbol
from idx_research_agent.overview import market_stats, stock_rows
from idx_research_agent.quality import check_prices
from idx_research_agent.yahoo import LIMITATIONS, QUOTE_DELAY_MINUTES, SOURCE_NAME

logger = logging.getLogger(__name__)

MOVERS = 5
MAX_CONDITIONS = 6
COMPARE_MIN, COMPARE_MAX = 2, 5
SOURCE_URL = "https://finance.yahoo.com/quote/<CODE>.JK/history/"
FINISHED_SESSIONS = "finished sessions only; today is left out until it has settled (16:30 WIB)"

# A free model once read "above average volume" as > 100, so the neutral value is spelled out.
VALUE_GUIDE = (
    "Values are in percent where the name has pct, and 0 is neutral: above its SMA 200 is "
    "pct_above_sma_200 > 0 (below: < 0); volume above average is volume_pct_above_avg_20d > 0, "
    "and > 100 means more than double the average; rising MACD momentum is "
    "macd_histogram_pct > 0; returns are positive for a rise. rsi_14 and position_52w_pct run "
    "from 0 to 100. Use only thresholds the user asked for."
)

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_lq45_overview",
            "description": (
                "The LQ45 stocks today: how many are up and down, average change, biggest gainers "
                "and losers by latest (delayed) price, most active, highest RSI, and the list of "
                "members with the dates it is valid. Use it for questions about LQ45 as a whole, "
                "today's movers, or whether a stock is a member."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "members_only": {
                        "type": "boolean",
                        "description": "true for only the member list, without any prices",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screen_lq45",
            "description": (
                "Filter and rank all LQ45 stocks by metrics of finished daily sessions. Returns "
                "the stocks meeting every condition, sorted; lowest RSI first is sort_by rsi_14, "
                f"order asc. {VALUE_GUIDE}"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "sort_by": {"type": "string", "enum": list(METRICS)},
                    "order": {
                        "type": "string",
                        "enum": ["asc", "desc"],
                        "description": "asc = lowest first, desc = highest first",
                    },
                    "conditions": {
                        "type": "array",
                        "maxItems": MAX_CONDITIONS,
                        "description": "All must be true. Leave empty to rank all stocks.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "metric": {"type": "string", "enum": list(METRICS)},
                                "operator": {"type": "string", "enum": list(OPERATORS)},
                                "value": {"type": "number"},
                            },
                            "required": ["metric", "operator", "value"],
                        },
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": len(lq45.MEMBERS),
                        "description": "Number of stocks to return, default 10",
                    },
                },
                "required": ["sort_by", "order"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compare_stocks",
            "description": (
                f"The same metrics side by side for {COMPARE_MIN} to {COMPARE_MAX} IDX stocks "
                "(also outside LQ45), from finished daily sessions, with the highest and lowest "
                "stock for every metric."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "symbols": {
                        "type": "array",
                        "items": {"type": "string", "description": "IDX share code, e.g. BBCA"},
                        "minItems": COMPARE_MIN,
                        "maxItems": COMPARE_MAX,
                    },
                },
                "required": ["symbols"],
            },
        },
    },
]


@dataclass(frozen=True)
class ToolResult:
    content: dict[str, Any]  # what the model sees
    sources: dict[str, str] = field(default_factory=dict)
    histories: tuple[PriceHistory, ...] = ()  # stocks to cite one by one
    quotes: tuple[Quote, ...] = ()  # live prices the model was shown


def run(name: str, arguments: str, now: datetime) -> ToolResult:
    """Run one tool call. Like agent.run_tool, bad arguments go back to the model as an error."""
    logger.info("Tool call %s(%s)", name, arguments)
    try:
        args = json.loads(arguments or "{}")
        if not isinstance(args, dict):
            raise TypeError("arguments must be an object")
        if name == "screen_lq45":
            query = parse_screen(args)
        elif name == "compare_stocks":
            symbols = parse_symbols(args["symbols"])
    except (ValueError, KeyError, TypeError, OverflowError) as error:
        return ToolResult({"error": f"invalid arguments: {error}"})
    if name == "get_lq45_overview":
        # Without prices the answer needs no trade time, and Yahoo is not asked for anything.
        return get_members(now) if args.get("members_only") is True else get_overview(now)
    if name == "screen_lq45":
        return screen_lq45(query, now)
    return compare_stocks(symbols, now)


# ---- overview ----------------------------------------------------------------------------


def get_members(now: datetime) -> ToolResult:
    content = membership(now) | {"members": lq45.MEMBERS}
    return ToolResult(content, sources={"LQ45 members": describe_members()})


def get_overview(now: datetime) -> ToolResult:
    members = get_members(now)
    rows = stock_rows(lq45.MEMBERS, *feed.load_market(list(lq45.MEMBERS), None, now))
    available = [row for row in rows if row["available"]]
    if not available:
        error = f"no prices available: {rows[0]['error']}"
        return ToolResult(members.content | {"error": error}, sources=members.sources)

    stats = market_stats(rows)
    day = max(row["shown"].day for row in available)
    counted = [r for r in available if r["shown"].day == day and r["shown"].change is not None]
    ranked = sorted(counted, key=lambda row: row["shown"].change, reverse=True)
    gainers = [row for row in ranked if row["shown"].change > 0][:MOVERS]
    losers = [row for row in reversed(ranked) if row["shown"].change < 0][:MOVERS]
    quotes = tuple(row["shown"].quote for row in counted if row["shown"].quote is not None)
    by_symbol = {row["symbol"]: row for row in available}
    content = members.content | {
        "market_phase_now": session(now),
        "trading_day": day,
        "prices": live_prices(quotes, len(counted)),
        "up": stats["up"],
        "down": stats["down"],
        "unchanged": stats["counted"] - stats["up"] - stats["down"],
        "counted": stats["counted"],
        "average_change_pct": rounded(stats["average_day"]),
        "average_note": "simple average of the counted stocks, NOT the LQ45 index or its change",
        "change_formulas": {
            "live price": LIVE_TERM.formula,
            "closing price": ALL_TERMS["Return 1D (%)"].formula,
        },
        "top_gainers": [mover(row) for row in gainers],
        "top_losers": [mover(row) for row in losers],
        "corporate_actions": {
            r["symbol"]: r["shown"].note for r in counted if r["shown"].note is not None
        },
        "from_finished_sessions": {
            "most_active_vs_20d_average_pct": record(stats["most_active"], by_symbol),
            "highest_rsi_14": record(stats["highest_rsi"], by_symbol),
        },
        "not_counted": [
            {"symbol": r["symbol"], "reason": not_counted(r, day)}
            for r in rows
            if r["symbol"] not in {c["symbol"] for c in counted}
        ],
        "refresh_errors": {r["symbol"]: r["error"] for r in available if r["error"]},
        "source": SOURCE_NAME,
        "limitations": LIMITATIONS,
    }
    histories = [row["history"] for row in available]
    sources = members.sources | {"LQ45 prices": describe_group(histories)}
    if quotes:
        sources["LQ45 quotes"] = describe_quotes(quotes)
    return ToolResult(content, sources=sources, quotes=quotes)


def live_prices(quotes: tuple[Quote, ...], counted: int) -> dict[str, Any]:
    if not quotes:
        return {"type": "closing prices of the trading day"}
    times = [quote.traded_at for quote in quotes]
    return {
        "type": "latest traded prices, not closes",
        "first_traded_at": local_time(min(times)),
        "last_traded_at": local_time(max(times)),
        "delayed_by_about_minutes": QUOTE_DELAY_MINUTES,
        # Around the close some stocks already have a closing price while others do not.
        "closing_prices_among_them": counted - len(quotes),
    }


def mover(row: dict[str, Any]) -> dict[str, Any]:
    shown = row["shown"]
    return {
        "symbol": row["symbol"],
        "company_name": row["name"],
        "price": shown.price,
        "currency": row["history"].currency,
        "change_pct": rounded(shown.change),
        "traded_at": local_time(shown.quote.traded_at) if shown.quote else f"close of {shown.day}",
    }


def record(
    best: tuple[str, float] | None, rows: dict[str, dict[str, Any]]
) -> dict[str, Any] | None:
    if best is None:
        return None
    symbol, value = best
    return {
        "symbol": symbol,
        "value": rounded(value),
        "data_to": rows[symbol]["history"].as_of,
    }


def not_counted(row: dict[str, Any], day: date) -> str:
    if not row["available"]:
        return f"no data: {row['error']}"
    if row["shown"].day != day:
        return f"latest price is from {row['shown'].day}"
    return "change not available"


# ---- screen ------------------------------------------------------------------------------


@dataclass(frozen=True)
class ScreenQuery:
    sort_by: str
    descending: bool
    conditions: list[Condition]
    limit: int


def parse_screen(args: dict[str, Any]) -> ScreenQuery:
    order = args["order"]
    if order not in ("asc", "desc"):
        raise ValueError(f"order must be asc or desc, not {order!r}")
    raw = args.get("conditions") or []
    if not isinstance(raw, list) or len(raw) > MAX_CONDITIONS:
        raise ValueError(f"conditions must be a list of at most {MAX_CONDITIONS}")
    conditions = [
        Condition(known(c["metric"], METRICS), known(c["operator"], OPERATORS), number(c["value"]))
        for c in raw
    ]
    limit = min(max(int(args.get("limit") or 10), 1), len(lq45.MEMBERS))
    return ScreenQuery(known(args["sort_by"], METRICS), order == "desc", conditions, limit)


def known(value: Any, allowed: Iterable[str]) -> str:
    if value not in list(allowed):
        raise ValueError(f"{value!r} is not one of {', '.join(allowed)}")
    return str(value)


def number(value: Any) -> float:
    # JSON from a model can hold NaN and Infinity, which would make a condition silently useless.
    if isinstance(value, bool) or not math.isfinite(float(value)):
        raise ValueError(f"{value!r} is not a number")
    return float(value)


def screen_lq45(query: ScreenQuery, now: datetime) -> ToolResult:
    loaded = feed.load_histories(list(lq45.MEMBERS), now)
    histories = {symbol: item.value for symbol, item in loaded.items() if item.value is not None}
    excluded = [
        {"symbol": symbol, "reason": f"no data: {item.error}"}
        for symbol, item in loaded.items()
        if item.value is None
    ]
    if not histories:
        return ToolResult({"error": f"no prices available: {excluded[0]['reason']}"})
    # A suspended stock's old figures must not be ranked against the others' current ones.
    newest = max(history.bars[-1].trade_date for history in histories.values())
    current = {s: h for s, h in histories.items() if h.bars[-1].trade_date == newest}
    excluded += [
        {"symbol": symbol, "reason": f"latest session is {history.as_of}, not {newest}"}
        for symbol, history in histories.items()
        if symbol not in current
    ]
    values = {symbol: metric_values(price_summary(h)) for symbol, h in current.items()}
    result = screen(values, query.conditions, query.sort_by, query.descending)
    excluded += [
        {"symbol": symbol, "reason": "a figure needed for this screen is not available"}
        for symbol in result.missing
    ]
    used = list(dict.fromkeys([query.sort_by, *(c.metric for c in query.conditions), "close"]))
    rows = [
        {
            "symbol": symbol,
            "company_name": current[symbol].company_name,
            **{metric: rounded(values[symbol][metric]) for metric in used},
            "quality_warnings": quality_warnings(current[symbol], now),
        }
        for symbol in result.matched[: query.limit]
    ]
    content = membership(now) | {
        "data_to": newest,
        "data_basis": FINISHED_SESSIONS,
        "currency": currencies(current.values()),
        "sorted_by": f"{query.sort_by}, {'highest' if query.descending else 'lowest'} first",
        "conditions": [f"{c.metric} {c.operator} {c.value:g}" for c in query.conditions],
        "stocks_screened": len(current) - len(result.missing),
        "matched": len(result.matched),
        "shown": len(rows),
        "rows": rows,
        "excluded": excluded,
        "refresh_errors": {
            s: item.error for s, item in loaded.items() if s in current and item.error
        },
        "metrics": describe_metrics(used),
        "source": SOURCE_NAME,
        "limitations": limitations(current[symbol] for symbol in result.matched[: query.limit]),
    }
    return ToolResult(
        content,
        sources={
            "LQ45 members": describe_members(),
            "LQ45 prices": describe_group(list(current.values())),
            # The model chooses the conditions, so the reader must see what was really asked.
            f"LQ45 screen {query}": describe_screen(query, content),
        },
    )


def describe_screen(query: ScreenQuery, content: dict[str, Any]) -> str:
    """The screen as it was run, in words the glossary page uses."""

    def name(metric: str) -> str:
        return ALL_TERMS[METRICS[metric]].name

    conditions = [f"{name(c.metric)} {c.operator} {c.value:g}" for c in query.conditions]
    order = "tertinggi" if query.descending else "terendah"
    return (
        f"Saringan yang dijalankan: {' dan '.join(conditions) or 'semua saham'}; urut "
        f"{name(query.sort_by)} {order}; {content['matched']} dari {content['stocks_screened']} "
        f"saham cocok, {content['shown']} dikirim ke asisten"
    )


# ---- comparison --------------------------------------------------------------------------


def parse_symbols(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        raise TypeError("symbols must be a list")
    symbols = list(dict.fromkeys(normalize_symbol(str(item)) for item in raw))
    if not COMPARE_MIN <= len(symbols) <= COMPARE_MAX:
        raise ValueError(f"give {COMPARE_MIN} to {COMPARE_MAX} different symbols")
    return symbols


def compare_stocks(symbols: list[str], now: datetime) -> ToolResult:
    loaded = feed.load_histories(symbols, now)
    histories = {symbol: item.value for symbol, item in loaded.items() if item.value is not None}
    values = {symbol: metric_values(price_summary(h)) for symbol, h in histories.items()}
    # Highest and lowest only make sense between figures of the same session.
    same_day = len({history.as_of for history in histories.values()}) == 1
    content = {
        "data_basis": FINISHED_SESSIONS,
        "same_data_to_for_all": same_day,
        "stocks": [
            {
                "symbol": symbol,
                "company_name": history.company_name,
                "in_lq45_list": symbol in lq45.MEMBERS,
                "currency": history.currency,
                "data_to": history.as_of,
                "metrics": {m: rounded(value) for m, value in values[symbol].items()},
                "quality_warnings": quality_warnings(history, now),
                "refresh_error": loaded[symbol].error,
            }
            for symbol, history in histories.items()
        ],
        "extremes": extremes(values) if same_day and len(values) > 1 else None,
        "not_available": {s: loaded[s].error for s in symbols if s not in histories},
        "lq45_list_valid": membership(now)["list_valid"],
        "metrics": describe_metrics(METRICS),
        "source": SOURCE_NAME,
        "limitations": limitations(histories.values()),
    }
    return ToolResult(content, histories=tuple(histories.values()))


def extremes(values: dict[str, dict[str, float | None]]) -> dict[str, Any]:
    """Highest and lowest stock per metric, where at least two stocks have the figure."""
    found = {}
    for metric in METRICS:
        if metric == "close":  # a higher share price does not mean anything by itself
            continue
        known_values = {s: v for s, stock in values.items() if (v := stock[metric]) is not None}
        if len(known_values) > 1:
            found[metric] = {
                "highest": max(known_values, key=lambda s: known_values[s]),
                "lowest": min(known_values, key=lambda s: known_values[s]),
            }
    return found


# ---- shared ------------------------------------------------------------------------------


def rounded(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


def membership(now: datetime) -> dict[str, Any]:
    today = now.astimezone(JAKARTA).date()
    return {
        "list_valid": {"from": lq45.VALID_FROM, "until": lq45.VALID_UNTIL},
        "list_warning": lq45.validity_note(today) if lq45.expired(today) else None,
        "list_source": "copied by hand from news reports, not read from IDX itself",
    }


def quality_warnings(history: PriceHistory, now: datetime) -> list[str]:
    flags = check_prices(history, now.astimezone(JAKARTA).date())
    return [f"{flag.title}: {flag.detail}" for flag in flags if flag.level == "warning"]


def describe_metrics(metrics: Iterable[str]) -> dict[str, Any]:
    described = {}
    for metric in metrics:
        term = ALL_TERMS[METRICS[metric]]
        days = term.bars or f"whole history, at least {term.minimum_bars}"
        described[metric] = {"formula": term.formula, "trading_days": days, "price": term.price}
    return described


def limitations(histories: Iterable[PriceHistory]) -> list[str]:
    """Those every stock shares once, the others with the stock's code."""
    found = list(LIMITATIONS)
    for history in histories:
        found += [f"{history.symbol}: {t}" for t in history.limitations if t not in LIMITATIONS]
    return found


def currencies(histories: Iterable[PriceHistory]) -> str:
    return ", ".join(sorted({history.currency for history in histories}))


def describe_members() -> str:
    return (
        f"LQ45 members: list of {len(lq45.MEMBERS)} stocks copied by hand, valid "
        f"{lq45.VALID_FROM} to {lq45.VALID_UNTIL}"
    )


def describe_group(histories: list[PriceHistory]) -> str:
    retrieved = [history.retrieved_at for history in histories]
    days = sorted({history.bars[-1].trade_date for history in histories})
    data = f"{days[0]}" if len(days) == 1 else f"{days[0]} to {days[-1]}"
    return (
        f"LQ45 daily prices, {len(histories)} stocks: {SOURCE_NAME}, {SOURCE_URL} (retrieved "
        f"{local_time(min(retrieved))} to {jam(max(retrieved))}, data as of {data})"
    )


def describe_quotes(quotes: tuple[Quote, ...]) -> str:
    traded = [quote.traded_at for quote in quotes]
    retrieved = max(quote.retrieved_at for quote in quotes)
    return (
        f"LQ45 latest prices, {len(quotes)} stocks: {SOURCE_NAME}, {SOURCE_URL} (traded "
        f"{local_time(min(traded))} to {jam(max(traded))}, delayed by about "
        f"{QUOTE_DELAY_MINUTES} minutes, retrieved {jam(retrieved)})"
    )
