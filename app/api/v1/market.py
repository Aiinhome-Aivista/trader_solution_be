import re

from fastapi import APIRouter, Depends, HTTPException, Query

from app.core.ratelimit import rate_limit
from app.schemas.market import (
    AssetClass,
    MarketInstrument,
    OptionsChainResponse,
    PaginatedInstrumentsResponse,
)
from app.services import market_service as ms
from app.services.market_catalog import OPTION_UNDERLYINGS

router = APIRouter(prefix="/market", tags=["market"], dependencies=[Depends(rate_limit("market", 120, 60))])

_SYM = re.compile(r"^[A-Za-z0-9.\-^=&]{1,20}$")


def _symbols(raw: str, max_n: int = 40) -> list[str]:
    syms = [s.strip().upper() for s in raw.split(",") if s.strip()]
    if not syms or len(syms) > max_n or not all(_SYM.match(s) for s in syms):
        raise HTTPException(422, "Invalid symbols")
    return list(dict.fromkeys(syms))


@router.get("/quotes")
def quotes(symbols: str = Query(..., description="Comma-separated Yahoo symbols")):
    return ms.quotes(_symbols(symbols, 250))


@router.get("/candles")
def candles(symbol: str, tf: str = "1D"):
    if tf not in ms.CANDLE_RANGES:
        raise HTTPException(422, "Unsupported timeframe: use " + ", ".join(ms.CANDLE_RANGES))
    (sym,) = _symbols(symbol, 1)
    try:
        return ms.candles(sym, tf)
    except ms.UpstreamError:
        raise HTTPException(502, "Market data provider unavailable") from None


@router.get("/smc")
def smc(symbol: str, tf: str = "1D"):
    """Smart-money overlays (structure breaks, order blocks, fair value gaps, session levels) for a chart.

    Descriptive only: these are rules applied to past candles, not predictions or advice.
    """
    if tf not in ms.CANDLE_RANGES:
        raise HTTPException(422, "Unsupported timeframe: use " + ", ".join(ms.CANDLE_RANGES))
    (sym,) = _symbols(symbol, 1)
    try:
        return {"symbol": sym, "tf": tf, "read": ms.smc_read(sym, tf)}
    except ms.UpstreamError:
        raise HTTPException(502, "Market data provider unavailable") from None


@router.get("/news")
def news(symbols: str = "^GSPC,AAPL,MSFT,NVDA"):
    try:
        return ms.news(_symbols(symbols, 10))
    except (ms.UpstreamError, Exception):
        raise HTTPException(502, "News provider unavailable") from None


@router.get("/search")
def search(q: str = Query(..., min_length=1, max_length=40)):
    try:
        return ms.search(q.strip())
    except ms.UpstreamError:
        raise HTTPException(502, "Search provider unavailable") from None


@router.get("/instruments/{asset_class}", response_model=PaginatedInstrumentsResponse)
def list_instruments(
    asset_class: AssetClass,
    q: str = "",
    country: str = "",
    exchange: str = "",
    category: str = "",
    issuer: str = "",
    sector: str = "",
    index_type: str = "",
    base_currency: str = "",
    quote_currency: str = "",
    coin: str = "",
    underlying: str = "",
    min_aum: float | None = None,
    max_expense_ratio: float | None = None,
    min_market_cap: float | None = None,
    min_volume: int | None = None,
    max_spread: float | None = None,
    sort_by: str = "symbol",
    sort_dir: str = "asc",
    sort_order: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    if asset_class == "options":
        raise HTTPException(422, "Use /market/options for options chains")
    return ms.list_instruments(
        asset_class,
        q=q,
        country=country,
        exchange=exchange,
        category=category,
        issuer=issuer,
        sector=sector,
        index_type=index_type,
        base_currency=base_currency,
        quote_currency=quote_currency,
        coin=coin,
        underlying=underlying,
        min_aum=min_aum,
        max_expense_ratio=max_expense_ratio,
        min_market_cap=min_market_cap,
        min_volume=min_volume,
        max_spread=max_spread,
        sort_by=sort_by,
        sort_dir=sort_order or sort_dir,
        page=page,
        page_size=page_size,
    )


@router.get("/options/underlyings")
def options_underlyings() -> list[str]:
    return OPTION_UNDERLYINGS


@router.get("/options", response_model=OptionsChainResponse)
def options_chain(
    underlying: str = "AAPL",
    expiration: int | None = None,
    option_type: str = "",
    min_strike: float | None = None,
    max_strike: float | None = None,
    min_oi: int | None = None,
    min_iv: float | None = None,
    q: str = "",
    sort_by: str = "strike",
    sort_dir: str = "asc",
    sort_order: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
):
    (sym,) = _symbols(underlying, 1)
    try:
        return ms.get_options_chain(
            sym,
            expiration=expiration,
            option_type=option_type,
            min_strike=min_strike,
            max_strike=max_strike,
            min_oi=min_oi,
            min_iv=min_iv,
            q=q,
            sort_by=sort_by,
            sort_dir=sort_order or sort_dir,
            page=page,
            page_size=page_size,
        )
    except ms.UpstreamError:
        raise HTTPException(502, f"Options chain unavailable for {sym}") from None


@router.get("/instrument/{symbol}", response_model=MarketInstrument)
def instrument_detail(symbol: str):
    (sym,) = _symbols(symbol, 1)
    return ms.get_instrument_detail(sym)
