"""IPO Calendar and Corporate Actions service: caching, DB deduplication, filtering, sorting, pagination."""

import time
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.events import CorporateAction, IpoEvent
from app.schemas.events import (
    CorporateActionItem,
    IpoEventItem,
    PaginatedCorporateActionsResponse,
    PaginatedIposResponse,
)
from app.services.events_cache import cache_get, cache_set
from app.services.ipo_corporate_provider import CorporateActionsProvider, IpoCalendarProvider

ipo_provider = IpoCalendarProvider()
corp_provider = CorporateActionsProvider()
_cache_get = cache_get
_cache_set = cache_set


def _opt_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def persist_ipos(db: Session | None, rows: list[dict]) -> int:
    if db is None or not rows:
        return 0
    inserted = 0
    try:
        for r in rows:
            exp_d = _opt_date(r.get("expectedDate"))
            exists = db.execute(
                select(IpoEvent.id).where(
                    IpoEvent.source == r["source"],
                    IpoEvent.company_name == r["companyName"][:255],
                    IpoEvent.expected_date == exp_d,
                )
            ).scalar_one_or_none()
            if exists is not None:
                continue
            row = IpoEvent(
                company_name=r["companyName"][:255],
                description=r.get("description"),
                symbol=(r.get("symbol") or "")[:32] or None,
                exchange=(r.get("exchange") or "")[:64] or None,
                country=(r.get("country") or "")[:64] or None,
                industry=(r.get("industry") or "")[:64] or None,
                expected_date=exp_d,
                price_range=(r.get("priceRange") or "")[:64] or None,
                final_price=r.get("finalPrice"),
                shares_offered=r.get("sharesOffered"),
                deal_size=r.get("dealSize"),
                status=(r.get("status") or "")[:32] or None,
                source=r["source"][:64],
                fetched_at=datetime.fromtimestamp(r["fetchedAt"], tz=UTC).replace(tzinfo=None),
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


def persist_corporate_actions(db: Session | None, rows: list[dict]) -> int:
    if db is None or not rows:
        return 0
    inserted = 0
    try:
        for r in rows:
            eff_d = _opt_date(r.get("effectiveDate"))
            exists = db.execute(
                select(CorporateAction.id).where(
                    CorporateAction.source == r["source"],
                    CorporateAction.symbol == r["symbol"],
                    CorporateAction.action_type == r["actionType"],
                    CorporateAction.effective_date == eff_d,
                )
            ).scalar_one_or_none()
            if exists is not None:
                continue
            row = CorporateAction(
                instrument_id=r["symbol"],
                symbol=r["symbol"][:32],
                company_name=r["companyName"][:255],
                action_type=r["actionType"][:64],
                announcement_date=_opt_date(r.get("announcementDate")),
                effective_date=eff_d,
                description=r.get("description"),
                status=(r.get("status") or "")[:32] or None,
                source=r["source"][:64],
                fetched_at=datetime.fromtimestamp(r["fetchedAt"], tz=UTC).replace(tzinfo=None),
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


def get_ipo_events(
    db: Session | None = None,
    *,
    q: str = "",
    country: str = "",
    exchange: str = "",
    status: str = "",
    industry: str = "",
    from_date: str | None = None,
    to_date: str | None = None,
    page: int = 1,
    page_size: int = 25,
    refresh: bool = False,
) -> PaginatedIposResponse:
    today = datetime.now(UTC).date()
    f_date = from_date or (today - timedelta(days=30)).isoformat()
    t_date = to_date or (today + timedelta(days=60)).isoformat()

    cache_key = f"ipos:{f_date}:{t_date}"
    cached = None if refresh else _cache_get(cache_key)
    if cached:
        raw_rows, used_source, configured = cached["rows"], cached["source"], cached["configured"]
    else:
        raw_rows, used_source, configured = ipo_provider.fetch_ipos(f_date, t_date)
        if raw_rows:
            _cache_set(
                cache_key,
                {"rows": raw_rows, "source": used_source, "configured": configured},
                ttl=get_settings().ttl_ipos_seconds,
            )
            persist_ipos(db, raw_rows)

    all_items = [IpoEventItem(**r) for r in raw_rows]
    countries = sorted({x.country for x in all_items if x.country})
    exchanges = sorted({x.exchange for x in all_items if x.exchange})
    statuses = sorted({x.status for x in all_items if x.status})
    industries = sorted({x.industry for x in all_items if x.industry})

    needle = q.strip().lower()
    filtered: list[IpoEventItem] = []
    for x in all_items:
        if needle and needle not in x.companyName.lower() and needle not in (x.symbol or "").lower():
            continue
        if country and (x.country or "").lower() != country.lower():
            continue
        if exchange and (x.exchange or "").lower() != exchange.lower():
            continue
        if status and (x.status or "").lower() != status.lower():
            continue
        if industry and (x.industry or "").lower() != industry.lower():
            continue
        if from_date and (not x.expectedDate or x.expectedDate < from_date):
            continue
        if to_date and (not x.expectedDate or x.expectedDate > to_date):
            continue
        filtered.append(x)

    filtered.sort(key=lambda x: (x.expectedDate or "", x.companyName))
    total = len(filtered)
    start = max(0, (page - 1) * page_size)
    paged = filtered[start : start + page_size]
    as_of = max((x.fetchedAt for x in all_items), default=int(time.time()))

    return PaginatedIposResponse(
        items=paged,
        total=total,
        page=page,
        pageSize=page_size,
        countries=countries,
        exchanges=exchanges,
        statuses=statuses,
        industries=industries,
        providerConfigured=configured,
        dataKind="delayed",
        source=used_source,
        asOf=as_of,
    )


def get_corporate_actions(
    db: Session | None = None,
    *,
    symbol: str = "",
    q: str = "",
    action_type: str = "",
    country: str = "",
    exchange: str = "",
    bucket: str = "all",
    from_date: str | None = None,
    to_date: str | None = None,
    sort_by: str = "effectiveDate",
    sort_dir: str = "desc",
    page: int = 1,
    page_size: int = 25,
    refresh: bool = False,
) -> PaginatedCorporateActionsResponse:
    today = datetime.now(UTC).date()
    today_iso = today.isoformat()
    recent_cutoff = (today - timedelta(days=90)).isoformat()
    f_date = from_date or (today - timedelta(days=730)).isoformat()
    t_date = to_date or (today + timedelta(days=90)).isoformat()

    cache_key = f"corp:{f_date}:{t_date}:{symbol.strip().upper()}"
    cached = None if refresh else _cache_get(cache_key)
    if cached:
        raw_rows, used_source = cached["rows"], cached["source"]
    else:
        raw_rows, used_source = corp_provider.fetch_actions(f_date, t_date, symbol=symbol)
        if raw_rows:
            _cache_set(cache_key, {"rows": raw_rows, "source": used_source}, ttl=get_settings().ttl_corporate_actions_seconds)
            persist_corporate_actions(db, raw_rows)

    all_items: list[CorporateActionItem] = []
    for r in raw_rows:
        eff = r.get("effectiveDate") or ""
        b = "upcoming" if eff > today_iso else ("latest" if eff >= recent_cutoff else "historical")
        all_items.append(CorporateActionItem(**r, bucket=b))

    action_types = sorted({x.actionType for x in all_items if x.actionType})
    countries = sorted({x.country for x in all_items if x.country})
    exchanges = sorted({x.exchange for x in all_items if x.exchange})

    needle = q.strip().lower()
    sym_filter = symbol.strip().upper()
    filtered: list[CorporateActionItem] = []
    for x in all_items:
        if sym_filter and x.symbol != sym_filter:
            continue
        if (
            needle
            and needle not in x.symbol.lower()
            and needle not in x.companyName.lower()
            and needle not in (x.description or "").lower()
        ):
            continue
        if action_type and x.actionType.lower() != action_type.lower():
            continue
        if country and (x.country or "").lower() != country.lower():
            continue
        if exchange and (x.exchange or "").lower() != exchange.lower():
            continue
        if bucket != "all" and x.bucket != bucket:
            continue
        if from_date and (not x.effectiveDate or x.effectiveDate < from_date):
            continue
        if to_date and (not x.effectiveDate or x.effectiveDate > to_date):
            continue
        filtered.append(x)

    reverse = sort_dir.lower() == "desc"
    non_null = [x for x in filtered if getattr(x, sort_by, None) is not None]
    nulls = [x for x in filtered if getattr(x, sort_by, None) is None]
    non_null.sort(
        key=lambda x: getattr(x, sort_by).lower() if isinstance(getattr(x, sort_by), str) else getattr(x, sort_by),
        reverse=reverse,
    )
    ordered = non_null + nulls

    total = len(ordered)
    start = max(0, (page - 1) * page_size)
    paged = ordered[start : start + page_size]
    as_of = max((x.fetchedAt for x in all_items), default=int(time.time()))

    return PaginatedCorporateActionsResponse(
        items=paged,
        total=total,
        page=page,
        pageSize=page_size,
        actionTypes=action_types,
        countries=countries,
        exchanges=exchanges,
        dataKind="delayed",
        source=used_source,
        asOf=as_of,
    )
