"""Capability-specific post-generation validation policies (Stage 2B.3a)."""
from app.intelligence.contracts.post_validation import ValidationPolicy

MARKET_PULSE_POLICY = ValidationPolicy(
    policy_id="policy.market_pulse.v1",
    capability="market_pulse",
    core_field_paths=["overview"],
    allow_stale_with_disclosure=False,
    forbid_predictions=True,
    forbid_watchlist_references=True,
    reject_on_empty_claims=True,
    require_validated_core_claim=True,
    max_rejected_core_claims=0,
    max_unresolved_core_claims=0,
    max_rejected_claim_ratio=0.35,
)

FIN_ANALYZE_POLICY = ValidationPolicy(
    policy_id="policy.fin_analyze.v1",
    capability="fin_analyze",
    core_field_paths=["summary", "overall_assessment"],
    require_evidence_refs=True,
    allow_stale_with_disclosure=True,
    allow_disclosed_provider_conflict=True,
    allow_ungrounded_causal_as_hypothesis=False,
    forbid_predictions=True,
    forbid_watchlist_references=False,
    reject_on_empty_claims=False,
    require_validated_core_claim=False,
    max_rejected_core_claims=0,
    max_unresolved_core_claims=None,
)
