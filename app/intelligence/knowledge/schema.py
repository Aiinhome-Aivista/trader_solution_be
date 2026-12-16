"""Pydantic v2 schemas and governance validators for the TradientX Financial Knowledge Base."""
from datetime import UTC, date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

VerificationStatus = Literal[
    "verified_authoritative",
    "internal_policy",
    "unverified",
    "requires_authoritative_verification",
]

KnowledgeCategory = Literal[
    "market_structure",
    "market_breadth",
    "sector_analysis",
    "relative_strength",
    "volatility",
    "macroeconomics",
    "financial_ratios",
    "market_profile",
    "market_indices",
    "market_conventions",
    "asset_class",
    "methodology",
    "glossary",
]

PriorityLevel = Literal["mandatory", "recommended", "optional"]


class SourceReference(BaseModel):
    source_id: str = Field(min_length=2, max_length=80)
    source_type: Literal["exchange_methodology", "regulatory", "internal_policy", "academic_standard", "provider_spec"]
    title: str = Field(min_length=2, max_length=200)
    reference: str | None = Field(default=None, max_length=240)
    url: str | None = Field(default=None, max_length=300)


class KnowledgeMetadata(BaseModel):
    knowledge_id: str = Field(min_length=3, max_length=100, pattern=r"^[a-z0-9._-]+$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    category: KnowledgeCategory
    applicable_markets: list[str] = Field(min_length=1)
    applicable_asset_classes: list[str] = Field(min_length=1)
    source_provenance: list[SourceReference] = Field(min_length=1)
    last_reviewed: date
    verification_status: VerificationStatus
    priority: PriorityLevel = "recommended"
    precedence_level: int = Field(default=10, ge=1, le=100)

    def is_stale(self, *, reference_date: date | None = None, max_age_days: int = 180) -> bool:
        ref = reference_date or datetime.now(UTC).date()
        return (ref - self.last_reviewed).days > max_age_days


class RuleItem(BaseModel):
    rule_id: str = Field(min_length=2, max_length=80)
    statement: str = Field(min_length=5, max_length=600)
    rationale: str | None = Field(default=None, max_length=400)
    overrides: str | None = Field(default=None, max_length=100)


class ConceptContent(BaseModel):
    title: str = Field(min_length=2, max_length=120)
    summary: str = Field(min_length=5, max_length=500)
    rules: list[RuleItem] = Field(min_length=1)
    prohibited_inferences: list[str] = Field(default_factory=list)


class MarketProfileContent(BaseModel):
    country: str = Field(min_length=2, max_length=10)
    currency: str = Field(min_length=3, max_length=10)
    timezone: str = Field(min_length=3, max_length=60)
    exchanges: list[str] = Field(min_length=1)
    trading_hours_local: str = Field(min_length=3, max_length=120)
    macro_indicators: list[str] = Field(default_factory=list)
    conventions: list[RuleItem] = Field(default_factory=list)


class IndexSpec(BaseModel):
    canonical_id: str = Field(min_length=2, max_length=60)
    provider_symbol: str | None = Field(default=None, max_length=30)
    symbol_verified: bool = False
    display_name: str = Field(min_length=2, max_length=100)
    default_benchmark: str | None = Field(default=None, max_length=60)
    peer_benchmarks: list[str] = Field(default_factory=list)
    contextual_benchmarks: list[str] = Field(default_factory=list)
    weighting_methodology: str = Field(min_length=3, max_length=160)
    expected_constituent_count: int | None = Field(default=None, ge=1, le=5000)
    constituent_count_note: str = Field(min_length=5, max_length=300)
    effective_date: str | None = Field(default=None, max_length=40)
    timezone: str = Field(min_length=3, max_length=60)
    trading_session: str = Field(min_length=3, max_length=120)
    sector_structure: str = Field(min_length=3, max_length=200)
    analytical_considerations: list[str] = Field(default_factory=list)
    interpretation_limitations: list[str] = Field(default_factory=list)
    verification_status: VerificationStatus
    source_provenance: list[SourceReference] = Field(min_length=1)


class MarketIndicesContent(BaseModel):
    country: str = Field(min_length=2, max_length=10)
    indices: list[IndexSpec] = Field(min_length=1)


class MarketConventionsContent(BaseModel):
    country: str = Field(min_length=2, max_length=10)
    rules: list[RuleItem] = Field(min_length=1)
    subgroups: dict[str, list[str]] = Field(default_factory=dict)


class AssetClassContent(BaseModel):
    asset_class_id: str = Field(min_length=2, max_length=40)
    display_name: str = Field(min_length=2, max_length=80)
    pricing_conventions: list[str] = Field(min_length=1)
    liquidity_measures: list[str] = Field(min_length=1)
    key_risks: list[str] = Field(min_length=1)
    missing_data_rules: list[str] = Field(min_length=1)
    prohibited_inferences: list[str] = Field(min_length=1)


class MethodologyContent(BaseModel):
    title: str = Field(min_length=2, max_length=120)
    rules: list[RuleItem] = Field(min_length=1)
    prohibited_inferences: list[str] = Field(default_factory=list)


class GlossaryEntry(BaseModel):
    term: str = Field(min_length=1, max_length=80)
    definition: str = Field(min_length=5, max_length=400)
    unit: str | None = Field(default=None, max_length=40)
    disambiguation: str | None = Field(default=None, max_length=300)


class GlossaryContent(BaseModel):
    entries: list[GlossaryEntry] = Field(min_length=1)


KnowledgeContent = (
    ConceptContent
    | MarketProfileContent
    | MarketIndicesContent
    | MarketConventionsContent
    | AssetClassContent
    | MethodologyContent
    | GlossaryContent
)


class KnowledgeDocument(BaseModel):
    metadata: KnowledgeMetadata
    content: dict

    @field_validator("content")
    @classmethod
    def _validate_non_empty_content(cls, v: dict) -> dict:
        if not v:
            raise ValueError("content must not be empty")
        return v

    @model_validator(mode="after")
    def _validate_typed_content(self) -> "KnowledgeDocument":
        cat = self.metadata.category
        model_map: dict[str, type[BaseModel]] = {
            "market_structure": ConceptContent,
            "market_breadth": ConceptContent,
            "sector_analysis": ConceptContent,
            "relative_strength": ConceptContent,
            "volatility": ConceptContent,
            "macroeconomics": ConceptContent,
            "financial_ratios": ConceptContent,
            "market_profile": MarketProfileContent,
            "market_indices": MarketIndicesContent,
            "market_conventions": MarketConventionsContent,
            "asset_class": AssetClassContent,
            "methodology": MethodologyContent,
            "glossary": GlossaryContent,
        }
        model_cls = model_map[cat]
        validated = model_cls.model_validate(self.content)
        self.content = validated.model_dump()
        return self


class CapabilityBinding(BaseModel):
    required_ids: list[str] = Field(default_factory=list)
    optional_ids: list[str] = Field(default_factory=list)
    default_max_tokens_budget: int = Field(default=1200, ge=100, le=8000)


class RegistryConfig(BaseModel):
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    capabilities: dict[str, CapabilityBinding]
