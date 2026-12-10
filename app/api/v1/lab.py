import re

from fastapi import APIRouter, Depends, HTTPException, Query

from app.core.ratelimit import rate_limit
from app.services import lab_service as lab

router = APIRouter(prefix="/lab", tags=["strategy-lab"], dependencies=[Depends(rate_limit("lab", 20, 60))])

_SYM = re.compile(r"^[A-Za-z0-9.\-^=]{1,15}$")


def _symbol(raw: str) -> str:
    if not _SYM.match(raw):
        raise HTTPException(422, "Invalid symbol")
    return raw.upper()


def _guard(fn, *a):
    try:
        return fn(*a)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    except lab.NotEnoughHistory as e:
        raise HTTPException(422, f"Not enough price history for a backtest: {e}") from None
    except lab.UpstreamError:
        raise HTTPException(502, "Market data provider unavailable") from None


@router.get("/catalog")
def catalog():
    """Strategies, exit rules and cost profiles with their plain-language rules."""
    return lab.catalog()


@router.get("/backtest")
def backtest(
    symbol: str,
    strategy: str,
    exit: str = "trail3",
    cost: str | None = Query(None, description="india_delivery | us_retail | custom (default follows the market)"),
    cost_bps: float | None = Query(None, ge=0, le=500),
    capital: float = Query(10_000, gt=0, le=1e9),
):
    """Backtest one strategy on up to 10 years of daily bars. Historical simulation only: not a prediction or advice."""
    return _guard(lab.backtest, _symbol(symbol), strategy, exit, cost, cost_bps, capital)


@router.get("/leaderboard")
def leaderboard(symbol: str, cost: str | None = None, cost_bps: float | None = Query(None, ge=0, le=500)):
    """Every strategy x exit rule on one stock, with in-sample and out-of-sample results."""
    return _guard(lab.leaderboard, _symbol(symbol), cost, cost_bps)
