"""Per-user token accounting. Every LLM call is recorded; a daily budget stops runaway cost."""
from datetime import timedelta

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import utcnow
from app.llm.types import LLMResult
from app.models.ai import LlmUsage


def tokens_used_today(db: Session, user_id: int) -> int:
    start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    q = select(func.coalesce(func.sum(LlmUsage.prompt_tokens + LlmUsage.completion_tokens), 0)).where(
        LlmUsage.user_id == user_id, LlmUsage.created_at >= start, LlmUsage.created_at < start + timedelta(days=1))
    return int(db.scalar(q) or 0)


def check_budget(db: Session, user_id: int) -> None:
    budget = get_settings().llm_daily_token_budget
    if budget and tokens_used_today(db, user_id) >= budget:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Daily AI usage limit reached. It resets at 00:00 UTC.")


def record(db: Session, user_id: int | None, purpose: str, result: LLMResult) -> None:
    db.add(LlmUsage(user_id=user_id, provider=result.provider, model=result.model[:100], purpose=purpose[:40],
                    prompt_tokens=result.prompt_tokens, completion_tokens=result.completion_tokens))
    db.commit()
