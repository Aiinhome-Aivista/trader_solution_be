"""Official statistical-agency release calendars (no forecast / previous / actual / impact is published by these sources).

* UK ONS release calendar RSS  - https://www.ons.gov.uk/releasecalendar  (Open Government Licence v3.0, attribution required)
* US Census Bureau economic indicators calendar - https://www.census.gov/economic-indicators/ (US federal work, public domain)
* US BEA release schedule      - https://www.bea.gov/news/schedule (US federal work, public domain)

All three publish a release *time*, so rows are timed (not all-day). Census/BEA times are US Eastern; ONS times carry an offset.
Impact is left unknown: the agencies do not classify releases. Each row links to the publisher's page (``sourceUrl``).
"""
import hashlib
import html as htmllib
import re
import time
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

from app.core.config import get_settings
from app.providers.events.base import EventProviderAdapter, ProviderFetchError, clean_text, fetch_json

ONS_URL = "https://www.ons.gov.uk/releasecalendar?rss&release-type=type-upcoming"
CENSUS_URL = "https://www.census.gov/economic-indicators/calendar-listview.html"
BEA_URL = "https://www.bea.gov/news/schedule"
ET = ZoneInfo("America/New_York")
_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"], 1)}

ONS_ATTR = {"text": "Contains public sector information licensed under the Open Government Licence v3.0 (Office for National Statistics)",
            "url": "https://www.ons.gov.uk/releasecalendar"}
CENSUS_ATTR = {"text": "Source: U.S. Census Bureau", "url": "https://www.census.gov/economic-indicators/"}
BEA_ATTR = {"text": "Source: U.S. Bureau of Economic Analysis", "url": BEA_URL}


def _row(*, pid: str, name: str, country: str, currency: str, ts: int, tz: str, source: str, url: str | None, desc: str | None,
         fetched_at: int, classify, region_of) -> dict:
    return {
        "providerEventId": pid, "eventName": name, "country": country, "region": region_of(country), "currency": currency,
        "category": classify(name), "impact": None, "originalTimezone": tz, "timestamp": ts, "allDay": False,
        "previousValue": None, "forecastValue": None, "actualValue": None, "unit": None, "description": desc,
        "sourceUrl": url, "source": source, "fetchedAt": fetched_at,
    }


def _pid(prefix: str, name: str, ts: int) -> str:
    return f"{prefix}-{ts}-{hashlib.sha1(name.encode()).hexdigest()[:10]}"


def _ts_et(d: date, clock: str | None) -> int | None:
    m = re.match(r"\s*(\d{1,2}):(\d{2})\s*([AP])\.?M", clock or "", re.I)
    if not m:
        return None  # no published time: never invent one
    h = int(m.group(1)) % 12 + (12 if m.group(3).upper() == "P" else 0)
    return int(datetime(d.year, d.month, d.day, h, int(m.group(2)), tzinfo=ET).timestamp())


