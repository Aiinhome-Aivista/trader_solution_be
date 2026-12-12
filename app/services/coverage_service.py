"""Measured coverage: counts what is actually stored per category/provider/country/exchange (table ``event_provider_coverage``)."""
import logging
import time
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.events import DividendEvent, EconomicEvent, EventProviderCoverage, IpoEvent
from app.providers.events import registry
from app.providers.events.coverage import TARGET_COUNTRIES, TARGET_EXCHANGES, to_alpha2
from app.services.events_cache import cache_get, cache_set

log = logging.getLogger(__name__)
_CACHE_KEY = "events:coverage:v2"
FRESH_DAYS = 7  # a country counts as "fresh" when its newest stored record is dated within this many days of today (or later)


def _d(x) -> date | None:
    return x.date() if isinstance(x, datetime) else x


def _aggregate(db: Session) -> list[dict]:
    """One grouped query per category over stored rows; country values are normalised to alpha-2 where recognisable."""
    out: dict[tuple[str, str, str, str], dict] = {}

    def add(cat, provider, country, exchange, n, lo, hi):
        code = to_alpha2(country) or (country or "").strip()[:64]
        if not code:
            return
        k = (cat, provider, code, (exchange or "").strip()[:64])
        e = out.setdefault(k, {"n": 0, "lo": None, "hi": None})
        e["n"] += n
        lo, hi = _d(lo), _d(hi)
        e["lo"] = lo if e["lo"] is None or (lo and lo < e["lo"]) else e["lo"]
        e["hi"] = hi if e["hi"] is None or (hi and hi > e["hi"]) else e["hi"]

    for src, ctry, n, lo, hi in db.execute(
        select(EconomicEvent.source, EconomicEvent.country, func.count(),
               func.min(EconomicEvent.event_date), func.max(EconomicEvent.event_date))
        .group_by(EconomicEvent.source, EconomicEvent.country)
    ):
        add("economic", src, ctry, "", n, lo, hi)
    for src, ctry, ex, n, lo, hi in db.execute(
        select(DividendEvent.source, DividendEvent.country, DividendEvent.exchange, func.count(),
               func.min(DividendEvent.ex_dividend_date), func.max(DividendEvent.ex_dividend_date))
        .group_by(DividendEvent.source, DividendEvent.country, DividendEvent.exchange)
    ):
        add("dividend", src, ctry, ex, n, lo, hi)
    for src, ctry, ex, n, lo, hi in db.execute(
        select(IpoEvent.source, IpoEvent.country, IpoEvent.exchange, func.count(),
               func.min(func.coalesce(IpoEvent.expected_date, IpoEvent.filing_date)),
               func.max(func.coalesce(IpoEvent.expected_date, IpoEvent.filing_date)))
        .group_by(IpoEvent.source, IpoEvent.country, IpoEvent.exchange)
    ):
        add("ipo", src, ctry, ex, n, lo, hi)
    return [{"category": k[0], "provider": k[1], "country": k[2], "exchange": k[3], **v} for k, v in out.items()]


def refresh_coverage(db: Session) -> int:
    """Recompute and upsert the coverage table from stored data. Rows disappear only if their data no longer exists."""
    try:
        rows = _aggregate(db)
        existing = {(r.category, r.provider, r.country, r.exchange): r for r in db.execute(select(EventProviderCoverage)).scalars()}
        now = datetime.now(UTC).replace(tzinfo=None)
        live = set()
        for r in rows:
            key = (r["category"], r["provider"], r["country"], r["exchange"])
            live.add(key)
            row = existing.get(key)
            if row is None:
                db.add(EventProviderCoverage(category=key[0], provider=key[1], country=key[2], exchange=key[3], record_count=r["n"],
                                             earliest_date=r["lo"], latest_date=r["hi"], updated_at=now))
            else:
                row.record_count, row.earliest_date, row.latest_date, row.updated_at = r["n"], r["lo"], r["hi"], now
        for key, row in existing.items():
            if key not in live:
                row.record_count = 0  # keep the row (history of having been covered), but report zero
        db.commit()
        return len(rows)
    except SQLAlchemyError:
        db.rollback()
        log.warning("coverage refresh failed")
        return 0


