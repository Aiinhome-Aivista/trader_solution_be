"""Financial Modeling Prep (primary). Uses the /stable API: statements, ratios, key metrics and profile.

Plan limits are the provider's: free keys are limited to annual data, US symbols and few periods; such
restrictions surface as HTTP 402/403 -> NotSupported, and the service falls back to the next provider.
"""

import httpx

from app.core.config import get_settings
from app.fundamentals.fields import KEYS
from app.fundamentals.providers.base import ProviderHttp, num, parse_date
from app.fundamentals.types import NoData, NormalizedProfile, NormalizedStatement, NotSupported, ProviderRatios

ENDPOINT = {"income": "income-statement", "balance": "balance-sheet-statement", "cashflow": "cash-flow-statement"}

# canonical key -> FMP field names, first present wins (stable names first, then legacy v3 names)
MAP: dict[str, dict[str, list[str]]] = {
    "income": {
        "total_revenue": ["revenue"],
        "cost_of_revenue": ["costOfRevenue"],
        "gross_profit": ["grossProfit"],
        "research_and_development": ["researchAndDevelopmentExpenses"],
        "selling_general_admin": ["sellingGeneralAndAdministrativeExpenses"],
        "other_operating_expenses": ["otherExpenses"],
        "total_operating_expenses": ["operatingExpenses"],
        "operating_income": ["operatingIncome"],
        "ebitda": ["ebitda"],
        "depreciation_amortization": ["depreciationAndAmortization"],
        "ebit": ["ebit"],
        "interest_expense": ["interestExpense"],
        "income_before_tax": ["incomeBeforeTax"],
        "income_tax_expense": ["incomeTaxExpense"],
        "net_income": ["netIncome"],
        "net_income_common": ["bottomLineNetIncome"],
        "eps_basic": ["eps"],
        "eps_diluted": ["epsDiluted", "epsdiluted"],
        "shares_basic": ["weightedAverageShsOut"],
        "shares_diluted": ["weightedAverageShsOutDil"],
    },
    "balance": {
        "cash_and_equivalents": ["cashAndCashEquivalents"],
        "short_term_investments": ["shortTermInvestments"],
        "accounts_receivable": ["netReceivables", "accountsReceivables"],
        "inventory": ["inventory"],
        "other_current_assets": ["otherCurrentAssets"],
        "total_current_assets": ["totalCurrentAssets"],
        "ppe_net": ["propertyPlantEquipmentNet"],
        "goodwill": ["goodwill"],
        "intangible_assets": ["intangibleAssets"],
        "long_term_investments": ["longTermInvestments"],
        "other_non_current_assets": ["otherNonCurrentAssets"],
        "total_non_current_assets": ["totalNonCurrentAssets"],
        "total_assets": ["totalAssets"],
        "accounts_payable": ["accountPayables", "totalPayables"],
        "short_term_debt": ["shortTermDebt"],
        "other_current_liabilities": ["otherCurrentLiabilities"],
        "total_current_liabilities": ["totalCurrentLiabilities"],
        "long_term_debt": ["longTermDebt"],
        "deferred_tax_liabilities": ["deferredTaxLiabilitiesNonCurrent", "deferredIncomeTaxLiabilities"],
        "other_non_current_liabilities": ["otherNonCurrentLiabilities"],
        "total_non_current_liabilities": ["totalNonCurrentLiabilities"],
        "total_liabilities": ["totalLiabilities"],
        "common_stock": ["commonStock"],
        "retained_earnings": ["retainedEarnings"],
        "additional_paid_in_capital": ["additionalPaidInCapital"],
        "treasury_stock": ["treasuryStock"],
        "other_equity": ["accumulatedOtherComprehensiveIncomeLoss"],
        "total_equity": ["totalStockholdersEquity"],
        "total_liabilities_and_equity": ["totalLiabilitiesAndTotalEquity"],
    },
    "cashflow": {
        "net_income": ["netIncome"],
        "depreciation_amortization": ["depreciationAndAmortization"],
        "stock_based_compensation": ["stockBasedCompensation"],
        "deferred_taxes": ["deferredIncomeTax"],
        "change_in_working_capital": ["changeInWorkingCapital"],
        "other_operating": ["otherNonCashItems"],
        "operating_cash_flow": ["netCashProvidedByOperatingActivities", "operatingCashFlow"],
        "capex": ["investmentsInPropertyPlantAndEquipment", "capitalExpenditure"],
        "acquisitions": ["acquisitionsNet"],
        "investments_purchased": ["purchasesOfInvestments"],
        "investments_sold": ["salesMaturitiesOfInvestments"],
        "other_investing": ["otherInvestingActivities"],
        "investing_cash_flow": ["netCashProvidedByInvestingActivities"],
        "debt_issued": ["debtIssuance"],
        "debt_repaid": ["debtRepayment"],
        "net_debt_issuance": ["netDebtIssuance"],
        "stock_issuance": ["netStockIssuance", "commonStockIssued"],
        "stock_repurchased": ["commonStockRepurchased"],
        "dividends_paid": ["netDividendsPaid", "dividendsPaid"],
        "other_financing": ["otherFinancingActivities"],
        "financing_cash_flow": ["netCashProvidedByFinancingActivities"],
        "beginning_cash": ["cashAtBeginningOfPeriod"],
        "net_change_in_cash": ["netChangeInCash"],
        "ending_cash": ["cashAtEndOfPeriod"],
    },
}
assert all(set(m) <= KEYS[s] for s, m in MAP.items())

