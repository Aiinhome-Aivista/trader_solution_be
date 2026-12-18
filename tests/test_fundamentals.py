from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.core.database import get_db
from app.main import app
from app.services import fundamentals_service as fs
from app.services.fundamentals_provider import FundamentalsProvider, FundamentalsProviderError


def _fake_db():
    yield MagicMock()


def _income_row(year: int, rev: float, gp: float, op: float, ni: float, eps: float | None):
    return {
        "periodEndDate": f"{year}-09-30",
        "fiscalYear": year,
        "fiscalPeriod": "FY",
        "currency": "USD",
        "reportedAt": f"{year}-10-30",
        "source": "Yahoo Finance",
        "fetchedAt": 1796990000,
        "totalRevenue": rev,
        "operatingRevenue": rev,
        "costOfRevenue": rev - gp,
        "grossProfit": gp,
        "researchAndDevelopment": 30e9,
        "sellingGeneralAndAdmin": 25e9,
        "otherOperatingExpenses": None,
        "totalOperatingExpenses": 55e9,
        "operatingIncome": op,
        "ebitda": op + 10e9,
        "depreciationAndAmortization": 10e9,
        "ebit": op,
        "interestExpense": 3e9,
        "incomeBeforeTax": op - 3e9,
        "incomeTaxExpense": 15e9,
        "netIncome": ni,
        "netIncomeCommon": ni,
        "basicEps": eps,
        "dilutedEps": eps,
        "basicShares": 15e9,
        "dilutedShares": 15e9,
    }


def _balance_row(year: int, assets: float, liab: float, equity: float):
    return {
        "periodEndDate": f"{year}-09-30",
        "fiscalYear": year,
        "fiscalPeriod": "FY",
        "currency": "USD",
        "reportedAt": f"{year}-10-30",
        "source": "Yahoo Finance",
        "fetchedAt": 1796990000,
        "cashAndEquivalents": 30e9,
        "shortTermInvestments": 20e9,
        "accountsReceivable": 30e9,
        "inventory": 7e9,
        "otherCurrentAssets": 13e9,
        "totalCurrentAssets": 100e9,
        "propertyPlantEquipment": 45e9,
        "goodwill": None,
        "intangibleAssets": None,
        "longTermInvestments": 100e9,
        "otherNonCurrentAssets": 55e9,
        "totalNonCurrentAssets": assets - 100e9,
        "totalAssets": assets,
        "accountsPayable": 60e9,
        "shortTermDebt": 10e9,
        "currentPortionLongTermDebt": 10e9,
        "otherCurrentLiabilities": 20e9,
        "totalCurrentLiabilities": 90e9,
        "longTermDebt": 90e9,
        "deferredTaxLiabilities": None,
        "otherNonCurrentLiabilities": liab - 180e9,
        "totalNonCurrentLiabilities": liab - 90e9,
        "totalLiabilities": liab,
        "commonStock": 70e9,
        "retainedEarnings": equity - 70e9,
        "additionalPaidInCapital": None,
        "treasuryStock": None,
        "otherEquity": None,
        "totalEquity": equity,
        "totalDebt": 100e9,
    }


def _cashflow_row(year: int, ocf: float, capex: float | None):
    fcf = (ocf - abs(capex)) if capex is not None else None
    return {
        "periodEndDate": f"{year}-09-30",
        "fiscalYear": year,
        "fiscalPeriod": "FY",
        "currency": "USD",
        "reportedAt": f"{year}-10-30",
        "source": "Yahoo Finance",
        "fetchedAt": 1796990000,
        "netIncome": 95e9,
        "depreciationAndAmortization": 10e9,
        "stockBasedCompensation": None,
        "deferredTaxes": None,
        "changesInWorkingCapital": None,
        "otherOperatingActivities": None,
        "operatingCashFlow": ocf,
        "capitalExpenditures": capex,
        "acquisitions": None,
        "investmentsPurchased": None,
        "investmentsSold": None,
        "otherInvestingActivities": None,
        "investingCashFlow": capex,
        "debtIssued": None,
        "debtRepaid": None,
        "stockIssued": None,
        "stockRepurchased": None,
        "dividendsPaid": -15e9,
        "otherFinancingActivities": None,
        "financingCashFlow": -80e9,
        "beginningCash": None,
        "netChangeInCash": 5e9,
        "endingCash": None,
        "freeCashFlow": fcf,
    }


