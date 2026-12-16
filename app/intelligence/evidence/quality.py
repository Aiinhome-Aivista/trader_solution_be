"""Deterministic evidence quality, freshness, identity, stale-policy, and completeness assessment (Stage 2B.2)."""
from datetime import UTC, datetime

from app.intelligence.contracts.common import FreshnessStatus
from app.intelligence.contracts.context import ContextSpec
from app.intelligence.contracts.evidence import (
    CompletenessReport,
    EvidenceItem,
    EvidenceQualityAssessment,
    StaleEvidencePolicy,
)

# Configurable freshness limits (seconds) by asset class; never applied when asset_class is unresolved
_ASSET_CLASS_FRESHNESS_S: dict[str, int] = {
    "equities": 4 * 86400,      # covers weekends/holidays for daily equity closes
    "etfs_indices": 4 * 86400,
    "forex": 12 * 3600,
    "crypto": 2 * 3600,
    "futures": 2 * 86400,
    "options": 4 * 86400,
    "bonds_rates": 4 * 86400,
    "commodities": 2 * 86400,
}

# Categories where verified instrument/subject identity is strictly mandatory for acceptance
_IDENTITY_CRITICAL_CATEGORIES = frozenset({
    "quote",
    "return",
    "benchmark_comparison",
    "index",
    "fundamental",
    "options_metric",
    "corporate_event",
})


def _parse_utc(iso_str: str) -> datetime | None:
    dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return None
    return dt.astimezone(UTC)


def _assess_freshness(
    item: EvidenceItem,
    context: ContextSpec,
    *,
    clock_skew_tolerance_s: int = 300,
    max_age_override_s: int | None = None,
) -> tuple[FreshnessStatus, float | None, list[str]]:
    if not item.observation_timestamp:
        return "unknown", None, ["Missing observation_timestamp; freshness is unknown."]
    obs_dt = _parse_utc(item.observation_timestamp)
    ret_dt = _parse_utc(item.retrieval_timestamp)
    if obs_dt is None or ret_dt is None:
        return "unknown", None, ["Timezone-naive ISO-8601 timestamp rejected; freshness is unknown."]
    age_s = (ret_dt - obs_dt).total_seconds()
    if age_s < -clock_skew_tolerance_s:
        return "future_skew", age_s, [f"observation_timestamp exceeds retrieval_timestamp by {-age_s:.0f}s."]

    ac = context.asset_class if context.asset_class_status != "unresolved" else None
    max_age = max_age_override_s or (_ASSET_CLASS_FRESHNESS_S.get(ac) if ac else None)
    if max_age is None:
        # Never inherit US equity freshness assumptions when asset_class is unresolved
        return "unknown", age_s, ["Unresolved asset_class prevents deterministic freshness threshold evaluation."]
    if age_s > max_age:
        return "stale", age_s, [f"Observation age ({age_s / 3600:.1f}h) exceeds threshold ({max_age / 3600:.1f}h)."]
    return "fresh", age_s, []


def _assess_identity(item: EvidenceItem, context: ContextSpec) -> tuple[bool | None, list[str]]:
    if context.index_canonical_id and item.subject.upper() in (
        (context.index_symbol or "").upper(),
        context.index_canonical_id.upper(),
    ):
        if context.index_verification_status in ("unverified", "requires_authoritative_verification") and not context.index_symbol_verified:
            return None, [f"Index identity '{context.index_canonical_id}' uses unverified provider symbol."]
        return True, []
    if context.market_status == "unresolved" and item.category in _IDENTITY_CRITICAL_CATEGORIES:
        return None, [f"Cannot confirm identity for '{item.subject}' while market context is unresolved."]
    if item.source_symbol and context.symbol and item.source_symbol.upper() != context.symbol.upper():
        if item.subject.upper() == context.symbol.upper():
            return False, [f"Source symbol '{item.source_symbol}' mismatches context symbol '{context.symbol}'."]
    if item.category in _IDENTITY_CRITICAL_CATEGORIES:
        if item.verification_status == "unverified":
            return None, [f"Unverified identity for identity-critical category '{item.category}'."]
        return True, []
    return None if item.verification_status == "unverified" else True, []


def _assess_unit_consistency(item: EvidenceItem, context: ContextSpec) -> tuple[bool | None, list[str]]:
    if item.currency and context.currency and context.market_status != "unresolved":
        if item.currency.upper() != context.currency.upper():
            return False, [f"Currency mismatch: item '{item.currency}' vs context '{context.currency}'."]
    if item.unit is None and item.value is not None and isinstance(item.value, (int, float)):
        return None, ["Numeric evidence item lacks explicit unit."]
    return True, []


