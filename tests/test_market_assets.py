from unittest.mock import patch

import pytest

from app.services import market_service as ms
from app.services.market_catalog import FUTURES, OPTION_UNDERLYINGS
from app.services.market_provider import UpstreamError, YahooFinanceProvider


def test_futures_catalog_completeness():
    assert len(FUTURES) == 16
    symbols = {f.symbol for f in FUTURES}
    expected = {
        "ES=F", "NQ=F", "YM=F", "RTY=F",
        "CL=F", "BZ=F", "NG=F",
        "GC=F", "SI=F", "HG=F", "PL=F",
        "ZC=F", "ZW=F", "ZS=F",
        "ZB=F", "ZN=F",
    }
    assert symbols == expected
    assert {f.category for f in FUTURES} == {"Equity Index", "Energy", "Metals", "Agriculture", "Rates"}
    for f in FUTURES:
        assert f.underlying
        assert f.contract_size
        assert f.exchange


def test_futures_listing_filters_sorting_and_missing_fields():
    fake_quotes = {
        "ES=F": {
            "symbol": "ES=F",
            "name": "E-Mini S&P 500",
            "price": 6050.25,
            "prevClose": 6025.0,
            "change": 25.25,
            "changePct": 0.42,
            "volume": 1200000,
            "expiry": "2026-12-18",
            "asOf": 1700000000,
        },
        "NQ=F": {
            "symbol": "NQ=F",
            "name": "Nasdaq 100 E-mini",
            "price": 21500.0,
            "prevClose": 21400.0,
            "change": 100.0,
            "changePct": 0.47,
            "volume": None,
            "expiry": None,
            "asOf": 1700000000,
        },
    }
    with patch.object(ms.provider, "get_batch_quotes", return_value=fake_quotes):
        res = ms.list_instruments("futures", category="Equity Index", sort_by="price", sort_dir="desc", page=1, page_size=10)
    assert res.total == 4
    assert res.dataKind == "delayed"
    assert res.source == "Yahoo Finance"
    assert res.items[0].symbol == "NQ=F"
    assert res.items[0].volume is None
    assert res.items[1].symbol == "ES=F"
    assert res.items[1].expiry == "2026-12-18"
    # YM=F and RTY=F have no live quote; fields remain None (never fabricated)
    assert res.items[2].price is None


def test_provider_batch_quotes_falls_back_to_chart_on_upstream_error():
    p = YahooFinanceProvider()
    fallback_quote = [{"symbol": "ES=F", "name": "E-Mini S&P 500", "price": 6000.0}]
    with (
        patch.object(p, "_fetch_batch_chunk", side_effect=UpstreamError("429")),
        patch.object(p, "get_quotes_with_spark", return_value=fallback_quote) as mock_spark,
    ):
        out = p.get_batch_quotes(["ES=F"])
    mock_spark.assert_called_once_with(["ES=F"])
    assert out["ES=F"]["price"] == 6000.0


def test_list_instruments_filters_sorts_and_paginates():
    fake_quotes = {
        "SPY": {
            "symbol": "SPY",
            "name": "SPDR S&P 500",
            "price": 500.0,
            "prevClose": 495.0,
            "change": 5.0,
            "changePct": 1.01,
            "volume": 1000000,
            "aum": 500e9,
            "asOf": 1700000000,
        },
        "NIFTYBEES.NS": {
            "symbol": "NIFTYBEES.NS",
            "name": "Nippon Nifty 50 BeES",
            "price": 250.0,
            "prevClose": 248.0,
            "change": 2.0,
            "changePct": 0.8,
            "volume": 500000,
            "aum": 3e9,
            "asOf": 1700000000,
        },
    }
    with patch.object(ms.provider, "get_batch_quotes", return_value=fake_quotes):
        res = ms.list_instruments("etfs", country="India", max_expense_ratio=0.10, page=1, page_size=10)
    assert res.total == 3  # CPSEETF.NS, NIFTYBEES.NS, SETFNIF50.NS
    nifty = next(x for x in res.items if x.symbol == "NIFTYBEES.NS")
    assert nifty.price == 250.0
    assert nifty.dataKind == "delayed"


def test_options_underlyings_include_required_defaults():
    required = {"AAPL", "MSFT", "NVDA", "TSLA", "AMZN", "GOOGL", "META", "SPY", "QQQ", "IWM", "DIA"}
    assert required.issubset(set(OPTION_UNDERLYINGS))


def test_options_chain_filtering_sorting_and_pagination():
    fake_chain = {
        "underlying": "AAPL",
        "underlyingName": "Apple Inc.",
        "underlyingPrice": 200.0,
        "currency": "USD",
        "exchange": "NASDAQ",
        "expirations": [1796774400, 1797379200],
        "selectedExpiration": 1796774400,
        "asOf": 1700000000,
        "contracts": [
            {
                "contractSymbol": "AAPL_C190",
                "underlying": "AAPL",
                "optionType": "call",
                "strike": 190.0,
                "expiration": 1796774400,
                "expiryDate": "2026-12-09",
                "lastPrice": 12.0,
                "change": 1.0,
                "changePct": 9.0,
                "bid": 11.9,
                "ask": 12.1,
                "volume": 100,
                "openInterest": 500,
                "impliedVolatility": 25.0,
                "inTheMoney": True,
            },
            {
                "contractSymbol": "AAPL_C205",
                "underlying": "AAPL",
                "optionType": "call",
                "strike": 205.0,
                "expiration": 1796774400,
                "expiryDate": "2026-12-09",
                "lastPrice": None,
                "change": None,
                "changePct": None,
                "bid": None,
                "ask": None,
                "volume": None,
                "openInterest": 250,
                "impliedVolatility": 40.0,
                "inTheMoney": False,
            },
            {
                "contractSymbol": "AAPL_P210",
                "underlying": "AAPL",
                "optionType": "put",
                "strike": 210.0,
                "expiration": 1796774400,
                "expiryDate": "2026-12-09",
                "lastPrice": 14.0,
                "change": -0.5,
                "changePct": -3.4,
                "bid": 13.8,
                "ask": 14.2,
                "volume": 50,
                "openInterest": 50,
                "impliedVolatility": 30.0,
                "inTheMoney": True,
            },
        ],
    }
    with patch.object(ms.provider, "get_options_chain", return_value=fake_chain):
        res = ms.get_options_chain("AAPL", option_type="call", min_strike=195, min_oi=100, min_iv=30, page=1, page_size=10)
    assert res.total == 1
    assert res.items[0].contractSymbol == "AAPL_C205"
    assert res.items[0].lastPrice is None
    assert res.dataKind == "delayed"
    assert res.source == "Yahoo Finance"


def test_options_chain_propagates_upstream_error():
    with (
        patch.object(ms.provider, "get_options_chain", side_effect=UpstreamError("HTTP 429")),
        pytest.raises(UpstreamError),
    ):
        ms.get_options_chain("AAPL")


def test_instrument_detail_handles_unavailable_quote():
    with patch.object(ms.provider, "get_batch_quotes", return_value={}):
        detail = ms.get_instrument_detail("USDINR=X")
    assert detail.symbol == "USDINR=X"
    assert detail.assetClass == "forex"
    assert detail.baseCurrency == "USD"
    assert detail.quoteCurrency == "INR"
    assert detail.price is None
