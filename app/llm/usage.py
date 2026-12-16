"""Per-user token accounting. Every LLM call is recorded; a daily budget stops runaway cost."""
import logging
from datetime import timedelta

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import utcnow
from app.llm.types import LLMResult
from app.models.ai import LlmUsage

log = logging.getLogger("app.llm")


def tokens_used_today(db: Session, user_id: int | None) -> int:
    if user_id is None:
        return 0
    start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    q = select(func.coalesce(func.sum(LlmUsage.prompt_tokens + LlmUsage.completion_tokens), 0)).where(
        LlmUsage.user_id == user_id, LlmUsage.created_at >= start, LlmUsage.created_at < start + timedelta(days=1))
    return int(db.scalar(q) or 0)


def check_budget(db: Session, user_id: int | None) -> None:
    if user_id is None:
        return
    budget = get_settings().llm_daily_token_budget
    if budget and tokens_used_today(db, user_id) >= budget:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Daily AI usage limit reached. It resets at 00:00 UTC.")


def record(db: Session, user_id: int | None, purpose: str, result: LLMResult) -> None:
    try:
        db.add(LlmUsage(user_id=user_id, provider=result.provider[:20], model=result.model[:100], purpose=purpose[:40],
                        prompt_tokens=result.prompt_tokens, completion_tokens=result.completion_tokens))
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        log.warning("llm usage record failed", exc_info=True)
