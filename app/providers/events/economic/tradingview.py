"""TradingView economic calendar adapter (keyless JSON, historical actuals & forecasts)."""
import json
import time
import urllib.request
from datetime import UTC, datetime, timedelta

from app.providers.events.base import EventProviderAdapter, ProviderFetchError, clean_text

NAME = "TradingView"
URL = "https://economic-calendar.tradingview.com/events"
HOSTS = frozenset({"economic-calendar.tradingview.com"})
COUNTRIES = "US,EU,GB,JP,IN,AU,CA,CH,CN,NZ"
_IMPACT = {1: "High", 0: "Medium", -1: "Low"}


def _fmt_num(val, unit: str | None, scale: str | None) -> str | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        s = f"{val:g}"
        if scale:
            s = f"{s}{scale}"
        if unit == "%":
            s = f"{s}%"
        return s
    return clean_text(str(val), 64)


class TradingViewEconomic(EventProviderAdapter):
    complementary = True

    def __init__(self) -> None:
        super().__init__(name=NAME, category="economic", min_interval_seconds=600)

    def is_configured(self) -> bool:
        return True

    def fetch_events(self, from_date: str, to_date: str) -> list[dict]:
        from app.services.economic_provider import classify_economic_category, country_to_region

        try:
            lo = datetime.fromisoformat(from_date).replace(tzinfo=UTC)
        except ValueError:
            lo = datetime.now(UTC) - timedelta(days=7)
        try:
            hi = datetime.fromisoformat(to_date).replace(tzinfo=UTC) + timedelta(days=1)
        except ValueError:
            hi = datetime.now(UTC) + timedelta(days=14)

        url = (
            f"{URL}?from={lo.strftime('%Y-%m-%dT%H:%M:%S.000Z')}"
            f"&to={hi.strftime('%Y-%m-%dT%H:%M:%S.000Z')}&countries={COUNTRIES}"
        )
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Origin": "https://www.tradingview.com",
                "Referer": "https://www.tradingview.com/",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            raise ProviderFetchError(f"TradingView economic calendar failed: {e}") from e
        rows = payload.get("result") if isinstance(payload, dict) else []
        if not isinstance(rows, list):
            return []

        now = int(time.time())
        out: list[dict] = []
        for x in rows:
            if not isinstance(x, dict):
                continue
            title = clean_text(x.get("title"), 255)
            country = (x.get("country") or "").strip().upper()
            raw_dt = x.get("date")
            if not title or not country or not isinstance(raw_dt, str):
                continue
            try:
                ts = int(datetime.fromisoformat(raw_dt.replace("Z", "+00:00")).astimezone(UTC).timestamp())
            except ValueError:
                continue
            unit = clean_text(x.get("unit"), 32)
            scale = clean_text(x.get("scale"), 8)
            out.append({
                "providerEventId": clean_text(x.get("id"), 180) or f"tv:{country}:{title}:{ts}",
                "eventName": title,
                "country": country,
                "region": country_to_region(country),
                "currency": (x.get("currency") or "").strip().upper() or None,
                "category": classify_economic_category(title),
                "impact": _IMPACT.get(x.get("importance")),
                "originalTimezone": "UTC",
                "timestamp": ts,
                "previousValue": _fmt_num(x.get("previous"), unit, scale),
                "forecastValue": _fmt_num(x.get("forecast"), unit, scale),
                "actualValue": _fmt_num(x.get("actual"), unit, scale),
                "unit": unit if unit != "%" else None,
                "description": clean_text(x.get("comment"), 1000),
                "sourceUrl": clean_text(x.get("source_url"), 512),
                "source": NAME,
                "fetchedAt": now,
            })
        return out
