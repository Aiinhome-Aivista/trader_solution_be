from celery import Celery

from app.core.config import get_settings

celery_app = Celery("traderssolution", broker=get_settings().redis_url, backend=get_settings().redis_url)
celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    broker_connection_retry_on_startup=True,
    imports=("app.workers.news_events_tasks",),
    beat_schedule={
        "sync-market-news-5m": {"task": "events.sync_market_news", "schedule": 300.0},
        "sync-economic-calendar-30m": {"task": "events.sync_economic_calendar", "schedule": 1800.0},
        "sync-earnings-calendar-30m": {"task": "events.sync_earnings_calendar", "schedule": 1800.0},
        "sync-dividends-calendar-60m": {"task": "events.sync_dividends_calendar", "schedule": 3600.0},
        "sync-ipos-actions-30m": {"task": "events.sync_ipos_and_actions", "schedule": 1800.0},
        "event-coverage-60m": {"task": "events.refresh_coverage", "schedule": 3600.0},
        "event-provider-health-5m": {"task": "events.check_provider_health", "schedule": 300.0},
    },
)


@celery_app.task(name="system.ping")
def ping() -> str:
    """Smoke-test task to verify the worker is wired to Redis."""
    return "pong"
