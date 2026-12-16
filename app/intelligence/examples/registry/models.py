"""Registry contracts, manifest schema, diagnostics, and query models (Stage 2C.2a)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, field_validator

from app.intelligence.contracts.common import IntelligenceModel, SupportedAssetClass
from app.intelligence.examples.schema import (
    ExampleCategory,
    ExampleLifecycleStatus,
    ExampleMarket,
    ExamplePolarity,
    ExampleScenarioType,
    FinancialExample,
)

SUPPORTED_SCHEMA_COMPATIBILITY_VERSION = "1.0.0"

AccessMode = Literal["administrative", "production"]
DiagnosticSeverity = Literal["fatal", "error", "warning"]

_SEMVER_PATTERN = r"^\d+\.\d+\.\d+$"
_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_IDENTIFIER_PATTERN = r"^[a-z0-9][a-z0-9._-]*$"


class RegistryFatalError(Exception):
    """Raised when a fatal registry or manifest invariant fails."""

    def __init__(self, message: str, *, diagnostics: list[ExampleDiagnostic] | None = None) -> None:
        super().__init__(message)
        self.diagnostics: list[ExampleDiagnostic] = list(diagnostics or [])


class RegistryManifestEntry(IntelligenceModel):
    """Single example registration entry in manifest.yaml."""

    example_id: str = Field(
        min_length=1,
        pattern=_IDENTIFIER_PATTERN,
        description="Expected example_id; must match the referenced YAML FinancialExample.example_id.",
    )
    path: str = Field(
        min_length=1,
        description="Relative POSIX path to the example YAML file under the library root.",
    )
    expected_content_version: str = Field(
        pattern=_SEMVER_PATTERN,
        description="Pinned content SemVer; must match governance.content_version in the YAML.",
    )
    expected_lifecycle_status: ExampleLifecycleStatus = Field(
        description="Pinned lifecycle status; must match governance.lifecycle_status in the YAML.",
    )
    enabled: bool = Field(
        default=True,
        description="Registry-level enablement flag; disabled entries are excluded in production mode.",
    )
    sha256: str = Field(
        pattern=_SHA256_PATTERN,
        description="Expected lowercase 64-character SHA-256 hex digest of the raw YAML file bytes.",
    )


class RegistryManifest(IntelligenceModel):
    """Authoritative manifest contract for the Expert Financial Examples Registry."""

    registry_id: str = Field(
        min_length=1,
        pattern=_IDENTIFIER_PATTERN,
        description="Stable registry identifier.",
    )
    manifest_version: str = Field(
        pattern=_SEMVER_PATTERN,
        description="Manifest SemVer; bumps on membership, enablement, or pin changes.",
    )
    schema_compatibility_version: str = Field(
        pattern=_SEMVER_PATTERN,
        description="Stage 2C.1 schema SemVer supported by this manifest.",
    )
    entries: list[RegistryManifestEntry] = Field(
        default_factory=list,
        description="Registered example entries; an empty list represents a valid empty registry.",
    )

    @field_validator("schema_compatibility_version")
    @classmethod
    def _validate_schema_compatibility_version(cls, value: str) -> str:
        if value != SUPPORTED_SCHEMA_COMPATIBILITY_VERSION:
            raise ValueError(
                f"Unsupported manifest schema_compatibility_version '{value}'; "
                f"expected '{SUPPORTED_SCHEMA_COMPATIBILITY_VERSION}'."
            )
        return value


class ExampleDiagnostic(IntelligenceModel):
    """Structured diagnostic emitted during registry or example validation."""

    code: str = Field(min_length=1, description="Machine-readable diagnostic code.")
    severity: DiagnosticSeverity = Field(description="Diagnostic severity level.")
    message: str = Field(min_length=1, description="Human-readable diagnostic description.")
    example_id: str | None = Field(default=None, description="Associated example_id if known.")
    path: str | None = Field(default=None, description="Associated relative YAML path if known.")
    details: dict[str, Any] = Field(default_factory=dict, description="Structured diagnostic context.")


class LoadedExampleRecord(IntelligenceModel):
    """Validated example entry loaded from the registry."""

    example_id: str = Field(min_length=1, pattern=_IDENTIFIER_PATTERN, description="Validated example ID.")
    path: str = Field(min_length=1, description="Normalized relative POSIX path under the library root.")
    sha256: str = Field(pattern=_SHA256_PATTERN, description="Verified raw-byte SHA-256 hex digest.")
    enabled: bool = Field(default=True, description="Registry-level enablement state.")
    example: FinancialExample = Field(description="Validated Stage 2C.1 FinancialExample payload.")


class InvalidExampleRecord(IntelligenceModel):
    """Isolated invalid registry entry preserved with diagnostics."""

    example_id: str | None = Field(default=None, description="Manifest or YAML example_id if available.")
    path: str | None = Field(default=None, description="Manifest path if available.")
    enabled: bool | None = Field(default=None, description="Manifest enabled flag if available.")
    diagnostics: list[ExampleDiagnostic] = Field(
        min_length=1,
        description="Validation or integrity diagnostics explaining why the entry is invalid.",
    )


class RegistryLoadResult(IntelligenceModel):
    """Complete result of loading the Expert Financial Examples Registry."""

    registry_id: str = Field(min_length=1, description="Loaded registry identifier.")
    manifest_version: str = Field(pattern=_SEMVER_PATTERN, description="Loaded manifest SemVer.")
    schema_compatibility_version: str = Field(
        pattern=_SEMVER_PATTERN,
        description="Manifest schema compatibility SemVer.",
    )
    valid_entries: list[LoadedExampleRecord] = Field(
        default_factory=list,
        description="All examples that passed manifest, integrity, and Stage 2C.1 schema validation.",
    )
    invalid_entries: list[InvalidExampleRecord] = Field(
        default_factory=list,
        description="Entries that failed validation or integrity checks; never silently discarded.",
    )
    diagnostics: list[ExampleDiagnostic] = Field(
        default_factory=list,
        description="All registry-level and entry-level diagnostics collected during loading.",
    )


class ExampleQuery(IntelligenceModel):
    """Deterministic filter contract for querying loaded examples.

    Filter semantics:
    - AND across different filter dimensions.
    - OR within each list-valued filter dimension.
    - ``None`` means no restriction on that dimension.
    - An empty list (``[]``) matches nothing on that dimension.
    - Scalar applicability fields use equality; list-valued applicability fields use intersection.
    """

    example_ids: list[str] | None = Field(default=None, description="Filter by exact example IDs.")
    categories: list[ExampleCategory] | None = Field(default=None, description="Filter by ExampleCategory.")
    subcategories: list[str] | None = Field(default=None, description="Filter by subcategory.")
    capabilities: list[str] | None = Field(default=None, description="Filter by applicability.capabilities intersection.")
    markets: list[ExampleMarket] | None = Field(default=None, description="Filter by applicability.markets intersection.")
    asset_classes: list[SupportedAssetClass] | None = Field(
        default=None,
        description="Filter by applicability.asset_classes intersection.",
    )
    instruments: list[str] | None = Field(default=None, description="Filter by applicability.instruments intersection.")
    scenario_types: list[ExampleScenarioType] | None = Field(
        default=None,
        description="Filter by applicability.scenario_type.",
    )
    polarities: list[ExamplePolarity] | None = Field(default=None, description="Filter by ExamplePolarity.")
    lifecycle_statuses: list[ExampleLifecycleStatus] | None = Field(
        default=None,
        description="Filter by governance.lifecycle_status (subject to AccessMode).",
    )

    def validate_for_access_mode(self, access_mode: AccessMode) -> None:
        """Validate lifecycle filter constraints for the requested access mode."""
        if access_mode != "production" or self.lifecycle_statuses is None:
            return
        disallowed = [
            status.value
            for status in self.lifecycle_statuses
            if status != ExampleLifecycleStatus.APPROVED
        ]
        if disallowed:
            raise ValueError(
                f"Production queries cannot request non-approved lifecycle statuses: {disallowed}."
            )
