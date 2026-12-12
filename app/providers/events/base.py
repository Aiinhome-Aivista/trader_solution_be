"""Shared plumbing for keyless event providers (economic calendar, IPO calendar, ...).

* Fixed, allow-listed HTTPS hosts only (SSRF guard); redirects to another host are refused.
* Strict timeout, bounded retries with exponential backoff + jitter, response size cap.
* Conditional requests (ETag) so unchanged datasets cost nothing.
* In-process health tracking; the services persist it to ``event_provider_sync_logs``.
* Never sends cookies/credentials and never logs URLs with secrets (there are none: providers are keyless).
"""
import json
import logging
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.core.config import get_settings

log = logging.getLogger(__name__)

USER_AGENT = "TradersSolution/1.0 (+market-data-sync; contact via site owner)"
MAX_BODY_BYTES = 8 * 1024 * 1024
_MAX_RETRIES_CAP = 3


class ProviderFetchError(Exception):
    """A provider request failed or returned unusable data. The message is safe to log and to show to operators."""

    def __init__(self, message: str, *, http_status: int | None = None):
        super().__init__(message)
        self.http_status = http_status


class NotModified(Exception):
    """Provider answered 304 to a conditional request."""


class _SameHostRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, host: str):
        self._host = host

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        p = urllib.parse.urlparse(newurl)
        if p.scheme != "https" or p.hostname != self._host:
            raise ProviderFetchError("redirect to a non-allow-listed host refused", http_status=code)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _check_url(url: str, allowed_hosts: frozenset[str]) -> str:
    p = urllib.parse.urlparse(url)
    if p.scheme != "https" or (p.hostname or "") not in allowed_hosts or p.username or p.password:
        raise ProviderFetchError("URL is not an allow-listed provider host")
    return p.hostname or ""


def fetch_json(
    url: str,
    *,
    allowed_hosts: frozenset[str],
    etag: str | None = None,
    timeout: float | None = None,
    max_retries: int | None = None,
    sleep=time.sleep,
    as_text: bool = False,
    user_agent: str | None = None,
    accept: str | None = None,
) -> tuple[object, str | None]:
    """GET ``url`` -> ``(parsed_json, etag)``; with ``as_text`` -> ``(text, etag)`` (official HTML calendars)."""
    st = get_settings()
    host = _check_url(url, allowed_hosts)
    timeout = timeout or st.events_http_timeout_seconds
    retries = min(max(0, st.events_http_max_retries if max_retries is None else max_retries), _MAX_RETRIES_CAP)
    opener = urllib.request.build_opener(_SameHostRedirect(host))
    last: ProviderFetchError | None = None
    for attempt in range(retries + 1):
        headers = {"User-Agent": user_agent or USER_AGENT, "Accept": accept or ("text/html" if as_text else "application/json")}
        if etag:
            headers["If-None-Match"] = etag
        req = urllib.request.Request(url, headers=headers, method="GET")
        retry_after = 0.0
        try:
            with opener.open(req, timeout=timeout) as r:
                raw = r.read(MAX_BODY_BYTES + 1)
                if len(raw) > MAX_BODY_BYTES:
                    raise ProviderFetchError("response too large")
                try:
                    decoded = raw.decode("utf-8-sig")
                    data = decoded if as_text else json.loads(decoded)
                except (UnicodeDecodeError, ValueError):
                    raise ProviderFetchError("invalid JSON in provider response", http_status=r.status) from None
                return data, r.headers.get("ETag")
        except urllib.error.HTTPError as e:
            if e.code == 304:
                raise NotModified() from None
            last = ProviderFetchError(f"HTTP {e.code}", http_status=e.code)
            if e.code in (401, 403):  # access restricted: never retry, never work around
                raise last from None
            if e.code == 429:
                try:
                    retry_after = min(float(e.headers.get("Retry-After", "0")), 5.0)
                except ValueError:
                    retry_after = 0.0
            if e.code not in (408, 425, 429, 500, 502, 503, 504):
                raise last from None
        except ProviderFetchError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = ProviderFetchError(f"network error: {type(e).__name__}")
        if attempt < retries:
            sleep(max(retry_after, min(0.5 * (2**attempt), 4.0) * (0.5 + random.random())))
    log.warning("provider request failed host=%s attempts=%d err=%s", host, retries + 1, last)
    raise last or ProviderFetchError("request failed")


# ───────────────────────── sanitising ─────────────────────────

