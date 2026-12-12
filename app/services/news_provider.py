"""Reusable financial news provider architecture.

Supports:
- Finnhub News API (when FINNHUB_API_KEY is configured; 60 req/min free tier)
- Financial Modeling Prep News API (when FMP_API_KEY is configured; /stable/news/*)
- Yahoo Finance Search & RSS News (no API key required; always available fallback)

All providers normalize articles into a unified dict schema with deduplication,
timeouts, retries, and source attribution.
"""
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime

from app.core.config import get_settings

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

_CATEGORY_QUERIES: dict[str, tuple[str, str]] = {
    "All News": ("markets", "^GSPC,^IXIC,AAPL,MSFT,NVDA,BTC-USD"),
    "Global Markets": ("markets", "^GSPC,^FTSE,^NSEI,^N225"),
    "Stocks": ("stocks", "AAPL,MSFT,NVDA,AMZN,RELIANCE.NS"),
    "ETFs": ("ETF", "SPY,QQQ,IVV,GLD"),
    "Forex": ("dollar", "EURUSD=X,USDINR=X,GBPUSD=X,USDJPY=X"),
    "Commodities": ("gold", "GC=F,CL=F,SI=F,NG=F"),
    "Crypto": ("bitcoin", "BTC-USD,ETH-USD,SOL-USD"),
    "Economy": ("inflation", "^GSPC,TLT,^TNX"),
    "Central Banks": ("Fed", "^TNX,TLT,EURUSD=X"),
    "Technology": ("AI", "NVDA,AAPL,MSFT,GOOGL,META"),
    "Banking & Finance": ("bank", "JPM,GS,BAC,V,HDFCBANK.NS"),
    "Geopolitics": ("tariffs", "^GSPC,CL=F,GC=F"),
}


class NewsProviderError(Exception):
    pass


def _article_id(source: str, raw_id: str | int | None, url: str) -> str:
    if raw_id is not None and str(raw_id).strip():
        return str(raw_id).strip()[:191]
    return hashlib.sha256(f"{source}:{url}".encode()).hexdigest()[:40]


def _http_get_json(url: str, timeout: float = 10.0, retries: int = 1):
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(0.35 * (attempt + 1))
                continue
            raise NewsProviderError(f"HTTP {e.code}: {e.reason}") from e
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(0.25)
                continue
            raise NewsProviderError(str(e)) from e
    raise NewsProviderError(str(last_err or "Request failed"))


def _http_get_bytes(url: str, timeout: float = 10.0, retries: int = 1) -> bytes:
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(0.25)
                continue
            raise NewsProviderError(str(e)) from e
    raise NewsProviderError(str(last_err or "Request failed"))


class BaseNewsProvider(ABC):
    name: str

    @abstractmethod
    def is_configured(self) -> bool: ...

    @abstractmethod
    def fetch_market_news(self, category: str = "All News", q: str = "", limit: int = 40) -> list[dict]: ...

    @abstractmethod
    def fetch_company_news(
        self, symbol: str, from_date: str | None = None, to_date: str | None = None, limit: int = 40
    ) -> list[dict]: ...


