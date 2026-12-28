"""Read-only Pandas loader and CLI for validated NAVGUARD telemetry CSV datasets."""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from telemetry_analysis.schema import (
    SchemaProfile,
    SchemaValidationError,
    validate_csv_header,
)

_BOOL_MAP = {
    "true": True,
    "false": False,
}

# Exact nullable integer dtypes and valid integer bounds per MAVLink/collector field
# definition, avoiding float64 precision loss (> 2^53) on timestamps and counters.
INTEGER_COLUMN_SPECS: dict[str, tuple[str, int, int]] = {
    "received_mono_ns": ("UInt64", 0, (1 << 64) - 1),
    "src_system": ("UInt8", 0, (1 << 8) - 1),
    "src_component": ("UInt8", 0, (1 << 8) - 1),
    "time_usec": ("UInt64", 0, (1 << 64) - 1),
    "time_boot_ms": ("UInt32", 0, (1 << 32) - 1),
    "gps_fix_type": ("UInt8", 0, (1 << 8) - 1),
    "satellites_visible": ("UInt8", 0, (1 << 8) - 1),
    "imu_fields_updated": ("UInt16", 0, (1 << 16) - 1),
    "hb_type": ("UInt8", 0, (1 << 8) - 1),
    "hb_autopilot": ("UInt8", 0, (1 << 8) - 1),
    "hb_base_mode": ("UInt8", 0, (1 << 8) - 1),
    "hb_custom_mode": ("UInt32", 0, (1 << 32) - 1),
    "hb_px4_main_mode": ("UInt8", 0, (1 << 8) - 1),
    "hb_px4_sub_mode": ("UInt8", 0, (1 << 8) - 1),
    "hb_system_status": ("UInt8", 0, (1 << 8) - 1),
    "hb_mavlink_version": ("UInt8", 0, (1 << 8) - 1),
    "est_flags": ("UInt16", 0, (1 << 16) - 1),
    "sys_sensors_present": ("UInt32", 0, (1 << 32) - 1),
    "sys_sensors_enabled": ("UInt32", 0, (1 << 32) - 1),
    "sys_sensors_health": ("UInt32", 0, (1 << 32) - 1),
    "sys_sensors_present_extended": ("UInt32", 0, (1 << 32) - 1),
    "sys_sensors_enabled_extended": ("UInt32", 0, (1 << 32) - 1),
    "sys_sensors_health_extended": ("UInt32", 0, (1 << 32) - 1),
    "sys_battery_remaining_pct": ("Int8", -(1 << 7), (1 << 7) - 1),
    "sys_errors_comm": ("UInt16", 0, (1 << 16) - 1),
}


@dataclass(frozen=True)
class TelemetryDataset:
    """Loaded, schema-validated telemetry dataset and read-only metadata."""

    dataframe: pd.DataFrame
    schema_version: str
    schema_profile: SchemaProfile
    source_path: Path
    metadata: dict[str, Any]


def _parse_integer_column(
    raw_series: pd.Series, dtype: str, min_val: int, max_val: int
) -> tuple[pd.Series, int]:
    """Parse raw strings directly to nullable integers without float64 intermediate loss."""
    values: list[Any] = []
    invalid_count = 0

    for raw in raw_series:
        if pd.isna(raw):
            values.append(pd.NA)
            continue
        token = raw.strip()
        if token == "":
            values.append(pd.NA)
            continue
        try:
            parsed_int = int(token, 10)
        except ValueError:
            values.append(pd.NA)
            invalid_count += 1
            continue
        if parsed_int < min_val or parsed_int > max_val:
            values.append(pd.NA)
            invalid_count += 1
            continue
        values.append(parsed_int)

    return pd.Series(values, index=raw_series.index, dtype=dtype), invalid_count


def _parse_float_column(raw_series: pd.Series) -> tuple[pd.Series, int]:
    """Convert raw string series to float64 while counting invalid non-missing tokens."""
    stripped = raw_series.str.strip()
    was_present = raw_series.notna() & (stripped != "")
    parsed = pd.to_numeric(stripped, errors="coerce").astype("float64")
    parsed = parsed.replace([np.inf, -np.inf], np.nan)
    invalid_count = int((was_present & parsed.isna()).sum())
    return parsed, invalid_count


