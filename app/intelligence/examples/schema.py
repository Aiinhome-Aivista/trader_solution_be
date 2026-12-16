"""Pydantic v2 schema and contracts for the Expert Financial Examples Registry (Stage 2C.1)."""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.intelligence.contracts.common import (
    EvidenceTier,
    IntelligenceModel,
    PriceBasis,
    ProvenanceRef,
    SupportedAssetClass,
)
from app.intelligence.contracts.post_validation import CausalityKind

ExampleMarket = Literal["US", "IN", "GLOBAL"]
_SEMVER_PATTERN = r"^\d+\.\d+\.\d+$"


def _ensure_utc_datetime(value: datetime, field_name: str) -> datetime:
    """Validate that a datetime is timezone-aware and normalized to UTC."""
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError(f"{field_name} must be a timezone-aware UTC datetime.")
    return value


class ExampleCategory(StrEnum):
    """Supported financial domain categories for curated expert examples."""

    MARKET_BREADTH = "market_breadth"
    SECTOR_ANALYSIS = "sector_analysis"
    RELATIVE_STRENGTH = "relative_strength"
    BENCHMARK_COMPARISON = "benchmark_comparison"
    VOLATILITY_RISK = "volatility_risk"
    MACRO_EVENT = "macro_event"
    FINANCIAL_RATIOS = "financial_ratios"
    OPTIONS_ANALYTICS = "options_analytics"
    TECHNICAL_ANALYSIS = "technical_analysis"
    PORTFOLIO_RISK = "portfolio_risk"
    NEWS_EVENT = "news_event"
    DATA_QUALITY = "data_quality"


class ExamplePolarity(StrEnum):
    """Pedagogical polarity of an example."""

    POSITIVE = "positive"
    NEGATIVE = "negative"
    COUNTEREXAMPLE = "counterexample"


class ExampleScenarioType(StrEnum):
    """Analytical scenario classification for example selection and evaluation."""

    STANDARD = "standard"
    EDGE_CASE = "edge_case"
    CONTRADICTORY_DATA = "contradictory_data"
    MISSING_DATA = "missing_data"
    STALE_DATA = "stale_data"
    CROSS_MARKET = "cross_market"
    BENCHMARK_MISMATCH = "benchmark_mismatch"
    CAUSALITY_TRAP = "causality_trap"


class ScenarioOrigin(StrEnum):
    """Origin of the underlying scenario data."""

    SYNTHETIC = "synthetic"
    HISTORICAL = "historical"


class AuthorshipType(StrEnum):
    """How the example narrative and annotations were authored."""

    EXPERT_AUTHORED = "expert_authored"
    CURATED = "curated"


class ExampleVerificationStatus(StrEnum):
    """Verification status of the example scenario and reasoning."""

    SYNTHETIC_UNVERIFIED = "synthetic_unverified"
    VERIFIED_HISTORICAL = "verified_historical"
    EXPERT_REVIEWED = "expert_reviewed"


class ExampleLifecycleStatus(StrEnum):
    """Governance lifecycle state of an example."""

    DRAFT = "draft"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    DEPRECATED = "deprecated"


