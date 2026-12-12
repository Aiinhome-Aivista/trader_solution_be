"""Yahoo Finance (keyless last-resort fallback), built on the existing crumb-aware YahooFundamentals client.

Unofficial endpoints: typically ~4 annual and ~5 quarterly periods, no filing dates or fiscal labels.
"""

from datetime import UTC, datetime

import httpx

from app.fundamentals.fields import KEYS
from app.fundamentals.providers.base import ProviderHttp, num, parse_date
from app.fundamentals.types import (
    NoData,
    NormalizedProfile,
    NormalizedStatement,
    NotSupported,
    ProviderRatios,
    ProviderUnavailable,
)
from app.providers.yahoo_fundamentals import FundamentalsError, SymbolNotFound, YahooFundamentals, _flat

MAP: dict[str, dict[str, str]] = {
    "income": {
        "total_revenue": "TotalRevenue",
        "operating_revenue": "OperatingRevenue",
        "cost_of_revenue": "CostOfRevenue",
        "gross_profit": "GrossProfit",
        "research_and_development": "ResearchAndDevelopment",
        "selling_general_admin": "SellingGeneralAndAdministration",
        "other_operating_expenses": "OtherOperatingExpenses",
        "total_operating_expenses": "OperatingExpense",
        "operating_income": "OperatingIncome",
        "ebitda": "EBITDA",
        "depreciation_amortization": "ReconciledDepreciation",
        "ebit": "EBIT",
        "interest_expense": "InterestExpense",
        "income_before_tax": "PretaxIncome",
        "income_tax_expense": "TaxProvision",
        "net_income": "NetIncome",
        "net_income_common": "NetIncomeCommonStockholders",
        "net_income_diluted": "DilutedNIAvailtoComStockholders",
        "eps_basic": "BasicEPS",
        "eps_diluted": "DilutedEPS",
        "shares_basic": "BasicAverageShares",
        "shares_diluted": "DilutedAverageShares",
    },
    "balance": {
        "cash_and_equivalents": "CashAndCashEquivalents",
        "short_term_investments": "OtherShortTermInvestments",
        "accounts_receivable": "AccountsReceivable",
        "inventory": "Inventory",
        "other_current_assets": "OtherCurrentAssets",
        "total_current_assets": "CurrentAssets",
        "ppe_net": "NetPPE",
        "goodwill": "Goodwill",
        "intangible_assets": "OtherIntangibleAssets",
        "long_term_investments": "LongTermEquityInvestment",
        "other_non_current_assets": "OtherNonCurrentAssets",
        "total_non_current_assets": "TotalNonCurrentAssets",
        "total_assets": "TotalAssets",
        "accounts_payable": "AccountsPayable",
        "short_term_debt": "CurrentDebt",
        "other_current_liabilities": "OtherCurrentLiabilities",
        "total_current_liabilities": "CurrentLiabilities",
        "long_term_debt": "LongTermDebt",
        "deferred_tax_liabilities": "NonCurrentDeferredTaxesLiabilities",
        "other_non_current_liabilities": "OtherNonCurrentLiabilities",
        "total_non_current_liabilities": "TotalNonCurrentLiabilitiesNetMinorityInterest",
        "total_liabilities": "TotalLiabilitiesNetMinorityInterest",
        "common_stock": "CommonStock",
        "retained_earnings": "RetainedEarnings",
        "additional_paid_in_capital": "AdditionalPaidInCapital",
        "treasury_stock": "TreasuryStock",
        "other_equity": "GainsLossesNotAffectingRetainedEarnings",
        "total_equity": "StockholdersEquity",
    },
    "cashflow": {
        "net_income": "NetIncomeFromContinuingOperations",
        "depreciation_amortization": "DepreciationAndAmortization",
        "stock_based_compensation": "StockBasedCompensation",
        "deferred_taxes": "DeferredIncomeTax",
        "change_in_working_capital": "ChangeInWorkingCapital",
        "other_operating": "OtherNonCashItems",
        "operating_cash_flow": "OperatingCashFlow",
        "capex": "CapitalExpenditure",
        "acquisitions": "PurchaseOfBusiness",
        "investments_purchased": "PurchaseOfInvestment",
        "investments_sold": "SaleOfInvestment",
        "investing_cash_flow": "InvestingCashFlow",
        "debt_issued": "IssuanceOfDebt",
        "debt_repaid": "RepaymentOfDebt",
        "stock_issuance": "IssuanceOfCapitalStock",
        "stock_repurchased": "RepurchaseOfCapitalStock",
        "dividends_paid": "CashDividendsPaid",
        "other_financing": "ProceedsPaymentFromOtherFinancingActivities",
        "financing_cash_flow": "FinancingCashFlow",
        "beginning_cash": "BeginningCashPosition",
        "net_change_in_cash": "ChangesInCash",
        "ending_cash": "EndCashPosition",
    },
}
assert all(set(m) <= KEYS[s] for s, m in MAP.items())
_SERIES = "/ws/fundamentals-timeseries/v1/finance/timeseries/"


