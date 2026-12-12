import re

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.schemas.fundamentals import (
    CompanyProfileResponse,
    FinancialRatiosResponse,
    FinancialStatementResponse,
    FinancialSummaryResponse,
    FxRateResponse,
    PeriodType,
    StatementType,
)
from app.services import fundamentals_service as fs
from app.services.fundamentals_provider import FundamentalsProviderError

router = APIRouter(prefix="/fundamentals", tags=["fundamentals"], dependencies=[Depends(rate_limit("fundamentals", 90, 60))])

_SYM = re.compile(r"^[A-Za-z0-9.\-^=&]{1,20}$")


def _clean_sym(symbol: str) -> str:
    sym = symbol.strip().upper()
    if not _SYM.match(sym):
        raise HTTPException(422, "Invalid symbol")
    return sym


@router.get("/fx-rate", response_model=FxRateResponse)
def fx_rate(
    from_currency: str = Query(..., min_length=3, max_length=3, pattern=r"^[A-Za-z]{3}$"),
    to_currency: str = Query(..., min_length=3, max_length=3, pattern=r"^[A-Za-z]{3}$"),
):
    try:
        return fs.get_fx_rate(from_currency, to_currency)
    except FundamentalsProviderError as e:
        raise HTTPException(502, str(e)) from None


@router.get("/{symbol}/profile", response_model=CompanyProfileResponse)
def company_profile(symbol: str, refresh: bool = False, db: Session = Depends(get_db)):
    sym = _clean_sym(symbol)
    try:
        return fs.get_profile(db, sym, refresh=refresh)
    except FundamentalsProviderError as e:
        raise HTTPException(502, f"Profile unavailable for {sym}: {e}") from None


@router.get("/{symbol}/summary", response_model=FinancialSummaryResponse)
def financial_summary(
    symbol: str,
    period: PeriodType = "annual",
    limit: int = Query(5, ge=1, le=12),
    refresh: bool = False,
    db: Session = Depends(get_db),
):
    sym = _clean_sym(symbol)
    try:
        return fs.get_summary(db, sym, period_type=period, limit=limit, refresh=refresh)
    except FundamentalsProviderError as e:
        raise HTTPException(502, f"Financial summary unavailable for {sym}: {e}") from None


@router.get("/{symbol}/financials", response_model=FinancialStatementResponse)
def financial_statement(
    symbol: str,
    statement: StatementType = "income",
    period: PeriodType = "annual",
    limit: int = Query(8, ge=1, le=12),
    refresh: bool = False,
    db: Session = Depends(get_db),
):
    sym = _clean_sym(symbol)
    try:
        return fs.get_statement(db, sym, statement, period, limit, refresh=refresh)
    except FundamentalsProviderError as e:
        raise HTTPException(502, f"Financial statement unavailable for {sym}: {e}") from None


@router.get("/{symbol}/income-statement", response_model=FinancialStatementResponse)
def income_statement(
    symbol: str,
    period: PeriodType = "annual",
    limit: int = Query(8, ge=1, le=12),
    refresh: bool = False,
    db: Session = Depends(get_db),
):
    sym = _clean_sym(symbol)
    try:
        return fs.get_statement(db, sym, "income", period, limit, refresh=refresh)
    except FundamentalsProviderError as e:
        raise HTTPException(502, f"Income statement unavailable for {sym}: {e}") from None


@router.get("/{symbol}/balance-sheet", response_model=FinancialStatementResponse)
def balance_sheet(
    symbol: str,
    period: PeriodType = "annual",
    limit: int = Query(8, ge=1, le=12),
    refresh: bool = False,
    db: Session = Depends(get_db),
):
    sym = _clean_sym(symbol)
    try:
        return fs.get_statement(db, sym, "balance", period, limit, refresh=refresh)
    except FundamentalsProviderError as e:
        raise HTTPException(502, f"Balance sheet unavailable for {sym}: {e}") from None


@router.get("/{symbol}/cash-flow", response_model=FinancialStatementResponse)
def cash_flow(
    symbol: str,
    period: PeriodType = "annual",
    limit: int = Query(8, ge=1, le=12),
    refresh: bool = False,
    db: Session = Depends(get_db),
):
    sym = _clean_sym(symbol)
    try:
        return fs.get_statement(db, sym, "cashflow", period, limit, refresh=refresh)
    except FundamentalsProviderError as e:
        raise HTTPException(502, f"Cash flow unavailable for {sym}: {e}") from None


@router.get("/{symbol}/ratios", response_model=FinancialRatiosResponse)
def financial_ratios(
    symbol: str,
    period: PeriodType = "annual",
    limit: int = Query(8, ge=1, le=12),
    refresh: bool = False,
    db: Session = Depends(get_db),
):
    sym = _clean_sym(symbol)
    try:
        return fs.get_ratios(db, sym, period, limit, refresh=refresh)
    except FundamentalsProviderError as e:
        raise HTTPException(502, f"Financial ratios unavailable for {sym}: {e}") from None
