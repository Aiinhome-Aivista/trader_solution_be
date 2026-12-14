"""Dashboard Market Pulse and the Market Intelligence page: grounded in live quotes, existing news and the economic calendar."""
import time

from sqlalchemy.orm import Session

from app.llm.prompts import build
from app.models import User
from app.schemas.ai_insights import Envelope, IntelligenceBriefing, MarketPulse, PulseRequest
from app.services import market_service as ms
from app.services import news_service
from app.services.ai import runtime
from app.services.ai.common import age_warning, clean_text, iso, prune, valid_symbol
from app.services.ai.news import _article_data, upcoming_events

INDICES = {"^GSPC": "S&P 500", "^IXIC": "Nasdaq Composite", "^DJI": "Dow Jones", "^RUT": "Russell 2000", "^VIX": "VIX", "^FTSE": "FTSE 100",
           "^GDAXI": "DAX", "^N225": "Nikkei 225", "^HSI": "Hang Seng", "^NSEI": "Nifty 50", "^BSESN": "Sensex"}
CROSS = {"GC=F": "Gold futures", "CL=F": "WTI crude futures", "^TNX": "US 10Y yield index", "DX-Y.NYB": "US dollar index",
         "BTC-USD": "Bitcoin", "EURUSD=X": "EUR/USD"}

PULSE = build(
    """Write a daily market pulse from data only. overview: 2-3 sentences on global equity direction (use data.indices and breadth).
bullish_themes / bearish_themes: themes supported by index moves, sector moves or headlines in data. strongest_sectors /
weakest_sectors: from data.sectors only (empty if absent; say so in limitations). watchlist_developments: from data.watchlist_quotes
and data.watchlist_headlines only. upcoming_events: from data.upcoming_events with dates. Indices that closed in different time zones
are not simultaneous: do not describe them as one moment. Anything missing or stale goes in limitations. Never explain moves with
reasons that are not in the headlines.""",
    """{"overview": "...", "bullish_themes": ["..."], "bearish_themes": ["..."], "strongest_sectors": ["..."], "weakest_sectors": ["..."],
 "watchlist_developments": ["..."], "upcoming_events": ["..."], "limitations": ["..."], "confidence": "High|Medium|Low"}""",
)

INTEL = build(
    """Write a market intelligence briefing from data only. summary: the main storyline in 2-3 sentences. trend_summary: direction of
indices and volatility (data.indices incl. VIX). sector_intelligence: from data.sectors. cross_asset_observations: relationships
between data.cross_asset moves (gold, oil, yields, dollar, bitcoin, FX) and equities, as observations not causal claims.
key_news_and_events: the most important data.headlines and data.upcoming_events. watchlist_intelligence: from watchlist data.
Gaps go in limitations. Never use facts outside data.""",
    """{"summary": "...", "trend_summary": ["..."], "sector_intelligence": ["..."], "cross_asset_observations": ["..."],
 "key_news_and_events": ["..."], "watchlist_intelligence": ["..."], "limitations": ["..."], "confidence": "High|Medium|Low"}""",
)


def _q(q: dict, label: str | None = None) -> dict:
    return prune({"symbol": q["symbol"], "name": label or q.get("name"), "price": q.get("price"), "change_pct": q.get("changePct"),
                  "currency": q.get("currency"), "quote_time": iso(q.get("asOf"))})


def _quotes(symbols: list[str]) -> list[dict]:
    try:
        return ms.quotes(symbols)
    except ms.UpstreamError:
        return []


def snapshot(db: Session, body: PulseRequest, *, cross: bool, window_s: int) -> tuple[dict, list[str], int | None]:
    warns: list[str] = []
    wl = [valid_symbol(s) for s in body.watchlist][:20]
    idx = _quotes(list(INDICES))
    if not idx:
        warns.append("Index quotes are unavailable, so there is no index overview.")
    latest = max((q.get("asOf") or 0 for q in idx), default=0) or None
    if latest and (w := age_warning(latest, 3 * 86400, "The newest index quote")):
        warns.append(w)
    wlq = _quotes(wl) if wl else []
    res = news_service.get_market_news(db, page_size=40, sort_by="latest")
    heads = [a for a in res.items if a.publishedAt >= time.time() - window_s][:12]
    if not heads:
        warns.append("No recent headlines were available.")
    if (w := age_warning(res.asOf, 3600, "The news feed")):
        warns.append(w)
    events, ev_warn = upcoming_events(db, 7, 8)
    if ev_warn:
        warns.append(ev_warn)
    data: dict = {
        "indices": [_q(q, INDICES.get(q["symbol"])) for q in idx],
        "sectors": [{"sector": clean_text(s.sector, 40), "avg_change_pct": s.changePct} for s in sorted(body.sectors, key=lambda s: -s.changePct)],
        "breadth": prune({"universe": clean_text(body.universe, 60), "advancers": body.advancers, "decliners": body.decliners}),
        "watchlist_quotes": [_q(q) for q in wlq],
        "watchlist_headlines": [_article_data(a) for a in heads if wl and {s.upper() for s in a.relatedSymbols} & set(wl)][:6],
        "headlines": [_article_data(a) for a in heads[:10]],
        "upcoming_events": events,
    }
    if not body.sectors:
        warns.append("Sector data was not supplied, so sector strength is unavailable.")
    if cross:
        data["cross_asset"] = [_q(q, CROSS.get(q["symbol"])) for q in _quotes(list(CROSS))]
        if not data["cross_asset"]:
            warns.append("Cross-asset quotes are unavailable.")
    return data, warns, latest


def pulse(db: Session, user: User, body: PulseRequest) -> Envelope[MarketPulse]:
    data, warns, latest = snapshot(db, body, cross=False, window_s=24 * 3600)
    if not data["indices"] and not data["headlines"]:
        raise_empty()
    return runtime.run(db, user, purpose="market_pulse", system=PULSE, task="Daily market pulse", data=data, schema=MarketPulse,
                       data_ts=iso(latest), sources=["Index and watchlist quotes (delayed)", "News feed", "Economic calendar"], warnings=warns,
                       max_tokens=1500, regenerate=body.regenerate, ttl=300)


def intelligence(db: Session, user: User, body: PulseRequest) -> Envelope[IntelligenceBriefing]:
    data, warns, latest = snapshot(db, body, cross=True, window_s=7 * 86400)
    if not data["indices"] and not data["headlines"]:
        raise_empty()
    return runtime.run(db, user, purpose="market_intel", system=INTEL, task="Market intelligence briefing", data=data,
                       schema=IntelligenceBriefing, data_ts=iso(latest),
                       sources=["Index, watchlist and cross-asset quotes (delayed)", "News feed", "Economic calendar"], warnings=warns,
                       max_tokens=1800, regenerate=body.regenerate, ttl=300)


def raise_empty():
    from fastapi import HTTPException
    raise HTTPException(503, "Market data and news are both unavailable right now, so no briefing can be generated.")
