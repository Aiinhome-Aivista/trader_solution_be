"""Declarative, asset-class-scoped tolerance registry (Stage 2B.2)."""
from app.intelligence.contracts.common import ProvenanceRef, SupportedAssetClass
from app.intelligence.contracts.validation import ToleranceRule

_PROV = ProvenanceRef(
    source_id="tx_stage_2b2_tolerances",
    source_type="internal_policy",
    title="TradientX Provisional Tolerance Registry (pending manual calibration)",
    version="0.1.0",
)

TOLERANCE_REGISTRY: tuple[ToleranceRule, ...] = (
    ToleranceRule(
        rule_id="tol.equities.return.daily_change_pct",
        category="return",
        metric="daily_change_pct",
        asset_class="equities",
        max_abs_diff=0.05,
        max_rel_diff=None,
        max_timestamp_skew_s=300,
        price_basis_required=True,
        rationale="Accommodates 2-decimal provider rounding on daily equity percentage returns.",
        provenance=_PROV,
        status="provisional",
    ),
    ToleranceRule(
        rule_id="tol.etfs_indices.return.daily_change_pct",
        category="return",
        metric="daily_change_pct",
        asset_class="etfs_indices",
        max_abs_diff=0.05,
        max_rel_diff=None,
        max_timestamp_skew_s=300,
        price_basis_required=True,
        rationale="Accommodates 2-decimal provider rounding on daily index/ETF percentage returns.",
        provenance=_PROV,
        status="provisional",
    ),
    ToleranceRule(
        rule_id="tol.equities.sector.absolute_return_pct",
        category="sector",
        metric="absolute_return_pct",
        asset_class="equities",
        max_abs_diff=0.10,
        max_rel_diff=None,
        max_timestamp_skew_s=300,
        price_basis_required=False,
        rationale="Accommodates equal-weighted constituent aggregation rounding across providers.",
        provenance=_PROV,
        status="provisional",
    ),
    ToleranceRule(
        rule_id="tol.etfs_indices.sector.absolute_return_pct",
        category="sector",
        metric="absolute_return_pct",
        asset_class="etfs_indices",
        max_abs_diff=0.10,
        max_rel_diff=None,
        max_timestamp_skew_s=300,
        price_basis_required=False,
        rationale="Accommodates sector-level aggregation rounding in index constituent snapshots.",
        provenance=_PROV,
        status="provisional",
    ),
    ToleranceRule(
        rule_id="tol.equities.quote.price",
        category="quote",
        metric="price",
        asset_class="equities",
        max_abs_diff=None,
        max_rel_diff=0.002,
        max_timestamp_skew_s=120,
        price_basis_required=True,
        rationale="Allows 0.2% minor tick variance across delayed equity quote feeds within 120s.",
        provenance=_PROV,
        status="provisional",
    ),
    ToleranceRule(
        rule_id="tol.crypto.quote.price",
        category="quote",
        metric="price",
        asset_class="crypto",
        max_abs_diff=None,
        max_rel_diff=0.01,
        max_timestamp_skew_s=60,
        price_basis_required=False,
        rationale="Reflects 24/7 venue dispersion across spot crypto exchanges within 60s.",
        provenance=_PROV,
        status="provisional",
    ),
    ToleranceRule(
        rule_id="tol.forex.quote.price",
        category="quote",
        metric="price",
        asset_class="forex",
        max_abs_diff=None,
        max_rel_diff=0.001,
        max_timestamp_skew_s=60,
        price_basis_required=False,
        rationale="Allows 0.1% OTC mid-quote variance across forex feeds within 60s.",
        provenance=_PROV,
        status="provisional",
    ),
    ToleranceRule(
        rule_id="tol.options.options_metric.implied_volatility",
        category="options_metric",
        metric="implied_volatility",
        asset_class="options",
        max_abs_diff=0.5,
        max_rel_diff=None,
        max_timestamp_skew_s=300,
        price_basis_required=False,
        rationale="Allows 0.5 IV-point model-inversion variance across option-chain providers.",
        provenance=_PROV,
        status="provisional",
    ),
)

_INDEX: dict[tuple[str, str, SupportedAssetClass], ToleranceRule] = {
    (r.category.lower(), r.metric.lower(), r.asset_class): r for r in TOLERANCE_REGISTRY
}


def get_tolerance(
    category: str,
    metric: str,
    asset_class: SupportedAssetClass | None,
) -> ToleranceRule | None:
    """Return configured ToleranceRule for (category, metric, asset_class), or None if unconfigured."""
    if asset_class is None:
        return None
    return _INDEX.get((category.lower(), metric.lower(), asset_class))
