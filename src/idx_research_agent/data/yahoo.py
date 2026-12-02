import logging
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from functools import cache
from typing import Any

import httpx

from idx_research_agent.data.indices import YAHOO_TICKERS
from idx_research_agent.market import JAKARTA, SESSION_SETTLED
from idx_research_agent.models import (
    FinancialPeriod,
    Financials,
    IndexValue,
    PriceBar,
    PriceHistory,
    Quote,
)

logger = logging.getLogger(__name__)

CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
HISTORY_PAGE_URL = "https://finance.yahoo.com/quote/{ticker}/history/"
SOURCE_NAME = "Yahoo Finance (unofficial chart endpoint)"
QUOTE_DELAY_MINUTES = 10  # measured, not stated by Yahoo
LIMITATIONS = (
    "Unofficial Yahoo endpoint: no SLA, may change or rate-limit without notice.",
    "Not licensed for redistribution; personal research and development only.",
    "Yahoo does not document its IDX delay or adjustment method; verify against IDX data.",
)

UNFINISHED_NOTE = "Today's unfinished session is excluded."

FINANCIALS_URL = (
    "https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{ticker}"
)
FINANCIALS_PAGE_URL = "https://finance.yahoo.com/quote/{ticker}/financials/"
FINANCIALS_SOURCE_NAME = "Yahoo Finance (unofficial fundamentals endpoint)"
FINANCIALS_LIMITATIONS = (
    "Unofficial Yahoo endpoint: no SLA, may change or rate-limit without notice.",
    "Not licensed for redistribution; personal research and development only.",
    "Yahoo does not document how it maps IDX reports to its items; verify against the "
    "company's report on idx.co.id.",
    "IDX interim reports are year-to-date; Yahoo shows 3-month quarters without saying how it "
    "derives them.",
)
# Our name for each figure, and Yahoo's.
FINANCIAL_ITEMS = {
    "revenue": "TotalRevenue",
    "net_income": "NetIncomeCommonStockholders",
    "total_assets": "TotalAssets",
    "total_liabilities": "TotalLiabilitiesNetMinorityInterest",
    "equity": "StockholdersEquity",
    "shares_outstanding": "OrdinarySharesNumber",
}
REPORT_MONTHS = {"annual": 12, "quarterly": 3}


class ProviderError(Exception):
    pass


def fetch_daily_prices(
    symbol: str, start: date, end: date, client: httpx.Client | None = None
) -> PriceHistory:
    """Finished daily bars for an IDX code between start and end (inclusive, Jakarta dates)."""
    params: dict[str, str | int] = {
        "period1": int(datetime.combine(start, time.min, JAKARTA).timestamp()),
        "period2": int(datetime.combine(end + timedelta(days=1), time.min, JAKARTA).timestamp()),
        "interval": "1d",
        "includeAdjustedClose": "true",
    }
    payload = _get_json(CHART_URL, f"{symbol}.JK", params, client)
    with _unexpected_payload_explained(f"{symbol}.JK"):
        return parse_chart(symbol, payload, start, end, retrieved_at=datetime.now(tz=UTC))


def fetch_quote(symbol: str, client: httpx.Client | None = None) -> Quote:
    params: dict[str, str | int] = {"range": "1d", "interval": "1d", "events": "div,splits"}
    payload = _get_json(CHART_URL, f"{symbol}.JK", params, client)
    with _unexpected_payload_explained(f"{symbol}.JK"):
        return parse_quote(symbol, payload, retrieved_at=datetime.now(tz=UTC))


@cache
def shared_client() -> httpx.Client:
    """One client for all requests: a new one each time costs a TLS context and a handshake."""
    return httpx.Client(timeout=10)


def fetch_index_value(name: str, client: httpx.Client | None = None) -> IndexValue:
    ticker = YAHOO_TICKERS[name]
    # Only with a range of one day is "chartPreviousClose" the close of the session before.
    payload = _get_json(CHART_URL, ticker, {"range": "1d", "interval": "1d"}, client)
    with _unexpected_payload_explained(ticker):
        meta = payload["chart"]["result"][0]["meta"]
        value, previous = meta["regularMarketPrice"], meta["chartPreviousClose"]
        traded_at = meta["regularMarketTime"]
        if not (value and previous and traded_at):
            raise ProviderError(f"Yahoo returned no current value for {name}")
        return IndexValue(
            name=name,
            value=_price(value),
            previous_close=_price(previous),
            traded_at=datetime.fromtimestamp(traded_at, tz=UTC),
            retrieved_at=datetime.now(tz=UTC),
            source_name=SOURCE_NAME,
            source_url=HISTORY_PAGE_URL.format(ticker=ticker),
        )