def assess_item_quality(
    item: EvidenceItem,
    context: ContextSpec,
    *,
    stale_policy: StaleEvidencePolicy | None = None,
    clock_skew_tolerance_s: int = 300,
    max_age_override_s: int | None = None,
) -> tuple[EvidenceQualityAssessment, list[str]]:
    """Evaluate freshness, identity, currency/unit, and stale-policy eligibility for one EvidenceItem."""
    notes: list[str] = []
    freshness, age_s, f_notes = _assess_freshness(
        item, context, clock_skew_tolerance_s=clock_skew_tolerance_s, max_age_override_s=max_age_override_s
    )
    notes.extend(f_notes)
    id_valid, id_notes = _assess_identity(item, context)
    notes.extend(id_notes)
    unit_ok, u_notes = _assess_unit_consistency(item, context)
    notes.extend(u_notes)

    stale_usable = False
    if freshness == "stale" and stale_policy and stale_policy.allow_stale and not stale_policy.intraday:
        cat_ok = not stale_policy.allowed_categories or item.category in stale_policy.allowed_categories
        age_ok = age_s is not None and stale_policy.max_stale_age_s is not None and age_s <= stale_policy.max_stale_age_s
        if cat_ok and age_ok:
            stale_usable = True
            notes.append(
                f"Stale evidence '{item.evidence_id}' permitted under explicit policy ({stale_policy.analytical_purpose})."
            )

    assessment = EvidenceQualityAssessment(
        evidence_id=item.evidence_id,
        verification_status=item.verification_status,
        freshness_status=freshness,
        identity_valid=id_valid,
        unit_consistent=unit_ok,
        conflict_status="none",
        stale_but_usable=stale_usable,
        eligible_for_interpretation=False,
        ineligibility_reasons=[],
    )
    return finalize_eligibility(item, assessment), notes


def finalize_eligibility(item: EvidenceItem, assessment: EvidenceQualityAssessment) -> EvidenceQualityAssessment:
    """Recompute final interpretation eligibility (must run after contradiction detection)."""
    reasons: list[str] = []
    if item.value is None or item.tier == "unknown":
        reasons.append("missing_or_unknown_value")
    if assessment.verification_status == "unverified":
        reasons.append("unverified_evidence")
    if assessment.conflict_status == "conflicting":
        reasons.append("unresolved_conflict")
    if assessment.identity_valid is False:
        reasons.append("identity_mismatch")
    elif assessment.identity_valid is None and item.category in _IDENTITY_CRITICAL_CATEGORIES:
        reasons.append("identity_unestablished")
    if assessment.unit_consistent is False:
        reasons.append("unit_or_currency_mismatch")
    if assessment.freshness_status == "future_skew":
        reasons.append("future_timestamp_skew")
    elif assessment.freshness_status == "unknown":
        reasons.append("unknown_freshness")
    elif assessment.freshness_status == "stale" and not assessment.stale_but_usable:
        reasons.append("stale_evidence")

    return assessment.model_copy(
        update={
            "eligible_for_interpretation": len(reasons) == 0,
            "ineligibility_reasons": reasons,
        }
    )


def compute_completeness(
    items: dict[str, EvidenceItem],
    expected_evidence_ids: list[str],
    context: ContextSpec,
) -> CompletenessReport:
    """Compute completeness strictly against expected_evidence_ids; empty set returns not_applicable."""
    if not expected_evidence_ids:
        return CompletenessReport(status="not_applicable", expected_count=0, present_count=0, unknown_count=0, completeness_pct=None)
    if context.market_status == "unresolved" and context.asset_class_status == "unresolved":
        return CompletenessReport(
            status="unknown",
            expected_count=len(expected_evidence_ids),
            present_count=0,
            unknown_count=0,
            absent_ids=list(expected_evidence_ids),
            completeness_pct=None,
        )

    present = 0
    unknown_cnt = 0
    absent: list[str] = []
    for eid in expected_evidence_ids:
        it = items.get(eid)
        if it is None:
            absent.append(eid)
        elif it.tier == "unknown" or it.value is None:
            unknown_cnt += 1
        else:
            present += 1

    total = len(expected_evidence_ids)
    pct = round(present / total * 100, 1)
    if present == total:
        status = "complete"
    elif present == 0:
        status = "empty"
    else:
        status = "partial"
    return CompletenessReport(
        status=status,
        expected_count=total,
        present_count=present,
        unknown_count=unknown_cnt,
        absent_ids=absent,
        completeness_pct=pct,
    )
