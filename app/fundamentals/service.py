"""Orchestration: response cache -> database -> provider chain (with fallback) -> persistence -> response models.

Failure isolation: every statement is loaded independently, so one unavailable statement never blocks the rest.
Stored periods are never overwritten by a less complete or different-currency fetch.
"""

import logging
from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import utcnow
from app.fundamentals import cache, calc
from app.fundamentals.fields import KEYS, STATEMENTS
from app.fundamentals.providers.finnhub import FinnhubProvider
from app.fundamentals.providers.fmp import FmpProvider
from app.fundamentals.providers.yahoo import YahooProvider
from app.fundamentals.types import NormalizedProfile, NormalizedStatement, ProviderError, ProviderRatios
from app.models.fundamentals import CompanyProfile, FinancialRatio, FinancialStatement, Instrument

log = logging.getLogger("fundamentals")
PROFILE_FRESH_SECONDS = 7 * 24 * 3600
MAX_PERIODS = 44

_CLASSES = {"fmp": FmpProvider, "finnhub": FinnhubProvider, "yahoo": YahooProvider}
_providers: list | None = None


def providers() -> list:
    global _providers
    if _providers is None:
        names = [n.strip().lower() for n in get_settings().fundamentals_provider_order.split(",")]
        _providers = [_CLASSES[n]() for n in names if n in _CLASSES]
    return _providers


def set_providers(lst: list | None) -> None:
    """Test hook / runtime override."""
    global _providers
    _providers = lst


def _first_success(call):
    """Try configured providers in order. Returns (data, provider_name, failures)."""
    failures: list[str] = []
    for p in providers():
        if not p.configured():
            continue
        try:
            data = call(p)
        except ProviderError as e:
            failures.append(f"{p.name}: {type(e).__name__}")
            log.info("provider %s could not serve request: %s", p.name, type(e).__name__)
            continue
        except Exception:  # an adapter bug must not take the fallback chain down with it
            failures.append(f"{p.name}: error")
            log.exception("provider %s raised unexpectedly", p.name)
            continue
        if data:
            return data, p.name, failures
        failures.append(f"{p.name}: empty")
    return None, None, failures


# ------------------------------------------------------------------ repository


def find_instrument(db: Session, symbol: str) -> Instrument | None:
    return db.scalar(select(Instrument).where(Instrument.symbol == symbol))


def ensure_instrument(
    db: Session, symbol: str, name: str | None = None, currency: str | None = None, exchange: str | None = None
) -> Instrument:
    inst = find_instrument(db, symbol)
    if inst:
        return inst
    try:
        with db.begin_nested():
            inst = Instrument(symbol=symbol, name=name, currency=currency, exchange=exchange)
            db.add(inst)
    except IntegrityError:  # concurrent request created it first
        inst = find_instrument(db, symbol)
    assert inst is not None
    return inst


@dataclass
class Loaded:
    stmts: list[NormalizedStatement] = field(default_factory=list)
    fetched: dict[date, datetime] = field(default_factory=dict)
    served_from: str = "none"
    stale: bool = False
    failures: list[str] = field(default_factory=list)


def _to_norm(r: FinancialStatement) -> NormalizedStatement:
    return NormalizedStatement(
        r.statement_type,
        r.period_type,
        r.period_end_date,
        r.currency,
        dict(r.financial_data),
        r.source,
        r.fiscal_year,
        r.fiscal_period,
        r.reported_at,
    )


def load_statements(db: Session, inst_id: int, statement: str, period: str, limit: int) -> Loaded:
    rows = db.scalars(
        select(FinancialStatement)
        .where(
            FinancialStatement.instrument_id == inst_id,
            FinancialStatement.statement_type == statement,
            FinancialStatement.period_type == period,
        )
        .order_by(FinancialStatement.period_end_date.desc())
        .limit(limit)
    ).all()
    return Loaded([_to_norm(r) for r in rows], {r.period_end_date: r.fetched_at for r in rows})


