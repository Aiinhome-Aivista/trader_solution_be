"""Economic calendar provider architecture (FMP + Finnhub).

Never fabricates economic releases, forecasts, or impact levels.
"""
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from datetime import UTC, datetime

from app.core.config import get_settings
from app.providers.events.base import ProviderFetchError
from app.providers.events.economic.central_banks import EcbCouncilCalendar, FedFomcCalendar
from app.providers.events.economic.official_releases import BeaReleaseCalendar, CensusReleaseCalendar, OnsReleaseCalendar
from app.providers.events.economic.showmytrades import ShowMyTradesEconomic
from app.providers.events.economic.tradingview import TradingViewEconomic

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

_REGION_MAP: dict[str, str] = {
    "US": "North America",
    "UNITED STATES": "North America",
    "CA": "North America",
    "CANADA": "North America",
    "MX": "North America",
    "UK": "Europe",
    "GB": "Europe",
    "UNITED KINGDOM": "Europe",
    "EU": "Europe",
    "EZ": "Europe",
    "EURO AREA": "Europe",
    "DE": "Europe",
    "GERMANY": "Europe",
    "FR": "Europe",
    "FRANCE": "Europe",
    "IT": "Europe",
    "ES": "Europe",
    "CH": "Europe",
    "SWITZERLAND": "Europe",
    "IN": "India",
    "INDIA": "India",
    "JP": "Asia-Pacific",
    "JAPAN": "Asia-Pacific",
    "CN": "Asia-Pacific",
    "CHINA": "Asia-Pacific",
    "AU": "Asia-Pacific",
    "AUSTRALIA": "Asia-Pacific",
    "KR": "Asia-Pacific",
    "SG": "Asia-Pacific",
    "NZ": "Asia-Pacific",
}


EconomicProviderError = ProviderFetchError  # one error type across keyed and keyless adapters


def country_to_region(country: str) -> str:
    return _REGION_MAP.get(country.strip().upper(), "Global / Other")


def classify_economic_category(event_name: str) -> str:
    low = event_name.lower()
    if "gdp" in low or "gross domestic product" in low:
        return "GDP"
    if "ppi" in low or "producer price" in low:
        return "PPI"
    if "cpi" in low or "inflation" in low or "consumer price" in low or "pce" in low:
        return "Inflation / CPI"
    if "interest rate" in low or "rate decision" in low or "fomc" in low or "monetary policy" in low:
        return "Interest Rate Decisions"
    if "speech" in low or "testifies" in low or "press conference" in low or "minutes" in low:
        return "Central Bank Speeches"
    if "unemployment" in low or "jobless" in low:
        return "Unemployment Rate"
    if "nonfarm" in low or "non-farm" in low or "payroll" in low or "employment" in low or "adp" in low:
        return "Employment / NFP"
    if "retail sales" in low:
        return "Retail Sales"
    if "pmi" in low or "purchasing managers" in low:
        return "PMI"
    if "confidence" in low or "sentiment" in low:
        return "Consumer Confidence"
    if "trade balance" in low or "exports" in low or "imports" in low:
        return "Trade Balance"
    if "manufacturing" in low or "industrial production" in low or "durable goods" in low or "factory" in low:
        return "Manufacturing Data"
    if "housing" in low or "home sales" in low or "building permits" in low or "mortgage" in low:
        return "Housing Data"
    return "Macro / Other"


def normalize_impact(raw: str | int | None) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip().lower()
    if s in ("high", "3"):
        return "High"
    if s in ("medium", "med", "2"):
        return "Medium"
    if s in ("low", "1"):
        return "Low"
    return None


def _fmt_val(val) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    return s if s else None


def _event_id(source: str, country: str, name: str, ts: int) -> str:
    return hashlib.sha256(f"{source}:{country}:{name}:{ts}".encode()).hexdigest()[:40]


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
                raise EconomicProviderError(f"HTTP {e.code}: provider endpoint requires higher plan or valid key") from e
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(0.35 * (attempt + 1))
                continue
            raise EconomicProviderError(f"HTTP {e.code}: {e.reason}") from e
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(0.25)
                continue
            raise EconomicProviderError(str(e)) from e
    raise EconomicProviderError(str(last_err or "Request failed"))


class BaseEconomicProvider(ABC):
    name: str

    @abstractmethod
    def is_configured(self) -> bool: ...

    @abstractmethod
    def fetch_events(self, from_date: str, to_date: str) -> list[dict]: ...


class FmpEconomicProvider(BaseEconomicProvider):
    name = "Financial Modeling Prep"
    _URL = "https://financialmodelingprep.com/stable/economic-calendar"

    def _key(self) -> str | None:
        sec = get_settings().fmp_api_key
        return sec.get_secret_value().strip() if sec else None

    def is_configured(self) -> bool:
        return bool(self._key())

    def _parse_ts(self, raw: str | None) -> int | None:
        if not raw:
            return None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                return int(datetime.strptime(raw[:19], fmt).replace(tzinfo=UTC).timestamp())
            except ValueError:
                continue
        try:
            return int(datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp())
        except Exception:
            return None

    def fetch_events(self, from_date: str, to_date: str) -> list[dict]:
        key = self._key()
        if not key:
            raise EconomicProviderError("FMP_API_KEY not configured")
        url = (
            f"{self._URL}?from={urllib.parse.quote(from_date)}"
            f"&to={urllib.parse.quote(to_date)}&apikey={urllib.parse.quote(key)}"
        )
        rows = _http_get_json(url, timeout=get_settings().news_timeout_seconds)
        now = int(time.time())
        out: list[dict] = []
        for x in rows or []:
            name = (x.get("event") or "").strip()
            country = (x.get("country") or "").strip() or "Global"
            ts = self._parse_ts(x.get("date"))
            if not name or ts is None:
                continue
            out.append({
                "providerEventId": _event_id(self.name, country, name, ts),
                "eventName": name,
                "country": country,
                "region": country_to_region(country),
                "currency": (x.get("currency") or "").strip() or None,
                "category": classify_economic_category(name),
                "impact": normalize_impact(x.get("impact")),
                "originalTimezone": "UTC",
                "timestamp": ts,
                "previousValue": _fmt_val(x.get("previous")),
                "forecastValue": _fmt_val(x.get("estimate")),
                "actualValue": _fmt_val(x.get("actual")),
                "unit": (x.get("unit") or "").strip() or None,
                "description": None,
                "source": self.name,
                "fetchedAt": now,
            })
        return out


