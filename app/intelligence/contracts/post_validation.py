"""Pydantic v2 post-generation claim validation contracts (Stage 2B.3a)."""
from typing import Literal

from pydantic import Field

from app.intelligence.contracts.common import IntelligenceModel, ProvenanceRef

ClaimType = Literal[
    "numerical",
    "directional",
    "comparison",
    "ranking",
    "causal",
    "identity",
    "event_status",
    "hypothesis",
    "general",
]

CausalityKind = Literal["observation", "correlation", "causal_claim"]

ClaimStatus = Literal["valid", "valid_with_disclosure", "unresolved", "rejected"]
ResponseValidationStatus = Literal["valid", "valid_with_warnings", "rejected"]

ClaimDirection = Literal[
    "positive",
    "negative",
    "flat",
    "outperformed",
    "underperformed",
    "in_line",
    "rising",
    "falling",
]

ValidationAction = Literal[
    "reject_claim",
    "reject_response",
    "downgrade_confidence",
    "disclose",
]


class ClaimEvidenceReference(IntelligenceModel):
    evidence_id: str = Field(min_length=5, max_length=320, description="Referenced EvidenceBundle item ID.")
    role: Literal["primary", "benchmark", "supporting", "disclosed_conflict"] = Field(
        description="Analytical role of the evidence item in supporting or contextualizing the claim."
    )
    source: Literal["explicit", "matched"] = Field(
        description="Whether the reference was explicitly supplied or deterministically matched."
    )


class GeneratedClaim(IntelligenceModel):
    claim_id: str = Field(min_length=3, max_length=160, description="Deterministic claim identifier.")
    field_path: str = Field(min_length=1, max_length=120, description="Structured output path where the claim appeared.")
    claim_type: ClaimType
    causality_kind: CausalityKind | None = Field(
        default=None,
        description="Distinguishes observation, correlation, and causal_claim for causality validation.",
    )
    is_core: bool = Field(
        default=False,
        description="True when field_path matches the capability policy's core_field_paths.",
    )
    is_ambiguous: bool = Field(
        default=False,
        description="True when compound phrasing cannot be unambiguously bound without guessing.",
    )
    is_hypothesis: bool = Field(
        default=False,
        description="True when explicitly labeled as a tentative hypothesis rather than an established fact.",
    )
    text: str = Field(min_length=1, max_length=2000)
    subject: str | None = Field(default=None, max_length=120)
    metric: str | None = Field(default=None, max_length=80)
    claimed_value: float | None = None
    claimed_unit: str | None = Field(default=None, max_length=40)
    claimed_direction: ClaimDirection | None = None
    timeframe: str | None = Field(default=None, max_length=40)
    evidence_refs: list[ClaimEvidenceReference] = Field(default_factory=list)


class ValidationIssue(IntelligenceModel):
    issue_id: str = Field(min_length=3, max_length=160)
    validator_id: str = Field(min_length=2, max_length=80)
    rule_code: str = Field(min_length=2, max_length=80)
    severity: Literal["critical", "warning", "info"]
    affected_claim_ids: list[str] = Field(default_factory=list)
    affected_evidence_ids: list[str] = Field(default_factory=list)
    message: str = Field(min_length=3, max_length=500)
    action: ValidationAction


class ClaimValidationResult(IntelligenceModel):
    claim_id: str = Field(min_length=3, max_length=160)
    status: ClaimStatus
    issues: list[ValidationIssue] = Field(default_factory=list)
    matched_evidence_ids: list[str] = Field(default_factory=list)


class ValidationPolicy(IntelligenceModel):
    policy_id: str = Field(min_length=3, max_length=100)
    capability: str = Field(min_length=2, max_length=60)
    core_field_paths: list[str] = Field(
        default_factory=list,
        description="Output field paths whose claims represent core conclusions.",
    )
    require_evidence_refs: bool = True
    allow_stale_with_disclosure: bool = False
    allow_disclosed_provider_conflict: bool = True
    allow_ungrounded_causal_as_hypothesis: bool = False
    forbid_predictions: bool = True
    forbid_watchlist_references: bool = False
    reject_on_empty_claims: bool = True
    require_validated_core_claim: bool = Field(
        default=True,
        description="When True and core_field_paths is non-empty, requires at least one validated core claim.",
    )
    max_rejected_core_claims: int | None = Field(default=0, ge=0)
    max_unresolved_core_claims: int | None = Field(
        default=0,
        ge=0,
        description="Maximum unresolved core claims tolerated before response rejection; None disables count cap.",
    )
    max_rejected_claim_ratio: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Maximum allowed ratio of rejected claims over (accepted + rejected) evaluated claims.",
    )


class SharedValidationReport(IntelligenceModel):
    policy_id: str = Field(min_length=3, max_length=100)
    overall_status: ResponseValidationStatus
    claim_results: list[ClaimValidationResult] = Field(default_factory=list)
    accepted_claim_ids: list[str] = Field(default_factory=list)
    rejected_claim_ids: list[str] = Field(default_factory=list)
    unresolved_claim_ids: list[str] = Field(default_factory=list)
    issues: list[ValidationIssue] = Field(default_factory=list)
    prohibits_high_confidence: bool = False
    validator_provenance: list[ProvenanceRef] = Field(default_factory=list)
    diagnostics: list[str] = Field(default_factory=list)
