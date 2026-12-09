import re

from fastapi import APIRouter, Depends, HTTPException, Query

from app.core.ratelimit import rate_limit
from app.services import market_service as ms

router = APIRouter(prefix="/market", tags=["market"], dependencies=[Depends(rate_limit("market", 120, 60))])

_SYM = re.compile(r"^[A-Za-z0-9.\-^=]{1,15}$")


def _symbols(raw: str, max_n: int = 40) -> list[str]:
    syms = [s.strip().upper() for s in raw.split(",") if s.strip()]
    if not syms or len(syms) > max_n or not all(_SYM.match(s) for s in syms):
        raise HTTPException(422, "Invalid symbols")
    return list(dict.fromkeys(syms))


@router.get("/quotes")
def quotes(symbols: str = Query(..., description="Comma-separated Yahoo symbols")):
    return ms.quotes(_symbols(symbols, 120))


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
