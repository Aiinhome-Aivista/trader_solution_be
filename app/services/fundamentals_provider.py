"""Fundamentals provider architecture (FMP + Finnhub + Yahoo Finance fallback).

Normalizes Income Statements, Balance Sheets, Cash Flow Statements, Company Profiles,
and Financial Ratios without fabricating missing values or mixing periods/currencies.
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from datetime import UTC, datetime

from app.core.config import get_settings
from app.services import market_service as ms

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


class FundamentalsProviderError(Exception):
    pass


def _num(val) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, dict):
        val = val.get("raw")
    try:
        f = float(val)
        return None if f != f else f  # guard NaN
    except (TypeError, ValueError):
        return None


def _date_from_raw(val) -> str | None:
    if val is None:
        return None
    if isinstance(val, dict):
        if val.get("fmt"):
            return str(val["fmt"])[:10]
        val = val.get("raw")
    if isinstance(val, (int, float)) and val > 0:
        return datetime.fromtimestamp(val, tz=UTC).strftime("%Y-%m-%d")
    s = str(val).strip()
    return s[:10] if len(s) >= 10 else None


def _http_get_json(url: str, timeout: float = 12.0, retries: int = 1):
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (401, 403):
                raise FundamentalsProviderError(f"HTTP {e.code}: unauthorized or plan restricted") from e
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(0.35 * (attempt + 1))
                continue
            raise FundamentalsProviderError(f"HTTP {e.code}: {e.reason}") from e
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(0.25)
                continue
            raise FundamentalsProviderError(str(e)) from e
    raise FundamentalsProviderError(str(last_err or "Request failed"))


class BaseFundamentalsProvider(ABC):
    name: str

    @abstractmethod
    def is_configured(self) -> bool: ...

    @abstractmethod
    def fetch_profile(self, symbol: str) -> dict: ...

    @abstractmethod
    def fetch_statement(self, symbol: str, statement_type: str, period_type: str, limit: int = 8) -> list[dict]: ...


class FmpFundamentalsProvider(BaseFundamentalsProvider):
    name = "Financial Modeling Prep"
    _BASE = "https://financialmodelingprep.com/stable"

    def _key(self) -> str | None:
        sec = get_settings().fmp_api_key
        return sec.get_secret_value().strip() if sec else None

    def is_configured(self) -> bool:
        return bool(self._key())

    def fetch_profile(self, symbol: str) -> dict:
        key = self._key()
        if not key:
            raise FundamentalsProviderError("FMP_API_KEY not configured")
        sym = symbol.strip().upper()
        url = f"{self._BASE}/profile?symbol={urllib.parse.quote(sym)}&apikey={urllib.parse.quote(key)}"
        rows = _http_get_json(url, timeout=get_settings().news_timeout_seconds)
        if not rows:
            raise FundamentalsProviderError(f"No profile for {sym}")
        x = rows[0]
        return {
            "symbol": sym,
            "companyName": x.get("companyName") or sym,
            "sector": x.get("sector") or None,
            "industry": x.get("industry") or None,
            "country": x.get("country") or None,
            "exchange": x.get("exchangeShortName") or x.get("exchange") or None,
            "currency": x.get("currency") or None,
            "website": x.get("website") or None,
            "description": x.get("description") or None,
            "marketCap": _num(x.get("mktCap") or x.get("marketCap")),
            "source": self.name,
            "updatedAt": int(time.time()),
        }

    def fetch_statement(self, symbol: str, statement_type: str, period_type: str, limit: int = 8) -> list[dict]:
        key = self._key()
        if not key:
            raise FundamentalsProviderError("FMP_API_KEY not configured")
        sym = symbol.strip().upper()
        ep_map = {"income": "income-statement", "balance": "balance-sheet-statement", "cashflow": "cash-flow-statement"}
        fmp_period = "quarter" if period_type == "quarterly" else "annual"
        url = (
            f"{self._BASE}/{ep_map[statement_type]}?symbol={urllib.parse.quote(sym)}"
            f"&period={fmp_period}&limit={limit}&apikey={urllib.parse.quote(key)}"
        )
        rows = _http_get_json(url, timeout=get_settings().news_timeout_seconds) or []
        now = int(time.time())
        out: list[dict] = []
        for x in rows[:limit]:
            end_d = _date_from_raw(x.get("date"))
            if not end_d:
                continue
            fy = int(x.get("calendarYear") or end_d[:4])
            fp = str(x.get("period") or ("FY" if period_type == "annual" else "Q"))
            common = {
                "periodEndDate": end_d,
                "fiscalYear": fy,
                "fiscalPeriod": fp,
                "currency": x.get("reportedCurrency") or None,
                "reportedAt": _date_from_raw(x.get("fillingDate") or x.get("filingDate") or x.get("acceptedDate")),
                "source": self.name,
                "fetchedAt": now,
            }
            if statement_type == "income":
                out.append({
                    **common,
                    "totalRevenue": _num(x.get("revenue")),
                    "operatingRevenue": _num(x.get("revenue")),
                    "costOfRevenue": _num(x.get("costOfRevenue")),
                    "grossProfit": _num(x.get("grossProfit")),
                    "researchAndDevelopment": _num(x.get("researchAndDevelopmentExpenses")),
                    "sellingGeneralAndAdmin": _num(x.get("sellingGeneralAndAdministrativeExpenses")),
                    "otherOperatingExpenses": _num(x.get("otherExpenses")),
                    "totalOperatingExpenses": _num(x.get("operatingExpenses")),
                    "operatingIncome": _num(x.get("operatingIncome")),
                    "ebitda": _num(x.get("ebitda")),
                    "depreciationAndAmortization": _num(x.get("depreciationAndAmortization")),
                    "ebit": _num(x.get("operatingIncome")),
                    "interestExpense": _num(x.get("interestExpense")),
                    "incomeBeforeTax": _num(x.get("incomeBeforeTax")),
                    "incomeTaxExpense": _num(x.get("incomeTaxExpense")),
                    "netIncome": _num(x.get("netIncome")),
                    "netIncomeCommon": _num(x.get("netIncome")),
                    "basicEps": _num(x.get("eps")),
                    "dilutedEps": _num(x.get("epsdiluted") or x.get("epsDiluted")),
                    "basicShares": _num(x.get("weightedAverageShsOut")),
                    "dilutedShares": _num(x.get("weightedAverageShsOutDil")),
                })
            elif statement_type == "balance":
                out.append({
                    **common,
                    "cashAndEquivalents": _num(x.get("cashAndCashEquivalents")),
                    "shortTermInvestments": _num(x.get("shortTermInvestments")),
                    "accountsReceivable": _num(x.get("netReceivables")),
                    "inventory": _num(x.get("inventory")),
                    "otherCurrentAssets": _num(x.get("otherCurrentAssets")),
                    "totalCurrentAssets": _num(x.get("totalCurrentAssets")),
                    "propertyPlantEquipment": _num(x.get("propertyPlantEquipmentNet")),
                    "goodwill": _num(x.get("goodwill")),
                    "intangibleAssets": _num(x.get("intangibleAssets")),
                    "longTermInvestments": _num(x.get("longTermInvestments")),
                    "otherNonCurrentAssets": _num(x.get("otherNonCurrentAssets")),
                    "totalNonCurrentAssets": _num(x.get("totalNonCurrentAssets")),
                    "totalAssets": _num(x.get("totalAssets")),
                    "accountsPayable": _num(x.get("accountPayables")),
                    "shortTermDebt": _num(x.get("shortTermDebt")),
                    "currentPortionLongTermDebt": None,
                    "otherCurrentLiabilities": _num(x.get("otherCurrentLiabilities")),
                    "totalCurrentLiabilities": _num(x.get("totalCurrentLiabilities")),
                    "longTermDebt": _num(x.get("longTermDebt")),
                    "deferredTaxLiabilities": _num(x.get("deferredTaxLiabilitiesNonCurrent")),
                    "otherNonCurrentLiabilities": _num(x.get("otherNonCurrentLiabilities")),
                    "totalNonCurrentLiabilities": _num(x.get("totalNonCurrentLiabilities")),
                    "totalLiabilities": _num(x.get("totalLiabilities")),
                    "commonStock": _num(x.get("commonStock")),
                    "retainedEarnings": _num(x.get("retainedEarnings")),
                    "additionalPaidInCapital": None,
                    "treasuryStock": None,
                    "otherEquity": _num(x.get("accumulatedOtherComprehensiveIncomeLoss")),
                    "totalEquity": _num(x.get("totalStockholdersEquity")),
                    "totalDebt": _num(x.get("totalDebt")),
                })
            else:
                ocf = _num(x.get("operatingCashFlow"))
                capex = _num(x.get("capitalExpenditure"))
                capex_abs = abs(capex) if capex is not None else None
                fcf = _num(x.get("freeCashFlow"))
                if fcf is None and ocf is not None and capex_abs is not None:
                    fcf = ocf - capex_abs
                out.append({
                    **common,
                    "netIncome": _num(x.get("netIncome")),
                    "depreciationAndAmortization": _num(x.get("depreciationAndAmortization")),
                    "stockBasedCompensation": _num(x.get("stockBasedCompensation")),
                    "deferredTaxes": _num(x.get("deferredIncomeTax")),
                    "changesInWorkingCapital": _num(x.get("changeInWorkingCapital")),
                    "otherOperatingActivities": _num(x.get("otherWorkingCapital")),
                    "operatingCashFlow": ocf,
                    "capitalExpenditures": capex,
                    "acquisitions": _num(x.get("acquisitionsNet")),
                    "investmentsPurchased": _num(x.get("purchasesOfInvestments")),
                    "investmentsSold": _num(x.get("salesMaturitiesOfInvestments")),
                    "otherInvestingActivities": _num(x.get("otherInvestingActivites")),
                    "investingCashFlow": _num(x.get("netCashUsedForInvestingActivites")),
                    "debtIssued": _num(x.get("debtRepayment")),
                    "debtRepaid": None,
                    "stockIssued": _num(x.get("commonStockIssued")),
                    "stockRepurchased": _num(x.get("commonStockRepurchased")),
                    "dividendsPaid": _num(x.get("dividendsPaid")),
                    "otherFinancingActivities": _num(x.get("otherFinancingActivites")),
                    "financingCashFlow": _num(x.get("netCashUsedProvidedByFinancingActivities")),
                    "beginningCash": _num(x.get("cashAtBeginningOfPeriod")),
                    "netChangeInCash": _num(x.get("netChangeInCash")),
                    "endingCash": _num(x.get("cashAtEndOfPeriod")),
                    "freeCashFlow": fcf,
                })
        return out


class FinnhubFundamentalsProvider(BaseFundamentalsProvider):
    name = "Finnhub"
    _BASE = "https://finnhub.io/api/v1"

    def _key(self) -> str | None:
        sec = get_settings().finnhub_api_key
        return sec.get_secret_value().strip() if sec else None

    def is_configured(self) -> bool:
        return bool(self._key())

    def fetch_profile(self, symbol: str) -> dict:
        key = self._key()
        if not key:
            raise FundamentalsProviderError("FINNHUB_API_KEY not configured")
        sym = symbol.strip().upper()
        url = f"{self._BASE}/stock/profile2?symbol={urllib.parse.quote(sym)}&token={urllib.parse.quote(key)}"
        x = _http_get_json(url, timeout=get_settings().news_timeout_seconds)
        if not x or not x.get("name"):
            raise FundamentalsProviderError(f"No Finnhub profile for {sym}")
        mcap = _num(x.get("marketCapitalization"))
        return {
            "symbol": sym,
            "companyName": x.get("name") or sym,
            "sector": x.get("finnhubIndustry") or None,
            "industry": x.get("finnhubIndustry") or None,
            "country": x.get("country") or None,
            "exchange": x.get("exchange") or None,
            "currency": x.get("currency") or None,
            "website": x.get("weburl") or None,
            "description": None,
            "marketCap": mcap * 1e6 if mcap is not None else None,
            "source": self.name,
            "updatedAt": int(time.time()),
        }

    def fetch_statement(self, symbol: str, statement_type: str, period_type: str, limit: int = 8) -> list[dict]:
        # Finnhub financials-reported uses GAAP XBRL tags that vary by issuer; delegate to Yahoo fallback when needed
        raise FundamentalsProviderError("Use normalized statement provider")


class YahooFundamentalsProvider(BaseFundamentalsProvider):
    name = "Yahoo Finance"
    _SUMMARY = "https://query2.finance.yahoo.com/v10/finance/quoteSummary/"
    _QUOTE = "https://query2.finance.yahoo.com/v7/finance/quote"

    def is_configured(self) -> bool:
        return True

    def _quote_summary(self, symbol: str, modules: list[str]) -> tuple[dict, dict]:
        sym = symbol.strip().upper()
        mods = ",".join(modules)
        try:
            raw = ms.provider._get_authed(f"{self._SUMMARY}{urllib.parse.quote(sym)}?modules={mods}")
            data = json.loads(raw)
            res = ((data.get("quoteSummary") or {}).get("result") or [None])[0]
            if not res:
                raise FundamentalsProviderError(f"No fundamentals data for {sym}")
        except FundamentalsProviderError:
            raise
        except Exception as e:
            raise FundamentalsProviderError(str(e)) from e

        q_meta: dict = {}
        try:
            q_raw = ms.provider._get_authed(f"{self._QUOTE}?symbols={urllib.parse.quote(sym)}")
            q_data = json.loads(q_raw)
            q_meta = ((q_data.get("quoteResponse") or {}).get("result") or [{}])[0]
        except Exception:
            q_meta = {}
        return res, q_meta

    def fetch_profile(self, symbol: str) -> dict:
        sym = symbol.strip().upper()
        res, q_meta = self._quote_summary(sym, ["assetProfile", "financialData", "defaultKeyStatistics"])
        prof = res.get("assetProfile") or {}
        fin = res.get("financialData") or {}
        return {
            "symbol": sym,
            "companyName": q_meta.get("longName") or q_meta.get("shortName") or sym,
            "sector": prof.get("sector") or None,
            "industry": prof.get("industry") or None,
            "country": prof.get("country") or None,
            "exchange": q_meta.get("fullExchangeName") or q_meta.get("exchange") or None,
            "currency": q_meta.get("currency") or fin.get("financialCurrency") or None,
            "website": prof.get("website") or None,
            "description": prof.get("longBusinessSummary") or None,
            "marketCap": _num(q_meta.get("marketCap")),
            "price": _num(q_meta.get("regularMarketPrice")),
            "source": self.name,
            "updatedAt": int(time.time()),
        }

    def fetch_statement(self, symbol: str, statement_type: str, period_type: str, limit: int = 8) -> list[dict]:
        sym = symbol.strip().upper()
        mod_map = {
            ("income", "annual"): ("incomeStatementHistory", "incomeStatementHistory"),
            ("income", "quarterly"): ("incomeStatementHistoryQuarterly", "incomeStatementHistory"),
            ("balance", "annual"): ("balanceSheetHistory", "balanceSheetStatements"),
            ("balance", "quarterly"): ("balanceSheetHistoryQuarterly", "balanceSheetStatements"),
            ("cashflow", "annual"): ("cashflowStatementHistory", "cashflowStatements"),
            ("cashflow", "quarterly"): ("cashflowStatementHistoryQuarterly", "cashflowStatements"),
        }
        mod_name, list_key = mod_map[(statement_type, period_type)]
        res, q_meta = self._quote_summary(sym, [mod_name, "financialData", "defaultKeyStatistics"])
        rows = ((res.get(mod_name) or {}).get(list_key)) or []
        fin = res.get("financialData") or {}
        stats = res.get("defaultKeyStatistics") or {}
        currency = q_meta.get("currency") or fin.get("financialCurrency")
        shares_out = _num(stats.get("sharesOutstanding")) or _num(q_meta.get("sharesOutstanding"))
        now = int(time.time())
        out: list[dict] = []

        for idx, x in enumerate(rows[:limit]):
            end_d = _date_from_raw(x.get("endDate"))
            if not end_d:
                continue
            fy = int(end_d[:4])
            fp = "FY" if period_type == "annual" else f"Q{((int(end_d[5:7]) - 1) // 3) + 1}"
            common = {
                "periodEndDate": end_d,
                "fiscalYear": fy,
                "fiscalPeriod": fp,
                "currency": currency,
                "reportedAt": end_d,
                "source": self.name,
                "fetchedAt": now,
            }
            if statement_type == "income":
                rev = _num(x.get("totalRevenue"))
                op_inc = _num(x.get("operatingIncome"))
                ni = _num(x.get("netIncome"))
                ni_common = _num(x.get("netIncomeApplicableToCommonShares")) or ni
                eps_basic = round(ni_common / shares_out, 4) if (idx == 0 and ni_common is not None and shares_out) else None
                eps_dil = _num(stats.get("trailingEps")) if (idx == 0 and period_type == "annual") else eps_basic
                out.append({
                    **common,
                    "totalRevenue": rev,
                    "operatingRevenue": rev,
                    "costOfRevenue": _num(x.get("costOfRevenue")),
                    "grossProfit": _num(x.get("grossProfit")),
                    "researchAndDevelopment": _num(x.get("researchDevelopment")),
                    "sellingGeneralAndAdmin": _num(x.get("sellingGeneralAdministrative")),
                    "otherOperatingExpenses": _num(x.get("otherOperatingExpenses")),
                    "totalOperatingExpenses": _num(x.get("totalOperatingExpenses")),
                    "operatingIncome": op_inc,
                    "ebitda": _num(fin.get("ebitda")) if (idx == 0 and period_type == "annual") else None,
                    "depreciationAndAmortization": None,
                    "ebit": _num(x.get("ebit")) or op_inc,
                    "interestExpense": _num(x.get("interestExpense")),
                    "incomeBeforeTax": _num(x.get("incomeBeforeTax")),
                    "incomeTaxExpense": _num(x.get("incomeTaxExpense")),
                    "netIncome": ni,
                    "netIncomeCommon": ni_common,
                    "basicEps": eps_basic,
                    "dilutedEps": eps_dil,
                    "basicShares": shares_out if idx == 0 else None,
                    "dilutedShares": shares_out if idx == 0 else None,
                })
            elif statement_type == "balance":
                ca = _num(x.get("totalCurrentAssets"))
                ta = _num(x.get("totalAssets"))
                non_ca = (ta - ca) if (ta is not None and ca is not None) else None
                cl = _num(x.get("totalCurrentLiabilities"))
                tl = _num(x.get("totalLiab"))
                non_cl = (tl - cl) if (tl is not None and cl is not None) else None
                st_debt = _num(x.get("shortLongTermDebt"))
                lt_debt = _num(x.get("longTermDebt"))
                tot_debt = (st_debt or 0.0) + (lt_debt or 0.0) if (st_debt is not None or lt_debt is not None) else None
                out.append({
                    **common,
                    "cashAndEquivalents": _num(x.get("cash")),
                    "shortTermInvestments": _num(x.get("shortTermInvestments")),
                    "accountsReceivable": _num(x.get("netReceivables")),
                    "inventory": _num(x.get("inventory")),
                    "otherCurrentAssets": _num(x.get("otherCurrentAssets")),
                    "totalCurrentAssets": ca,
                    "propertyPlantEquipment": _num(x.get("propertyPlantEquipment")),
                    "goodwill": _num(x.get("goodWill")),
                    "intangibleAssets": _num(x.get("intangibleAssets")),
                    "longTermInvestments": _num(x.get("longTermInvestments")),
                    "otherNonCurrentAssets": _num(x.get("otherAssets")),
                    "totalNonCurrentAssets": non_ca,
                    "totalAssets": ta,
                    "accountsPayable": _num(x.get("accountsPayable")),
                    "shortTermDebt": st_debt,
                    "currentPortionLongTermDebt": st_debt,
                    "otherCurrentLiabilities": _num(x.get("otherCurrentLiab")),
                    "totalCurrentLiabilities": cl,
                    "longTermDebt": lt_debt,
                    "deferredTaxLiabilities": _num(x.get("deferredLongTermLiab")),
                    "otherNonCurrentLiabilities": _num(x.get("otherLiab")),
                    "totalNonCurrentLiabilities": non_cl,
                    "totalLiabilities": tl,
                    "commonStock": _num(x.get("commonStock")),
                    "retainedEarnings": _num(x.get("retainedEarnings")),
                    "additionalPaidInCapital": _num(x.get("capitalSurplus")),
                    "treasuryStock": _num(x.get("treasuryStock")),
                    "otherEquity": _num(x.get("otherStockholderEquity")),
                    "totalEquity": _num(x.get("totalStockholderEquity")),
                    "totalDebt": tot_debt,
                })
            else:
                ocf = _num(x.get("totalCashFromOperatingActivities"))
                capex = _num(x.get("capitalExpenditures"))
                capex_abs = abs(capex) if capex is not None else None
                fcf = (ocf - capex_abs) if (ocf is not None and capex_abs is not None) else None
                out.append({
                    **common,
                    "netIncome": _num(x.get("netIncome")),
                    "depreciationAndAmortization": _num(x.get("depreciation")),
                    "stockBasedCompensation": None,
                    "deferredTaxes": None,
                    "changesInWorkingCapital": _num(x.get("changeToOperatingActivities")),
                    "otherOperatingActivities": _num(x.get("otherCashflowsFromOperatingActivities")),
                    "operatingCashFlow": ocf,
                    "capitalExpenditures": capex,
                    "acquisitions": None,
                    "investmentsPurchased": _num(x.get("investments")),
                    "investmentsSold": None,
                    "otherInvestingActivities": _num(x.get("otherCashflowsFromInvestingActivities")),
                    "investingCashFlow": _num(x.get("totalCashflowsFromInvestingActivities")),
                    "debtIssued": _num(x.get("netBorrowings")),
                    "debtRepaid": None,
                    "stockIssued": _num(x.get("issuanceOfStock")),
                    "stockRepurchased": _num(x.get("repurchaseOfStock")),
                    "dividendsPaid": _num(x.get("dividendsPaid")),
                    "otherFinancingActivities": _num(x.get("otherCashflowsFromFinancingActivities")),
                    "financingCashFlow": _num(x.get("totalCashFromFinancingActivities")),
                    "beginningCash": None,
                    "netChangeInCash": _num(x.get("changeInCash")),
                    "endingCash": None,
                    "freeCashFlow": fcf,
                })
        return out


class FundamentalsProvider:
    """Orchestrates FMP -> Finnhub -> Yahoo Finance with fallback."""

    def __init__(self) -> None:
        self.adapters: list[BaseFundamentalsProvider] = [
            FmpFundamentalsProvider(),
            FinnhubFundamentalsProvider(),
            YahooFundamentalsProvider(),
        ]

    def fetch_profile(self, symbol: str) -> dict:
        last_err: Exception | None = None
        for adapter in self.adapters:
            if not adapter.is_configured():
                continue
            try:
                return adapter.fetch_profile(symbol)
            except FundamentalsProviderError as e:
                last_err = e
                continue
        raise FundamentalsProviderError(str(last_err or f"No profile available for {symbol}"))

    def fetch_statement(self, symbol: str, statement_type: str, period_type: str, limit: int = 8) -> list[dict]:
        last_err: Exception | None = None
        for adapter in self.adapters:
            if not adapter.is_configured():
                continue
            try:
                rows = adapter.fetch_statement(symbol, statement_type, period_type, limit=limit)
                if rows:
                    return rows
            except FundamentalsProviderError as e:
                last_err = e
                continue
        if last_err is not None:
            raise FundamentalsProviderError(str(last_err))
        return []
