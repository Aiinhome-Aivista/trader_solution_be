"""Background synchronisation of financial statements (run with a Celery worker + Redis)."""

import logging

from app.core.database import SessionLocal
from app.fundamentals import service
from app.workers.celery_app import celery_app

log = logging.getLogger("fundamentals.tasks")


@celery_app.task(
    name="fundamentals.sync_symbol",
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=900,
    max_retries=3,
)
def sync_symbol(self, symbol: str, limit: int = 8) -> dict:
    """Refresh statements (annual + quarterly), profile and provider ratios for one symbol."""
    with SessionLocal() as db:
        return service.refresh_symbol(db, symbol.upper(), limit)


@celery_app.task(name="fundamentals.sync_symbols")
def sync_symbols(symbols: list[str], limit: int = 8) -> int:
    """Fan out one task per symbol; per-provider rate limits are enforced inside the adapters."""
    for s in symbols:
        sync_symbol.delay(s.upper(), limit)
    return len(symbols)
