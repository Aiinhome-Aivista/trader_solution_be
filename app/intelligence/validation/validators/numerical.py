"""Deterministic numerical association validator (Stage 2B.3c)."""
from app.intelligence.contracts.evidence import EvidenceBundle, EvidenceItem
from app.intelligence.contracts.post_validation import (
    ClaimStatus,
    ClaimValidationResult,
    GeneratedClaim,
    ValidationIssue,
    ValidationPolicy,
)
from app.intelligence.reasoning.tolerances import get_tolerance

_PRICE_BASIS_MATERIAL_CATEGORIES = frozenset({"quote", "return", "benchmark_comparison"})


def _unit_compatible(claimed_unit: str | None, item_unit: str | None) -> bool:
    if claimed_unit is None and item_unit is None:
        return True
    if claimed_unit is None or item_unit is None:
        return False
    return claimed_unit.strip().lower() == item_unit.strip().lower()


def _claimed_currency(claim: GeneratedClaim) -> str | None:
    low = claim.text.lower()
    if "$" in claim.text or " usd" in low:
        return "USD"
    if "₹" in claim.text or " inr" in low:
        return "INR"
    return None


def _dimensions_compatible(
    claim: GeneratedClaim,
    item: EvidenceItem,
    bundle: EvidenceBundle,
) -> tuple[bool, str | None]:
    if claim.subject and item.subject.lower() != claim.subject.lower():
        ctx = item.context
        aliases = {
            v.lower()
            for v in ((ctx.index_symbol, ctx.index_canonical_id, ctx.index_display_name) if ctx else ())
            if v
        }
        if not (claim.subject.lower() in aliases and item.subject.lower() in aliases):
            return False, f"Subject mismatch: claim '{claim.subject}' vs evidence '{item.subject}'."
    if claim.metric and item.metric.lower() != claim.metric.lower():
        return False, f"Metric mismatch: claim '{claim.metric}' vs evidence '{item.metric}'."
    if not _unit_compatible(claim.claimed_unit, item.unit):
        return False, f"Unit mismatch: claim '{claim.claimed_unit}' vs evidence '{item.unit}' (never conflate % and pp)."
    claimed_cur = _claimed_currency(claim)
    if claimed_cur and item.currency and claimed_cur != item.currency.upper():
        return False, f"Currency mismatch: claim '{claimed_cur}' vs evidence '{item.currency}'."
    if bundle.context.market_status != "unresolved" and bundle.context.currency and item.currency:
        if item.currency.upper() != bundle.context.currency.upper() and claimed_cur != item.currency.upper():
            return False, f"Currency mismatch: evidence '{item.currency}' vs context '{bundle.context.currency}'."
    if claim.timeframe and item.timeframe and claim.timeframe.lower() != item.timeframe.lower():
        return False, f"Timeframe mismatch: claim '{claim.timeframe}' vs evidence '{item.timeframe}'."
    return True, None


