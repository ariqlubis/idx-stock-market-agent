import argparse
import dataclasses
import json
import logging
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx

from idx_research_agent import __version__
from idx_research_agent.agent import ask
from idx_research_agent.analytics.summary import LOOKBACK_DAYS, price_summary
from idx_research_agent.config import Settings
from idx_research_agent.llm import LLMError
from idx_research_agent.logging_config import configure_logging
from idx_research_agent.models import PriceHistory, normalize_symbol
from idx_research_agent.yahoo import ProviderError, fetch_daily_prices

logger = logging.getLogger(__name__)


def idx_symbol(raw: str) -> str:
    try:
        return normalize_symbol(raw)
    except ValueError as error:  # argparse only shows the message for ArgumentTypeError
        raise argparse.ArgumentTypeError(str(error)) from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="idx-research-agent")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command")

    prices = commands.add_parser("prices", help="Show recent daily prices.")
    prices.add_argument("symbols", nargs="+", type=idx_symbol, help="e.g. BBCA bbri TLKM.JK")
    prices.add_argument("--days", type=int, default=30, help="Calendar days back (default 30).")
    prices.add_argument("--end", type=date.fromisoformat, help="YYYY-MM-DD, default today.")
    prices.add_argument("--save", type=Path, metavar="DIR", help="Also save each result as JSON.")

    analyze = commands.add_parser("analyze", help="Price statistics and technical indicators.")
    analyze.add_argument("symbols", nargs="+", type=idx_symbol)
    analyze.add_argument("--end", type=date.fromisoformat, help="YYYY-MM-DD, default today.")

    web = commands.add_parser("web", help="Start the web dashboard.")
    web.add_argument("--port", type=int, default=8000)
    web.add_argument(
        "--reload", action="store_true", help="Restart the server when the code changes."
    )

    ask_parser = commands.add_parser("ask", help="Ask the research agent (needs an LLM API key).")
    ask_parser.add_argument("question", help='e.g. "Bagaimana tren harga BBCA 3 bulan terakhir?"')
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = Settings()
    configure_logging(settings.log_level, settings.log_format)

    if args.command is None:
        logger.info("%s %s started (%s)", settings.app_name, __version__, settings.environment)
        return 0

    if args.command == "web":
        import uvicorn  # imported here so other commands start fast

        print(f"Dashboard: http://localhost:{args.port}")
        uvicorn.run(
            "idx_research_agent.web:app",
            host="127.0.0.1",
            port=args.port,
            reload=args.reload,
            # Only our own code; the default would also scan .venv.
            reload_dirs=[str(Path(__file__).parent)] if args.reload else None,
        )
        return 0
    if args.command == "ask":
        return run_ask(args.question, settings)

    end = args.end or datetime.now(tz=UTC).astimezone(settings.timezone_info).date()
    days = args.days if args.command == "prices" else LOOKBACK_DAYS
    failed = False
    for symbol in dict.fromkeys(args.symbols):  # dedupe, keep order
        try:
            history = fetch_daily_prices(symbol, end - timedelta(days=days), end)
        except (ProviderError, httpx.HTTPError) as error:
            print(f"{symbol}: failed: {error}")
            failed = True
            continue
        print_source(history, settings)
        if args.command == "prices":
            print_bars(history)
            if args.save:
                save_json(history, args.save)
        else:
            print_summary(history)
    return 1 if failed else 0


def run_ask(question: str, settings: Settings) -> int:
    try:
        answer = ask(question, settings)
    except (LLMError, httpx.HTTPError) as error:
        print(f"Agent failed: {error}")
        return 1
    print(answer.text)
    print("\nSources:")
    for source in answer.sources or ("None (no data tools were used)",):
        print(f"  - {source}")
    for warning in answer.warnings:
        print(f"\nWarning: {warning}")
    print("\nResearch information only, not investment advice.")
    return 0


def print_source(history: PriceHistory, settings: Settings) -> None:
    retrieved = history.retrieved_at.astimezone(settings.timezone_info)
    print(f"\n{history.symbol}  {history.company_name or '(name not available)'}")
    print(f"  Source:    {history.source_name}  {history.source_url}")
    print(f"  Retrieved: {retrieved:%Y-%m-%d %H:%M} {settings.timezone}")
    print(f"  Data:      {len(history.bars)} bars to {history.as_of}, {history.currency}, delayed")
    for limitation in history.limitations:
        print(f"  Note:      {limitation}")


def print_bars(history: PriceHistory, rows: int = 5) -> None:
    header = ("date", "open", "high", "low", "close", "adj close", "volume")
    print("  {:<10} {:>9} {:>9} {:>9} {:>9} {:>10} {:>13}".format(*header))
    for bar in history.bars[-rows:]:
        adjusted = f"{bar.adjusted_close:,}" if bar.adjusted_close is not None else "n/a"
        print(
            f"  {bar.trade_date} {bar.open:>9,} {bar.high:>9,} {bar.low:>9,} {bar.close:>9,} "
            f"{adjusted:>10} {bar.volume:>13,}"
        )


def print_summary(history: PriceHistory) -> None:
    for name, value in price_summary(history).items():
        shown = "Not available (not enough data)" if value is None else f"{value:,.2f}"
        print(f"  {name:<28} {shown}")
    print("  Fundamentals: Not available (no financial statement source yet)")


def save_json(history: PriceHistory, directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{history.symbol}_{history.retrieved_at:%Y%m%dT%H%M%SZ}.json"
    path.write_text(json.dumps(dataclasses.asdict(history), default=str, indent=2))
    return path