def save_statements(db: Session, inst_id: int, stmts: list[NormalizedStatement]) -> int:
    """Upsert by (instrument, statement, period type, period end). Returns rows written.

    An existing period is replaced only by a fetch that is at least as complete and in the same currency, so a
    thin provider answer (or a different reporting currency) can never erase good history.
    """
    written = 0
    for s in stmts:
        data = {k: s.values.get(k) for k in KEYS[s.statement_type]}
        row = db.scalar(
            select(FinancialStatement).where(
                FinancialStatement.instrument_id == inst_id,
                FinancialStatement.statement_type == s.statement_type,
                FinancialStatement.period_type == s.period_type,
                FinancialStatement.period_end_date == s.period_end_date,
            )
        )
        if row is None:
            try:
                with db.begin_nested():
                    db.add(
                        FinancialStatement(
                            instrument_id=inst_id,
                            statement_type=s.statement_type,
                            period_type=s.period_type,
                            fiscal_year=s.fiscal_year,
                            fiscal_period=s.fiscal_period,
                            period_end_date=s.period_end_date,
                            currency=s.currency,
                            financial_data=data,
                            source=s.source,
                            reported_at=s.reported_at,
                            fetched_at=utcnow(),
                        )
                    )
                written += 1
            except IntegrityError:
                continue  # concurrent insert of the same period: keep theirs
            continue
        old_filled = sum(v is not None for v in (row.financial_data or {}).values())
        if row.currency != s.currency:
            log.warning(
                "kept stored %s period %s: provider currency %s != stored %s",
                s.statement_type,
                s.period_end_date,
                s.currency,
                row.currency,
            )
            continue
        if sum(v is not None for v in data.values()) < old_filled:
            continue
        row.financial_data, row.source, row.fetched_at = data, s.source, utcnow()
        row.fiscal_year = s.fiscal_year or row.fiscal_year
        row.fiscal_period = s.fiscal_period or row.fiscal_period
        row.reported_at = s.reported_at or row.reported_at
        written += 1
    db.commit()
    return written


# ------------------------------------------------------------------ statements


def raw_statements(db: Session, symbol: str, statement: str, period: str, need: int, force: bool = False) -> Loaded:
    settings = get_settings()
    inst = find_instrument(db, symbol)
    loaded = load_statements(db, inst.id, statement, period, need) if inst else Loaded()
    newest = max(loaded.fetched.values(), default=None)
    fresh = newest is not None and (utcnow() - newest).total_seconds() < settings.fundamentals_db_fresh_seconds
    attempt_key = f"attempt:{symbol}:{statement}:{period}:{need}"
    if not force and fresh and (len(loaded.stmts) >= need or cache.get(attempt_key)):
        loaded.served_from = "database"
        return loaded
    fail_key = f"fail:{symbol}:{statement}:{period}"
    if not force and cache.get(fail_key):  # providers just failed for this; do not hammer them
        loaded.served_from, loaded.stale = ("database", bool(loaded.stmts)) if loaded.stmts else ("none", False)
        loaded.failures = ["providers recently unavailable"]
        return loaded

    data, _src, failures = _first_success(lambda p: p.statements(symbol, statement, period, need))
    if data:
        inst = ensure_instrument(db, symbol, currency=data[0].currency)
        save_statements(db, inst.id, data)
        cache.put(attempt_key, 1, settings.fundamentals_db_fresh_seconds)
        out = load_statements(db, inst.id, statement, period, need)
        out.served_from = "provider"
        return out
    cache.put(fail_key, 1, 60)
    loaded.failures = failures
    loaded.served_from, loaded.stale = ("database", bool(loaded.stmts)) if loaded.stmts else ("none", False)
    return loaded


def _consistent(stmts: list[NormalizedStatement]) -> tuple[list[NormalizedStatement], list[str]]:
    """Keep periods in the newest period's currency; never mix currencies in one table."""
    if not stmts:
        return stmts, []
    cur = stmts[0].currency
    kept = [s for s in stmts if s.currency == cur]
    if len(kept) != len(stmts):
        return kept, [f"Older periods reported in a different currency were excluded (showing {cur} only)"]
    return kept, []


def _period_meta(s: NormalizedStatement, fetched: dict[date, datetime]) -> dict:
    return {
        "period_end_date": s.period_end_date,
        "fiscal_year": s.fiscal_year,
        "fiscal_period": s.fiscal_period,
        "currency": s.currency,
        "source": s.source,
        "reported_at": s.reported_at,
        "fetched_at": fetched.get(s.period_end_date),
    }


