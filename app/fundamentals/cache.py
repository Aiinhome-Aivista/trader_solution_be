"""Small JSON cache: Redis when reachable (shared across workers), in-process TTL dict otherwise."""

import json
import threading
import time

import redis

from app.core.config import get_settings

PREFIX = "fund:"
_lock = threading.Lock()
_local: dict[str, tuple[float, str]] = {}
_redis: redis.Redis | None = None
_down_until = 0.0


def _client() -> redis.Redis | None:
    global _redis
    if time.monotonic() < _down_until:
        return None
    if _redis is None:
        _redis = redis.Redis.from_url(get_settings().redis_url, socket_connect_timeout=0.3, socket_timeout=0.3)
    return _redis


def _mark_down() -> None:
    global _down_until
    _down_until = time.monotonic() + 30  # skip Redis for 30s, use local memory


def get(key: str):
    key = PREFIX + key
    c = _client()
    if c is not None:
        try:
            raw = c.get(key)
            return json.loads(raw) if raw else None
        except redis.RedisError:
            _mark_down()
    with _lock:
        hit = _local.get(key)
        if hit and hit[0] > time.monotonic():
            return json.loads(hit[1])
        _local.pop(key, None)
    return None


def put(key: str, value, ttl: int) -> None:
    key, raw = PREFIX + key, json.dumps(value)
    c = _client()
    if c is not None:
        try:
            c.setex(key, ttl, raw)
            return
        except redis.RedisError:
            _mark_down()
    with _lock:
        if len(_local) > 2000:  # crude bound; entries are small and expire anyway
            now = time.monotonic()
            for k in [k for k, (exp, _) in _local.items() if exp <= now]:
                _local.pop(k, None)
        _local[key] = (time.monotonic() + ttl, raw)


def delete(key: str) -> None:
    key = PREFIX + key
    c = _client()
    if c is not None:
        try:
            c.delete(key)
        except redis.RedisError:
            _mark_down()
    with _lock:
        _local.pop(key, None)


def invalidate(symbol: str) -> None:
    """Drop every cached response for a symbol (after a refresh)."""
    pattern = f"{PREFIX}resp:{symbol}:"
    c = _client()
    if c is not None:
        try:
            for k in c.scan_iter(match=pattern + "*", count=200):
                c.delete(k)
            return
        except redis.RedisError:
            _mark_down()
    with _lock:
        for k in [k for k in _local if k.startswith(pattern)]:
            _local.pop(k, None)


def reset_local() -> None:
    """Test helper."""
    with _lock:
        _local.clear()