def fetch_financials(symbol: str, client: httpx.Client | None = None) -> Financials:
    now = datetime.now(tz=UTC)
    params: dict[str, str | int] = {
        "type": ",".join(
            period + item for period in REPORT_MONTHS for item in FINANCIAL_ITEMS.values()
        ),
        # Yahoo answers with the periods it keeps, however early the start.
        "period1": int(datetime(2000, 1, 1, tzinfo=UTC).timestamp()),
        "period2": int(now.timestamp()),
    }
    payload = _get_json(FINANCIALS_URL, f"{symbol}.JK", params, client)
    with _unexpected_payload_explained(f"{symbol}.JK"):
        return parse_financials(symbol, payload, retrieved_at=now)


def _get_json(
    url_template: str, ticker: str, params: dict[str, str | int], client: httpx.Client | None
) -> dict[str, Any]:
    url = url_template.format(ticker=ticker)
    headers = {"User-Agent": "idx-research-agent/0.1 (personal research)"}
    logger.info("Fetching %s from Yahoo", ticker)
    if client is None:
        response = shared_client().get(url, params=params, headers=headers)
    else:
        response = client.get(url, params=params, headers=headers)
    if response.status_code == 404:
        raise ProviderError(f"{ticker} not found on Yahoo Finance")
    response.raise_for_status()
    try:
        payload: dict[str, Any] = response.json()
    except ValueError as error:
        raise ProviderError(f"Yahoo did not return JSON for {ticker}") from error
    return payload


@contextmanager
def _unexpected_payload_explained(ticker: str) -> Iterator[None]:
    """Yahoo's format is undocumented: whatever does not fit the parser is a ProviderError."""
    try:
        yield
    except (LookupError, TypeError, ValueError, AttributeError, ArithmeticError) as error:
        raise ProviderError(f"Yahoo returned an unexpected response for {ticker}") from error


def parse_chart(
    symbol: str, payload: dict[str, Any], start: date, end: date, retrieved_at: datetime
) -> PriceHistory:
    result: dict[str, Any] = payload["chart"]["result"][0]
    quote = result["indicators"]["quote"][0]
    adjusted = result["indicators"].get("adjclose", [{}])[0].get("adjclose")
    limitations = list(LIMITATIONS)

    # Today's bar changes until the session has settled, and a part-day bar would distort
    # every indicator and the volume comparison. The live price is a Quote instead.
    now_jakarta = retrieved_at.astimezone(JAKARTA)
    unfinished_day = now_jakarta.date() if now_jakarta.time() < SESSION_SETTLED else None

    bars: dict[date, PriceBar] = {}
    unusable_rows = 0
    skipped_unfinished = False
    for i, timestamp in enumerate(result.get("timestamp") or []):
        trade_date = datetime.fromtimestamp(timestamp, tz=JAKARTA).date()
        if trade_date == unfinished_day:
            skipped_unfinished = True
            continue
        row = [quote[key][i] for key in ("open", "high", "low", "close", "volume")]
        # Yahoo sends nulls for non-trading days and suspended sessions.
        # A price of zero is not a price either (open is shown but never calculated with).
        if None in row or min(row[1:4]) <= 0:
            unusable_rows += 1
            continue
        if not start <= trade_date <= end:
            continue
        adjusted_close = adjusted[i] if adjusted else None
        # Later rows win: Yahoo can repeat the latest session as a live row.
        bars[trade_date] = PriceBar(
            trade_date=trade_date,
            open=_price(row[0]),
            high=_price(row[1]),
            low=_price(row[2]),
            close=_price(row[3]),
            adjusted_close=_price(adjusted_close) if adjusted_close else None,
            volume=int(row[4]),
        )

    if not bars:
        raise ProviderError(f"Yahoo returned no prices for {symbol}.JK between {start} and {end}")
    if unusable_rows:
        limitations.append(f"{unusable_rows} row(s) with missing or zero prices were skipped.")
    not_adjusted = sum(1 for bar in bars.values() if bar.adjusted_close is None)
    if not_adjusted == len(bars):
        limitations.append("No adjusted close from the source: returns use the close.")
    elif not_adjusted:
        limitations.append(
            f"{not_adjusted} day(s) without an adjusted close: returns that start or end there "
            "are not available."
        )
    if skipped_unfinished:
        limitations.append(UNFINISHED_NOTE)
    currency = result["meta"].get("currency", "unknown")
    if currency != "IDR":
        limitations.append(f"Source reports currency {currency}, not IDR.")

    return PriceHistory(
        symbol=symbol,
        company_name=result["meta"].get("longName") or result["meta"].get("shortName"),
        currency=currency,
        bars=tuple(bars[d] for d in sorted(bars)),
        source_name=SOURCE_NAME,
        source_url=HISTORY_PAGE_URL.format(ticker=f"{symbol}.JK"),
        retrieved_at=retrieved_at,
        is_delayed=True,
        limitations=tuple(limitations),
    )