def test_provider_fallback():
    fp = FundamentalsProvider()
    mock_fmp = MagicMock()
    mock_fmp.is_configured.return_value = True
    mock_fmp.fetch_statement.side_effect = FundamentalsProviderError("403")

    mock_yahoo = MagicMock()
    mock_yahoo.is_configured.return_value = True
    mock_yahoo.fetch_statement.return_value = [_income_row(2026, 400e9, 180e9, 120e9, 95e9, 6.33)]

    fp.adapters = [mock_fmp, mock_yahoo]
    rows = fp.fetch_statement("AAPL", "income", "annual")
    assert len(rows) == 1
    assert rows[0]["totalRevenue"] == 400e9


def test_growth_accounting_equation_and_ratios():
    inc = fs._enrich_income([
        _income_row(2026, 400e9, 180e9, 120e9, 100e9, 6.67),
        _income_row(2025, 350e9, 150e9, 100e9, 80e9, 5.33),
    ])
    assert inc[0].revenueGrowthPct == 14.29
    assert inc[1].revenueGrowthPct is None  # no prior period

    bal = fs._enrich_balance([_balance_row(2026, 350e9, 280e9, 70e9)])
    assert bal[0].accountingEquationValid is True
    assert bal[0].equationDiff == 0.0
    assert bal[0].workingCapital == 10e9
    assert bal[0].netDebt == 70e9

    cf = fs._enrich_cashflow([_cashflow_row(2026, 110e9, -10e9)])
    assert cf[0].freeCashFlow == 100e9

    ratios = fs.compute_ratios_from_statements(inc, bal, cf, price=200.0, market_cap=3000e9)
    assert ratios[0].grossMargin == 45.0
    assert ratios[0].currentRatio == 1.11
    assert ratios[0].peRatio == 29.99


def test_all_seven_fundamentals_endpoints():
    app.dependency_overrides[get_db] = _fake_db
    client = TestClient(app)
    prof = {
        "symbol": "AAPL",
        "companyName": "Apple Inc.",
        "sector": "Technology",
        "industry": "Consumer Electronics",
        "country": "United States",
        "exchange": "NasdaqGS",
        "currency": "USD",
        "website": "https://apple.com",
        "description": "Tech",
        "marketCap": 3000e9,
        "price": 200.0,
        "source": "Yahoo Finance",
        "updatedAt": 1796990000,
    }
    try:
        with (
            patch("app.services.fundamentals_service.cache_get", return_value=None),
            patch("app.services.fundamentals_service.cache_set"),
            patch.object(fs.provider, "fetch_profile", return_value=prof),
            patch.object(
                fs.provider,
                "fetch_statement",
                side_effect=lambda sym, st, pt, limit=8: (
                    [_income_row(2026, 400e9, 180e9, 120e9, 100e9, 6.67)]
                    if st == "income"
                    else [_balance_row(2026, 350e9, 280e9, 70e9)]
                    if st == "balance"
                    else [_cashflow_row(2026, 110e9, -10e9)]
                ),
            ),
            patch.object(fs.ms.provider, "get_batch_quotes", return_value={"AAPL": {"price": 200.0, "marketCap": 3000e9}}),
        ):
            for url in (
                "/api/v1/fundamentals/AAPL/profile",
                "/api/v1/fundamentals/AAPL/summary?period=annual",
                "/api/v1/fundamentals/AAPL/financials?statement=income&period=annual",
                "/api/v1/fundamentals/AAPL/income-statement?period=quarterly",
                "/api/v1/fundamentals/AAPL/balance-sheet?period=annual",
                "/api/v1/fundamentals/AAPL/cash-flow?period=annual",
                "/api/v1/fundamentals/AAPL/ratios?period=annual",
            ):
                r = client.get(url)
                assert r.status_code == 200, f"{url} -> {r.status_code}: {r.text}"
    finally:
        app.dependency_overrides.clear()


