"""Pydantic v2 contracts for the TradientX Prompt Composer (Phase 2D.1a)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, model_validator

from app.intelligence.contracts.common import IntelligenceModel
from app.intelligence.contracts.context import ContextSpec
from app.intelligence.contracts.evidence import EvidenceBundle
from app.intelligence.examples.registry.models import ExampleQuery
from app.intelligence.knowledge.loader import KnowledgeBundle

PromptComponentType = Literal[
    "preamble",
    "task_prompt",
    "schema_hint",
    "required_knowledge",
    "mandatory_reasoning",
    "optional_knowledge",
    "example",
]
DiagnosticSeverity = Literal["error", "warning", "info"]
PromptBudgetTier = Literal[0, 1, 2, 3]

_SEMVER_PATTERN = r"^\d+\.\d+\.\d+$"


class PromptTokenBudget(IntelligenceModel):
    """Input token budget for prompt composition, distinct from provider context-window capacity."""

    total_max_tokens: int = Field(
        default=4096,
        gt=0,
        description=(
            "Total input-token allowance available before reserving capacity for "
            "user task and serialized data."
        ),
    )
    knowledge_budget: int | None = Field(
        default=None,
        gt=0,
        description="Optional approximate token cap for Phase 2A knowledge components.",
    )
    reasoning_budget: int | None = Field(
        default=None,
        gt=0,
        description="Optional approximate token cap for Phase 2B reasoning guidance.",
    )
    examples_budget: int = Field(
        default=600,
        ge=0,
        description="Maximum approximate tokens allocated to approved Phase 2C examples.",
    )
    max_examples: int = Field(
        default=2,
        ge=0,
        description="Maximum number of complete approved examples to include.",
    )
    reserved_output_tokens: int = Field(
        default=0,
        ge=0,
        description=(
            "Output-token reservation for future context-window calculations; "
            "not counted as available system-prompt capacity and not deducted from total_max_tokens."
        ),
    )
    reserved_task_data_tokens: int = Field(
        default=0,
        ge=0,
        description=(
            "Capacity reserved for future user task and serialized data; "
            "deducted once from total_max_tokens to yield effective_system_prompt_budget."
        ),
    )

    @property
    def effective_system_prompt_budget(self) -> int:
        """Maximum estimated token allocation available to the composed system prompt after deducting reserved_task_data_tokens."""
        return self.total_max_tokens - self.reserved_task_data_tokens

    @model_validator(mode="after")
    def _validate_budget_consistency(self) -> PromptTokenBudget:
        if self.reserved_task_data_tokens >= self.total_max_tokens:
            raise ValueError("reserved_task_data_tokens must be strictly less than total_max_tokens.")
        effective = self.effective_system_prompt_budget
        if self.knowledge_budget is not None and self.knowledge_budget > effective:
            raise ValueError("knowledge_budget must not exceed effective_system_prompt_budget.")
        if self.reasoning_budget is not None and self.reasoning_budget > effective:
            raise ValueError("reasoning_budget must not exceed effective_system_prompt_budget.")
        if self.examples_budget > effective:
            raise ValueError("examples_budget must not exceed effective_system_prompt_budget.")
        if (
            self.knowledge_budget is not None
            and self.reasoning_budget is not None
            and (self.knowledge_budget + self.reasoning_budget) > effective
        ):
            raise ValueError(
                "knowledge_budget + reasoning_budget must not exceed effective_system_prompt_budget."
            )
        return self


class PromptComposeRequest(IntelligenceModel):
    """Input contract for composing a capability-scoped system prompt."""

    capability: str = Field(min_length=1, max_length=60, description="Target AI capability identifier.")
    capability_prompt_version: str = Field(
        pattern=_SEMVER_PATTERN,
        description="Semantic version of the capability task prompt and schema hint.",
    )
    task_prompt: str = Field(min_length=1, description="Capability-specific task instruction text.")
    schema_hint: str = Field(min_length=1, description="Capability-specific JSON output shape hint.")
    context: ContextSpec | None = Field(default=None, description="Optional pre-resolved market/asset context.")
    knowledge_bundle: KnowledgeBundle | None = Field(
        default=None,
        description="Optional preselected Phase 2A KnowledgeBundle.",
    )
    evidence_bundle: EvidenceBundle | None = Field(
        default=None,
        description="Optional Phase 2B.2 EvidenceBundle used only for reasoning-guidance extraction.",
    )
    example_query: ExampleQuery | None = Field(
        default=None,
        description="Optional Stage 2C ExampleQuery override for approved example selection.",
    )
    budget: PromptTokenBudget = Field(
        default_factory=PromptTokenBudget,
        description="Deterministic prompt input token budget.",
    )
    include_examples: bool = Field(
        default=True,
        description="Whether approved Phase 2C examples may be included when budget permits.",
    )


class PromptCompositionDiagnostic(IntelligenceModel):
    """Structured diagnostic emitted during prompt composition or budget allocation."""

    code: str = Field(min_length=1, description="Stable machine-readable diagnostic code.")
    severity: DiagnosticSeverity = Field(description="Diagnostic severity level.")
    component_id: str | None = Field(default=None, description="Associated component identifier if applicable.")
    message: str = Field(min_length=1, description="Human-readable diagnostic description.")
    details: dict[str, Any] = Field(default_factory=dict, description="Optional structured diagnostic metadata.")


class PromptComponentAudit(IntelligenceModel):
    """Traceability audit of included and omitted components in a composed prompt."""

    included_knowledge_ids: list[str] = Field(default_factory=list)
    omitted_knowledge_ids: list[str] = Field(default_factory=list)
    knowledge_versions: dict[str, str] = Field(default_factory=dict)
    knowledge_version_hash: str | None = None
    applied_reasoning_rule_ids: list[str] = Field(default_factory=list)
    reasoning_framework_version: str | None = None
    included_example_ids: list[str] = Field(default_factory=list)
    omitted_example_ids: list[str] = Field(default_factory=list)
    example_versions: dict[str, str] = Field(default_factory=dict)
    example_manifest_version: str | None = None
    component_token_estimates: dict[str, int] = Field(default_factory=dict)


class ComposedPrompt(IntelligenceModel):
    """Output contract produced by the Prompt Composer."""

    system_prompt: str = Field(min_length=1, description="Final composed system prompt text.")
    capability: str = Field(min_length=1, max_length=60, description="Target AI capability identifier.")
    capability_prompt_version: str = Field(
        pattern=_SEMVER_PATTERN,
        description="Capability prompt semantic version.",
    )
    composition_hash: str | None = Field(
        default=None,
        description="Deterministic composition hash populated by the composer implementation.",
    )
    estimated_tokens: int = Field(ge=0, description="Approximate total input tokens for system_prompt.")
    audit: PromptComponentAudit = Field(default_factory=PromptComponentAudit)
    diagnostics: list[PromptCompositionDiagnostic] = Field(default_factory=list)
