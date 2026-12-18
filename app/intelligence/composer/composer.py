"""Core deterministic Prompt Composer assembly (Phase 2D.1c)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection

from app.intelligence.composer.budget import AllocatedComponent, estimate_tokens
from app.intelligence.composer.contracts import (
    ComposedPrompt,
    PromptComponentAudit,
    PromptComponentType,
    PromptComposeRequest,
    PromptCompositionDiagnostic,
)
from app.intelligence.composer.renderer import (
    allocate_rendered_components,
    render_prompt_components,
)
from app.intelligence.contracts.validation import ValidationReport
from app.intelligence.knowledge.loader import get_knowledge_loader

COMPOSER_VERSION = "1.0.0"

_ASSEMBLY_TYPE_ORDER: dict[PromptComponentType, int] = {
    "preamble": 0,
    "task_prompt": 1,
    "schema_hint": 2,
    "required_knowledge": 3,
    "mandatory_reasoning": 4,
    "optional_knowledge": 5,
    "example": 6,
}

_REQUIRED_TIER0_TYPES: tuple[PromptComponentType, ...] = (
    "preamble",
    "task_prompt",
    "schema_hint",
)


class PromptCompositionError(ValueError):
    """Raised when mandatory prompt components are missing or invalid."""


def _is_doc_applicable_to_bundle(
    kid: str,
    bundle_market: str | None,
    bundle_asset_class: str | None,
) -> bool:
    """Return True if a knowledge doc is applicable (or unknown) for the bundle's scope."""
    loader = get_knowledge_loader()
    doc = loader.documents.get(kid)
    if doc is None:
        return True
    mkt = (bundle_market or "").strip().upper()
    mkts = {m.upper() for m in doc.metadata.applicable_markets}
    if not mkt:
        if "ALL" not in mkts:
            return False
    elif "ALL" not in mkts and mkt not in mkts:
        return False

    ac = (bundle_asset_class or "").strip().lower()
    acs = {a.lower() for a in doc.metadata.applicable_asset_classes}
    if ac and "all" not in acs and ac not in acs:
        return False
    return True


def _validate_mandatory_components(
    request: PromptComposeRequest,
    included: list[AllocatedComponent],
    audit: PromptComponentAudit,
    diagnostics: list[PromptCompositionDiagnostic],
    required_knowledge_ids: Collection[str] | None = None,
) -> None:
    included_types = {comp.component_type for comp in included}
    missing_tier0 = [ctype for ctype in _REQUIRED_TIER0_TYPES if ctype not in included_types]
    if missing_tier0:
        raise PromptCompositionError(
            f"Mandatory Tier 0 prompt components missing after allocation: {missing_tier0}."
        )

    if required_knowledge_ids is not None:
        expected_required = list(required_knowledge_ids)
    else:
        loader = get_knowledge_loader()
        binding = loader.registry.capabilities.get(request.capability) if loader.registry else None
        if binding is None:
            diagnostics.append(
                PromptCompositionDiagnostic(
                    code="capability_knowledge_requirements_unverified",
                    severity="warning",
                    message=(
                        f"Capability '{request.capability}' has no Phase 2A registry binding; "
                        "required knowledge completeness cannot be verified."
                    ),
                    details={"capability": request.capability},
                )
            )
            return
        expected_required = list(binding.required_ids)

    if not expected_required:
        return

    if request.knowledge_bundle is None:
        diagnostics.append(
            PromptCompositionDiagnostic(
                code="required_knowledge_not_provided",
                severity="error",
                message=(
                    f"Capability '{request.capability}' requires knowledge IDs "
                    f"{expected_required}, but no KnowledgeBundle was provided."
                ),
                details={"required_ids": expected_required},
            )
        )
        raise PromptCompositionError(
            f"Required knowledge missing for capability '{request.capability}': "
            f"no KnowledgeBundle provided (required: {expected_required})."
        )

    applicable_required = [
        kid
        for kid in expected_required
        if required_knowledge_ids is not None
        or _is_doc_applicable_to_bundle(
            kid,
            request.knowledge_bundle.market,
            request.knowledge_bundle.asset_class,
        )
    ]
    missing_required = [
        kid for kid in applicable_required if kid not in audit.included_knowledge_ids
    ]
    if missing_required:
        raise PromptCompositionError(
            f"Required knowledge document(s) missing from included knowledge for capability "
            f"'{request.capability}': {missing_required}."
        )


