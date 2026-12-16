"""Public exports for the Expert Financial Examples Registry (Stage 2C.2c)."""

from app.intelligence.examples.registry.loader import (
    clear_registry_cache,
    get_example_by_id,
    load_example_registry,
    query_examples,
)
from app.intelligence.examples.registry.models import (
    SUPPORTED_SCHEMA_COMPATIBILITY_VERSION,
    AccessMode,
    DiagnosticSeverity,
    ExampleDiagnostic,
    ExampleQuery,
    InvalidExampleRecord,
    LoadedExampleRecord,
    RegistryFatalError,
    RegistryLoadResult,
    RegistryManifest,
    RegistryManifestEntry,
)

__all__ = [
    "SUPPORTED_SCHEMA_COMPATIBILITY_VERSION",
    "AccessMode",
    "DiagnosticSeverity",
    "ExampleDiagnostic",
    "ExampleQuery",
    "InvalidExampleRecord",
    "LoadedExampleRecord",
    "RegistryFatalError",
    "RegistryLoadResult",
    "RegistryManifest",
    "RegistryManifestEntry",
    "clear_registry_cache",
    "get_example_by_id",
    "load_example_registry",
    "query_examples",
]
