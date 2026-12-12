from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

Availability = Literal["available", "partial", "unavailable"]
ServedFrom = Literal["provider", "database", "cache", "none"]
Kind = Literal["reported", "calculated", "unavailable"]
StatementKind = Literal["income", "balance", "cashflow"]
PeriodKind = Literal["annual", "quarterly"]


class Meta(BaseModel):
    """Attached to every fundamentals response."""

    symbol: str
    period: PeriodKind
    currency: str | None = None
    source: str | None = Field(None, description="Single provider, 'mixed' when periods come from several, or null")
    sources: list[str] = []
    last_updated: datetime | None = Field(
        None, description="UTC time the underlying data was last fetched from a provider"
    )
    availability: Availability
    stale: bool = Field(False, description="True when stored data is served because providers were unavailable")
    served_from: ServedFrom = "none"
    message: str | None = None
    warnings: list[str] = []


class PeriodMeta(BaseModel):
    period_end_date: date
    fiscal_year: int | None = None
    fiscal_period: str | None = None
    currency: str
    source: str
    reported_at: date | None = None
    fetched_at: datetime | None = None


class StatementRow(BaseModel):
    key: str
    label: str
    section: str
    fmt: Literal["currency", "per_share", "shares", "percent"] = "currency"
    is_total: bool = False
    kind: Kind
    methodology: str | None = None
    values: list[float | None]
    notes: list[str | None] = []


class BalanceCheck(BaseModel):
    status: Literal["ok", "mismatch", "unavailable"]
    difference: float | None = None
    detail: str


class StatementResponse(Meta):
    statement: StatementKind
    scale: Literal["units"] = "units"
    page: int = 1
    limit: int = 5
    has_more: bool = False
    periods: list[PeriodMeta] = []
    rows: list[StatementRow] = []
    checks: list[BalanceCheck] = []


class RatioCell(BaseModel):
    value: float | None = None
    kind: Kind = "unavailable"
    note: str | None = None
    provider_value: float | None = Field(
        None, description="Provider-reported figure, for cross-checking a calculated value"
    )


class RatioItem(BaseModel):
    key: str
    label: str
    group: str
    fmt: Literal["percent", "ratio", "multiple", "currency", "per_share"]
    description: str
    methodology: str
    market_dependent: bool = False
    latest: RatioCell
    values: list[RatioCell]


class MarketContext(BaseModel):
    price: float | None = None
    market_cap: float | None = None
    currency: str | None = None
    source: str
    as_of: datetime | None = None


class RatiosResponse(Meta):
    periods: list[PeriodMeta] = []
    ratios: list[RatioItem] = []
    market: MarketContext | None = None


class ProfileResponse(BaseModel):
    symbol: str
    company_name: str | None = None
    exchange: str | None = None
    industry: str | None = None
    sector: str | None = None
    country: str | None = None
    website: str | None = None
    currency: str | None = None
    market_cap: float | None = None
    description: str | None = None
    source: str | None = None
    last_updated: datetime | None = None
    availability: Availability
    stale: bool = False
    served_from: ServedFrom = "none"
    message: str | None = None


class SummaryMetric(BaseModel):
    key: str
    label: str
    fmt: Literal["currency", "per_share", "percent", "ratio"]
    value: float | None = None
    kind: Kind = "unavailable"
    note: str | None = None
    period_end_date: date | None = None
    fiscal_year: int | None = None
    currency: str | None = None
    source: str | None = None


class SummaryResponse(Meta):
    period_end_date: date | None = None
    fiscal_year: int | None = None
    metrics: list[SummaryMetric] = []
