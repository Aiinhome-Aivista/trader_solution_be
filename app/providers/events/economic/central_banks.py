"""Official central-bank meeting calendars (date-only; the sources publish no times, forecasts or impact).

* Federal Reserve FOMC calendar  - https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm
  Board site content is public domain ("may be copied and distributed without permission", cite the Board).
* ECB Governing Council calendar - https://www.ecb.europa.eu/press/calendars/mgcgc/html/index.en.html
  ECB disclaimer permits reproduction with the source acknowledged.
Events are stored as ``allDay`` at 00:00 UTC of the published date. Impact is left unknown: the sources do not classify it.
"""
import hashlib
import re
import time
from datetime import UTC, date, datetime

from app.core.config import get_settings
from app.providers.events.base import EventProviderAdapter, ProviderFetchError, clean_text, fetch_json

FED_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
ECB_URL = "https://www.ecb.europa.eu/press/calendars/mgcgc/html/index.en.html"
FED_HOSTS = frozenset({"www.federalreserve.gov"})
ECB_HOSTS = frozenset({"www.ecb.europa.eu"})
FED_ATTR = {"text": "Source: Board of Governors of the Federal Reserve System", "url": FED_URL}
ECB_ATTR = {"text": "Source: European Central Bank", "url": ECB_URL}

_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"], 1)}


def _utc_midnight(d: date) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp())


def _row(*, pid: str, name: str, country: str, currency: str, category: str, d: date, desc: str | None, source: str, fetched_at: int,
         region_of) -> dict:
    return {
        "providerEventId": pid, "eventName": name, "country": country, "region": region_of(country), "currency": currency,
        "category": category, "impact": None, "originalTimezone": "UTC", "timestamp": _utc_midnight(d), "allDay": True,
        "previousValue": None, "forecastValue": None, "actualValue": None, "unit": None, "description": desc,
        "source": source, "fetchedAt": fetched_at,
    }


def parse_fed(html: str, *, fetched_at: int, region_of) -> list[dict]:
    if not isinstance(html, str) or "fomc-meeting" not in html:
        raise ProviderFetchError("unexpected response format: no FOMC meeting rows")
    marks = [(m.start(), int(m.group(1))) for m in re.finditer(r"(\d{4}) FOMC Meetings", html)]
    out: list[dict] = []
    for m in re.finditer(r'fomc-meeting__month[^>]*>\s*<strong>([^<]+)</strong>.*?fomc-meeting__date[^>]*>\s*([^<]+?)\s*<', html, re.S):
        year = next((y for pos, y in reversed(marks) if pos < m.start()), None)
        months = [_MONTHS.get(x.strip().lower()) for x in m.group(1).split("/")]
        days = re.findall(r"\d{1,2}", m.group(2))
        if year is None or not days or None in months:
            continue
        try:
            end = date(year, months[-1], int(days[-1]))
        except ValueError:
            continue
        span = f"{m.group(1).strip()} {'-'.join(days)}"
        sep_note = "Associated with a Summary of Economic Projections (marked * by the Fed)" if "*" in m.group(2) else None
        desc = "; ".join(x for x in (f"Meeting {span}, {year} (date shown is the final day)", sep_note) if x)
        out.append(_row(pid=f"fed-fomc-{end.isoformat()}", name="FOMC Meeting", country="US", currency="USD",
                        category="Interest Rate Decisions", d=end, desc=desc, source="Federal Reserve",
                        fetched_at=fetched_at, region_of=region_of))
    if not out:
        raise ProviderFetchError("unexpected response format: no parsable FOMC dates")
    return out


def parse_ecb(html: str, *, fetched_at: int, region_of) -> list[dict]:
    if not isinstance(html, str) or "<dt>" not in html:
        raise ProviderFetchError("unexpected response format: no calendar entries")
    out: list[dict] = []
    for m in re.finditer(r"<dt>\s*(\d{2})/(\d{2})/(\d{4})\s*</dt>\s*<dd>(.*?)</dd>", html, re.S):
        text = clean_text(re.sub(r"<br\s*/?>", " ", m.group(4)), 200)
        low = (text or "").lower()
        if not text or "non-monetary" in low or not ("monetary policy meeting" in low or "press conference" in low):
            continue  # other council business (non-monetary, General Council) is not a market event
        try:
            d = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            continue
        name = text.replace(" in Frankfurt", "")
        cat = "Interest Rate Decisions" if "monetary policy" in low else "Central Bank Speeches"
        pid = f"ecb-gc-{d.isoformat()}-{hashlib.sha1(text.encode()).hexdigest()[:8]}"
        out.append(_row(pid=pid, name=name, country="EU", currency="EUR", category=cat, d=d, desc=None, source="European Central Bank",
                        fetched_at=fetched_at, region_of=region_of))
    if not out:
        raise ProviderFetchError("unexpected response format: no ECB meeting entries")
    return out


class _OfficialCalendar(EventProviderAdapter):
    url = ""
    hosts: frozenset[str] = frozenset()
    flag = ""

    def __init__(self, name: str) -> None:
        super().__init__(name=name, category="economic", min_interval_seconds=6 * 3600)  # static schedules

    def is_configured(self) -> bool:
        return bool(getattr(get_settings(), self.flag))

    complementary = True  # always queried alongside other providers (not a fallback)

    def _parse(self, html: str, fetched_at: int, region_of) -> list[dict]:
        raise NotImplementedError

    def _pull(self, etag):
        from app.services.economic_provider import country_to_region

        html, new_etag = fetch_json(self.url, allowed_hosts=self.hosts, etag=etag, as_text=True)
        return self._parse(html, int(time.time()), country_to_region), new_etag, time.time()

    def fetch_events(self, from_date: str, to_date: str) -> list[dict]:
        return self.fetch_all()


class FedFomcCalendar(_OfficialCalendar):
    url, hosts, flag = FED_URL, FED_HOSTS, "events_fed_calendar_enabled"

    def __init__(self) -> None:
        super().__init__("Federal Reserve")

    def _parse(self, html, fetched_at, region_of):
        return parse_fed(html, fetched_at=fetched_at, region_of=region_of)


class EcbCouncilCalendar(_OfficialCalendar):
    url, hosts, flag = ECB_URL, ECB_HOSTS, "events_ecb_calendar_enabled"

    def __init__(self) -> None:
        super().__init__("European Central Bank")

    def _parse(self, html, fetched_at, region_of):
        return parse_ecb(html, fetched_at=fetched_at, region_of=region_of)
