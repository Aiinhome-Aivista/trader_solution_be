"""ipos.markets Indian IPO dataset (https://ipos.markets/data/issues_index.json).

Verified: keyless JSON, open CORS, ETag, ~1.3 MB / 3,361 issues since 2008 (mainboard + SME), "official NSE/BSE/SEBI sources".
Coverage: India only. The index has no exchange field (board = mainboard|sme). Undated pipeline entries
(DRHP/SEBI-observation stage, no open or listing date) are skipped: they are not calendar events.
"""
import time
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.core.config import get_settings
from app.providers.events.base import EventProviderAdapter, ProviderFetchError, clean_text, fetch_json, iso_date, to_float
from app.providers.events.ipo._common import band_bounds, band_text, norm_name

NAME = "IPOs.markets"
URL = "https://ipos.markets/data/issues_index.json"
HOSTS = frozenset({"ipos.markets"})
ATTRIBUTION = {"text": "Indian IPO data: ipos.markets (official NSE / BSE / SEBI sources)", "url": "https://ipos.markets"}
HISTORY_DAYS = 730
IST = ZoneInfo("Asia/Kolkata")


def ipo_status(open_d: str | None, close_d: str | None, listing_d: str | None, stage: str | None, today: date) -> str | None:
    """Dates win over the provider's stage flag (they can lag, see Xflot's `conflicted`)."""
    iso = today.isoformat()
    if listing_d and listing_d <= iso or stage in ("listed", "post_listing"):
        return "Listed"
    if close_d and close_d < iso:
        return "Closed"
    if open_d and close_d and open_d <= iso <= close_d:
        return "Closing Soon" if close_d <= (today + timedelta(days=1)).isoformat() else "Open"
    if open_d and open_d > iso:
        return "Upcoming"
    return {"open": "Open", "closed": "Closed"}.get(stage or "")


def parse_issues(payload: object, *, fetched_at: int, today: date | None = None) -> list[dict]:
    if not isinstance(payload, dict) or not isinstance(payload.get("issues"), list):
        raise ProviderFetchError("unexpected response format: missing 'issues'")
    today = today or datetime.now(IST).date()
    cutoff = (today - timedelta(days=HISTORY_DAYS)).isoformat()
    out: list[dict] = []
    for i in payload["issues"]:
        if not isinstance(i, dict):
            continue
        name = clean_text(i.get("name"))
        slug = clean_text(i.get("slug"), 180)
        open_d, close_d, listing_d = iso_date(i.get("open")), iso_date(i.get("close")), iso_date(i.get("listing"))
        anchor = open_d or listing_d
        if not name or not slug or not anchor or anchor < cutoff:
            continue
        low, high = band_bounds(clean_text(i.get("band"), 64))
        board = clean_text(i.get("board"), 16)
        out.append({
            "providerEventId": slug,
            "companyName": name,
            "description": clean_text(i.get("note"), 500),
            "symbol": (clean_text(i.get("symbol"), 32) or "").upper() or None,
            "exchange": None,
            "country": "IN",
            "industry": clean_text(i.get("sector"), 64),
            "expectedDate": anchor,
            "openDate": open_d,
            "closeDate": close_d,
            "listingDate": listing_d,
            "priceBandLow": low,
            "priceBandHigh": high,
            "priceRange": band_text(low, high),
            "finalPrice": to_float(i.get("price")),
            "sharesOffered": None,
            "dealSize": None,
            "issueSizeCr": to_float(i.get("size")),  # INR crore
            "lotSize": None,
            "subscriptionX": to_float(i.get("sub")),
            "listingGainPct": to_float(i.get("gain")),
            "gmp": None,
            "gmpPct": None,
            "gmpDisputed": None,
            "gmpClassification": None,
            "board": board.upper() if board else None,
            "status": ipo_status(open_d, close_d, listing_d, i.get("stage"), today),
            "source": NAME,
            "fetchedAt": fetched_at,
        })
    return out


class IposMarketsIpo(EventProviderAdapter):
    def __init__(self) -> None:
        super().__init__(name=NAME, category="ipo", min_interval_seconds=900)

    def is_configured(self) -> bool:
        return get_settings().events_ipos_markets_enabled

    def _pull(self, etag):
        payload, new_etag = fetch_json(URL, allowed_hosts=HOSTS, etag=etag)
        rows = parse_issues(payload, fetched_at=int(time.time()))
        gen = payload.get("generated") if isinstance(payload, dict) else None
        data_ts = None
        if isinstance(gen, str):
            try:
                data_ts = datetime.fromisoformat(gen.replace("Z", "+00:00")).astimezone(UTC).timestamp()
            except ValueError:
                pass
        return rows, new_etag, data_ts

    def fetch_ipos(self, from_date: str, to_date: str) -> list[dict]:
        return self.fetch_all()


__all__ = ["IposMarketsIpo", "parse_issues", "ipo_status", "norm_name"]