def parse_quote(symbol: str, payload: dict[str, Any], retrieved_at: datetime) -> Quote:
    result: dict[str, Any] = payload["chart"]["result"][0]
    meta = result["meta"]
    price, traded_at = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
    if not price or not traded_at:
        raise ProviderError(f"Yahoo returned no current price for {symbol}.JK")
    volume = meta.get("regularMarketVolume")
    currency = meta.get("currency", "unknown")
    limitations = list(LIMITATIONS)
    if currency != "IDR":
        limitations.append(f"Source reports currency {currency}, not IDR.")
    trade_time = datetime.fromtimestamp(traded_at, tz=UTC)
    trade_date = trade_time.astimezone(JAKARTA).date()
    dividends = _events_on(trade_date, result, "dividends")
    splits = _events_on(trade_date, result, "splits")
    return Quote(
        symbol=symbol,
        price=_price(price),
        volume=int(volume) if volume is not None else None,
        traded_at=trade_time,
        currency=currency,
        source_name=SOURCE_NAME,
        source_url=HISTORY_PAGE_URL.format(ticker=f"{symbol}.JK"),
        retrieved_at=retrieved_at,
        is_delayed=True,
        limitations=tuple(limitations),
        ex_dividend=_price(sum(event["amount"] for event in dividends)) if dividends else None,
        split=splits[0]["splitRatio"] if splits else None,
    )


def parse_financials(symbol: str, payload: dict[str, Any], retrieved_at: datetime) -> Financials:
    # One series per requested type, e.g. "annualTotalRevenue": [{"asOfDate": ...}, ...].
    series: dict[str, list[dict[str, Any] | None]] = {}
    for result in payload["timeseries"]["result"]:
        name = result["meta"]["type"][0]
        series[name] = result.get(name) or []

    figures: dict[tuple[date, int], dict[str, float]] = defaultdict(dict)
    currencies: dict[tuple[date, int], set[str]] = defaultdict(set)
    for period, months in REPORT_MONTHS.items():
        for item, yahoo_item in FINANCIAL_ITEMS.items():
            for row in series.get(period + yahoo_item, []):
                if row is None:  # Yahoo pads periods it has no figure for
                    continue
                key = (date.fromisoformat(row["asOfDate"]), months)
                figures[key][item] = row["reportedValue"]["raw"]
                if item != "shares_outstanding":  # Yahoo gives share counts a currency too
                    currencies[key].add(row["currencyCode"])

    limitations = list(FINANCIALS_LIMITATIONS)
    periods: list[FinancialPeriod] = []
    for (period_end, months), values in sorted(figures.items()):
        report_currencies = currencies[period_end, months]
        if not report_currencies:
            continue  # Yahoo can have a quarter's share count without any of its figures
        if len(report_currencies) > 1:
            # e.g. a USD revenue labelled IDR: no figure of such a report can be trusted.
            limitations.append(
                f"The {months}-month report to {period_end} is left out: Yahoo gives it in "
                f"{' and '.join(sorted(report_currencies))}."
            )
            continue
        [currency] = report_currencies
        shares = values.get("shares_outstanding")
        periods.append(
            FinancialPeriod(
                period_end=period_end,
                months=months,
                currency=currency,
                revenue=_amount(values.get("revenue")),
                net_income=_amount(values.get("net_income")),
                total_assets=_amount(values.get("total_assets")),
                total_liabilities=_amount(values.get("total_liabilities")),
                equity=_amount(values.get("equity")),
                shares_outstanding=None if shares is None else int(shares),
            )
        )
    if not periods:
        raise ProviderError(f"Yahoo has no financial statements for {symbol}.JK")

    reported = {item for values in figures.values() for item in values}
    missing = [item.replace("_", " ") for item in FINANCIAL_ITEMS if item not in reported]
    if missing:
        limitations.append(f"Not reported by Yahoo: {', '.join(missing)}.")
    foreign = sorted({period.currency for period in periods} - {"IDR"})
    if foreign:
        limitations.append(f"Reported in {', '.join(foreign)}, while prices are in IDR.")
    return Financials(
        symbol=symbol,
        periods=tuple(periods),
        source_name=FINANCIALS_SOURCE_NAME,
        source_url=FINANCIALS_PAGE_URL.format(ticker=f"{symbol}.JK"),
        retrieved_at=retrieved_at,
        limitations=tuple(limitations),
    )


def _events_on(day: date, result: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    events = (result.get("events") or {}).get(kind) or {}
    return [
        event
        for event in events.values()
        if datetime.fromtimestamp(event["date"], tz=JAKARTA).date() == day
    ]


def _price(value: float) -> Decimal:
    # Yahoo sends binary floats; 4 dp removes noise like 1020.0000000001.
    return Decimal(str(round(value, 4)))


def _amount(value: float | None) -> Decimal | None:
    # str() gives the shortest text that reads back as the same float: no binary noise.
    return None if value is None else Decimal(str(value))
