"""Path safety, raw-byte SHA-256 integrity, and safe YAML parsing for the examples registry (Stage 2C.2b)."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path, PurePosixPath
from typing import Any

import yaml
from pydantic import Field

from app.intelligence.contracts.common import IntelligenceModel
from app.intelligence.examples.registry.models import ExampleDiagnostic, RegistryManifestEntry
from app.intelligence.examples.schema import ExampleCategory

_ALLOWED_EXTENSIONS = frozenset({".yaml", ".yml"})
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_ENCODED_PATH_TOKENS = ("%2e", "%2f", "%5c")


class EntryIntegrityResult(IntelligenceModel):
    """Structured result of path-safety, raw-byte integrity, and safe YAML checks for one entry."""

    is_valid: bool = Field(description="True only when path, hash, UTF-8, YAML, and category-dir checks pass.")
    normalized_path: str | None = Field(default=None, description="Normalized relative POSIX path under library/.")
    sha256: str | None = Field(default=None, description="Verified raw-byte SHA-256 hex digest.")
    parsed_data: dict[str, Any] | None = Field(default=None, description="Parsed YAML mapping if valid.")
    diagnostics: list[ExampleDiagnostic] = Field(
        default_factory=list,
        description="Entry-level diagnostics collected during integrity verification.",
    )


def _library_root() -> Path:
    """Return the fixed internal library root directory for the installed examples package."""
    return Path(__file__).resolve().parent.parent / "library"


def _make_diagnostic(
    *,
    code: str,
    message: str,
    example_id: str | None,
    path: str | None,
    details: dict[str, Any] | None = None,
) -> ExampleDiagnostic:
    return ExampleDiagnostic(
        code=code,
        severity="error",
        message=message,
        example_id=example_id,
        path=path,
        details=details or {},
    )


def validate_and_resolve_example_path(
    rel_path: str,
    *,
    example_id: str | None = None,
) -> tuple[Path | None, str | None, ExampleDiagnostic | None]:
    """Validate a manifest-relative example path and resolve it safely inside the fixed library root."""
    raw = rel_path.strip()
    if not raw:
        return None, None, _make_diagnostic(
            code="unsafe_path",
            message="Example path must not be empty.",
            example_id=example_id,
            path=rel_path,
        )

    if (
        "\\" in raw
        or "//" in raw
        or "\x00" in raw
        or _WINDOWS_DRIVE_RE.match(raw)
        or raw.startswith("/")
        or any(token in raw.lower() for token in _ENCODED_PATH_TOKENS)
    ):
        return None, None, _make_diagnostic(
            code="unsafe_path",
            message=(
                f"Example path '{rel_path}' must be a clean relative POSIX path without duplicate "
                "separators, null bytes, encoded traversal/separators, drive prefixes, or leading '/'."
            ),
            example_id=example_id,
            path=rel_path,
        )

    # Note: Path validation and subsequent read_bytes() are separate filesystem operations, so a local
    # TOCTOU race (including parent-directory symlink swaps) remains possible if the library tree is mutable.

    posix_path = PurePosixPath(raw)
    if posix_path.is_absolute() or not posix_path.parts or any(part in {"", ".", ".."} for part in posix_path.parts):
        return None, None, _make_diagnostic(
            code="unsafe_path",
            message=f"Example path '{rel_path}' contains invalid or traversal segments.",
            example_id=example_id,
            path=rel_path,
        )

    if posix_path.suffix.lower() not in _ALLOWED_EXTENSIONS:
        return None, None, _make_diagnostic(
            code="unsafe_path",
            message=f"Example path '{rel_path}' must use a .yaml or .yml extension.",
            example_id=example_id,
            path=rel_path,
        )

    root_resolved = _library_root().resolve()
    current = root_resolved
    for part in posix_path.parts:
        current = current / part
        if current.is_symlink():
            symlink_target = current.resolve(strict=False)
            if not symlink_target.is_relative_to(root_resolved):
                return None, None, _make_diagnostic(
                    code="unsafe_path",
                    message=f"Example path '{rel_path}' traverses a symlink escaping the library root.",
                    example_id=example_id,
                    path=rel_path,
                )

    resolved_candidate = (root_resolved / posix_path).resolve(strict=False)
    if not resolved_candidate.is_relative_to(root_resolved):
        return None, None, _make_diagnostic(
            code="unsafe_path",
            message=f"Example path '{rel_path}' resolves outside the library root.",
            example_id=example_id,
            path=rel_path,
        )

    return resolved_candidate, posix_path.as_posix(), None


def verify_raw_file_sha256(
    resolved_path: Path,
    expected_sha256: str,
    *,
    example_id: str | None = None,
    rel_path: str | None = None,
) -> tuple[bytes | None, str | None, ExampleDiagnostic | None]:
    """Read exact raw file bytes and verify SHA-256 digest before any decoding or parsing."""
    if not resolved_path.exists():
        return None, None, _make_diagnostic(
            code="missing_file",
            message=f"Registered example file does not exist: '{rel_path or resolved_path.name}'.",
            example_id=example_id,
            path=rel_path,
        )

    if not resolved_path.is_file():
        return None, None, _make_diagnostic(
            code="unsafe_path",
            message=f"Registered example path is not a regular file: '{rel_path or resolved_path.name}'.",
            example_id=example_id,
            path=rel_path,
        )

    try:
        raw_bytes = resolved_path.read_bytes()
    except OSError as exc:
        return None, None, _make_diagnostic(
            code="file_read_error",
            message=f"Failed to read example file '{rel_path or resolved_path.name}': {exc}.",
            example_id=example_id,
            path=rel_path,
        )

    actual_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    if actual_sha256 != expected_sha256:
        return None, actual_sha256, _make_diagnostic(
            code="hash_mismatch",
            message=f"SHA-256 mismatch for '{rel_path or resolved_path.name}'.",
            example_id=example_id,
            path=rel_path,
            details={"expected_sha256": expected_sha256, "actual_sha256": actual_sha256},
        )

    return raw_bytes, actual_sha256, None


def parse_example_yaml_bytes(
    raw_bytes: bytes,
    *,
    example_id: str | None = None,
    rel_path: str | None = None,
) -> tuple[dict[str, Any] | None, ExampleDiagnostic | None]:
    """Decode raw bytes as UTF-8 and parse safely as a YAML mapping."""
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        return None, _make_diagnostic(
            code="utf8_decode_error",
            message=f"UTF-8 decoding failed for '{rel_path or 'example'}': {exc}.",
            example_id=example_id,
            path=rel_path,
        )

    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return None, _make_diagnostic(
            code="yaml_parse_error",
            message=f"YAML parsing failed for '{rel_path or 'example'}': {exc}.",
            example_id=example_id,
            path=rel_path,
        )

    if parsed is None:
        return None, _make_diagnostic(
            code="empty_yaml_document",
            message=f"Example YAML file '{rel_path or 'example'}' is empty.",
            example_id=example_id,
            path=rel_path,
        )

    if not isinstance(parsed, dict):
        return None, _make_diagnostic(
            code="invalid_yaml_document",
            message=f"Example YAML file '{rel_path or 'example'}' must decode to a mapping.",
            example_id=example_id,
            path=rel_path,
            details={"decoded_type": type(parsed).__name__},
        )

    return parsed, None


def validate_category_directory_consistency(
    normalized_rel_path: str,
    parsed_data: dict[str, Any],
    *,
    example_id: str | None = None,
) -> ExampleDiagnostic | None:
    """Verify the first directory component matches a valid Stage 2C.1 ExampleCategory in the YAML."""
    parts = PurePosixPath(normalized_rel_path).parts
    if len(parts) < 2:
        return _make_diagnostic(
            code="category_path_mismatch",
            message=f"Example path '{normalized_rel_path}' must reside inside a category subdirectory.",
            example_id=example_id,
            path=normalized_rel_path,
        )

    path_category = parts[0]
    raw_category = parsed_data.get("category")
    if not isinstance(raw_category, str):
        return _make_diagnostic(
            code="category_path_mismatch",
            message="YAML category must be a valid ExampleCategory string.",
            example_id=example_id,
            path=normalized_rel_path,
            details={"path_category": path_category, "yaml_category": raw_category},
        )
    try:
        parsed_category = ExampleCategory(raw_category)
    except ValueError:
        return _make_diagnostic(
            code="category_path_mismatch",
            message=f"YAML category '{raw_category}' is not a valid ExampleCategory.",
            example_id=example_id,
            path=normalized_rel_path,
            details={"path_category": path_category, "yaml_category": raw_category},
        )

    if parsed_category.value != path_category:
        return _make_diagnostic(
            code="category_path_mismatch",
            message=(
                f"Category directory '{path_category}' does not match YAML category '{parsed_category.value}'."
            ),
            example_id=example_id,
            path=normalized_rel_path,
            details={"path_category": path_category, "yaml_category": parsed_category.value},
        )

    return None


def verify_and_parse_example_entry(entry: RegistryManifestEntry) -> EntryIntegrityResult:
    """Run path-safety, raw-byte SHA-256, UTF-8/YAML parsing, and category-directory checks for an entry."""
    resolved_path, normalized_path, path_diag = validate_and_resolve_example_path(
        entry.path,
        example_id=entry.example_id,
    )
    if path_diag is not None or resolved_path is None or normalized_path is None:
        return EntryIntegrityResult(
            is_valid=False,
            diagnostics=[path_diag] if path_diag is not None else [],
        )

    raw_bytes, actual_sha256, hash_diag = verify_raw_file_sha256(
        resolved_path,
        entry.sha256,
        example_id=entry.example_id,
        rel_path=normalized_path,
    )
    if hash_diag is not None or raw_bytes is None:
        return EntryIntegrityResult(
            is_valid=False,
            normalized_path=normalized_path,
            sha256=actual_sha256,
            diagnostics=[hash_diag] if hash_diag is not None else [],
        )

    parsed_data, parse_diag = parse_example_yaml_bytes(
        raw_bytes,
        example_id=entry.example_id,
        rel_path=normalized_path,
    )
    if parse_diag is not None or parsed_data is None:
        return EntryIntegrityResult(
            is_valid=False,
            normalized_path=normalized_path,
            sha256=actual_sha256,
            diagnostics=[parse_diag] if parse_diag is not None else [],
        )

    cat_diag = validate_category_directory_consistency(
        normalized_path,
        parsed_data,
        example_id=entry.example_id,
    )
    if cat_diag is not None:
        return EntryIntegrityResult(
            is_valid=False,
            normalized_path=normalized_path,
            sha256=actual_sha256,
            parsed_data=parsed_data,
            diagnostics=[cat_diag],
        )

    return EntryIntegrityResult(
        is_valid=True,
        normalized_path=normalized_path,
        sha256=actual_sha256,
        parsed_data=parsed_data,
        diagnostics=[],
    )
