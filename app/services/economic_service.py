"""Economic calendar service: caching, DB deduplication, timezone conversion, filtering, pagination."""
import json
import threading
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import redis
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.events import EconomicEvent
from app.schemas.events import EconomicEventItem, PaginatedEconomicEventsResponse
from app.services.economic_provider import EconomicCalendarProvider

provider = EconomicCalendarProvider()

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
        if hit and now - hit[0] < 300:
            return hit[1]
    return None


def _cache_set(key: str, val, ttl: int = 300) -> None:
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
        if len(_mem_cache) > 200:
            _mem_cache.clear()
        _mem_cache[key] = (time.time(), val)


def resolve_tz(tz_name: str | None) -> tuple[ZoneInfo, str]:
    if tz_name:
        try:
            return ZoneInfo(tz_name.strip()), tz_name.strip()
        except ZoneInfoNotFoundError:
            pass
    return ZoneInfo("UTC"), "UTC"


def persist_events(db: Session | None, events: list[dict]) -> int:
    if db is None or not events:
        return 0
    inserted = 0
    try:
        for ev in events:
            exists = db.execute(
                select(EconomicEvent.id).where(
                    EconomicEvent.source == ev["source"],
                    EconomicEvent.provider_event_id == ev["providerEventId"],
                )
            ).scalar_one_or_none()
            if exists is not None:
                continue
            row = EconomicEvent(
                provider_event_id=ev["providerEventId"],
                event_name=ev["eventName"][:255],
                country=ev["country"][:64],
                currency=(ev.get("currency") or "")[:16] or None,
                category=ev["category"][:64],
                impact=(ev.get("impact") or "")[:16] or None,
                previous_value=(ev.get("previousValue") or "")[:64] or None,
                forecast_value=(ev.get("forecastValue") or "")[:64] or None,
                actual_value=(ev.get("actualValue") or "")[:64] or None,
                unit=(ev.get("unit") or "")[:32] or None,
                description=ev.get("description"),
                original_timezone=ev.get("originalTimezone") or "UTC",
                event_date=datetime.fromtimestamp(ev["timestamp"], tz=UTC).replace(tzinfo=None),
                source=ev["source"][:64],
                fetched_at=datetime.fromtimestamp(ev["fetchedAt"], tz=UTC).replace(tzinfo=None),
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


def get_economic_events(
    db: Session | None = None,
    *,
    country: str = "",
    region: str = "",
    category: str = "",
    impact: str = "",
    from_date: str | None = None,
    to_date: str | None = None,
    tz: str = "UTC",
    page: int = 1,
    page_size: int = 25,
    refresh: bool = False,
) -> PaginatedEconomicEventsResponse:
    today = datetime.now(UTC).date()
    f_date = from_date or today.isoformat()
    t_date = to_date or (today + timedelta(days=14)).isoformat()
    # Expand provider fetch window by 1 day on each side so timezone shifts never clip boundary events
    try:
        fetch_from = (datetime.fromisoformat(f_date).date() - timedelta(days=1)).isoformat()
        fetch_to = (datetime.fromisoformat(t_date).date() + timedelta(days=1)).isoformat()
    except ValueError:
        fetch_from, fetch_to = f_date, t_date

    cache_key = f"econ:{fetch_from}:{fetch_to}"
    cached = None if refresh else _cache_get(cache_key)
    if cached:
        raw_events = cached["events"]
        used_source = cached["source"]
        configured = cached["configured"]
    else:
        raw_events, used_source, configured = provider.fetch_events(fetch_from, fetch_to)
        if raw_events:
            _cache_set(cache_key, {"events": raw_events, "source": used_source, "configured": configured}, ttl=300)
            persist_events(db, raw_events)

    tz_obj, tz_label = resolve_tz(tz)
    converted: list[EconomicEventItem] = []
    for ev in raw_events:
        local_dt = datetime.fromtimestamp(ev["timestamp"], tz=UTC).astimezone(tz_obj)
        ev_date = local_dt.strftime("%Y-%m-%d")
        ev_time = local_dt.strftime("%H:%M")
        converted.append(
            EconomicEventItem(
                providerEventId=ev["providerEventId"],
                eventName=ev["eventName"],
                country=ev["country"],
                region=ev["region"],
                currency=ev.get("currency"),
                category=ev["category"],
                impact=ev.get("impact"),
                eventDate=ev_date,
                eventTime=ev_time,
                timezone=tz_label,
                originalTimezone=ev.get("originalTimezone") or "UTC",
                timestamp=ev["timestamp"],
                previousValue=ev.get("previousValue"),
                forecastValue=ev.get("forecastValue"),
                actualValue=ev.get("actualValue"),
                unit=ev.get("unit"),
                description=ev.get("description"),
                source=ev["source"],
                fetchedAt=ev["fetchedAt"],
            )
        )

    countries = sorted({e.country for e in converted if e.country})
    regions = sorted({e.region for e in converted if e.region})
    categories = sorted({e.category for e in converted if e.category})
    impacts = [lvl for lvl in ("High", "Medium", "Low") if any(e.impact == lvl for e in converted)]

    filtered: list[EconomicEventItem] = []
    for e in converted:
        if e.eventDate < f_date or e.eventDate > t_date:
            continue
        if country and e.country.lower() != country.lower():
            continue
        if region and e.region.lower() != region.lower():
            continue
        if category and e.category.lower() != category.lower():
            continue
        if impact and (e.impact or "").lower() != impact.lower():
            continue
        filtered.append(e)

    filtered.sort(key=lambda e: (e.timestamp, e.country, e.eventName))
    total = len(filtered)
    start = max(0, (page - 1) * page_size)
    paged = filtered[start : start + page_size]
    as_of = max((e.fetchedAt for e in converted), default=int(time.time()))

    return PaginatedEconomicEventsResponse(
        items=paged,
        total=total,
        page=page,
        pageSize=page_size,
        countries=countries,
        regions=regions,
        categories=categories,
        impacts=impacts,
        providerConfigured=configured,
        dataKind="delayed",
        source=used_source,
        asOf=as_of,
    )