class FinnhubNewsProvider(BaseNewsProvider):
    name = "Finnhub"
    _BASE = "https://finnhub.io/api/v1"
    _CAT_MAP = {
        "Forex": "forex",
        "Crypto": "crypto",
        "Banking & Finance": "merger",
    }

    def _key(self) -> str | None:
        sec = get_settings().finnhub_api_key
        return sec.get_secret_value().strip() if sec else None

    def is_configured(self) -> bool:
        return bool(self._key())

    def fetch_market_news(self, category: str = "All News", q: str = "", limit: int = 40) -> list[dict]:
        key = self._key()
        if not key:
            raise NewsProviderError("FINNHUB_API_KEY not configured")
        fh_cat = self._CAT_MAP.get(category, "general")
        url = f"{self._BASE}/news?category={urllib.parse.quote(fh_cat)}&token={urllib.parse.quote(key)}"
        rows = _http_get_json(url, timeout=get_settings().news_timeout_seconds)
        now = int(time.time())
        out = []
        for x in (rows or [])[:limit]:
            if not x.get("headline") or not x.get("url"):
                continue
            related = [s.strip().upper() for s in str(x.get("related") or "").split(",") if s.strip()]
            out.append({
                "providerArticleId": _article_id(self.name, x.get("id"), x["url"]),
                "headline": x["headline"].strip(),
                "summary": (x.get("summary") or "").strip() or None,
                "contentUrl": x["url"],
                "imageUrl": (x.get("image") or "").strip() or None,
                "publisher": (x.get("source") or self.name).strip(),
                "category": category if category != "All News" else "Global Markets",
                "relatedSymbols": related,
                "publishedAt": int(x.get("datetime") or now),
                "source": self.name,
                "fetchedAt": now,
            })
        return out

    def fetch_company_news(
        self, symbol: str, from_date: str | None = None, to_date: str | None = None, limit: int = 40
    ) -> list[dict]:
        key = self._key()
        if not key:
            raise NewsProviderError("FINNHUB_API_KEY not configured")
        today = datetime.now(UTC).date()
        to_d = to_date or today.isoformat()
        from_d = from_date or (today - timedelta(days=30)).isoformat()
        url = (
            f"{self._BASE}/company-news?symbol={urllib.parse.quote(symbol.upper())}"
            f"&from={urllib.parse.quote(from_d)}&to={urllib.parse.quote(to_d)}&token={urllib.parse.quote(key)}"
        )
        rows = _http_get_json(url, timeout=get_settings().news_timeout_seconds)
        now = int(time.time())
        out = []
        for x in (rows or [])[:limit]:
            if not x.get("headline") or not x.get("url"):
                continue
            related = [s.strip().upper() for s in str(x.get("related") or symbol).split(",") if s.strip()]
            out.append({
                "providerArticleId": _article_id(self.name, x.get("id"), x["url"]),
                "headline": x["headline"].strip(),
                "summary": (x.get("summary") or "").strip() or None,
                "contentUrl": x["url"],
                "imageUrl": (x.get("image") or "").strip() or None,
                "publisher": (x.get("source") or self.name).strip(),
                "category": "Stocks",
                "relatedSymbols": related,
                "publishedAt": int(x.get("datetime") or now),
                "source": self.name,
                "fetchedAt": now,
            })
        return out


class FmpNewsProvider(BaseNewsProvider):
    name = "Financial Modeling Prep"
    _BASE = "https://financialmodelingprep.com/stable/news"

    def _key(self) -> str | None:
        sec = get_settings().fmp_api_key
        return sec.get_secret_value().strip() if sec else None

    def is_configured(self) -> bool:
        return bool(self._key())

    def _parse_dt(self, raw: str | None, fallback: int) -> int:
        if not raw:
            return fallback
        try:
            return int(datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp())
        except Exception:
            return fallback

    def fetch_market_news(self, category: str = "All News", q: str = "", limit: int = 40) -> list[dict]:
        key = self._key()
        if not key:
            raise NewsProviderError("FMP_API_KEY not configured")
        endpoint = "crypto-latest" if category == "Crypto" else "forex-latest" if category == "Forex" else "stock-latest"
        url = f"{self._BASE}/{endpoint}?page=0&limit={limit}&apikey={urllib.parse.quote(key)}"
        rows = _http_get_json(url, timeout=get_settings().news_timeout_seconds)
        now = int(time.time())
        out = []
        for x in (rows or [])[:limit]:
            link = x.get("url")
            title = x.get("title")
            if not title or not link:
                continue
            sym = (x.get("symbol") or "").strip().upper()
            out.append({
                "providerArticleId": _article_id(self.name, None, link),
                "headline": title.strip(),
                "summary": (x.get("text") or "").strip() or None,
                "contentUrl": link,
                "imageUrl": (x.get("image") or "").strip() or None,
                "publisher": (x.get("publisher") or x.get("site") or self.name).strip(),
                "category": category if category != "All News" else "Global Markets",
                "relatedSymbols": [sym] if sym else [],
                "publishedAt": self._parse_dt(x.get("publishedDate"), now),
                "source": self.name,
                "fetchedAt": now,
            })
        return out

    def fetch_company_news(
        self, symbol: str, from_date: str | None = None, to_date: str | None = None, limit: int = 40
    ) -> list[dict]:
        key = self._key()
        if not key:
            raise NewsProviderError("FMP_API_KEY not configured")
        url = (
            f"{self._BASE}/stock?symbols={urllib.parse.quote(symbol.upper())}"
            f"&page=0&limit={limit}&apikey={urllib.parse.quote(key)}"
        )
        rows = _http_get_json(url, timeout=get_settings().news_timeout_seconds)
        now = int(time.time())
        out = []
        for x in (rows or [])[:limit]:
            link = x.get("url")
            title = x.get("title")
            if not title or not link:
                continue
            out.append({
                "providerArticleId": _article_id(self.name, None, link),
                "headline": title.strip(),
                "summary": (x.get("text") or "").strip() or None,
                "contentUrl": link,
                "imageUrl": (x.get("image") or "").strip() or None,
                "publisher": (x.get("publisher") or x.get("site") or self.name).strip(),
                "category": "Stocks",
                "relatedSymbols": [s.strip().upper() for s in symbol.split(",") if s.strip()],
                "publishedAt": self._parse_dt(x.get("publishedDate"), now),
                "source": self.name,
                "fetchedAt": now,
            })
        return out


