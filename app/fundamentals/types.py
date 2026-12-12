from dataclasses import dataclass
from datetime import date


class ProviderError(Exception):
    """Base class: the provider could not deliver what was asked."""


class ProviderUnavailable(ProviderError):
    """Network failure, timeout or 5xx after retries."""


class RateLimited(ProviderError):
    """HTTP 429 (or provider-side cooldown after one)."""


class NotSupported(ProviderError):
    """Missing key, subscription restriction, or a statement/period this adapter cannot supply faithfully."""


class NoData(ProviderError):
    """The provider answered but has nothing for this symbol/statement."""


@dataclass
class NormalizedStatement:
    """One reporting period of one statement in the canonical schema. Missing values are None, never 0."""

    statement_type: str  # income | balance | cashflow
    period_type: str  # annual | quarterly
    period_end_date: date
    currency: str
    values: dict[str, float | None]
    source: str
    fiscal_year: int | None = None
    fiscal_period: str | None = None  # FY | Q1..Q4 when the provider states it; otherwise None
    reported_at: date | None = None  # filing date when known

    def filled(self) -> int:
        return sum(v is not None for v in self.values.values())


@dataclass
class NormalizedProfile:
    symbol: str
    company_name: str | None
    source: str
    exchange: str | None = None
    industry: str | None = None
    sector: str | None = None
    country: str | None = None
    website: str | None = None
    currency: str | None = None
    market_cap: float | None = None
    description: str | None = None


@dataclass
class ProviderRatios:
    """Ratios exactly as a provider reports them (decimals, e.g. 0.43 for 43%), keyed by canonical ratio key."""

    period_end_date: date
    values: dict[str, float | None]
    source: str
    fiscal_year: int | None = None