def _parse_boolean_column(raw_series: pd.Series) -> tuple[pd.Series, int]:
    """Convert raw string series to nullable boolean while preserving missing values."""
    stripped = raw_series.str.strip()
    was_present = raw_series.notna() & (stripped != "")
    mapped = stripped.str.lower().map(_BOOL_MAP).astype("boolean")
    invalid_count = int((was_present & mapped.isna()).sum())
    return mapped, invalid_count


def load_telemetry_csv(csv_path: str | os.PathLike[str]) -> TelemetryDataset:
    """Validate header and load a NAVGUARD telemetry CSV without modifying the source file."""
    path = Path(csv_path)
    profile = validate_csv_header(path)

    # Read raw cells as strings first so invalid numeric/boolean tokens cannot be
    # silently coerced into valid-looking numbers or replaced with zeros.
    raw_df = pd.read_csv(
        path,
        dtype=str,
        keep_default_na=True,
        na_filter=True,
    )

    if tuple(raw_df.columns) != profile.columns:
        raise SchemaValidationError(
            f"Loaded DataFrame columns do not match schema '{profile.version}'.",
            path=path,
            header=list(raw_df.columns),
        )

    parsed_columns: dict[str, pd.Series] = {}
    invalid_numeric_count = 0
    invalid_boolean_count = 0

    for col in profile.columns:
        raw_col = raw_df[col]
        if col in profile.string_columns:
            parsed_columns[col] = raw_col
        elif col in profile.boolean_columns:
            parsed_col, bad_count = _parse_boolean_column(raw_col)
            parsed_columns[col] = parsed_col
            invalid_boolean_count += bad_count
        elif col in INTEGER_COLUMN_SPECS:
            int_dtype, min_val, max_val = INTEGER_COLUMN_SPECS[col]
            parsed_col, bad_count = _parse_integer_column(
                raw_col, int_dtype, min_val, max_val
            )
            parsed_columns[col] = parsed_col
            invalid_numeric_count += bad_count
        else:
            parsed_col, bad_count = _parse_float_column(raw_col)
            parsed_columns[col] = parsed_col
            invalid_numeric_count += bad_count

    df = pd.DataFrame(parsed_columns, columns=list(profile.columns))
    missing_value_count = int(df.isna().sum().sum())

    metadata: dict[str, Any] = {
        "num_records": int(len(df)),
        "num_columns": int(len(df.columns)),
        "schema_version": profile.version,
        "schema_description": profile.description,
        "column_validation_status": "VALID",
        "missing_value_count": missing_value_count,
        "invalid_numeric_count": invalid_numeric_count,
        "invalid_boolean_count": invalid_boolean_count,
        "columns": profile.columns,
        "timestamp_domains": dict(profile.timestamp_domains),
    }

    return TelemetryDataset(
        dataframe=df,
        schema_version=profile.version,
        schema_profile=profile,
        source_path=path,
        metadata=metadata,
    )


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate and inspect a NAVGUARD telemetry CSV dataset."
    )
    parser.add_argument(
        "csv_path",
        help="Path to the telemetry CSV file to validate and load.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    try:
        dataset = load_telemetry_csv(args.csv_path)
    except (FileNotFoundError, IsADirectoryError, SchemaValidationError, pd.errors.ParserError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    meta = dataset.metadata
    print(f"Dataset path: {dataset.source_path}")
    print(f"Detected schema version: {dataset.schema_version}")
    print(f"Number of records: {meta['num_records']}")
    print(f"Number of columns: {meta['num_columns']}")
    print(f"Column validation status: {meta['column_validation_status']}")
    print(f"Missing-value count: {meta['missing_value_count']}")
    if meta["invalid_numeric_count"] > 0:
        print(f"Invalid numeric values coerced to NaN: {meta['invalid_numeric_count']}")
    if meta["invalid_boolean_count"] > 0:
        print(f"Invalid boolean values coerced to NA: {meta['invalid_boolean_count']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
