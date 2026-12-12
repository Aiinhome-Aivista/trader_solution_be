"""Economic calendar service: caching, DB deduplication, timezone conversion, filtering, pagination."""
import logging
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.events import EconomicEvent
from app.schemas.events import EconomicEventItem, PaginatedEconomicEventsResponse
from app.services.economic_provider import EconomicCalendarProvider, EconomicProviderError, collapse_all_day, country_to_region
from app.services.event_sync import flush_sync_logs, freshness
from app.services.events_cache import cache_get, cache_set

log = logging.getLogger(__name__)

provider = EconomicCalendarProvider()
_cache_get = cache_get
_cache_set = cache_set


def resolve_tz(tz_name: str | None) -> tuple[ZoneInfo, str]:
    if tz_name:
        try:
            return ZoneInfo(tz_name.strip()), tz_name.strip()
        except ZoneInfoNotFoundError:
            pass
    return ZoneInfo("UTC"), "UTC"


def persist_events(db: Session | None, events: list[dict]) -> int:
    """Upsert by (source, provider_event_id). Existing rows are updated (actual/forecast/impact/time change over an
    event's life); rows are never deleted, so history survives provider outages and empty responses."""
    if db is None or not events:
        return 0
    changed = 0
    try:
        existing = {
            (r.source, r.provider_event_id): r
            for r in db.execute(
                select(EconomicEvent).where(EconomicEvent.provider_event_id.in_([e["providerEventId"] for e in events]))
            ).scalars()
        }
        for ev in events:
            vals = dict(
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
                all_day=bool(ev.get("allDay")),
                source_url=(ev.get("sourceUrl") or "")[:512] or None,
                original_timezone=ev.get("originalTimezone") or "UTC",
                event_date=datetime.fromtimestamp(ev["timestamp"], tz=UTC).replace(tzinfo=None),
                fetched_at=datetime.fromtimestamp(ev["fetchedAt"], tz=UTC).replace(tzinfo=None),
            )
            row = existing.get((ev["source"][:64], ev["providerEventId"]))
            if row is None:
                db.add(EconomicEvent(provider_event_id=ev["providerEventId"], source=ev["source"][:64], **vals))
                changed += 1
            else:
                diff = any(getattr(row, k) != v for k, v in vals.items() if k != "fetched_at")
                for k, v in vals.items():
                    setattr(row, k, v)
                changed += int(diff)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        log.warning("economic upsert failed")
        return 0
    return changed


def _row_to_event(r: EconomicEvent) -> dict:
    ts = int(r.event_date.replace(tzinfo=UTC).timestamp())
    return {
        "providerEventId": r.provider_event_id, "eventName": r.event_name, "country": r.country,
        "region": country_to_region(r.country), "currency": r.currency, "category": r.category, "impact": r.impact or None,
        "originalTimezone": r.original_timezone, "allDay": bool(r.all_day), "timestamp": ts, "previousValue": r.previous_value,
        "forecastValue": r.forecast_value, "actualValue": r.actual_value, "unit": r.unit, "description": r.description,
        "sourceUrl": r.source_url, "source": r.source, "fetchedAt": int(r.fetched_at.replace(tzinfo=UTC).timestamp()),
    }


def stored_events(db: Session | None, from_date: str, to_date: str) -> list[dict]:
    """Events saved by earlier syncs (covers dates the provider no longer serves, e.g. released events with actuals)."""
    if db is None:
        return []
    try:
        lo = datetime.fromisoformat(from_date)
        hi = datetime.fromisoformat(to_date) + timedelta(days=1)
        rows = db.execute(select(EconomicEvent).where(EconomicEvent.event_date >= lo, EconomicEvent.event_date < hi)).scalars().all()
    except (SQLAlchemyError, ValueError):
        if db is not None:
            db.rollback()
        return []
    return [_row_to_event(r) for r in rows]


def _event_key(ev: dict) -> str:
    return f"{ev['country'].lower()}:{ev['eventName'].lower()}:{ev['timestamp']}"


def merge_events(fresh: list[dict], stored: list[dict]) -> list[dict]:
    """Fresh provider rows win; stored rows only fill in events the provider no longer returns. Deterministic dedupe key."""
    seen = {_event_key(e) for e in fresh}
    return collapse_all_day(fresh + [e for e in stored if _event_key(e) not in seen])


def get_economic_events(
    db: Session | None = None,
    *,
    q: str = "",
    country: str = "",
    currency: str = "",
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
    fell_back = False
    if cached:
        fresh_events = cached["events"]
        used_source = cached["source"]
        configured = cached["configured"]
    else:
        try:
            fresh_events, used_source, configured = provider.fetch_events(fetch_from, fetch_to)
        except EconomicProviderError as e:
            log.warning("economic provider failed: %s", e)
            fresh_events, used_source, configured, fell_back = [], "Stored data", True, True
        if fresh_events:
            _cache_set(
                cache_key,
                {"events": fresh_events, "source": used_source, "configured": configured},
                ttl=get_settings().ttl_economic_calendar_seconds,
            )
            n = persist_events(db, fresh_events)
            flush_sync_logs(db, {s.strip(): n for s in used_source.split(",")})
        else:
            flush_sync_logs(db)
    stored = stored_events(db, fetch_from, fetch_to)
    raw_events = merge_events(fresh_events, stored)
    if not fresh_events and stored and not fell_back:
        used_source = ", ".join(sorted({e["source"] for e in stored}))
    if not raw_events and fell_back:
        raise EconomicProviderError("no stored data and the provider is unavailable")

    tz_obj, tz_label = resolve_tz(tz)
    converted: list[EconomicEventItem] = []
    for ev in raw_events:
        utc_dt = datetime.fromtimestamp(ev["timestamp"], tz=UTC)
        all_day = bool(ev.get("allDay"))
        local_dt = utc_dt if all_day else utc_dt.astimezone(tz_obj)  # date-only events never shift across days
        ev_date = local_dt.strftime("%Y-%m-%d")
        ev_time = "" if all_day else local_dt.strftime("%H:%M")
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
                allDay=all_day,
                previousValue=ev.get("previousValue"),
                forecastValue=ev.get("forecastValue"),
                actualValue=ev.get("actualValue"),
                unit=ev.get("unit"),
                description=ev.get("description"),
                sourceUrl=ev.get("sourceUrl"),
                source=ev["source"],
                fetchedAt=ev["fetchedAt"],
            )
        )

    countries = sorted({e.country for e in converted if e.country})
    regions = sorted({e.region for e in converted if e.region})
    currencies = sorted({e.currency for e in converted if e.currency})
    categories = sorted({e.category for e in converted if e.category})
    impacts = [lvl for lvl in ("High", "Medium", "Low") if any(e.impact == lvl for e in converted)]

    needle = q.strip().lower()
    filtered: list[EconomicEventItem] = []
    for e in converted:
        if e.eventDate < f_date or e.eventDate > t_date:
            continue
        if needle and needle not in e.eventName.lower() and needle not in e.country.lower() and needle not in e.category.lower():
            continue
        if country and e.country.lower() != country.lower():
            continue
        if currency and (e.currency or "").lower() != currency.lower():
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
    srcs = sorted({e["source"] for e in raw_events})

    return PaginatedEconomicEventsResponse(
        items=paged,
        total=total,
        page=page,
        pageSize=page_size,
        countries=countries,
        regions=regions,
        currencies=currencies,
        categories=categories,
        impacts=impacts,
        providerConfigured=configured or bool(stored),
        dataKind="delayed",
        source=used_source,
        asOf=as_of,
        **freshness(srcs, as_of, fell_back=fell_back),
    )
