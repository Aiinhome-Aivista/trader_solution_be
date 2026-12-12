"""Provider adapters against mocked HTTP (never the live services)."""

import httpx
import pytest

from app.fundamentals.providers.base import ProviderHttp, num, reset_cooldowns
from app.fundamentals.providers.finnhub import FinnhubProvider
from app.fundamentals.providers.fmp import FmpProvider
from app.fundamentals.providers.yahoo import YahooProvider
from app.fundamentals.types import NoData, NotSupported, ProviderUnavailable, RateLimited


@pytest.fixture(autouse=True)
def _clean():
    reset_cooldowns()


def transport(handler):
    return httpx.MockTransport(handler)


FMP_INCOME = [
    {
        "date": "2024-09-28",
        "symbol": "AAPL",
        "reportedCurrency": "USD",
        "fiscalYear": "2024",
        "period": "FY",
        "filingDate": "2024-11-01",
        "revenue": 391035000000,
        "costOfRevenue": 210352000000,
        "grossProfit": 180683000000,
        "operatingIncome": 123216000000,
        "netIncome": 93736000000,
        "epsDiluted": 6.08,
        "eps": 6.11,
        "weightedAverageShsOutDil": 15408095000,
        "ebitda": 134661000000,
    },
    {
        "date": "2023-09-30",
        "symbol": "AAPL",
        "reportedCurrency": "USD",
        "fiscalYear": "2023",
        "period": "FY",
        "revenue": 383285000000,
        "grossProfit": 169148000000,
        "netIncome": 96995000000,
    },
    {"date": "2022-09-24", "reportedCurrency": "", "revenue": 1},  # no currency -> unusable, must be dropped
    {"date": "2021-09-25", "reportedCurrency": "USD"},  # nothing reported -> dropped
]


def test_fmp_income_mapping_missing_values_and_dropped_rows():
    seen = {}

    def handler(req: httpx.Request):
        seen.update(dict(req.url.params), path=req.url.path)
        return httpx.Response(200, json=FMP_INCOME)

    p = FmpProvider(transport(handler), api_key="K")
    out = p.statements("AAPL", "income", "quarterly", 5)
    assert seen["period"] == "quarter" and seen["symbol"] == "AAPL" and seen["path"].endswith("/income-statement")
    assert [s.period_end_date.year for s in out] == [2024, 2023]
    a = out[0]
    assert (
        a.currency == "USD"
        and a.fiscal_year == 2024
        and a.fiscal_period == "FY"
        and a.reported_at.isoformat() == "2024-11-01"
    )
    assert (
        a.values["total_revenue"] == 391035000000 and a.values["eps_diluted"] == 6.08 and a.values["eps_basic"] == 6.11
    )
    assert a.values["research_and_development"] is None  # absent -> None, never 0
    assert out[1].values["operating_income"] is None


def test_fmp_cashflow_and_balance_field_names():
    cf = [
        {
            "date": "2024-09-28",
            "reportedCurrency": "USD",
            "netCashProvidedByOperatingActivities": 118254000000,
            "capitalExpenditure": -9447000000,
            "commonStockRepurchased": -94949000000,
            "netDividendsPaid": -15234000000,
        }
    ]
    bs = [
        {
            "date": "2024-09-28",
            "reportedCurrency": "USD",
            "totalAssets": 364980000000,
            "netReceivables": 66243000000,
            "totalStockholdersEquity": 56950000000,
            "longTermDebt": 85750000000,
        }
    ]
    p = FmpProvider(transport(lambda r: httpx.Response(200, json=cf if "cash-flow" in r.url.path else bs)), api_key="K")
    c = p.statements("AAPL", "cashflow", "annual", 1)[0].values
    assert (
        c["operating_cash_flow"] == 118254000000
        and c["capex"] == -9447000000
        and c["stock_repurchased"] == -94949000000
    )
    b = p.statements("AAPL", "balance", "annual", 1)[0].values
    assert (
        b["total_assets"] == 364980000000
        and b["accounts_receivable"] == 66243000000
        and b["long_term_debt"] == 85750000000
    )


