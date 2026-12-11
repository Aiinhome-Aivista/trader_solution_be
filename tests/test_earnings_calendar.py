from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from app.services import earnings_service as es
from app.services.earnings_provider import EarningsCalendarProvider, EarningsProviderError, compute_surprise


def _sample_row(symbol: str, report_date: str, *, est_eps=None, act_eps=None, est_rev=None, act_rev=None, timing="BMO"):
    return {
        "symbol": symbol,
        "companyName": symbol,
        "exchange": None,
        "country": None,
        "sector": None,
        "reportDate": report_date,
        "timing": timing,
        "estimatedEps": est_eps,
        "reportedEps": act_eps,
        "estimatedRevenue": est_rev,
        "reportedRevenue": act_rev,
        "currency": None,
        "source": "Finnhub",
        "fetchedAt": 1796990000,
    }


def test_surprise_calculation_methodology():
    diff, pct = compute_surprise(2.20, 2.00)
    assert diff == 0.2
    assert pct == 10.0

    # Negative estimate
    diff_neg, pct_neg = compute_surprise(-0.50, -1.00)
    assert diff_neg == 0.5
    assert pct_neg == 50.0

    # Zero estimate: diff computed, pct is None (no division by zero)
    diff_z, pct_z = compute_surprise(0.10, 0.0)
    assert diff_z == 0.1
    assert pct_z is None

    # Missing estimate or actual: never assumes 0
    assert compute_surprise(1.5, None) == (None, None)
    assert compute_surprise(None, 1.5) == (None, None)


def test_earnings_provider_dedupe_and_fallback():
    ep = EarningsCalendarProvider()
    r1 = _sample_row("AAPL", "2026-12-15", est_eps=2.1)
    r1_dup = _sample_row("AAPL", "2026-12-15", est_eps=2.2)

    mock_fh = MagicMock()
    mock_fh.name = "Finnhub"
    mock_fh.is_configured.return_value = True
    mock_fh.fetch_earnings.side_effect = EarningsProviderError("429")

    mock_fmp = MagicMock()
    mock_fmp.name = "Financial Modeling Prep"
    mock_fmp.is_configured.return_value = True
    mock_fmp.fetch_earnings.return_value = [r1, r1_dup]

    ep.adapters = [mock_fh, mock_fmp]
    rows, src, configured = ep.fetch_earnings("2026-12-10", "2026-12-20")
    assert configured is True
    assert src == "Financial Modeling Prep"
    assert len(rows) == 1


def test_earnings_provider_raises_when_all_fail():
    ep = EarningsCalendarProvider()
    mock_fh = MagicMock()
    mock_fh.name = "Finnhub"
    mock_fh.is_configured.return_value = True
    mock_fh.fetch_earnings.side_effect = EarningsProviderError("timeout")
    ep.adapters = [mock_fh]
    with pytest.raises(EarningsProviderError):
        ep.fetch_earnings("2026-12-10", "2026-12-20")


def test_earnings_upcoming_past_filtering_and_pagination():
    today = datetime.now(UTC).date()
    past_d = (today - timedelta(days=3)).isoformat()
    today_d = today.isoformat()
    fut_d = (today + timedelta(days=5)).isoformat()

    rows = [
        _sample_row("AAPL", past_d, est_eps=2.0, act_eps=2.2, est_rev=100e9, act_rev=105e9, timing="AMC"),
        _sample_row("MSFT", today_d, est_eps=3.0, act_eps=None, timing="BMO"),
        _sample_row("NVDA", fut_d, est_eps=None, act_eps=None, timing="AMC"),
    ]
    with (
        patch.object(es.provider, "fetch_earnings", return_value=(rows, "Finnhub", True)),
        patch.object(es, "_cache_get", return_value=None),
        patch.object(es, "_cache_set"),
        patch.object(es.ms.provider, "get_batch_quotes", return_value={}),
    ):
        past = es.get_earnings_events(None, bucket="past", page=1, page_size=10)
        upcoming = es.get_earnings_events(None, bucket="upcoming", timing="AMC", page=1, page_size=10)

    assert past.total == 1
    assert past.items[0].symbol == "AAPL"
    assert past.items[0].epsSurprise == 0.2
    assert past.items[0].epsSurprisePct == 10.0
    assert past.items[0].revenueSurprise == 5e9

    assert upcoming.total == 1
    assert upcoming.items[0].symbol == "NVDA"
    assert upcoming.items[0].estimatedEps is None
    assert upcoming.items[0].epsSurprise is None
    assert upcoming.dataKind == "delayed"