def _meta(
    symbol: str,
    period: str,
    stmts: list[NormalizedStatement],
    fetched: dict,
    served_from: str,
    stale: bool,
    failures: list[str],
    availability: str,
    warnings: list[str],
    message: str | None = None,
) -> dict:
    sources = sorted({s.source for s in stmts})
    times = [fetched[s.period_end_date] for s in stmts if s.period_end_date in fetched]
    if len(sources) > 1:
        warnings = [*warnings, "Periods come from more than one provider (see each period's source)"]
    if not message:
        if availability == "unavailable":
            message = "No financial data is available for this symbol and period from the configured providers."
        elif stale:
            message = "Showing stored data: providers are currently unavailable."
    if failures and availability == "unavailable":
        message = f"{message} ({'; '.join(failures)})"
    return {
        "symbol": symbol,
        "period": period,
        "currency": stmts[0].currency if stmts else None,
        "source": None if not sources else (sources[0] if len(sources) == 1 else "mixed"),
        "sources": sources,
        "last_updated": max(times) if times else None,
        "availability": availability,
        "stale": stale,
        "served_from": served_from,
        "message": message,
        "warnings": warnings,
    }


def statement_response(db: Session, symbol: str, statement: str, period: str, limit: int, page: int = 1) -> dict:
    key = f"resp:{symbol}:{statement}:{period}:{limit}:{page}"
    if (hit := cache.get(key)) is not None:
        hit["served_from"] = "cache"
        return hit
    need = min(page * limit + 4, MAX_PERIODS)  # +4: look-back for year-over-year figures
    loaded = raw_statements(db, symbol, statement, period, need)
    stmts, warnings = _consistent(loaded.stmts)
    lo, hi = (page - 1) * limit, page * limit
    window = stmts[lo:hi]
    base = {"statement": statement, "page": page, "limit": limit, "has_more": len(stmts) > hi}
    if not window:
        resp = {
            **_meta(symbol, period, [], {}, loaded.served_from, False, loaded.failures, "unavailable", warnings),
            **base,
            "periods": [],
            "rows": [],
            "checks": [],
        }
        cache.put(key, _jsonable_deep(resp), 60)
        return resp

    rows = []
    for f in STATEMENTS[statement]:
        rows.append(
            {
                "key": f.key,
                "label": f.label,
                "section": f.section,
                "fmt": f.fmt,
                "is_total": f.total,
                "kind": "reported",
                "values": [s.values.get(f.key) for s in window],
            }
        )
    for d in calc.derived_rows(statement, stmts):
        vals = d.values[lo:hi]
        rows.append(
            {
                "key": d.key,
                "label": d.label,
                "section": d.section,
                "fmt": d.fmt,
                "is_total": False,
                "kind": "calculated",
                "methodology": d.methodology,
                "values": vals,
                "notes": d.notes[lo:hi],
            }
        )
    reported = [v for r in rows if r["kind"] == "reported" for v in r["values"]]
    ratio_filled = sum(v is not None for v in reported) / max(len(reported), 1)
    availability = "available" if ratio_filled >= 0.6 else "partial"
    resp = {
        **_meta(
            symbol,
            period,
            window,
            loaded.fetched,
            loaded.served_from,
            loaded.stale,
            loaded.failures,
            availability,
            warnings,
        ),
        **base,
        "periods": [_period_meta(s, loaded.fetched) for s in window],
        "rows": rows,
        "checks": calc.balance_checks(window) if statement == "balance" else [],
    }
    cache.put(key, _jsonable_deep(resp), 300 if loaded.stale else get_settings().fundamentals_cache_ttl_seconds)
    return resp


# ------------------------------------------------------------------ profile


