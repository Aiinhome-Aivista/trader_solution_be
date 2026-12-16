"""Pydantic v2 evidence, quality, completeness, and bundle contracts (Stage 2B.2)."""
from typing import Any, Literal

from pydantic import Field, model_validator

from app.intelligence.contracts.common import (
    EvidenceTier,
    FreshnessStatus,
    IntelligenceModel,
    PriceBasis,
    ProvenanceRef,
    VerificationStatus,
)
from app.intelligence.contracts.context import ContextSpec

_VALID_TIER_VERIFICATION: dict[EvidenceTier, frozenset[VerificationStatus]] = {
    "verified_fact": frozenset({"verified"}),
    "provider_observation": frozenset({"provider_reported", "unverified"}),
    "deterministic_calc": frozenset({"derived"}),
    "interpretation": frozenset({"derived", "unverified"}),
    "hypothesis": frozenset({"unverified"}),
    "unknown": frozenset({"unverified"}),
}


class CalculationMeta(IntelligenceModel):
    formula_id: str = Field(min_length=2, max_length=100)
    formula_version: str = Field(min_length=1, max_length=30)
    input_evidence_ids: list[str] = Field(min_length=1)
    calculated_at: str = Field(min_length=10, max_length=40)
    non_reusable_inputs: list[str] = Field(default_factory=list)
    cache_eligible: bool = True


class StaleEvidencePolicy(IntelligenceModel):
    allow_stale: bool = False
    allowed_categories: list[str] = Field(default_factory=list)
    max_stale_age_s: int | None = Field(default=None, gt=0)
    analytical_purpose: str = Field(default="", max_length=200)
    intraday: bool = True

    @model_validator(mode="after")
    def _validate_stale_policy(self) -> "StaleEvidencePolicy":
        if self.allow_stale:
            if self.intraday:
                raise ValueError("Intraday analytical capabilities cannot enable allow_stale=True.")
            if self.max_stale_age_s is None or self.max_stale_age_s <= 0:
                raise ValueError("allow_stale=True requires a finite positive max_stale_age_s.")
            if not self.analytical_purpose.strip():
                raise ValueError("allow_stale=True requires an explicit analytical_purpose.")
        return self


class EvidenceItem(IntelligenceModel):
    evidence_id: str = Field(min_length=5, max_length=320)
    category: str = Field(min_length=2, max_length=60)
    subject: str = Field(min_length=1, max_length=120)
    metric: str = Field(min_length=1, max_length=80)
    tier: EvidenceTier
    verification_status: VerificationStatus
    value: Any = None
    missing_fields: list[str] = Field(default_factory=list)
    unit: str | None = Field(default=None, max_length=40)
    currency: str | None = Field(default=None, max_length=10)
    price_basis: PriceBasis = "unknown"
    source: str | None = Field(default=None, max_length=120)
    source_symbol: str | None = Field(default=None, max_length=60)
    observation_timestamp: str | None = Field(default=None, max_length=40)
    retrieval_timestamp: str = Field(min_length=10, max_length=40)
    timeframe: str | None = Field(default=None, max_length=40)
    context: ContextSpec | None = None
    calculation: CalculationMeta | None = None
    provenance: list[ProvenanceRef] = Field(default_factory=list)
    related_evidence_ids: list[str] = Field(default_factory=list)
    identity_reusable: bool = True
    warnings: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_tier_compatibility(self) -> "EvidenceItem":
        allowed = _VALID_TIER_VERIFICATION[self.tier]
        if self.verification_status not in allowed:
            raise ValueError(
                f"Incompatible tier '{self.tier}' with verification_status '{self.verification_status}'. "
                f"Allowed: {sorted(allowed)}."
            )
        if self.tier == "verified_fact" and not (self.source and self.provenance):
            raise ValueError("verified_fact requires non-empty source and provenance.")
        if self.tier == "deterministic_calc" and self.calculation is None:
            raise ValueError("deterministic_calc requires CalculationMeta.")
        if self.tier == "unknown" and self.value is not None:
            raise ValueError("unknown tier must have value=None.")
        return self


class EvidenceQualityAssessment(IntelligenceModel):
    evidence_id: str
    verification_status: VerificationStatus
    freshness_status: FreshnessStatus
    identity_valid: bool | None = None
    unit_consistent: bool | None = None
    conflict_status: Literal["none", "conflicting", "divergent"] = "none"
    stale_but_usable: bool = False
    eligible_for_interpretation: bool = False
    ineligibility_reasons: list[str] = Field(default_factory=list)


class CompletenessReport(IntelligenceModel):
    status: Literal["complete", "partial", "empty", "not_applicable", "unknown"]
    expected_count: int = 0
    present_count: int = 0
    unknown_count: int = 0
    absent_ids: list[str] = Field(default_factory=list)
    completeness_pct: float | None = None


class EvidenceBundle(IntelligenceModel):
    context: ContextSpec
    items: dict[str, EvidenceItem] = Field(default_factory=dict)
    assessments: dict[str, EvidenceQualityAssessment] = Field(default_factory=dict)
    accepted_ids: list[str] = Field(default_factory=list)
    stale_ids: list[str] = Field(default_factory=list)
    stale_but_usable_ids: list[str] = Field(default_factory=list)
    unverified_ids: list[str] = Field(default_factory=list)
    conflicting_ids: list[str] = Field(default_factory=list)
    unknown_ids: list[str] = Field(default_factory=list)
    absent_expected_ids: list[str] = Field(default_factory=list)
    completeness: CompletenessReport
    provenance: list[ProvenanceRef] = Field(default_factory=list)
    disclosures: list[str] = Field(default_factory=list)
    diagnostics: list[str] = Field(default_factory=list)
    cache_eligible: bool = True
