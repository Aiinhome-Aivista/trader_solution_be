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
    previousValue: str | None = None
    forecastValue: str | None = None
    actualValue: str | None = None
    unit: str | None = None
    description: str | None = None
    source: str
    fetchedAt: int


class PaginatedEconomicEventsResponse(BaseModel):
    items: list[EconomicEventItem]
    total: int
    page: int
    pageSize: int
    countries: list[str] = []
    regions: list[str] = []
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


class PaginatedEarningsResponse(BaseModel):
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
    currency: str | None = None
    status: Literal["upcoming", "today", "recent"]
    source: str
    fetchedAt: int


class PaginatedDividendsResponse(BaseModel):
    items: list[DividendEventItem]
    total: int
    page: int
    pageSize: int
    countries: list[str] = []
    exchanges: list[str] = []
    sectors: list[str] = []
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
    source: str
    fetchedAt: int


class PaginatedIposResponse(BaseModel):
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
