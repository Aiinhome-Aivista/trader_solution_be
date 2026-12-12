"""IPO Calendar and Corporate Actions service: caching, DB deduplication, filtering, sorting, pagination."""

import logging
import time
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.events import CorporateAction, IpoEvent
from app.providers.events.ipo.ipos_markets import ipo_status
from app.schemas.events import (
    CorporateActionItem,
    IpoEventItem,
    PaginatedCorporateActionsResponse,
    PaginatedIposResponse,
)
from app.services.event_sync import flush_sync_logs, freshness
from app.services.events_cache import cache_get, cache_set
from app.services.ipo_corporate_provider import (
    CorporateActionsProvider,
    EventProviderError,
    IpoCalendarProvider,
    merge_ipo_rows,
)

log = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")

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


_IPO_FIELDS = {  # item key -> model column
    "description": "description", "symbol": "symbol", "exchange": "exchange", "country": "country", "industry": "industry",
    "priceRange": "price_range", "finalPrice": "final_price", "sharesOffered": "shares_offered", "dealSize": "deal_size",
    "status": "status", "board": "board", "priceBandLow": "price_band_low", "priceBandHigh": "price_band_high",
    "issueSizeCr": "issue_size_cr", "lotSize": "lot_size", "subscriptionX": "subscription_x",
    "listingGainPct": "listing_gain_pct", "gmp": "gmp", "gmpPct": "gmp_pct", "gmpDisputed": "gmp_disputed",
    "gmpClassification": "gmp_classification", "sourceUrl": "source_url", "recordType": "record_type",
    "pipelineStage": "pipeline_stage", "filingForm": "filing_form", "registrantId": "registrant_id",
}
_IPO_LIMITS = {
    "symbol": 32, "exchange": 64, "country": 64, "industry": 64, "priceRange": 64, "status": 32, "board": 16, "gmpClassification": 16,
    "sourceUrl": 512, "recordType": 32, "pipelineStage": 32, "filingForm": 16, "registrantId": 32,
}


def _ipo_values(r: dict) -> dict:
    vals: dict = {}
    for k, col in _IPO_FIELDS.items():
        v = r.get(k)
        if isinstance(v, str):
            v = v[: _IPO_LIMITS.get(k, 5000)] or None
        vals[col] = v
    vals.update(
        company_name=r["companyName"][:255],
        expected_date=_opt_date(r.get("expectedDate")),
        open_date=_opt_date(r.get("openDate")),
        close_date=_opt_date(r.get("closeDate")),
        listing_date=_opt_date(r.get("listingDate")),
        filing_date=_opt_date(r.get("filingDate")),
        dedupe_key=(r.get("dedupeKey") or "")[:191] or None,
        fetched_at=datetime.fromtimestamp(r["fetchedAt"], tz=UTC).replace(tzinfo=None),
    )
    return vals


def persist_ipos(db: Session | None, rows: list[dict]) -> dict[str, int]:
    """Upsert every provider's original record (``_parts`` when merged). Returns changed-row counts per source. Never deletes."""
    counts: dict[str, int] = {}
    if db is None or not rows:
        return counts
    parts = [p for r in rows for p in (r.get("_parts") or [r])]
    sources = sorted({p["source"][:64] for p in parts})
    try:
        # One query for everything we may touch: remote DB round-trips dominate, so no per-row SELECT/savepoint.
        by_pid: dict[tuple[str, str], IpoEvent] = {}
        by_nat: dict[tuple[str, str, date | None], IpoEvent] = {}
        for row in db.execute(select(IpoEvent).where(IpoEvent.source.in_(sources))).scalars():
            if row.provider_event_id:
                by_pid[(row.source, row.provider_event_id)] = row
            by_nat[(row.source, row.company_name, row.expected_date)] = row
        for p in parts:
            src = p["source"][:64]
            vals = _ipo_values(p)
            pid = p.get("providerEventId")
            nat = (src, vals["company_name"], vals["expected_date"])
            row = by_pid.get((src, pid)) if pid else None
            if row is None and not (pid and p.get("recordType") == "regulatory_filing_detected"):
                row = by_nat.get(nat)  # filings are one row per accession number; never matched by company name
            if row is None:
                row = IpoEvent(source=src, provider_event_id=pid, **vals)
                db.add(row)
                by_nat[nat] = row
                if pid:
                    by_pid[(src, pid)] = row
                counts[src] = counts.get(src, 0) + 1
            else:
                changed = any(getattr(row, k) != v for k, v in vals.items() if k != "fetched_at")
                for k, v in vals.items():
                    setattr(row, k, v)
                if pid and not row.provider_event_id:
                    row.provider_event_id = pid
                counts[src] = counts.get(src, 0) + int(changed)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        log.warning("ipo upsert failed")
        return {}
    return counts


