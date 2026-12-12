"""Common provider interface plus the shared HTTP client (retry/backoff, rate-limit cooldown, no key leakage)."""

import logging
import math
import threading
import time
from datetime import date, datetime
from typing import Protocol

import httpx

from app.fundamentals.types import (
    NoData,
    NormalizedProfile,
    NormalizedStatement,
    NotSupported,
    ProviderRatios,
    ProviderUnavailable,
    RateLimited,
)

log = logging.getLogger("fundamentals.provider")


class FundamentalsProvider(Protocol):
    name: str

    def configured(self) -> bool: ...

    def statements(self, symbol: str, statement: str, period: str, limit: int) -> list[NormalizedStatement]:
        """Newest first. Raises a ProviderError subclass when it cannot deliver."""
        ...

    def profile(self, symbol: str) -> NormalizedProfile: ...

    def ratios(self, symbol: str, period: str, limit: int) -> list[ProviderRatios]: ...


def num(v) -> float | None:
    """Strict numeric coercion: bools, blanks, NaN/inf and non-numeric strings are 'missing', never zero."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, dict):  # Yahoo-style {"raw": 1.0}
        v = v.get("raw")
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def parse_date(v) -> date | None:
    if not v or not isinstance(v, str):
        return None
    try:
        return datetime.strptime(v[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


_cool_lock = threading.Lock()
_cooldown: dict[str, float] = {}


def reset_cooldowns() -> None:
    with _cool_lock:
        _cooldown.clear()


class ProviderHttp:
    """GET-JSON with retries. Never logs URLs or exception text (query strings can carry API keys)."""

    def __init__(
        self,
        name: str,
        base_url: str,
        *,
        headers: dict | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 12.0,
        retries: int = 2,
        backoff: float = 0.5,
    ):
        self.name, self.retries, self.backoff = name, retries, backoff
        self._http = httpx.Client(base_url=base_url, headers=headers, timeout=timeout, transport=transport)

    def get(self, path: str, params: dict) -> object:
        with _cool_lock:
            until = _cooldown.get(self.name, 0.0)
        if time.monotonic() < until:
            raise RateLimited(f"{self.name}: cooling down after rate limit")
        last = "unknown"
        for attempt in range(self.retries + 1):
            if attempt:
                time.sleep(self.backoff * 2 ** (attempt - 1))
            try:
                r = self._http.get(path, params=params)
            except httpx.HTTPError as e:
                last = type(e).__name__
                log.warning("%s %s: %s (attempt %d)", self.name, path, last, attempt + 1)
                continue
            if r.status_code == 429:
                try:
                    wait = min(float(r.headers.get("Retry-After", 60)), 900)
                except ValueError:
                    wait = 60
                with _cool_lock:
                    _cooldown[self.name] = time.monotonic() + wait
                log.warning("%s %s: rate limited, cooling down %.0fs", self.name, path, wait)
                raise RateLimited(f"{self.name}: HTTP 429")
            if r.status_code in (401, 402, 403):
                log.warning("%s %s: HTTP %d (key invalid or plan restriction)", self.name, path, r.status_code)
                raise NotSupported(f"{self.name}: HTTP {r.status_code}")
            if r.status_code == 404:
                raise NoData(f"{self.name}: HTTP 404")
            if r.status_code >= 500:
                last = f"HTTP {r.status_code}"
                log.warning("%s %s: %s (attempt %d)", self.name, path, last, attempt + 1)
                continue
            if r.status_code != 200:
                raise NoData(f"{self.name}: HTTP {r.status_code}")
            try:
                return r.json()
            except ValueError:
                last = "invalid JSON"
                log.warning("%s %s: invalid JSON", self.name, path)
                continue
        raise ProviderUnavailable(f"{self.name}: {last}")
