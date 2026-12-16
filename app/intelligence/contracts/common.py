"""Shared Pydantic v2 primitives and enums for the TradientX Financial Reasoning Framework."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ResolutionStatus = Literal["resolved", "partially_resolved", "unresolved"]
SupportedMarket = Literal["US", "IN"]
SupportedAssetClass = Literal[
    "equities",
    "etfs_indices",
    "forex",
    "crypto",
    "futures",
    "options",
    "bonds_rates",
    "commodities",
]
EvidenceTier = Literal[
    "verified_fact",
    "provider_observation",
    "deterministic_calc",
    "interpretation",
    "hypothesis",
    "unknown",
]
VerificationStatus = Literal["verified", "provider_reported", "unverified", "derived"]
FreshnessStatus = Literal["fresh", "stale", "unknown", "future_skew"]
PriceBasis = Literal["adjusted", "unadjusted", "unknown"]
IndexVerification = Literal[
    "verified_authoritative",
    "internal_policy",
    "unverified",
    "requires_authoritative_verification",
]


class IntelligenceModel(BaseModel):
    """Base contract for reasoning/context models; forbids undeclared fields."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ProvenanceRef(IntelligenceModel):
    source_id: str = Field(min_length=2, max_length=100)
    source_type: str = Field(min_length=2, max_length=60)
    title: str | None = Field(default=None, max_length=200)
    reference: str | None = Field(default=None, max_length=240)
    version: str | None = Field(default=None, max_length=40)
