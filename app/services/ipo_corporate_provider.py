"""IPO Calendar & Corporate Actions provider architecture.

Never fabricates IPOs, prices, statuses, or corporate actions.
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from datetime import UTC, datetime

from app.core.config import get_settings
from app.providers.events.base import ProviderFetchError
from app.providers.events.ipo._common import norm_name
from app.providers.events.ipo.ipos_markets import IposMarketsIpo
from app.providers.events.ipo.sec_edgar import SecEdgarIpo
from app.providers.events.ipo.xflot import XflotIpo
from app.services.market_catalog import ALL_REFS

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

_SPLIT_WATCH_SYMBOLS = [
    "AAPL", "NVDA", "TSLA", "AMZN", "GOOGL", "AVGO", "CMG", "WMT", "SMCI",
    "RELIANCE.NS", "TCS.NS", "INFY.NS", "HDFCBANK.NS", "SBIN.NS", "TATAMOTORS.NS",
]


EventProviderError = ProviderFetchError  # one error type across keyed and keyless adapters


def _to_float(val) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def normalize_ipo_status(raw: str | None) -> str | None:
    if not raw:
        return None
    s = raw.strip().lower()
    if s in ("expected", "upcoming", "filed"):
        return "Upcoming"
    if s in ("priced", "pricing"):
        return "Pricing"
    if s in ("listed", "recently listed", "completed"):
        return "Recently Listed"
    if s in ("postponed", "delayed"):
        return "Postponed"
    if s in ("withdrawn", "cancelled", "canceled"):
        return "Withdrawn"
    return None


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
                raise EventProviderError(f"HTTP {e.code}: unauthorized or plan restricted") from e
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(0.35 * (attempt + 1))
                continue
            raise EventProviderError(f"HTTP {e.code}: {e.reason}") from e
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(0.25)
                continue
            raise EventProviderError(str(e)) from e
    raise EventProviderError(str(last_err or "Request failed"))


# ───────────────────────── IPO Providers ─────────────────────────


class BaseIpoProvider(ABC):
    name: str

    @abstractmethod
    def is_configured(self) -> bool: ...

    @abstractmethod
    def fetch_ipos(self, from_date: str, to_date: str) -> list[dict]: ...


class FinnhubIpoProvider(BaseIpoProvider):
    name = "Finnhub"
    _URL = "https://finnhub.io/api/v1/calendar/ipo"

    def _key(self) -> str | None:
        sec = get_settings().finnhub_api_key
        return sec.get_secret_value().strip() if sec else None

    def is_configured(self) -> bool:
        return bool(self._key())

    def fetch_ipos(self, from_date: str, to_date: str) -> list[dict]:
        key = self._key()
        if not key:
            raise EventProviderError("FINNHUB_API_KEY not configured")
        url = (
            f"{self._URL}?from={urllib.parse.quote(from_date)}"
            f"&to={urllib.parse.quote(to_date)}&token={urllib.parse.quote(key)}"
        )
        data = _http_get_json(url, timeout=get_settings().news_timeout_seconds)
        rows = (data or {}).get("ipoCalendar") or []
        now = int(time.time())
        out: list[dict] = []
        for x in rows:
            name = (x.get("name") or "").strip()
            if not name:
                continue
            status = normalize_ipo_status(x.get("status"))
            price_str = (str(x.get("price") or "")).strip() or None
            final_price = _to_float(price_str) if status in ("Pricing", "Recently Listed") and price_str and "-" not in price_str else None
            out.append({
                "companyName": name,
                "description": None,
                "symbol": (x.get("symbol") or "").strip().upper() or None,
                "exchange": (x.get("exchange") or "").strip() or None,
                "country": None,
                "industry": None,
                "expectedDate": (x.get("date") or "").strip()[:10] or None,
                "priceRange": price_str,
                "finalPrice": final_price,
                "sharesOffered": _to_float(x.get("numberOfShares")),
                "dealSize": _to_float(x.get("totalSharesValue")),
                "status": status,
                "source": self.name,
                "fetchedAt": now,
            })
        return out


class FmpIpoProvider(BaseIpoProvider):
    name = "Financial Modeling Prep"
    _URL = "https://financialmodelingprep.com/stable/ipos-calendar"

    def _key(self) -> str | None:
        sec = get_settings().fmp_api_key
        return sec.get_secret_value().strip() if sec else None

    def is_configured(self) -> bool:
        return bool(self._key())

    def fetch_ipos(self, from_date: str, to_date: str) -> list[dict]:
        key = self._key()
        if not key:
            raise EventProviderError("FMP_API_KEY not configured")
        url = (
            f"{self._URL}?from={urllib.parse.quote(from_date)}"
            f"&to={urllib.parse.quote(to_date)}&apikey={urllib.parse.quote(key)}"
        )
        rows = _http_get_json(url, timeout=get_settings().news_timeout_seconds)
        now = int(time.time())
        out: list[dict] = []
        for x in rows or []:
            name = (x.get("company") or x.get("symbol") or "").strip()
            if not name:
                continue
            out.append({
                "companyName": name,
                "description": None,
                "symbol": (x.get("symbol") or "").strip().upper() or None,
                "exchange": (x.get("exchange") or "").strip() or None,
                "country": None,
                "industry": None,
                "expectedDate": (x.get("date") or "").strip()[:10] or None,
                "priceRange": (x.get("priceRange") or "").strip() or None,
                "finalPrice": None,
                "sharesOffered": _to_float(x.get("shares")),
                "dealSize": _to_float(x.get("marketCap")),
                "status": normalize_ipo_status(x.get("actions")),
                "source": self.name,
                "fetchedAt": now,
            })
        return out


_PRIORITY = {"IPOs.markets": 0, "Xflot": 1}  # earlier = preferred for facts (official-source dataset first)


def ipo_dedupe_key(r: dict) -> str:
    """Deterministic cross-provider identity: normalised company name + country + anchor date (open, else listing/expected)."""
    return f"ipo|{(r.get('country') or '').lower()}|{norm_name(r['companyName'])}|{r.get('openDate') or r.get('expectedDate') or ''}"


def merge_ipo_rows(rows: list[dict]) -> list[dict]:
    """Collapse the same IPO reported by several providers into one row, keeping each original row under ``_parts``.

    Facts come from the highest-priority provider; gaps are filled from the others. GMP is only ever taken from a
    provider that supplied it and keeps its ``unofficial`` classification. Nothing is invented."""
    groups: dict[str, list[dict]] = {}
    by_symbol: dict[str, str] = {}
    for r in rows:
        key = ipo_dedupe_key(r)
        sym_key = f"{(r.get('symbol') or '').upper()}|{r.get('openDate') or r.get('expectedDate') or ''}" if r.get("symbol") else None
        if key not in groups and sym_key and sym_key in by_symbol:
            key = by_symbol[sym_key]
        groups.setdefault(key, []).append(r)
        if sym_key:
            by_symbol.setdefault(sym_key, key)
    merged: list[dict] = []
    for key, parts in groups.items():
        parts.sort(key=lambda x: _PRIORITY.get(x["source"], 9))
        base = dict(parts[0])
        for other in parts[1:]:
            for k, v in other.items():
                if k in ("source", "fetchedAt", "providerEventId"):
                    continue
                if base.get(k) in (None, "") and v not in (None, ""):
                    base[k] = v
        base["sources"] = [p["source"] for p in parts]
        base["source"] = " + ".join(base["sources"])
        base["fetchedAt"] = max(p["fetchedAt"] for p in parts)
        base["dedupeKey"] = key
        base["_parts"] = [dict(p, dedupeKey=key) for p in parts]
        merged.append(base)
    return merged


class IpoCalendarProvider:
    def __init__(self) -> None:
        self.adapters: list[BaseIpoProvider] = [IposMarketsIpo(), XflotIpo(), SecEdgarIpo(), FinnhubIpoProvider(), FmpIpoProvider()]

    def fetch_ipos(self, from_date: str, to_date: str) -> tuple[list[dict], str, bool]:
        """Query every enabled adapter (keyless providers complement each other); fail only if all of them fail."""
        configured = [a for a in self.adapters if a.is_configured()]
        if not configured:
            return [], "None configured", False
        collected: list[dict] = []
        used: list[str] = []
        last_err: Exception | None = None
        for adapter in configured:
            try:
                rows = adapter.fetch_ipos(from_date, to_date)
            except EventProviderError as e:
                last_err = e
                continue
            used.append(adapter.name)
            collected.extend(rows)
        if not used and last_err is not None:
            raise EventProviderError(str(last_err))
        # Regulatory filings are discovery records, never merged into (or mistaken for) confirmed IPO rows.
        filings = [r for r in collected if r.get("recordType") == "regulatory_filing_detected"]
        confirmed = [r for r in collected if r.get("recordType") != "regulatory_filing_detected"]
        merged = merge_ipo_rows(confirmed)
        for f in filings:
            f["sources"] = [f["source"]]
            f["dedupeKey"] = f["providerEventId"]
            merged.append(f)
        return merged, ", ".join(used) or "Finnhub", True


# ───────────────────── Corporate Actions Providers ─────────────────────


class BaseCorporateActionsProvider(ABC):
    name: str

    @abstractmethod
    def is_configured(self) -> bool: ...

    @abstractmethod
    def fetch_actions(self, from_date: str, to_date: str, symbol: str = "") -> list[dict]: ...


class FmpCorporateActionsProvider(BaseCorporateActionsProvider):
    name = "Financial Modeling Prep"
    _SPLITS = "https://financialmodelingprep.com/stable/splits-calendar"
    _MA = "https://financialmodelingprep.com/stable/mergers-acquisitions-latest"

    def _key(self) -> str | None:
        sec = get_settings().fmp_api_key
        return sec.get_secret_value().strip() if sec else None

    def is_configured(self) -> bool:
        return bool(self._key())

    def fetch_actions(self, from_date: str, to_date: str, symbol: str = "") -> list[dict]:
        key = self._key()
        if not key:
            raise EventProviderError("FMP_API_KEY not configured")
        now = int(time.time())
        needle = symbol.strip().upper()
        out: list[dict] = []

        split_url = (
            f"{self._SPLITS}?from={urllib.parse.quote(from_date)}"
            f"&to={urllib.parse.quote(to_date)}&apikey={urllib.parse.quote(key)}"
        )
        for x in _http_get_json(split_url, timeout=get_settings().news_timeout_seconds) or []:
            sym = (x.get("symbol") or "").strip().upper()
            eff = (x.get("date") or "").strip()[:10]
            if not sym or not eff or (needle and sym != needle):
                continue
            num = _to_float(x.get("numerator")) or 1.0
            den = _to_float(x.get("denominator")) or 1.0
            action_type = "Reverse Stock Splits" if num < den else "Stock Splits"
            ref = ALL_REFS.get(sym)
            out.append({
                "symbol": sym,
                "companyName": sym,
                "exchange": ref.exchange if ref else None,
                "country": ref.country if ref else None,
                "actionType": action_type,
                "announcementDate": None,
                "effectiveDate": eff,
                "description": f"{int(num)}:{int(den)} stock split",
                "status": "Completed" if eff <= datetime.now(UTC).date().isoformat() else "Scheduled",
                "source": self.name,
                "fetchedAt": now,
            })

        try:
            ma_url = f"{self._MA}?page=0&limit=30&apikey={urllib.parse.quote(key)}"
            for x in _http_get_json(ma_url, timeout=get_settings().news_timeout_seconds) or []:
                sym = (x.get("symbol") or "").strip().upper()
                eff = (x.get("transactionDate") or x.get("acceptedDate") or "").strip()[:10]
                if not sym or not eff or (needle and sym != needle):
                    continue
                target = x.get("targetedCompanyName") or ""
                acq = x.get("companyName") or sym
                out.append({
                    "symbol": sym,
                    "companyName": acq,
                    "exchange": None,
                    "country": None,
                    "actionType": "Mergers & Acquisitions",
                    "announcementDate": (x.get("acceptedDate") or "").strip()[:10] or None,
                    "effectiveDate": eff,
                    "description": f"{acq} acquisition of {target}".strip(),
                    "status": "Announced",
                    "source": self.name,
                    "fetchedAt": now,
                })
        except EventProviderError:
            pass

        return out


class YahooSplitsProvider(BaseCorporateActionsProvider):
    name = "Yahoo Finance"
    _CHART = "https://query2.finance.yahoo.com/v8/finance/chart/"

    def is_configured(self) -> bool:
        return True

    def fetch_actions(self, from_date: str, to_date: str, symbol: str = "") -> list[dict]:
        syms = [symbol.strip().upper()] if symbol.strip() else _SPLIT_WATCH_SYMBOLS
        now = int(time.time())
        today_iso = datetime.now(UTC).date().isoformat()
        out: list[dict] = []

        for sym in syms:
            url = f"{self._CHART}{urllib.parse.quote(sym)}?events=splits&range=2y&interval=1d"
            try:
                data = _http_get_json(url, timeout=get_settings().news_timeout_seconds, retries=0)
            except EventProviderError:
                continue
            res = ((data.get("chart") or {}).get("result") or [None])[0]
            if not res:
                continue
            meta = res.get("meta") or {}
            splits = (res.get("events") or {}).get("splits") or {}
            ref = ALL_REFS.get(sym)
            for s in splits.values():
                ts = s.get("date")
                if not isinstance(ts, (int, float)):
                    continue
                eff = datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d")
                num = _to_float(s.get("numerator")) or 1.0
                den = _to_float(s.get("denominator")) or 1.0
                ratio = s.get("splitRatio") or f"{int(num)}:{int(den)}"
                action_type = "Reverse Stock Splits" if num < den else "Stock Splits"
                out.append({
                    "symbol": sym,
                    "companyName": meta.get("longName") or meta.get("shortName") or sym,
                    "exchange": meta.get("fullExchangeName") or (ref.exchange if ref else None),
                    "country": ref.country if ref else None,
                    "actionType": action_type,
                    "announcementDate": None,
                    "effectiveDate": eff,
                    "description": f"{ratio} stock split",
                    "status": "Completed" if eff <= today_iso else "Scheduled",
                    "source": self.name,
                    "fetchedAt": now,
                })
        return out


class CorporateActionsProvider:
    def __init__(self) -> None:
        self.adapters: list[BaseCorporateActionsProvider] = [
            FmpCorporateActionsProvider(),
            YahooSplitsProvider(),
        ]

    def _dedupe(self, items: list[dict]) -> list[dict]:
        seen: set[str] = set()
        out: list[dict] = []
        for it in items:
            key = f"{it['symbol']}:{it['actionType']}:{it.get('effectiveDate') or ''}"
            if key in seen:
                continue
            seen.add(key)
            out.append(it)
        return out

    def fetch_actions(self, from_date: str, to_date: str, symbol: str = "") -> tuple[list[dict], str]:
        collected: list[dict] = []
        used: list[str] = []
        last_err: Exception | None = None
        for adapter in self.adapters:
            if not adapter.is_configured():
                continue
            try:
                rows = adapter.fetch_actions(from_date, to_date, symbol=symbol)
                if rows:
                    collected.extend(rows)
                    used.append(adapter.name)
                    break
            except EventProviderError as e:
                last_err = e
                continue
        if not collected and last_err is not None:
            raise EventProviderError(str(last_err))
        return self._dedupe(collected), ", ".join(used) or "Yahoo Finance"
