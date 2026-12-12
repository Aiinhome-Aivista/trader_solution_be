from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.schemas.events import (
    ECONOMIC_CATEGORIES,
    PaginatedCorporateActionsResponse,
    PaginatedDividendsResponse,
    PaginatedEarningsResponse,
    PaginatedEconomicEventsResponse,
    PaginatedIposResponse,
    ProviderStatusResponse,
)
from app.services import dividend_service as div_s
from app.services import earnings_service as earn_s
from app.services import economic_service as es
from app.services import ipo_corporate_service as ipo_s
from app.services.coverage_service import coverage_report
from app.services.dividend_provider import DividendProviderError
from app.services.earnings_provider import EarningsProviderError
from app.services.economic_provider import EconomicProviderError
from app.services.event_sync import provider_status
from app.services.ipo_corporate_provider import EventProviderError

router = APIRouter(prefix="/events", tags=["events"], dependencies=[Depends(rate_limit("events", 90, 60))])


@router.get("/providers/status", response_model=ProviderStatusResponse)
def providers_status(db: Session = Depends(get_db)):
    """Per-provider enabled flag, availability, last success/failure and coverage (no raw provider payloads)."""
    return provider_status(db)


@router.get("/coverage")
def events_coverage(refresh: bool = False, db: Session = Depends(get_db)):
    """Measured coverage per category: which target countries/exchanges have stored data, from which providers."""
    return coverage_report(db, refresh=refresh)


@router.get("/economic/categories")
def economic_categories() -> list[str]:
    return ECONOMIC_CATEGORIES


@router.get("/economic", response_model=PaginatedEconomicEventsResponse)
def economic_calendar(
    q: str = "",
    country: str = "",
    currency: str = "",
    region: str = "",
    category: str = "",
    impact: str = "",
    from_date: str | None = None,
    to_date: str | None = None,
    tz: str = "UTC",
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
    refresh: bool = False,
    db: Session = Depends(get_db),
):
    try:
        return es.get_economic_events(
            db,
            q=q,
            country=country,
            currency=currency,
            region=region,
            category=category,
            impact=impact,
            from_date=from_date,
            to_date=to_date,
            tz=tz,
            page=page,
            page_size=page_size,
            refresh=refresh,
        )
    except EconomicProviderError as e:
        raise HTTPException(502, f"Economic calendar provider unavailable: {e}") from None


@router.get("/earnings", response_model=PaginatedEarningsResponse)
def earnings_calendar(
    symbol: str = "",
    q: str = "",
    exchange: str = "",
    sector: str = "",
    timing: str = "",
    bucket: str = Query("all", pattern="^(all|today|upcoming|past)$"),
    min_market_cap: float | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
    refresh: bool = False,
    db: Session = Depends(get_db),
):
    try:
        return earn_s.get_earnings_events(
            db,
            symbol=symbol,
            q=q,
            exchange=exchange,
            sector=sector,
            timing=timing,
            bucket=bucket,
            min_market_cap=min_market_cap,
            from_date=from_date,
            to_date=to_date,
            page=page,
            page_size=page_size,
            refresh=refresh,
        )
    except EarningsProviderError as e:
        raise HTTPException(502, f"Earnings calendar provider unavailable: {e}") from None


@router.get("/dividends", response_model=PaginatedDividendsResponse)
def dividends_calendar(
    symbol: str = "",
    q: str = "",
    country: str = "",
    exchange: str = "",
    sector: str = "",
    dividend_type: str = "",
    ex_date: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    payment_date: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    from_date: str | None = None,
    to_date: str | None = None,
    min_yield: float | None = None,
    max_yield: float | None = None,
    bucket: str = Query("all", pattern="^(all|upcoming|today|recent|week|announced|payments|historical)$"),
    sort_by: str = Query(
        "exDividendDate",
        pattern="^(exDividendDate|paymentDate|declarationDate|dividendYield|dividendAmount|companyName|symbol|country)$",
    ),
    sort_dir: str = Query("asc", pattern="^(asc|desc)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
    refresh: bool = False,
    db: Session = Depends(get_db),
):
    try:
        return div_s.get_dividend_events(
            db,
            symbol=symbol,
            q=q,
            country=country,
            exchange=exchange,
            sector=sector,
            dividend_type=dividend_type,
            ex_date=ex_date,
            payment_date=payment_date,
            from_date=from_date,
            to_date=to_date,
            min_yield=min_yield,
            max_yield=max_yield,
            bucket=bucket,
            sort_by=sort_by,
            sort_dir=sort_dir,
            page=page,
            page_size=page_size,
            refresh=refresh,
        )
    except DividendProviderError as e:
        raise HTTPException(502, f"Dividends provider unavailable: {e}") from None


@router.get("/ipos", response_model=PaginatedIposResponse)
def ipo_calendar(
    q: str = "",
    symbol: str = "",
    country: str = "",
    exchange: str = "",
    status: str = "",
    record_type: str = Query("", pattern="^(confirmed_ipo|regulatory_filing_detected|)$"),
    industry: str = "",
    from_date: str | None = None,
    to_date: str | None = None,
    sort_by: str = Query("expectedDate", pattern="^(expectedDate|companyName|status|filingDate)$"),
    sort_order: str = Query("", pattern="^(asc|desc|)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
    refresh: bool = False,
    db: Session = Depends(get_db),
):
    try:
        return ipo_s.get_ipo_events(
            db,
            q=q,
            symbol=symbol,
            country=country,
            exchange=exchange,
            status=status,
            record_type=record_type,
            industry=industry,
            from_date=from_date,
            to_date=to_date,
            sort_by=sort_by,
            sort_order=sort_order,
            page=page,
            page_size=page_size,
            refresh=refresh,
        )
    except EventProviderError as e:
        raise HTTPException(502, f"IPO calendar provider unavailable: {e}") from None


@router.get("/corporate-actions", response_model=PaginatedCorporateActionsResponse)
def corporate_actions(
    symbol: str = "",
    q: str = "",
    action_type: str = "",
    country: str = "",
    exchange: str = "",
    bucket: str = Query("all", pattern="^(all|upcoming|latest|historical)$"),
    from_date: str | None = None,
    to_date: str | None = None,
    sort_by: str = Query("effectiveDate", pattern="^(effectiveDate|companyName|actionType|symbol)$"),
    sort_dir: str = Query("desc", pattern="^(asc|desc)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
    refresh: bool = False,
    db: Session = Depends(get_db),
):
    try:
        return ipo_s.get_corporate_actions(
            db,
            symbol=symbol,
            q=q,
            action_type=action_type,
            country=country,
            exchange=exchange,
            bucket=bucket,
            from_date=from_date,
            to_date=to_date,
            sort_by=sort_by,
            sort_dir=sort_dir,
            page=page,
            page_size=page_size,
            refresh=refresh,
        )
    except EventProviderError as e:
        raise HTTPException(502, f"Corporate actions provider unavailable: {e}") from None
