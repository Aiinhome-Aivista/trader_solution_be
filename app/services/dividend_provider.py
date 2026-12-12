"""Dividend calendar provider architecture (FMP + Finnhub + Yahoo Finance fallback).

Never fabricates missing dividend amounts, yields, or dates.
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from datetime import UTC, datetime

from app.core.config import get_settings
from app.services import market_service as ms
from app.services.market_catalog import ALL_REFS

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

_DIVIDEND_UNIVERSE = [
    "AAPL", "MSFT", "NVDA", "AVGO", "JNJ", "PG", "KO", "PEP", "XOM", "CVX",
    "JPM", "BAC", "V", "MA", "UNH", "HD", "MCD", "WMT", "COST", "ABBV",
    "PFE", "MRK", "VZ", "T", "IBM", "CSCO", "INTC",
    "RELIANCE.NS", "TCS.NS", "INFY.NS", "HDFCBANK.NS", "ICICIBANK.NS", "SBIN.NS",
]


class DividendProviderError(Exception):
    pass


def _to_float(val) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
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
                raise DividendProviderError(f"HTTP {e.code}: unauthorized or plan restricted") from e
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(0.35 * (attempt + 1))
                continue
            raise DividendProviderError(f"HTTP {e.code}: {e.reason}") from e
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(0.25)
                continue
            raise DividendProviderError(str(e)) from e
    raise DividendProviderError(str(last_err or "Request failed"))


class BaseDividendProvider(ABC):
    name: str

    @abstractmethod
    def is_configured(self) -> bool: ...

    @abstractmethod
    def fetch_dividends(self, from_date: str, to_date: str, symbol: str = "") -> list[dict]: ...


class FmpDividendProvider(BaseDividendProvider):
    name = "Financial Modeling Prep"
    _URL = "https://financialmodelingprep.com/stable/dividends-calendar"

    def _key(self) -> str | None:
        sec = get_settings().fmp_api_key
        return sec.get_secret_value().strip() if sec else None

    def is_configured(self) -> bool:
        return bool(self._key())

    def fetch_dividends(self, from_date: str, to_date: str, symbol: str = "") -> list[dict]:
        key = self._key()
        if not key:
            raise DividendProviderError("FMP_API_KEY not configured")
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
            ex_date = (x.get("date") or "").strip()[:10]
            if not sym or not ex_date:
                continue
            if needle and sym != needle:
                continue
            amt = _to_float(x.get("dividend")) or _to_float(x.get("adjDividend"))
            yld = _to_float(x.get("yield"))
            out.append({
                "symbol": sym,
                "companyName": sym,
                "exchange": None,
                "country": None,
                "sector": None,
                "dividendAmount": amt,
                "dividendYield": round(yld, 2) if yld is not None else None,
                "trailingYield": round(yld, 2) if yld is not None else None,
                "forwardYield": None,
                "exDividendDate": ex_date,
                "recordDate": (x.get("recordDate") or "").strip()[:10] or None,
                "paymentDate": (x.get("paymentDate") or "").strip()[:10] or None,
                "declarationDate": (x.get("declarationDate") or "").strip()[:10] or None,
                "frequency": (x.get("frequency") or "").strip() or None,
                "currency": None,
                "source": self.name,
                "fetchedAt": now,
            })
        return out


class FinnhubDividendProvider(BaseDividendProvider):
    name = "Finnhub"
    _URL = "https://finnhub.io/api/v1/stock/dividend"

    def _key(self) -> str | None:
        sec = get_settings().finnhub_api_key
        return sec.get_secret_value().strip() if sec else None

    def is_configured(self) -> bool:
        return bool(self._key())

    def fetch_dividends(self, from_date: str, to_date: str, symbol: str = "") -> list[dict]:
        key = self._key()
        if not key:
            raise DividendProviderError("FINNHUB_API_KEY not configured")
        if not symbol.strip():
            return []
        sym = symbol.strip().upper()
        url = (
            f"{self._URL}?symbol={urllib.parse.quote(sym)}"
            f"&from={urllib.parse.quote(from_date)}&to={urllib.parse.quote(to_date)}&token={urllib.parse.quote(key)}"
        )
        rows = _http_get_json(url, timeout=get_settings().news_timeout_seconds)
        now = int(time.time())
        out: list[dict] = []
        for x in rows or []:
            ex_date = (x.get("date") or "").strip()[:10]
            if not ex_date:
                continue
            out.append({
                "symbol": sym,
                "companyName": sym,
                "exchange": None,
                "country": None,
                "sector": None,
                "dividendAmount": _to_float(x.get("amount")) or _to_float(x.get("adjustedAmount")),
                "dividendYield": None,
                "trailingYield": None,
                "forwardYield": None,
                "exDividendDate": ex_date,
                "recordDate": (x.get("recordDate") or "").strip()[:10] or None,
                "paymentDate": (x.get("payDate") or "").strip()[:10] or None,
                "declarationDate": (x.get("declarationDate") or "").strip()[:10] or None,
                "frequency": (x.get("freq") or "").strip() or None,
                "currency": (x.get("currency") or "").strip() or None,
                "source": self.name,
                "fetchedAt": now,
            })
        return out


class YahooDividendProvider(BaseDividendProvider):
    name = "Yahoo Finance"
    _QUOTE = "https://query2.finance.yahoo.com/v7/finance/quote"

    def is_configured(self) -> bool:
        return get_settings().unlicensed_providers_allowed

    def fetch_dividends(self, from_date: str, to_date: str, symbol: str = "") -> list[dict]:
        syms = [symbol.strip().upper()] if symbol.strip() else _DIVIDEND_UNIVERSE
        joined = urllib.parse.quote(",".join(syms))
        try:
            data = json.loads(ms.provider._get_authed(f"{self._QUOTE}?symbols={joined}"))
        except Exception as e:
            raise DividendProviderError(str(e)) from e

        now = int(time.time())
        out: list[dict] = []
        for x in (data.get("quoteResponse") or {}).get("result", []):
            sym = (x.get("symbol") or "").strip().upper()
            div_ts = x.get("dividendDate")
            if not sym or not isinstance(div_ts, (int, float)) or div_ts <= 0:
                continue
            ex_date = datetime.fromtimestamp(div_ts, tz=UTC).strftime("%Y-%m-%d")
            t_rate = _to_float(x.get("trailingAnnualDividendRate"))
            f_rate = _to_float(x.get("dividendRate"))
            t_yld_raw = _to_float(x.get("trailingAnnualDividendYield"))
            f_yld_raw = _to_float(x.get("dividendYield"))

            trailing_yield = round(t_yld_raw * 100, 2) if t_yld_raw is not None else None
            forward_yield = round(f_yld_raw, 2) if f_yld_raw is not None else None
            best_yield = forward_yield if forward_yield is not None else trailing_yield
            amt = f_rate if f_rate is not None else t_rate
            ref = ALL_REFS.get(sym)

            out.append({
                "symbol": sym,
                "companyName": x.get("longName") or x.get("shortName") or sym,
                "exchange": x.get("fullExchangeName") or x.get("exchange") or (ref.exchange if ref else None),
                "country": ref.country if ref else None,
                "sector": ref.sector if ref else None,
                "dividendAmount": round(amt, 4) if amt is not None else None,
                "dividendYield": best_yield,
                "trailingYield": trailing_yield,
                "forwardYield": forward_yield,
                "exDividendDate": ex_date,
                "recordDate": None,
                "paymentDate": None,
                "declarationDate": None,
                "frequency": None,
                "currency": x.get("currency"),
                "source": self.name,
                "fetchedAt": now,
            })
        return out


class DividendCalendarProvider:
    """Orchestrates FMP, Finnhub, and Yahoo Finance dividend providers with fallback and dedupe."""

    def __init__(self) -> None:
        self.adapters: list[BaseDividendProvider] = [
            FmpDividendProvider(),
            FinnhubDividendProvider(),
            YahooDividendProvider(),
        ]

    def _dedupe(self, items: list[dict]) -> list[dict]:
        seen: set[str] = set()
        out: list[dict] = []
        for it in items:
            key = f"{it['symbol']}:{it['exDividendDate']}"
            if key in seen:
                continue
            seen.add(key)
            out.append(it)
        return out

    def fetch_dividends(self, from_date: str, to_date: str, symbol: str = "") -> tuple[list[dict], str]:
        collected: list[dict] = []
        used_sources: list[str] = []
        last_err: Exception | None = None
        for adapter in self.adapters:
            if not adapter.is_configured():
                continue
            try:
                rows = adapter.fetch_dividends(from_date, to_date, symbol=symbol)
                if rows:
                    collected.extend(rows)
                    used_sources.append(adapter.name)
                    break
            except DividendProviderError as e:
                last_err = e
                continue
        if not collected and last_err is not None:
            raise DividendProviderError(str(last_err))
        return self._dedupe(collected), ", ".join(used_sources) or "Yahoo Finance"
