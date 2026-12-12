"""Xflot public IPO feed (https://www.xflot.com/api/public/market/ipos).

Verified: keyless JSON. Published terms: attribute Xflot with a link, poll <= 1 req/min, carry the disclaimer.
Coverage: NSE/BSE IPOs (India), latest <=200 issues. GMP is *unofficial* (grey-market premium) and is always labelled so.
"""
import time

from app.core.config import get_settings
from app.providers.events.base import EventProviderAdapter, ProviderFetchError, clean_text, fetch_json, iso_date, to_float
from app.providers.events.ipo._common import band_text

NAME = "Xflot"
URL = "https://www.xflot.com/api/public/market/ipos?limit=200"
HOSTS = frozenset({"www.xflot.com", "xflot.com"})
ATTRIBUTION = {"text": "IPO data & unofficial GMP: Xflot", "url": "https://www.xflot.com"}
DISCLAIMER_DEFAULT = "GMP is unofficial and not published by any exchange or regulator."
_STATUS = {"UPCOMING": "Upcoming", "OPEN": "Open", "CLOSED": "Closed", "LISTED": "Listed", "WITHDRAWN": "Withdrawn"}


def parse_ipos(payload: object, *, fetched_at: int) -> list[dict]:
    if not isinstance(payload, dict) or not isinstance(payload.get("ipos"), list):
        raise ProviderFetchError("unexpected response format: missing 'ipos'")
    out: list[dict] = []
    for i in payload["ipos"]:
        if not isinstance(i, dict):
            continue
        name = clean_text(i.get("name"))
        slug = clean_text(i.get("slug") or i.get("id"), 180)
        open_d, close_d, listing_d = iso_date(i.get("openDate")), iso_date(i.get("closeDate")), iso_date(i.get("listingDate"))
        anchor = open_d or listing_d
        if not name or not slug or not anchor:
            continue
        low, high = to_float(i.get("priceMin")), to_float(i.get("priceMax"))
        gmp = to_float(i.get("lastGmp"))
        board = clean_text(i.get("board"), 16)
        out.append({
            "providerEventId": slug,
            "companyName": name,
            "description": None,
            "symbol": (clean_text(i.get("symbol"), 32) or "").upper() or None,
            "exchange": (clean_text(i.get("exchange"), 16) or "").upper() or None,
            "country": "IN",
            "industry": clean_text(i.get("sector"), 64),
            "expectedDate": anchor,
            "openDate": open_d,
            "closeDate": close_d,
            "listingDate": listing_d,
            "priceBandLow": low,
            "priceBandHigh": high,
            "priceRange": band_text(low, high),
            "finalPrice": to_float(i.get("issuePrice")),
            "sharesOffered": None,
            "dealSize": None,
            "issueSizeCr": to_float(i.get("issueSizeCr")),
            "lotSize": int(v) if (v := to_float(i.get("lotSize"))) is not None else None,
            "subscriptionX": to_float(i.get("lastSubX")),
            "listingGainPct": to_float(i.get("listingGainPct")),
            "gmp": gmp,
            "gmpPct": to_float(i.get("lastGmpPct")) if gmp is not None else None,
            "gmpDisputed": bool(i.get("gmpDisputed")) if gmp is not None else None,
            "gmpClassification": "unofficial" if gmp is not None else None,
            "board": board.upper() if board else None,
            "status": _STATUS.get(str(i.get("status", "")).upper()),
            "source": NAME,
            "fetchedAt": fetched_at,
        })
    return out


class XflotIpo(EventProviderAdapter):
    def __init__(self) -> None:
        super().__init__(name=NAME, category="ipo", min_interval_seconds=300)  # terms allow 1/min; we poll far slower

    def is_configured(self) -> bool:
        return get_settings().events_xflot_enabled

    def _pull(self, etag):
        payload, new_etag = fetch_json(URL, allowed_hosts=HOSTS, etag=etag)
        return parse_ipos(payload, fetched_at=int(time.time())), new_etag, time.time()

    def fetch_ipos(self, from_date: str, to_date: str) -> list[dict]:
        return self.fetch_all()
