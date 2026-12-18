"""Relevance-aware deterministic example selector for the Prompt Composer (Phase 2D.1b)."""

from __future__ import annotations

from pydantic import Field

from app.intelligence.composer.contracts import (
    PromptComposeRequest,
    PromptCompositionDiagnostic,
)
from app.intelligence.contracts.common import IntelligenceModel
from app.intelligence.contracts.context import ContextSpec
from app.intelligence.contracts.evidence import EvidenceBundle
from app.intelligence.examples.registry.loader import (
    load_example_registry,
    query_examples,
)
from app.intelligence.examples.registry.models import (
    ExampleQuery,
    LoadedExampleRecord,
    RegistryFatalError,
)
from app.intelligence.examples.schema import ExampleScenarioType


class SelectedExample(IntelligenceModel):
    """Production-eligible example paired with deterministic relevance metadata."""

    record: LoadedExampleRecord = Field(description="Approved, enabled, integrity-verified example record.")
    relevance_rank: int = Field(ge=1, description="1-based deterministic relevance rank.")
    sort_key: str = Field(min_length=1, description="Deterministic sort key for budget allocation.")
    matched_dimensions: list[str] = Field(
        default_factory=list,
        description="Applicability dimensions that matched the composition request.",
    )


class ExampleSelectionResult(IntelligenceModel):
    """Deterministic output of production-mode example selection."""

    selected: list[SelectedExample] = Field(default_factory=list)
    candidate_count: int = Field(default=0, ge=0)
    manifest_version: str | None = Field(default=None)
    diagnostics: list[PromptCompositionDiagnostic] = Field(default_factory=list)


def _infer_target_scenario_type(evidence_bundle: EvidenceBundle | None) -> ExampleScenarioType:
    """Infer primary analytical scenario type from Stage 2B.2 evidence signals."""
    if evidence_bundle is None:
        return ExampleScenarioType.STANDARD
    if evidence_bundle.conflicting_ids:
        return ExampleScenarioType.CONTRADICTORY_DATA
    if evidence_bundle.unknown_ids or evidence_bundle.absent_expected_ids:
        return ExampleScenarioType.MISSING_DATA
    if evidence_bundle.stale_ids:
        return ExampleScenarioType.STALE_DATA
    return ExampleScenarioType.STANDARD


def _context_instruments(context: ContextSpec | None) -> set[str]:
    if context is None:
        return set()
    instruments: set[str] = set()
    for val in (context.symbol, context.index_symbol, context.index_canonical_id):
        if val and val.strip():
            instruments.add(val.strip().upper())
    return instruments


def _build_default_query(request: PromptComposeRequest) -> ExampleQuery:
    """Build a production-safe ExampleQuery from capability and resolved context."""
    markets: list[str] | None = None
    asset_classes: list[str] | None = None

    if request.context is not None:
        if request.context.market is not None and request.context.market_status != "unresolved":
            markets = [request.context.market, "GLOBAL"]
        if request.context.asset_class is not None and request.context.asset_class_status != "unresolved":
            asset_classes = [request.context.asset_class]

    return ExampleQuery(
        capabilities=[request.capability],
        markets=markets,  # type: ignore[arg-type]
        asset_classes=asset_classes,  # type: ignore[arg-type]
    )


def _score_record(
    record: LoadedExampleRecord,
    *,
    capability: str,
    context: ContextSpec | None,
    target_scenario_type: ExampleScenarioType,
) -> tuple[tuple[int, int, int, int, int, str, str], list[str]]:
    """Compute deterministic ascending sort key across the 6 ordered relevance dimensions.

    Lower tuple values represent higher relevance:
    1. Capability compatibility
    2. Market compatibility (exact market > GLOBAL)
    3. Asset-class compatibility
    4. Instrument compatibility (exact instrument > general)
    5. Scenario-type compatibility
    6. Stable deterministic tie-breaking (category, example_id)
    """
    ex = record.example
    app = ex.applicability
    matched: list[str] = []

    # 1. Capability compatibility
    cap_match = 0 if capability in app.capabilities else 1
    if cap_match == 0:
        matched.append(f"capability:{capability}")

    # 2. Market compatibility
    ctx_market = context.market if context is not None and context.market_status != "unresolved" else None
    if ctx_market is not None and ctx_market in app.markets:
        market_rank = 0
        matched.append(f"market:{ctx_market}")
    elif "GLOBAL" in app.markets:
        market_rank = 1
        matched.append("market:GLOBAL")
    else:
        market_rank = 2

    # 3. Asset-class compatibility
    ctx_ac = (
        context.asset_class
        if context is not None and context.asset_class_status != "unresolved"
        else None
    )
    if ctx_ac is not None and ctx_ac in app.asset_classes:
        ac_rank = 0
        matched.append(f"asset_class:{ctx_ac}")
    else:
        ac_rank = 1

    # 4. Instrument compatibility
    ctx_instruments = _context_instruments(context)
    ex_instruments = {inst.strip().upper() for inst in app.instruments if inst.strip()}
    if ctx_instruments and (ctx_instruments & ex_instruments):
        inst_rank = 0
        overlap = sorted(ctx_instruments & ex_instruments)
        matched.append(f"instrument:{','.join(overlap)}")
    elif not ex_instruments:
        inst_rank = 1
    else:
        inst_rank = 2

    # 5. Scenario-type compatibility
    if app.scenario_type == target_scenario_type:
        scen_rank = 0
        matched.append(f"scenario_type:{target_scenario_type.value}")
    elif app.scenario_type == ExampleScenarioType.STANDARD:
        scen_rank = 1
    else:
        scen_rank = 2

    # 6. Stable deterministic tie-breaker
    score = (
        cap_match,
        market_rank,
        ac_rank,
        inst_rank,
        scen_rank,
        ex.category.value,
        record.example_id,
    )
    return score, matched


