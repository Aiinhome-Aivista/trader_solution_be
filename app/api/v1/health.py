import redis
from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db

router = APIRouter(tags=["health"])


@router.get("/health")
def health():
    """Liveness: the process is up. Touches no dependencies."""
    return {"status": "ok"}


@router.get("/health/ready")
def ready(response: Response, db: Session = Depends(get_db)):
    """Readiness: MySQL is required. Redis is reported but optional for now."""
    checks: dict[str, str] = {}
    try:
        db.execute(text("SELECT 1"))
        checks["mysql"] = "up"
    except Exception:
        checks["mysql"] = "down"
    try:
        redis.Redis.from_url(get_settings().redis_url, socket_connect_timeout=0.5, socket_timeout=0.5).ping()
        checks["redis"] = "up"
    except Exception:
        checks["redis"] = "down"
    if checks["mysql"] != "up":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ready" if checks["mysql"] == "up" else "unavailable", "checks": checks}