class ExampleObservation(IntelligenceModel):
    """Single structured observation inside an example scenario."""

    obs_id: str = Field(min_length=1, description="Unique observation identifier within the scenario.")
    subject: str = Field(min_length=1, description="Instrument, sector, index, or entity observed.")
    metric: str = Field(min_length=1, description="Metric name (e.g., return_pct, relative_return_pp, advancers).")
    value: float | int | str | None = Field(
        default=None,
        description="Observed value; None represents missing data and must never be coerced to 0.",
    )
    unit: str | None = Field(default=None, description="Explicit unit (e.g., '%', 'pp', 'USD', 'INR', 'points', 'count').")
    currency: str | None = Field(default=None, description="ISO currency code when applicable.")
    timeframe: str = Field(min_length=1, description="Observation timeframe (e.g., '1d', '1w', '1m', 'intraday').")
    timestamp: datetime | None = Field(default=None, description="Timezone-aware UTC observation timestamp if available.")
    price_basis: PriceBasis = Field(default="not_applicable", description="Price basis for price/return observations.")
    benchmark_symbol: str | None = Field(
        default=None,
        description="Benchmark symbol; required for relative-performance or percentage-point ('pp') observations.",
    )
    is_relative_performance: bool = Field(
        default=False,
        description="Whether this observation represents benchmark-relative performance.",
    )
    source: str = Field(min_length=1, description="Data source or provider label.")
    tier: EvidenceTier = Field(description="Evidence tier for this observation.")
    is_synthetic: bool = Field(description="True if the observation is synthetic; False if historical.")
    notes: str | None = Field(default=None, description="Optional clarifying notes.")

    @field_validator("timestamp")
    @classmethod
    def _validate_timestamp_utc(cls, value: datetime | None) -> datetime | None:
        if value is not None:
            return _ensure_utc_datetime(value, "observation.timestamp")
        return value

    @model_validator(mode="after")
    def _validate_observation_integrity(self) -> ExampleObservation:
        if self.value is None and self.tier != "unknown":
            raise ValueError(
                f"Observation '{self.obs_id}' has missing value (None) and must use tier='unknown', not '{self.tier}'."
            )
        if self.is_synthetic and self.tier == "verified_fact":
            raise ValueError(f"Synthetic observation '{self.obs_id}' cannot have tier='verified_fact'.")
        if (self.unit == "pp" or self.is_relative_performance) and not self.benchmark_symbol:
            raise ValueError(
                f"Observation '{self.obs_id}' is relative performance or uses 'pp' unit and requires benchmark_symbol."
            )
        return self


class ExampleScenario(IntelligenceModel):
    """Structured market scenario for an expert financial example."""

    summary: str = Field(min_length=1, description="Concise factual summary of the scenario.")
    universe: str | None = Field(default=None, description="Market universe (e.g., 'S&P 500', 'NIFTY Bank').")
    index_symbol: str | None = Field(default=None, description="Primary index symbol if applicable.")
    benchmark_symbol: str | None = Field(default=None, description="Primary benchmark symbol if applicable.")
    observation_period: str | None = Field(
        default=None,
        description="Observation window or date range; required for historical scenarios.",
    )
    scenario_currency: str | None = Field(default=None, description="Expected currency for single-currency scenarios.")
    allow_multi_currency: bool = Field(
        default=False,
        description="Explicitly allow mixed currencies across observations when cross-currency comparison is intended.",
    )
    observations: list[ExampleObservation] = Field(min_length=1, description="Ordered list of scenario observations.")
    context_notes: list[str] = Field(default_factory=list, description="Additional contextual constraints or caveats.")

    @model_validator(mode="after")
    def _validate_scenario(self) -> ExampleScenario:
        seen_ids: set[str] = set()
        currencies: set[str] = set()
        for obs in self.observations:
            if obs.obs_id in seen_ids:
                raise ValueError(f"Duplicate observation obs_id '{obs.obs_id}' in scenario.observations.")
            seen_ids.add(obs.obs_id)
            if obs.currency is not None:
                currencies.add(obs.currency.upper())

        if not self.allow_multi_currency:
            if self.scenario_currency is not None:
                expected = self.scenario_currency.upper()
                mismatched = sorted(c for c in currencies if c != expected)
                if mismatched:
                    raise ValueError(
                        f"Currency mismatch in single-currency scenario ({expected}): found {mismatched}."
                    )
            elif len(currencies) > 1:
                raise ValueError(
                    f"Single-currency scenario contains multiple currencies {sorted(currencies)}; "
                    "set allow_multi_currency=True if intentional."
                )
        return self


