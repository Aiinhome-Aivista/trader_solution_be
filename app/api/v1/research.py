import re

from fastapi import APIRouter, Depends, HTTPException

from app.core.ratelimit import rate_limit
from app.services import research_service as rs

router = APIRouter(prefix="/research", tags=["research"], dependencies=[Depends(rate_limit("research", 30, 60))])

SYMBOL = re.compile(r"^[A-Za-z0-9.\-]{1,15}$")


def valid_symbol(symbol: str) -> str:
    if not SYMBOL.match(symbol):
        raise HTTPException(422, "Invalid symbol")
    return symbol.upper()


@router.get("/{symbol}")
def note(symbol: str):
    """Rules-based company note: business, results, valuation vs sector peers, strengths/weaknesses and a factor score.

    Descriptive only; not investment advice. Data comes from Yahoo Finance and may be delayed or incomplete.
    """
    sym = valid_symbol(symbol)
    try:
        return rs.get_note(sym)
    except rs.SymbolNotFound:
        raise HTTPException(404, "Company not found") from None
    except rs.FundamentalsError:
        raise HTTPException(502, "Fundamentals provider unavailable") from None
