"""EvidenceBundle and ValidationReport orchestrator (Stage 2B.2)."""
from typing import Any

from app.intelligence.contracts.common import ProvenanceRef
from app.intelligence.contracts.context import ContextSpec
from app.intelligence.contracts.evidence import (
    EvidenceBundle,
    EvidenceItem,
    EvidenceQualityAssessment,
    StaleEvidencePolicy,
)
from app.intelligence.contracts.validation import ValidationReport
from app.intelligence.evidence.normalizer import normalize_calculation, normalize_provider_observation
from app.intelligence.evidence.quality import (
    assess_item_quality,
    compute_completeness,
    finalize_eligibility,
)
from app.intelligence.reasoning.contradictions import detect_contradictions


def build_evidence_bundle(
    context: ContextSpec,
    *,
    raw_observations: list[dict[str, Any]] | None = None,
    calculations: list[dict[str, Any]] | None = None,
    expected_evidence_ids: list[str] | None = None,
    stale_policy: StaleEvidencePolicy | None = None,
    snapshot_id: str | None = None,
    clock_skew_tolerance_s: int = 300,
) -> tuple[EvidenceBundle, ValidationReport]:
    """Run Normalizer -> Quality Assessor -> Contradiction Detector -> Final Eligibility & Bundle."""
    items: dict[str, EvidenceItem] = {}
    assessments: dict[str, EvidenceQualityAssessment] = {}
    diagnostics: list[str] = []
    disclosures: list[str] = []

    # 1. Normalize raw provider observations
    for raw in raw_observations or []:
        kwargs = dict(raw)
        kwargs.setdefault("context", context)
        if snapshot_id and "snapshot_id" not in kwargs:
            kwargs["snapshot_id"] = snapshot_id
        it = normalize_provider_observation(**kwargs)
        items[it.evidence_id] = it
        diagnostics.extend(w for w in it.warnings if w.startswith("identity_non_reusable"))

    # 2. Normalize deterministic calculations (resolving input_items from already-normalized items)
    for calc in calculations or []:
        c_kwargs = dict(calc)
        c_kwargs.setdefault("context", context)
        if snapshot_id and "snapshot_id" not in c_kwargs:
            c_kwargs["snapshot_id"] = snapshot_id
        if "input_items" not in c_kwargs:
            dep_ids = c_kwargs.pop("input_evidence_ids", [])
            c_kwargs["input_items"] = [items[eid] for eid in dep_ids if eid in items]
        it = normalize_calculation(**c_kwargs)
        items[it.evidence_id] = it
        diagnostics.extend(w for w in it.warnings if w.startswith("identity_non_reusable"))

    # 3. Initial quality assessment
    for eid, it in items.items():
        assess, q_notes = assess_item_quality(
            it, context, stale_policy=stale_policy, clock_skew_tolerance_s=clock_skew_tolerance_s
        )
        assessments[eid] = assess
        diagnostics.extend(q_notes)

    # 4. Contradiction detection & dependency propagation
    contradictions, divergences, penalty_summary, conflict_updates = detect_contradictions(items, assessments, context)

    # 5. Recompute final eligibility after contradiction detection (conflicting items never in accepted_ids)
    for eid, it in items.items():
        assess = assessments[eid]
        if eid in conflict_updates:
            assess = assess.model_copy(update={"conflict_status": conflict_updates[eid]})
        assessments[eid] = finalize_eligibility(it, assess)

    accepted_ids: list[str] = []
    stale_ids: list[str] = []
    stale_but_usable_ids: list[str] = []
    unverified_ids: list[str] = []
    conflicting_ids: list[str] = []
    unknown_ids: list[str] = []

    for eid, assess in assessments.items():
        it = items[eid]
        if assess.eligible_for_interpretation:
            accepted_ids.append(eid)
        if assess.freshness_status == "stale":
            stale_ids.append(eid)
        if assess.stale_but_usable:
            stale_but_usable_ids.append(eid)
            disclosures.append(
                f"Stale evidence '{eid}' used under explicit policy ({stale_policy.analytical_purpose if stale_policy else 'declared'})."
            )
        if assess.verification_status == "unverified":
            unverified_ids.append(eid)
        if assess.conflict_status == "conflicting":
            conflicting_ids.append(eid)
        if it.tier == "unknown" or it.value is None:
            unknown_ids.append(eid)

    if conflicting_ids:
        disclosures.append(
            f"Unresolved conflict affects evidence {sorted(conflicting_ids)}; disputed values must not be stated as fact."
        )

    completeness = compute_completeness(items, expected_evidence_ids or [], context)

    seen_prov: set[tuple[str, str | None]] = set()
    provenance: list[ProvenanceRef] = []
    for it in items.values():
        for p in it.provenance:
            k = (p.source_id, p.reference)
            if k not in seen_prov:
                seen_prov.add(k)
                provenance.append(p)

    cache_eligible = all(it.identity_reusable for it in items.values()) and all(
        it.calculation.cache_eligible for it in items.values() if it.calculation is not None
    )

    has_hard = any(c.requires_rejection for c in contradictions)
    if has_hard:
        rep_status = "invalid"
    elif contradictions or stale_ids or unverified_ids or completeness.absent_ids:
        rep_status = "valid_with_warnings"
    else:
        rep_status = "valid"

    warnings = list(dict.fromkeys([c.explanation for c in contradictions] + disclosures))
    bundle = EvidenceBundle(
        context=context,
        items=items,
        assessments=assessments,
        accepted_ids=accepted_ids,
        stale_ids=stale_ids,
        stale_but_usable_ids=stale_but_usable_ids,
        unverified_ids=unverified_ids,
        conflicting_ids=conflicting_ids,
        unknown_ids=unknown_ids,
        absent_expected_ids=completeness.absent_ids,
        completeness=completeness,
        provenance=provenance,
        disclosures=list(dict.fromkeys(disclosures)),
        diagnostics=list(dict.fromkeys(diagnostics)),
        cache_eligible=cache_eligible,
    )
    report = ValidationReport(
        status=rep_status,
        contradictions=contradictions,
        divergences=divergences,
        confidence_penalties=penalty_summary,
        warnings=warnings,
        diagnostics=list(dict.fromkeys(diagnostics)),
    )
    return bundle, report