class ExampleReasoningStep(IntelligenceModel):
    """Single deterministic or analytical step inside expected expert reasoning."""

    step_order: int = Field(ge=1, description="1-based strictly increasing step order.")
    statement: str = Field(min_length=1, description="Reasoning statement for this step.")
    observation_refs: list[str] = Field(
        default_factory=list,
        description="Observation IDs supporting this reasoning step.",
    )
    conclusion_tier: EvidenceTier = Field(description="Epistemic tier of this step's conclusion.")
    causality_kind: CausalityKind = Field(default="observation", description="Causal status of the statement.")
    timeframe: str | None = Field(default=None, description="Timeframe scope of this reasoning step.")
    unit: str | None = Field(default=None, description="Unit referenced by this step (e.g., '%', 'pp').")
    benchmark_symbol: str | None = Field(
        default=None,
        description="Benchmark symbol; required when unit='pp' or is_relative_performance=True.",
    )
    is_relative_performance: bool = Field(
        default=False,
        description="Whether this step states a relative-performance conclusion.",
    )

    @model_validator(mode="after")
    def _validate_step(self) -> ExampleReasoningStep:
        if self.conclusion_tier in {"verified_fact", "deterministic_calc"} and not self.observation_refs:
            raise ValueError(
                f"Reasoning step {self.step_order} with conclusion_tier='{self.conclusion_tier}' "
                "must reference at least one observation."
            )
        if (self.unit == "pp" or self.is_relative_performance) and not self.benchmark_symbol:
            raise ValueError(
                f"Reasoning step {self.step_order} states relative performance or uses 'pp' unit "
                "and requires benchmark_symbol."
            )
        return self


class ExpectedExpertReasoning(IntelligenceModel):
    """Expected expert-grade reasoning for positive and counterexample entries."""

    summary: str = Field(min_length=1, description="Concise expert conclusion.")
    reasoning_steps: list[ExampleReasoningStep] = Field(min_length=1, description="Ordered reasoning steps.")
    evidence_to_conclusion: dict[str, list[str]] = Field(
        min_length=1,
        description="Explicit mapping from conclusion identifier to supporting observation IDs.",
    )
    key_takeaways: list[str] = Field(min_length=1, description="Key analytical takeaways.")
    disclosures: list[str] = Field(default_factory=list, description="Required data-quality or limitation disclosures.")

    @model_validator(mode="after")
    def _validate_reasoning(self) -> ExpectedExpertReasoning:
        orders = [step.step_order for step in self.reasoning_steps]
        if len(orders) != len(set(orders)) or orders != sorted(orders):
            raise ValueError("reasoning_steps step_order values must be unique and strictly increasing.")

        for conclusion_key, refs in self.evidence_to_conclusion.items():
            if not conclusion_key.strip():
                raise ValueError("evidence_to_conclusion keys must be non-empty strings.")
            if not refs:
                raise ValueError(
                    f"evidence_to_conclusion['{conclusion_key}'] must reference at least one observation ID."
                )
        return self


class NegativeReasoningAnalysis(IntelligenceModel):
    """Analysis of flawed reasoning for negative examples and counterexamples."""

    flawed_output: str = Field(min_length=1, description="Example of the flawed reasoning or narrative.")
    failure_modes: list[str] = Field(min_length=1, description="Categorized failure modes exhibited.")
    why_incorrect: str = Field(min_length=1, description="Explanation of why the flawed output is invalid.")
    violated_rules: list[str] = Field(min_length=1, description="Knowledge or validation rules violated.")
    corrected_guidance: str | None = Field(default=None, description="Optional concise guidance on the valid approach.")


