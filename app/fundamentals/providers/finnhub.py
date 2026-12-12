"""Finnhub (backup). Statements come from /stock/financials-reported (SEC XBRL as filed, mapped by us-gaap concept).

Faithfulness limits, enforced here rather than papered over:
* Coverage is essentially US filers (XBRL). Other symbols return no data and the service moves on.
* Quarterly income and cash-flow figures in 10-Q filings are year-to-date / duplicated per concept, so mapping
  them to discrete quarters would silently mislead. Those combinations raise NotSupported.
* XBRL has no EBITDA/EBIT line; those rows stay unavailable (calculated EBITDA is derived elsewhere, labelled).
"""

import httpx

from app.core.config import get_settings
from app.fundamentals.fields import KEYS
from app.fundamentals.providers.base import ProviderHttp, num, parse_date
from app.fundamentals.types import NoData, NormalizedProfile, NormalizedStatement, NotSupported, ProviderRatios

SECTION = {"income": "ic", "balance": "bs", "cashflow": "cf"}
_PRETAX = [
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
]

# canonical key -> (us-gaap concepts in priority order, sign multiplier)
MAP: dict[str, dict[str, tuple[list[str], int]]] = {
    "income": {
        "total_revenue": (
            [
                "Revenues",
                "RevenueFromContractWithCustomerExcludingAssessedTax",
                "RevenueFromContractWithCustomerIncludingAssessedTax",
                "SalesRevenueNet",
            ],
            1,
        ),
        "cost_of_revenue": (["CostOfRevenue", "CostOfGoodsAndServicesSold"], 1),
        "gross_profit": (["GrossProfit"], 1),
        "research_and_development": (["ResearchAndDevelopmentExpense"], 1),
        "selling_general_admin": (["SellingGeneralAndAdministrativeExpense"], 1),
        "total_operating_expenses": (["OperatingExpenses", "CostsAndExpenses"], 1),
        "operating_income": (["OperatingIncomeLoss"], 1),
        "depreciation_amortization": (["DepreciationDepletionAndAmortization", "DepreciationAndAmortization"], 1),
        "interest_expense": (["InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt"], 1),
        "income_before_tax": (_PRETAX, 1),
        "income_tax_expense": (["IncomeTaxExpenseBenefit"], 1),
        "net_income": (["NetIncomeLoss", "ProfitLoss"], 1),
        "net_income_common": (["NetIncomeLossAvailableToCommonStockholdersBasic"], 1),
        "net_income_diluted": (["NetIncomeLossAvailableToCommonStockholdersDiluted"], 1),
        "eps_basic": (["EarningsPerShareBasic"], 1),
        "eps_diluted": (["EarningsPerShareDiluted"], 1),
        "shares_basic": (["WeightedAverageNumberOfSharesOutstandingBasic"], 1),
        "shares_diluted": (["WeightedAverageNumberOfDilutedSharesOutstanding"], 1),
    },
    "balance": {
        "cash_and_equivalents": (
            ["CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"],
            1,
        ),
        "short_term_investments": (
            ["MarketableSecuritiesCurrent", "ShortTermInvestments", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"],
            1,
        ),
        "accounts_receivable": (["AccountsReceivableNetCurrent"], 1),
        "inventory": (["InventoryNet"], 1),
        "other_current_assets": (["OtherAssetsCurrent"], 1),
        "total_current_assets": (["AssetsCurrent"], 1),
        "ppe_net": (["PropertyPlantAndEquipmentNet"], 1),
        "goodwill": (["Goodwill"], 1),
        "intangible_assets": (["IntangibleAssetsNetExcludingGoodwill"], 1),
        "long_term_investments": (["LongTermInvestments", "MarketableSecuritiesNoncurrent"], 1),
        "other_non_current_assets": (["OtherAssetsNoncurrent"], 1),
        "total_non_current_assets": (["AssetsNoncurrent"], 1),
        "total_assets": (["Assets"], 1),
        "accounts_payable": (["AccountsPayableCurrent"], 1),
        "short_term_debt": (["ShortTermBorrowings", "CommercialPaper"], 1),
        "current_portion_ltd": (["LongTermDebtCurrent"], 1),
        "other_current_liabilities": (["OtherLiabilitiesCurrent"], 1),
        "total_current_liabilities": (["LiabilitiesCurrent"], 1),
        "long_term_debt": (["LongTermDebtNoncurrent"], 1),
        "deferred_tax_liabilities": (["DeferredIncomeTaxLiabilitiesNet"], 1),
        "other_non_current_liabilities": (["OtherLiabilitiesNoncurrent"], 1),
        "total_non_current_liabilities": (["LiabilitiesNoncurrent"], 1),
        "total_liabilities": (["Liabilities"], 1),
        "common_stock": (["CommonStocksIncludingAdditionalPaidInCapital", "CommonStockValue"], 1),
        "retained_earnings": (["RetainedEarningsAccumulatedDeficit"], 1),
        "additional_paid_in_capital": (["AdditionalPaidInCapital"], 1),
        "treasury_stock": (["TreasuryStockValue"], -1),
        "other_equity": (["AccumulatedOtherComprehensiveIncomeLossNetOfTax"], 1),
        "total_equity": (
            ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
            1,
        ),
        "total_liabilities_and_equity": (["LiabilitiesAndStockholdersEquity"], 1),
    },
    "cashflow": {
        "net_income": (["NetIncomeLoss", "ProfitLoss"], 1),
        "depreciation_amortization": (
            ["DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet"],
            1,
        ),
        "stock_based_compensation": (["ShareBasedCompensation"], 1),
        "deferred_taxes": (["DeferredIncomeTaxExpenseBenefit"], 1),
        "operating_cash_flow": (["NetCashProvidedByUsedInOperatingActivities"], 1),
        "capex": (["PaymentsToAcquirePropertyPlantAndEquipment"], -1),
        "acquisitions": (["PaymentsToAcquireBusinessesNetOfCashAcquired"], -1),
        "investments_purchased": (
            ["PaymentsToAcquireInvestments", "PaymentsToAcquireAvailableForSaleSecuritiesDebt"],
            -1,
        ),
        "investments_sold": (
            ["ProceedsFromSaleMaturityAndCollectionsOfInvestments", "ProceedsFromSaleOfAvailableForSaleSecuritiesDebt"],
            1,
        ),
        "investing_cash_flow": (["NetCashProvidedByUsedInInvestingActivities"], 1),
        "debt_issued": (["ProceedsFromIssuanceOfLongTermDebt"], 1),
        "debt_repaid": (["RepaymentsOfLongTermDebt"], -1),
        "stock_issuance": (["ProceedsFromIssuanceOfCommonStock"], 1),
        "stock_repurchased": (["PaymentsForRepurchaseOfCommonStock"], -1),
        "dividends_paid": (["PaymentsOfDividends", "PaymentsOfDividendsCommonStock"], -1),
        "financing_cash_flow": (["NetCashProvidedByUsedInFinancingActivities"], 1),
        "net_change_in_cash": (
            [
                "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseIncludingExchangeRateEffect",
                "CashAndCashEquivalentsPeriodIncreaseDecrease",
            ],
            1,
        ),
        "ending_cash": (
            ["CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "CashAndCashEquivalentsAtCarryingValue"],
            1,
        ),
    },
}
assert all(set(m) <= KEYS[s] for s, m in MAP.items())


def _concept(c: str) -> str:
    head, _, tail = c.partition("_")
    return tail if tail and head in ("us-gaap", "us") else c


class FinnhubProvider:
    name = "finnhub"

    def __init__(self, transport: httpx.BaseTransport | None = None, api_key: str | None = None, backoff: float = 0.5):
        s = get_settings()
        key = api_key if api_key is not None else (s.finnhub_api_key.get_secret_value() if s.finnhub_api_key else "")
        self._key = key.strip()
        self._http = ProviderHttp("finnhub", s.finnhub_base_url, transport=transport, backoff=backoff)

    def configured(self) -> bool:
        return bool(self._key)

    def _get(self, path: str, **params):
        return self._http.get(path, {**params, "token": self._key})

    def statements(self, symbol: str, statement: str, period: str, limit: int) -> list[NormalizedStatement]:
        if not self.configured():
            raise NotSupported("finnhub: no API key")
        if period == "quarterly" and statement in ("income", "cashflow"):
            raise NotSupported(
                "finnhub: quarterly income/cash-flow filings are year-to-date; not mapped to discrete quarters"
            )
        payload = self._get(
            "/stock/financials-reported", symbol=symbol, freq="annual" if period == "annual" else "quarterly"
        )
        data = payload.get("data") if isinstance(payload, dict) else None
        if not data:
            raise NoData("finnhub: no filings")
        out = []
        for f in data:
            if not isinstance(f, dict):
                continue
            end = parse_date(f.get("endDate"))
            items = [it for it in ((f.get("report") or {}).get(SECTION[statement]) or []) if isinstance(it, dict)]
            if not end or not items:
                continue
            by_concept: dict[str, dict] = {}
            for it in items:
                if it.get("concept"):
                    by_concept.setdefault(_concept(str(it["concept"])), it)  # first occurrence = primary presentation
            cur = next(
                (
                    str(it["unit"]).upper()
                    for it in items
                    if it.get("unit")
                    and "/" not in str(it["unit"])
                    and str(it["unit"]).lower() not in ("shares", "pure")
                ),
                "",
            )
            if not cur:
                continue
            vals: dict[str, float | None] = {}
            for key, (concepts, sign) in MAP[statement].items():
                v = next(
                    (
                        num(by_concept[c].get("value"))
                        for c in concepts
                        if c in by_concept and num(by_concept[c].get("value")) is not None
                    ),
                    None,
                )
                vals[key] = v * sign if v is not None else None
            if all(v is None for v in vals.values()):
                continue
            q = f.get("quarter")
            fp = "FY" if period == "annual" else (f"Q{q}" if q in (1, 2, 3, 4) else None)
            out.append(
                NormalizedStatement(
                    statement,
                    period,
                    end,
                    cur,
                    vals,
                    self.name,
                    fiscal_year=f["year"] if isinstance(f.get("year"), int) else None,
                    fiscal_period=fp,
                    reported_at=parse_date(f.get("filedDate")),
                )
            )
        if not out:
            raise NoData("finnhub: no usable periods")
        return sorted(out, key=lambda s: s.period_end_date, reverse=True)[:limit]

    def profile(self, symbol: str) -> NormalizedProfile:
        if not self.configured():
            raise NotSupported("finnhub: no API key")
        r = self._get("/stock/profile2", symbol=symbol)
        if not isinstance(r, dict) or not r.get("name"):
            raise NoData("finnhub: no profile")
        mc = num(r.get("marketCapitalization"))  # reported in millions
        return NormalizedProfile(
            symbol=symbol,
            company_name=r.get("name"),
            source=self.name,
            exchange=r.get("exchange"),
            industry=r.get("finnhubIndustry") or None,
            country=r.get("country") or None,
            website=r.get("weburl") or None,
            currency=(r.get("currency") or "").upper() or None,
            market_cap=mc * 1e6 if mc is not None else None,
        )

    def ratios(self, symbol: str, period: str, limit: int) -> list[ProviderRatios]:
        raise NotSupported("finnhub: provider-reported ratio history is not mapped")
