import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.fundamentals import service
from app.schemas.fundamentals import (
    PeriodKind,
    ProfileResponse,
    RatiosResponse,
    StatementKind,
    StatementResponse,
    SummaryResponse,
)

router = APIRouter(
    prefix="/fundamentals", tags=["fundamentals"], dependencies=[Depends(rate_limit("fundamentals", 120, 60))]
)

SYMBOL = re.compile(r"^[A-Za-z0-9.\-]{1,15}$")


def valid_symbol(symbol: str) -> str:
    if not SYMBOL.match(symbol):
        raise HTTPException(422, "Invalid symbol")
    return symbol.upper()


def _statement(db: Session, symbol: str, statement: str, period: str, limit: int, page: int):
    return service.statement_response(db, valid_symbol(symbol), statement, period, limit, page)


Limit = Query(5, ge=1, le=20, description="Number of historical periods per page")
Page = Query(1, ge=1, le=2, description="Page of periods (newest first)")


@router.get("/{symbol}/financials", response_model=StatementResponse)
def financials(
    symbol: str,
    statement: StatementKind = "income",
    period: PeriodKind = "annual",
    limit: int = Limit,
    page: int = Page,
    db: Session = Depends(get_db),
):
    """Any one statement. Missing values are null (never zero); each period carries its source, currency and fetch time."""
    return _statement(db, symbol, statement, period, limit, page)


@router.get("/{symbol}/income-statement", response_model=StatementResponse)
def income_statement(
    symbol: str, period: PeriodKind = "annual", limit: int = Limit, page: int = Page, db: Session = Depends(get_db)
):
    return _statement(db, symbol, "income", period, limit, page)


@router.get("/{symbol}/balance-sheet", response_model=StatementResponse)
def balance_sheet(
    symbol: str, period: PeriodKind = "annual", limit: int = Limit, page: int = Page, db: Session = Depends(get_db)
):
    return _statement(db, symbol, "balance", period, limit, page)


@router.get("/{symbol}/cash-flow", response_model=StatementResponse)
def cash_flow(
    symbol: str, period: PeriodKind = "annual", limit: int = Limit, page: int = Page, db: Session = Depends(get_db)
):
    return _statement(db, symbol, "cashflow", period, limit, page)


@router.get("/{symbol}/ratios", response_model=RatiosResponse)
def ratios(
    symbol: str, period: PeriodKind = "annual", limit: int = Query(5, ge=1, le=20), db: Session = Depends(get_db)
):
    """Ratios calculated from the stored statements (methodology included), plus provider-reported values where available.
    Market-dependent valuation uses the latest price and applies to the latest period only."""
    return service.ratios_response(db, valid_symbol(symbol), period, limit)


@router.get("/{symbol}/profile", response_model=ProfileResponse)
def profile(symbol: str, db: Session = Depends(get_db)):
    return service.profile_response(db, valid_symbol(symbol))


@router.get("/{symbol}/summary", response_model=SummaryResponse)
def summary(symbol: str, period: Literal["annual", "quarterly"] = "annual", db: Session = Depends(get_db)):
    return service.summary_response(db, valid_symbol(symbol), period)