class ExampleProvenance(IntelligenceModel):
    """Origin, authorship, verification, and review provenance for an example."""

    scenario_origin: ScenarioOrigin = Field(description="Whether scenario data is synthetic or historical.")
    authorship_type: AuthorshipType = Field(description="Whether the example was expert-authored or curated.")
    verification_status: ExampleVerificationStatus = Field(description="Verification status of the example.")
    author: str = Field(min_length=1, description="Author or curator identifier.")
    source_references: list[ProvenanceRef] = Field(
        default_factory=list,
        description="Source references; required for historical scenarios.",
    )
    reviewer: str | None = Field(default=None, description="Reviewer identifier.")
    review_notes: str | None = Field(default=None, description="Review notes explaining verification outcome.")
    reviewed_at: datetime | None = Field(default=None, description="Timezone-aware UTC timestamp when review completed.")
    approved_at: datetime | None = Field(default=None, description="Timezone-aware UTC timestamp when approved.")
    quality_criteria_met: bool = Field(default=False, description="Whether all approval quality criteria were satisfied.")

    @field_validator("reviewed_at", "approved_at")
    @classmethod
    def _validate_utc_timestamps(cls, value: datetime | None, info) -> datetime | None:
        if value is not None:
            return _ensure_utc_datetime(value, f"provenance.{info.field_name}")
        return value

    @model_validator(mode="after")
    def _validate_provenance_consistency(self) -> ExampleProvenance:
        if (
            self.scenario_origin == ScenarioOrigin.SYNTHETIC
            and self.verification_status == ExampleVerificationStatus.VERIFIED_HISTORICAL
        ):
            raise ValueError("Synthetic scenarios cannot have verification_status='verified_historical'.")

        if (
            self.scenario_origin == ScenarioOrigin.HISTORICAL
            and self.verification_status == ExampleVerificationStatus.SYNTHETIC_UNVERIFIED
        ):
            raise ValueError("Historical scenarios cannot have verification_status='synthetic_unverified'.")

        if self.scenario_origin == ScenarioOrigin.HISTORICAL and not self.source_references:
            raise ValueError("Historical scenarios require at least one entry in provenance.source_references.")

        if self.reviewed_at is not None and self.approved_at is not None and self.approved_at < self.reviewed_at:
            raise ValueError("provenance.approved_at must be greater than or equal to provenance.reviewed_at.")

        return self


class ExampleGovernance(IntelligenceModel):
    """Schema/content versioning and lifecycle governance metadata."""

    schema_version: str = Field(pattern=_SEMVER_PATTERN, description="Contract schema semantic version (X.Y.Z).")
    content_version: str = Field(pattern=_SEMVER_PATTERN, description="Example content semantic version (X.Y.Z).")
    lifecycle_status: ExampleLifecycleStatus = Field(description="Current lifecycle status.")
    created_at: datetime = Field(description="Timezone-aware UTC creation timestamp.")
    updated_at: datetime | None = Field(default=None, description="Timezone-aware UTC last-update timestamp.")
    deprecation_reason: str | None = Field(default=None, description="Reason for deprecation when deprecated.")
    quality_criteria: list[str] = Field(
        default_factory=list,
        description="Explicit quality criteria satisfied for approval; required and non-empty when approved.",
    )

    @field_validator("quality_criteria")
    @classmethod
    def _validate_quality_criteria(cls, value: list[str]) -> list[str]:
        if any(not item.strip() for item in value):
            raise ValueError("governance.quality_criteria must not contain blank entries.")
        return value

    @field_validator("created_at", "updated_at")
    @classmethod
    def _validate_utc_timestamps(cls, value: datetime | None, info) -> datetime | None:
        if value is not None:
            return _ensure_utc_datetime(value, f"governance.{info.field_name}")
        return value

    @model_validator(mode="after")
    def _validate_governance(self) -> ExampleGovernance:
        if self.updated_at is not None and self.updated_at < self.created_at:
            raise ValueError("governance.updated_at must be greater than or equal to governance.created_at.")
        if self.lifecycle_status == ExampleLifecycleStatus.DEPRECATED and not self.deprecation_reason:
            raise ValueError("Deprecated examples require governance.deprecation_reason.")
        return self


