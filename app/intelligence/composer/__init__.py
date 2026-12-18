"""Public exports for the TradientX Prompt Composer (Phase 2D.1a–2D.1c)."""

from app.intelligence.composer.budget import (
    AllocatedComponent,
    BudgetAllocationResult,
    BudgetCandidate,
    OmittedComponent,
    allocate_prompt_budget,
    estimate_tokens,
)
from app.intelligence.composer.composer import (
    COMPOSER_VERSION,
    PromptCompositionError,
    compose_prompt,
)
from app.intelligence.composer.contracts import (
    ComposedPrompt,
    DiagnosticSeverity,
    PromptBudgetTier,
    PromptComponentAudit,
    PromptComponentType,
    PromptComposeRequest,
    PromptCompositionDiagnostic,
    PromptTokenBudget,
)
from app.intelligence.composer.renderer import (
    REASONING_FRAMEWORK_VERSION,
    AllocatedPromptComponents,
    RenderedPromptComponents,
    allocate_rendered_components,
    render_example_component,
    render_knowledge_components,
    render_prompt_components,
    render_reasoning_context,
    render_shared_instructions,
)
from app.intelligence.composer.selector import (
    ExampleSelectionResult,
    SelectedExample,
    select_relevant_examples,
)

__all__ = [
    "COMPOSER_VERSION",
    "REASONING_FRAMEWORK_VERSION",
    "AllocatedComponent",
    "AllocatedPromptComponents",
    "BudgetAllocationResult",
    "BudgetCandidate",
    "ComposedPrompt",
    "DiagnosticSeverity",
    "ExampleSelectionResult",
    "OmittedComponent",
    "PromptBudgetTier",
    "PromptComponentAudit",
    "PromptComponentType",
    "PromptComposeRequest",
    "PromptCompositionDiagnostic",
    "PromptCompositionError",
    "PromptTokenBudget",
    "RenderedPromptComponents",
    "SelectedExample",
    "allocate_prompt_budget",
    "allocate_rendered_components",
    "compose_prompt",
    "estimate_tokens",
    "render_example_component",
    "render_knowledge_components",
    "render_prompt_components",
    "render_reasoning_context",
    "render_shared_instructions",
    "select_relevant_examples",
]