def _row_to_ipo(r: IpoEvent) -> dict:
    def d(x):
        return x.isoformat() if x else None

    return {
        "providerEventId": r.provider_event_id, "companyName": r.company_name, "description": r.description, "symbol": r.symbol,
        "exchange": r.exchange, "country": r.country, "industry": r.industry, "expectedDate": d(r.expected_date),
        "openDate": d(r.open_date), "closeDate": d(r.close_date), "listingDate": d(r.listing_date),
        "priceBandLow": r.price_band_low, "priceBandHigh": r.price_band_high, "priceRange": r.price_range,
        "finalPrice": r.final_price, "sharesOffered": r.shares_offered, "dealSize": r.deal_size, "issueSizeCr": r.issue_size_cr,
        "lotSize": r.lot_size, "subscriptionX": r.subscription_x, "listingGainPct": r.listing_gain_pct, "gmp": r.gmp,
        "gmpPct": r.gmp_pct, "gmpDisputed": r.gmp_disputed, "gmpClassification": r.gmp_classification, "board": r.board,
        "sourceUrl": r.source_url, "recordType": r.record_type, "pipelineStage": r.pipeline_stage,
        "filingForm": r.filing_form, "filingDate": d(r.filing_date), "registrantId": r.registrant_id,
        "status": r.status, "source": r.source, "fetchedAt": int(r.fetched_at.replace(tzinfo=UTC).timestamp()),
    }


def stored_ipos(db: Session | None) -> list[dict]:
    if db is None:
        return []
    try:
        rows = db.execute(select(IpoEvent)).scalars().all()
    except SQLAlchemyError:
        db.rollback()
        return []
    items = [_row_to_ipo(r) for r in rows]
    filings = [i for i in items if i.get("recordType") == "regulatory_filing_detected"]
    for f in filings:
        f["sources"] = [f["source"]]
    return merge_ipo_rows([i for i in items if i.get("recordType") != "regulatory_filing_detected"]) + filings


def _live_status(r: dict, today: date) -> str | None:
    """Statuses are time-dependent: recompute from the dates at read time so stored/cached rows never show 'Upcoming' for a past IPO."""
    if r.get("recordType") == "regulatory_filing_detected":
        return r.get("status")  # filing stage comes from the form type; dates never imply a listing
    if r.get("openDate") or r.get("listingDate"):
        st = ipo_status(r.get("openDate"), r.get("closeDate"), r.get("listingDate"), None, today)
        if st and not (st == "Upcoming" and r.get("status") == "Withdrawn"):
            if r.get("status") == "Listed" and st in ("Open", "Closing Soon", "Upcoming", "Closed"):
                return "Listed"  # provider says listed (stage flag); keep it
            return st
    return r.get("status")


RECENT_LISTING_DAYS = 30