class YahooNewsProvider(BaseNewsProvider):
    name = "Yahoo Finance"
    _SEARCH = "https://query2.finance.yahoo.com/v1/finance/search"
    _RSS = "https://feeds.finance.yahoo.com/rss/2.0/headline"

    def is_configured(self) -> bool:
        return True

    def _thumb(self, item: dict) -> str | None:
        resolutions = ((item.get("thumbnail") or {}).get("resolutions")) or []
        if not resolutions:
            return None
        best = max(resolutions, key=lambda r: int(r.get("width") or 0))
        return best.get("url")

    def _search_news(self, query: str, category: str, limit: int) -> list[dict]:
        url = f"{self._SEARCH}?q={urllib.parse.quote(query)}&quotesCount=0&newsCount={limit}"
        data = _http_get_json(url, timeout=get_settings().news_timeout_seconds)
        now = int(time.time())
        out = []
        for x in data.get("news", [])[:limit]:
            title = x.get("title")
            link = x.get("link")
            if not title or not link:
                continue
            vid_url = x.get("videoUrl") or (link if str(x.get("type") or "").upper() == "VIDEO" else None)
            out.append({
                "providerArticleId": _article_id(self.name, x.get("uuid"), link),
                "headline": title.strip(),
                "summary": None,
                "contentUrl": link,
                "imageUrl": self._thumb(x),
                "videoUrl": vid_url,
                "publisher": (x.get("publisher") or self.name).strip(),
                "category": category if category != "All News" else "Global Markets",
                "relatedSymbols": [s.upper() for s in (x.get("relatedTickers") or []) if s],
                "publishedAt": int(x.get("providerPublishTime") or now),
                "source": self.name,
                "fetchedAt": now,
            })
        return out

    def _rss_news(self, symbol: str, limit: int) -> list[dict]:
        url = f"{self._RSS}?s={urllib.parse.quote(symbol)}&region=US&lang=en-US"
        xml_bytes = _http_get_bytes(url, timeout=get_settings().news_timeout_seconds)
        root = ET.fromstring(xml_bytes)
        now = int(time.time())
        out = []
        for it in root.iter("item"):
            title = (it.findtext("title") or "").strip()
            link = (it.findtext("link") or "").strip()
            if not title or not link:
                continue
            desc = (it.findtext("description") or "").strip() or None
            guid = (it.findtext("guid") or "").strip() or None
            try:
                ts = int(parsedate_to_datetime(it.findtext("pubDate", "")).timestamp())
            except Exception:
                ts = now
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
            out.append({
                "providerArticleId": _article_id(self.name, guid, link),
                "headline": title,
                "summary": desc,
                "contentUrl": link,
                "imageUrl": img_url,
                "videoUrl": vid_url,
                "publisher": self.name,
                "category": "Stocks",
                "relatedSymbols": [s.strip().upper() for s in symbol.split(",") if s.strip()],
                "publishedAt": ts,
                "source": self.name,
                "fetchedAt": now,
            })
            if len(out) >= limit:
                break
        return out

    def fetch_market_news(self, category: str = "All News", q: str = "", limit: int = 40) -> list[dict]:
        if q.strip():
            return self._search_news(q.strip(), category, min(limit, 30))
        keyword, rss_syms = _CATEGORY_QUERIES.get(category, ("markets", "^GSPC,AAPL,MSFT"))
        articles: list[dict] = []
        seen: set[str] = set()
        for loader in (
            lambda: self._search_news(keyword, category, min(limit, 20)),
            lambda: self._rss_news(rss_syms, min(limit, 20)),
        ):
            try:
                for a in loader():
                    if a["contentUrl"] not in seen:
                        seen.add(a["contentUrl"])
                        a["category"] = category if category != "All News" else "Global Markets"
                        articles.append(a)
            except NewsProviderError:
                continue
        if not articles:
            articles = self._search_news(keyword, category, min(limit, 20))
        return articles[:limit]

    def fetch_company_news(
        self, symbol: str, from_date: str | None = None, to_date: str | None = None, limit: int = 40
    ) -> list[dict]:
        sym = symbol.upper()
        articles: list[dict] = []
        seen: set[str] = set()
        for loader in (lambda: self._search_news(sym, "Stocks", min(limit, 25)), lambda: self._rss_news(sym, min(limit, 20))):
            try:
                for a in loader():
                    if a["contentUrl"] not in seen:
                        seen.add(a["contentUrl"])
                        if sym not in a["relatedSymbols"]:
                            a["relatedSymbols"] = [sym, *a["relatedSymbols"]]
                        articles.append(a)
            except NewsProviderError:
                continue
        if not articles:
            # Try one direct search call so upstream errors surface if completely unreachable
            articles = self._search_news(sym, "Stocks", min(limit, 20))
        return articles[:limit]


