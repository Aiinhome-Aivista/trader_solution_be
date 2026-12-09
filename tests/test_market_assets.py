from unittest.mock import patch

from app.services import market_service as ms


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


def test_options_chain_filtering_and_pagination():
    fake_chain = {
        "underlying": "AAPL",
        "underlyingName": "Apple Inc.",
        "underlyingPrice": 200.0,
        "currency": "USD",
        "exchange": "NASDAQ",
        "expirations": [1796774400],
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
        res = ms.get_options_chain("AAPL", option_type="call", min_oi=100, page=1, page_size=10)
    assert res.total == 1
    assert res.items[0].contractSymbol == "AAPL_C190"


def test_instrument_detail_handles_unavailable_quote():
    with patch.object(ms.provider, "get_batch_quotes", return_value={}):
        detail = ms.get_instrument_detail("USDINR=X")
    assert detail.symbol == "USDINR=X"
    assert detail.assetClass == "forex"
    assert detail.baseCurrency == "USD"
    assert detail.quoteCurrency == "INR"
    assert detail.price is None
