"""Deterministic contradiction detection and conflict-root deduplication (Stage 2B.2)."""
from datetime import UTC, datetime

from app.intelligence.contracts.context import ContextSpec
from app.intelligence.contracts.evidence import EvidenceItem, EvidenceQualityAssessment
from app.intelligence.contracts.validation import (
    ConfidencePenaltySummary,
    ContradictionRecord,
    ToleranceRule,
)
from app.intelligence.reasoning.tolerances import get_tolerance


def _ts_epoch(iso_str: str | None) -> float | None:
    if not iso_str:
        return None
    dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return None
    return dt.astimezone(UTC).timestamp()


def _exceeds_tolerance(a: float, b: float, rule: ToleranceRule) -> bool:
    diff = abs(a - b)
    if rule.max_abs_diff is not None and diff > rule.max_abs_diff:
        return True
    if rule.max_rel_diff is not None:
        denom = max(abs(a), abs(b), 1e-12)
        if (diff / denom) > rule.max_rel_diff:
            return True
    return False


def detect_contradictions(
    items: dict[str, EvidenceItem],
    assessments: dict[str, EvidenceQualityAssessment],
    context: ContextSpec,
) -> tuple[list[ContradictionRecord], list[ContradictionRecord], ConfidencePenaltySummary, dict[str, str]]:
    """Compare compatible EvidenceItems without auto-selecting providers or rewriting observations.

    Returns (contradictions, divergences, penalty_summary, conflict_status_updates).
    """
    contradictions: list[ContradictionRecord] = []
    divergences: list[ContradictionRecord] = []
    conflict_updates: dict[str, str] = {}
    conflict_roots: dict[str, set[str]] = {}
    ac = context.asset_class if context.asset_class_status != "unresolved" else None

    # 1. Confirmed identity mismatches -> hard_contradiction
    for eid, assess in assessments.items():
        if assess.identity_valid is False:
            cid = f"id_mismatch:{eid}"
            contradictions.append(
                ContradictionRecord(
                    contradiction_id=cid,
                    conflict_group_id=cid,
                    classification="hard_contradiction",
                    rule_code="identity_mismatch",
                    severity="critical",
                    affected_evidence_ids=[eid],
                    explanation=f"Confirmed instrument/subject identity mismatch for '{eid}'.",
                    requires_rejection=True,
                )
            )
            conflict_updates[eid] = "conflicting"
            conflict_roots.setdefault(cid, set()).add(eid)

    # 2. Group raw observations by (subject, category, metric, timeframe) for cross-provider comparison
    groups: dict[tuple[str, str, str, str], list[EvidenceItem]] = {}
    for it in items.values():
        if it.tier in ("provider_observation", "verified_fact") and isinstance(it.value, (int, float)):
            key = (it.subject.lower(), it.category.lower(), it.metric.lower(), (it.timeframe or "").lower())
            groups.setdefault(key, []).append(it)

    for (subj, cat, metric, tf), grp in sorted(groups.items()):
        if len(grp) < 2:
            continue
        for i in range(len(grp)):
            for j in range(i + 1, len(grp)):
                a, b = grp[i], grp[j]
                if a.unit != b.unit or a.currency != b.currency:
                    cid = f"incompat:{subj}:{metric}:{i}_{j}"
                    contradictions.append(
                        ContradictionRecord(
                            contradiction_id=cid,
                            conflict_group_id=cid,
                            classification="incompatible_observation",
                            rule_code="unit_or_currency_mismatch",
                            severity="warning",
                            affected_evidence_ids=[a.evidence_id, b.evidence_id],
                            explanation=f"Incompatible unit/currency between '{a.source}' and '{b.source}' for {subj}/{metric}.",
                            requires_rejection=False,
                        )
                    )
                    continue

                rule = get_tolerance(cat, metric, ac)
                if rule is None:
                    cid = f"no_tol:{subj}:{metric}:{i}_{j}"
                    contradictions.append(
                        ContradictionRecord(
                            contradiction_id=cid,
                            conflict_group_id=cid,
                            classification="insufficient_evidence",
                            rule_code="unconfigured_tolerance",
                            severity="warning",
                            affected_evidence_ids=[a.evidence_id, b.evidence_id],
                            explanation=f"No ToleranceRule configured for ({cat}, {metric}, {ac}); comparison unresolved.",
                            requires_rejection=False,
                        )
                    )
                    continue

                if rule.price_basis_required and (
                    a.price_basis == "unknown" or b.price_basis == "unknown" or a.price_basis != b.price_basis
                ):
                    cid = f"basis:{subj}:{metric}:{i}_{j}"
                    contradictions.append(
                        ContradictionRecord(
                            contradiction_id=cid,
                            conflict_group_id=cid,
                            classification="incompatible_observation",
                            rule_code="price_basis_incompatible",
                            severity="warning",
                            affected_evidence_ids=[a.evidence_id, b.evidence_id],
                            tolerance_rule_id=rule.rule_id,
                            explanation=f"Incompatible or unknown price_basis ({a.price_basis} vs {b.price_basis}).",
                            requires_rejection=False,
                        )
                    )
                    continue

                ta, tb = _ts_epoch(a.observation_timestamp), _ts_epoch(b.observation_timestamp)
                if ta is not None and tb is not None and abs(ta - tb) > rule.max_timestamp_skew_s:
                    cid = f"skew:{subj}:{metric}:{i}_{j}"
                    divergences.append(
                        ContradictionRecord(
                            contradiction_id=cid,
                            conflict_group_id=cid,
                            classification="timestamp_diff",
                            rule_code="timestamp_skew_exceeded",
                            severity="warning",
                            affected_evidence_ids=[a.evidence_id, b.evidence_id],
                            tolerance_rule_id=rule.rule_id,
                            explanation=f"Observations differ in timestamp by {abs(ta - tb):.0f}s (>{rule.max_timestamp_skew_s}s).",
                            requires_rejection=False,
                        )
                    )
                    continue

                if rule.status != "approved":
                    cid = f"prov_tol:{subj}:{metric}:{i}_{j}"
                    contradictions.append(
                        ContradictionRecord(
                            contradiction_id=cid,
                            conflict_group_id=cid,
                            classification="insufficient_evidence",
                            rule_code="provisional_tolerance_pending_calibration",
                            severity="warning",
                            affected_evidence_ids=[a.evidence_id, b.evidence_id],
                            tolerance_rule_id=rule.rule_id,
                            explanation=(
                                f"ToleranceRule '{rule.rule_id}' is '{rule.status}' (pending calibration); "
                                f"both observations from '{a.source}' and '{b.source}' preserved without classifying agreement or conflict."
                            ),
                            requires_rejection=False,
                        )
                    )
                    continue

                if _exceeds_tolerance(float(a.value), float(b.value), rule):
                    group_id = f"provider_conflict:{subj}:{cat}:{metric}:{tf}"
                    contradictions.append(
                        ContradictionRecord(
                            contradiction_id=f"{group_id}:{i}_{j}",
                            conflict_group_id=group_id,
                            classification="provider_conflict",
                            rule_code="provider_disagreement_exceeds_tolerance",
                            severity="warning",
                            affected_evidence_ids=[a.evidence_id, b.evidence_id],
                            tolerance_rule_id=rule.rule_id,
                            explanation=(
                                f"Disagreement between '{a.source}' ({a.value}) and '{b.source}' ({b.value}) "
                                f"exceeds {rule.rule_id}; both preserved without choosing a preferred provider."
                            ),
                            requires_rejection=False,
                        )
                    )
                    conflict_updates[a.evidence_id] = "conflicting"
                    conflict_updates[b.evidence_id] = "conflicting"
                    conflict_roots.setdefault(group_id, set()).update([a.evidence_id, b.evidence_id])
                else:
                    divergences.append(
                        ContradictionRecord(
                            contradiction_id=f"prov_diff:{subj}:{metric}:{i}_{j}",
                            conflict_group_id=f"prov_diff:{subj}:{metric}",
                            classification="legitimate_provider_diff",
                            rule_code="within_tolerance",
                            severity="info",
                            affected_evidence_ids=[a.evidence_id, b.evidence_id],
                            tolerance_rule_id=rule.rule_id,
                            explanation=f"Provider values for {subj}/{metric} are within {rule.rule_id}.",
                            requires_rejection=False,
                        )
                    )

    # 3. Deterministic calculation input-dependency propagation & hard_contradiction check
    unresolved_deps: list[str] = []
    for eid, it in items.items():
        if it.tier != "deterministic_calc" or it.calculation is None:
            continue
        dep_conflicts = [inp for inp in it.calculation.input_evidence_ids if conflict_updates.get(inp) == "conflicting"]
        if dep_conflicts:
            conflict_updates[eid] = "conflicting"
            unresolved_deps.append(eid)
            contradictions.append(
                ContradictionRecord(
                    contradiction_id=f"dep_conflict:{eid}",
                    conflict_group_id=f"dep_conflict:{','.join(sorted(dep_conflicts))}",
                    classification="insufficient_evidence",
                    rule_code="unresolved_input_conflict",
                    severity="warning",
                    affected_evidence_ids=[eid, *dep_conflicts],
                    explanation=f"Calculation '{it.calculation.formula_id}' depends on disputed evidence; marked unresolved.",
                    requires_rejection=False,
                )
            )
            continue

        # Check if calculation has a matching raw observation to reconcile against
        raw_peer = next(
            (
                other for other in items.values()
                if other.evidence_id != eid
                and other.tier in ("verified_fact", "provider_observation")
                and other.subject.lower() == it.subject.lower()
                and other.category.lower() == it.category.lower()
                and other.metric.lower() == it.metric.lower()
                and (other.timeframe or "") == (it.timeframe or "")
                and isinstance(other.value, (int, float))
                and isinstance(it.value, (int, float))
            ),
            None,
        )
        if raw_peer is None:
            continue
        rule = get_tolerance(it.category, it.metric, ac)
        all_inputs_trustworthy = all(
            inp in items
            and items[inp].verification_status in ("verified", "provider_reported", "derived")
            and assessments.get(inp) is not None
            and assessments[inp].identity_valid is not False
            for inp in it.calculation.input_evidence_ids
        )
        compatible = (
            raw_peer.unit == it.unit
            and raw_peer.currency == it.currency
            and raw_peer.price_basis == it.price_basis
            and raw_peer.price_basis != "unknown"
        )
        if rule and rule.status == "approved" and all_inputs_trustworthy and compatible:
            if _exceeds_tolerance(float(it.value), float(raw_peer.value), rule):
                cid = f"hard_calc:{eid}"
                contradictions.append(
                    ContradictionRecord(
                        contradiction_id=cid,
                        conflict_group_id=cid,
                        classification="hard_contradiction",
                        rule_code="calc_contradicts_inputs",
                        severity="critical",
                        affected_evidence_ids=[eid, raw_peer.evidence_id, *it.calculation.input_evidence_ids],
                        tolerance_rule_id=rule.rule_id,
                        explanation=(
                            f"Calculation '{it.calculation.formula_id}' ({it.value}) exceeds approved tolerance vs {raw_peer.value}."
                        ),
                        requires_rejection=True,
                    )
                )
                conflict_updates[eid] = "conflicting"
                conflict_roots.setdefault(cid, set()).add(eid)
        elif rule and _exceeds_tolerance(float(it.value), float(raw_peer.value), rule):
            contradictions.append(
                ContradictionRecord(
                    contradiction_id=f"unverified_calc_diff:{eid}",
                    conflict_group_id=f"unverified_calc_diff:{eid}",
                    classification="insufficient_evidence",
                    rule_code="provisional_or_incompatible_calc_diff",
                    severity="warning",
                    affected_evidence_ids=[eid, raw_peer.evidence_id],
                    tolerance_rule_id=rule.rule_id,
                    explanation=(
                        f"Calculation '{it.calculation.formula_id}' differs from '{raw_peer.source}', "
                        "but tolerance is provisional or inputs/basis are not fully verified."
                    ),
                    requires_rejection=False,
                )
            )

    # Deduplicate confidence penalties by canonical conflict root
    unique_roots = sorted(conflict_roots.keys())
    reasons: list[str] = []
    if unique_roots:
        reasons.append(
            f"{len(unique_roots)} unresolved conflict root(s) detected ({', '.join(unique_roots)}); High confidence prohibited."
        )
    if unresolved_deps:
        reasons.append(f"{len(unresolved_deps)} downstream calculation(s) inherit unresolved conflict dependencies.")

    penalty_summary = ConfidencePenaltySummary(
        prohibits_high_confidence=bool(unique_roots),
        unique_conflict_roots=unique_roots,
        unresolved_dependency_ids=sorted(set(unresolved_deps)),
        reasons=reasons,
    )
    return contradictions, divergences, penalty_summary, conflict_updates