def profile_response(db: Session, symbol: str) -> dict:
    key = f"resp:{symbol}:profile"
    if (hit := cache.get(key)) is not None:
        hit["served_from"] = "cache"
        return hit
    inst = find_instrument(db, symbol)
    row = db.scalar(select(CompanyProfile).where(CompanyProfile.instrument_id == inst.id)) if inst else None
    fresh = row is not None and (utcnow() - row.updated_at).total_seconds() < PROFILE_FRESH_SECONDS
    served = "database"
    stale = False
    failures: list[str] = []
    if not fresh and not cache.get(f"fail:{symbol}:profile"):
        data, _src, failures = _first_success(lambda p: p.profile(symbol))
        if isinstance(data, NormalizedProfile):
            inst = ensure_instrument(db, symbol, data.company_name, data.currency, data.exchange)
            row = row or db.scalar(select(CompanyProfile).where(CompanyProfile.instrument_id == inst.id))
            vals = dict(
                symbol=symbol,
                company_name=data.company_name,
                sector=data.sector,
                industry=data.industry,
                country=data.country,
                exchange=data.exchange,
                currency=data.currency,
                website=data.website,
                description=data.description,
                market_cap=data.market_cap,
                source=data.source,
                updated_at=utcnow(),
            )
            if row is None:
                row = CompanyProfile(instrument_id=inst.id, **vals)
                db.add(row)
            else:
                for k, v in vals.items():
                    setattr(row, k, v)
            db.commit()
            served = "provider"
        else:
            cache.put(f"fail:{symbol}:profile", 1, 60)
            stale = row is not None
    if row is None:
        msg = "No company profile is available for this symbol."
        if failures:
            msg += f" ({'; '.join(failures)})"
        return {"symbol": symbol, "availability": "unavailable", "served_from": "none", "message": msg}
    resp = {
        "symbol": symbol,
        "company_name": row.company_name,
        "exchange": row.exchange,
        "industry": row.industry,
        "sector": row.sector,
        "country": row.country,
        "website": row.website,
        "currency": row.currency,
        "market_cap": row.market_cap,
        "description": row.description,
        "source": row.source,
        "last_updated": row.updated_at,
        "availability": "available",
        "stale": stale,
        "served_from": served,
        "message": "Showing stored profile: providers are currently unavailable." if stale else None,
    }
    cache.put(key, _jsonable(resp), 300 if stale else get_settings().fundamentals_cache_ttl_seconds)
    return resp


def _jsonable(d: dict) -> dict:
    return {k: (v.isoformat() if isinstance(v, (datetime, date)) else v) for k, v in d.items()}


# ------------------------------------------------------------------ ratios


def market_context(symbol: str) -> calc.Market | None:
    """Latest price / market cap from the existing market-data service (not from the fundamentals providers)."""
    try:
        from app.services import market_service

        q = market_service.get_instrument_detail(symbol)
    except Exception:
        log.info("no market context for %s", symbol)
        return None
    if q.price is None and q.marketCap is None:
        return None
    from datetime import UTC

    return calc.Market(
        q.price, q.marketCap, q.currency, q.source, datetime.fromtimestamp(q.asOf, UTC).isoformat() if q.asOf else None
    )


def _provider_ratios(db: Session, symbol: str, period: str, limit: int) -> list[ProviderRatios]:
    inst = find_instrument(db, symbol)
    settings = get_settings()

    def stored() -> list[ProviderRatios]:
        if not inst:
            return []
        rows = db.scalars(
            select(FinancialRatio)
            .where(FinancialRatio.instrument_id == inst.id, FinancialRatio.period_type == period)
            .order_by(FinancialRatio.period_end_date.desc())
            .limit(limit)
        ).all()
        return [ProviderRatios(r.period_end_date, dict(r.ratio_data), r.source, r.fiscal_year) for r in rows]

    have = stored()
    newest = (
        db.scalar(
            select(FinancialRatio.fetched_at)
            .where(FinancialRatio.instrument_id == inst.id, FinancialRatio.period_type == period)
            .order_by(FinancialRatio.fetched_at.desc())
            .limit(1)
        )
        if inst
        else None
    )
    fresh = newest is not None and (utcnow() - newest).total_seconds() < settings.fundamentals_db_fresh_seconds
    attempt = f"rattempt:{symbol}:{period}:{limit}"
    if fresh or cache.get(attempt) or inst is None:
        return have  # no instrument yet means no statements were ever fetched; ratios would be orphaned
    data, _src, _f = _first_success(lambda p: p.ratios(symbol, period, limit))
    cache.put(attempt, 1, settings.fundamentals_db_fresh_seconds)
    if not data:
        return have
    for r in data:
        row = db.scalar(
            select(FinancialRatio).where(
                FinancialRatio.instrument_id == inst.id,
                FinancialRatio.period_type == period,
                FinancialRatio.period_end_date == r.period_end_date,
            )
        )
        if row is None:
            db.add(
                FinancialRatio(
                    instrument_id=inst.id,
                    period_type=period,
                    fiscal_year=r.fiscal_year,
                    period_end_date=r.period_end_date,
                    ratio_data=r.values,
                    source=r.source,
                    fetched_at=utcnow(),
                )
            )
        elif sum(v is not None for v in r.values.values()) >= sum(
            v is not None for v in (row.ratio_data or {}).values()
        ):
            row.ratio_data, row.source, row.fetched_at = r.values, r.source, utcnow()
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
    return stored()


