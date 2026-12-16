"""Instrument, symbol, index, benchmark, and entity identity validator (Stage 2B.3b)."""
from app.intelligence.contracts.evidence import EvidenceBundle
from app.intelligence.contracts.post_validation import (
    ClaimStatus,
    ClaimValidationResult,
    GeneratedClaim,
    ValidationIssue,
    ValidationPolicy,
)


def _known_index_aliases(bundle: EvidenceBundle) -> set[str]:
    ctx = bundle.context
    aliases = {
        v.strip().lower()
        for v in (ctx.index_symbol, ctx.index_canonical_id, ctx.index_display_name)
        if v and v.strip()
    }
    return aliases


def validate_identity(
    claim: GeneratedClaim,
    bundle: EvidenceBundle,
    policy: ValidationPolicy,
) -> ClaimValidationResult:
    """Validate only instrument/index/benchmark/entity identity boundaries without mutating inputs."""
    del policy  # policy reserved for future identity strictness flags
    issues: list[ValidationIssue] = []
    status: ClaimStatus = "valid"
    ctx = bundle.context
    matched_ids = [r.evidence_id for r in claim.evidence_refs]

    # 1. Check referenced evidence items for identity validity & cross-instrument leakage
    for ref in claim.evidence_refs:
        eid = ref.evidence_id
        it = bundle.items.get(eid)
        assess = bundle.assessments.get(eid)
        if it is None:
            continue
        if assess and assess.identity_valid is False:
            issues.append(
                ValidationIssue(
                    issue_id=f"id:invalid:{claim.claim_id}:{eid}",
                    validator_id="identity",
                    rule_code="identity_mismatch",
                    severity="critical",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=[eid],
                    message=f"Evidence '{eid}' failed identity validation against ContextSpec.",
                    action="reject_response" if claim.is_core else "reject_claim",
                )
            )
            status = "rejected"
            continue

        if claim.subject and ref.role == "primary":
            c_subj = claim.subject.strip().lower()
            e_subj = it.subject.strip().lower()
            idx_aliases = _known_index_aliases(bundle)
            same_idx = c_subj in idx_aliases and e_subj in idx_aliases
            if c_subj != e_subj and not same_idx:
                issues.append(
                    ValidationIssue(
                        issue_id=f"id:cross_inst:{claim.claim_id}:{eid}",
                        validator_id="identity",
                        rule_code="cross_instrument_evidence_mismatch",
                        severity="critical",
                        affected_claim_ids=[claim.claim_id],
                        affected_evidence_ids=[eid],
                        message=(
                            f"Claim subject '{claim.subject}' cannot be supported by primary evidence "
                            f"belonging to '{it.subject}'."
                        ),
                        action="reject_claim",
                    )
                )
                status = "rejected"
                continue

        if assess and assess.identity_valid is None and status != "rejected":
            issues.append(
                ValidationIssue(
                    issue_id=f"id:unestablished:{claim.claim_id}:{eid}",
                    validator_id="identity",
                    rule_code="identity_unestablished",
                    severity="warning",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=[eid],
                    message=f"Identity for evidence '{eid}' could not be conclusively established.",
                    action="downgrade_confidence",
                )
            )
            status = "unresolved"

    # 2. Prevent substituting NASDAQ Composite for NASDAQ 100
    low = claim.text.lower()
    if ctx.index_canonical_id == "NASDAQ100" and "nasdaq composite" in low:
        if not any(
            it.subject.upper() in ("^IXIC", "NASDAQ_COMP")
            for it in bundle.items.values()
        ):
            issues.append(
                ValidationIssue(
                    issue_id=f"id:ndx_ixic:{claim.claim_id}",
                    validator_id="identity",
                    rule_code="index_substitution_detected",
                    severity="critical",
                    affected_claim_ids=[claim.claim_id],
                    message="NASDAQ Composite cannot be substituted for NASDAQ 100.",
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
