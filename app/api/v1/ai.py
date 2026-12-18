import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select

from app.api.deps import optional_user
from app.api.v1.research import valid_symbol
from app.core.config import get_settings
from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.llm import LLMError, LLMUnavailable, get_llm
from app.llm.usage import check_budget, record, tokens_used_today
from app.models import User
from app.models.ai import LlmUsage
from app.schemas import ai_insights as S
from app.schemas.ai import NarrateRequest, NarrateResponse, ScreenRequest, ScreenSpec
from app.services import ai_research_service as narration
from app.services import ai_screen_service as screen
from app.services import research_service as rs
from app.services.ai import alerts, financial, market, news, options, portfolio, strategy, technical

router = APIRouter(prefix="/ai", tags=["ai"], dependencies=[Depends(rate_limit("ai", get_settings().ai_rate_limit_per_minute, 60))])
log = logging.getLogger("app.ai")


@router.get("/status")
def status(user: User | None = Depends(optional_user), db=Depends(get_db)):
    """Which providers are configured and reachable, and how much of today's budget the user has used. Exposes no secrets."""
    s = get_settings()
    return {
        "providers": [{"name": p.name, "model": p.model, "reachable": p.available()} for p in get_llm().providers],
        "tokens_today": tokens_used_today(db, user.id if user else None),
        "daily_budget": s.llm_daily_token_budget,
    }


@router.post("/screen/parse", response_model=ScreenSpec)
def screen_parse(body: ScreenRequest, user: User | None = Depends(optional_user), db=Depends(get_db)):
    """Turn a plain-English question into a validated filter spec. The client runs it on live quotes."""
    uid = user.id if user else None
    check_budget(db, uid)
    try:
        spec, result = screen.parse(body.question, body.sectors, body.countries)
    except LLMUnavailable:
        raise HTTPException(503, "No AI model is reachable right now.") from None
    except (LLMError, screen.ScreenParseError):
        raise HTTPException(502, "The AI model could not understand that question.") from None
    record(db, uid, "screen_parse", result)
    return spec


@router.post("/research/narrate", response_model=NarrateResponse)
def research_narrate(body: NarrateRequest, user: User | None = Depends(optional_user), db=Depends(get_db)):
    """Plain-language summary of a company note. The model only restates the note's facts; unverifiable figures are flagged."""
    sym = valid_symbol(body.symbol)
    uid = user.id if user else None
    check_budget(db, uid)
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
        record(db, uid, "research_narrate", result)
    return out


@router.get("/usage")
def usage(user: User | None = Depends(optional_user), db=Depends(get_db)):
    """The caller's own AI usage today: totals against the daily budget, split by feature. Never other users' data."""
    from app.core.database import utcnow
    uid = user.id if user else None
    start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    user_filter = LlmUsage.user_id == uid if uid is not None else LlmUsage.user_id.is_(None)
    rows = db.execute(select(LlmUsage.purpose, LlmUsage.provider, LlmUsage.model, func.count(), func.sum(LlmUsage.prompt_tokens),
                             func.sum(LlmUsage.completion_tokens)).where(user_filter, LlmUsage.created_at >= start)
                      .group_by(LlmUsage.purpose, LlmUsage.provider, LlmUsage.model)).all()
    s = get_settings()
    used = tokens_used_today(db, uid)
    return {
        "date": start.strftime("%Y-%m-%d"), "tokens_today": used, "daily_budget": s.llm_daily_token_budget,
        "remaining": max(s.llm_daily_token_budget - used, 0) if s.llm_daily_token_budget else None,
        "by_feature": [{"feature": r[0], "provider": r[1], "model": r[2], "requests": r[3], "prompt_tokens": int(r[4] or 0),
                        "completion_tokens": int(r[5] or 0)} for r in rows],
    }


# ---- AI intelligence layer: every route = auth + rate limit + budget + shared router + schema + number verification ----
_E = S.Envelope


@router.post("/financial/analyze", response_model=_E[S.FinancialAnalysis])
def financial_analyze(body: S.FinancialRequest, user: User | None = Depends(optional_user), db=Depends(get_db)):
    use_composer = bool(get_settings().fin_analyze_composer_enabled)
    log.info(
        "ai fin_analyze route capability=fin_analyze path=%s feature_flag=%s",
        "composer" if use_composer else "legacy",
        use_composer,
    )
    if use_composer:
        return financial.analyze(db, user, body, use_composer=True)
    return financial.analyze(db, user, body)


@router.post("/financial/ask", response_model=_E[S.FinancialAnswer])
def financial_ask(body: S.FinancialAskRequest, user: User | None = Depends(optional_user), db=Depends(get_db)):
    return financial.ask(db, user, body)


@router.post("/news/sentiment", response_model=_E[S.NewsSentiment])
def news_sentiment(body: S.NewsSentimentRequest, user: User | None = Depends(optional_user), db=Depends(get_db)):
    return news.sentiment(db, user, body)


@router.post("/news/briefing", response_model=_E[S.NewsBriefing])
def news_briefing(body: S.NewsBriefingRequest, user: User | None = Depends(optional_user), db=Depends(get_db)):
    return news.briefing(db, user, body)


@router.post("/events/explain", response_model=_E[S.EventExplanation])
def events_explain(body: S.EventExplainRequest, user: User | None = Depends(optional_user), db=Depends(get_db)):
    return news.explain_event(db, user, body)


@router.post("/charts/explain", response_model=_E[S.TechnicalExplanation])
def charts_explain(body: S.TechnicalRequest, user: User | None = Depends(optional_user), db=Depends(get_db)):
    return technical.explain(db, user, body)


@router.post("/strategy/build", response_model=_E[S.StrategyDraft])
def strategy_build(body: S.StrategyBuildRequest, user: User | None = Depends(optional_user), db=Depends(get_db)):
    return strategy.build_strategy(db, user, body)


@router.post("/strategy/critique", response_model=_E[S.BacktestCritique])
def strategy_critique(body: S.CritiqueRequest, user: User | None = Depends(optional_user), db=Depends(get_db)):
    return strategy.critique(db, user, body)


@router.post("/options/insights", response_model=_E[S.OptionsInsights])
def options_insights(body: S.OptionsRequest, user: User | None = Depends(optional_user), db=Depends(get_db)):
    return options.insights(db, user, body)


@router.post("/market/pulse", response_model=_E[S.MarketPulse])
def market_pulse(body: S.PulseRequest, user: User | None = Depends(optional_user), db=Depends(get_db)):
    return market.pulse(db, user, body)


@router.post("/intelligence/briefing", response_model=_E[S.IntelligenceBriefing])
def intelligence_briefing(body: S.PulseRequest, user: User | None = Depends(optional_user), db=Depends(get_db)):
    return market.intelligence(db, user, body)


@router.post("/portfolio/analyze", response_model=_E[S.PortfolioAnalysis])
def portfolio_analyze(body: S.PortfolioRequest, user: User | None = Depends(optional_user), db=Depends(get_db)):
    return portfolio.analyze(db, user, body)


@router.post("/alerts/parse", response_model=_E[S.AlertDraft])
def alerts_parse(body: S.AlertParseRequest, user: User | None = Depends(optional_user), db=Depends(get_db)):
    return alerts.parse(db, user, body)
