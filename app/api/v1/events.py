from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.schemas.events import ECONOMIC_CATEGORIES, PaginatedEconomicEventsResponse
from app.services import economic_service as es
from app.services.economic_provider import EconomicProviderError

router = APIRouter(prefix="/events", tags=["events"], dependencies=[Depends(rate_limit("events", 90, 60))])


@router.get("/economic/categories")
def economic_categories() -> list[str]:
    return ECONOMIC_CATEGORIES


@router.get("/economic", response_model=PaginatedEconomicEventsResponse)
def economic_calendar(
    country: str = "",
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
            country=country,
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