_TAG = re.compile(r"<[^>]*>")
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean_text(val, max_len: int = 255) -> str | None:
    """Strip HTML tags/control characters from untrusted provider text. Returns None for empty values."""
    if val is None:
        return None
    s = _CTRL.sub(" ", _TAG.sub(" ", str(val)))
    s = re.sub(r"\s+", " ", s).strip()
    return s[:max_len] or None


def to_float(val) -> float | None:
    """Missing values stay None; never coerced to 0."""
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None


def iso_date(val) -> str | None:
    """Accepts 'YYYY-MM-DD' or a full ISO timestamp; returns the calendar date or None."""
    if not val or not isinstance(val, str) or len(val) < 10:
        return None
    try:
        return datetime.fromisoformat(val[:10]).date().isoformat()
    except ValueError:
        return None


# ───────────────────────── health tracking ─────────────────────────


@dataclass
class ProviderHealth:
    last_success: float | None = None
    last_failure: float | None = None
    last_error: str | None = None
    last_count: int = 0
    latest_data_ts: float | None = None
    consecutive_failures: int = 0


@dataclass
class _PendingLog:
    provider: str
    category: str
    ok: bool
    started_at: float
    duration_ms: int
    fetched: int
    error: str | None
    http_status: int | None
    data_ts: float | None


_health_lock = threading.Lock()
_health: dict[str, ProviderHealth] = {}
_pending: list[_PendingLog] = []


def get_health(name: str) -> ProviderHealth:
    with _health_lock:
        return _health.get(name) or ProviderHealth()


def record_result(name: str, category: str, *, ok: bool, started: float, fetched: int = 0, error: str | None = None,
                  http_status: int | None = None, data_ts: float | None = None) -> None:
    now = time.time()
    with _health_lock:
        h = _health.setdefault(name, ProviderHealth())
        if ok:
            h.last_success, h.last_count, h.consecutive_failures, h.last_error = now, fetched, 0, None
            if data_ts:
                h.latest_data_ts = data_ts
        else:
            h.last_failure, h.last_error = now, error
            h.consecutive_failures += 1
        _pending.append(_PendingLog(name, category, ok, started, int((now - started) * 1000), fetched, error, http_status, data_ts))
        del _pending[:-200]  # bounded if nobody drains


def drain_pending_logs() -> list[_PendingLog]:
    with _health_lock:
        out = list(_pending)
        _pending.clear()
    return out


def reset_health() -> None:
    with _health_lock:
        _health.clear()
        _pending.clear()


@dataclass
class EventProviderAdapter:
    """Common contract. Subclasses implement ``_pull`` and return normalised dict rows (the shape each calendar service expects)."""

    complementary = True  # keyless adapters are queried alongside each other; keyed fallbacks are not
    name: str = ""
    category: str = ""  # economic | earnings | ipo
    min_interval_seconds: int = 900
    _snap_at: float = field(default=0.0, repr=False)
    _snap: list[dict] | None = field(default=None, repr=False)
    _etag: str | None = field(default=None, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def is_configured(self) -> bool:  # enabled via settings; keyless so no credentials involved
        raise NotImplementedError

    def _pull(self, etag: str | None) -> tuple[list[dict], str | None, float | None]:
        """Return (rows, new_etag, latest_data_unix_ts). May raise NotModified / ProviderFetchError."""
        raise NotImplementedError

    def fetch_all(self, *, force: bool = False) -> list[dict]:
        """Rate-polite fetch: reuses the last snapshot within ``min_interval_seconds`` (also avoids duplicate concurrent pulls)."""
        with self._lock:
            now = time.monotonic()
            if self._snap is not None and not force and now - self._snap_at < self.min_interval_seconds:
                return self._snap
            started = time.time()
            try:
                rows, etag, data_ts = self._pull(self._etag)
            except NotModified:
                self._snap_at = now
                record_result(self.name, self.category, ok=True, started=started, fetched=len(self._snap or []))
                return self._snap or []
            except ProviderFetchError as e:
                record_result(self.name, self.category, ok=False, started=started, error=str(e), http_status=e.http_status)
                raise
            except Exception as e:  # parser bug / unexpected schema: surface as provider failure, keep serving stored data
                record_result(self.name, self.category, ok=False, started=started, error=f"unexpected response format ({type(e).__name__})")
                raise ProviderFetchError("unexpected response format") from e
            self._snap, self._snap_at, self._etag = rows, now, etag
            record_result(self.name, self.category, ok=True, started=started, fetched=len(rows), data_ts=data_ts)
            return rows


def utc_ts(dt: datetime) -> int:
    return int(dt.replace(tzinfo=UTC).timestamp()) if dt.tzinfo is None else int(dt.timestamp())
