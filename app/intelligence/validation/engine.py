"""Deterministic Shared Validation Engine orchestrating all Stage 2B.3 validators (Stage 2B.3c)."""
from collections.abc import Callable, Sequence
from typing import Any

from pydantic import BaseModel

from app.intelligence.contracts.common import ProvenanceRef
from app.intelligence.contracts.evidence import EvidenceBundle
from app.intelligence.contracts.post_validation import (
    ClaimStatus,
    ClaimValidationResult,
    GeneratedClaim,
    ResponseValidationStatus,
    SharedValidationReport,
    ValidationIssue,
    ValidationPolicy,
)
from app.intelligence.validation.claim_parser import parse_claims
from app.intelligence.validation.validators.causality import validate_causality
from app.intelligence.validation.validators.direction import validate_direction
from app.intelligence.validation.validators.grounding import validate_grounding
from app.intelligence.validation.validators.identity import validate_identity
from app.intelligence.validation.validators.market_isolation import validate_market_isolation
from app.intelligence.validation.validators.numerical import validate_numerical

ClaimValidator = Callable[[GeneratedClaim, EvidenceBundle, ValidationPolicy], ClaimValidationResult]

_STATUS_RANK: dict[ClaimStatus, int] = {
    "valid": 0,
    "valid_with_disclosure": 1,
    "unresolved": 2,
    "rejected": 3,
}

_VALIDATOR_SEQUENCE: tuple[tuple[str, ClaimValidator], ...] = (
    ("grounding", validate_grounding),
    ("identity", validate_identity),
    ("market_isolation", validate_market_isolation),
    ("numerical", validate_numerical),
    ("direction", validate_direction),
    ("causality", validate_causality),
)


def validate_generated_claims(
    output: BaseModel | dict[str, Any],
    bundle: EvidenceBundle,
    policy: ValidationPolicy,
    *,
    extra_validators: Sequence[tuple[str, ClaimValidator]] = (),
) -> SharedValidationReport:
    """Run claim extraction + 6 deterministic validators + terminal response-level decision."""
    claims, parse_diags = parse_claims(output, bundle, policy)
    diagnostics: list[str] = list(parse_diags)
    all_issues: list[ValidationIssue] = []
    claim_results: list[ClaimValidationResult] = []

    validators = [*_VALIDATOR_SEQUENCE, *extra_validators]
    provenance = [
        ProvenanceRef(
            source_id=f"validator.{vid}",
            source_type="internal_policy",
            title=f"Stage 2B.3 {vid} validator",
            version="1.0.0",
        )
        for vid, _ in validators
    ]

    for claim in claims:
        worst: ClaimStatus = "valid"
        c_issues: list[ValidationIssue] = []
        matched: list[str] = [r.evidence_id for r in claim.evidence_refs]
        for _, fn in validators:
            res = fn(claim, bundle, policy)
            if _STATUS_RANK[res.status] > _STATUS_RANK[worst]:
                worst = res.status
            c_issues.extend(res.issues)
            for eid in res.matched_evidence_ids:
                if eid not in matched:
                    matched.append(eid)
        all_issues.extend(c_issues)
        claim_results.append(
            ClaimValidationResult(
                claim_id=claim.claim_id,
                status=worst,
                issues=c_issues,
                matched_evidence_ids=matched,
            )
        )

    accepted_ids = [r.claim_id for r in claim_results if r.status in ("valid", "valid_with_disclosure")]
    rejected_ids = [r.claim_id for r in claim_results if r.status == "rejected"]
    unresolved_ids = [r.claim_id for r in claim_results if r.status == "unresolved"]

    core_claims_by_id = {c.claim_id: c for c in claims if c.is_core}
    core_results = [r for r in claim_results if r.claim_id in core_claims_by_id]
    core_valid = sum(1 for r in core_results if r.status in ("valid", "valid_with_disclosure"))
    core_rejected = sum(1 for r in core_results if r.status == "rejected")
    core_unresolved = sum(1 for r in core_results if r.status == "unresolved")
    evaluated_count = len(accepted_ids) + len(rejected_ids)

    # Terminal response-level decision order
    rejected_reason: str | None = None
    if len(claims) == 0 and policy.reject_on_empty_claims:
        rejected_reason = "empty_claims: no claims were extracted from structured output."
    elif any(i.action == "reject_response" for i in all_issues):
        rejected_reason = "critical_issue: response-level rejection triggered by validator issue."
    elif policy.require_validated_core_claim and policy.core_field_paths:
        if len(core_claims_by_id) == 0:
            rejected_reason = "missing_core_claims: no core claims were extracted for required core_field_paths."
        elif core_valid == 0:
            rejected_reason = "no_validated_core_claim: core claims exist but none are valid or valid_with_disclosure."
    if rejected_reason is None and policy.max_rejected_core_claims is not None and core_rejected > policy.max_rejected_core_claims:
        rejected_reason = f"max_rejected_core_claims exceeded ({core_rejected} > {policy.max_rejected_core_claims})."
    if rejected_reason is None and policy.max_unresolved_core_claims is not None and core_unresolved > policy.max_unresolved_core_claims:
        rejected_reason = f"max_unresolved_core_claims exceeded ({core_unresolved} > {policy.max_unresolved_core_claims})."
    if (
        rejected_reason is None
        and policy.max_rejected_claim_ratio is not None
        and evaluated_count > 0
        and (len(rejected_ids) / evaluated_count) > policy.max_rejected_claim_ratio
    ):
        ratio = len(rejected_ids) / evaluated_count
        rejected_reason = f"max_rejected_claim_ratio exceeded ({ratio:.2f} > {policy.max_rejected_claim_ratio:.2f})."

    overall_status: ResponseValidationStatus
    if rejected_reason is not None:
        overall_status = "rejected"
        diagnostics.append(rejected_reason)
    elif (
        core_unresolved > 0
        or unresolved_ids
        or rejected_ids
        or any(r.status == "valid_with_disclosure" for r in claim_results)
        or all_issues
    ):
        overall_status = "valid_with_warnings"
    else:
        overall_status = "valid"

    prohibits_high_confidence = (
        overall_status == "rejected"
        or core_unresolved > 0
        or bool(rejected_ids)
        or any(r.status == "valid_with_disclosure" for r in claim_results)
        or any(i.action == "downgrade_confidence" for i in all_issues)
    )

    return SharedValidationReport(
        policy_id=policy.policy_id,
        overall_status=overall_status,
        claim_results=claim_results,
        accepted_claim_ids=accepted_ids,
        rejected_claim_ids=rejected_ids,
        unresolved_claim_ids=unresolved_ids,
        issues=all_issues,
        prohibits_high_confidence=prohibits_high_confidence,
        validator_provenance=provenance,
        diagnostics=list(dict.fromkeys(diagnostics)),
    )