def _matches_status(x: IpoEventItem, wanted: str, today: date) -> bool:
    w = wanted.strip().lower()
    st = (x.status or "").lower()
    if w in ("recently listed", "historical"):
        if st not in ("listed", "recently listed"):
            return False
        ld = x.listingDate or x.expectedDate
        recent = bool(ld) and ld >= (today - timedelta(days=RECENT_LISTING_DAYS)).isoformat()
        return recent if w == "recently listed" else not recent
    return st == w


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
    symbol: str = "",
    country: str = "",
    exchange: str = "",
    status: str = "",
    record_type: str = "",
    industry: str = "",
    from_date: str | None = None,
    to_date: str | None = None,
    sort_by: str = "expectedDate",
    sort_order: str = "",
    page: int = 1,
    page_size: int = 25,
    refresh: bool = False,
) -> PaginatedIposResponse:
    today = datetime.now(IST).date()  # IPO coverage is India: "today" is the IST date
    windowed = not status and not from_date and not to_date and not record_type
    f_date = from_date or (today - timedelta(days=30)).isoformat()
    t_date = to_date or (today + timedelta(days=60)).isoformat()

    cache_key = "ipos:all"  # keyless providers return their whole dataset; filtering happens below
    cached = None if refresh else _cache_get(cache_key)
    fell_back = False
    if cached:
        raw_rows, used_source, configured = cached["rows"], cached["source"], cached["configured"]
    else:
        try:
            raw_rows, used_source, configured = ipo_provider.fetch_ipos(f_date, t_date)
        except EventProviderError as e:
            log.warning("ipo provider failed: %s", e)
            raw_rows, used_source, configured, fell_back = [], "Stored data", True, True
        if raw_rows:
            counts = persist_ipos(db, raw_rows)
            flush_sync_logs(db, counts)
            raw_rows = [{k: v for k, v in r.items() if k != "_parts"} for r in raw_rows]
            _cache_set(cache_key, {"rows": raw_rows, "source": used_source, "configured": configured}, ttl=get_settings().ttl_ipos_seconds)
        else:
            flush_sync_logs(db)
    if not raw_rows:  # provider down or empty: serve what we stored earlier (never replaced by mock data)
        raw_rows = stored_ipos(db)
        if raw_rows:
            used_source = " + ".join(sorted({s for r in raw_rows for s in (r.get("sources") or [r["source"]])}))
        elif fell_back:
            raise EventProviderError("no stored data and the provider is unavailable")

    for r in raw_rows:
        r["status"] = _live_status(r, today)
        r.setdefault("recordType", None)
        r["recordType"] = r["recordType"] or "confirmed_ipo"
    all_items = [IpoEventItem(**{k: v for k, v in r.items() if not k.startswith("_")}) for r in raw_rows]
    countries = sorted({x.country for x in all_items if x.country})
    exchanges = sorted({x.exchange for x in all_items if x.exchange})
    statuses = sorted({x.status for x in all_items if x.status})
    industries = sorted({x.industry for x in all_items if x.industry})

    needle = q.strip().lower()
    sym = symbol.strip().upper()
    filtered: list[IpoEventItem] = []
    for x in all_items:
        if needle and needle not in x.companyName.lower() and needle not in (x.symbol or "").lower():
            continue
        if sym and (x.symbol or "").upper() != sym:
            continue
        if country and (x.country or "").lower() != country.lower():
            continue
        if exchange and (x.exchange or "").lower() != exchange.lower():
            continue
        if status and not _matches_status(x, status, today):
            continue
        if industry and (x.industry or "").lower() != industry.lower():
            continue
        if record_type and x.recordType != record_type:
            continue
        anchor = x.expectedDate or x.filingDate
        if from_date and (not anchor or anchor < from_date):
            continue
        if to_date and (not anchor or anchor > to_date):
            continue
        if windowed and x.recordType == "regulatory_filing_detected":
            continue  # filings only appear when asked for (status / recordType)
        if windowed and (not x.expectedDate or not (f_date <= x.expectedDate <= t_date)):
            continue
        filtered.append(x)

    newest_first = status.strip().lower() in (
        "recently listed", "historical", "listed", "closed", "filed", "registration pending", "pricing announced",
    )
    desc = sort_order.lower() == "desc" or (not sort_order and newest_first)
    keyf = {
        "companyName": lambda x: (x.companyName.lower(), x.expectedDate or ""),
        "status": lambda x: (x.status or "", x.expectedDate or ""),
        "filingDate": lambda x: (x.filingDate or "", x.companyName.lower()),
    }.get(sort_by, lambda x: (x.expectedDate or "", x.companyName.lower()))
    filtered.sort(key=keyf, reverse=desc)
    total = len(filtered)
    start = max(0, (page - 1) * page_size)
    paged = filtered[start : start + page_size]
    as_of = max((x.fetchedAt for x in all_items), default=int(time.time()))
    srcs = sorted({s for x in all_items for s in (x.sources or [x.source])})

    return PaginatedIposResponse(
        items=paged,
        total=total,
        page=page,
        pageSize=page_size,
        countries=countries,
        exchanges=exchanges,
        statuses=statuses,
        industries=industries,
        providerConfigured=configured or bool(all_items),
        dataKind="delayed",
        source=used_source,
        asOf=as_of,
        **freshness(srcs, as_of, fell_back=fell_back),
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
