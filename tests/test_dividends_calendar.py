from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from app.services import dividend_service as ds
from app.services.dividend_provider import DividendCalendarProvider, DividendProviderError


def _sample_div(symbol: str, ex_date: str, *, amount=1.0, yld=2.0, trailing=1.9, forward=2.1, currency="USD", country="United States"):
    return {
        "symbol": symbol,
        "companyName": f"{symbol} Corp",
        "exchange": "NYSE",
        "country": country,
        "sector": "Consumer",
        "dividendAmount": amount,
        "dividendYield": yld,
        "trailingYield": trailing,
        "forwardYield": forward,
        "exDividendDate": ex_date,
        "recordDate": None,
        "paymentDate": None,
        "declarationDate": None,
        "frequency": "Quarterly" if amount is not None else None,
        "currency": currency,
        "source": "Yahoo Finance",
        "fetchedAt": 1796990000,
    }


def test_dividend_provider_dedupe_and_fallback():
    dp = DividendCalendarProvider()
    d1 = _sample_div("AAPL", "2026-12-15")
    d1_dup = _sample_div("AAPL", "2026-12-15", amount=1.1)

    mock_fmp = MagicMock()
    mock_fmp.name = "Financial Modeling Prep"
    mock_fmp.is_configured.return_value = True
    mock_fmp.fetch_dividends.side_effect = DividendProviderError("403")

    mock_yahoo = MagicMock()
    mock_yahoo.name = "Yahoo Finance"
    mock_yahoo.is_configured.return_value = True
    mock_yahoo.fetch_dividends.return_value = [d1, d1_dup]

    dp.adapters = [mock_fmp, mock_yahoo]
    rows, src = dp.fetch_dividends("2026-12-01", "2026-12-31")
    assert src == "Yahoo Finance"
    assert len(rows) == 1


def test_dividend_provider_raises_when_all_fail():
    dp = DividendCalendarProvider()
    mock_yahoo = MagicMock()
    mock_yahoo.name = "Yahoo Finance"
    mock_yahoo.is_configured.return_value = True
    mock_yahoo.fetch_dividends.side_effect = DividendProviderError("timeout")
    dp.adapters = [mock_yahoo]
    with pytest.raises(DividendProviderError):
        dp.fetch_dividends("2026-12-01", "2026-12-31")


def test_dividends_filtering_sorting_missing_values_and_pagination():
    today = datetime.now(UTC).date()
    fut1 = (today + timedelta(days=5)).isoformat()
    fut2 = (today + timedelta(days=10)).isoformat()
    past1 = (today - timedelta(days=5)).isoformat()

    rows = [
        _sample_div("KO", fut1, amount=0.50, yld=3.1, trailing=3.0, forward=3.1, currency="USD"),
        _sample_div("TCS.NS", fut2, amount=None, yld=None, trailing=None, forward=None, currency="INR", country="India"),
        _sample_div("JNJ", past1, amount=1.24, yld=2.5, trailing=2.5, forward=2.6, currency="USD"),
    ]
    with (
        patch.object(ds.provider, "fetch_dividends", return_value=(rows, "Yahoo Finance")),
        patch.object(ds, "_cache_get", return_value=None),
        patch.object(ds, "_cache_set"),
    ):
        upcoming = ds.get_dividend_events(
            None, bucket="upcoming", min_yield=2.0, sort_by="dividendYield", sort_dir="desc", page=1, page_size=10
        )
        india = ds.get_dividend_events(None, country="India", page=1, page_size=10)

    assert upcoming.total == 1
    assert upcoming.items[0].symbol == "KO"
    assert upcoming.items[0].trailingYield == 3.0
    assert upcoming.items[0].forwardYield == 3.1
    assert upcoming.dataKind == "delayed"

    assert india.total == 1
    assert india.items[0].currency == "INR"
    assert india.items[0].dividendAmount is None
    assert india.items[0].dividendYield is None
