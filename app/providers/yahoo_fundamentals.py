"""Company fundamentals from Yahoo Finance's unofficial endpoints (no API key).

quoteSummary needs a cookie + "crumb" handshake; both are cached and refreshed once when Yahoo rejects them.
Unofficial and best-effort: fields can be missing or renamed, so every consumer must tolerate None.
"""

import threading
import time
from datetime import UTC, datetime

import httpx

_UA = {"User-Agent": "Mozilla/5.0 (compatible; TradersSolution/0.1)"}
_SUMMARY = "https://query2.finance.yahoo.com/v10/finance/quoteSummary/"
_SERIES = "https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/"
_MODULES = "price,assetProfile,summaryDetail,defaultKeyStatistics,financialData,recommendationTrend"
SERIES_TYPES = {
    "revenue_q": "quarterlyOperatingRevenue",
    "gross_q": "quarterlyGrossProfit",
    "op_income_q": "quarterlyOperatingIncome",
    "net_income_q": "quarterlyNetIncome",
    "revenue_y": "annualOperatingRevenue",
    "net_income_y": "annualNetIncome",
    "fcf_y": "annualFreeCashFlow",
}
_CRUMB_TTL = 6 * 3600


class FundamentalsError(Exception):
    """Provider unreachable or answered unexpectedly."""


class SymbolNotFound(FundamentalsError):
    pass


def _raw(v):
    """Yahoo wraps numbers as {"raw": 1.2, "fmt": "1.2"}; empty {} means no value."""
    if isinstance(v, dict):
        return v.get("raw") if "raw" in v else None
    return v


def _flat(module: dict | None) -> dict:
    return {k: _raw(v) for k, v in (module or {}).items() if not isinstance(v, list)}


class YahooFundamentals:
    def __init__(self, transport: httpx.BaseTransport | None = None, timeout: float = 15.0):
        self._http = httpx.Client(headers=_UA, timeout=timeout, follow_redirects=True, transport=transport)
        self._crumb: str | None = None
        self._crumb_at = 0.0
        self._lock = threading.Lock()

    def _get_crumb(self, force: bool = False) -> str:
        with self._lock:
            if self._crumb and not force and time.time() - self._crumb_at < _CRUMB_TTL:
                return self._crumb
            try:
                self._http.get("https://fc.yahoo.com")  # sets the session cookie; its own status is irrelevant
                r = self._http.get("https://query1.finance.yahoo.com/v1/test/getcrumb")
            except httpx.HTTPError as e:
                raise FundamentalsError(f"crumb: {type(e).__name__}") from None
            if r.status_code != 200 or not r.text or "<" in r.text:
                raise FundamentalsError(f"crumb: HTTP {r.status_code}")
            self._crumb, self._crumb_at = r.text.strip(), time.time()
            return self._crumb

    def _summary(self, symbol: str, modules: str) -> dict:
        for attempt in (0, 1):
            crumb = self._get_crumb(force=attempt == 1)
            try:
                r = self._http.get(_SUMMARY + symbol, params={"modules": modules, "crumb": crumb})
            except httpx.HTTPError as e:
                raise FundamentalsError(f"summary: {type(e).__name__}") from None
            if r.status_code in (401, 403) and attempt == 0:
                continue  # stale crumb: refresh once
            if r.status_code == 404:
                raise SymbolNotFound(symbol)
            if r.status_code != 200:
                raise FundamentalsError(f"summary: HTTP {r.status_code}")
            res = (r.json().get("quoteSummary") or {}).get("result")
            if not res:
                raise SymbolNotFound(symbol)
            return res[0]
        raise FundamentalsError("summary: crumb rejected")

    def _series(self, symbol: str) -> dict[str, list[dict]]:
        try:
            r = self._http.get(
                _SERIES + symbol,
                params={"type": ",".join(SERIES_TYPES.values()), "period1": 1577836800, "period2": int(datetime.now(UTC).timestamp())},
            )
        except httpx.HTTPError:
            return {}
        if r.status_code != 200:
            return {}
        by_type = {}
        for x in (r.json().get("timeseries") or {}).get("result") or []:
            t = (x.get("meta") or {}).get("type", [None])[0]
            by_type[t] = [
                {"date": p["asOfDate"], "value": _raw(p.get("reportedValue"))} for p in (x.get(t) or []) if p and p.get("reportedValue")
            ]
        return {k: sorted(by_type.get(v, []), key=lambda p: p["date"]) for k, v in SERIES_TYPES.items()}

    def company(self, symbol: str) -> dict:
        """Everything the research note needs for one symbol."""
        res = self._summary(symbol, _MODULES)
        trend = ((res.get("recommendationTrend") or {}).get("trend") or [{}])[0]
        return {
            "symbol": symbol,
            "price": _flat(res.get("price")),
            "profile": _flat(res.get("assetProfile")),
            "summary": _flat(res.get("summaryDetail")),
            "stats": _flat(res.get("defaultKeyStatistics")),
            "fin": _flat(res.get("financialData")),
            "reco": {k: trend.get(k) for k in ("strongBuy", "buy", "hold", "sell", "strongSell")} if trend else {},
            "series": self._series(symbol),
        }

    def peer_stats(self, symbol: str) -> dict | None:
        """Lighter fetch for peers: valuation and quality metrics only. None when the peer cannot be read."""
        try:
            res = self._summary(symbol, "price,assetProfile,summaryDetail,defaultKeyStatistics,financialData")
        except FundamentalsError:
            return None
        return {
            "symbol": symbol,
            "price": _flat(res.get("price")),
            "profile": _flat(res.get("assetProfile")),
            "summary": _flat(res.get("summaryDetail")),
            "stats": _flat(res.get("defaultKeyStatistics")),
            "fin": _flat(res.get("financialData")),
        }