def test_profile_provider_price_and_observed_at_provenance() -> None:
    from app.services.fundamentals_provider import (
        FinnhubFundamentalsProvider,
        FmpFundamentalsProvider,
        YahooFundamentalsProvider,
    )

    # 1. FMP extracts price and keeps observedAt=None
    fmp = FmpFundamentalsProvider()
    with (
        patch.object(fmp, "_key", return_value="fake-key"),
        patch(
            "app.services.fundamentals_provider._http_get_json",
            return_value=[{"companyName": "Apple Inc.", "mktCap": 3e12, "price": 195.5, "currency": "USD"}],
        ),
    ):
        p_fmp = fmp.fetch_profile("AAPL")
    assert p_fmp["price"] == 195.5
    assert p_fmp["marketCap"] == 3e12
    assert p_fmp["observedAt"] is None
    assert isinstance(p_fmp["updatedAt"], int)

    # 2. Finnhub retains price=None and observedAt=None
    fh = FinnhubFundamentalsProvider()
    with (
        patch.object(fh, "_key", return_value="fake-key"),
        patch(
            "app.services.fundamentals_provider._http_get_json",
            return_value={"name": "Apple Inc.", "marketCapitalization": 3000000.0, "currency": "USD"},
        ),
    ):
        p_fh = fh.fetch_profile("AAPL")
    assert p_fh["price"] is None
    assert p_fh["marketCap"] == 3000000.0 * 1e6
    assert p_fh["observedAt"] is None

    # 3-8. Yahoo extracts regularMarketPrice, regularMarketTime, marketCap, currency; handles missing/invalid timestamp
    yh = YahooFundamentalsProvider()
    with patch.object(
        yh,
        "_quote_summary",
        return_value=(
            {"assetProfile": {"country": "United States"}, "financialData": {}},
            {
                "longName": "Apple Inc.",
                "currency": "USD",
                "marketCap": 3e12,
                "regularMarketPrice": 201.25,
                "regularMarketTime": 1796980000,
            },
        ),
    ):
        p_yh = yh.fetch_profile("AAPL")
    assert p_yh["price"] == 201.25
    assert p_yh["marketCap"] == 3e12
    assert p_yh["currency"] == "USD"
    assert p_yh["observedAt"] == 1796980000
    assert p_yh["updatedAt"] != 1796980000

    for bad_ts in (None, 0, -5, "bad", float("nan")):
        with patch.object(
            yh,
            "_quote_summary",
            return_value=(
                {"assetProfile": {}, "financialData": {}},
                {"longName": "Apple Inc.", "currency": "USD", "marketCap": 3e12, "regularMarketPrice": 201.25, "regularMarketTime": bad_ts},
            ),
        ):
            p_bad = yh.fetch_profile("AAPL")
        assert p_bad["price"] == 201.25
        assert p_bad["marketCap"] == 3e12
        assert p_bad["observedAt"] is None


def test_profile_cache_preserves_observed_at_and_legacy_none() -> None:
    fake_cache: dict = {}
    fresh_prof = {
        "symbol": "AAPL",
        "companyName": "Apple Inc.",
        "currency": "USD",
        "marketCap": 3e12,
        "price": 201.25,
        "source": "Yahoo Finance",
        "updatedAt": 1796990000,
        "observedAt": 1796980000,
    }
    with (
        patch("app.services.fundamentals_service.cache_get", side_effect=lambda k: fake_cache.get(k)),
        patch("app.services.fundamentals_service.cache_set", side_effect=lambda k, v, ttl=None: fake_cache.__setitem__(k, v)),
        patch.object(fs.provider, "fetch_profile", return_value=fresh_prof),
    ):
        r1 = fs.get_profile(None, "AAPL")
        assert r1.observedAt == 1796980000
        # Cached hit retains original observedAt
        r2 = fs.get_profile(None, "AAPL")
        assert r2.observedAt == 1796980000
        assert r2.updatedAt == 1796990000

    # Legacy cached profile without observedAt loads with None
    legacy_cache = {
        "fund:prof:AAPL": {
            "symbol": "AAPL",
            "companyName": "Apple Inc.",
            "currency": "USD",
            "marketCap": 3e12,
            "source": "Financial Modeling Prep",
            "updatedAt": 1796990000,
        }
    }
    with patch("app.services.fundamentals_service.cache_get", side_effect=lambda k: legacy_cache.get(k)):
        r_leg = fs.get_profile(None, "AAPL")
    assert r_leg.observedAt is None
