"""Sync-log persistence, provider health and data-freshness helpers for the keyless event providers."""
import logging
import time
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.events import EventProviderSyncLog
from app.providers.events import base, registry
from app.schemas.events import Freshness, ProviderStatusItem, ProviderStatusResponse

log = logging.getLogger(__name__)


def _naive(ts: float | None) -> datetime | None:
    return datetime.fromtimestamp(ts, tz=UTC).replace(tzinfo=None) if ts else None


def _epoch(dt: datetime | None) -> int | None:
    return int(dt.replace(tzinfo=UTC).timestamp()) if dt else None


def flush_sync_logs(db: Session | None, upserted: dict[str, int] | None = None) -> int:
    """Persist provider results recorded in memory since the last flush. Never raises."""
    logs = base.drain_pending_logs()
    if db is None or not logs:
        return 0
    upserted = upserted or {}
    try:
        for entry in logs:
            db.add(EventProviderSyncLog(
                provider=entry.provider, category=entry.category, status="ok" if entry.ok else "error",
                started_at=_naive(entry.started_at), duration_ms=entry.duration_ms, records_fetched=entry.fetched,
                records_upserted=upserted.get(entry.provider, 0) if entry.ok else 0, http_status=entry.http_status,
                error_summary=(entry.error or None) and entry.error[:255], data_timestamp=_naive(entry.data_ts),
            ))
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        log.warning("could not persist event sync logs")
        return 0
    return len(logs)


def freshness(sources: list[str], as_of: int | None, *, fell_back: bool, last_sync: int | None = None) -> dict:
    """Fields for the Freshness block. ``stale`` = provider failed (stored data served) or data older than the threshold."""
    now = int(time.time())
    too_old = as_of is not None and now - as_of > get_settings().events_stale_after_seconds
    stale = fell_back or too_old
    warning = None
    if fell_back:
        warning = "Provider unavailable - showing the last stored data."
    elif too_old:
        warning = "Data has not been refreshed recently and may be out of date."
    cats = [registry.info(s) for s in sources]
    return {
        "stale": bool(stale),
        "warning": warning,
        "attributions": registry.attributions_for(sources),
        "coverage": "; ".join(f"{p.name}: {p.coverage}" for p in cats if p) or None,
        "lastSuccessfulSync": last_sync or as_of,
    }


def provider_status(db: Session | None) -> ProviderStatusResponse:
    stale_after = get_settings().events_stale_after_seconds
    now = int(time.time())
    last_ok: dict[str, tuple[int | None, int | None]] = {}
    last_err: dict[str, tuple[int | None, str | None]] = {}
    if db is not None:
        try:
            for prov, started, data_ts in db.execute(
                select(
                    EventProviderSyncLog.provider,
                    func.max(EventProviderSyncLog.started_at),
                    func.max(EventProviderSyncLog.data_timestamp),
                )
                .where(EventProviderSyncLog.status == "ok").group_by(EventProviderSyncLog.provider)
            ):
                last_ok[prov] = (_epoch(started), _epoch(data_ts))
            for row in db.execute(
                select(EventProviderSyncLog.provider, EventProviderSyncLog.started_at, EventProviderSyncLog.error_summary)
                .where(EventProviderSyncLog.status == "error").order_by(EventProviderSyncLog.started_at.desc()).limit(200)
            ):
                last_err.setdefault(row[0], (_epoch(row[1]), row[2]))
        except SQLAlchemyError:
            db.rollback()
    items: list[ProviderStatusItem] = []
    for p in registry.CATALOGUE:
        h = base.get_health(p.name)
        ok_ts, data_ts = last_ok.get(p.name, (None, None))
        ok_ts = max(filter(None, [ok_ts, int(h.last_success) if h.last_success else None]), default=None)
        data_ts = max(filter(None, [data_ts, int(h.latest_data_ts) if h.latest_data_ts else None]), default=None)
        err_ts, err_msg = last_err.get(p.name, (None, None))
        if h.last_failure and (err_ts is None or h.last_failure > err_ts):
            err_ts, err_msg = int(h.last_failure), h.last_error
        if not p.enabled:
            avail = "disabled"
        elif ok_ts is None and err_ts is None:
            avail = "unknown"
        elif err_ts is not None and (ok_ts is None or err_ts > ok_ts):
            avail = "degraded" if ok_ts and now - ok_ts < stale_after else "unavailable"
        else:
            avail = "available" if ok_ts and now - ok_ts < stale_after else "degraded"
        items.append(ProviderStatusItem(
            provider=p.name, category=p.category, classification=p.classification, enabled=p.enabled, availability=avail,
            lastSuccessfulSync=ok_ts, lastFailedSync=err_ts,
            latestError=err_msg if (err_ts and (not ok_ts or err_ts >= ok_ts)) else None,
            latestDataTimestamp=data_ts, coverage=p.coverage, note=p.note, refreshMinutes=p.refresh_minutes,
            countries=list(p.countries), exchanges=list(p.exchanges), sourceFormat=p.source_format, authRequirement=p.auth,
            licence=p.licence, attributionRequired=p.attribution_required, commercialUse=p.commercial_use,
            redistribution=p.redistribution, rateLimit=p.rate_limit, homepage=p.homepage, disabledReason=p.disabled_reason,
        ))
    return ProviderStatusResponse(providers=items, generatedAt=now)


def check_provider_health(db: Session | None) -> dict[str, str]:
    """Used by the 5-minute Celery task: no network calls (providers are polled on their own schedule); flags silent staleness."""
    res = provider_status(db)
    out = {}
    for p in res.providers:
        if p.enabled:
            out[p.provider] = p.availability
            if p.availability in ("degraded", "unavailable"):
                log.warning("event provider %s is %s (last error: %s)", p.provider, p.availability, p.latestError)
    return out


__all__ = ["flush_sync_logs", "freshness", "provider_status", "check_provider_health", "Freshness"]
