import re

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.schemas.news import NEWS_CATEGORIES, CompanyNewsResponse, PaginatedNewsResponse
from app.services import news_service as ns
from app.services.news_provider import NewsProviderError

router = APIRouter(prefix="/news", tags=["news"], dependencies=[Depends(rate_limit("news", 90, 60))])

_SYM = re.compile(r"^[A-Za-z0-9.\-^=&]{1,20}$")


@router.get("/categories")
def news_categories() -> list[str]:
    return NEWS_CATEGORIES


@router.get("", response_model=PaginatedNewsResponse)
def market_news(
    category: str = "All News",
    q: str = "",
    symbol: str = "",
    symbols: str = "",
    source: str = "",
    publisher: str = "",
    from_date: str | None = None,
    to_date: str | None = None,
    sort_by: str = Query("latest", pattern="^(latest|relevance)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(15, ge=1, le=50),
    refresh: bool = False,
    db: Session = Depends(get_db),
):
    try:
        return ns.get_market_news(
            db,
            category=category,
            q=q,
            symbol=symbol,
            symbols=symbols,
            source=source,
            publisher=publisher,
            from_date=from_date,
            to_date=to_date,
            sort_by=sort_by,
            page=page,
            page_size=page_size,
            refresh=refresh,
        )
    except NewsProviderError as e:
        raise HTTPException(502, f"News provider unavailable: {e}") from None


@router.get("/company/{symbol}", response_model=CompanyNewsResponse)
def company_news(
    symbol: str,
    from_date: str | None = None,
    to_date: str | None = None,
    category: str = "",
    page: int = Query(1, ge=1),
    page_size: int = Query(15, ge=1, le=50),
    refresh: bool = False,
    db: Session = Depends(get_db),
):
    sym = symbol.strip().upper()
    if not _SYM.match(sym):
        raise HTTPException(422, "Invalid symbol")
    try:
        return ns.get_company_news(
            db,
            sym,
            from_date=from_date,
            to_date=to_date,
            category=category,
            page=page,
            page_size=page_size,
            refresh=refresh,
        )
    except NewsProviderError as e:
        raise HTTPException(502, f"Company news unavailable for {sym}: {e}") from None
