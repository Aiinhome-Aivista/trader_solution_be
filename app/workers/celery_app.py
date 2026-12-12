from celery import Celery

from app.core.config import get_settings

celery_app = Celery(
    "traderssolution", broker=get_settings().redis_url, backend=get_settings().redis_url,
    include=["app.workers.fundamentals_tasks"],
)
celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    broker_connection_retry_on_startup=True,
)


@celery_app.task(name="system.ping")
def ping() -> str:
    """Smoke-test task to verify the worker is wired to Redis."""
    return "pong"
