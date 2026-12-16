"""Causality, correlation, prediction, and hypothesis validator (Stage 2B.3c)."""
import re

from app.intelligence.contracts.evidence import EvidenceBundle
from app.intelligence.contracts.post_validation import (
    ClaimStatus,
    ClaimValidationResult,
    GeneratedClaim,
    ValidationIssue,
    ValidationPolicy,
)

_PREDICTION_RE = re.compile(
    r"\b(likely to recover|likely to bounce|bounce back|about to reverse|likely to reverse|"
    r"likely to continue|expected to rebound|poised to recover|poised to rally|set to rebound|"
    r"will likely (?:rise|fall|recover|decline))\b",
    re.I,
)


def _has_explicit_causal_evidence(claim: GeneratedClaim, bundle: EvidenceBundle) -> bool:
    """A bare news article or calendar event does NOT establish causality; explicit causal-link evidence is required."""
    accepted_set = set(bundle.accepted_ids)
    for ref in claim.evidence_refs:
        if ref.evidence_id not in accepted_set or ref.evidence_id not in bundle.items:
            continue
        it = bundle.items[ref.evidence_id]
        if it.category == "causal_link" or "causal" in it.metric.lower():
            return True
    return False


def validate_causality(
    claim: GeneratedClaim,
    bundle: EvidenceBundle,
    policy: ValidationPolicy,
) -> ClaimValidationResult:
    """Distinguish observation, correlation, and causal_claim; reject unsupported predictions and causal claims."""
    issues: list[ValidationIssue] = []
    status: ClaimStatus = "valid"
    matched_ids = [r.evidence_id for r in claim.evidence_refs]

    if policy.forbid_predictions and _PREDICTION_RE.search(claim.text):
        issues.append(
            ValidationIssue(
                issue_id=f"cau:pred:{claim.claim_id}",
                validator_id="causality",
                rule_code="unsupported_prediction",
                severity="critical",
                affected_claim_ids=[claim.claim_id],
                message="Forward-looking directional predictions are prohibited by policy.",
                action="reject_claim",
            )
        )
        return ClaimValidationResult(claim_id=claim.claim_id, status="rejected", issues=issues, matched_evidence_ids=matched_ids)

    kind = claim.causality_kind or "observation"
    if kind in ("observation", "correlation"):
        return ClaimValidationResult(claim_id=claim.claim_id, status="valid", issues=[], matched_evidence_ids=matched_ids)

    # kind == "causal_claim"
    if _has_explicit_causal_evidence(claim, bundle):
        return ClaimValidationResult(claim_id=claim.claim_id, status="valid", issues=[], matched_evidence_ids=matched_ids)

    if policy.allow_ungrounded_causal_as_hypothesis and claim.is_hypothesis:
        issues.append(
            ValidationIssue(
                issue_id=f"cau:hypo:{claim.claim_id}",
                validator_id="causality",
                rule_code="causal_claim_retained_as_hypothesis",
                severity="warning",
                affected_claim_ids=[claim.claim_id],
                affected_evidence_ids=matched_ids,
                message="Causal assertion lacks direct causal-link evidence; retained strictly as a labeled hypothesis.",
                action="disclose",
            )
        )
        status = "valid_with_disclosure"
    else:
        issues.append(
            ValidationIssue(
                issue_id=f"cau:unsupported:{claim.claim_id}",
                validator_id="causality",
                rule_code="unsupported_causal_claim",
                severity="critical",
                affected_claim_ids=[claim.claim_id],
                affected_evidence_ids=matched_ids,
                message=(
                    "Causal assertion lacks explicit causal-link evidence (related news/events or hedging alone "
                    "do not establish causality)."
                ),
                action="reject_claim",
            )
        )
        status = "rejected"

    return ClaimValidationResult(
        claim_id=claim.claim_id,
        status=status,
        issues=issues,
        matched_evidence_ids=matched_ids,
    )
