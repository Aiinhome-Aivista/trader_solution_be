"""Unified market-data provider abstraction and Yahoo Finance implementation.

Unofficial and best-effort: data may be delayed and upstream endpoints can throttle.
All responses carry dataKind ('live' | 'delayed' | 'historical' | 'demo') and source
so the UI never misrepresents delayed or unavailable data.
"""
import http.cookiejar
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Protocol
from zoneinfo import ZoneInfo

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
_CHART = "https://query2.finance.yahoo.com/v8/finance/chart/"
_QUOTE = "https://query2.finance.yahoo.com/v7/finance/quote"
_OPTIONS = "https://query2.finance.yahoo.com/v7/finance/options/"
_NEWS = "https://feeds.finance.yahoo.com/rss/2.0/headline"
_SEARCH = "https://query2.finance.yahoo.com/v1/finance/search"

CANDLE_RANGES = {
    "5m": ("5d", "5m"),
    "15m": ("1mo", "15m"),
    "1h": ("6mo", "60m"),
    "1D": ("1y", "1d"),
    "1W": ("5y", "1wk"),
    "1M": ("10y", "1mo"),
}
INTRADAY = {"5m", "15m", "1h"}


def _local_shift(meta: dict):
    """Function ts -> seconds to add so a UTC timestamp reads as the exchange's local wall clock."""
    name = meta.get("exchangeTimezoneName")
    try:
        tz = ZoneInfo(name) if name else None
    except Exception:
        tz = None
    if tz is None:
        tz = timezone(timedelta(seconds=int(meta.get("gmtoffset") or 0)))
    return lambda ts: int(datetime.fromtimestamp(ts, UTC).astimezone(tz).utcoffset().total_seconds())


class UpstreamError(Exception):
    pass


class MarketDataProvider(Protocol):
    name: str
    data_kind: str

    def get_quotes_with_spark(self, symbols: list[str]) -> list[dict]: ...
    def get_batch_quotes(self, symbols: list[str]) -> dict[str, dict]: ...
    def get_candles(self, symbol: str, tf: str) -> list[dict]: ...
    def get_news(self, symbols: list[str], limit: int = 12) -> list[dict]: ...
    def search(self, q: str, limit: int = 8) -> list[dict]: ...
    def get_options_chain(self, underlying: str, expiration: int | None = None) -> dict: ...


