"""Manifest-driven loader, deterministic query engine, and deep-copy cache for the examples registry (Stage 2C.2c)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path, PurePosixPath

import yaml
from pydantic import ValidationError

from app.intelligence.examples.registry.integrity import verify_and_parse_example_entry
from app.intelligence.examples.registry.models import (
    AccessMode,
    ExampleDiagnostic,
    ExampleQuery,
    InvalidExampleRecord,
    LoadedExampleRecord,
    RegistryFatalError,
    RegistryLoadResult,
    RegistryManifest,
    RegistryManifestEntry,
)
from app.intelligence.examples.schema import ExampleLifecycleStatus, FinancialExample


def _manifest_path() -> Path:
    """Return the fixed package-derived path to manifest.yaml."""
    return Path(__file__).resolve().parent / "manifest.yaml"


def _parse_semver(version: str) -> tuple[int, int, int]:
    major, minor, patch = version.split(".")
    return int(major), int(minor), int(patch)


def _is_schema_version_compatible(example_schema_version: str, manifest_schema_version: str) -> bool:
    """Accept same major version and example minor <= manifest minor (patch differences accepted)."""
    e_major, e_minor, _ = _parse_semver(example_schema_version)
    m_major, m_minor, _ = _parse_semver(manifest_schema_version)
    return e_major == m_major and e_minor <= m_minor


def _fatal_error(
    *,
    code: str,
    message: str,
    example_id: str | None = None,
    path: str | None = None,
    details: dict | None = None,
) -> RegistryFatalError:
    diag = ExampleDiagnostic(
        code=code,
        severity="fatal",
        message=message,
        example_id=example_id,
        path=path,
        details=details or {},
    )
    return RegistryFatalError(message, diagnostics=[diag])


def _load_and_validate_manifest(manifest_file: Path) -> RegistryManifest:
    if not manifest_file.exists() or not manifest_file.is_file():
        raise _fatal_error(
            code="manifest_missing",
            message=f"Registry manifest does not exist: '{manifest_file.name}'.",
            path=manifest_file.name,
        )

    try:
        raw_bytes = manifest_file.read_bytes()
        text = raw_bytes.decode("utf-8")
        parsed = yaml.safe_load(text)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise _fatal_error(
            code="manifest_parse_error",
            message=f"Failed to read or parse registry manifest: {exc}.",
            path=manifest_file.name,
        ) from exc

    if not isinstance(parsed, dict):
        raise _fatal_error(
            code="manifest_schema_error",
            message="Registry manifest must decode to a YAML mapping.",
            path=manifest_file.name,
        )

    try:
        manifest = RegistryManifest.model_validate(parsed)
    except ValidationError as exc:
        raise _fatal_error(
            code="manifest_schema_error",
            message=f"Registry manifest failed schema validation: {exc.error_count()} error(s).",
            path=manifest_file.name,
            details={"errors": exc.errors(include_url=False)},
        ) from exc

    seen_ids: set[str] = set()
    seen_paths: set[str] = set()
    for entry in manifest.entries:
        if entry.example_id in seen_ids:
            raise _fatal_error(
                code="duplicate_example_id",
                message=f"Duplicate example_id '{entry.example_id}' in registry manifest.",
                example_id=entry.example_id,
                path=entry.path,
            )
        seen_ids.add(entry.example_id)

        norm_path = PurePosixPath(entry.path.strip()).as_posix()
        if norm_path in seen_paths:
            raise _fatal_error(
                code="duplicate_path",
                message=f"Duplicate path '{norm_path}' in registry manifest.",
                example_id=entry.example_id,
                path=norm_path,
            )
        seen_paths.add(norm_path)

    return manifest


def _validate_manifest_pins(
    entry: RegistryManifestEntry,
    example: FinancialExample,
    normalized_path: str,
    manifest_schema_version: str,
) -> list[ExampleDiagnostic]:
    diagnostics: list[ExampleDiagnostic] = []

    if example.example_id != entry.example_id:
        diagnostics.append(
            ExampleDiagnostic(
                code="identity_mismatch",
                severity="error",
                message=(
                    f"YAML example_id '{example.example_id}' does not match "
                    f"manifest example_id '{entry.example_id}'."
                ),
                example_id=entry.example_id,
                path=normalized_path,
                details={"manifest_example_id": entry.example_id, "yaml_example_id": example.example_id},
            )
        )

    if example.governance.content_version != entry.expected_content_version:
        diagnostics.append(
            ExampleDiagnostic(
                code="version_mismatch",
                severity="error",
                message=(
                    f"YAML content_version '{example.governance.content_version}' does not match "
                    f"manifest expected_content_version '{entry.expected_content_version}'."
                ),
                example_id=entry.example_id,
                path=normalized_path,
                details={
                    "expected_content_version": entry.expected_content_version,
                    "yaml_content_version": example.governance.content_version,
                },
            )
        )

    if example.governance.lifecycle_status != entry.expected_lifecycle_status:
        diagnostics.append(
            ExampleDiagnostic(
                code="lifecycle_mismatch",
                severity="error",
                message=(
                    f"YAML lifecycle_status '{example.governance.lifecycle_status.value}' does not match "
                    f"manifest expected_lifecycle_status '{entry.expected_lifecycle_status.value}'."
                ),
                example_id=entry.example_id,
                path=normalized_path,
                details={
                    "expected_lifecycle_status": entry.expected_lifecycle_status.value,
                    "yaml_lifecycle_status": example.governance.lifecycle_status.value,
                },
            )
        )

    if not _is_schema_version_compatible(example.governance.schema_version, manifest_schema_version):
        diagnostics.append(
            ExampleDiagnostic(
                code="unsupported_schema_version",
                severity="error",
                message=(
                    f"Example schema_version '{example.governance.schema_version}' is incompatible "
                    f"with manifest schema_compatibility_version '{manifest_schema_version}'."
                ),
                example_id=entry.example_id,
                path=normalized_path,
                details={
                    "example_schema_version": example.governance.schema_version,
                    "manifest_schema_version": manifest_schema_version,
                },
            )
        )

    return diagnostics


def _process_entry(
    entry: RegistryManifestEntry,
    manifest_schema_version: str,
) -> LoadedExampleRecord | InvalidExampleRecord:
    integrity_result = verify_and_parse_example_entry(entry)
    if (
        not integrity_result.is_valid
        or integrity_result.parsed_data is None
        or integrity_result.normalized_path is None
        or integrity_result.sha256 is None
    ):
        return InvalidExampleRecord(
            example_id=entry.example_id,
            path=integrity_result.normalized_path or entry.path,
            enabled=entry.enabled,
            diagnostics=integrity_result.diagnostics,
        )

    norm_path = integrity_result.normalized_path
    try:
        example = FinancialExample.model_validate(integrity_result.parsed_data)
    except ValidationError as exc:
        return InvalidExampleRecord(
            example_id=entry.example_id,
            path=norm_path,
            enabled=entry.enabled,
            diagnostics=[
                ExampleDiagnostic(
                    code="schema_validation_error",
                    severity="error",
                    message=f"Example '{entry.example_id}' failed FinancialExample schema validation.",
                    example_id=entry.example_id,
                    path=norm_path,
                    details={
                        "error_count": exc.error_count(),
                        "errors": exc.errors(include_url=False),
                    },
                )
            ],
        )

    pin_diagnostics = _validate_manifest_pins(
        entry,
        example,
        norm_path,
        manifest_schema_version,
    )
    if pin_diagnostics:
        return InvalidExampleRecord(
            example_id=entry.example_id,
            path=norm_path,
            enabled=entry.enabled,
            diagnostics=pin_diagnostics,
        )

    return LoadedExampleRecord(
        example_id=example.example_id,
        path=norm_path,
        sha256=integrity_result.sha256,
        enabled=entry.enabled,
        example=example,
    )


@lru_cache(maxsize=1)
def _load_registry_cached() -> RegistryLoadResult:
    manifest = _load_and_validate_manifest(_manifest_path())
    valid_entries: list[LoadedExampleRecord] = []
    invalid_entries: list[InvalidExampleRecord] = []
    diagnostics: list[ExampleDiagnostic] = []

    for entry in sorted(manifest.entries, key=lambda item: item.example_id):
        outcome = _process_entry(entry, manifest.schema_compatibility_version)
        if isinstance(outcome, LoadedExampleRecord):
            valid_entries.append(outcome)
        else:
            invalid_entries.append(outcome)
            diagnostics.extend(outcome.diagnostics)

    valid_entries.sort(key=lambda rec: (rec.example.category.value, rec.example_id))
    invalid_entries.sort(key=lambda rec: (rec.example_id or "", rec.path or ""))

    return RegistryLoadResult(
        registry_id=manifest.registry_id,
        manifest_version=manifest.manifest_version,
        schema_compatibility_version=manifest.schema_compatibility_version,
        valid_entries=valid_entries,
        invalid_entries=invalid_entries,
        diagnostics=diagnostics,
    )


def clear_registry_cache() -> None:
    """Clear the cached in-memory registry result without altering any source files."""
    _load_registry_cached.cache_clear()


def _is_production_eligible(record: LoadedExampleRecord) -> bool:
    return record.enabled and record.example.governance.lifecycle_status == ExampleLifecycleStatus.APPROVED


def load_example_registry(*, access_mode: AccessMode = "production") -> RegistryLoadResult:
    """Load the Expert Financial Examples Registry and return a defensive deep copy."""
    cached = _load_registry_cached()
    if access_mode == "administrative":
        return cached.model_copy(deep=True)

    return RegistryLoadResult(
        registry_id=cached.registry_id,
        manifest_version=cached.manifest_version,
        schema_compatibility_version=cached.schema_compatibility_version,
        valid_entries=[rec.model_copy(deep=True) for rec in cached.valid_entries if _is_production_eligible(rec)],
        invalid_entries=[],
        diagnostics=[diag.model_copy(deep=True) for diag in cached.diagnostics],
    )


def _matches_query(record: LoadedExampleRecord, query: ExampleQuery) -> bool:
    ex = record.example
    app = ex.applicability

    if query.example_ids is not None and record.example_id not in query.example_ids:
        return False
    if query.categories is not None and ex.category not in query.categories:
        return False
    if query.subcategories is not None and (ex.subcategory is None or ex.subcategory not in query.subcategories):
        return False
    if query.capabilities is not None and not (set(app.capabilities) & set(query.capabilities)):
        return False
    if query.markets is not None and not (set(app.markets) & set(query.markets)):
        return False
    if query.asset_classes is not None and not (set(app.asset_classes) & set(query.asset_classes)):
        return False
    if query.instruments is not None and not (set(app.instruments) & set(query.instruments)):
        return False
    if query.scenario_types is not None and app.scenario_type not in query.scenario_types:
        return False
    if query.polarities is not None and ex.polarity not in query.polarities:
        return False
    if query.lifecycle_statuses is not None and ex.governance.lifecycle_status not in query.lifecycle_statuses:
        return False
    return True


def query_examples(
    query: ExampleQuery | None = None,
    *,
    access_mode: AccessMode = "production",
) -> list[LoadedExampleRecord]:
    """Query loaded examples deterministically with access-mode enforcement and deep-copy isolation."""
    effective_query = query or ExampleQuery()
    effective_query.validate_for_access_mode(access_mode)

    cached = _load_registry_cached()
    pool = (
        cached.valid_entries
        if access_mode == "administrative"
        else [rec for rec in cached.valid_entries if _is_production_eligible(rec)]
    )

    matched = [rec for rec in pool if _matches_query(rec, effective_query)]
    matched.sort(key=lambda rec: (rec.example.category.value, rec.example_id))
    return [rec.model_copy(deep=True) for rec in matched]


def get_example_by_id(
    example_id: str,
    *,
    access_mode: AccessMode = "production",
) -> LoadedExampleRecord | None:
    """Retrieve a single example by ID under the specified access mode."""
    matches = query_examples(ExampleQuery(example_ids=[example_id]), access_mode=access_mode)
    return matches[0] if matches else None
