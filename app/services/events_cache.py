"""Shared Redis + in-process fallback cache for News & Events modules.

Never caches user-specific data (e.g. watchlists) in shared keys.
"""
import json
import threading
import time

import redis

from app.core.config import get_settings

_lock = threading.Lock()
_mem_cache: dict[str, tuple[float, float, object]] = {}
_redis_client: redis.Redis | None = None
_redis_down_until = 0.0


def get_redis() -> redis.Redis | None:
    global _redis_client, _redis_down_until
    if time.monotonic() < _redis_down_until:
        return None
    if _redis_client is None:
        _redis_client = redis.Redis.from_url(get_settings().redis_url, socket_connect_timeout=0.3, socket_timeout=0.3)
    return _redis_client


def cache_get(key: str):
    rc = get_redis()
    if rc is not None:
        try:
            raw = rc.get(key)
            if raw:
                return json.loads(raw)
        except redis.RedisError:
            global _redis_down_until
            _redis_down_until = time.monotonic() + 30
    now = time.time()
    with _lock:
        hit = _mem_cache.get(key)
        if hit and now < hit[0]:
            return hit[2]
        if hit:
            _mem_cache.pop(key, None)
    return None


def cache_set(key: str, val, ttl: int) -> None:
    if not val or ttl <= 0:
        return
    rc = get_redis()
    if rc is not None:
        try:
            rc.setex(key, ttl, json.dumps(val))
        except redis.RedisError:
            global _redis_down_until
            _redis_down_until = time.monotonic() + 30
    now = time.time()
    with _lock:
        if len(_mem_cache) > 500:
            _mem_cache.clear()
        _mem_cache[key] = (now + ttl, ttl, val)


def cache_delete(key: str) -> None:
    rc = get_redis()
    if rc is not None:
        try:
            rc.delete(key)
        except redis.RedisError:
            pass
    with _lock:
        _mem_cache.pop(key, None)


def acquire_job_lock(lock_name: str, ttl: int = 120) -> bool:
    """Acquire a short-lived lock to prevent duplicate overlapping background jobs."""
    rc = get_redis()
    if rc is not None:
        try:
            return bool(rc.set(f"lock:{lock_name}", "1", nx=True, ex=ttl))
        except redis.RedisError:
            pass
    now = time.time()
    with _lock:
        hit = _mem_cache.get(f"lock:{lock_name}")
        if hit and now < hit[0]:
            return False
        _mem_cache[f"lock:{lock_name}"] = (now + ttl, ttl, True)
        return True