class ExampleApplicability(IntelligenceModel):
    """Capability, market, asset-class, and scenario applicability metadata."""

    capabilities: list[str] = Field(min_length=1, description="Target AI capabilities (e.g., 'market_pulse').")
    markets: list[ExampleMarket] = Field(min_length=1, description="Applicable markets restricted to US, IN, GLOBAL.")
    asset_classes: list[SupportedAssetClass] = Field(min_length=1, description="Applicable asset classes.")
    instruments: list[str] = Field(default_factory=list, description="Specific instruments or indices if scoped.")
    scenario_type: ExampleScenarioType = Field(description="Scenario classification.")


class FinancialExample(IntelligenceModel):
    """Top-level contract for an Expert Financial Example in the registry."""

    example_id: str = Field(
        min_length=1,
        pattern=r"^[a-z0-9][a-z0-9._-]*$",
        description="Stable lowercase identifier for the example.",
    )
    title: str = Field(min_length=1, description="Human-readable example title.")
    description: str = Field(min_length=1, description="Detailed description of what the example demonstrates.")
    category: ExampleCategory = Field(description="Primary financial domain category.")
    subcategory: str | None = Field(default=None, description="Optional subcategory.")
    tags: list[str] = Field(default_factory=list, description="Searchable domain tags.")
    polarity: ExamplePolarity = Field(description="Example polarity (positive, negative, counterexample).")
    applicability: ExampleApplicability = Field(description="Where and when the example applies.")
    scenario: ExampleScenario = Field(description="Structured market scenario and observations.")
    expected_reasoning: ExpectedExpertReasoning | None = Field(
        default=None,
        description="Required for positive and counterexample entries.",
    )
    negative_analysis: NegativeReasoningAnalysis | None = Field(
        default=None,
        description="Required for negative and counterexample entries.",
    )
    provenance: ExampleProvenance = Field(description="Origin, authorship, verification, and review provenance.")
    governance: ExampleGovernance = Field(description="Schema/content versioning and lifecycle governance.")

    @model_validator(mode="after")
    def _validate_example_consistency(self) -> FinancialExample:
        self._validate_polarity_requirements()
        self._validate_origin_and_observations()
        self._validate_approval_requirements()
        self._validate_reasoning_references()
        return self

    def _validate_polarity_requirements(self) -> None:
        if self.polarity == ExamplePolarity.POSITIVE and self.expected_reasoning is None:
            raise ValueError("Positive examples require expected_reasoning.")
        if self.polarity == ExamplePolarity.NEGATIVE and self.negative_analysis is None:
            raise ValueError("Negative examples require negative_analysis.")
        if self.polarity == ExamplePolarity.COUNTEREXAMPLE and (
            self.expected_reasoning is None or self.negative_analysis is None
        ):
            raise ValueError("Counterexamples require both expected_reasoning and negative_analysis.")

    def _validate_origin_and_observations(self) -> None:
        origin = self.provenance.scenario_origin
        if origin == ScenarioOrigin.SYNTHETIC:
            for obs in self.scenario.observations:
                if not obs.is_synthetic:
                    raise ValueError(
                        f"Synthetic scenario cannot contain non-synthetic observation '{obs.obs_id}'."
                    )
        elif origin == ScenarioOrigin.HISTORICAL:
            if not self.scenario.observation_period:
                raise ValueError("Historical scenarios require scenario.observation_period.")
            for obs in self.scenario.observations:
                if obs.is_synthetic:
                    raise ValueError(
                        f"Historical scenario cannot contain synthetic observation '{obs.obs_id}'."
                    )

    def _validate_approval_requirements(self) -> None:
        if self.governance.lifecycle_status != ExampleLifecycleStatus.APPROVED:
            return
        prov = self.provenance
        missing: list[str] = []
        if not prov.reviewer:
            missing.append("provenance.reviewer")
        if not prov.review_notes:
            missing.append("provenance.review_notes")
        if prov.reviewed_at is None:
            missing.append("provenance.reviewed_at")
        if prov.approved_at is None:
            missing.append("provenance.approved_at")
        if not self.governance.quality_criteria:
            missing.append("governance.quality_criteria")
        if not prov.quality_criteria_met:
            missing.append("provenance.quality_criteria_met=True")
        if missing:
            raise ValueError(f"Approved examples require: {', '.join(missing)}.")
        if prov.approved_at is not None and prov.reviewed_at is not None and prov.approved_at < prov.reviewed_at:
            raise ValueError("Approved examples require provenance.approved_at >= provenance.reviewed_at.")

    def _validate_reasoning_references(self) -> None:
        if self.expected_reasoning is None:
            return

        obs_by_id = {obs.obs_id: obs for obs in self.scenario.observations}

        for conclusion_key, refs in self.expected_reasoning.evidence_to_conclusion.items():
            conclusion_timeframes: set[str] = set()
            conclusion_pct_pp_units: set[str] = set()
            conclusion_rel_flags: set[bool] = set()
            for ref in refs:
                obs = obs_by_id.get(ref)
                if obs is None:
                    raise ValueError(
                        f"evidence_to_conclusion['{conclusion_key}'] references unknown obs_id '{ref}'."
                    )
                conclusion_timeframes.add(obs.timeframe)
                if obs.unit in {"%", "pp"}:
                    conclusion_pct_pp_units.add(obs.unit)
                if obs.is_relative_performance or obs.unit in {"%", "pp"}:
                    conclusion_rel_flags.add(obs.is_relative_performance)

            if len(conclusion_timeframes) > 1:
                raise ValueError(
                    f"evidence_to_conclusion['{conclusion_key}'] mixes incompatible timeframes "
                    f"{sorted(conclusion_timeframes)}."
                )
            if len(conclusion_pct_pp_units) > 1:
                raise ValueError(
                    f"evidence_to_conclusion['{conclusion_key}'] mixes '%' and 'pp' observations."
                )
            if len(conclusion_rel_flags) > 1:
                raise ValueError(
                    f"evidence_to_conclusion['{conclusion_key}'] ambiguously combines absolute-return and "
                    "relative-performance observations."
                )

        for step in self.expected_reasoning.reasoning_steps:
            step_timeframes: set[str] = set()
            step_pct_pp_units: set[str] = set()
            step_rel_flags: set[bool] = set()
            for ref in step.observation_refs:
                obs = obs_by_id.get(ref)
                if obs is None:
                    raise ValueError(
                        f"Reasoning step {step.step_order} references unknown obs_id '{ref}'."
                    )
                if step.conclusion_tier in {"verified_fact", "deterministic_calc"} and (
                    obs.value is None or obs.tier == "unknown"
                ):
                    raise ValueError(
                        f"Reasoning step {step.step_order} cannot use missing or unknown observation '{ref}' "
                        f"to support '{step.conclusion_tier}'."
                    )
                step_timeframes.add(obs.timeframe)
                if obs.unit in {"%", "pp"}:
                    step_pct_pp_units.add(obs.unit)
                    if step.unit in {"%", "pp"} and obs.unit != step.unit:
                        raise ValueError(
                            f"Reasoning step {step.step_order} mixes unit '{step.unit}' with observation '{ref}' "
                            f"unit '{obs.unit}'."
                        )
                if obs.is_relative_performance or obs.unit in {"%", "pp"}:
                    step_rel_flags.add(obs.is_relative_performance)

            if len(step_pct_pp_units) > 1:
                raise ValueError(
                    f"Reasoning step {step.step_order} mixes '%' and 'pp' observations."
                )
            if len(step_rel_flags) > 1:
                raise ValueError(
                    f"Reasoning step {step.step_order} ambiguously combines absolute-return and "
                    "relative-performance observations."
                )
            if len(step_timeframes) > 1:
                raise ValueError(
                    f"Reasoning step {step.step_order} mixes incompatible timeframes {sorted(step_timeframes)}."
                )
            if step.timeframe is not None and step_timeframes and step.timeframe not in step_timeframes:
                raise ValueError(
                    f"Reasoning step {step.step_order} timeframe '{step.timeframe}' does not match "
                    f"referenced observation timeframe {sorted(step_timeframes)}."
                )
