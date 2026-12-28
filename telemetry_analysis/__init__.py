"""NAVGUARD M3.1 read-only telemetry dataset loader and schema validation."""

from telemetry_analysis.schema import (
    INTEGRITY_V2_1_SCHEMA,
    INTEGRITY_V2_SCHEMA,
    LEGACY_V1_SCHEMA,
    SCHEMA_PROFILES,
    SchemaProfile,
    SchemaValidationError,
    detect_schema,
    read_csv_header,
    validate_csv_header,
)

__all__ = [
    "INTEGRITY_V2_1_SCHEMA",
    "INTEGRITY_V2_SCHEMA",
    "LEGACY_V1_SCHEMA",
    "SCHEMA_PROFILES",
    "SchemaProfile",
    "SchemaValidationError",
    "TelemetryDataset",
    "detect_schema",
    "load_telemetry_csv",
    "read_csv_header",
    "validate_csv_header",
]


def __getattr__(name: str):
    # Lazy-load loader symbols so `python -m telemetry_analysis.loader`
    # does not trigger a runpy double-import RuntimeWarning.
    if name in ("TelemetryDataset", "load_telemetry_csv"):
        from telemetry_analysis import loader

        return getattr(loader, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