def test_fmp_plan_restriction_and_missing_key():
    assert not FmpProvider(transport(lambda r: httpx.Response(200, json=[])), api_key="").configured()
    with pytest.raises(NotSupported):
        FmpProvider(transport(lambda r: httpx.Response(200, json=[])), api_key="").statements(
            "AAPL", "income", "annual", 1
        )
    with pytest.raises(NotSupported):
        FmpProvider(transport(lambda r: httpx.Response(402, json={})), api_key="K").statements(
            "AAPL", "income", "quarterly", 1
        )
    with pytest.raises(NotSupported):  # FMP signals plan limits inside a 200 body too
        FmpProvider(
            transport(lambda r: httpx.Response(200, json={"Error Message": "Premium Endpoint: upgrade your plan"})),
            api_key="K",
        ).statements("AAPL", "income", "annual", 1)
    with pytest.raises(NoData):
        FmpProvider(transport(lambda r: httpx.Response(200, json=[])), api_key="K").statements(
            "ZZZZ", "income", "annual", 1
        )


def test_fmp_profile_and_ratios():
    def handler(r: httpx.Request):
        p = r.url.path
        if p.endswith("/profile"):
            return httpx.Response(
                200,
                json=[
                    {
                        "companyName": "Apple Inc.",
                        "exchange": "NASDAQ",
                        "currency": "usd",
                        "sector": "Technology",
                        "industry": "Consumer Electronics",
                        "country": "US",
                        "website": "https://apple.com",
                        "marketCap": 3.4e12,
                        "description": "Makes phones.",
                    }
                ],
            )
        if p.endswith("/ratios"):
            return httpx.Response(
                200,
                json=[{"date": "2024-09-28", "fiscalYear": "2024", "grossProfitMargin": 0.462, "currentRatio": 0.867}],
            )
        return httpx.Response(200, json=[{"date": "2024-09-28", "returnOnEquity": 1.645, "evToEBITDA": 25.1}])

    p = FmpProvider(transport(handler), api_key="K")
    pr = p.profile("AAPL")
    assert pr.company_name == "Apple Inc." and pr.currency == "USD" and pr.market_cap == 3.4e12
    r = p.ratios("AAPL", "annual", 3)[0]
    assert r.values["gross_margin"] == 0.462 and r.values["roe"] == 1.645 and r.values["ev_ebitda"] == 25.1


def test_retry_with_backoff_then_success_and_exhaustion():
    calls = {"n": 0}

    def flaky(r):
        calls["n"] += 1
        return httpx.Response(503) if calls["n"] < 3 else httpx.Response(200, json=FMP_INCOME)

    out = FmpProvider(transport(flaky), api_key="K", backoff=0).statements("AAPL", "income", "annual", 2)
    assert calls["n"] == 3 and len(out) == 2
    with pytest.raises(ProviderUnavailable):
        FmpProvider(transport(lambda r: httpx.Response(500)), api_key="K", backoff=0).statements(
            "AAPL", "income", "annual", 2
        )


def test_rate_limit_sets_cooldown_and_skips_network():
    calls = {"n": 0}

    def limited(r):
        calls["n"] += 1
        return httpx.Response(429, headers={"Retry-After": "30"})

    p = FmpProvider(transport(limited), api_key="K", backoff=0)
    with pytest.raises(RateLimited):
        p.statements("AAPL", "income", "annual", 1)
    with pytest.raises(RateLimited):
        p.statements("AAPL", "balance", "annual", 1)
    assert calls["n"] == 1  # second call short-circuited by the cooldown, no request sent


def test_provider_errors_never_leak_the_api_key(caplog):
    def boom(r):
        raise httpx.ConnectError("could not connect to https://x?apikey=SECRETKEY")

    with caplog.at_level("DEBUG"), pytest.raises(ProviderUnavailable) as ei:
        FmpProvider(transport(boom), api_key="SECRETKEY", backoff=0).statements("AAPL", "income", "annual", 1)
    assert "SECRETKEY" not in caplog.text and "SECRETKEY" not in str(ei.value)


def test_num_never_turns_missing_into_zero():
    assert (
        num(None) is None and num("") is None and num(True) is None and num(float("nan")) is None and num("abc") is None
    )
    assert num("12.5") == 12.5 and num(0) == 0.0 and num({"raw": 3}) == 3.0


def fh_item(concept, value, unit="usd"):
    return {"concept": f"us-gaap_{concept}", "label": concept, "unit": unit, "value": value}


FINNHUB = {
    "symbol": "AAPL",
    "data": [
        {
            "year": 2024,
            "quarter": 0,
            "form": "10-K",
            "endDate": "2024-09-28 00:00:00",
            "filedDate": "2024-11-01 00:00:00",
            "report": {
                "bs": [
                    fh_item("Assets", 364980000000),
                    fh_item("StockholdersEquity", 56950000000),
                    fh_item("LongTermDebtNoncurrent", 85750000000),
                    fh_item("TreasuryStockValue", 100),
                ],
                "ic": [
                    fh_item("RevenueFromContractWithCustomerExcludingAssessedTax", 391035000000),
                    fh_item("NetIncomeLoss", 93736000000),
                    fh_item("EarningsPerShareDiluted", 6.08, "usd/shares"),
                ],
                "cf": [
                    fh_item("NetCashProvidedByUsedInOperatingActivities", 118254000000),
                    fh_item("PaymentsToAcquirePropertyPlantAndEquipment", 9447000000),
                    fh_item("PaymentsForRepurchaseOfCommonStock", 94949000000),
                ],
            },
        },
    ],
}


