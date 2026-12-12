"""Dividends calendar service: caching, DB deduplication, enrichment, filtering, sorting, pagination."""
import logging
import time
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.events import DividendEvent
from app.schemas.events import DividendEventItem, PaginatedDividendsResponse
from app.services.dividend_provider import DividendCalendarProvider, DividendProviderError
from app.services.event_sync import flush_sync_logs, freshness
from app.services.events_cache import cache_get, cache_set
from app.services.market_catalog import ALL_REFS

log = logging.getLogger(__name__)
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


_DIV_FIELDS = {
    "companyName": "company_name", "exchange": "exchange", "country": "country", "sector": "sector", "dividendAmount": "dividend_amount",
    "dividendYield": "dividend_yield", "trailingYield": "trailing_yield", "forwardYield": "forward_yield", "frequency": "frequency",
    "currency": "currency", "dividendType": "dividend_type", "sourceUrl": "source_url",
}
_DIV_LIMITS = {
    "symbol": 32, "companyName": 255, "exchange": 64, "country": 64, "sector": 64, "frequency": 32, "currency": 16, "dividendType": 32,
    "sourceUrl": 512,
}
_DATE_FIELDS = {"recordDate": "record_date", "paymentDate": "payment_date", "declarationDate": "declaration_date"}


def persist_dividends(db: Session | None, rows: list[dict]) -> int:
    """Upsert on (source, symbol, ex_dividend_date); later provider updates (e.g. payment date, amount) overwrite. Never deletes."""
    if db is None or not rows:
        return 0
    changed = 0
    try:
        sources = sorted({r["source"][:64] for r in rows})
        existing = {
            (x.source, x.symbol, x.ex_dividend_date): x
            for x in db.execute(select(DividendEvent).where(DividendEvent.source.in_(sources))).scalars()
        }
        for r in rows:
            ex_d = _opt_date(r.get("exDividendDate"))
            if ex_d is None or not r.get("symbol"):
                continue
            vals = {}
            for k, col in _DIV_FIELDS.items():
                v = r.get(k)
                vals[col] = (v[: _DIV_LIMITS[k]] if isinstance(v, str) else v) if v not in ("", None) else None
            vals["company_name"] = (r.get("companyName") or r["symbol"])[:255]
            vals.update({col: _opt_date(r.get(k)) for k, col in _DATE_FIELDS.items()})
            vals["fetched_at"] = datetime.fromtimestamp(r["fetchedAt"], tz=UTC).replace(tzinfo=None)
            key = (r["source"][:64], r["symbol"][:32], ex_d)
            row = existing.get(key)
            if row is None:
                row = DividendEvent(instrument_id=r["symbol"][:64], symbol=key[1], source=key[0], ex_dividend_date=ex_d, **vals)
                db.add(row)
                existing[key] = row
                changed += 1
            else:
                diff = any(getattr(row, k) != v for k, v in vals.items() if k != "fetched_at")
                for k, v in vals.items():
                    setattr(row, k, v)
                changed += int(diff)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        log.warning("dividend upsert failed")
        return 0
    return changed


def _iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


def stored_dividends(db: Session | None, from_date: str, to_date: str) -> list[dict]:
    if db is None:
        return []
    try:
        rows = db.execute(
            select(DividendEvent).where(
                DividendEvent.ex_dividend_date >= date.fromisoformat(from_date),
                DividendEvent.ex_dividend_date <= date.fromisoformat(to_date),
            )
        ).scalars().all()
    except (SQLAlchemyError, ValueError):
        db.rollback()
        return []
    return [{
        "symbol": r.symbol, "companyName": r.company_name, "exchange": r.exchange, "country": r.country, "sector": r.sector,
        "dividendAmount": r.dividend_amount, "dividendYield": r.dividend_yield, "trailingYield": r.trailing_yield,
        "forwardYield": r.forward_yield, "exDividendDate": _iso(r.ex_dividend_date), "recordDate": _iso(r.record_date),
        "paymentDate": _iso(r.payment_date), "declarationDate": _iso(r.declaration_date), "frequency": r.frequency,
        "currency": r.currency, "dividendType": r.dividend_type, "sourceUrl": r.source_url, "source": r.source,
        "fetchedAt": int(r.fetched_at.replace(tzinfo=UTC).timestamp()),
    } for r in rows]


def _merge(fresh: list[dict], stored: list[dict]) -> list[dict]:
    """Provider rows win; stored rows fill in what a provider no longer returns. Identity: symbol + ex-date (+ source for conflicts)."""
    seen = {(r["symbol"], r["exDividendDate"], r["source"]) for r in fresh}
    return fresh + [r for r in stored if (r["symbol"], r["exDividendDate"], r["source"]) not in seen]


