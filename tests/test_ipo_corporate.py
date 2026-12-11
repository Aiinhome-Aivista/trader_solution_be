from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from app.services import ipo_corporate_service as ics
from app.services.ipo_corporate_provider import (
    CorporateActionsProvider,
    EventProviderError,
    IpoCalendarProvider,
    normalize_ipo_status,
)


def _sample_ipo(company: str, *, symbol=None, status="Upcoming", expected_date="2026-12-20", country="United States"):
    return {
        "companyName": company,
        "description": None,
        "symbol": symbol,
        "exchange": "NASDAQ",
        "country": country,
        "industry": "Technology",
        "expectedDate": expected_date,
        "priceRange": "18-20",
        "finalPrice": None,
        "sharesOffered": 10000000.0,
        "dealSize": 200000000.0,
        "status": status,
        "source": "Finnhub",
        "fetchedAt": 1796990000,
    }


def _sample_action(symbol: str, action_type: str, effective_date: str, *, country="United States"):
    return {
        "symbol": symbol,
        "companyName": f"{symbol} Corp",
        "exchange": "NASDAQ",
        "country": country,
        "actionType": action_type,
        "announcementDate": None,
        "effectiveDate": effective_date,
        "description": "10:1 stock split",
        "status": "Completed",
        "source": "Yahoo Finance",
        "fetchedAt": 1796990000,
    }


def test_ipo_status_normalization():
    assert normalize_ipo_status("expected") == "Upcoming"
    assert normalize_ipo_status("priced") == "Pricing"
    assert normalize_ipo_status("listed") == "Recently Listed"
    assert normalize_ipo_status("postponed") == "Postponed"
    assert normalize_ipo_status("withdrawn") == "Withdrawn"
    assert normalize_ipo_status("unknown") is None


def test_ipo_provider_dedupe_and_fallback():
    ip = IpoCalendarProvider()
    r1 = _sample_ipo("Acme AI", symbol="ACME")
    r1_dup = _sample_ipo("Acme AI", symbol="ACME")

    mock_fh = MagicMock()
    mock_fh.name = "Finnhub"
    mock_fh.is_configured.return_value = True
    mock_fh.fetch_ipos.side_effect = EventProviderError("429")

    mock_fmp = MagicMock()
    mock_fmp.name = "Financial Modeling Prep"
    mock_fmp.is_configured.return_value = True
    mock_fmp.fetch_ipos.return_value = [r1, r1_dup]

    ip.adapters = [mock_fh, mock_fmp]
    rows, src, configured = ip.fetch_ipos("2026-12-01", "2026-12-31")
    assert configured is True
    assert src == "Financial Modeling Prep"
    assert len(rows) == 1


def test_ipo_filtering_and_missing_fields():
    rows = [
        _sample_ipo("Alpha Tech", symbol="ALPH", status="Upcoming", expected_date="2026-12-20"),
        _sample_ipo("Beta Bio", symbol=None, status="Withdrawn", expected_date="2026-12-22"),
    ]
    with (
        patch.object(ics.ipo_provider, "fetch_ipos", return_value=(rows, "Finnhub", True)),
        patch.object(ics, "_cache_get", return_value=None),
        patch.object(ics, "_cache_set"),
    ):
        res = ics.get_ipo_events(None, status="Withdrawn", page=1, page_size=10)
    assert res.total == 1
    assert res.items[0].companyName == "Beta Bio"
    assert res.items[0].symbol is None
    assert res.items[0].finalPrice is None
    assert res.dataKind == "delayed"


def test_corporate_actions_provider_raises_when_all_fail():
    cp = CorporateActionsProvider()
    mock_y = MagicMock()
    mock_y.name = "Yahoo Finance"
    mock_y.is_configured.return_value = True
    mock_y.fetch_actions.side_effect = EventProviderError("timeout")
    cp.adapters = [mock_y]
    with pytest.raises(EventProviderError):
        cp.fetch_actions("2025-01-01", "2026-12-31")


def test_corporate_actions_filtering_bucketing_and_pagination():
    today = datetime.now(UTC).date()
    fut = (today + timedelta(days=10)).isoformat()
    recent = (today - timedelta(days=15)).isoformat()
    hist = (today - timedelta(days=200)).isoformat()

    rows = [
        _sample_action("NVDA", "Stock Splits", hist),
        _sample_action("SMCI", "Stock Splits", recent),
        _sample_action("ACME", "Reverse Stock Splits", fut),
    ]
    with (
        patch.object(ics.corp_provider, "fetch_actions", return_value=(rows, "Yahoo Finance")),
        patch.object(ics, "_cache_get", return_value=None),
        patch.object(ics, "_cache_set"),
    ):
        upcoming = ics.get_corporate_actions(None, bucket="upcoming", action_type="Reverse Stock Splits", page=1, page_size=10)
        hist_res = ics.get_corporate_actions(None, bucket="historical", page=1, page_size=10)

    assert upcoming.total == 1
    assert upcoming.items[0].symbol == "ACME"
    assert upcoming.items[0].bucket == "upcoming"
    assert upcoming.dataKind == "delayed"

    assert hist_res.total == 1
    assert hist_res.items[0].symbol == "NVDA"
    assert hist_res.items[0].bucket == "historical"
