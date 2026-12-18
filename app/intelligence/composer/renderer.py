"""Deterministic prompt component renderer and budget-audit bridge (Phase 2D.1b)."""

from __future__ import annotations

import json
from collections.abc import Collection
from typing import Any

from pydantic import Field

from app.intelligence.composer.budget import (
    BudgetAllocationResult,
    BudgetCandidate,
    allocate_prompt_budget,
    estimate_tokens,
)
from app.intelligence.composer.contracts import (
    PromptComponentAudit,
    PromptComposeRequest,
    PromptCompositionDiagnostic,
    PromptTokenBudget,
)
from app.intelligence.composer.selector import (
    ExampleSelectionResult,
    SelectedExample,
    select_relevant_examples,
)
from app.intelligence.contracts.common import IntelligenceModel
from app.intelligence.contracts.context import ContextSpec
from app.intelligence.contracts.evidence import EvidenceBundle
from app.intelligence.contracts.validation import ValidationReport
from app.intelligence.knowledge.loader import KnowledgeBundle, get_knowledge_loader
from app.llm.prompts import PREAMBLE

REASONING_FRAMEWORK_VERSION = "2B.2"


class RenderedPromptComponents(IntelligenceModel):
    """Rendered prompt candidates and pre-allocation audit metadata."""

    candidates: list[BudgetCandidate] = Field(default_factory=list)
    pre_omitted_knowledge_ids: list[str] = Field(default_factory=list)
    knowledge_versions: dict[str, str] = Field(default_factory=dict)
    knowledge_version_hash: str | None = None
    applied_reasoning_rule_ids: list[str] = Field(default_factory=list)
    reasoning_framework_version: str | None = None
    example_versions: dict[str, str] = Field(default_factory=dict)
    example_manifest_version: str | None = None
    diagnostics: list[PromptCompositionDiagnostic] = Field(default_factory=list)


class AllocatedPromptComponents(IntelligenceModel):
    """Budget-allocated components paired with full traceability audit."""

    allocation: BudgetAllocationResult
    audit: PromptComponentAudit
    diagnostics: list[PromptCompositionDiagnostic] = Field(default_factory=list)


def render_shared_instructions(request: PromptComposeRequest) -> list[BudgetCandidate]:
    """Render Tier 0 mandatory shared preamble, task prompt, and JSON schema hint."""
    return [
        BudgetCandidate(
            component_id="shared:preamble",
            component_type="preamble",
            rendered_text=PREAMBLE,
            estimated_tokens=estimate_tokens(PREAMBLE),
            mandatory=True,
            priority=0,
            sort_key="000:preamble",
        ),
        BudgetCandidate(
            component_id=f"task:{request.capability}",
            component_type="task_prompt",
            rendered_text=f"TASK RULES:\n{request.task_prompt.strip()}",
            estimated_tokens=estimate_tokens(f"TASK RULES:\n{request.task_prompt.strip()}"),
            mandatory=True,
            priority=0,
            sort_key="001:task_prompt",
        ),
        BudgetCandidate(
            component_id=f"schema:{request.capability}",
            component_type="schema_hint",
            rendered_text=f"JSON SHAPE:\n{request.schema_hint.strip()}",
            estimated_tokens=estimate_tokens(f"JSON SHAPE:\n{request.schema_hint.strip()}"),
            mandatory=True,
            priority=0,
            sort_key="002:schema_hint",
        ),
    ]


def _resolve_required_knowledge_ids(
    bundle: KnowledgeBundle,
    required_ids: Collection[str] | None,
) -> tuple[set[str], bool]:
    if required_ids is not None:
        return set(required_ids), True
    loader = get_knowledge_loader()
    binding = loader.registry.capabilities.get(bundle.capability) if loader.registry else None
    if binding is not None:
        return set(binding.required_ids), True
    return set(), False


def _format_provenance_refs(prov_items: list[dict]) -> str:
    parts: list[str] = []
    for item in prov_items:
        source_id = item.get("source_id") or "unknown_source"
        ref = item.get("reference") or item.get("title") or ""
        parts.append(f"{source_id} ({ref})" if ref else str(source_id))
    return "; ".join(parts)


