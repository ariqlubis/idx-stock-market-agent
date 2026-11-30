from decimal import Decimal

from idx_research_agent.models import FinancialStatement

FULL_YEAR = ("annual", "ttm")


def _amount(statement: FinancialStatement, field: str) -> Decimal | None:
    """A monetary field in whole currency units."""
    value: Decimal | None = getattr(statement, field)
    return None if value is None else value * statement.unit_multiplier


def _require_full_year(statement: FinancialStatement) -> None:
    if statement.period_type not in FULL_YEAR:
        raise ValueError(f"earnings ratios need annual or TTM figures, got {statement.period_type}")


def _require_currency(statement: FinancialStatement, price_currency: str) -> None:
    if price_currency != statement.currency:
        raise ValueError(f"price is in {price_currency} but statements are in {statement.currency}")


def _ratio(numerator: Decimal | None, denominator: Decimal | None) -> float | None:
    # A zero or negative denominator (loss, negative equity or revenue) makes it meaningless.
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return float(numerator / denominator)


def eps(statement: FinancialStatement) -> float | None:
    _require_full_year(statement)
    shares = statement.shares_outstanding
    return _ratio(_amount(statement, "net_income"), Decimal(shares) if shares else None)


def book_value_per_share(statement: FinancialStatement) -> float | None:
    shares = statement.shares_outstanding
    return _ratio(_amount(statement, "total_equity"), Decimal(shares) if shares else None)


def market_cap(statement: FinancialStatement, price: Decimal, price_currency: str) -> float | None:
    _require_currency(statement, price_currency)
    if statement.shares_outstanding is None:
        return None
    return float(price * statement.shares_outstanding)


def price_to_earnings(
    statement: FinancialStatement, price: Decimal, price_currency: str
) -> float | None:
    _require_full_year(statement)
    _require_currency(statement, price_currency)
    shares = statement.shares_outstanding
    return _ratio(price * shares if shares else None, _amount(statement, "net_income"))


def price_to_book(
    statement: FinancialStatement, price: Decimal, price_currency: str
) -> float | None:
    _require_currency(statement, price_currency)
    shares = statement.shares_outstanding
    return _ratio(price * shares if shares else None, _amount(statement, "total_equity"))


def return_on_equity_pct(statement: FinancialStatement) -> float | None:
    """Net income / period-end equity * 100."""
    _require_full_year(statement)
    roe = _ratio(_amount(statement, "net_income"), _amount(statement, "total_equity"))
    return None if roe is None else roe * 100


def debt_to_equity(statement: FinancialStatement) -> float | None:
    """Total liabilities / equity (the common IDX screening definition)."""
    return _ratio(_amount(statement, "total_liabilities"), _amount(statement, "total_equity"))


def margin_pct(statement: FinancialStatement, field: str) -> float | None:
    """gross_profit, operating_income or net_income as a percent of revenue (any period type)."""
    margin = _ratio(_amount(statement, field), _amount(statement, "revenue"))
    return None if margin is None else margin * 100