class FinancialNewsProvider:
    """Orchestrates configured news providers with fallback and duplicate prevention."""

    def __init__(self) -> None:
        self.adapters: list[BaseNewsProvider] = [
            FinnhubNewsProvider(),
            FmpNewsProvider(),
            YahooNewsProvider(),
        ]

    def _dedupe(self, items: list[dict]) -> list[dict]:
        seen_ids: set[str] = set()
        seen_urls: set[str] = set()
        out: list[dict] = []
        for it in items:
            key = f"{it['source']}:{it['providerArticleId']}"
            url = it["contentUrl"].strip()
            if key in seen_ids or url in seen_urls:
                continue
            seen_ids.add(key)
            seen_urls.add(url)
            out.append(it)
        return out

    def fetch_market_news(self, category: str = "All News", q: str = "", limit: int = 40) -> tuple[list[dict], str]:
        collected: list[dict] = []
        used_sources: list[str] = []
        last_err: Exception | None = None
        for adapter in self.adapters:
            if not adapter.is_configured():
                continue
            try:
                rows = adapter.fetch_market_news(category=category, q=q, limit=limit)
                if rows:
                    collected.extend(rows)
                    used_sources.append(adapter.name)
            except NewsProviderError as e:
                last_err = e
                continue
        if not collected and last_err is not None:
            raise NewsProviderError(str(last_err))
        return self._dedupe(collected), ", ".join(used_sources) or "Yahoo Finance"

    def fetch_company_news(
        self, symbol: str, from_date: str | None = None, to_date: str | None = None, limit: int = 40
    ) -> tuple[list[dict], str]:
        collected: list[dict] = []
        used_sources: list[str] = []
        last_err: Exception | None = None
        for adapter in self.adapters:
            if not adapter.is_configured():
                continue
            try:
                rows = adapter.fetch_company_news(symbol=symbol, from_date=from_date, to_date=to_date, limit=limit)
                if rows:
                    collected.extend(rows)
                    used_sources.append(adapter.name)
            except NewsProviderError as e:
                last_err = e
                continue
        if not collected and last_err is not None:
            raise NewsProviderError(str(last_err))
        return self._dedupe(collected), ", ".join(used_sources) or "Yahoo Finance"