def render_knowledge_components(
    bundle: KnowledgeBundle,
    *,
    required_ids: Collection[str] | None = None,
) -> tuple[list[BudgetCandidate], list[PromptCompositionDiagnostic]]:
    """Render Phase 2A KnowledgeBundle sections into Tier 1/Tier 2 BudgetCandidates."""
    candidates: list[BudgetCandidate] = []
    diagnostics: list[PromptCompositionDiagnostic] = []

    req_set, has_binding = _resolve_required_knowledge_ids(bundle, required_ids)
    if not has_binding and bundle.sections:
        unresolved_ids = [
            str(section.get("knowledge_id") or f"unknown_knowledge_{idx}")
            for idx, section in enumerate(bundle.sections)
            if any(str(line).strip() for line in section.get("lines", []))
        ]
        if unresolved_ids:
            diagnostics.append(
                PromptCompositionDiagnostic(
                    code="knowledge_requirement_classification_unresolved",
                    severity="warning",
                    message=(
                        f"No registry capability binding found for '{bundle.capability}'; "
                        "requirement status cannot be established, so preselected knowledge sections "
                        "are preserved using the safe optional_knowledge (Tier 2) fallback."
                    ),
                    details={
                        "capability": bundle.capability,
                        "unresolved_knowledge_ids": unresolved_ids,
                        "fallback_component_type": "optional_knowledge",
                    },
                )
            )

    for idx, section in enumerate(bundle.sections):
        kid = str(section.get("knowledge_id") or f"unknown_knowledge_{idx}")
        version = str(section.get("version") or bundle.versions.get(kid) or "unknown")
        category = str(section.get("category") or "unknown")
        lines = [str(line) for line in section.get("lines", []) if str(line).strip()]
        if not lines:
            continue

        prov_items = bundle.provenance.get(kid, [])
        header = f"[KNOWLEDGE id={kid} version={version} category={category}]"
        if prov_items:
            header += f"\nProvenance: {_format_provenance_refs(prov_items)}"
        rendered_text = header + "\n" + "\n".join(lines)

        # Only classify as required_knowledge when explicitly supplied or established by
        # the Phase 2A registry capability binding; never infer mandatory on missing binding.
        is_required = (kid in req_set) if has_binding else False
        component_type = "required_knowledge" if is_required else "optional_knowledge"
        priority = 1 if is_required else 2

        candidates.append(
            BudgetCandidate(
                component_id=f"knowledge:{kid}",
                component_type=component_type,
                rendered_text=rendered_text,
                estimated_tokens=estimate_tokens(rendered_text),
                mandatory=is_required,
                priority=priority,
                sort_key=f"{idx:04d}:{kid}",
            )
        )

    if bundle.stale_ids:
        diagnostics.append(
            PromptCompositionDiagnostic(
                code="knowledge_stale_documents",
                severity="warning",
                message=f"Stale knowledge documents referenced: {', '.join(bundle.stale_ids)}.",
                details={"stale_ids": list(bundle.stale_ids)},
            )
        )
    if bundle.unverified_ids:
        diagnostics.append(
            PromptCompositionDiagnostic(
                code="knowledge_unverified_documents",
                severity="warning",
                message=f"Unverified knowledge items referenced: {', '.join(bundle.unverified_ids)}.",
                details={"unverified_ids": list(bundle.unverified_ids)},
            )
        )
    for msg in bundle.diagnostics:
        diagnostics.append(
            PromptCompositionDiagnostic(
                code="knowledge_bundle_diagnostic",
                severity="info",
                message=msg,
            )
        )

    return candidates, diagnostics


def _render_context_lines(context: ContextSpec) -> list[str]:
    lines = [
        f"- resolution_status: {context.resolution_status}",
        f"- market: {context.market or 'unresolved'} (requested={context.requested_market or 'none'}, status={context.market_status})",
        f"- asset_class: {context.asset_class or 'unresolved'} (status={context.asset_class_status})",
    ]
    if context.index_symbol or context.index_canonical_id:
        lines.append(
            f"- index: {context.index_symbol or 'none'} "
            f"(canonical_id={context.index_canonical_id or 'none'}, "
            f"verification={context.index_verification_status or 'unknown'})"
        )
    lines.append(
        f"- primary_benchmark: {context.primary_benchmark or 'unresolved'} "
        f"(source={context.benchmark_source}, status={context.benchmark_status})"
    )
    if context.peer_benchmarks:
        lines.append(f"- peer_benchmarks: {', '.join(context.peer_benchmarks)}")
    if context.contextual_benchmarks:
        lines.append(f"- contextual_benchmarks: {', '.join(context.contextual_benchmarks)}")
    if context.unresolved_fields:
        lines.append(f"- unresolved_fields: {', '.join(context.unresolved_fields)}")
    for warning in context.resolution_warnings:
        lines.append(f"- context_warning: {warning}")
    return lines