def test_finnhub_xbrl_mapping_signs_and_units():
    p = FinnhubProvider(transport(lambda r: httpx.Response(200, json=FINNHUB)), api_key="K")
    inc = p.statements("AAPL", "income", "annual", 3)[0]
    assert inc.currency == "USD" and inc.fiscal_year == 2024 and inc.fiscal_period == "FY"
    assert (
        inc.values["total_revenue"] == 391035000000
        and inc.values["eps_diluted"] == 6.08
        and inc.values["gross_profit"] is None
    )
    cf = p.statements("AAPL", "cashflow", "annual", 3)[0].values
    assert cf["capex"] == -9447000000 and cf["stock_repurchased"] == -94949000000  # outflows normalised to negative
    bs = p.statements("AAPL", "balance", "annual", 3)[0].values
    assert bs["total_assets"] == 364980000000 and bs["treasury_stock"] == -100


def test_finnhub_refuses_ytd_quarterly_flows_but_serves_quarterly_balance():
    p = FinnhubProvider(transport(lambda r: httpx.Response(200, json=FINNHUB)), api_key="K")
    with pytest.raises(NotSupported):
        p.statements("AAPL", "income", "quarterly", 4)
    with pytest.raises(NotSupported):
        p.statements("AAPL", "cashflow", "quarterly", 4)
    assert p.statements("AAPL", "balance", "quarterly", 4)[0].values["total_assets"] == 364980000000


def test_finnhub_no_data_and_profile():
    with pytest.raises(NoData):
        FinnhubProvider(transport(lambda r: httpx.Response(200, json={"data": []})), api_key="K").statements(
            "ZZ", "balance", "annual", 1
        )
    p = FinnhubProvider(
        transport(
            lambda r: httpx.Response(
                200,
                json={
                    "name": "Apple Inc",
                    "exchange": "NASDAQ NMS",
                    "currency": "USD",
                    "marketCapitalization": 3400000,
                    "finnhubIndustry": "Technology",
                },
            )
        ),
        api_key="K",
    )
    pr = p.profile("AAPL")
    assert pr.market_cap == 3.4e12 and pr.industry == "Technology"


def yahoo_series(prefix, items, cur="USD"):
    res = []
    for name, points in items.items():
        t = prefix + name
        res.append(
            {
                "meta": {"symbol": ["AAPL"], "type": [t]},
                "timestamp": [1],
                t: [
                    {"asOfDate": d, "periodType": pt, "currencyCode": cur, "reportedValue": {"raw": v}}
                    for d, pt, v in points
                ],
            }
        )
    return {"timeseries": {"result": res, "error": None}}


def test_yahoo_timeseries_mapping_filters_trailing_and_requires_currency():
    payload = yahoo_series(
        "annual",
        {
            "OperatingRevenue": [("2024-09-30", "12M", 391e9), ("2023-09-30", "12M", 383e9)],
            "NetIncome": [("2024-09-30", "12M", 93e9), ("2023-09-30", "TTM", 1.0)],
            "TotalRevenue": [],
        },
    )
    y = YahooProvider(transport(lambda r: httpx.Response(200, json=payload)), backoff=0)
    out = y.statements("AAPL", "income", "annual", 5)
    assert [s.period_end_date.isoformat() for s in out] == ["2024-09-30", "2023-09-30"]
    assert out[0].values["operating_revenue"] == 391e9 and out[0].values["total_revenue"] is None
    assert out[0].fiscal_year is None and out[0].fiscal_period is None  # not stated by Yahoo, so not invented
    with pytest.raises(NoData):
        YahooProvider(
            transport(lambda r: httpx.Response(200, json={"timeseries": {"result": [], "error": None}})), backoff=0
        ).statements("AAPL", "income", "annual", 5)


def test_provider_http_does_not_retry_auth_failures():
    calls = {"n": 0}

    def forbidden(r):
        calls["n"] += 1
        return httpx.Response(403)

    with pytest.raises(NotSupported):
        ProviderHttp("t", "https://example.test", transport=transport(forbidden), backoff=0).get("/x", {})
    assert calls["n"] == 1