class FinnhubEconomicProvider(BaseEconomicProvider):
    name = "Finnhub"
    _URL = "https://finnhub.io/api/v1/calendar/economic"

    def _key(self) -> str | None:
        sec = get_settings().finnhub_api_key
        return sec.get_secret_value().strip() if sec else None

    def is_configured(self) -> bool:
        return bool(self._key())

    def _parse_ts(self, raw: str | None) -> int | None:
        if not raw:
            return None
        try:
            return int(datetime.fromisoformat(raw.replace("Z", "+00:00")).replace(tzinfo=UTC).timestamp())
        except Exception:
            return None

    def fetch_events(self, from_date: str, to_date: str) -> list[dict]:
        key = self._key()
        if not key:
            raise EconomicProviderError("FINNHUB_API_KEY not configured")
        url = (
            f"{self._URL}?from={urllib.parse.quote(from_date)}"
            f"&to={urllib.parse.quote(to_date)}&token={urllib.parse.quote(key)}"
        )
        data = _http_get_json(url, timeout=get_settings().news_timeout_seconds)
        rows = (data or {}).get("economicCalendar") or []
        now = int(time.time())
        out: list[dict] = []
        for x in rows:
            name = (x.get("event") or "").strip()
            country = (x.get("country") or "").strip() or "Global"
            ts = self._parse_ts(x.get("time"))
            if not name or ts is None:
                continue
            out.append({
                "providerEventId": _event_id(self.name, country, name, ts),
                "eventName": name,
                "country": country,
                "region": country_to_region(country),
                "currency": (x.get("currency") or "").strip() or None,
                "category": classify_economic_category(name),
                "impact": normalize_impact(x.get("impact")),
                "originalTimezone": "UTC",
                "timestamp": ts,
                "previousValue": _fmt_val(x.get("prev")),
                "forecastValue": _fmt_val(x.get("estimate")),
                "actualValue": _fmt_val(x.get("actual")),
                "unit": (x.get("unit") or "").strip() or None,
                "description": None,
                "source": self.name,
                "fetchedAt": now,
            })
        return out


def collapse_all_day(items: list[dict]) -> list[dict]:
    """An official date-only meeting row is dropped when a timed row already covers the same decision (same country, day and
    category 'Interest Rate Decisions'): the timed row carries the time/forecast. The official row stays in stored history."""
    rate = "Interest Rate Decisions"
    timed = {(i["country"], i["timestamp"] // 86400) for i in items if not i.get("allDay") and i["category"] == rate}
    return [i for i in items if not (i.get("allDay") and i["category"] == rate and (i["country"], i["timestamp"] // 86400) in timed)]


class EconomicCalendarProvider:
    """Orchestrates licensed economic calendar providers with fallback and deduplication."""

    def __init__(self) -> None:
        self.adapters: list[BaseEconomicProvider] = [
            ShowMyTradesEconomic(),  # keyless, production-approved (see docs/event-provider-verification.md)
            TradingViewEconomic(),  # keyless complementary: provides historical actuals, forecasts & India coverage
            FedFomcCalendar(),  # official, public domain
            EcbCouncilCalendar(),  # official, reuse with attribution
            OnsReleaseCalendar(),  # OGL v3 with attribution
            CensusReleaseCalendar(),  # US federal, public domain
            BeaReleaseCalendar(),  # US federal, public domain
            FmpEconomicProvider(),
            FinnhubEconomicProvider(),
        ]

    def has_configured_provider(self) -> bool:
        return any(a.is_configured() for a in self.adapters)

    def _dedupe(self, items: list[dict]) -> list[dict]:
        seen: dict[str, dict] = {}
        out: list[dict] = []
        for it in items:
            key = f"{it['country'].lower()}:{it['eventName'].lower()}:{it['timestamp']}"
            existing = seen.get(key)
            if existing is not None:
                for field in ("actualValue", "forecastValue", "previousValue", "unit", "description", "sourceUrl"):
                    if not existing.get(field) and it.get(field):
                        existing[field] = it[field]
                continue
            seen[key] = it
            out.append(it)
        return out

    def fetch_events(self, from_date: str, to_date: str) -> tuple[list[dict], str, bool]:
        configured = [a for a in self.adapters if a.is_configured()]
        if not configured:
            return [], "None configured", False

        collected: list[dict] = []
        used_sources: list[str] = []
        last_err: Exception | None = None
        for adapter in configured:
            if not getattr(adapter, "complementary", False) and collected:
                continue  # keyed providers are only a fallback when the keyless ones returned nothing
            try:
                rows = adapter.fetch_events(from_date, to_date)
            except EconomicProviderError as e:
                last_err = e
                continue
            used_sources.append(adapter.name)
            collected.extend(rows)
        if not used_sources and last_err is not None:
            raise EconomicProviderError(str(last_err))
        return collapse_all_day(self._dedupe(collected)), ", ".join(used_sources) or "Financial Modeling Prep", True