def _tag(blk: str, t: str) -> str | None:
    x = re.search(rf"<{t}>(.*?)</{t}>", blk, re.S)
    return clean_text(htmllib.unescape(re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", x.group(1))), 500) if x else None


def parse_ons_rss(xml: str, *, fetched_at: int, classify, region_of) -> list[dict]:
    if not isinstance(xml, str) or "<item>" not in xml:
        raise ProviderFetchError("unexpected response format: no RSS items")
    out: list[dict] = []
    for m in re.finditer(r"<item>(.*?)</item>", xml, re.S):
        blk = m.group(1)

        title, link, pub = _tag(blk, "title"), _tag(blk, "link"), _tag(blk, "pubDate")
        if not title or not pub:
            continue
        try:
            dt = parsedate_to_datetime(pub)
        except (TypeError, ValueError):
            continue
        if dt.tzinfo is None:
            continue
        ts = int(dt.astimezone(UTC).timestamp())
        out.append(_row(pid=_pid("ons", link or title, ts), name=title, country="GB", currency="GBP", ts=ts, tz="UTC",
                        source="UK Office for National Statistics", url=link, desc=_tag(blk, "description"), fetched_at=fetched_at,
                        classify=classify, region_of=region_of))
    if not out:
        raise ProviderFetchError("unexpected response format: no parsable ONS items")
    return out


def parse_census(html: str, *, fetched_at: int, classify, region_of) -> list[dict]:
    if not isinstance(html, str) or "sorttable_customkey" not in html:
        raise ProviderFetchError("unexpected response format: no Census calendar rows")
    out: list[dict] = []
    for m in re.finditer(
        r'<tr[^>]*>\s*<td[^>]*>(.*?)</td>\s*<td[^>]*sorttable_customkey="[^"]*"[^>]*>([^<]+)</td>\s*<td[^>]*>([^<]*)</td>\s*<td[^>]*>([^<]*)</td>',
        html, re.S,
    ):
        name = clean_text(htmllib.unescape(re.sub(r"<[^>]+>", " ", m.group(1))), 200)
        dm = re.match(r"\s*([A-Za-z]+)\s+(\d{1,2}),\s*(\d{4})", m.group(2))
        if not name or not dm or dm.group(1).lower() not in _MONTHS:
            continue
        try:
            d = date(int(dm.group(3)), _MONTHS[dm.group(1).lower()], int(dm.group(2)))
        except ValueError:
            continue
        ts = _ts_et(d, m.group(3))
        if ts is None:
            continue
        ref = clean_text(m.group(4), 40)
        link = re.search(r'href="([^"]+)"', m.group(1))
        href = link.group(1) if link else None
        url = ("https://www.census.gov" + href) if href and href.startswith("/") else (href or CENSUS_URL)
        out.append(_row(pid=_pid("census", name, ts), name=name, country="US", currency="USD", ts=ts, tz="America/New_York",
                        source="US Census Bureau", url=url, desc=f"Reference period: {ref}" if ref else None, fetched_at=fetched_at,
                        classify=classify, region_of=region_of))
    if not out:
        raise ProviderFetchError("unexpected response format: no parsable Census rows")
    return out


def parse_bea(html: str, *, fetched_at: int, classify, region_of) -> list[dict]:
    if not isinstance(html, str) or "release-schedule-table" not in html:
        raise ProviderFetchError("unexpected response format: no BEA schedule table")
    year_marks = [(m.start(), int(m.group(1))) for m in re.finditer(r"Year (\d{4})", html)]
    out: list[dict] = []
    for m in re.finditer(
        r'class="release-date">\s*([A-Za-z]+)\s+(\d{1,2})\s*</div>\s*<small[^>]*>([^<]*)</small>.*?class="release-title[^>]*>(.*?)</td>',
        html, re.S,
    ):
        year = next((y for pos, y in reversed(year_marks) if pos < m.start()), None)
        mon = _MONTHS.get(m.group(1).lower())
        name = clean_text(htmllib.unescape(re.sub(r"<[^>]+>", " ", m.group(4))), 200)
        if year is None or mon is None or not name:
            continue
        try:
            d = date(year, mon, int(m.group(2)))
        except ValueError:
            continue
        ts = _ts_et(d, m.group(3))
        if ts is None:
            continue
        out.append(_row(pid=_pid("bea", name, ts), name=name, country="US", currency="USD", ts=ts, tz="America/New_York",
                        source="US Bureau of Economic Analysis", url=BEA_URL, desc=None, fetched_at=fetched_at,
                        classify=classify, region_of=region_of))
    if not out:
        raise ProviderFetchError("unexpected response format: no parsable BEA rows")
    return out


class _ReleaseCalendar(EventProviderAdapter):
    url = ""
    hosts: frozenset[str] = frozenset()
    flag = ""
    complementary = True

    def __init__(self, name: str) -> None:
        super().__init__(name=name, category="economic", min_interval_seconds=3600)  # polite: publishers refresh daily at most

    def is_configured(self) -> bool:
        return bool(getattr(get_settings(), self.flag))

    def _parse(self, text: str, fetched_at: int, classify, region_of) -> list[dict]:
        raise NotImplementedError

    def _pull(self, etag):
        from app.services.economic_provider import classify_economic_category, country_to_region

        text, new_etag = fetch_json(self.url, allowed_hosts=self.hosts, etag=etag, as_text=True)
        return self._parse(text, int(time.time()), classify_economic_category, country_to_region), new_etag, time.time()

    def fetch_events(self, from_date: str, to_date: str) -> list[dict]:
        return self.fetch_all()


class OnsReleaseCalendar(_ReleaseCalendar):
    url, hosts, flag = ONS_URL, frozenset({"www.ons.gov.uk"}), "events_ons_calendar_enabled"

    def __init__(self) -> None:
        super().__init__("UK Office for National Statistics")

    def _parse(self, text, fetched_at, classify, region_of):
        return parse_ons_rss(text, fetched_at=fetched_at, classify=classify, region_of=region_of)


class CensusReleaseCalendar(_ReleaseCalendar):
    url, hosts, flag = CENSUS_URL, frozenset({"www.census.gov"}), "events_census_calendar_enabled"

    def __init__(self) -> None:
        super().__init__("US Census Bureau")

    def _parse(self, text, fetched_at, classify, region_of):
        return parse_census(text, fetched_at=fetched_at, classify=classify, region_of=region_of)


class BeaReleaseCalendar(_ReleaseCalendar):
    url, hosts, flag = BEA_URL, frozenset({"www.bea.gov"}), "events_bea_calendar_enabled"

    def __init__(self) -> None:
        super().__init__("US Bureau of Economic Analysis")

    def _parse(self, text, fetched_at, classify, region_of):
        return parse_bea(text, fetched_at=fetched_at, classify=classify, region_of=region_of)
