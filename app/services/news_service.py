"""News service: caching, DB deduplication/persistence, filtering, sorting, pagination."""
import json
import threading
import time
from datetime import UTC, datetime

import redis
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.news import FinancialNews
from app.schemas.news import CompanyNewsResponse, NewsArticle, PaginatedNewsResponse
from app.services import market_service as ms
from app.services.news_provider import FinancialNewsProvider

provider = FinancialNewsProvider()

_lock = threading.Lock()
_mem_cache: dict[str, tuple[float, object]] = {}
_redis_client: redis.Redis | None = None
_redis_down_until = 0.0


def _get_redis() -> redis.Redis | None:
    global _redis_client, _redis_down_until
    if time.monotonic() < _redis_down_until:
        return None
    if _redis_client is None:
        _redis_client = redis.Redis.from_url(get_settings().redis_url, socket_connect_timeout=0.3, socket_timeout=0.3)
    return _redis_client


def _cache_get(key: str):
    rc = _get_redis()
    if rc is not None:
        try:
            raw = rc.get(key)
            if raw:
                return json.loads(raw)
        except redis.RedisError:
            global _redis_down_until
            _redis_down_until = time.monotonic() + 30
    now = time.time()
    with _lock:
        hit = _mem_cache.get(key)
        if hit and now - hit[0] < 180:
            return hit[1]
    return None


def _cache_set(key: str, val, ttl: int = 180) -> None:
    if not val:
        return
    rc = _get_redis()
    if rc is not None:
        try:
            rc.setex(key, ttl, json.dumps(val))
        except redis.RedisError:
            global _redis_down_until
            _redis_down_until = time.monotonic() + 30
    with _lock:
        if len(_mem_cache) > 300:
            _mem_cache.clear()
        _mem_cache[key] = (time.time(), val)


def _parse_date_start(raw: str | None) -> int | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw).replace(tzinfo=UTC)
        return int(dt.timestamp())
    except ValueError:
        return None


def _parse_date_end(raw: str | None) -> int | None:
    ts = _parse_date_start(raw)
    return ts + 86399 if ts is not None and len(raw or "") <= 10 else ts


def persist_articles(db: Session | None, articles: list[dict]) -> int:
    """Persist articles to financial_news, skipping duplicates by (source, provider_article_id)."""
    if db is None or not articles:
        return 0
    inserted = 0
    try:
        for a in articles:
            exists = db.execute(
                select(FinancialNews.id).where(
                    FinancialNews.source == a["source"],
                    FinancialNews.provider_article_id == a["providerArticleId"],
                )
            ).scalar_one_or_none()
            if exists is not None:
                continue
            row = FinancialNews(
                provider_article_id=a["providerArticleId"],
                headline=a["headline"][:500],
                summary=a.get("summary"),
                content_url=a["contentUrl"][:768],
                image_url=(a.get("imageUrl") or "")[:768] or None,
                publisher=a["publisher"][:120],
                category=a["category"][:64],
                related_symbols=a.get("relatedSymbols") or [],
                published_at=datetime.fromtimestamp(a["publishedAt"], tz=UTC).replace(tzinfo=None),
                source=a["source"][:64],
                fetched_at=datetime.fromtimestamp(a["fetchedAt"], tz=UTC).replace(tzinfo=None),
            )
            db.add(row)
            try:
                db.commit()
                inserted += 1
            except IntegrityError:
                db.rollback()
    except SQLAlchemyError:
        db.rollback()
    return inserted


