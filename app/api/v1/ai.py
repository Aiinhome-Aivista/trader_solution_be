from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import current_user
from app.api.v1.research import valid_symbol
from app.core.config import get_settings
from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.llm import LLMError, LLMUnavailable, get_llm
from app.llm.usage import check_budget, record, tokens_used_today
from app.models import User
from app.schemas.ai import NarrateRequest, NarrateResponse, ScreenRequest, ScreenSpec
from app.services import ai_research_service as narration
from app.services import ai_screen_service as screen
from app.services import research_service as rs

router = APIRouter(prefix="/ai", tags=["ai"], dependencies=[Depends(rate_limit("ai", 30, 60))])


@router.get("/status")
def status(user: User = Depends(current_user), db=Depends(get_db)):
    """Which providers are configured and reachable, and how much of today's budget the user has used. Exposes no secrets."""
    s = get_settings()
    return {
        "providers": [{"name": p.name, "model": p.model, "reachable": p.available()} for p in get_llm().providers],
        "tokens_today": tokens_used_today(db, user.id),
        "daily_budget": s.llm_daily_token_budget,
    }


@router.post("/screen/parse", response_model=ScreenSpec)
def screen_parse(body: ScreenRequest, user: User = Depends(current_user), db=Depends(get_db)):
    """Turn a plain-English question into a validated filter spec. The client runs it on live quotes."""
    check_budget(db, user.id)
    try:
        spec, result = screen.parse(body.question, body.sectors)
    except LLMUnavailable:
        raise HTTPException(503, "No AI model is reachable right now.") from None
    except (LLMError, screen.ScreenParseError):
        raise HTTPException(502, "The AI model could not understand that question.") from None
    record(db, user.id, "screen_parse", result)
    return spec


@router.post("/research/narrate", response_model=NarrateResponse)
def research_narrate(body: NarrateRequest, user: User = Depends(current_user), db=Depends(get_db)):
    """Plain-language summary of a company note. The model only restates the note's facts; unverifiable figures are flagged."""
    sym = valid_symbol(body.symbol)
    check_budget(db, user.id)
    try:
        note = rs.get_note(sym)
    except rs.SymbolNotFound:
        raise HTTPException(404, "Company not found") from None
    except rs.FundamentalsError:
        raise HTTPException(502, "Fundamentals provider unavailable") from None
    try:
        out, result = narration.narrate(note)
    except LLMUnavailable:
        raise HTTPException(503, "No AI model is reachable right now.") from None
    except LLMError:
        raise HTTPException(502, "The AI model could not write the summary.") from None
    if result is not None:  # None = served from cache, no tokens spent
        record(db, user.id, "research_narrate", result)
    return out
