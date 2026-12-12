"""Celery background synchronization tasks for News & Events modules."""
import logging

from app.core.database import SessionLocal
from app.services import dividend_service, earnings_service, economic_service, ipo_corporate_service, news_service
from app.services.events_cache import acquire_job_lock
from app.workers.celery_app import celery_app

log = logging.getLogger(__name__)


@celery_app.task(name="events.sync_market_news", autoretry_for=(Exception,), retry_backoff=True, max_retries=2)
def sync_market_news() -> dict[str, int | str]:
    if not acquire_job_lock("sync_market_news", ttl=240):
        return {"status": "skipped_locked"}
    db = SessionLocal()
    try:
        res = news_service.get_market_news(db, category="All News", page=1, page_size=40, refresh=True)
        log.info("sync_market_news: fetched=%d source=%s", res.total, res.source)
        return {"status": "ok", "total": res.total}
    finally:
        db.close()


@celery_app.task(name="events.sync_economic_calendar", autoretry_for=(Exception,), retry_backoff=True, max_retries=2)
def sync_economic_calendar() -> dict[str, int | str]:
    if not acquire_job_lock("sync_economic_calendar", ttl=600):
        return {"status": "skipped_locked"}
    db = SessionLocal()
    try:
        res = economic_service.get_economic_events(db, page=1, page_size=100, refresh=True)
        log.info("sync_economic_calendar: fetched=%d source=%s", res.total, res.source)
        return {"status": "ok", "total": res.total}
    finally:
        db.close()


@celery_app.task(name="events.sync_earnings_calendar", autoretry_for=(Exception,), retry_backoff=True, max_retries=2)
def sync_earnings_calendar() -> dict[str, int | str]:
    if not acquire_job_lock("sync_earnings_calendar", ttl=900):
        return {"status": "skipped_locked"}
    db = SessionLocal()
    try:
        res = earnings_service.get_earnings_events(db, page=1, page_size=100, refresh=True)
        log.info("sync_earnings_calendar: fetched=%d source=%s", res.total, res.source)
        return {"status": "ok", "total": res.total}
    finally:
        db.close()


@celery_app.task(name="events.sync_dividends_calendar", autoretry_for=(Exception,), retry_backoff=True, max_retries=2)
def sync_dividends_calendar() -> dict[str, int | str]:
    if not acquire_job_lock("sync_dividends_calendar", ttl=1800):
        return {"status": "skipped_locked"}
    db = SessionLocal()
    try:
        res = dividend_service.get_dividend_events(db, page=1, page_size=100, refresh=True)
        log.info("sync_dividends_calendar: fetched=%d source=%s", res.total, res.source)
        return {"status": "ok", "total": res.total}
    finally:
        db.close()


@celery_app.task(name="events.sync_ipos_and_actions", autoretry_for=(Exception,), retry_backoff=True, max_retries=2)
def sync_ipos_and_actions() -> dict[str, int | str]:
    if not acquire_job_lock("sync_ipos_and_actions", ttl=1800):
        return {"status": "skipped_locked"}
    db = SessionLocal()
    try:
        ipos = ipo_corporate_service.get_ipo_events(db, page=1, page_size=100, refresh=True)
        actions = ipo_corporate_service.get_corporate_actions(db, page=1, page_size=100, refresh=True)
        log.info("sync_ipos_and_actions: ipos=%d actions=%d", ipos.total, actions.total)
        return {"status": "ok", "ipos": ipos.total, "actions": actions.total}
    finally:
        db.close()


@celery_app.task(name="events.check_provider_health")
def check_provider_health() -> dict[str, str]:
    """Reads sync logs only (no provider traffic): warns when an enabled provider is degraded or unavailable."""
    from app.services.event_sync import check_provider_health as _check

    db = SessionLocal()
    try:
        return _check(db)
    finally:
        db.close()


@celery_app.task(name="events.refresh_coverage")
def refresh_coverage_task() -> dict[str, int]:
    from app.services.coverage_service import refresh_coverage

    if not acquire_job_lock("refresh_coverage", ttl=600):
        return {"status_skipped_locked": 1}
    db = SessionLocal()
    try:
        return {"rows": refresh_coverage(db)}
    finally:
        db.close()
