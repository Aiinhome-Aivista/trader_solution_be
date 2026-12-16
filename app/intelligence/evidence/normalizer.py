"""Deterministic normalization from raw provider/calculation dicts to EvidenceItem (Stage 2B.2)."""
from datetime import UTC, datetime
from typing import Any

from app.intelligence.contracts.common import PriceBasis, ProvenanceRef, VerificationStatus
from app.intelligence.contracts.context import ContextSpec
from app.intelligence.contracts.evidence import CalculationMeta, EvidenceItem
from app.intelligence.evidence.identity import build_evidence_id


def _iso_utc(ts: str | int | float | None) -> tuple[str | None, str | None]:
    """Normalize epoch or timezone-aware ISO-8601 to UTC ISO string; reject timezone-naive ISO strings."""
    if ts is None or (isinstance(ts, str) and not ts.strip()):
        return None, None
    if isinstance(ts, (int, float)):
        return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), None
    raw = ts.strip()
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return None, f"naive_timestamp_rejected: timezone-naive ISO-8601 timestamp '{raw}' is not permitted."
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), None


def _now_utc_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_provider_observation(
    *,
    category: str,
    subject: str,
    metric: str,
    value: Any,
    source: str,
    source_symbol: str | None = None,
    unit: str | None = None,
    currency: str | None = None,
    price_basis: PriceBasis = "unknown",
    observation_timestamp: str | int | float | None = None,
    retrieval_timestamp: str | None = None,
    timeframe: str | None = None,
    snapshot_id: str | None = None,
    context: ContextSpec | None = None,
    verified_authoritative: bool = False,
    symbol_verified: bool = True,
    missing_fields: list[str] | None = None,
    provenance: list[ProvenanceRef] | None = None,
    warnings: list[str] | None = None,
    limitations: list[str] | None = None,
) -> EvidenceItem:
    """Normalize a raw observation without ever converting missing values to zero or auto-promoting provider data."""
    ev_id, reusable, id_diags = build_evidence_id(
        category,
        subject,
        metric,
        source,
        timeframe,
        observation_timestamp=observation_timestamp,
        snapshot_id=snapshot_id,
    )
    all_warnings = list(warnings or []) + id_diags
    obs_iso, obs_err = _iso_utc(observation_timestamp)
    if obs_err:
        all_warnings.append(obs_err)
    ret_iso, ret_err = _iso_utc(retrieval_timestamp)
    if ret_err:
        all_warnings.append(ret_err)
    ret_iso = ret_iso or _now_utc_iso()

    if value is None:
        tier = "unknown"
        ver_status: VerificationStatus = "unverified"
    elif verified_authoritative:
        tier = "verified_fact"
        ver_status = "verified"
    else:
        tier = "provider_observation"
        ver_status = "provider_reported" if symbol_verified else "unverified"

    prov = list(provenance or [])
    if not prov and source:
        prov.append(ProvenanceRef(source_id=source.lower().replace(" ", "_"), source_type="provider_spec", title=source))

    return EvidenceItem(
        evidence_id=ev_id,
        category=category,
        subject=subject,
        metric=metric,
        tier=tier,
        verification_status=ver_status,
        value=value,
        missing_fields=list(missing_fields or []),
        unit=unit,
        currency=currency,
        price_basis=price_basis,
        source=source,
        source_symbol=source_symbol,
        observation_timestamp=obs_iso,
        retrieval_timestamp=ret_iso,
        timeframe=timeframe,
        context=context,
        provenance=prov,
        identity_reusable=reusable,
        warnings=all_warnings,
        limitations=list(limitations or []),
    )


def normalize_calculation(
    *,
    category: str,
    subject: str,
    metric: str,
    value: Any,
    formula_id: str,
    formula_version: str,
    input_items: list[EvidenceItem],
    unit: str | None = None,
    currency: str | None = None,
    price_basis: PriceBasis = "unknown",
    observation_timestamp: str | int | float | None = None,
    retrieval_timestamp: str | None = None,
    timeframe: str | None = None,
    snapshot_id: str | None = None,
    context: ContextSpec | None = None,
    warnings: list[str] | None = None,
    limitations: list[str] | None = None,
) -> EvidenceItem:
    """Normalize a Python-calculated metric with full CalculationMeta and non-reusable input propagation."""
    input_ids = [it.evidence_id for it in input_items]
    non_reusable = [it.evidence_id for it in input_items if not it.identity_reusable]
    all_warnings = list(warnings or [])
    calc_ts, calc_err = _iso_utc(retrieval_timestamp)
    if calc_err:
        all_warnings.append(calc_err)
    calc_ts = calc_ts or _now_utc_iso()

    ev_id, reusable, id_diags = build_evidence_id(
        category,
        subject,
        metric,
        "tradientx_python",
        timeframe,
        observation_timestamp=observation_timestamp,
        snapshot_id=snapshot_id,
    )
    all_warnings.extend(id_diags)
    if non_reusable:
        reusable = False
        all_warnings.append(
            f"identity_non_reusable: calculation '{formula_id}' depends on non-reusable inputs ({len(non_reusable)})."
        )

    if value is None:
        tier = "unknown"
        ver_status: VerificationStatus = "unverified"
        calc_meta = None
    else:
        tier = "deterministic_calc"
        ver_status = "derived"
        calc_meta = CalculationMeta(
            formula_id=formula_id,
            formula_version=formula_version,
            input_evidence_ids=input_ids,
            calculated_at=calc_ts,
            non_reusable_inputs=non_reusable,
            cache_eligible=not bool(non_reusable),
        )

    return EvidenceItem(
        evidence_id=ev_id,
        category=category,
        subject=subject,
        metric=metric,
        tier=tier,
        verification_status=ver_status,
        value=value,
        unit=unit,
        currency=currency,
        price_basis=price_basis,
        source="tradientx_python",
        observation_timestamp=_iso_utc(observation_timestamp)[0],
        retrieval_timestamp=calc_ts,
        timeframe=timeframe,
        context=context,
        calculation=calc_meta,
        provenance=[
            ProvenanceRef(
                source_id=formula_id,
                source_type="internal_policy",
                title=f"Deterministic calculation {formula_id}",
                version=formula_version,
            )
        ],
        related_evidence_ids=input_ids,
        identity_reusable=reusable,
        warnings=all_warnings,
        limitations=list(limitations or []),
    )
