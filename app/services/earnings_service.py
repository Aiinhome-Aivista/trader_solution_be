"""Earnings calendar service: caching, DB deduplication, enrichment, surprise math, filtering, pagination."""
import time
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.events import EarningsEvent
from app.schemas.events import EarningsEventItem, PaginatedEarningsResponse
from app.services import market_service as ms
from app.services.earnings_provider import EarningsCalendarProvider, compute_surprise
from app.services.events_cache import cache_get, cache_set
from app.services.market_catalog import ALL_REFS

provider = EarningsCalendarProvider()
_cache_get = cache_get
_cache_set = cache_set


def persist_earnings(db: Session | None, rows: list[dict]) -> int:
    if db is None or not rows:
        return 0
    inserted = 0
    try:
        for r in rows:
            r_date = date.fromisoformat(r["reportDate"])
            exists = db.execute(
                select(EarningsEvent.id).where(
                    EarningsEvent.source == r["source"],
                    EarningsEvent.symbol == r["symbol"],
                    EarningsEvent.report_date == r_date,
                )
            ).scalar_one_or_none()
            if exists is not None:
                continue
            row = EarningsEvent(
                instrument_id=r["symbol"],
                symbol=r["symbol"][:32],
                company_name=r["companyName"][:255],
                exchange=(r.get("exchange") or "")[:64] or None,
                country=(r.get("country") or "")[:64] or None,
                sector=(r.get("sector") or "")[:64] or None,
                report_date=r_date,
                report_time=(r.get("timing") or "")[:16] or None,
                estimated_eps=r.get("estimatedEps"),
                reported_eps=r.get("reportedEps"),
                estimated_revenue=r.get("estimatedRevenue"),
                reported_revenue=r.get("reportedRevenue"),
                currency=(r.get("currency") or "")[:16] or None,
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


def _enrich_and_score(raw_rows: list[dict], today_iso: str) -> list[EarningsEventItem]:
    # Enrich with static catalog refs and optional live quote metadata for top symbols
    enriched: list[EarningsEventItem] = []
    symbols_to_enrich = list({r["symbol"] for r in raw_rows})[:50]
    live_meta: dict[str, dict] = {}
    if symbols_to_enrich:
        try:
            live_meta = ms.provider.get_batch_quotes(symbols_to_enrich)
        except Exception:
            live_meta = {}

    for r in raw_rows:
        sym = r["symbol"]
        ref = ALL_REFS.get(sym)
        live = live_meta.get(sym) or {}

        eps_surp, eps_surp_pct = compute_surprise(r.get("reportedEps"), r.get("estimatedEps"))
        rev_surp, rev_surp_pct = compute_surprise(r.get("reportedRevenue"), r.get("estimatedRevenue"))

        r_date = r["reportDate"]
        if r.get("reportedEps") is not None or r.get("reportedRevenue") is not None or r_date < today_iso:
            status = "reported"
        elif r_date == today_iso:
            status = "today"
        else:
            status = "upcoming"

        enriched.append(
            EarningsEventItem(
                symbol=sym,
                companyName=live.get("name") or r.get("companyName") or sym,
                exchange=live.get("exchange") or (ref.exchange if ref else r.get("exchange")),
                country=ref.country if ref else r.get("country"),
                sector=ref.sector if ref else r.get("sector"),
                marketCap=live.get("marketCap"),
                reportDate=r_date,
                timing=r.get("timing"),
                estimatedEps=r.get("estimatedEps"),
                reportedEps=r.get("reportedEps"),
                epsSurprise=eps_surp,
                epsSurprisePct=eps_surp_pct,
                estimatedRevenue=r.get("estimatedRevenue"),
                reportedRevenue=r.get("reportedRevenue"),
                revenueSurprise=rev_surp,
                revenueSurprisePct=rev_surp_pct,
                currency=live.get("currency") or r.get("currency"),
                status=status,
                source=r["source"],
                fetchedAt=r["fetchedAt"],
            )
        )
    return enriched


def get_earnings_events(
    db: Session | None = None,
    *,
    symbol: str = "",
    q: str = "",
    exchange: str = "",
    sector: str = "",
    timing: str = "",
    bucket: str = "all",
    min_market_cap: float | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    page: int = 1,
    page_size: int = 25,
    refresh: bool = False,
) -> PaginatedEarningsResponse:
    today = datetime.now(UTC).date()
    today_iso = today.isoformat()

    if bucket == "today":
        f_date = from_date or today_iso
        t_date = to_date or today_iso
    elif bucket == "upcoming":
        f_date = from_date or today_iso
        t_date = to_date or (today + timedelta(days=21)).isoformat()
    elif bucket == "past":
        f_date = from_date or (today - timedelta(days=14)).isoformat()
        t_date = to_date or today_iso
    else:
        f_date = from_date or (today - timedelta(days=7)).isoformat()
        t_date = to_date or (today + timedelta(days=14)).isoformat()

    cache_key = f"earn:{f_date}:{t_date}:{symbol.strip().upper()}"
    cached = None if refresh else _cache_get(cache_key)
    if cached:
        raw_rows = cached["rows"]
        used_source = cached["source"]
        configured = cached["configured"]
    else:
        raw_rows, used_source, configured = provider.fetch_earnings(f_date, t_date, symbol=symbol)
        if raw_rows:
            _cache_set(
                cache_key,
                {"rows": raw_rows, "source": used_source, "configured": configured},
                ttl=get_settings().ttl_earnings_seconds,
            )
            persist_earnings(db, raw_rows)

    all_items = _enrich_and_score(raw_rows, today_iso)
    exchanges = sorted({x.exchange for x in all_items if x.exchange})
    sectors = sorted({x.sector for x in all_items if x.sector})
    timings = sorted({x.timing for x in all_items if x.timing})

    needle = q.strip().lower()
    sym_filter = symbol.strip().upper()

    filtered: list[EarningsEventItem] = []
    for x in all_items:
        if sym_filter and x.symbol != sym_filter:
            continue
        if needle and needle not in x.symbol.lower() and needle not in x.companyName.lower():
            continue
        if exchange and (x.exchange or "").lower() != exchange.lower():
            continue
        if sector and (x.sector or "").lower() != sector.lower():
            continue
        if timing and (x.timing or "").lower() != timing.lower():
            continue
        if min_market_cap is not None and (x.marketCap is None or x.marketCap < min_market_cap):
            continue
        if bucket == "today" and x.reportDate != today_iso:
            continue
        if bucket == "upcoming" and x.reportDate < today_iso:
            continue
        if bucket == "past" and x.status != "reported":
            continue
        filtered.append(x)

    filtered.sort(key=lambda x: (x.reportDate, x.symbol), reverse=(bucket == "past"))
    total = len(filtered)
    start = max(0, (page - 1) * page_size)
    paged = filtered[start : start + page_size]
    as_of = max((x.fetchedAt for x in all_items), default=int(time.time()))

    return PaginatedEarningsResponse(
        items=paged,
        total=total,
        page=page,
        pageSize=page_size,
        exchanges=exchanges,
        sectors=sectors,
        timings=timings,
        providerConfigured=configured,
        dataKind="delayed",
        source=used_source,
        asOf=as_of,
    )
