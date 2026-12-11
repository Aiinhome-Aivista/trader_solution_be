from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

from app.schemas.events import ECONOMIC_CATEGORIES
from app.services import economic_service as es
from app.services.economic_provider import EconomicCalendarProvider, EconomicProviderError, classify_economic_category


def _sample_event(idx: int, *, country: str = "US", name: str = "CPI YoY", impact: str | None = "High", ts: int = 1796995800):
    return {
        "providerEventId": f"ev-{idx}",
        "eventName": name,
        "country": country,
        "region": "North America" if country == "US" else "India",
        "currency": "USD" if country == "US" else "INR",
        "category": classify_economic_category(name),
        "impact": impact,
        "originalTimezone": "UTC",
        "timestamp": ts,
        "previousValue": "2.6",
        "forecastValue": None if idx == 2 else "2.7",
        "actualValue": None,
        "unit": "%",
        "description": None,
        "source": "Financial Modeling Prep",
        "fetchedAt": 1796990000,
    }


def test_economic_categories_completeness():
    assert len(ECONOMIC_CATEGORIES) == 13
    assert "GDP" in ECONOMIC_CATEGORIES
    assert "Inflation / CPI" in ECONOMIC_CATEGORIES
    assert "Interest Rate Decisions" in ECONOMIC_CATEGORIES
    assert "Employment / NFP" in ECONOMIC_CATEGORIES


def test_provider_dedupe_and_fallback():
    ep = EconomicCalendarProvider()
    ev1 = _sample_event(1)
    ev1_dup = _sample_event(99)  # same country + eventName + timestamp

    mock_fmp = MagicMock()
    mock_fmp.name = "Financial Modeling Prep"
    mock_fmp.is_configured.return_value = True
    mock_fmp.fetch_events.side_effect = EconomicProviderError("timeout")

    mock_fh = MagicMock()
    mock_fh.name = "Finnhub"
    mock_fh.is_configured.return_value = True
    mock_fh.fetch_events.return_value = [ev1, ev1_dup]

    ep.adapters = [mock_fmp, mock_fh]
    items, src, configured = ep.fetch_events("2026-12-10", "2026-12-15")
    assert configured is True
    assert src == "Finnhub"
    assert len(items) == 1


def test_provider_unconfigured_returns_empty_without_fabrication():
    ep = EconomicCalendarProvider()
    for a in ep.adapters:
        a.is_configured = lambda: False  # type: ignore[method-assign]
    items, _, configured = ep.fetch_events("2026-12-10", "2026-12-15")
    assert configured is False
    assert items == []


def test_provider_raises_when_all_fail():
    ep = EconomicCalendarProvider()
    mock_fmp = MagicMock()
    mock_fmp.name = "Financial Modeling Prep"
    mock_fmp.is_configured.return_value = True
    mock_fmp.fetch_events.side_effect = EconomicProviderError("HTTP 403")
    ep.adapters = [mock_fmp]
    with pytest.raises(EconomicProviderError):
        ep.fetch_events("2026-12-10", "2026-12-15")


def test_economic_filtering_and_missing_values():
    ts = int(datetime(2026, 12, 11, 13, 30, tzinfo=UTC).timestamp())
    events = [
        _sample_event(1, country="US", name="US CPI YoY", impact="High", ts=ts),
        _sample_event(2, country="IN", name="India Industrial Production", impact="Medium", ts=ts + 3600),
    ]
    with (
        patch.object(es.provider, "fetch_events", return_value=(events, "Financial Modeling Prep", True)),
        patch.object(es, "_cache_get", return_value=None),
        patch.object(es, "_cache_set"),
    ):
        res = es.get_economic_events(
            None,
            country="IN",
            impact="Medium",
            from_date="2026-12-11",
            to_date="2026-12-11",
            tz="UTC",
        )
    assert res.total == 1
    assert res.items[0].country == "IN"
    assert res.items[0].forecastValue is None
    assert res.items[0].actualValue is None
    assert res.dataKind == "delayed"


def test_timezone_conversion_and_dst():
    # Winter (EST = UTC-5): 2026-01-15 13:30 UTC -> 08:30 America/New_York
    winter_ts = int(datetime(2026, 1, 15, 13, 30, tzinfo=UTC).timestamp())
    # Summer (EDT = UTC-4): 2026-07-15 13:30 UTC -> 09:30 America/New_York
    summer_ts = int(datetime(2026, 7, 15, 13, 30, tzinfo=UTC).timestamp())

    events = [
        _sample_event(1, name="Winter CPI", ts=winter_ts),
        _sample_event(2, name="Summer CPI", ts=summer_ts),
    ]
    with (
        patch.object(es.provider, "fetch_events", return_value=(events, "Financial Modeling Prep", True)),
        patch.object(es, "_cache_get", return_value=None),
        patch.object(es, "_cache_set"),
    ):
        winter = es.get_economic_events(None, from_date="2026-01-15", to_date="2026-01-15", tz="America/New_York")
        summer = es.get_economic_events(None, from_date="2026-07-15", to_date="2026-07-15", tz="America/New_York")

    assert winter.items[0].eventTime == "08:30"
    assert summer.items[0].eventTime == "09:30"
    assert winter.items[0].originalTimezone == "UTC"
