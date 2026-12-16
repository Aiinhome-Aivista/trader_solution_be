"""Deterministic evidence grounding validator (Stage 2B.3b)."""
import re

from app.intelligence.contracts.evidence import EvidenceBundle
from app.intelligence.contracts.post_validation import (
    ClaimStatus,
    ClaimValidationResult,
    GeneratedClaim,
    ValidationIssue,
    ValidationPolicy,
)

_CONFLICT_DISCLOSURE_RE = re.compile(
    r"\b(conflict|disagree|discrepancy|differ|disputed|versus|vs\.?|unresolved)\b",
    re.I,
)


def validate_grounding(
    claim: GeneratedClaim,
    bundle: EvidenceBundle,
    policy: ValidationPolicy,
) -> ClaimValidationResult:
    """Validate claim evidence references against EvidenceBundle without mutating inputs."""
    issues: list[ValidationIssue] = []
    matched_ids: list[str] = [r.evidence_id for r in claim.evidence_refs]

    if claim.is_ambiguous:
        issues.append(
            ValidationIssue(
                issue_id=f"ground:ambiguous:{claim.claim_id}",
                validator_id="grounding",
                rule_code="ambiguous_claim",
                severity="warning",
                affected_claim_ids=[claim.claim_id],
                message="Compound or multi-number claim could not be unambiguously bound to evidence.",
                action="downgrade_confidence",
            )
        )
        return ClaimValidationResult(claim_id=claim.claim_id, status="unresolved", issues=issues, matched_evidence_ids=matched_ids)

    if not claim.evidence_refs:
        if policy.require_evidence_refs and claim.claim_type in ("numerical", "comparison", "ranking"):
            issues.append(
                ValidationIssue(
                    issue_id=f"ground:missing_ref:{claim.claim_id}",
                    validator_id="grounding",
                    rule_code="missing_evidence_reference",
                    severity="warning",
                    affected_claim_ids=[claim.claim_id],
                    message=f"Claim '{claim.claim_id}' ({claim.claim_type}) lacks an unambiguous evidence reference.",
                    action="downgrade_confidence",
                )
            )
            return ClaimValidationResult(claim_id=claim.claim_id, status="unresolved", issues=issues, matched_evidence_ids=[])
        return ClaimValidationResult(claim_id=claim.claim_id, status="valid", issues=[], matched_evidence_ids=[])

    accepted_set = set(bundle.accepted_ids)
    conflicting_set = set(bundle.conflicting_ids)
    stale_set = set(bundle.stale_ids)
    stale_usable_set = set(bundle.stale_but_usable_ids)
    unknown_set = set(bundle.unknown_ids)
    absent_set = set(bundle.absent_expected_ids)
    unverified_set = set(bundle.unverified_ids)

    has_disclosure = False
    worst_status: ClaimStatus = "valid"

    def _escalate(target: ClaimStatus) -> None:
        nonlocal worst_status
        rank = {"valid": 0, "valid_with_disclosure": 1, "unresolved": 2, "rejected": 3}
        if rank[target] > rank[worst_status]:
            worst_status = target

    for ref in claim.evidence_refs:
        eid = ref.evidence_id
        if eid in absent_set or eid not in bundle.items:
            issues.append(
                ValidationIssue(
                    issue_id=f"ground:not_found:{claim.claim_id}:{eid}",
                    validator_id="grounding",
                    rule_code="missing_or_absent_evidence",
                    severity="critical",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=[eid],
                    message=f"Referenced evidence '{eid}' does not exist or is absent from EvidenceBundle.",
                    action="reject_claim",
                )
            )
            _escalate("rejected")
            continue

        if eid in unknown_set:
            issues.append(
                ValidationIssue(
                    issue_id=f"ground:unknown:{claim.claim_id}:{eid}",
                    validator_id="grounding",
                    rule_code="unknown_evidence",
                    severity="warning",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=[eid],
                    message=f"Claim relies on unknown evidence '{eid}'.",
                    action="reject_claim",
                )
            )
            _escalate("rejected")
            continue

        if eid in conflicting_set:
            it = bundle.items[eid]
            low = claim.text.lower()
            src_mentioned = bool(it.source and it.source.lower() in low)
            # Disputed numerical claims cannot be validated as established factual claims
            if (
                ref.role == "disclosed_conflict"
                and policy.allow_disclosed_provider_conflict
                and _CONFLICT_DISCLOSURE_RE.search(claim.text)
                and src_mentioned
                and claim.claim_type != "numerical"
            ):
                has_disclosure = True
                issues.append(
                    ValidationIssue(
                        issue_id=f"ground:conflict_disclosed:{claim.claim_id}:{eid}",
                        validator_id="grounding",
                        rule_code="disclosed_provider_conflict",
                        severity="warning",
                        affected_claim_ids=[claim.claim_id],
                        affected_evidence_ids=[eid],
                        message=f"Claim discloses unresolved provider conflict on '{eid}' (provenance preserved).",
                        action="downgrade_confidence",
                    )
                )
                _escalate("valid_with_disclosure")
            else:
                issues.append(
                    ValidationIssue(
                        issue_id=f"ground:conflict:{claim.claim_id}:{eid}",
                        validator_id="grounding",
                        rule_code="undisclosed_or_factual_conflict",
                        severity="critical",
                        affected_claim_ids=[claim.claim_id],
                        affected_evidence_ids=[eid],
                        message=(
                            f"Evidence '{eid}' is in conflicting_ids and cannot support an established factual claim "
                            "or undisclosed conflict."
                        ),
                        action="reject_claim",
                    )
                )
                _escalate("rejected")
            continue

        if eid in stale_set:
            if eid in stale_usable_set and policy.allow_stale_with_disclosure:
                has_disclosure = True
                issues.append(
                    ValidationIssue(
                        issue_id=f"ground:stale_disclosed:{claim.claim_id}:{eid}",
                        validator_id="grounding",
                        rule_code="stale_evidence_disclosed",
                        severity="warning",
                        affected_claim_ids=[claim.claim_id],
                        affected_evidence_ids=[eid],
                        message=f"Claim relies on stale evidence '{eid}' under explicit disclosure policy.",
                        action="disclose",
                    )
                )
                _escalate("valid_with_disclosure")
            else:
                issues.append(
                    ValidationIssue(
                        issue_id=f"ground:stale:{claim.claim_id}:{eid}",
                        validator_id="grounding",
                        rule_code="stale_evidence_disallowed",
                        severity="critical",
                        affected_claim_ids=[claim.claim_id],
                        affected_evidence_ids=[eid],
                        message=f"Claim relies on stale evidence '{eid}' without permitted stale policy.",
                        action="reject_claim",
                    )
                )
                _escalate("rejected")
            continue

        if eid in unverified_set and eid not in accepted_set:
            issues.append(
                ValidationIssue(
                    issue_id=f"ground:unverified:{claim.claim_id}:{eid}",
                    validator_id="grounding",
                    rule_code="unverified_evidence",
                    severity="warning",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=[eid],
                    message=f"Claim relies on unverified evidence '{eid}'.",
                    action="downgrade_confidence",
                )
            )
            _escalate("unresolved")
            continue

        if eid not in accepted_set:
            issues.append(
                ValidationIssue(
                    issue_id=f"ground:ineligible:{claim.claim_id}:{eid}",
                    validator_id="grounding",
                    rule_code="ineligible_evidence",
                    severity="warning",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=[eid],
                    message=f"Referenced evidence '{eid}' is not in EvidenceBundle.accepted_ids.",
                    action="downgrade_confidence",
                )
            )
            _escalate("unresolved")

    if worst_status == "valid" and has_disclosure:
        worst_status = "valid_with_disclosure"

    return ClaimValidationResult(
        claim_id=claim.claim_id,
        status=worst_status,
        issues=issues,
        matched_evidence_ids=matched_ids,
    )
