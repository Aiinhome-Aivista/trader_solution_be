"""Deterministic directional and polarity validator (Stage 2B.3c)."""
from app.intelligence.contracts.evidence import EvidenceBundle, EvidenceItem
from app.intelligence.contracts.post_validation import (
    ClaimStatus,
    ClaimValidationResult,
    GeneratedClaim,
    ValidationIssue,
    ValidationPolicy,
)

_POS_DIRS = frozenset({"positive", "rising", "outperformed"})
_NEG_DIRS = frozenset({"negative", "falling", "underperformed"})
_REL_DIRS = frozenset({"outperformed", "underperformed", "in_line"})


def _subject_aliases(subject: str, bundle: EvidenceBundle) -> set[str]:
    ctx = bundle.context
    aliases = {subject.strip().lower()}
    idx_aliases = {
        v.strip().lower()
        for v in (ctx.index_symbol, ctx.index_canonical_id, ctx.index_display_name)
        if v and v.strip()
    }
    if subject.strip().lower() in idx_aliases:
        aliases.update(idx_aliases)
    return aliases


def _verify_benchmark_comparison(
    claim: GeneratedClaim,
    it: EvidenceItem,
    bundle: EvidenceBundle,
    is_rel_metric: bool,
) -> tuple[ClaimStatus, ValidationIssue | None]:
    """Verify subject, benchmark, relative comparison, and timeframe against EvidenceBundle."""
    if not is_rel_metric:
        return "rejected", ValidationIssue(
            issue_id=f"dir:rel_from_abs:{claim.claim_id}:{it.evidence_id}",
            validator_id="direction",
            rule_code="relative_claim_without_benchmark_metric",
            severity="critical",
            affected_claim_ids=[claim.claim_id],
            affected_evidence_ids=[it.evidence_id],
            message="Outperformance/underperformance cannot be inferred from an absolute-return metric.",
            action="reject_claim",
        )

    subj = (claim.subject or it.subject).strip()
    if not subj:
        return "unresolved", ValidationIssue(
            issue_id=f"dir:no_subj:{claim.claim_id}:{it.evidence_id}",
            validator_id="direction",
            rule_code="incomplete_benchmark_comparison",
            severity="warning",
            affected_claim_ids=[claim.claim_id],
            affected_evidence_ids=[it.evidence_id],
            message="Subject identity is missing for relative-performance comparison.",
            action="downgrade_confidence",
        )

    subj_aliases = _subject_aliases(subj, bundle)

    # Check explicit benchmark conflict between item context and bundle context
    ctx_bench = bundle.context.benchmark_symbol if bundle.context.benchmark_status == "resolved" else None
    it_bench = it.context.benchmark_symbol if (it.context and it.context.benchmark_status == "resolved") else None
    if ctx_bench and it_bench and ctx_bench.strip().lower() != it_bench.strip().lower():
        return "rejected", ValidationIssue(
            issue_id=f"dir:bench_conflict:{claim.claim_id}:{it.evidence_id}",
            validator_id="direction",
            rule_code="benchmark_identity_contradiction",
            severity="critical",
            affected_claim_ids=[claim.claim_id],
            affected_evidence_ids=[it.evidence_id],
            message=f"Conflicting benchmark identities: '{it_bench}' vs '{ctx_bench}'.",
            action="reject_claim",
        )

    bench_ref_items = [
        bundle.items[r.evidence_id]
        for r in claim.evidence_refs
        if r.role == "benchmark" and r.evidence_id in bundle.items
    ]
    expected_bench = (
        it_bench
        or ctx_bench
        or (bench_ref_items[0].subject if len(bench_ref_items) == 1 else None)
    )
    if not expected_bench:
        return "unresolved", ValidationIssue(
            issue_id=f"dir:no_bench:{claim.claim_id}:{it.evidence_id}",
            validator_id="direction",
            rule_code="incomplete_benchmark_comparison",
            severity="warning",
            affected_claim_ids=[claim.claim_id],
            affected_evidence_ids=[it.evidence_id],
            message="Benchmark identity is unresolved; cannot verify relative-performance comparison.",
            action="downgrade_confidence",
        )

    if expected_bench.strip().lower() in subj_aliases:
        return "rejected", ValidationIssue(
            issue_id=f"dir:self_bench:{claim.claim_id}:{it.evidence_id}",
            validator_id="direction",
            rule_code="benchmark_identity_contradiction",
            severity="critical",
            affected_claim_ids=[claim.claim_id],
            affected_evidence_ids=[it.evidence_id],
            message=f"Benchmark '{expected_bench}' cannot be the same instrument as subject '{subj}'.",
            action="reject_claim",
        )

    if not it.timeframe or (claim.timeframe and claim.timeframe.lower() != it.timeframe.lower()):
        return "unresolved", ValidationIssue(
            issue_id=f"dir:tf_missing:{claim.claim_id}:{it.evidence_id}",
            validator_id="direction",
            rule_code="incomplete_benchmark_comparison",
            severity="warning",
            affected_claim_ids=[claim.claim_id],
            affected_evidence_ids=[it.evidence_id],
            message="Compatible comparison timeframe is missing or mismatched for relative-performance claim.",
            action="downgrade_confidence",
        )

    # Resolve referenced input/related evidence items against EvidenceBundle
    ref_ids = list(it.calculation.input_evidence_ids if it.calculation else it.related_evidence_ids)
    resolved_refs = [bundle.items[rid] for rid in ref_ids if rid in bundle.items]
    if ref_ids and len(resolved_refs) < len(ref_ids):
        return "unresolved", ValidationIssue(
            issue_id=f"dir:missing_ref_items:{claim.claim_id}:{it.evidence_id}",
            validator_id="direction",
            rule_code="incomplete_benchmark_comparison",
            severity="warning",
            affected_claim_ids=[claim.claim_id],
            affected_evidence_ids=[it.evidence_id, *ref_ids],
            message="One or more referenced comparison inputs are missing from EvidenceBundle.",
            action="downgrade_confidence",
        )

    if resolved_refs:
        bench_low = expected_bench.strip().lower()
        has_subj_input = any(r.subject.strip().lower() in subj_aliases for r in resolved_refs)
        has_bench_input = any(r.subject.strip().lower() == bench_low for r in resolved_refs)
        tf_mismatch = any(r.timeframe and r.timeframe.lower() != it.timeframe.lower() for r in resolved_refs)
        if tf_mismatch:
            return "rejected", ValidationIssue(
                issue_id=f"dir:input_tf:{claim.claim_id}:{it.evidence_id}",
                validator_id="direction",
                rule_code="benchmark_timeframe_contradiction",
                severity="critical",
                affected_claim_ids=[claim.claim_id],
                affected_evidence_ids=[it.evidence_id, *ref_ids],
                message="Comparison inputs use incompatible timeframes.",
                action="reject_claim",
            )
        if not (has_subj_input and has_bench_input):
            return "unresolved", ValidationIssue(
                issue_id=f"dir:unmatched_pair:{claim.claim_id}:{it.evidence_id}",
                validator_id="direction",
                rule_code="incomplete_benchmark_comparison",
                severity="warning",
                affected_claim_ids=[claim.claim_id],
                affected_evidence_ids=[it.evidence_id, *ref_ids],
                message=f"Referenced evidence does not link both '{subj}' and benchmark '{expected_bench}'.",
                action="downgrade_confidence",
            )
    else:
        # Without resolved input/related evidence, deterministic_calc is always unresolved,
        # and non-deterministic items pass only if the item itself proves a relative comparison between subject & benchmark.
        bench_low = expected_bench.strip().lower()
        item_identifies_bench = bool(
            (it_bench and it_bench.strip().lower() == bench_low)
            or bench_low in it.metric.lower()
            or (it.source_symbol and bench_low in it.source_symbol.lower())
        )
        self_contained_comparison = (
            it.tier != "deterministic_calc"
            and it.category == "benchmark_comparison"
            and it.unit == "pp"
            and item_identifies_bench
        )
        if not self_contained_comparison:
            return "unresolved", ValidationIssue(
                issue_id=f"dir:no_comp_proof:{claim.claim_id}:{it.evidence_id}",
                validator_id="direction",
                rule_code="incomplete_benchmark_comparison",
                severity="warning",
                affected_claim_ids=[claim.claim_id],
                affected_evidence_ids=[it.evidence_id],
                message=(
                    f"Evidence '{it.evidence_id}' lacks resolved input pairs or self-contained "
                    f"relative-comparison proof between '{subj}' and '{expected_bench}'."
                ),
                action="downgrade_confidence",
            )

    return "valid", None


