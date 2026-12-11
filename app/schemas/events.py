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
