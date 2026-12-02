import argparse
import dataclasses
import json
import time
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path

import httpx

from idx_research_agent import __version__, config
from idx_research_agent.analysis.metrics import price_summary
from idx_research_agent.analysis.quality import stopped_trading_note
from idx_research_agent.assistant import recorded
from idx_research_agent.assistant.agent import Answer, ask
from idx_research_agent.assistant.llm import LLMError
from idx_research_agent.config import Settings, configure_logging
from idx_research_agent.data import indices
from idx_research_agent.data.feed import LOOKBACK_DAYS
from idx_research_agent.data.yahoo import (
    ProviderError,
    fetch_daily_prices,
    fetch_financials,
    fetch_index_value,
)
from idx_research_agent.insights import local_time
from idx_research_agent.market import JAKARTA
from idx_research_agent.models import PriceHistory, normalize_symbol
from idx_research_agent.storage import ingest
from idx_research_agent.storage.store import Report, Store, StoreError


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
    ask_parser.add_argument(
        "--save", action="store_true", help="Also save question, answer and sources in Firestore."
    )

    ingest_parser = commands.add_parser(
        "ingest",
        help="Download the price histories of all index list stocks to the local cache and "
        "Firestore, and the index values and reported financial figures to Firestore.",
    )
    ingest_parser.add_argument(
        "--years", type=int, default=10, help="Full calendar years before this one (default 10)."
    )
    ingest_parser.add_argument(
        "--force", action="store_true", help="Accept data that lacks sessions stored earlier."
    )

    commands.add_parser(
        "record",
        help="Record the assistant's answers for the public site (uses the model's quota).",
    )

    eval_parser = commands.add_parser("eval", help="Measure quality on synthetic data.")
    eval_parser.add_argument(
        "what",
        choices=["search", "assistant"],
        help="search needs no key; assistant asks the configured model and uses its quota.",
    )
    eval_parser.add_argument("--only", nargs="+", metavar="ID", help="Only these questions.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = Settings()
    configure_logging(settings.log_level, settings.log_format)

    match args.command:
        case "prices":
            return run_prices(args.symbols, args.days, args.end, args.save)
        case "analyze":
            return run_analyze(args.symbols, args.end)
        case "web":
            return run_web(args.port, args.reload)
        case "ask":
            return run_ask(args.question, settings, args.save)
        case "ingest":
            return run_ingest(args.years, args.force, settings)
        case "record":
            return run_record(settings)
        case "eval":
            return run_eval(args.what, args.only, settings)
    parser.print_help()
    return 0


def run_prices(symbols: list[str], days: int, end: date | None, folder: Path | None) -> int:
    histories, failed = fetch_all(symbols, days, end)
    for history in histories:
        print_source(history)
        print_bars(history)
        if folder:
            save_json(history, folder)
    return 1 if failed else 0


def run_analyze(symbols: list[str], end: date | None) -> int:
    histories, failed = fetch_all(symbols, LOOKBACK_DAYS, end)
    for history in histories:
        print_source(history)
        print_summary(history)
    return 1 if failed else 0


def fetch_all(
    symbols: list[str], days: int, end: date | None
) -> tuple[list[PriceHistory], list[str]]:
    """The histories, and the symbols that failed. Their reasons are printed here."""
    last_day = end or datetime.now(tz=UTC).astimezone(JAKARTA).date()
    histories: list[PriceHistory] = []
    failed: list[str] = []
    for symbol in dict.fromkeys(symbols):  # dedupe, keep order
        try:
            first_day = last_day - timedelta(days=days)
            histories.append(fetch_daily_prices(symbol, first_day, last_day))
        except (ProviderError, httpx.HTTPError) as error:
            print(f"{symbol}: failed: {error}")
            failed.append(symbol)
    return histories, failed


def run_web(port: int, reload: bool) -> int:
    import uvicorn  # imported here so other commands start fast

    print(f"Dashboard: http://localhost:{port}")
    uvicorn.run(
        "idx_research_agent.web.app:app",
        host="127.0.0.1",
        port=port,
        reload=reload,
        # Only our own code; the default would also scan .venv.
        reload_dirs=[str(Path(__file__).parent)] if reload else None,
    )
    return 0


def open_store(settings: Settings) -> Store | None:
    # The Firestore client takes seconds to import, so only the commands that use it pay for it.
    from idx_research_agent.storage import firestore

    return firestore.open_store(settings)


def run_ask(question: str, settings: Settings, save: bool = False) -> int:
    try:
        store = open_store(settings) if save else None
        if save and store is None:
            print("--save needs Firestore. Set IDX_AGENT_FIRESTORE_CREDENTIALS in .env.")
            return 1
        answer = ask(question, settings)
    except (LLMError, StoreError, httpx.HTTPError) as error:
        print(f"Agent failed: {error}")
        return 1
    print(answer.text)
    print("\nSources:")
    for source in answer.sources or ("None (no data tools were used)",):
        print(f"  - {source}")
    for warning in answer.warnings:
        print(f"\nWarning: {warning}")
    print("\nResearch information only, not investment advice.")
    if store is None:
        return 0
    try:
        report_id = store.save_report(
            Report(
                created_at=datetime.now(tz=UTC),
                question=question,
                text=answer.text,
                sources=answer.sources,
                warnings=answer.warnings,
                symbols=answer.symbols,
                model=settings.llm_model,
                app_version=__version__,
            )
        )
    except StoreError as error:
        print(f"Not saved: {error}")
        return 1
    print(f"Saved as report {report_id}.")
    return 0


def run_ingest(years: int, force: bool, settings: Settings) -> int:
    try:
        store = open_store(settings)
    except StoreError as error:
        print(f"Ingest failed: {error}")
        return 1
    started = time.perf_counter()
    with httpx.Client(timeout=30) as client:
        done, failed = ingest.ingest(
            indices.ALL_MEMBERS,
            years,
            settings.cache_dir,
            store,
            datetime.now(tz=UTC),
            partial(fetch_daily_prices, client=client),
            force,
            report=print_ingested,
        )
        if store is not None:
            saved, failed_values = ingest.ingest_index_values(
                store, partial(fetch_index_value, client=client)
            )
            failed |= failed_values
            with_figures, failed_figures = ingest.ingest_financials(
                store, indices.ALL_MEMBERS, partial(fetch_financials, client=client)
            )
            failed |= {f"{symbol} financials": reason for symbol, reason in failed_figures.items()}
    print(
        f"\n{len(done)} of {len(indices.ALL_MEMBERS)} stocks, "
        f"{sum(r.sessions for r in done):,} sessions, {time.perf_counter() - started:.0f} s"
    )
    if store is None:
        print(
            "Firestore is not configured: saved in the local cache only, "
            "without index values and financial figures."
        )
    else:
        print(f"{len(saved)} of {len(indices.YAHOO_TICKERS)} index values")
        print(f"{len(with_figures)} of {len(indices.ALL_MEMBERS)} stocks with financial figures")
        print(f"Firestore: {store.usage.reads} reads, {store.usage.writes} writes")
    for symbol, reason in failed.items():
        print(f"{symbol}: failed: {reason}")
    return 1 if failed else 0


def run_eval(what: str, only: list[str] | None, settings: Settings) -> int:
    # Only this command needs the questions and the made-up market.
    from idx_research_agent.evaluation import cases, report, run

    if what == "search":
        print("\n".join(report.search_lines()))
        return 0
    chosen = [case for case in cases.CASES if only is None or case.id in only]
    unknown = set(only or []) - {case.id for case in chosen}
    if unknown:
        known = ", ".join(case.id for case in cases.CASES)
        print(f"Unknown question: {', '.join(sorted(unknown))}. Choose from: {known}")
        return 2
    if settings.llm_api_key is None:
        print("The assistant needs an LLM API key. Set IDX_AGENT_LLM_API_KEY in .env.")
        return 1

    def print_result(result: run.Result) -> None:
        outcome = "passed" if result.passed else "FAILED"
        detail = result.error or "; ".join(result.problems)
        print(f"{result.case_id:<18} {outcome}  {result.seconds:5.1f} s  {detail}")

    print(f"{len(chosen)} questions to {settings.llm_model}, synthetic data only.")
    outcome = run.run_cases(chosen, settings, report=print_result)
    folder = config.PROJECT_ROOT / "reports" / "eval"
    path = report.save_report(outcome, len(chosen), settings, folder, datetime.now(tz=UTC))
    print(f"\n{sum(r.passed for r in outcome.results)} of {len(outcome.results)} passed.")
    print(f"Report: {path}")
    if outcome.stopped:
        print(f"{outcome.stopped}: {len(chosen) - len(outcome.results)} questions not answered.")
        return 1
    return 0


def run_record(settings: Settings) -> int:
    if settings.llm_api_key is None:
        print("Recording needs an LLM API key. Set IDX_AGENT_LLM_API_KEY in .env.")
        return 1

    def print_answer(question: str, outcome: Answer | str) -> None:
        print(f"\n# {question}")
        if isinstance(outcome, str):
            print(outcome)
            return
        print(outcome.text)
        for warning in outcome.warnings:
            print(f"Warning: {warning}")

    recording = recorded.record(settings, print_answer)
    total = len(recorded.QUESTIONS)
    print(f"\n{len(recording.answers)} of {total} questions answered.")
    if len(recording.answers) < total:
        print("Not saved, the earlier recording is unchanged.")
        return 1
    recorded.save(recording, recorded.PATH)
    print(f"Saved in {config.shown_path(recorded.PATH)}. Read every answer before publishing it.")
    return 0


def print_ingested(symbol: str, outcome: ingest.Ingested | str) -> None:
    if isinstance(outcome, str):
        print(f"{symbol}  failed: {outcome}")
        return
    print(
        f"{symbol}  {outcome.sessions:>5,} sessions  {outcome.first} to {outcome.last}  "
        f"{outcome.filler_sessions:>3} filler"
    )


def print_source(history: PriceHistory) -> None:
    print(f"\n{history.symbol}  {history.company_name or '(name not available)'}")
    print(f"  Source:    {history.source_name}  {history.source_url}")
    print(f"  Retrieved: {local_time(history.retrieved_at)}")
    print(f"  Data:      {len(history.bars)} bars to {history.as_of}, {history.currency}, delayed")
    for limitation in history.limitations:
        print(f"  Note:      {limitation}")
    stopped = stopped_trading_note(history)
    if stopped:
        print(f"  Warning:   {stopped}")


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
