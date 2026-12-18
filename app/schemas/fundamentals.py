from typing import Literal

from pydantic import BaseModel

PeriodType = Literal["annual", "quarterly"]
StatementType = Literal["income", "balance", "cashflow"]


class CompanyProfileResponse(BaseModel):
    symbol: str
    companyName: str
    sector: str | None = None
    industry: str | None = None
    country: str | None = None
    exchange: str | None = None
    currency: str | None = None
    website: str | None = None
    description: str | None = None
    marketCap: float | None = None
    price: float | None = None
    source: str
    updatedAt: int
    observedAt: int | None = None


class IncomeStatementPeriod(BaseModel):
    periodEndDate: str
    fiscalYear: int
    fiscalPeriod: str
    currency: str | None = None
    reportedAt: str | None = None
    source: str
    fetchedAt: int

    totalRevenue: float | None = None
    operatingRevenue: float | None = None
    costOfRevenue: float | None = None
    grossProfit: float | None = None
    researchAndDevelopment: float | None = None
    sellingGeneralAndAdmin: float | None = None
    otherOperatingExpenses: float | None = None
    totalOperatingExpenses: float | None = None
    operatingIncome: float | None = None
    ebitda: float | None = None
    depreciationAndAmortization: float | None = None
    ebit: float | None = None
    interestExpense: float | None = None
    incomeBeforeTax: float | None = None
    incomeTaxExpense: float | None = None
    netIncome: float | None = None
    netIncomeCommon: float | None = None
    basicEps: float | None = None
    dilutedEps: float | None = None
    basicShares: float | None = None
    dilutedShares: float | None = None

    # Calculated growth (%) vs prior comparable period
    revenueGrowthPct: float | None = None
    grossProfitGrowthPct: float | None = None
    operatingIncomeGrowthPct: float | None = None
    netIncomeGrowthPct: float | None = None
    epsGrowthPct: float | None = None


class BalanceSheetPeriod(BaseModel):
    periodEndDate: str
    fiscalYear: int
    fiscalPeriod: str
    currency: str | None = None
    reportedAt: str | None = None
    source: str
    fetchedAt: int

    cashAndEquivalents: float | None = None
    shortTermInvestments: float | None = None
    accountsReceivable: float | None = None
    inventory: float | None = None
    otherCurrentAssets: float | None = None
    totalCurrentAssets: float | None = None
    propertyPlantEquipment: float | None = None
    goodwill: float | None = None
    intangibleAssets: float | None = None
    longTermInvestments: float | None = None
    otherNonCurrentAssets: float | None = None
    totalNonCurrentAssets: float | None = None
    totalAssets: float | None = None

    accountsPayable: float | None = None
    shortTermDebt: float | None = None
    currentPortionLongTermDebt: float | None = None
    otherCurrentLiabilities: float | None = None
    totalCurrentLiabilities: float | None = None
    longTermDebt: float | None = None
    deferredTaxLiabilities: float | None = None
    otherNonCurrentLiabilities: float | None = None
    totalNonCurrentLiabilities: float | None = None
    totalLiabilities: float | None = None

    commonStock: float | None = None
    retainedEarnings: float | None = None
    additionalPaidInCapital: float | None = None
    treasuryStock: float | None = None
    otherEquity: float | None = None
    totalEquity: float | None = None
    totalDebt: float | None = None

    # Calculated metrics & accounting equation check
    workingCapital: float | None = None
    netDebt: float | None = None
    bookValue: float | None = None
    debtToEquity: float | None = None
    currentRatio: float | None = None
    accountingEquationValid: bool | None = None
    equationDiff: float | None = None


class CashFlowPeriod(BaseModel):
    periodEndDate: str
    fiscalYear: int
    fiscalPeriod: str
    currency: str | None = None
    reportedAt: str | None = None
    source: str
    fetchedAt: int

    netIncome: float | None = None
    depreciationAndAmortization: float | None = None
    stockBasedCompensation: float | None = None
    deferredTaxes: float | None = None
    changesInWorkingCapital: float | None = None
    otherOperatingActivities: float | None = None
    operatingCashFlow: float | None = None

    capitalExpenditures: float | None = None
    acquisitions: float | None = None
    investmentsPurchased: float | None = None
    investmentsSold: float | None = None
    otherInvestingActivities: float | None = None
    investingCashFlow: float | None = None

    debtIssued: float | None = None
    debtRepaid: float | None = None
    stockIssued: float | None = None
    stockRepurchased: float | None = None
    dividendsPaid: float | None = None
    otherFinancingActivities: float | None = None
    financingCashFlow: float | None = None

    beginningCash: float | None = None
    netChangeInCash: float | None = None
    endingCash: float | None = None
    freeCashFlow: float | None = None


class FinancialRatioPeriod(BaseModel):
    periodEndDate: str
    fiscalYear: int
    fiscalPeriod: str
    currency: str | None = None
    source: str
    fetchedAt: int

    # Profitability (%)
    grossMargin: float | None = None
    operatingMargin: float | None = None
    netMargin: float | None = None
    roa: float | None = None
    roe: float | None = None
    roic: float | None = None
    # Liquidity
    currentRatio: float | None = None
    quickRatio: float | None = None
    cashRatio: float | None = None
    # Leverage
    debtToEquity: float | None = None
    debtToAssets: float | None = None
    netDebtToEbitda: float | None = None
    interestCoverage: float | None = None
    # Efficiency
    assetTurnover: float | None = None
    inventoryTurnover: float | None = None
    receivablesTurnover: float | None = None
    # Valuation
    eps: float | None = None
    bookValuePerShare: float | None = None
    peRatio: float | None = None
    pbRatio: float | None = None
    psRatio: float | None = None
    enterpriseValue: float | None = None
    evToEbitda: float | None = None
    fcfYield: float | None = None


class FinancialStatementResponse(BaseModel):
    symbol: str
    companyName: str
    statementType: StatementType
    periodType: PeriodType
    currency: str | None = None
    periods: list[IncomeStatementPeriod | BalanceSheetPeriod | CashFlowPeriod]
    source: str
    fetchedAt: int
    available: bool = True
    stale: bool = False


class FinancialRatiosResponse(BaseModel):
    symbol: str
    companyName: str
    periodType: PeriodType
    currency: str | None = None
    periods: list[FinancialRatioPeriod]
    source: str
    fetchedAt: int
    available: bool = True


class FinancialSummaryResponse(BaseModel):
    profile: CompanyProfileResponse
    periodType: PeriodType
    income: list[IncomeStatementPeriod]
    balance: list[BalanceSheetPeriod]
    cashflow: list[CashFlowPeriod]
    ratios: list[FinancialRatioPeriod]
    source: str
    fetchedAt: int


class FxRateResponse(BaseModel):
    fromCurrency: str
    toCurrency: str
    rate: float
    source: str
    fetchedAt: int