def validate_numerical(
    claim: GeneratedClaim,
    bundle: EvidenceBundle,
    policy: ValidationPolicy,
) -> ClaimValidationResult:
    """Validate numerical claims against eligible accepted_ids without provisional tolerance acceptance."""
    del policy
    matched_ids = [r.evidence_id for r in claim.evidence_refs]
    if claim.claimed_value is None:
        return ClaimValidationResult(claim_id=claim.claim_id, status="valid", issues=[], matched_evidence_ids=matched_ids)

    accepted_set = set(bundle.accepted_ids)
    conflicting_set = set(bundle.conflicting_ids)
    eligible_items = [
        bundle.items[r.evidence_id]
        for r in claim.evidence_refs
        if r.evidence_id in accepted_set and r.evidence_id not in conflicting_set and r.evidence_id in bundle.items
    ]

    if not eligible_items:
        return ClaimValidationResult(
            claim_id=claim.claim_id,
            status="unresolved",
            issues=[
                ValidationIssue(
                    issue_id=f"num:no_eligible:{claim.claim_id}",
                    validator_id="numerical",
                    rule_code="no_eligible_numerical_evidence",
                    severity="warning",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=matched_ids,
                    message="No eligible non-conflicting evidence item available to validate numerical claim.",
                    action="downgrade_confidence",
                )
            ],
            matched_evidence_ids=matched_ids,
        )

    ac = bundle.context.asset_class if bundle.context.asset_class_status != "unresolved" else None
    issues: list[ValidationIssue] = []
    status: ClaimStatus = "valid"

    # Reject if multiple eligible items have conflicting price_basis
    bases = {it.price_basis for it in eligible_items if it.price_basis != "unknown"}
    if len(bases) > 1:
        return ClaimValidationResult(
            claim_id=claim.claim_id,
            status="rejected",
            issues=[
                ValidationIssue(
                    issue_id=f"num:basis_conflict:{claim.claim_id}",
                    validator_id="numerical",
                    rule_code="price_basis_mismatch",
                    severity="critical",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=[it.evidence_id for it in eligible_items],
                    message=f"Conflicting price_basis values across evidence items: {sorted(bases)}.",
                    action="reject_claim",
                )
            ],
            matched_evidence_ids=matched_ids,
        )

    for it in eligible_items:
        if not isinstance(it.value, (int, float)):
            issues.append(
                ValidationIssue(
                    issue_id=f"num:non_numeric:{claim.claim_id}:{it.evidence_id}",
                    validator_id="numerical",
                    rule_code="non_numeric_evidence",
                    severity="warning",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=[it.evidence_id],
                    message=f"Evidence '{it.evidence_id}' is non-numeric; cannot validate numerical value.",
                    action="downgrade_confidence",
                )
            )
            status = "unresolved"
            continue

        compat, reason = _dimensions_compatible(claim, it, bundle)
        if not compat:
            issues.append(
                ValidationIssue(
                    issue_id=f"num:incompat:{claim.claim_id}:{it.evidence_id}",
                    validator_id="numerical",
                    rule_code="dimension_mismatch",
                    severity="critical",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=[it.evidence_id],
                    message=reason or "Incompatible comparison dimensions.",
                    action="reject_claim",
                )
            )
            status = "rejected"
            continue

        rule = get_tolerance(it.category, it.metric, ac)
        basis_required = bool(rule.price_basis_required) if rule else (it.category.lower() in _PRICE_BASIS_MATERIAL_CATEGORIES)
        if basis_required and it.price_basis == "unknown":
            issues.append(
                ValidationIssue(
                    issue_id=f"num:unknown_basis:{claim.claim_id}:{it.evidence_id}",
                    validator_id="numerical",
                    rule_code="unknown_price_basis",
                    severity="warning",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=[it.evidence_id],
                    message=f"Evidence '{it.evidence_id}' has unknown price_basis where price basis materially affects comparability.",
                    action="downgrade_confidence",
                )
            )
            if status != "rejected":
                status = "unresolved"
            continue

        diff = abs(float(claim.claimed_value) - float(it.value))
        if diff == 0.0:
            continue

        if rule is None or rule.status != "approved":
            issues.append(
                ValidationIssue(
                    issue_id=f"num:unapproved_tol:{claim.claim_id}:{it.evidence_id}",
                    validator_id="numerical",
                    rule_code="provisional_or_missing_tolerance",
                    severity="warning",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=[it.evidence_id],
                    message=(
                        f"Non-zero difference ({diff:.4g}) vs '{it.evidence_id}' cannot be accepted "
                        "without an approved ToleranceRule."
                    ),
                    action="downgrade_confidence",
                )
            )
            if status != "rejected":
                status = "unresolved"
            continue

        exceeds = False
        if rule.max_abs_diff is not None and diff > rule.max_abs_diff:
            exceeds = True
        if rule.max_rel_diff is not None:
            denom = max(abs(float(claim.claimed_value)), abs(float(it.value)), 1e-12)
            if (diff / denom) > rule.max_rel_diff:
                exceeds = True
        if exceeds:
            issues.append(
                ValidationIssue(
                    issue_id=f"num:mismatch:{claim.claim_id}:{it.evidence_id}",
                    validator_id="numerical",
                    rule_code="numerical_mismatch",
                    severity="critical",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=[it.evidence_id],
                    message=(
                        f"Claimed value {claim.claimed_value} {claim.claimed_unit or ''} contradicts "
                        f"evidence '{it.evidence_id}' ({it.value} {it.unit or ''}) beyond {rule.rule_id}."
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