# canonical ratio key -> (FMP field, endpoint). Values are provider-reported and shown as such.
RATIO_MAP = {
    "gross_margin": ("grossProfitMargin", "ratios"),
    "operating_margin": ("operatingProfitMargin", "ratios"),
    "net_margin": ("netProfitMargin", "ratios"),
    "roe": ("returnOnEquity", "key-metrics"),
    "roa": ("returnOnAssets", "key-metrics"),
    "roic": ("returnOnInvestedCapital", "key-metrics"),
    "current_ratio": ("currentRatio", "ratios"),
    "quick_ratio": ("quickRatio", "ratios"),
    "cash_ratio": ("cashRatio", "ratios"),
    "debt_to_equity": ("debtToEquityRatio", "ratios"),
    "debt_to_assets": ("debtToAssetsRatio", "ratios"),
    "interest_coverage": ("interestCoverageRatio", "ratios"),
    "asset_turnover": ("assetTurnover", "ratios"),
    "inventory_turnover": ("inventoryTurnover", "ratios"),
    "receivables_turnover": ("receivablesTurnover", "ratios"),
    "pe": ("priceToEarningsRatio", "ratios"),
    "pb": ("priceToBookRatio", "ratios"),
    "ps": ("priceToSalesRatio", "ratios"),
    "ev": ("enterpriseValue", "key-metrics"),
    "ev_ebitda": ("evToEBITDA", "key-metrics"),
    "fcf_yield": ("freeCashFlowYield", "key-metrics"),
}


def _rows(payload) -> list[dict]:
    if isinstance(payload, dict):  # FMP reports errors (bad symbol, plan limits) as {"Error Message": "..."}
        msg = str(payload.get("Error Message") or payload.get("message") or "")
        if any(w in msg.lower() for w in ("limit", "subscription", "premium", "plan")):
            raise NotSupported("fmp: plan restriction")
        raise NoData("fmp: " + (msg[:80] or "error payload"))
    if not isinstance(payload, list):
        raise NoData("fmp: unexpected payload")
    return [r for r in payload if isinstance(r, dict)]


class FmpProvider:
    name = "fmp"

    def __init__(self, transport: httpx.BaseTransport | None = None, api_key: str | None = None, backoff: float = 0.5):
        s = get_settings()
        key = api_key if api_key is not None else (s.fmp_api_key.get_secret_value() if s.fmp_api_key else "")
        self._key = key.strip()
        self._http = ProviderHttp("fmp", s.fmp_base_url, transport=transport, backoff=backoff)

    def configured(self) -> bool:
        return bool(self._key)

    def _get(self, path: str, **params):
        return _rows(self._http.get("/" + path, {**params, "apikey": self._key}))

    def statements(self, symbol: str, statement: str, period: str, limit: int) -> list[NormalizedStatement]:
        if not self.configured():
            raise NotSupported("fmp: no API key")
        rows = self._get(
            ENDPOINT[statement], symbol=symbol, period="annual" if period == "annual" else "quarter", limit=limit
        )
        out = []
        for r in rows:
            end = parse_date(r.get("date"))
            cur = (r.get("reportedCurrency") or "").upper()
            if not end or not cur:
                continue  # a period without a date or currency cannot be placed safely
            vals = {
                k: next((num(r[f]) for f in fields if num(r.get(f)) is not None), None)
                for k, fields in MAP[statement].items()
            }
            if all(v is None for v in vals.values()):
                continue
            fy = r.get("fiscalYear") or r.get("calendarYear")
            fp = str(r.get("period") or "").upper()
            out.append(
                NormalizedStatement(
                    statement,
                    period,
                    end,
                    cur,
                    vals,
                    self.name,
                    fiscal_year=int(fy) if str(fy or "").isdigit() else None,
                    fiscal_period=fp if fp in ("FY", "Q1", "Q2", "Q3", "Q4") else None,
                    reported_at=parse_date(r.get("filingDate")),
                )
            )
        if not out:
            raise NoData("fmp: no usable periods")
        return sorted(out, key=lambda s: s.period_end_date, reverse=True)[:limit]

    def profile(self, symbol: str) -> NormalizedProfile:
        if not self.configured():
            raise NotSupported("fmp: no API key")
        rows = self._get("profile", symbol=symbol)
        if not rows:
            raise NoData("fmp: no profile")
        r = rows[0]
        return NormalizedProfile(
            symbol=symbol,
            company_name=r.get("companyName"),
            source=self.name,
            exchange=r.get("exchange") or r.get("exchangeFullName"),
            industry=r.get("industry") or None,
            sector=r.get("sector") or None,
            country=r.get("country") or None,
            website=r.get("website") or None,
            currency=(r.get("currency") or "").upper() or None,
            market_cap=num(r.get("marketCap")),
            description=r.get("description") or None,
        )

    def ratios(self, symbol: str, period: str, limit: int) -> list[ProviderRatios]:
        if not self.configured():
            raise NotSupported("fmp: no API key")
        fmp_period = "annual" if period == "annual" else "quarter"
        by_date: dict = {}
        for endpoint in ("ratios", "key-metrics"):
            try:
                rows = self._get(endpoint, symbol=symbol, period=fmp_period, limit=limit)
            except NoData:
                continue
            for r in rows:
                d = parse_date(r.get("date"))
                if not d:
                    continue
                entry = by_date.setdefault(d, {"fy": r.get("fiscalYear"), "vals": {}})
                for key, (field, ep) in RATIO_MAP.items():
                    if ep == endpoint and num(r.get(field)) is not None:
                        entry["vals"][key] = num(r.get(field))
        if not by_date:
            raise NoData("fmp: no ratios")
        return [
            ProviderRatios(d, e["vals"], self.name, int(e["fy"]) if str(e["fy"] or "").isdigit() else None)
            for d, e in sorted(by_date.items(), reverse=True)[:limit]
        ]
