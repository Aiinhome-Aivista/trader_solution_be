from typing import Literal

from pydantic import BaseModel

ECONOMIC_CATEGORIES: list[str] = [
    "GDP",
    "Inflation / CPI",
    "PPI",
    "Interest Rate Decisions",
    "Employment / NFP",
    "Unemployment Rate",
    "Retail Sales",
    "PMI",
    "Consumer Confidence",
    "Central Bank Speeches",
    "Trade Balance",
    "Manufacturing Data",
    "Housing Data",
]

ImpactLevel = Literal["High", "Medium", "Low"]
DataKind = Literal["live", "delayed", "historical", "demo"]


class Attribution(BaseModel):
    provider: str
    text: str
    url: str


class Freshness(BaseModel):
    """Data-transparency block shared by calendar responses."""

    stale: bool = False  # served from stored data because the provider failed, or data is older than the stale threshold
    warning: str | None = None
    attributions: list[Attribution] = []
    coverage: str | None = None
    lastSuccessfulSync: int | None = None


class EconomicEventItem(BaseModel):
    providerEventId: str
    eventName: str
    country: str
    region: str
    currency: str | None = None
    category: str
    impact: ImpactLevel | None = None
    eventDate: str  # YYYY-MM-DD in requested user timezone
    eventTime: str  # HH:MM in requested user timezone
    timezone: str  # requested user timezone
    originalTimezone: str
    timestamp: int  # UTC unix seconds
    allDay: bool = False  # source publishes the date only; eventTime is empty
    previousValue: str | None = None
    forecastValue: str | None = None
    actualValue: str | None = None
    unit: str | None = None
    description: str | None = None
    sourceUrl: str | None = None  # page on the publisher's site the record came from
    source: str
    fetchedAt: int


class PaginatedEconomicEventsResponse(Freshness):
    items: list[EconomicEventItem]
    total: int
    page: int
    pageSize: int
    countries: list[str] = []
    regions: list[str] = []
    currencies: list[str] = []
    categories: list[str] = []
    impacts: list[str] = []
    providerConfigured: bool = True
    dataKind: DataKind = "delayed"
    source: str
    asOf: int


class EarningsEventItem(BaseModel):
    symbol: str
    companyName: str
    exchange: str | None = None
    country: str | None = None
    sector: str | None = None
    marketCap: float | None = None
    reportDate: str  # YYYY-MM-DD
    timing: str | None = None  # BMO | AMC | DMH
    estimatedEps: float | None = None
    reportedEps: float | None = None
    epsSurprise: float | None = None
    epsSurprisePct: float | None = None
    estimatedRevenue: float | None = None
    reportedRevenue: float | None = None
    revenueSurprise: float | None = None
    revenueSurprisePct: float | None = None
    currency: str | None = None
    status: Literal["upcoming", "today", "reported"]
    source: str
    fetchedAt: int


class PaginatedEarningsResponse(Freshness):
    items: list[EarningsEventItem]
    total: int
    page: int
    pageSize: int
    exchanges: list[str] = []
    sectors: list[str] = []
    timings: list[str] = []
    providerConfigured: bool = True
    dataKind: DataKind = "delayed"
    source: str
    asOf: int


class DividendEventItem(BaseModel):
    symbol: str
    companyName: str
    exchange: str | None = None
    country: str | None = None
    sector: str | None = None
    dividendAmount: float | None = None
    dividendYield: float | None = None
    trailingYield: float | None = None
    forwardYield: float | None = None
    exDividendDate: str  # YYYY-MM-DD
    recordDate: str | None = None
    paymentDate: str | None = None
    declarationDate: str | None = None
    frequency: str | None = None
    currency: str | None = None  # original payment currency, never converted
    dividendType: str | None = None  # only when the provider states it (e.g. regular/special)
    sourceUrl: str | None = None
    status: Literal["upcoming", "today", "recent"]
    source: str
    fetchedAt: int


class PaginatedDividendsResponse(Freshness):
    items: list[DividendEventItem]
    total: int
    page: int
    pageSize: int
    countries: list[str] = []
    exchanges: list[str] = []
    sectors: list[str] = []
    dividendTypes: list[str] = []
    dataKind: DataKind = "delayed"
    source: str
    asOf: int


class IpoEventItem(BaseModel):
    companyName: str
    description: str | None = None
    symbol: str | None = None
    exchange: str | None = None
    country: str | None = None
    industry: str | None = None
    expectedDate: str | None = None
    priceRange: str | None = None
    finalPrice: float | None = None
    sharesOffered: float | None = None
    dealSize: float | None = None
    status: str | None = None
    # Enriched by keyless providers (all optional; null = provider did not supply it, never zero)
    openDate: str | None = None
    closeDate: str | None = None
    listingDate: str | None = None
    priceBandLow: float | None = None
    priceBandHigh: float | None = None
    issueSizeCr: float | None = None  # INR crore
    lotSize: int | None = None
    subscriptionX: float | None = None  # overall subscription, times
    listingGainPct: float | None = None
    gmp: float | None = None  # INR, UNOFFICIAL grey-market premium
    gmpPct: float | None = None
    gmpDisputed: bool | None = None
    gmpClassification: Literal["unofficial"] | None = None
    board: str | None = None
    sourceUrl: str | None = None  # original filing / announcement
    recordType: Literal["confirmed_ipo", "regulatory_filing_detected"] | None = None
    pipelineStage: str | None = None  # only a filing-derived label, e.g. "Filed", "Price range announced"
    filingForm: str | None = None
    filingDate: str | None = None
    registrantId: str | None = None
    sources: list[str] = []
    source: str
    fetchedAt: int


class PaginatedIposResponse(Freshness):
    items: list[IpoEventItem]
    total: int
    page: int
    pageSize: int
    countries: list[str] = []
    exchanges: list[str] = []
    statuses: list[str] = []
    industries: list[str] = []
    providerConfigured: bool = True
    dataKind: DataKind = "delayed"
    source: str
    asOf: int


class CorporateActionItem(BaseModel):
    symbol: str
    companyName: str
    exchange: str | None = None
    country: str | None = None
    actionType: str
    announcementDate: str | None = None
    effectiveDate: str | None = None
    description: str | None = None
    status: str | None = None
    bucket: Literal["upcoming", "latest", "historical"]
    source: str
    fetchedAt: int


class PaginatedCorporateActionsResponse(BaseModel):
    items: list[CorporateActionItem]
    total: int
    page: int
    pageSize: int
    actionTypes: list[str] = []
    countries: list[str] = []
    exchanges: list[str] = []
    dataKind: DataKind = "delayed"
    source: str
    asOf: int


class ProviderStatusItem(BaseModel):
    provider: str
    category: Literal["economic", "earnings", "dividend", "ipo"]
    classification: str
    enabled: bool
    availability: Literal["available", "degraded", "unavailable", "disabled", "unknown"]
    lastSuccessfulSync: int | None = None
    lastFailedSync: int | None = None
    latestError: str | None = None
    latestDataTimestamp: int | None = None
    coverage: str
    note: str
    refreshMinutes: int = 0
    countries: list[str] = []  # countries the provider SUPPORTS (not proof it currently returns records)
    exchanges: list[str] = []
    sourceFormat: str = ""
    authRequirement: str = "none"
    licence: str = ""
    attributionRequired: bool = False
    commercialUse: str = "unverified"
    redistribution: str = "unverified"
    rateLimit: str = ""
    homepage: str = ""
    disabledReason: str | None = None


class ProviderStatusResponse(BaseModel):
    providers: list[ProviderStatusItem]
    generatedAt: int