def ratios_response(db: Session, symbol: str, period: str, limit: int) -> dict:
    key = f"resp:{symbol}:ratios:{period}:{limit}"
    if (hit := cache.get(key)) is not None:
        hit["served_from"] = "cache"
        return hit
    need = min(limit + 4, MAX_PERIODS)  # +3 earlier quarters for trailing-four-quarter figures
    loads = {s: raw_statements(db, symbol, s, period, need) for s in ("income", "balance", "cashflow")}
    warnings: list[str] = []
    lists: dict[str, list[NormalizedStatement]] = {}
    for s, ld in loads.items():
        lists[s], w = _consistent(ld.stmts)
        warnings += w
    if not any(lists.values()):
        failures = sorted({f for ld in loads.values() for f in ld.failures})
        resp = _meta(symbol, period, [], {}, "none", False, failures, "unavailable", warnings) | {
            "periods": [],
            "ratios": [],
            "market": None,
        }
        cache.put(key, _jsonable_deep(resp), 60)
        return resp
    prov = _provider_ratios(db, symbol, period, limit)
    market = market_context(symbol)
    dates, cells, w = calc.compute_ratios(
        lists["income"], lists["balance"], lists["cashflow"], period, market, prov, limit
    )
    warnings += w
    fetched: dict = {}
    for ld in loads.values():
        fetched.update({d: max(t, fetched.get(d, t)) for d, t in ld.fetched.items()})
    by_date: dict[date, NormalizedStatement] = {}
    for s in ("cashflow", "balance", "income"):  # income last so it wins as the representative period
        by_date.update({x.period_end_date: x for x in lists[s]})
    window = [by_date[d] for d in dates]
    items = []
    for d in calc.RATIO_DEFS:
        cs = cells[d.key]
        items.append(
            {
                "key": d.key,
                "label": d.label,
                "group": d.group,
                "fmt": d.fmt,
                "description": d.description,
                "methodology": d.methodology,
                "market_dependent": d.market,
                "latest": _cell(cs[0]) if cs else _cell(calc.Cell()),
                "values": [_cell(c) for c in cs],
            }
        )
    filled = sum(i["latest"]["value"] is not None for i in items)
    availability = "available" if filled >= len(items) * 0.6 else "partial" if filled else "unavailable"
    stale = any(ld.stale for ld in loads.values())
    served = "provider" if any(ld.served_from == "provider" for ld in loads.values()) else "database"
    resp = {
        **_meta(symbol, period, window, fetched, served, stale, [], availability, warnings),
        "periods": [_period_meta(s, fetched) for s in window],
        "ratios": items,
        "market": None
        if market is None
        else {
            "price": market.price,
            "market_cap": market.market_cap,
            "currency": market.currency,
            "source": market.source,
            "as_of": market.as_of,
        },
    }
    cache.put(key, _jsonable_deep(resp), 300 if stale else get_settings().fundamentals_cache_ttl_seconds)
    return resp


def _cell(c: calc.Cell) -> dict:
    return {"value": c.value, "kind": c.kind, "note": c.note, "provider_value": c.provider_value}