def _licensing(p: registry.ProviderInfo) -> dict:
    return {
        "provider": p.name, "classification": p.classification, "enabled": p.enabled, "licence": p.licence,
        "attributionRequired": p.attribution_required, "commercialUse": p.commercial_use, "redistribution": p.redistribution,
        "authRequirement": p.auth, "rateLimit": p.rate_limit, "sourceFormat": p.source_format, "disabledReason": p.disabled_reason,
    }


def coverage_report(db: Session | None, *, refresh: bool = False) -> dict:
    """Per category, three separate facts per target country: the enabled providers that SUPPORT it, whether stored RECORDS exist,
    and whether those records are FRESH (newest record dated within ``FRESH_DAYS`` of today or later)."""
    cached = None if refresh else cache_get(_CACHE_KEY)
    if cached:
        return cached
    rows: list[EventProviderCoverage] = []
    if db is not None:
        refresh_coverage(db)
        try:
            rows = list(db.execute(select(EventProviderCoverage).where(EventProviderCoverage.record_count > 0)).scalars())
        except SQLAlchemyError:
            db.rollback()
    today = datetime.now(UTC).date()
    report: dict = {"generatedAt": int(time.time()), "freshWithinDays": FRESH_DAYS, "categories": {}}
    for cat in ("economic", "dividend", "ipo"):
        by_country: dict[str, dict] = {}
        for r in rows:
            if r.category != cat:
                continue
            c = by_country.setdefault(r.country, {"records": 0, "providers": set(), "exchanges": set(), "latest": None, "updated": None})
            c["records"] += r.record_count
            c["providers"].add(r.provider)
            if r.exchange:
                c["exchanges"].add(r.exchange)
            if r.latest_date and (c["latest"] is None or r.latest_date > c["latest"]):
                c["latest"] = r.latest_date
            if r.updated_at and (c["updated"] is None or r.updated_at > c["updated"]):
                c["updated"] = r.updated_at
        catalogue = [p for p in registry.CATALOGUE if p.category == cat]
        enabled = [p for p in catalogue if p.enabled]
        matrix = []
        for code, name in TARGET_COUNTRIES.items():
            c = by_country.get(code)
            supported_by = sorted(p.name for p in enabled if code in p.countries)
            latest = c["latest"] if c else None
            fresh = bool(latest and latest >= today - timedelta(days=FRESH_DAYS))
            if c and fresh:
                status = "covered"
            elif c:
                status = "stale"  # records exist, but none is current
            elif supported_by:
                status = "supported_no_data"  # an enabled provider claims the country, yet nothing is stored for it
            else:
                status = "no_provider"
            matrix.append({
                "countryCode": code, "country": name, "status": status,
                "supportedBy": supported_by, "returnedRecords": bool(c), "fresh": fresh,
                "records": c["records"] if c else 0, "providers": sorted(c["providers"]) if c else [],
                "exchanges": sorted(c["exchanges"]) if c else [], "latestRecordDate": latest.isoformat() if latest else None,
            })
        with_records = [m for m in matrix if m["returnedRecords"]]
        fresh_rows = [m for m in matrix if m["fresh"]]
        n = len(TARGET_COUNTRIES)
        last = max((c["updated"] for c in by_country.values() if c["updated"]), default=None)
        report["categories"][cat] = {
            "enabledProviders": [p.name for p in enabled],
            "providerCount": len(enabled),
            "registeredProviders": len(catalogue),
            "targetCountries": n,
            "supportedCountries": sum(1 for m in matrix if m["supportedBy"]),
            "coveredCountries": len(with_records),
            "freshCountries": len(fresh_rows),
            "coveragePct": round(100 * len(with_records) / n, 1),
            "freshPct": round(100 * len(fresh_rows) / n, 1),
            "lastRefresh": int(last.replace(tzinfo=UTC).timestamp()) if last else None,
            "missingCountries": [m["countryCode"] for m in matrix if not m["returnedRecords"]],
            "otherCountries": sorted(set(by_country) - set(TARGET_COUNTRIES)),
            "targetExchanges": TARGET_EXCHANGES.get(cat, []),
            "coveredExchanges": sorted({e for c in by_country.values() for e in c["exchanges"]}),
            "licensing": [_licensing(p) for p in catalogue],
            "countries": matrix,
        }
    cache_set(_CACHE_KEY, report, ttl=300)
    return report
