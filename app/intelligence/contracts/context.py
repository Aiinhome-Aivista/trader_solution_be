"""Typed ContextSpec contract for deterministic market and asset-class resolution."""
from typing import Literal

from pydantic import Field

from app.intelligence.contracts.common import (
    IndexVerification,
    IntelligenceModel,
    ProvenanceRef,
    ResolutionStatus,
    SupportedAssetClass,
    SupportedMarket,
)

BenchmarkSource = Literal["explicit", "knowledge_default", "unresolved"]


class ContextSpec(IntelligenceModel):
    market: SupportedMarket | None = None
    requested_market: str | None = Field(default=None, max_length=60)
    country: str | None = Field(default=None, max_length=20)
    exchange: str | None = Field(default=None, max_length=40)
    currency: str | None = Field(default=None, max_length=10)
    timezone: str | None = Field(default=None, max_length=60)
    symbol: str | None = Field(default=None, max_length=30)
    index_symbol: str | None = Field(default=None, max_length=30)
    index_canonical_id: str | None = Field(default=None, max_length=60)
    index_display_name: str | None = Field(default=None, max_length=100)
    index_symbol_verified: bool | None = None
    index_verification_status: IndexVerification | None = None
    benchmark_symbol: str | None = Field(default=None, max_length=30)
    primary_benchmark: str | None = Field(default=None, max_length=30)
    peer_benchmarks: list[str] = Field(default_factory=list)
    contextual_benchmarks: list[str] = Field(default_factory=list)
    benchmark_source: BenchmarkSource = "unresolved"
    benchmark_status: ResolutionStatus = "unresolved"
    asset_class: SupportedAssetClass | None = None
    asset_class_status: ResolutionStatus = "unresolved"
    market_status: ResolutionStatus = "unresolved"
    resolution_status: ResolutionStatus
    unresolved_fields: list[str] = Field(default_factory=list)
    resolution_warnings: list[str] = Field(default_factory=list)
    provenance: list[ProvenanceRef] = Field(default_factory=list)
