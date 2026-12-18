"""Deterministic, provider-independent token-budget allocator for prompt composition (Phase 2D.1a)."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import Field, model_validator

from app.intelligence.composer.contracts import (
    PromptBudgetTier,
    PromptComponentType,
    PromptCompositionDiagnostic,
    PromptTokenBudget,
)
from app.intelligence.contracts.common import IntelligenceModel

_COMPONENT_TIER_POLICY: dict[PromptComponentType, tuple[PromptBudgetTier, bool]] = {
    "preamble": (0, True),
    "task_prompt": (0, True),
    "schema_hint": (0, True),
    "required_knowledge": (1, True),
    "mandatory_reasoning": (1, True),
    "optional_knowledge": (2, False),
    "example": (3, False),
}


def estimate_tokens(text: str) -> int:
    """Return an approximate provider-independent token count (~4 chars/token; empty -> 0)."""
    if not text:
        return 0
    return max(1, len(text) // 4 + 1)


class BudgetCandidate(IntelligenceModel):
    """Already-rendered prompt component candidate submitted for budget allocation."""

    component_id: str = Field(min_length=1, description="Unique component identifier.")
    component_type: PromptComponentType = Field(description="Prompt component category.")
    rendered_text: str = Field(min_length=1, description="Pre-rendered text block.")
    estimated_tokens: int | None = Field(
        default=None,
        ge=0,
        description="Optional precomputed approximate token estimate (non-negative); computed if omitted.",
    )
    mandatory: bool = Field(description="Whether this component is mandatory (never truncated or discarded).")
    priority: PromptBudgetTier = Field(description="Priority tier (0=highest mandatory, 3=lowest optional).")
    sort_key: str = Field(default="", description="Stable tie-breaker within the same priority tier.")

    @model_validator(mode="after")
    def _validate_tier_consistency(self) -> BudgetCandidate:
        expected_tier, expected_mandatory = _COMPONENT_TIER_POLICY[self.component_type]
        if self.priority != expected_tier or self.mandatory != expected_mandatory:
            raise ValueError(
                f"Component '{self.component_id}' of type '{self.component_type}' requires "
                f"priority={expected_tier} and mandatory={expected_mandatory}; "
                f"got priority={self.priority}, mandatory={self.mandatory}."
            )
        return self


class AllocatedComponent(IntelligenceModel):
    """Component selected for inclusion in the final prompt."""

    component_id: str = Field(min_length=1)
    component_type: PromptComponentType
    rendered_text: str = Field(min_length=1)
    estimated_tokens: int = Field(ge=0)
    mandatory: bool
    priority: PromptBudgetTier


class OmittedComponent(IntelligenceModel):
    """Optional component omitted due to budget or count limits."""

    component_id: str = Field(min_length=1)
    component_type: PromptComponentType
    estimated_tokens: int = Field(ge=0)
    priority: PromptBudgetTier
    reason: str = Field(min_length=1)


class BudgetAllocationResult(IntelligenceModel):
    """Deterministic result of prompt component budget allocation."""

    included: list[AllocatedComponent] = Field(default_factory=list)
    omitted: list[OmittedComponent] = Field(default_factory=list)
    estimated_total_tokens: int = Field(ge=0)
    effective_system_prompt_budget: int = Field(ge=1)
    mandatory_tokens: int = Field(ge=0)
    optional_tokens: int = Field(ge=0)
    diagnostics: list[PromptCompositionDiagnostic] = Field(default_factory=list)


def allocate_prompt_budget(
    candidates: Sequence[BudgetCandidate],
    budget: PromptTokenBudget,
) -> BudgetAllocationResult:
    """Allocate prompt components deterministically without truncating mandatory content or examples."""
    ordered = sorted(candidates, key=lambda c: (c.priority, c.sort_key, c.component_id))
    effective_budget = budget.effective_system_prompt_budget

    included: list[AllocatedComponent] = []
    omitted: list[OmittedComponent] = []
    diagnostics: list[PromptCompositionDiagnostic] = []

    mandatory_tokens = 0
    optional_tokens = 0
    used_knowledge_tokens = 0
    used_reasoning_tokens = 0
    used_examples_tokens = 0
    included_examples_count = 0

    # Pass 1: Preserve all mandatory components (Tier 0 and Tier 1) completely.
    for cand in ordered:
        if not cand.mandatory:
            continue
        tok = cand.estimated_tokens if cand.estimated_tokens is not None else estimate_tokens(cand.rendered_text)
        included.append(
            AllocatedComponent(
                component_id=cand.component_id,
                component_type=cand.component_type,
                rendered_text=cand.rendered_text,
                estimated_tokens=tok,
                mandatory=True,
                priority=cand.priority,
            )
        )
        mandatory_tokens += tok
        if cand.component_type == "required_knowledge":
            used_knowledge_tokens += tok
        elif cand.component_type == "mandatory_reasoning":
            used_reasoning_tokens += tok

    mandatory_overflow = mandatory_tokens > effective_budget
    if mandatory_overflow:
        diagnostics.append(
            PromptCompositionDiagnostic(
                code="required_budget_exceeded",
                severity="warning",
                message=(
                    f"Mandatory prompt components require {mandatory_tokens} approximate tokens, "
                    f"exceeding effective_system_prompt_budget={effective_budget}; all mandatory content preserved."
                ),
                details={
                    "mandatory_tokens": mandatory_tokens,
                    "effective_system_prompt_budget": effective_budget,
                    "overflow_tokens": mandatory_tokens - effective_budget,
                },
            )
        )

    if budget.knowledge_budget is not None and used_knowledge_tokens > budget.knowledge_budget:
        diagnostics.append(
            PromptCompositionDiagnostic(
                code="knowledge_budget_exceeded",
                severity="warning",
                message=(
                    f"Required knowledge uses {used_knowledge_tokens} approximate tokens, "
                    f"exceeding knowledge_budget={budget.knowledge_budget}; required knowledge preserved."
                ),
                details={
                    "required_knowledge_tokens": used_knowledge_tokens,
                    "knowledge_budget": budget.knowledge_budget,
                    "overflow_tokens": used_knowledge_tokens - budget.knowledge_budget,
                },
            )
        )

    if budget.reasoning_budget is not None and used_reasoning_tokens > budget.reasoning_budget:
        diagnostics.append(
            PromptCompositionDiagnostic(
                code="reasoning_budget_exceeded",
                severity="warning",
                message=(
                    f"Mandatory reasoning uses {used_reasoning_tokens} approximate tokens, "
                    f"exceeding reasoning_budget={budget.reasoning_budget}; mandatory reasoning preserved."
                ),
                details={
                    "reasoning_tokens": used_reasoning_tokens,
                    "reasoning_budget": budget.reasoning_budget,
                    "overflow_tokens": used_reasoning_tokens - budget.reasoning_budget,
                },
            )
        )

    # Pass 2: Allocate optional components (Tier 2 optional knowledge, Tier 3 approved examples) as whole units.
    for cand in ordered:
        if cand.mandatory:
            continue
        tok = cand.estimated_tokens if cand.estimated_tokens is not None else estimate_tokens(cand.rendered_text)
        total_used = mandatory_tokens + optional_tokens
        omit_reason: str | None = None

        if mandatory_overflow:
            omit_reason = "required_budget_exceeded"
        elif cand.component_type == "example":
            if included_examples_count >= budget.max_examples:
                omit_reason = "max_examples_reached"
            elif used_examples_tokens + tok > budget.examples_budget:
                omit_reason = "examples_budget_exceeded"
            elif total_used + tok > effective_budget:
                omit_reason = "total_budget_exceeded"
        elif cand.component_type == "optional_knowledge":
            if budget.knowledge_budget is not None and used_knowledge_tokens + tok > budget.knowledge_budget:
                omit_reason = "knowledge_budget_exceeded"
            elif total_used + tok > effective_budget:
                omit_reason = "total_budget_exceeded"
        elif total_used + tok > effective_budget:
            omit_reason = "total_budget_exceeded"

        if omit_reason is not None:
            omitted.append(
                OmittedComponent(
                    component_id=cand.component_id,
                    component_type=cand.component_type,
                    estimated_tokens=tok,
                    priority=cand.priority,
                    reason=omit_reason,
                )
            )
            diagnostics.append(
                PromptCompositionDiagnostic(
                    code="optional_component_omitted",
                    severity="info",
                    component_id=cand.component_id,
                    message=f"Omitted optional {cand.component_type} '{cand.component_id}' ({omit_reason}).",
                    details={"reason": omit_reason, "estimated_tokens": tok, "priority": cand.priority},
                )
            )
            continue

        included.append(
            AllocatedComponent(
                component_id=cand.component_id,
                component_type=cand.component_type,
                rendered_text=cand.rendered_text,
                estimated_tokens=tok,
                mandatory=False,
                priority=cand.priority,
            )
        )
        optional_tokens += tok
        if cand.component_type == "example":
            used_examples_tokens += tok
            included_examples_count += 1
        elif cand.component_type == "optional_knowledge":
            used_knowledge_tokens += tok

    return BudgetAllocationResult(
        included=included,
        omitted=omitted,
        estimated_total_tokens=mandatory_tokens + optional_tokens,
        effective_system_prompt_budget=effective_budget,
        mandatory_tokens=mandatory_tokens,
        optional_tokens=optional_tokens,
        diagnostics=diagnostics,
    )
