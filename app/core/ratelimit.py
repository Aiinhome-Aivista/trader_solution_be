"""Sliding-window rate limiter.

Uses Redis when it is reachable (shared across workers) and falls back to
in-process counters otherwise. The fallback is per-process, so it is good
enough for development and a single worker but not a substitute for Redis in production.
"""

import threading
import time
from collections import defaultdict, deque

import redis
from fastapi import HTTPException, Request, status

from app.core.config import get_settings

_lock = threading.Lock()
_local: dict[str, deque[float]] = defaultdict(deque)
_redis: redis.Redis | None = None
_redis_down_until = 0.0


def _client() -> redis.Redis | None:
    global _redis, _redis_down_until
    if time.monotonic() < _redis_down_until:
        return None
    if _redis is None:
        _redis = redis.Redis.from_url(get_settings().redis_url, socket_connect_timeout=0.3, socket_timeout=0.3)
    return _redis


def _hit(key: str, limit: int, window: int) -> bool:
    """Record a hit. Returns True when the caller is over the limit."""
    global _redis_down_until
    c = _client()
    if c is not None:
        try:
            rkey = f"rl:{key}"
            count = c.incr(rkey)
            if count == 1:
                c.expire(rkey, window)
            return count > limit
        except redis.RedisError:
            _redis_down_until = time.monotonic() + 30  # back off, use local counters
    now = time.monotonic()
    with _lock:
        q = _local[key]
        while q and q[0] <= now - window:
            q.popleft()
        q.append(now)
        return len(q) > limit


def rate_limit(name: str, limit: int, window: int = 60):
    """FastAPI dependency: `Depends(rate_limit("login", 10, 60))`."""

    def dep(request: Request) -> None:
        ip = request.client.host if request.client else "unknown"
        if _hit(f"{name}:{ip}", limit, window):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests. Try again shortly.")

    return dep


def reset_local() -> None:
    """Test helper."""
    with _lock:
        _local.clear()
