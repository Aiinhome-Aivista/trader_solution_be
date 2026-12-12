"""SEC EDGAR registration-statement discovery (https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent ... &output=atom).

This is a *discovery* feed, not an IPO calendar. A filing proves a company has registered securities with the SEC; it does not
prove an IPO is scheduled (S-1/F-1 are also used for resale and follow-on registrations, 424B4 for any priced offering).
Rows are therefore labelled ``recordType = regulatory_filing_detected`` with a form-derived ``pipelineStage``; listing dates, price
ranges, tickers and exchanges are never inferred. Every row links to the original EDGAR filing index.

SEC fair-access policy (https://www.sec.gov/os/accessing-edgar-data): a User-Agent that identifies the operator with a contact
is mandatory and the request rate must stay <= 10/s. The contact is operator-supplied via ``SEC_USER_AGENT``; nothing is hardcoded and
the provider stays disabled until a valid value is configured. EDGAR data is US-government public domain.
"""
import html as htmllib
import re
import threading
import time
from datetime import date

from app.core.config import get_settings
from app.providers.events.base import EventProviderAdapter, ProviderFetchError, clean_text, fetch_json

NAME = "SEC EDGAR"
HOSTS = frozenset({"www.sec.gov"})
FEED = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type={form}&company=&dateb=&owner=include&start=0&count=100&output=atom"
FORMS = ("S-1", "S-1/A", "F-1", "F-1/A", "424B4")
ATTRIBUTION = {"text": "Filing data: U.S. Securities and Exchange Commission (EDGAR)", "url": "https://www.sec.gov/edgar"}
MAX_REQUESTS_PER_SECOND = 10
_MIN_GAP = 1.0 / MAX_REQUESTS_PER_SECOND + 0.02

# Form -> pipeline stage. Only what the form itself states; nothing about dates or pricing is implied.
STAGE_BY_FORM = {
    "S-1": "Filed", "F-1": "Filed",
    "S-1/A": "Registration pending", "F-1/A": "Registration pending",
    "424B4": "Pricing announced",  # final prospectus filed after pricing; may be a non-IPO offering
}
_PLACEHOLDER_DOMAINS = {"example.com", "example.org", "yourdomain.com", "domain.com", "test.com", "localhost"}
_UA_RE = re.compile(r"^(?=.{8,200}$)(?P<who>[^<>@]*\S)\s+(?P<mail>[A-Za-z0-9._%+-]+@(?P<dom>[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+))$")

_gate = threading.Lock()
_last_request = 0.0


def validate_user_agent(value: str | None) -> str | None:
    """Return the cleaned User-Agent when it names the operator and gives a real-looking contact, else None."""
    ua = (value or "").strip().strip('"').strip("'")
    m = _UA_RE.match(ua)
    if not m or m.group("dom").lower() in _PLACEHOLDER_DOMAINS or len(m.group("who").split()) < 1:
        return None
    return ua


def configured_user_agent() -> str | None:
    return validate_user_agent(get_settings().sec_user_agent)


def _throttle() -> None:
    global _last_request
    with _gate:
        wait = _MIN_GAP - (time.monotonic() - _last_request)
        if wait > 0:
            time.sleep(wait)
        _last_request = time.monotonic()


def stage_for(form: str) -> str | None:
    f = form.strip().upper()
    if f in STAGE_BY_FORM:
        return STAGE_BY_FORM[f]
    return STAGE_BY_FORM.get(f.replace(" ", ""))


_TITLE_RE = re.compile(r"^\s*(?P<form>[A-Z0-9/-]+)\s+-\s+(?P<name>.+?)\s+\((?P<cik>\d{4,10})\)\s+\((?P<role>[A-Za-z, ]+)\)\s*$")


def _tag(blk: str, t: str) -> str | None:
    x = re.search(rf"<{t}[^>]*>(.*?)</{t}>", blk, re.S)
    return htmllib.unescape(x.group(1)).strip() if x else None


def parse_atom(xml: str, *, fetched_at: int, allowed_forms: tuple[str, ...] = FORMS) -> list[dict]:
    if not isinstance(xml, str) or "<feed" not in xml:
        raise ProviderFetchError("unexpected response format: not an Atom feed")
    out: list[dict] = []
    for m in re.finditer(r"<entry>(.*?)</entry>", xml, re.S):
        blk = m.group(1)

        t = _TITLE_RE.match(htmllib.unescape(_tag(blk, "title") or ""))
        link = re.search(r'<link[^>]*href="([^"]+)"', blk)
        summary = re.sub(r"<[^>]+>", " ", _tag(blk, "summary") or "")  # the feed embeds <b>Filed:</b> markup
        fd = re.search(r"Filed:\s*(\d{4}-\d{2}-\d{2})", summary)
        acc = re.search(r"AccNo:\s*([0-9-]+)", summary)
        if not t or not link or not fd or not acc:
            continue
        form = t.group("form").upper()
        stage = stage_for(form)
        if form not in allowed_forms or stage is None:
            continue
        if t.group("role").strip().lower() != "filer":
            continue  # the same filing also lists the subject / agent; keep one row per filing
        try:
            date.fromisoformat(fd.group(1))
        except ValueError:
            continue
        name = clean_text(t.group("name"), 255)
        url = link.group(1)
        if not name or not url.startswith("https://www.sec.gov/"):
            continue
        out.append({
            "providerEventId": f"sec-{acc.group(1)}",
            "companyName": name,
            "description": f"SEC Form {form} registration filing detected. Not confirmation that an IPO is scheduled.",
            "symbol": None, "exchange": None, "country": "US", "industry": None,
            "expectedDate": None, "openDate": None, "closeDate": None, "listingDate": None,
            "priceRange": None, "finalPrice": None, "sharesOffered": None, "dealSize": None,
            "status": stage, "pipelineStage": stage, "recordType": "regulatory_filing_detected",
            "filingForm": form, "filingDate": fd.group(1), "registrantId": t.group("cik").lstrip("0") or t.group("cik"),
            "sourceUrl": url, "source": NAME, "fetchedAt": fetched_at,
        })
    return out


class SecEdgarIpo(EventProviderAdapter):
    complementary = True

    def __init__(self) -> None:
        super().__init__(name=NAME, category="ipo", min_interval_seconds=1800)

    def is_configured(self) -> bool:
        return bool(get_settings().events_sec_edgar_enabled) and configured_user_agent() is not None

    def _pull(self, etag):
        ua = configured_user_agent()
        if ua is None:
            raise ProviderFetchError("SEC_USER_AGENT is not configured")
        now = int(time.time())
        rows: list[dict] = []
        errors = 0
        for form in FORMS:
            _throttle()
            try:
                xml, _ = fetch_json(FEED.format(form=form.replace("/", "%2F")), allowed_hosts=HOSTS, as_text=True, user_agent=ua,
                                    accept="application/atom+xml, application/xml")
                rows.extend(parse_atom(xml, fetched_at=now, allowed_forms=(form,)))
            except ProviderFetchError:
                errors += 1
                if errors == len(FORMS):
                    raise
        return rows, None, time.time()

    def fetch_ipos(self, from_date: str, to_date: str) -> list[dict]:
        return self.fetch_all()
