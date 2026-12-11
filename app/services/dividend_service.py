"""Dividends calendar service: caching, DB deduplication, enrichment, filtering, sorting, pagination."""
import time
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.events import DividendEvent
from app.schemas.events import DividendEventItem, PaginatedDividendsResponse
from app.services.dividend_provider import DividendCalendarProvider
from app.services.events_cache import cache_get, cache_set
from app.services.market_catalog import ALL_REFS

provider = DividendCalendarProvider()
_cache_get = cache_get
_cache_set = cache_set


def _opt_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def persist_dividends(db: Session | None, rows: list[dict]) -> int:
    if db is None or not rows:
        return 0
    inserted = 0
    try:
        for r in rows:
            ex_d = _opt_date(r.get("exDividendDate"))
            if ex_d is None:
                continue
            exists = db.execute(
                select(DividendEvent.id).where(
                    DividendEvent.source == r["source"],
                    DividendEvent.symbol == r["symbol"],
                    DividendEvent.ex_dividend_date == ex_d,
                )
            ).scalar_one_or_none()
            if exists is not None:
                continue
            row = DividendEvent(
                instrument_id=r["symbol"],
                symbol=r["symbol"][:32],
                company_name=r["companyName"][:255],
                exchange=(r.get("exchange") or "")[:64] or None,
                country=(r.get("country") or "")[:64] or None,
                sector=(r.get("sector") or "")[:64] or None,
                dividend_amount=r.get("dividendAmount"),
                dividend_yield=r.get("dividendYield"),
                trailing_yield=r.get("trailingYield"),
                forward_yield=r.get("forwardYield"),
                ex_dividend_date=ex_d,
                record_date=_opt_date(r.get("recordDate")),
                payment_date=_opt_date(r.get("paymentDate")),
                declaration_date=_opt_date(r.get("declarationDate")),
                frequency=(r.get("frequency") or "")[:32] or None,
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


def get_dividend_events(
    db: Session | None = None,
    *,
    symbol: str = "",
    q: str = "",
    country: str = "",
    exchange: str = "",
    sector: str = "",
    from_date: str | None = None,
    to_date: str | None = None,
    min_yield: float | None = None,
    max_yield: float | None = None,
    bucket: str = "all",
    sort_by: str = "exDividendDate",
    sort_dir: str = "asc",
    page: int = 1,
    page_size: int = 25,
    refresh: bool = False,
) -> PaginatedDividendsResponse:
    today = datetime.now(UTC).date()
    today_iso = today.isoformat()
    f_date = from_date or (today - timedelta(days=90)).isoformat()
    t_date = to_date or (today + timedelta(days=90)).isoformat()

    cache_key = f"div:{f_date}:{t_date}:{symbol.strip().upper()}"
    cached = None if refresh else _cache_get(cache_key)
    if cached:
        raw_rows, used_source = cached["rows"], cached["source"]
    else:
        raw_rows, used_source = provider.fetch_dividends(f_date, t_date, symbol=symbol)
        if raw_rows:
            _cache_set(cache_key, {"rows": raw_rows, "source": used_source}, ttl=get_settings().ttl_dividends_seconds)
            persist_dividends(db, raw_rows)

    enriched: list[DividendEventItem] = []
    for r in raw_rows:
        sym = r["symbol"]
        ref = ALL_REFS.get(sym)
        ex_d = r["exDividendDate"]
        status = "today" if ex_d == today_iso else ("upcoming" if ex_d > today_iso else "recent")
        enriched.append(
            DividendEventItem(
                symbol=sym,
                companyName=r.get("companyName") or sym,
                exchange=r.get("exchange") or (ref.exchange if ref else None),
                country=r.get("country") or (ref.country if ref else None),
                sector=r.get("sector") or (ref.sector if ref else None),
                dividendAmount=r.get("dividendAmount"),
                dividendYield=r.get("dividendYield"),
                trailingYield=r.get("trailingYield"),
                forwardYield=r.get("forwardYield"),
                exDividendDate=ex_d,
                recordDate=r.get("recordDate"),
                paymentDate=r.get("paymentDate"),
                declarationDate=r.get("declarationDate"),
                frequency=r.get("frequency"),
                currency=r.get("currency"),
                status=status,
                source=r["source"],
                fetchedAt=r["fetchedAt"],
            )
        )

    countries = sorted({x.country for x in enriched if x.country})
    exchanges = sorted({x.exchange for x in enriched if x.exchange})
    sectors = sorted({x.sector for x in enriched if x.sector})

    needle = q.strip().lower()
    sym_filter = symbol.strip().upper()
    filtered: list[DividendEventItem] = []
    for x in enriched:
        if sym_filter and x.symbol != sym_filter:
            continue
        if needle and needle not in x.symbol.lower() and needle not in x.companyName.lower():
            continue
        if country and (x.country or "").lower() != country.lower():
            continue
        if exchange and (x.exchange or "").lower() != exchange.lower():
            continue
        if sector and (x.sector or "").lower() != sector.lower():
            continue
        if from_date and x.exDividendDate < from_date:
            continue
        if to_date and x.exDividendDate > to_date:
            continue
        if min_yield is not None and (x.dividendYield is None or x.dividendYield < min_yield):
            continue
        if max_yield is not None and (x.dividendYield is None or x.dividendYield > max_yield):
            continue
        if bucket == "today" and x.status != "today":
            continue
        if bucket == "upcoming" and x.status != "upcoming":
            continue
        if bucket == "recent" and x.status != "recent":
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
    as_of = max((x.fetchedAt for x in enriched), default=int(time.time()))

    return PaginatedDividendsResponse(
        items=paged,
        total=total,
        page=page,
        pageSize=page_size,
        countries=countries,
        exchanges=exchanges,
        sectors=sectors,
        dataKind="delayed",
        source=used_source,
        asOf=as_of,
    )
