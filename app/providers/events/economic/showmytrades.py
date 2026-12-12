"""ShowMyTrades economic calendar (https://showmytrades.com/docs/api/economic-calendar).

Verified: keyless, JSON, 9 currencies (USD EUR GBP JPY AUD NZD CAD CHF CNY), window = now-6h .. now+30d,
15-minute server cache, 600 req/min/IP. Provides *currency* only, so country is derived from the currency
(documented below) and left as the currency's issuing economy. Attribution: "Data from ShowMyTrades" (shown in UI).
"""
import time
from datetime import UTC, datetime

from app.core.config import get_settings
from app.providers.events.base import EventProviderAdapter, ProviderFetchError, clean_text, fetch_json

NAME = "ShowMyTrades"
URL = "https://showmytrades.com/api/public/calendar/v1?impact=all&days=30"
HOSTS = frozenset({"showmytrades.com"})
ATTRIBUTION = {"text": "Economic calendar by ShowMyTrades", "url": "https://showmytrades.com/tools/economic-calendar"}

# currency -> (country code used by the app's economic calendar, region handled by economic_provider.country_to_region)
CURRENCY_COUNTRY = {"USD": "US", "EUR": "EU", "GBP": "GB", "JPY": "JP", "AUD": "AU", "NZD": "NZ", "CAD": "CA", "CHF": "CH", "CNY": "CN"}
_IMPACT = {"high": "High", "medium": "Medium", "low": "Low"}  # "holiday" and anything else -> None (unknown)


def parse_events(payload: object, *, fetched_at: int, classify, region_of) -> tuple[list[dict], float | None]:
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        raise ProviderFetchError("unexpected response format: missing 'events'")
    out: list[dict] = []
    for e in payload["events"]:
        if not isinstance(e, dict):
            continue
        title = clean_text(e.get("title"))
        cur = (e.get("currency") or "").strip().upper()
        ts = e.get("ts")
        if not title or cur not in CURRENCY_COUNTRY or isinstance(ts, bool) or not isinstance(ts, int | float):
            continue  # skip malformed rows rather than guess
        ts = int(ts)
        country = CURRENCY_COUNTRY[cur]
        status = (e.get("status") or "").lower()
        moved = clean_text(e.get("moved_from"), 40)
        desc = {"tentative": "Date/time tentative", "moved": f"Rescheduled from {moved}" if moved else "Rescheduled"}.get(status)
        out.append({
            "providerEventId": clean_text(e.get("id"), 180) or f"{cur}:{title}:{ts}",
            "eventName": title,
            "country": country,
            "region": region_of(country),
            "currency": cur,
            "category": classify(title),
            "impact": _IMPACT.get(str(e.get("impact", "")).lower()),
            "originalTimezone": "UTC",
            "timestamp": ts,
            "previousValue": clean_text(e.get("previous"), 64),
            "forecastValue": clean_text(e.get("forecast"), 64),
            "actualValue": clean_text(e.get("actual"), 64),
            "unit": None,  # provider embeds the unit in the value string (e.g. "1.33M", "-0.7%"); not split to avoid guessing
            "description": desc,
            "source": NAME,
            "fetchedAt": fetched_at,
        })
    gen = payload.get("generated_at")
    data_ts = None
    if isinstance(gen, str):
        try:
            data_ts = datetime.fromisoformat(gen.replace("Z", "+00:00")).astimezone(UTC).timestamp()
        except ValueError:
            pass
    return out, data_ts


class ShowMyTradesEconomic(EventProviderAdapter):
    def __init__(self) -> None:
        super().__init__(name=NAME, category="economic", min_interval_seconds=900)

    def is_configured(self) -> bool:
        return get_settings().events_showmytrades_enabled

    def _pull(self, etag):
        from app.services.economic_provider import classify_economic_category, country_to_region  # lazy: avoids import cycle

        payload, new_etag = fetch_json(URL, allowed_hosts=HOSTS, etag=etag)
        rows, data_ts = parse_events(payload, fetched_at=int(time.time()), classify=classify_economic_category, region_of=country_to_region)
        return rows, new_etag, data_ts

    def fetch_events(self, from_date: str, to_date: str) -> list[dict]:
        # The provider only serves "now-6h .. now+30d"; the service merges stored history for earlier dates.
        return self.fetch_all()
