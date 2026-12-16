"""News & Events intelligence: article sentiment tagging, window/watchlist briefing, event explainer."""
import re
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.llm.prompts import build
from app.models import User
from app.schemas.ai_insights import (
    Envelope,
    EventExplainRequest,
    EventExplanation,
    NewsBriefing,
    NewsBriefingRequest,
    NewsSentiment,
    NewsSentimentRequest,
)
from app.services import economic_service, news_service
from app.services.ai import runtime
from app.services.ai.common import age_warning, clean_text, iso, prune, valid_symbol

_TICKER = re.compile(r"\b[A-Z][A-Z0-9.\-]{0,9}\b")

SENTIMENT = build(
    """For each article in data.articles, classify what the article's CONTENT implies for the companies it concerns: Bullish, Bearish,
Neutral or Mixed. Judge the substance (guidance, earnings, legal outcomes, demand), not just positive/negative words in the headline.
affected_tickers: only symbols listed in the article's relatedSymbols or written in its headline/summary; never invent associations.
primary_ticker is the single most affected of those or null. related_companies are company names mentioned in the text.
affected_sectors and asset_classes only when clearly implied. impact: one sentence on the possible short-term effect, worded as
a possibility, never as a price prediction. confidence reflects how clear the article is (headline-only = Low or Medium).
Return one item per article, keeping its id.""",
    """{"items": [{"id": "...", "sentiment": "Bullish|Bearish|Neutral|Mixed", "primary_ticker": "SYM|null", "affected_tickers": ["SYM"],
 "related_companies": ["..."], "affected_sectors": ["..."], "asset_classes": ["..."], "impact": "...", "confidence": "High|Medium|Low",
 "reasons": ["..."]}], "note": "Sentiment describes the article, not realised market performance."}""",
)

BRIEFING = build(
    """Write a market news briefing from data.articles (already filtered to the requested window) and data.upcoming_events.
global_summary: 2-3 sentences on the overall picture. watchlist_summary: only when data.watchlist is non-empty and
data.watchlist_articles has items; otherwise null and mention the gap in limitations. key_developments: the most important items.
bullish_themes / bearish_themes / sector_developments: only themes supported by at least one article. upcoming_events: from
data.upcoming_events only, with their dates. Cite headlines by meaning, never invent articles. If data.articles is empty, say so.""",
    """{"global_summary": "...", "watchlist_summary": "..."|null, "key_developments": ["..."], "bullish_themes": ["..."],
 "bearish_themes": ["..."], "sector_developments": ["..."], "upcoming_events": ["..."], "limitations": ["..."]}""",
)

EXPLAIN = build(
    """Explain the event in data.event for a retail investor. what_it_is: what this release/action measures or means.
expected_vs_actual: compare forecast and actual ONLY if both are present in data.event (use data.derived.surprise as given);
if the event is upcoming or a value is missing say exactly which value is missing. surprise: whether actual beat/missed/matched
the forecast, or 'not determinable'. market_implications: possible effects on asset classes, worded as possibilities with the
usual conditions ("if inflation is higher than expected, rate-cut hopes may fade"). For corporate actions (split, merger,
spin-off, IPO, dividend) explain the mechanics and typical considerations without predicting prices. caveats: data gaps and
uncertainty. Never invent forecast, actual, previous or any other value.""",
    """{"what_it_is": "...", "expected_vs_actual": "...", "surprise": "...", "market_implications": ["..."], "caveats": ["..."]}""",
)


def _article_data(a) -> dict:
    d = a.model_dump() if hasattr(a, "model_dump") else a
    return prune({"id": d.get("id") or d.get("providerArticleId"), "headline": clean_text(d["headline"], 300),
                  "summary": clean_text(d.get("summary"), 600), "publisher": d.get("publisher"),
                  "published": iso(d.get("publishedAt")), "relatedSymbols": d.get("relatedSymbols")})


def _guard_tickers(out: NewsSentiment, data: dict) -> tuple[NewsSentiment, list[str]]:
    """Business rule: a ticker is accepted only when it is in the article's own symbols or written in its text."""
    arts = {a["id"]: a for a in data["articles"]}
    dropped, kept_items = 0, []
    for it in out.items:
        a = arts.get(it.id)
        if a is None:  # model invented an article id
            dropped += 1
            continue
        allowed = {s.upper() for s in a.get("relatedSymbols", [])} | set(_TICKER.findall(f"{a['headline']} {a.get('summary', '')}"))
        keep = [t for t in it.affected_tickers if t.upper() in allowed]
        dropped += len(it.affected_tickers) - len(keep)
        prim = it.primary_ticker if it.primary_ticker and it.primary_ticker.upper() in allowed else None
        kept_items.append(it.model_copy(update={"affected_tickers": keep, "primary_ticker": prim}))
    warns = []
    if dropped:
        warns.append(f"{dropped} AI-suggested ticker/article association(s) were removed because the article does not support them.")
    return out.model_copy(update={"items": kept_items}), warns