def _jsonable_deep(o):
    if isinstance(o, dict):
        return {k: _jsonable_deep(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_jsonable_deep(v) for v in o]
    if isinstance(o, (datetime, date)):
        return o.isoformat()
    return o


# ------------------------------------------------------------------ summary


def summary_response(db: Session, symbol: str, period: str) -> dict:
    key = f"resp:{symbol}:summary:{period}"
    if (hit := cache.get(key)) is not None:
        hit["served_from"] = "cache"
        return hit
    need = 6 if period == "quarterly" else 5
    loads = {s: raw_statements(db, symbol, s, period, need) for s in ("income", "balance", "cashflow")}
    lists = {s: _consistent(ld.stmts)[0] for s, ld in loads.items()}
    inc, bs, cf = lists["income"], lists["balance"], lists["cashflow"]
    if not (inc or bs or cf):
        failures = sorted({f for ld in loads.values() for f in ld.failures})
        resp = _meta(symbol, period, [], {}, "none", False, failures, "unavailable", []) | {
            "metrics": [],
            "period_end_date": None,
            "fiscal_year": None,
        }
        cache.put(key, _jsonable_deep(resp), 60)
        return resp

    _d, cells, _w = calc.compute_ratios(list(inc), list(bs), list(cf), period, None, None, 1)
    growth = next((r for r in calc.derived_rows("income", inc) if r.key == "revenue_growth"), None) if inc else None

    def metric(key, label, fmt, value, kind, st: NormalizedStatement | None, note=None):
        return {
            "key": key,
            "label": label,
            "fmt": fmt,
            "value": value,
            "kind": kind if value is not None else "unavailable",
            "note": note,
            "period_end_date": st.period_end_date if st else None,
            "fiscal_year": st.fiscal_year if st else None,
            "currency": st.currency if st else None,
            "source": st.source if st else None,
        }

    li, lb, lc = (inc[0] if inc else None), (bs[0] if bs else None), (cf[0] if cf else None)
    iv, bv, cv = (li.values if li else {}), (bs[0].values if bs else {}), (cf[0].values if cf else {})
    rev, rnote = calc.revenue(iv) if li else (None, None)
    debt, dnote = calc.total_debt(bv) if lb else (None, None)

    def ratio(k):
        c = cells[k][0] if cells[k] else calc.Cell()
        return c.value, c.kind, c.note

    rows = [
        metric("revenue", "Revenue", "currency", rev, "reported", li, rnote),
        metric(
            "revenue_growth",
            "Revenue Growth (YoY)",
            "percent",
            growth.values[0] if growth else None,
            "calculated",
            li,
            "vs the period one year earlier",
        ),
        metric("gross_profit", "Gross Profit", "currency", iv.get("gross_profit"), "reported", li),
        metric("operating_income", "Operating Income", "currency", iv.get("operating_income"), "reported", li),
        metric("net_income", "Net Income", "currency", iv.get("net_income"), "reported", li),
        metric("eps", "EPS (diluted)", "per_share", iv.get("eps_diluted"), "reported", li),
        metric("total_assets", "Total Assets", "currency", bv.get("total_assets"), "reported", lb),
        metric("total_liabilities", "Total Liabilities", "currency", bv.get("total_liabilities"), "reported", lb),
        metric("total_debt", "Total Debt", "currency", debt, "calculated", lb, dnote),
        metric("operating_cash_flow", "Operating Cash Flow", "currency", cv.get("operating_cash_flow"), "reported", lc),
        metric(
            "free_cash_flow",
            "Free Cash Flow",
            "currency",
            calc.free_cash_flow(cv) if lc else None,
            "calculated",
            lc,
            "Operating cash flow − |capex|",
        ),
    ]
    for k, label, fmt in (
        ("debt_to_equity", "Debt-to-Equity", "ratio"),
        ("roe", "Return on Equity", "percent"),
        ("roa", "Return on Assets", "percent"),
    ):
        v, kind, note = ratio(k)
        rows.append(metric(k, label, fmt, v, kind, lb or li, note))

    n_ok = sum(m["value"] is not None for m in rows)
    availability = "available" if n_ok >= len(rows) * 0.75 else "partial" if n_ok else "unavailable"
    fetched: dict = {}
    for ld in loads.values():
        fetched.update(ld.fetched)
    head = [s for s in (li, lb, lc) if s]
    stale = any(ld.stale for ld in loads.values())
    served = "provider" if any(ld.served_from == "provider" for ld in loads.values()) else "database"
    resp = {
        **_meta(symbol, period, head, fetched, served, stale, [], availability, []),
        "metrics": rows,
        "period_end_date": (li or lb or lc).period_end_date,
        "fiscal_year": (li or lb or lc).fiscal_year,
    }
    cache.put(key, _jsonable_deep(resp), 300 if stale else get_settings().fundamentals_cache_ttl_seconds)
    return resp


# ------------------------------------------------------------------ background sync


def refresh_symbol(db: Session, symbol: str, limit: int = 8) -> dict:
    """Force-refresh every statement (annual + quarterly), the profile and provider ratios. Used by the Celery task."""
    result = {}
    for period in ("annual", "quarterly"):
        for statement in STATEMENTS:
            ld = raw_statements(db, symbol, statement, period, limit, force=True)
            result[f"{statement}:{period}"] = len(ld.stmts)
        try:
            _provider_ratios(db, symbol, period, limit)
        except Exception:
            log.exception("ratio refresh failed for %s", symbol)
    cache.invalidate(symbol)
    cache.delete(f"fail:{symbol}:profile")
    profile_response(db, symbol)
    return result