def validate_direction(
    claim: GeneratedClaim,
    bundle: EvidenceBundle,
    policy: ValidationPolicy,
) -> ClaimValidationResult:
    """Validate directional wording, rankings, and absolute-vs-relative distinctions using eligible evidence."""
    del policy
    matched_ids = [r.evidence_id for r in claim.evidence_refs]
    field_low = claim.field_path.lower()
    is_bull_field = field_low.startswith("bullish_themes") or field_low.startswith("strongest_sectors")
    is_bear_field = field_low.startswith("bearish_themes") or field_low.startswith("weakest_sectors")

    if claim.claimed_direction is None and not (is_bull_field or is_bear_field):
        return ClaimValidationResult(claim_id=claim.claim_id, status="valid", issues=[], matched_evidence_ids=matched_ids)

    accepted_set = set(bundle.accepted_ids)
    eligible = [
        bundle.items[r.evidence_id]
        for r in claim.evidence_refs
        if r.evidence_id in accepted_set and r.evidence_id in bundle.items
    ]
    # Filter to evidence items matching claim subject & metric when specified
    if claim.subject:
        ctx = bundle.context
        aliases = {
            v.lower()
            for v in (ctx.index_symbol, ctx.index_canonical_id, ctx.index_display_name)
            if v
        }
        eligible = [
            it for it in eligible
            if it.subject.lower() == claim.subject.lower()
            or (claim.subject.lower() in aliases and it.subject.lower() in aliases)
        ]
    if claim.metric:
        eligible = [it for it in eligible if it.metric.lower() == claim.metric.lower()]

    if not eligible:
        return ClaimValidationResult(
            claim_id=claim.claim_id,
            status="unresolved",
            issues=[
                ValidationIssue(
                    issue_id=f"dir:no_eligible:{claim.claim_id}",
                    validator_id="direction",
                    rule_code="missing_directional_evidence",
                    severity="warning",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=matched_ids,
                    message="Insufficient eligible evidence with matching subject/metric to verify directional claim.",
                    action="downgrade_confidence",
                )
            ],
            matched_evidence_ids=matched_ids,
        )

    issues: list[ValidationIssue] = []
    status: ClaimStatus = "valid"

    for it in eligible:
        if not isinstance(it.value, (int, float)):
            continue
        val = float(it.value)
        is_rel_metric = it.unit == "pp" or "relative" in it.metric.lower() or it.category == "benchmark_comparison"

        # Verify subject, benchmark, relative comparison, and timeframe for relative claims
        if claim.claimed_direction in _REL_DIRS:
            b_status, b_issue = _verify_benchmark_comparison(claim, it, bundle, is_rel_metric)
            if b_issue is not None:
                issues.append(b_issue)
                if b_status == "rejected":
                    status = "rejected"
                elif status != "rejected":
                    status = b_status
                continue

        if claim.claimed_direction in _POS_DIRS and val <= 0:
            issues.append(
                ValidationIssue(
                    issue_id=f"dir:pos_contra:{claim.claim_id}:{it.evidence_id}",
                    validator_id="direction",
                    rule_code="direction_contradiction",
                    severity="critical",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=[it.evidence_id],
                    message=f"Claimed '{claim.claimed_direction}' contradicts evidence value {val} ({it.unit or ''}).",
                    action="reject_claim",
                )
            )
            status = "rejected"
        elif claim.claimed_direction in _NEG_DIRS and val >= 0:
            issues.append(
                ValidationIssue(
                    issue_id=f"dir:neg_contra:{claim.claim_id}:{it.evidence_id}",
                    validator_id="direction",
                    rule_code="direction_contradiction",
                    severity="critical",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=[it.evidence_id],
                    message=f"Claimed '{claim.claimed_direction}' contradicts evidence value {val} ({it.unit or ''}).",
                    action="reject_claim",
                )
            )
            status = "rejected"
        elif claim.claimed_direction == "in_line" and is_rel_metric and abs(val) > 0.05:
            issues.append(
                ValidationIssue(
                    issue_id=f"dir:inline_contra:{claim.claim_id}:{it.evidence_id}",
                    validator_id="direction",
                    rule_code="direction_contradiction",
                    severity="critical",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=[it.evidence_id],
                    message=f"Claimed 'in_line' contradicts relative difference {val} pp.",
                    action="reject_claim",
                )
            )
            status = "rejected"
        elif claim.claimed_direction == "flat" and abs(val) > 0.15:
            issues.append(
                ValidationIssue(
                    issue_id=f"dir:flat_contra:{claim.claim_id}:{it.evidence_id}",
                    validator_id="direction",
                    rule_code="direction_contradiction",
                    severity="critical",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=[it.evidence_id],
                    message=f"Claimed 'flat' contradicts non-flat evidence value {val}.",
                    action="reject_claim",
                )
            )
            status = "rejected"

        # Theme/ranking bucket polarity check (absolute unless explicitly relative)
        if not is_rel_metric:
            if is_bull_field and val < 0:
                issues.append(
                    ValidationIssue(
                        issue_id=f"dir:bull_neg:{claim.claim_id}:{it.evidence_id}",
                        validator_id="direction",
                        rule_code="negative_value_in_bullish_section",
                        severity="critical",
                        affected_claim_ids=[claim.claim_id],
                        affected_evidence_ids=[it.evidence_id],
                        message=f"Negative absolute value ({val}) cannot appear in bullish/strongest section.",
                        action="reject_claim",
                    )
                )
                status = "rejected"
            elif is_bear_field and val > 0:
                issues.append(
                    ValidationIssue(
                        issue_id=f"dir:bear_pos:{claim.claim_id}:{it.evidence_id}",
                        validator_id="direction",
                        rule_code="positive_value_in_bearish_section",
                        severity="critical",
                        affected_claim_ids=[claim.claim_id],
                        affected_evidence_ids=[it.evidence_id],
                        message=f"Positive absolute value ({val}) cannot appear in bearish/weakest section.",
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
