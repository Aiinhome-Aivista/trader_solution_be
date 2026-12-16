"""Pydantic v2 tolerance, contradiction, confidence penalty, and validation report contracts (Stage 2B.2)."""
from typing import Literal

from pydantic import Field

from app.intelligence.contracts.common import IntelligenceModel, ProvenanceRef, SupportedAssetClass

ContradictionClassification = Literal[
    "hard_contradiction",
    "provider_conflict",
    "legitimate_provider_diff",
    "timestamp_diff",
    "incompatible_observation",
    "insufficient_evidence",
    "legitimate_divergence",
]

ToleranceStatus = Literal["provisional", "approved"]


class ToleranceRule(IntelligenceModel):
    rule_id: str = Field(min_length=3, max_length=100)
    category: str = Field(min_length=2, max_length=60)
    metric: str = Field(min_length=1, max_length=80)
    asset_class: SupportedAssetClass
    max_abs_diff: float | None = Field(default=None, ge=0)
    max_rel_diff: float | None = Field(default=None, ge=0)
    max_timestamp_skew_s: int = Field(ge=0)
    price_basis_required: bool = True
    rationale: str = Field(min_length=5, max_length=400)
    provenance: ProvenanceRef
    status: ToleranceStatus = "provisional"


class ContradictionRecord(IntelligenceModel):
    contradiction_id: str = Field(min_length=3, max_length=120)
    conflict_group_id: str = Field(min_length=3, max_length=120)
    classification: ContradictionClassification
    rule_code: str = Field(min_length=2, max_length=80)
    severity: Literal["critical", "warning", "info"]
    affected_evidence_ids: list[str] = Field(min_length=1)
    tolerance_rule_id: str | None = None
    explanation: str = Field(min_length=5, max_length=500)
    requires_rejection: bool = False


class ConfidencePenaltySummary(IntelligenceModel):
    prohibits_high_confidence: bool = False
    unique_conflict_roots: list[str] = Field(default_factory=list)
    unresolved_dependency_ids: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


class ValidationReport(IntelligenceModel):
    status: Literal["valid", "valid_with_warnings", "invalid"]
    contradictions: list[ContradictionRecord] = Field(default_factory=list)
    divergences: list[ContradictionRecord] = Field(default_factory=list)
    confidence_penalties: ConfidencePenaltySummary = Field(default_factory=ConfidencePenaltySummary)
    warnings: list[str] = Field(default_factory=list)
    diagnostics: list[str] = Field(default_factory=list)
