"""Earnings calendar provider architecture (Finnhub + Financial Modeling Prep).

Never fabricates missing estimates or reported values.
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod

from app.core.config import get_settings

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


class EarningsProviderError(Exception):
    pass


def normalize_timing(raw: str | None) -> str | None:
    if not raw:
        return None
    s = raw.strip().lower()
    if s in ("bmo", "before market open", "pre-market"):
        return "BMO"
    if s in ("amc", "after market close", "post-market"):
        return "AMC"
    if s in ("dmh", "during market hours"):
        return "DMH"
    return raw.strip().upper()[:16] or None


def _to_float(val) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def compute_surprise(actual: float | None, estimate: float | None) -> tuple[float | None, float | None]:
    """Compute (surprise_diff, surprise_pct) only when both actual and estimate exist.

    Does not assume missing estimates are zero. Returns None for surprise_pct if estimate == 0.
    """
    if actual is None or estimate is None:
        return None, None
    diff = round(actual - estimate, 4)
    pct = round((diff / abs(estimate)) * 100, 2) if estimate != 0 else None
    return diff, pct


def _http_get_json(url: str, timeout: float = 10.0, retries: int = 1):
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (401, 403):
                raise EarningsProviderError(f"HTTP {e.code}: unauthorized or plan restricted") from e
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(0.35 * (attempt + 1))
                continue
            raise EarningsProviderError(f"HTTP {e.code}: {e.reason}") from e
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(0.25)
                continue
            raise EarningsProviderError(str(e)) from e
    raise EarningsProviderError(str(last_err or "Request failed"))


class BaseEarningsProvider(ABC):
    name: str

    @abstractmethod
    def is_configured(self) -> bool: ...

    @abstractmethod
    def fetch_earnings(self, from_date: str, to_date: str, symbol: str = "") -> list[dict]: ...


class FinnhubEarningsProvider(BaseEarningsProvider):
    name = "Finnhub"
    _URL = "https://finnhub.io/api/v1/calendar/earnings"

    def _key(self) -> str | None:
        sec = get_settings().finnhub_api_key
        return sec.get_secret_value().strip() if sec else None

    def is_configured(self) -> bool:
        return bool(self._key())

    def fetch_earnings(self, from_date: str, to_date: str, symbol: str = "") -> list[dict]:
        key = self._key()
        if not key:
            raise EarningsProviderError("FINNHUB_API_KEY not configured")
        url = (
            f"{self._URL}?from={urllib.parse.quote(from_date)}"
            f"&to={urllib.parse.quote(to_date)}&token={urllib.parse.quote(key)}"
        )
        if symbol.strip():
            url += f"&symbol={urllib.parse.quote(symbol.strip().upper())}"
        data = _http_get_json(url, timeout=get_settings().news_timeout_seconds)
        rows = (data or {}).get("earningsCalendar") or []
        now = int(time.time())
        out: list[dict] = []
        for x in rows:
            sym = (x.get("symbol") or "").strip().upper()
            r_date = (x.get("date") or "").strip()[:10]
            if not sym or not r_date:
                continue
            est_eps = _to_float(x.get("epsEstimate"))
            act_eps = _to_float(x.get("epsActual"))
            est_rev = _to_float(x.get("revenueEstimate"))
            act_rev = _to_float(x.get("revenueActual"))
            out.append({
                "symbol": sym,
                "companyName": sym,
                "exchange": None,
                "country": None,
                "sector": None,
                "reportDate": r_date,
                "timing": normalize_timing(x.get("hour")),
                "estimatedEps": est_eps,
                "reportedEps": act_eps,
                "estimatedRevenue": est_rev,
                "reportedRevenue": act_rev,
                "currency": None,
                "source": self.name,
                "fetchedAt": now,
            })
        return out


class FmpEarningsProvider(BaseEarningsProvider):
    name = "Financial Modeling Prep"
    _URL = "https://financialmodelingprep.com/stable/earnings-calendar"

    def _key(self) -> str | None:
        sec = get_settings().fmp_api_key
        return sec.get_secret_value().strip() if sec else None

    def is_configured(self) -> bool:
        return bool(self._key())

    def fetch_earnings(self, from_date: str, to_date: str, symbol: str = "") -> list[dict]:
        key = self._key()
        if not key:
            raise EarningsProviderError("FMP_API_KEY not configured")
        url = (
            f"{self._URL}?from={urllib.parse.quote(from_date)}"
            f"&to={urllib.parse.quote(to_date)}&apikey={urllib.parse.quote(key)}"
        )
        rows = _http_get_json(url, timeout=get_settings().news_timeout_seconds)
        now = int(time.time())
        needle = symbol.strip().upper()
        out: list[dict] = []
        for x in rows or []:
            sym = (x.get("symbol") or "").strip().upper()
            r_date = (x.get("date") or "").strip()[:10]
            if not sym or not r_date:
                continue
            if needle and sym != needle:
                continue
            est_eps = _to_float(x.get("epsEstimated"))
            act_eps = _to_float(x.get("eps"))
            est_rev = _to_float(x.get("revenueEstimated"))
            act_rev = _to_float(x.get("revenue"))
            out.append({
                "symbol": sym,
                "companyName": sym,
                "exchange": None,
                "country": None,
                "sector": None,
                "reportDate": r_date,
                "timing": normalize_timing(x.get("time")),
                "estimatedEps": est_eps,
                "reportedEps": act_eps,
                "estimatedRevenue": est_rev,
                "reportedRevenue": act_rev,
                "currency": None,
                "source": self.name,
                "fetchedAt": now,
            })
        return out


class EarningsCalendarProvider:
    """Orchestrates Finnhub & FMP earnings calendar providers with fallback and deduplication."""

    def __init__(self) -> None:
        self.adapters: list[BaseEarningsProvider] = [
            FinnhubEarningsProvider(),
            FmpEarningsProvider(),
        ]

    def _dedupe(self, items: list[dict]) -> list[dict]:
        seen: set[str] = set()
        out: list[dict] = []
        for it in items:
            key = f"{it['symbol']}:{it['reportDate']}"
            if key in seen:
                continue
            seen.add(key)
            out.append(it)
        return out

    def fetch_earnings(self, from_date: str, to_date: str, symbol: str = "") -> tuple[list[dict], str, bool]:
        configured = [a for a in self.adapters if a.is_configured()]
        if not configured:
            return [], "None configured", False

        collected: list[dict] = []
        used_sources: list[str] = []
        last_err: Exception | None = None
        for adapter in configured:
            try:
                rows = adapter.fetch_earnings(from_date, to_date, symbol=symbol)
                used_sources.append(adapter.name)
                collected.extend(rows)
                if rows:
                    break
            except EarningsProviderError as e:
                last_err = e
                continue

        if not used_sources and last_err is not None:
            raise EarningsProviderError(str(last_err))
        return self._dedupe(collected), ", ".join(used_sources) or "Finnhub", True