def _format_evidence_value(value: Any) -> str:
    """Deterministically format an EvidenceItem value without rounding or type coercion."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def _render_evidence_lines(bundle: EvidenceBundle) -> tuple[list[str], list[str]]:
    applied_rules = ["provider_observation_epistemic_boundary", "evidence_completeness_summary"]
    lines = [
        "EPISTEMIC RULES: Treat provider_observation as provider-reported (not verified_fact). "
        "Treat hypothesis and interpretation as non-factual. Cite evidence_id values exactly. "
        "Only items in accepted_ids (eligible=True) are unrestricted for interpretation; "
        "eligible=False items may provide contextual information but are restricted evidence, "
        "must not be represented as verified facts or unrestricted factual support, and any "
        "conclusion relying on them must disclose the relevant limitation.",
        f"- completeness: status={bundle.completeness.status}, "
        f"present={bundle.completeness.present_count}/{bundle.completeness.expected_count}, "
        f"unknown={bundle.completeness.unknown_count}",
        f"- accepted_ids ({len(bundle.accepted_ids)}): {', '.join(bundle.accepted_ids) or 'none'}",
    ]
    if bundle.stale_ids:
        lines.append(f"- stale_ids: {', '.join(bundle.stale_ids)}")
    if bundle.stale_but_usable_ids:
        lines.append(f"- stale_but_usable_ids: {', '.join(bundle.stale_but_usable_ids)}")
    if bundle.unverified_ids:
        lines.append(f"- unverified_ids: {', '.join(bundle.unverified_ids)}")
    if bundle.conflicting_ids:
        applied_rules.append("evidence_conflict_disclosure")
        lines.append(f"- conflicting_ids: {', '.join(bundle.conflicting_ids)}")
    if bundle.unknown_ids:
        lines.append(f"- unknown_ids: {', '.join(bundle.unknown_ids)}")
    if bundle.absent_expected_ids:
        lines.append(f"- absent_expected_ids: {', '.join(bundle.absent_expected_ids)}")

    groups: dict[tuple[Any, ...], list[str]] = {}
    for eid in sorted(bundle.items.keys()):
        item = bundle.items[eid]
        assess = bundle.assessments.get(eid)
        prov_key = tuple(p.source_id for p in item.provenance) if item.provenance else ("none",)
        if assess is not None:
            reasons_key = (
                tuple(assess.ineligibility_reasons)
                if not assess.eligible_for_interpretation and assess.ineligibility_reasons
                else ()
            )
            assess_key: tuple[Any, ...] = (
                assess.freshness_status,
                assess.conflict_status,
                assess.eligible_for_interpretation,
                reasons_key,
            )
        else:
            assess_key = ("none",)
        gkey = (
            item.subject,
            item.tier,
            item.verification_status,
            item.source or "unknown",
            prov_key,
            assess_key,
        )
        groups.setdefault(gkey, []).append(eid)

    for gkey, eids in groups.items():
        subject, tier, verification, source, prov_key, assess_key = gkey
        prov_str = ", ".join(prov_key)
        if assess_key == ("none",):
            assess_str = "assessment=none"
        else:
            freshness, conflict, eligible, reasons_key = assess_key
            assess_str = f"freshness={freshness}, conflict={conflict}, eligible={eligible}"
            if reasons_key:
                assess_str += f", reasons=[{','.join(reasons_key)}]"

        if len(eids) == 1:
            eid = eids[0]
            item = bundle.items[eid]
            val_str = _format_evidence_value(item.value)
            obs_ts = item.observation_timestamp or "unknown"
            ret_ts = item.retrieval_timestamp or "unknown"
            detail = (
                f"category={item.category}, metric={item.metric}, value={val_str}, "
                f"tf={item.timeframe or 'none'}, ccy={item.currency or 'none'}, unit={item.unit or 'none'}, "
                f"obs_ts={obs_ts}, ret_ts={ret_ts}"
            )
            if item.calculation is not None:
                c = item.calculation
                detail += f", calc={c.formula_id}@{c.formula_version}, inputs=[{','.join(c.input_evidence_ids)}]"
            lines.append(
                f"- evidence[{eid}]: subject={subject}, {detail}, "
                f"tier={tier}, verification={verification}, "
                f"source={source}, provenance=[{prov_str}], {assess_str}"
            )
        else:
            lines.append(
                f"- evidence_group[subject={subject}, tier={tier}, verification={verification}, "
                f"source={source}, provenance=[{prov_str}], {assess_str}] (count={len(eids)}):"
            )
            for eid in eids:
                item = bundle.items[eid]
                val_str = _format_evidence_value(item.value)
                obs_ts = item.observation_timestamp or "unknown"
                ret_ts = item.retrieval_timestamp or "unknown"
                entry = (
                    f"  * {eid} | {item.category}.{item.metric} | value={val_str} | "
                    f"tf={item.timeframe or 'none'} | ccy={item.currency or 'none'} | unit={item.unit or 'none'} | "
                    f"obs_ts={obs_ts} | ret_ts={ret_ts}"
                )
                if item.calculation is not None:
                    c = item.calculation
                    entry += f" | calc={c.formula_id}@{c.formula_version} inputs=[{','.join(c.input_evidence_ids)}]"
                lines.append(entry)

    for disc in bundle.disclosures:
        lines.append(f"- disclosure: {disc}")
    diag_counts: dict[str, int] = {}
    for diag in bundle.diagnostics:
        diag_counts[diag] = diag_counts.get(diag, 0) + 1
    for diag, count in diag_counts.items():
        if count > 1:
            lines.append(f"- evidence_diagnostic (x{count}): {diag}")
        else:
            lines.append(f"- evidence_diagnostic: {diag}")

    return lines, applied_rules


def _render_validation_report_lines(report: ValidationReport) -> tuple[list[str], list[str]]:
    applied_rules: list[str] = ["contradiction_findings_summary"]
    penalties = report.confidence_penalties
    roots = sorted(penalties.unique_conflict_roots)
    unresolved_deps = sorted(penalties.unresolved_dependency_ids)
    lines = [
        f"- validation_status: {report.status}",
        f"- prohibits_high_confidence: {penalties.prohibits_high_confidence}",
        f"- unique_conflict_roots ({len(roots)}): {', '.join(roots) or 'none'}",
    ]
    if unresolved_deps:
        lines.append(f"- unresolved_dependency_ids: {', '.join(unresolved_deps)}")
    for reason in penalties.reasons:
        lines.append(f"- confidence_penalty_reason: {reason}")
    for record in report.contradictions:
        lines.append(
            f"- contradiction[{record.contradiction_id}]: classification={record.classification}, "
            f"rule={record.rule_code}, severity={record.severity}, "
            f"evidence={','.join(record.affected_evidence_ids)}, explanation={record.explanation}"
        )
    for div in report.divergences:
        lines.append(
            f"- divergence[{div.contradiction_id}]: rule={div.rule_code}, "
            f"evidence={','.join(div.affected_evidence_ids)}, explanation={div.explanation}"
        )
    for warning in report.warnings:
        lines.append(f"- validation_warning: {warning}")
    for diag in report.diagnostics:
        lines.append(f"- validation_diagnostic: {diag}")
    return lines, applied_rules


def render_reasoning_context(
    context: ContextSpec | None,
    evidence_bundle: EvidenceBundle | None,
    validation_report: ValidationReport | None = None,
) -> tuple[list[BudgetCandidate], list[str], list[PromptCompositionDiagnostic]]:
    """Render Phase 2B context, evidence quality, and contradiction findings as Tier 1 reasoning."""
    if context is None and evidence_bundle is None and validation_report is None:
        return [], [], []

    blocks: list[str] = []
    applied_rules: list[str] = []
    diagnostics: list[PromptCompositionDiagnostic] = []

    if context is not None:
        applied_rules.append("context_resolution")
        blocks.append("MARKET & ASSET CONTEXT:\n" + "\n".join(_render_context_lines(context)))
        for warning in context.resolution_warnings:
            diagnostics.append(
                PromptCompositionDiagnostic(
                    code="context_resolution_warning",
                    severity="warning",
                    message=warning,
                )
            )

    if evidence_bundle is not None:
        ev_lines, ev_rules = _render_evidence_lines(evidence_bundle)
        applied_rules.extend(ev_rules)
        blocks.append("EVIDENCE QUALITY & TRACEABILITY:\n" + "\n".join(ev_lines))
        if evidence_bundle.conflicting_ids:
            diagnostics.append(
                PromptCompositionDiagnostic(
                    code="evidence_conflicts_present",
                    severity="warning",
                    message=f"Conflicting evidence IDs present: {', '.join(evidence_bundle.conflicting_ids)}.",
                    details={"conflicting_ids": list(evidence_bundle.conflicting_ids)},
                )
            )

    if validation_report is not None:
        vr_lines, vr_rules = _render_validation_report_lines(validation_report)
        applied_rules.extend(vr_rules)
        blocks.append("CONTRADICTION & PENALTY FINDINGS:\n" + "\n".join(vr_lines))

    rendered_text = "[REASONING CONTEXT]\n" + "\n\n".join(blocks)
    candidate = BudgetCandidate(
        component_id="reasoning:phase2b_context",
        component_type="mandatory_reasoning",
        rendered_text=rendered_text,
        estimated_tokens=estimate_tokens(rendered_text),
        mandatory=True,
        priority=1,
        sort_key="000:reasoning",
    )
    return [candidate], list(dict.fromkeys(applied_rules)), diagnostics


def render_example_component(selected: SelectedExample) -> BudgetCandidate:
    """Render a production-approved Stage 2C example as an instructional Tier 3 candidate."""
    rec = selected.record
    ex = rec.example
    gov = ex.governance
    prov = ex.provenance

    lines = [
        f"[INSTRUCTIONAL EXAMPLE — NOT LIVE MARKET EVIDENCE | rank={selected.relevance_rank}]",
        (
            f"id={ex.example_id} | content_version={gov.content_version} | "
            f"schema_version={gov.schema_version} | sha256={rec.sha256[:12]}"
        ),
        (
            f"category={ex.category.value} | polarity={ex.polarity.value} | "
            f"origin={prov.scenario_origin.value} | verification={prov.verification_status.value}"
        ),
        f"Title: {ex.title}",
        f"Scenario: {ex.scenario.summary}",
        "Example Observations (instructional only — never cite as live market data):",
    ]
    for obs in ex.scenario.observations:
        val_str = "MISSING(None)" if obs.value is None else f"{obs.value}{obs.unit or ''}"
        lines.append(
            f"  - [{obs.obs_id}] {obs.subject}.{obs.metric}={val_str} "
            f"(tf={obs.timeframe}, tier={obs.tier}, synthetic={obs.is_synthetic})"
        )

    if ex.expected_reasoning is not None:
        lines.append(f"Expected Expert Summary: {ex.expected_reasoning.summary}")
        for step in ex.expected_reasoning.reasoning_steps:
            refs = ",".join(step.observation_refs) if step.observation_refs else "none"
            lines.append(
                f"  Step {step.step_order} [{step.conclusion_tier}/{step.causality_kind}] "
                f"(refs={refs}): {step.statement}"
            )
        if ex.expected_reasoning.disclosures:
            lines.append("Required Disclosures: " + "; ".join(ex.expected_reasoning.disclosures))

    if ex.negative_analysis is not None:
        lines.append(f"Flawed Output to Avoid: {ex.negative_analysis.flawed_output}")
        lines.append(f"Why Incorrect: {ex.negative_analysis.why_incorrect}")
        if ex.negative_analysis.corrected_guidance:
            lines.append(f"Corrected Guidance: {ex.negative_analysis.corrected_guidance}")

    rendered_text = "\n".join(lines)
    return BudgetCandidate(
        component_id=f"example:{ex.example_id}",
        component_type="example",
        rendered_text=rendered_text,
        estimated_tokens=estimate_tokens(rendered_text),
        mandatory=False,
        priority=3,
        sort_key=selected.sort_key,
    )


def render_prompt_components(
    request: PromptComposeRequest,
    *,
    validation_report: ValidationReport | None = None,
    required_knowledge_ids: Collection[str] | None = None,
    example_selection: ExampleSelectionResult | None = None,
) -> RenderedPromptComponents:
    """Render all Phase 2A/2B/2C and shared prompt inputs into BudgetCandidates."""
    candidates: list[BudgetCandidate] = []
    diagnostics: list[PromptCompositionDiagnostic] = []

    candidates.extend(render_shared_instructions(request))

    pre_omitted_knowledge_ids: list[str] = []
    knowledge_versions: dict[str, str] = {}
    knowledge_version_hash: str | None = None
    if request.knowledge_bundle is not None:
        k_cands, k_diags = render_knowledge_components(
            request.knowledge_bundle,
            required_ids=required_knowledge_ids,
        )
        candidates.extend(k_cands)
        diagnostics.extend(k_diags)
        pre_omitted_knowledge_ids = list(request.knowledge_bundle.omitted_ids)
        knowledge_versions = dict(request.knowledge_bundle.versions)
        knowledge_version_hash = request.knowledge_bundle.version_hash

    r_cands, applied_rules, r_diags = render_reasoning_context(
        request.context,
        request.evidence_bundle,
        validation_report=validation_report,
    )
    candidates.extend(r_cands)
    diagnostics.extend(r_diags)

    selection = example_selection if example_selection is not None else select_relevant_examples(request)
    diagnostics.extend(selection.diagnostics)

    example_versions: dict[str, str] = {}
    for sel in selection.selected:
        candidates.append(render_example_component(sel))
        example_versions[sel.record.example_id] = sel.record.example.governance.content_version

    return RenderedPromptComponents(
        candidates=candidates,
        pre_omitted_knowledge_ids=pre_omitted_knowledge_ids,
        knowledge_versions=knowledge_versions,
        knowledge_version_hash=knowledge_version_hash,
        applied_reasoning_rule_ids=applied_rules,
        reasoning_framework_version=REASONING_FRAMEWORK_VERSION if r_cands else None,
        example_versions=example_versions,
        example_manifest_version=selection.manifest_version,
        diagnostics=diagnostics,
    )


def allocate_rendered_components(
    rendered: RenderedPromptComponents,
    budget: PromptTokenBudget,
) -> AllocatedPromptComponents:
    """Run the Phase 2D.1a budget allocator on rendered components and populate PromptComponentAudit."""
    allocation = allocate_prompt_budget(rendered.candidates, budget)

    included_knowledge_ids: list[str] = []
    omitted_knowledge_ids: list[str] = list(rendered.pre_omitted_knowledge_ids)
    included_example_ids: list[str] = []
    omitted_example_ids: list[str] = []
    component_token_estimates: dict[str, int] = {}

    for comp in allocation.included:
        component_token_estimates[comp.component_id] = comp.estimated_tokens
        if comp.component_type in ("required_knowledge", "optional_knowledge"):
            included_knowledge_ids.append(comp.component_id.removeprefix("knowledge:"))
        elif comp.component_type == "example":
            included_example_ids.append(comp.component_id.removeprefix("example:"))

    for comp in allocation.omitted:
        component_token_estimates[comp.component_id] = comp.estimated_tokens
        if comp.component_type in ("required_knowledge", "optional_knowledge"):
            kid = comp.component_id.removeprefix("knowledge:")
            if kid not in omitted_knowledge_ids:
                omitted_knowledge_ids.append(kid)
        elif comp.component_type == "example":
            omitted_example_ids.append(comp.component_id.removeprefix("example:"))

    audit = PromptComponentAudit(
        included_knowledge_ids=included_knowledge_ids,
        omitted_knowledge_ids=omitted_knowledge_ids,
        knowledge_versions=dict(rendered.knowledge_versions),
        knowledge_version_hash=rendered.knowledge_version_hash,
        applied_reasoning_rule_ids=list(rendered.applied_reasoning_rule_ids),
        reasoning_framework_version=rendered.reasoning_framework_version,
        included_example_ids=included_example_ids,
        omitted_example_ids=omitted_example_ids,
        example_versions=dict(rendered.example_versions),
        example_manifest_version=rendered.example_manifest_version,
        component_token_estimates=component_token_estimates,
    )

    merged_diagnostics = [*rendered.diagnostics, *allocation.diagnostics]
    return AllocatedPromptComponents(
        allocation=allocation,
        audit=audit,
        diagnostics=merged_diagnostics,
    )