def _filter_sort_paginate(
    articles: list[dict],
    *,
    q: str = "",
    symbol: str = "",
    source: str = "",
    publisher: str = "",
    from_date: str | None = None,
    to_date: str | None = None,
    sort_by: str = "latest",
    page: int = 1,
    page_size: int = 15,
) -> tuple[list[NewsArticle], int, list[str], list[str]]:
    publishers = sorted({a["publisher"] for a in articles if a.get("publisher")})
    sources = sorted({a["source"] for a in articles if a.get("source")})

    needle = q.strip().lower()
    sym = symbol.strip().upper()
    src = source.strip().lower()
    pub = publisher.strip().lower()
    from_ts = _parse_date_start(from_date)
    to_ts = _parse_date_end(to_date)

    filtered: list[dict] = []
    for a in articles:
        if needle and needle not in a["headline"].lower() and needle not in (a.get("summary") or "").lower():
            continue
        if sym and sym not in [s.upper() for s in (a.get("relatedSymbols") or [])]:
            continue
        if src and a["source"].lower() != src:
            continue
        if pub and a["publisher"].lower() != pub:
            continue
        if from_ts is not None and a["publishedAt"] < from_ts:
            continue
        if to_ts is not None and a["publishedAt"] > to_ts:
            continue
        filtered.append(a)

    if sort_by == "relevance" and needle:
        filtered.sort(
            key=lambda a: (
                1 if needle in a["headline"].lower() else 0,
                a["publishedAt"],
            ),
            reverse=True,
        )
    else:
        filtered.sort(key=lambda a: a["publishedAt"], reverse=True)

    total = len(filtered)
    start = max(0, (page - 1) * page_size)
    paged = [NewsArticle(**a) for a in filtered[start : start + page_size]]
    return paged, total, publishers, sources


def get_market_news(
    db: Session | None = None,
    *,
    category: str = "All News",
    q: str = "",
    symbol: str = "",
    source: str = "",
    publisher: str = "",
    from_date: str | None = None,
    to_date: str | None = None,
    sort_by: str = "latest",
    page: int = 1,
    page_size: int = 15,
    refresh: bool = False,
) -> PaginatedNewsResponse:
    cache_key = f"news:mkt:{category.lower()}:{q.strip().lower()}"
    cached = None if refresh else _cache_get(cache_key)
    if cached:
        articles, used_source = cached["articles"], cached["source"]
    else:
        articles, used_source = provider.fetch_market_news(category=category, q=q, limit=40)
        if articles:
            _cache_set(cache_key, {"articles": articles, "source": used_source}, ttl=180)
            persist_articles(db, articles)

    items, total, publishers, sources = _filter_sort_paginate(
        articles,
        q=q,
        symbol=symbol,
        source=source,
        publisher=publisher,
        from_date=from_date,
        to_date=to_date,
        sort_by=sort_by,
        page=page,
        page_size=page_size,
    )
    as_of = max((a["fetchedAt"] for a in articles), default=int(time.time()))
    return PaginatedNewsResponse(
        items=items,
        total=total,
        page=page,
        pageSize=page_size,
        publishers=publishers,
        sources=sources,
        dataKind="delayed",
        source=used_source,
        asOf=as_of,
    )


def get_company_news(
    db: Session | None,
    symbol: str,
    *,
    from_date: str | None = None,
    to_date: str | None = None,
    category: str = "",
    page: int = 1,
    page_size: int = 15,
    refresh: bool = False,
) -> CompanyNewsResponse:
    sym = symbol.strip().upper()
    cache_key = f"news:co:{sym}:{from_date or ''}:{to_date or ''}"
    cached = None if refresh else _cache_get(cache_key)
    if cached:
        articles, used_source = cached["articles"], cached["source"]
    else:
        articles, used_source = provider.fetch_company_news(sym, from_date=from_date, to_date=to_date, limit=40)
        if articles:
            _cache_set(cache_key, {"articles": articles, "source": used_source}, ttl=180)
            persist_articles(db, articles)

    try:
        detail = ms.get_instrument_detail(sym)
        company_name = detail.name
        exchange = detail.exchange
    except Exception:
        company_name = sym
        exchange = None

    filtered = articles
    if category and category != "All News":
        filtered = [a for a in articles if a["category"].lower() == category.lower()]

    items, total, _, _ = _filter_sort_paginate(
        filtered,
        from_date=from_date,
        to_date=to_date,
        page=page,
        page_size=page_size,
    )
    as_of = max((a["fetchedAt"] for a in articles), default=int(time.time()))
    return CompanyNewsResponse(
        symbol=sym,
        companyName=company_name,
        exchange=exchange,
        items=items,
        total=total,
        page=page,
        pageSize=page_size,
        dataKind="delayed",
        source=used_source,
        asOf=as_of,
    )