def sentiment(db: Session, user: User, body: NewsSentimentRequest) -> Envelope[NewsSentiment]:
    arts = [_article_data(a) for a in body.articles]
    ts = max((a.publishedAt or 0 for a in body.articles), default=0)
    warns = []
    if sum(1 for a in body.articles if not a.summary) > len(body.articles) / 2:
        warns.append("Most articles have only a headline; classifications are lower confidence.")
    if (w := age_warning(ts, 3 * 86400, "The newest article")):
        warns.append(w)
    return runtime.run(db, user, purpose="news_sentiment", system=SENTIMENT, task="Tag sentiment and impact per article",
                       data={"articles": arts}, schema=NewsSentiment, data_ts=iso(ts), sources=["Articles as shown on the News page"],
                       warnings=warns, max_tokens=2000, regenerate=body.regenerate, post=_guard_tickers)  # type: ignore[arg-type]


WINDOWS = {"today": None, "24h": 24 * 3600, "7d": 7 * 86400}


def _window_start(w: str) -> int:
    now = datetime.now(UTC)
    if w == "today":
        return int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    return int(time.time() - WINDOWS[w])  # type: ignore[operator]


def upcoming_events(db: Session, days: int = 7, limit: int = 12) -> tuple[list[dict], str | None]:
    today = datetime.now(UTC).date()
    try:
        r = economic_service.get_economic_events(db, from_date=today.isoformat(), to_date=(today + timedelta(days=days)).isoformat(),
                                                  page_size=60)
    except Exception:  # noqa: BLE001 - a calendar outage must not block a news briefing
        return [], "The economic calendar is unavailable, so upcoming events are not included."
    rank = {"High": 0, "Medium": 1, "Low": 2}
    items = sorted(r.items, key=lambda e: (rank.get(e.impact or "Low", 2), e.timestamp))[:limit]
    return [prune({"event": e.eventName, "country": e.country, "date": e.eventDate, "time": e.eventTime or None, "impact": e.impact,
                   "previous": e.previousValue, "forecast": e.forecastValue}) for e in items], None


def briefing_data(db: Session, window: str, watchlist: list[str]) -> tuple[dict, list[str], int]:
    wl = [valid_symbol(s) for s in watchlist][:20]
    start = _window_start(window)
    res = news_service.get_market_news(db, page_size=40, sort_by="latest")
    arts = [a for a in res.items if a.publishedAt >= start]
    wl_arts = [a for a in arts if wl and {s.upper() for s in a.relatedSymbols} & set(wl)]
    warns = []
    if not arts:
        warns.append(f"No news articles were found in the selected window ('{window}'); the briefing cannot summarise news.")
    if wl and not wl_arts:
        warns.append("None of the available articles mention your watchlist symbols.")
    if (w := age_warning(res.asOf, 3600, "The news feed")):
        warns.append(w)
    events, ev_warn = upcoming_events(db, limit=8)
    if ev_warn:
        warns.append(ev_warn)
    data = {"window": window, "watchlist": wl, "articles": [_article_data(a) for a in arts[:15]],
            "watchlist_articles": [_article_data(a) for a in wl_arts[:8]], "upcoming_events": events}
    return data, warns, res.asOf


def briefing(db: Session, user: User, body: NewsBriefingRequest) -> Envelope[NewsBriefing]:
    data, warns, asof = briefing_data(db, body.window, body.watchlist)
    return runtime.run(db, user, purpose="news_briefing", system=BRIEFING, task=f"News briefing for window {body.window}", data=data,
                       schema=NewsBriefing, data_ts=iso(asof), sources=["News feed (existing news records)", "Economic calendar"],
                       warnings=warns, max_tokens=1600, regenerate=body.regenerate, ttl=600)


_NUM = re.compile(r"-?\d+(?:\.\d+)?")


def _val(v: str | None) -> float | None:
    m = _NUM.search((v or "").replace(",", ""))
    return float(m.group()) if m else None


def explain_event(db: Session, user: User, body: EventExplainRequest) -> Envelope[EventExplanation]:
    e = body.event
    ev = prune({"kind": e.kind, "name": clean_text(e.name, 200), "country": e.country, "category": e.category, "date": e.date,
                "previous": e.previous, "forecast": e.forecast, "actual": e.actual, "unit": e.unit,
                "description": clean_text(e.description, 800), "symbol": e.symbol})
    derived, warns = {}, []
    if e.kind == "economic":
        a, f = _val(e.actual), _val(e.forecast)
        if a is not None and f is not None:
            derived["surprise"] = f"actual {e.actual} vs forecast {e.forecast}: difference {round(a - f, 4)}" + (f" {e.unit}" if e.unit else "")
        else:
            missing = [n for n, v in (("actual", a), ("forecast", f)) if v is None]
            warns.append(f"The {' and '.join(missing)} value is not available, so the surprise cannot be determined.")
    data = {"event": ev, "derived": derived}
    return runtime.run(db, user, purpose="event_explain", system=EXPLAIN, task="Explain the event", data=data, schema=EventExplanation,
                       data_ts=e.date, sources=["Event record as shown in the calendar"], warnings=warns, max_tokens=1000,
                       regenerate=body.regenerate, ttl=6 * 3600)