BUCKETS = ("all", "upcoming", "today", "recent", "week", "announced", "payments", "historical")


def _in_bucket(x: DividendEventItem, bucket: str, today: date) -> bool:
    iso = today.isoformat()
    if bucket == "today":
        return x.status == "today"
    if bucket == "upcoming":
        return x.status == "upcoming"
    if bucket == "recent":
        return x.status == "recent"
    if bucket == "week":  # ex-dividend within the next 7 days (inclusive of today)
        return iso <= x.exDividendDate <= (today + timedelta(days=7)).isoformat()
    if bucket == "announced":  # declared in the last 14 days
        return bool(x.declarationDate) and (today - timedelta(days=14)).isoformat() <= x.declarationDate <= iso
    if bucket == "payments":  # payment still ahead
        return bool(x.paymentDate) and x.paymentDate >= iso
    if bucket == "historical":
        return x.exDividendDate < (today - timedelta(days=90)).isoformat()
    return True


SORTABLE = ("exDividendDate", "paymentDate", "declarationDate", "dividendYield", "dividendAmount", "companyName", "symbol", "country")


def get_dividend_events(
    db: Session | None = None,
    *,
    symbol: str = "",
    q: str = "",
    country: str = "",
    exchange: str = "",
    sector: str = "",
    dividend_type: str = "",
    ex_date: str | None = None,
    payment_date: str | None = None,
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
    # Provider window is always wide enough for the bucket views; the user's own dates are applied as filters below.
    f_date = from_date or (today - timedelta(days=365 if bucket == "historical" else 90)).isoformat()
    t_date = to_date or (today + timedelta(days=90)).isoformat()

    cache_key = f"div:{f_date}:{t_date}:{symbol.strip().upper()}"
    cached = None if refresh else _cache_get(cache_key)
    fell_back = False
    if cached:
        fresh_rows, used_source = cached["rows"], cached["source"]
    else:
        try:
            fresh_rows, used_source = provider.fetch_dividends(f_date, t_date, symbol=symbol)
        except DividendProviderError as e:
            log.warning("dividend provider failed: %s", e)
            fresh_rows, used_source, fell_back = [], "Stored data", True
        if fresh_rows:
            _cache_set(cache_key, {"rows": fresh_rows, "source": used_source}, ttl=get_settings().ttl_dividends_seconds)
            n = persist_dividends(db, fresh_rows)
            flush_sync_logs(db, {s.strip(): n for s in used_source.split(",")})
    stored = stored_dividends(db, f_date, t_date)
    raw_rows = _merge(fresh_rows, stored)
    if not fresh_rows and stored:
        used_source = ", ".join(sorted({r["source"] for r in stored}))
    if not raw_rows and fell_back:
        raise DividendProviderError("no stored data and the provider is unavailable")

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
                dividendType=r.get("dividendType"),
                sourceUrl=r.get("sourceUrl"),
                status=status,
                source=r["source"],
                fetchedAt=r["fetchedAt"],
            )
        )

    countries = sorted({x.country for x in enriched if x.country})
    exchanges = sorted({x.exchange for x in enriched if x.exchange})
    sectors = sorted({x.sector for x in enriched if x.sector})
    types = sorted({x.dividendType for x in enriched if x.dividendType})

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
        if dividend_type and (x.dividendType or "").lower() != dividend_type.lower():
            continue
        if ex_date and x.exDividendDate != ex_date:
            continue
        if payment_date and x.paymentDate != payment_date:
            continue
        if from_date and x.exDividendDate < from_date:
            continue
        if to_date and x.exDividendDate > to_date:
            continue
        if min_yield is not None and (x.dividendYield is None or x.dividendYield < min_yield):
            continue
        if max_yield is not None and (x.dividendYield is None or x.dividendYield > max_yield):
            continue
        if not _in_bucket(x, bucket, today):
            continue
        filtered.append(x)

    if sort_by not in SORTABLE:
        sort_by = "exDividendDate"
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
    srcs = sorted({x.source for x in enriched})

    return PaginatedDividendsResponse(
        items=paged,
        total=total,
        page=page,
        pageSize=page_size,
        countries=countries,
        exchanges=exchanges,
        sectors=sectors,
        dividendTypes=types,
        dataKind="delayed",
        source=used_source,
        asOf=as_of,
        **freshness(srcs, as_of, fell_back=fell_back),
    )