def _assemble_system_prompt(included: list[AllocatedComponent]) -> tuple[str, list[AllocatedComponent]]:
    ordered = [
        comp
        for _idx, comp in sorted(
            enumerate(included),
            key=lambda item: (_ASSEMBLY_TYPE_ORDER[item[1].component_type], item[0]),
        )
    ]
    sections = [comp.rendered_text.strip() for comp in ordered if comp.rendered_text.strip()]
    system_prompt = "\n\n".join(sections)
    if not system_prompt:
        raise PromptCompositionError("Assembled system prompt is empty.")
    return system_prompt, ordered


def _compute_composition_hash(
    *,
    request: PromptComposeRequest,
    system_prompt: str,
    ordered_included: list[AllocatedComponent],
    audit: PromptComponentAudit,
    diagnostics: list[PromptCompositionDiagnostic],
) -> str:
    included_knowledge_versions = {
        kid: audit.knowledge_versions[kid]
        for kid in audit.included_knowledge_ids
        if kid in audit.knowledge_versions
    }
    included_example_versions = {
        eid: audit.example_versions[eid]
        for eid in audit.included_example_ids
        if eid in audit.example_versions
    }
    included_reasoning_ids = sorted(
        comp.component_id
        for comp in ordered_included
        if comp.component_type == "mandatory_reasoning"
    )
    sorted_diagnostics = sorted(
        diagnostics,
        key=lambda d: (d.code, d.severity, d.component_id or "", d.message),
    )
    payload = {
        "composer_version": COMPOSER_VERSION,
        "capability": request.capability,
        "capability_prompt_version": request.capability_prompt_version,
        "system_prompt": system_prompt,
        "knowledge_version_hash": audit.knowledge_version_hash,
        "included_knowledge_versions": included_knowledge_versions,
        "reasoning_framework_version": audit.reasoning_framework_version,
        "applied_reasoning_rule_ids": sorted(audit.applied_reasoning_rule_ids),
        "included_reasoning_component_ids": included_reasoning_ids,
        "included_example_ids": audit.included_example_ids,
        "included_example_versions": included_example_versions,
        "example_manifest_version": audit.example_manifest_version,
        "diagnostics": [
            {
                "code": d.code,
                "severity": d.severity,
                "component_id": d.component_id,
                "message": d.message,
            }
            for d in sorted_diagnostics
        ],
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compose_prompt(
    request: PromptComposeRequest,
    *,
    validation_report: ValidationReport | None = None,
    required_knowledge_ids: Collection[str] | None = None,
) -> ComposedPrompt:
    """Deterministically compose a capability-scoped system prompt from Phase 2A/2B/2C inputs."""
    if not isinstance(request, PromptComposeRequest):
        request = PromptComposeRequest.model_validate(request)

    rendered = render_prompt_components(
        request,
        validation_report=validation_report,
        required_knowledge_ids=required_knowledge_ids,
    )
    allocated = allocate_rendered_components(rendered, request.budget)
    diagnostics = list(allocated.diagnostics)

    _validate_mandatory_components(
        request,
        allocated.allocation.included,
        allocated.audit,
        diagnostics,
        required_knowledge_ids=required_knowledge_ids,
    )
    system_prompt, ordered_included = _assemble_system_prompt(allocated.allocation.included)
    composition_hash = _compute_composition_hash(
        request=request,
        system_prompt=system_prompt,
        ordered_included=ordered_included,
        audit=allocated.audit,
        diagnostics=diagnostics,
    )

    return ComposedPrompt(
        system_prompt=system_prompt,
        capability=request.capability,
        capability_prompt_version=request.capability_prompt_version,
        composition_hash=composition_hash,
        estimated_tokens=estimate_tokens(system_prompt),
        audit=allocated.audit,
        diagnostics=diagnostics,
    )