class YahooProvider:
    name = "yahoo"

    def __init__(self, transport: httpx.BaseTransport | None = None, backoff: float = 0.5):
        self._http = ProviderHttp(
            "yahoo",
            "https://query1.finance.yahoo.com",
            headers={"User-Agent": "Mozilla/5.0 (compatible; TradersSolution/0.1)"},
            transport=transport,
            backoff=backoff,
        )
        self._yf = YahooFundamentals(transport=transport)

    def configured(self) -> bool:
        return True

    def statements(self, symbol: str, statement: str, period: str, limit: int) -> list[NormalizedStatement]:
        prefix = "annual" if period == "annual" else "quarterly"
        types = [prefix + t for t in MAP[statement].values()]
        payload = self._http.get(
            _SERIES + symbol,
            {"type": ",".join(types), "period1": 946684800, "period2": int(datetime.now(UTC).timestamp())},
        )
        results = ((payload.get("timeseries") or {}).get("result")) if isinstance(payload, dict) else None
        if not results:
            raise NoData("yahoo: no series")
        inverse = {prefix + v: k for k, v in MAP[statement].items()}
        by_date: dict[str, dict] = {}
        for res in results:
            t = ((res.get("meta") or {}).get("type") or [None])[0]
            key = inverse.get(t)
            for pt in res.get(t) or []:
                if not pt or not parse_date(pt.get("asOfDate")) or pt.get("periodType") not in ("12M", "3M"):
                    continue
                d = by_date.setdefault(pt["asOfDate"], {"vals": {}, "cur": None})
                d["cur"] = d["cur"] or (pt.get("currencyCode") or "").upper() or None
                if key and num(pt.get("reportedValue")) is not None:
                    d["vals"][key] = num(pt.get("reportedValue"))
        out = []
        for date_str, d in by_date.items():
            if not d["cur"] or not d["vals"]:
                continue
            vals = {k: d["vals"].get(k) for k in MAP[statement]}
            out.append(NormalizedStatement(statement, period, parse_date(date_str), d["cur"], vals, self.name))
        if not out:
            raise NoData("yahoo: no usable periods")
        return sorted(out, key=lambda s: s.period_end_date, reverse=True)[:limit]

    def profile(self, symbol: str) -> NormalizedProfile:
        try:
            res = self._yf._summary(symbol, "price,assetProfile")
        except SymbolNotFound:
            raise NoData("yahoo: unknown symbol") from None
        except FundamentalsError as e:
            raise ProviderUnavailable(str(e)) from None
        p, a = _flat(res.get("price")), _flat(res.get("assetProfile"))
        return NormalizedProfile(
            symbol=symbol,
            company_name=p.get("longName") or p.get("shortName"),
            source=self.name,
            exchange=p.get("exchangeName"),
            industry=a.get("industry"),
            sector=a.get("sector"),
            country=a.get("country"),
            website=a.get("website"),
            currency=(p.get("currency") or "").upper() or None,
            market_cap=num(p.get("marketCap")),
            description=a.get("longBusinessSummary"),
        )

    def ratios(self, symbol: str, period: str, limit: int) -> list[ProviderRatios]:
        raise NotSupported("yahoo: no provider-reported ratio history")