class YahooFinanceProvider:
    name = "Yahoo Finance"
    data_kind = "delayed"

    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, object]] = {}
        self._lock = threading.Lock()
        self._crumb_lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=24)
        self._cj = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._cj))
        self._opener.addheaders = [("User-Agent", _UA)]
        self._crumb: str | None = None
        self._crumb_at: float = 0.0

    def _cached(self, key: str, ttl: float, fn):
        now = time.time()
        with self._lock:
            hit = self._cache.get(key)
            if hit and now - hit[0] < ttl:
                return hit[1]
        val = fn()
        if val is None or val == {}:
            return val
        with self._lock:
            if len(self._cache) > 800:
                self._cache.clear()
            self._cache[key] = (now, val)
        return val

    def _get(self, url: str) -> bytes:
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.read()
        except Exception as e:
            raise UpstreamError(str(e)) from e

    def _ensure_crumb(self, force: bool = False) -> str:
        with self._crumb_lock:
            if not force and self._crumb and time.time() - self._crumb_at < 1800:
                return self._crumb
            try:
                try:
                    self._opener.open("https://fc.yahoo.com", timeout=8)
                except Exception:
                    pass
                crumb = (
                    self._opener.open("https://query2.finance.yahoo.com/v1/test/getcrumb", timeout=8)
                    .read()
                    .decode()
                    .strip()
                )
                if not crumb or "<" in crumb:
                    raise UpstreamError("Failed to obtain Yahoo Finance crumb")
                self._crumb = crumb
                self._crumb_at = time.time()
                return crumb
            except UpstreamError:
                raise
            except Exception as e:
                raise UpstreamError(str(e)) from e

    def _get_authed(self, url: str) -> bytes:
        for attempt in range(2):
            crumb = self._ensure_crumb(force=attempt == 1)
            sep = "&" if "?" in url else "?"
            full = f"{url}{sep}crumb={urllib.parse.quote(crumb)}"
            try:
                with self._opener.open(full, timeout=12) as r:
                    return r.read()
            except urllib.error.HTTPError as e:
                if e.code in (401, 403) and attempt == 0:
                    continue
                raise UpstreamError(str(e)) from e
            except Exception as e:
                raise UpstreamError(str(e)) from e
        raise UpstreamError("Yahoo Finance authentication failed")

    def _chart(self, symbol: str, rng: str, interval: str) -> dict:
        url = f"{_CHART}{urllib.parse.quote(symbol)}?range={rng}&interval={interval}"
        data = json.loads(self._get(url))
        res = (data.get("chart") or {}).get("result")
        if not res:
            raise UpstreamError(f"No data for {symbol}")
        return res[0]

    def _quote_spark_one(self, symbol: str) -> dict | None:
        def load():
            try:
                r = self._chart(symbol, "1d", "15m")
            except UpstreamError:
                return None
            m = r["meta"]
            price = m.get("regularMarketPrice")
            prev = m.get("chartPreviousClose") or m.get("previousClose")
            if price is None or not prev:
                return None
            closes = [c for c in (r.get("indicators", {}).get("quote") or [{}])[0].get("close", []) if c is not None]
            return {
                "symbol": symbol,
                "name": m.get("longName") or m.get("shortName") or symbol,
                "price": price,
                "prevClose": prev,
                "change": price - prev,
                "changePct": (price - prev) / prev * 100,
                "volume": m.get("regularMarketVolume") or 0,
                "dayHigh": m.get("regularMarketDayHigh"),
                "dayLow": m.get("regularMarketDayLow"),
                "high52": m.get("fiftyTwoWeekHigh"),
                "low52": m.get("fiftyTwoWeekLow"),
                "currency": m.get("currency"),
                "exchange": m.get("fullExchangeName"),
                "asOf": m.get("regularMarketTime"),
                "spark": closes,
            }

        return self._cached(f"q:{symbol}", 20, load)

    def get_quotes_with_spark(self, symbols: list[str]) -> list[dict]:
        out = list(self._pool.map(self._quote_spark_one, symbols))
        return [q for q in out if q]

    def _fetch_batch_chunk(self, chunk: list[str]) -> dict[str, dict]:
        joined = urllib.parse.quote(",".join(chunk))
        data = json.loads(self._get_authed(f"{_QUOTE}?symbols={joined}"))
        out: dict[str, dict] = {}
        for x in (data.get("quoteResponse") or {}).get("result", []):
            sym = x.get("symbol")
            if not sym:
                continue
            price = x.get("regularMarketPrice")
            prev = x.get("regularMarketPreviousClose")
            change = x.get("regularMarketChange")
            change_pct = x.get("regularMarketChangePercent")
            if change is None and price is not None and prev:
                change = price - prev
            if change_pct is None and change is not None and prev:
                change_pct = change / prev * 100
            bid = x.get("bid")
            ask = x.get("ask")
            spread = abs(ask - bid) if (bid and ask and bid > 0 and ask > 0) else None
            exp_ts = x.get("expireDate")
            exp_iso = x.get("expireIsoDate")
            expiry = exp_iso[:10] if isinstance(exp_iso, str) and len(exp_iso) >= 10 else (
                datetime.fromtimestamp(exp_ts, tz=UTC).strftime("%Y-%m-%d") if isinstance(exp_ts, (int, float)) and exp_ts > 0 else None
            )
            out[sym] = {
                "symbol": sym,
                "name": x.get("longName") or x.get("shortName") or sym,
                "quoteType": x.get("quoteType"),
                "exchange": x.get("fullExchangeName") or x.get("exchange"),
                "currency": x.get("currency"),
                "price": price,
                "prevClose": prev,
                "change": change,
                "changePct": change_pct,
                "volume": x.get("regularMarketVolume"),
                "dayHigh": x.get("regularMarketDayHigh"),
                "dayLow": x.get("regularMarketDayLow"),
                "high52": x.get("fiftyTwoWeekHigh"),
                "low52": x.get("fiftyTwoWeekLow"),
                "asOf": x.get("regularMarketTime"),
                "marketCap": x.get("marketCap"),
                "aum": x.get("netAssets"),
                "bid": bid if bid and bid > 0 else None,
                "ask": ask if ask and ask > 0 else None,
                "spread": spread,
                "expiry": expiry,
                "openInterest": x.get("openInterest"),
                "underlying": x.get("underlyingSymbol"),
                "strike": x.get("strike"),
            }
        return out

    def get_batch_quotes(self, symbols: list[str]) -> dict[str, dict]:
        if not symbols:
            return {}
        key = "bq:" + ",".join(sorted(symbols))

        def load():
            merged: dict[str, dict] = {}
            try:
                for i in range(0, len(symbols), 50):
                    merged.update(self._fetch_batch_chunk(symbols[i : i + 50]))
                return merged
            except UpstreamError:
                # Graceful fallback to v8 chart endpoint
                for q in self.get_quotes_with_spark(symbols):
                    merged[q["symbol"]] = q
                return merged

        return self._cached(key, 25, load)

    def get_candles(self, symbol: str, tf: str) -> list[dict]:
        rng, interval = CANDLE_RANGES[tf]

        def load():
            r = self._chart(symbol, rng, interval)
            q = r["indicators"]["quote"][0]
            shift = _local_shift(r.get("meta") or {}) if tf in INTRADAY else (lambda _ts: 0)
            rows = []
            for i, ts in enumerate(r.get("timestamp") or []):
                o, h, lo, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
                if None in (o, h, lo, c):
                    continue
                rows.append({
                    "time": ts + shift(ts),
                    "open": round(o, 4),
                    "high": round(h, 4),
                    "low": round(lo, 4),
                    "close": round(c, 4),
                    "volume": q["volume"][i] or 0,
                })
            return rows

        return self._cached(f"c:{symbol}:{tf}", 60, load)

    def get_news(self, symbols: list[str], limit: int = 12) -> list[dict]:
        def load():
            url = f"{_NEWS}?s={urllib.parse.quote(','.join(symbols))}&region=US&lang=en-US"
            root = ET.fromstring(self._get(url))
            rel = [s.strip().upper() for s in symbols if s.strip()]
            items = []
            for it in root.iter("item"):
                try:
                    ts = int(parsedate_to_datetime(it.findtext("pubDate", "")).timestamp())
                except Exception:
                    ts = 0
                raw_desc = (it.findtext("description") or "").strip()
                desc = re.sub(r"<[^>]+>", " ", raw_desc).strip() or None
                img_url = None
                vid_url = None
                for child in it:
                    tag = child.tag.lower()
                    if tag.endswith("content") or tag.endswith("thumbnail") or tag == "enclosure":
                        m_url = (child.attrib.get("url") or "").strip()
                        m_type = (child.attrib.get("type") or child.attrib.get("medium") or "").lower()
                        if not m_url:
                            continue
                        if "video" in m_type or m_url.lower().endswith((".mp4", ".webm", ".ogg", ".m3u8")):
                            vid_url = vid_url or m_url
                        elif not img_url:
                            img_url = m_url
                items.append({
                    "title": it.findtext("title", ""),
                    "url": it.findtext("link", ""),
                    "source": "Yahoo Finance",
                    "publishedAt": ts,
                    "summary": desc,
                    "imageUrl": img_url,
                    "videoUrl": vid_url,
                    "relatedSymbols": rel,
                })
            items.sort(key=lambda x: x["publishedAt"], reverse=True)
            return items[:limit]

        return self._cached(f"n:{','.join(symbols)}", 300, load)

    def search(self, q: str, limit: int = 10) -> list[dict]:
        def load():
            url = f"{_SEARCH}?q={urllib.parse.quote(q)}&quotesCount={limit}&newsCount=0&listsCount=0"
            data = json.loads(self._get(url))
            return [
                {
                    "symbol": x["symbol"],
                    "name": x.get("shortname") or x.get("longname") or x["symbol"],
                    "type": x.get("quoteType", ""),
                    "exchange": x.get("exchDisp", ""),
                }
                for x in data.get("quotes", [])
                if x.get("symbol")
            ][:limit]

        return self._cached(f"s:{q.lower()}", 300, load)

    def get_options_chain(self, underlying: str, expiration: int | None = None) -> dict:
        key = f"opt:{underlying.upper()}:{expiration or 'nearest'}"

        def load():
            url = f"{_OPTIONS}{urllib.parse.quote(underlying.upper())}"
            if expiration:
                url += f"?date={int(expiration)}"
            data = json.loads(self._get_authed(url))
            res = (data.get("optionChain") or {}).get("result")
            if not res:
                raise UpstreamError(f"No options data for {underlying}")
            r = res[0]
            q = r.get("quote") or {}
            expirations = [int(x) for x in (r.get("expirationDates") or [])]
            opts = (r.get("options") or [{}])[0]
            selected_exp = int(opts.get("expirationDate")) if opts.get("expirationDate") else (expirations[0] if expirations else None)

            contracts = []
            for side, raw_list in (("call", opts.get("calls") or []), ("put", opts.get("puts") or [])):
                for c in raw_list:
                    exp_ts = int(c.get("expiration") or selected_exp or 0)
                    exp_str = datetime.fromtimestamp(exp_ts, tz=UTC).strftime("%Y-%m-%d") if exp_ts else ""
                    iv = c.get("impliedVolatility")
                    contracts.append({
                        "contractSymbol": c.get("contractSymbol", ""),
                        "underlying": underlying.upper(),
                        "optionType": side,
                        "strike": float(c.get("strike") or 0),
                        "expiration": exp_ts,
                        "expiryDate": exp_str,
                        "lastPrice": c.get("lastPrice"),
                        "change": c.get("change"),
                        "changePct": c.get("percentChange"),
                        "bid": c.get("bid"),
                        "ask": c.get("ask"),
                        "volume": c.get("volume"),
                        "openInterest": c.get("openInterest"),
                        "impliedVolatility": round(iv * 100, 2) if isinstance(iv, (int, float)) else None,
                        "inTheMoney": bool(c.get("inTheMoney", False)),
                    })

            return {
                "underlying": underlying.upper(),
                "underlyingName": q.get("longName") or q.get("shortName") or underlying.upper(),
                "underlyingPrice": q.get("regularMarketPrice"),
                "currency": q.get("currency"),
                "exchange": q.get("fullExchangeName") or q.get("exchange"),
                "expirations": expirations,
                "selectedExpiration": selected_exp,
                "contracts": contracts,
                "asOf": q.get("regularMarketTime") or int(time.time()),
            }

        return self._cached(key, 30, load)