def select_relevant_examples(request: PromptComposeRequest) -> ExampleSelectionResult:
    """Select and deterministically rank production-approved examples for a prompt request.

    Enforces ``access_mode="production"`` via the Phase 2C registry loader so only
    enabled, valid, and approved examples are ever considered.
    """
    diagnostics: list[PromptCompositionDiagnostic] = []

    if not request.include_examples:
        diagnostics.append(
            PromptCompositionDiagnostic(
                code="examples_disabled_by_request",
                severity="info",
                message="Example selection skipped because include_examples=False.",
            )
        )
        return ExampleSelectionResult(diagnostics=diagnostics)

    if request.budget.max_examples == 0 or request.budget.examples_budget == 0:
        diagnostics.append(
            PromptCompositionDiagnostic(
                code="examples_budget_zero",
                severity="info",
                message="Example selection skipped because max_examples=0 or examples_budget=0.",
                details={
                    "max_examples": request.budget.max_examples,
                    "examples_budget": request.budget.examples_budget,
                },
            )
        )
        return ExampleSelectionResult(diagnostics=diagnostics)

    try:
        registry_result = load_example_registry(access_mode="production")
    except RegistryFatalError as exc:
        diagnostics.append(
            PromptCompositionDiagnostic(
                code="example_registry_unavailable",
                severity="warning",
                message=f"Example registry unavailable: {exc}",
            )
        )
        return ExampleSelectionResult(diagnostics=diagnostics)

    manifest_version = registry_result.manifest_version
    if not registry_result.valid_entries:
        diagnostics.append(
            PromptCompositionDiagnostic(
                code="empty_production_example_registry",
                severity="info",
                message="No enabled, approved examples exist in the production registry.",
                details={"manifest_version": manifest_version},
            )
        )
        return ExampleSelectionResult(
            manifest_version=manifest_version,
            diagnostics=diagnostics,
        )

    effective_query = request.example_query or _build_default_query(request)
    try:
        matched_records = query_examples(effective_query, access_mode="production")
    except ValueError as exc:
        diagnostics.append(
            PromptCompositionDiagnostic(
                code="invalid_production_example_query",
                severity="error",
                message=f"Example query rejected in production mode: {exc}",
            )
        )
        return ExampleSelectionResult(
            manifest_version=manifest_version,
            diagnostics=diagnostics,
        )

    target_scenario_type = _infer_target_scenario_type(request.evidence_bundle)
    scored: list[tuple[tuple[int, int, int, int, int, str, str], LoadedExampleRecord, list[str]]] = []
    for record in matched_records:
        score, matched_dims = _score_record(
            record,
            capability=request.capability,
            context=request.context,
            target_scenario_type=target_scenario_type,
        )
        scored.append((score, record, matched_dims))

    scored.sort(key=lambda item: item[0])

    selected: list[SelectedExample] = []
    for idx, (_score, record, matched_dims) in enumerate(scored, start=1):
        sort_key = f"{idx:04d}:{record.example.category.value}:{record.example_id}"
        selected.append(
            SelectedExample(
                record=record,
                relevance_rank=idx,
                sort_key=sort_key,
                matched_dimensions=matched_dims,
            )
        )

    return ExampleSelectionResult(
        selected=selected,
        candidate_count=len(selected),
        manifest_version=manifest_version,
        diagnostics=diagnostics,
    )
