"""Live market data from Yahoo Finance's public chart/RSS endpoints (no API key).

Unofficial and best-effort: data may be delayed and the endpoints can change or throttle.
Results are cached briefly in-process so many page loads do not hammer the upstream.
"""
import json
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

_UA = {"User-Agent": "Mozilla/5.0 (compatible; TradersSolution/0.1)"}
_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/"
_NEWS = "https://feeds.finance.yahoo.com/rss/2.0/headline"

_cache: dict[str, tuple[float, object]] = {}
_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=24)

CANDLE_RANGES = {
    "5m": ("5d", "5m"), "15m": ("1mo", "15m"), "1h": ("6mo", "60m"),
    "1D": ("1y", "1d"), "1W": ("5y", "1wk"), "1M": ("10y", "1mo"),
}
INTRADAY = {"5m", "15m", "1h"}


class UpstreamError(Exception):
    pass


def _cached(key: str, ttl: float, fn):
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    val = fn()
    with _lock:
        if len(_cache) > 500:
            _cache.clear()
        _cache[key] = (now, val)
    return val


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers=_UA)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.read()
    except Exception as e:  # network, HTTP, timeout
        raise UpstreamError(str(e)) from e


def _chart(symbol: str, rng: str, interval: str) -> dict:
    url = f"{_CHART}{urllib.parse.quote(symbol)}?range={rng}&interval={interval}"
    data = json.loads(_get(url))
    res = (data.get("chart") or {}).get("result")
    if not res:
        raise UpstreamError(f"No data for {symbol}")
    return res[0]


def _quote(symbol: str) -> dict | None:
    def load():
        try:
            r = _chart(symbol, "1d", "15m")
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

    return _cached(f"q:{symbol}", 20, load)


def quotes(symbols: list[str]) -> list[dict]:
    out = list(_pool.map(_quote, symbols))
    return [q for q in out if q]


def _local_shift(meta: dict):
    """Function ts -> seconds to add so a UTC timestamp reads as the exchange's local wall clock.

    Charts and the day-based analytics then need no timezone logic, and DST is handled per bar.
    """
    name = meta.get("exchangeTimezoneName")
    try:
        tz = ZoneInfo(name) if name else None
    except Exception:
        tz = None
    if tz is None:
        tz = timezone(timedelta(seconds=int(meta.get("gmtoffset") or 0)))
    return lambda ts: int(datetime.fromtimestamp(ts, UTC).astimezone(tz).utcoffset().total_seconds())


def candles(symbol: str, tf: str) -> list[dict]:
    """OHLCV rows. Intraday timeframes (5m, 15m, 1h) carry the exchange's local clock as their `time`
    (so 09:30 is the US open, 09:15 the NSE open); daily and longer use the provider's timestamps unchanged."""
    rng, interval = CANDLE_RANGES[tf]

    def load():
        r = _chart(symbol, rng, interval)
        q = r["indicators"]["quote"][0]
        shift = _local_shift(r.get("meta") or {}) if tf in INTRADAY else (lambda _ts: 0)
        rows = []
        for i, ts in enumerate(r.get("timestamp") or []):
            o, h, lo, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
            if None in (o, h, lo, c):
                continue
            rows.append({"time": ts + shift(ts), "open": round(o, 4), "high": round(h, 4), "low": round(lo, 4),
                         "close": round(c, 4), "volume": q["volume"][i] or 0})
        return rows

    return _cached(f"c:{symbol}:{tf}", 60, load)


def smc_read(symbol: str, tf: str) -> dict | None:
    """Smart-money overlays for the same candles the chart shows (cached with them)."""
    import pandas as pd

    from app.analytics import smc

    def load():
        rows = candles(symbol, tf)
        if not rows:
            return None
        df = pd.DataFrame(rows)
        df.index = pd.to_datetime(df.pop("time"), unit="s")
        return smc.read(df, intraday=tf in INTRADAY)

    return _cached(f"smc:{symbol}:{tf}", 60, load)


def news(symbols: list[str], limit: int = 12) -> list[dict]:
    def load():
        url = f"{_NEWS}?s={urllib.parse.quote(','.join(symbols))}&region=US&lang=en-US"
        root = ET.fromstring(_get(url))
        items = []
        for it in root.iter("item"):
            try:
                ts = int(parsedate_to_datetime(it.findtext("pubDate", "")).timestamp())
            except Exception:
                ts = 0
            items.append({"title": it.findtext("title", ""), "url": it.findtext("link", ""),
                          "source": "Yahoo Finance", "publishedAt": ts})
        items.sort(key=lambda x: x["publishedAt"], reverse=True)
        return items[:limit]

    return _cached(f"n:{','.join(symbols)}", 300, load)


_SEARCH = "https://query1.finance.yahoo.com/v1/finance/search"


def search(q: str, limit: int = 8) -> list[dict]:
    def load():
        url = f"{_SEARCH}?q={urllib.parse.quote(q)}&quotesCount={limit}&newsCount=0&listsCount=0"
        data = json.loads(_get(url))
        return [
            {"symbol": x["symbol"], "name": x.get("shortname") or x.get("longname") or x["symbol"],
             "type": x.get("quoteType", ""), "exchange": x.get("exchDisp", "")}
            for x in data.get("quotes", []) if x.get("symbol")
        ][:limit]

    return _cached(f"s:{q.lower()}", 300, load)
