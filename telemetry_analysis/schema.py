"""Schema definitions and header validation for NAVGUARD telemetry CSV logs."""

from __future__ import annotations

import csv
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence


class SchemaValidationError(ValueError):
    """Raised when a telemetry CSV header does not match a supported schema."""

    def __init__(
        self,
        message: str,
        *,
        path: str | os.PathLike[str] | None = None,
        header: Sequence[str] | None = None,
        missing_columns: Sequence[str] = (),
        unexpected_columns: Sequence[str] = (),
        duplicate_columns: Sequence[str] = (),
    ) -> None:
        super().__init__(message)
        self.path = str(path) if path is not None else None
        self.header = list(header) if header is not None else None
        self.missing_columns = list(missing_columns)
        self.unexpected_columns = list(unexpected_columns)
        self.duplicate_columns = list(duplicate_columns)


@dataclass(frozen=True)
class SchemaProfile:
    """Explicit schema profile for a supported NAVGUARD telemetry CSV format."""

    version: str
    description: str
    columns: tuple[str, ...]
    string_columns: frozenset[str]
    boolean_columns: frozenset[str]
    timestamp_domains: Mapping[str, str]

    @property
    def column_count(self) -> int:
        return len(self.columns)

    @property
    def numeric_columns(self) -> frozenset[str]:
        return (
            frozenset(self.columns)
            - self.string_columns
            - self.boolean_columns
        )


LEGACY_V1_COLUMNS: tuple[str, ...] = (
    "received_at_utc",
    "message_type",
    "time_usec",
    "time_boot_ms",
    "latitude_deg",
    "longitude_deg",
    "altitude_m",
    "relative_altitude_m",
    "gps_fix_type",
    "satellites_visible",
    "gps_eph_m",
    "gps_epv_m",
    "gps_velocity_mps",
    "gps_course_deg",
    "velocity_x_mps",
    "velocity_y_mps",
    "velocity_z_mps",
    "heading_deg",
    "roll_rad",
    "pitch_rad",
    "yaw_rad",
    "roll_speed_rad_s",
    "pitch_speed_rad_s",
    "yaw_speed_rad_s",
    "position_x_m",
    "position_y_m",
    "position_z_m",
    "accel_x_mps2",
    "accel_y_mps2",
    "accel_z_mps2",
    "gyro_x_rad_s",
    "gyro_y_rad_s",
    "gyro_z_rad_s",
    "mag_x",
    "mag_y",
    "mag_z",
    "pressure_hpa",
    "temperature_c",
)

INTEGRITY_V2_1_COLUMNS: tuple[str, ...] = (
    "received_at_utc",
    "received_mono_ns",
    "message_type",
    "src_system",
    "src_component",
    "time_usec",
    "time_usec_domain",
    "time_boot_ms",
    "gps_latitude_deg",
    "gps_longitude_deg",
    "gps_altitude_m",
    "gps_alt_ellipsoid_m",
    "gps_fix_type",
    "gps_position_valid",
    "satellites_visible",
    "gps_hdop",
    "gps_vdop",
    "gps_h_acc_m",
    "gps_v_acc_m",
    "gps_vel_acc_mps",
    "gps_velocity_mps",
    "gps_course_deg",
    "gps_yaw_deg",
    "gpos_latitude_deg",
    "gpos_longitude_deg",
    "gpos_altitude_m",
    "gpos_relative_altitude_m",
    "gpos_velocity_x_mps",
    "gpos_velocity_y_mps",
    "gpos_velocity_z_mps",
    "gpos_heading_deg",
    "roll_rad",
    "pitch_rad",
    "yaw_rad",
    "roll_speed_rad_s",
    "pitch_speed_rad_s",
    "yaw_speed_rad_s",
    "position_x_m",
    "position_y_m",
    "position_z_m",
    "local_velocity_x_mps",
    "local_velocity_y_mps",
    "local_velocity_z_mps",
    "accel_x_mps2",
    "accel_y_mps2",
    "accel_z_mps2",
    "gyro_x_rad_s",
    "gyro_y_rad_s",
    "gyro_z_rad_s",
    "mag_x_gauss",
    "mag_y_gauss",
    "mag_z_gauss",
    "abs_pressure_hpa",
    "diff_pressure_hpa",
    "pressure_alt_m",
    "temperature_c",
    "imu_fields_updated",
    "hb_type",
    "hb_autopilot",
    "hb_base_mode",
    "hb_custom_mode",
    "hb_px4_main_mode",
    "hb_px4_sub_mode",
    "hb_system_status",
    "hb_mavlink_version",
    "est_flags",
    "est_vel_ratio",
    "est_pos_horiz_ratio",
    "est_pos_vert_ratio",
    "est_mag_ratio",
    "est_hagl_ratio",
    "est_tas_ratio",
    "est_pos_horiz_accuracy_m",
    "est_pos_vert_accuracy_m",
    "sys_sensors_present",
    "sys_sensors_enabled",
    "sys_sensors_health",
    "sys_sensors_present_extended",
    "sys_sensors_enabled_extended",
    "sys_sensors_health_extended",
    "sys_cpu_load_pct",
    "sys_battery_voltage_v",
    "sys_battery_current_a",
    "sys_battery_remaining_pct",
    "sys_drop_rate_comm_pct",
    "sys_errors_comm",
)

# Integrity v2 (85 columns) differs from v2.1 (86 columns) solely by omitting gps_position_valid.
INTEGRITY_V2_COLUMNS: tuple[str, ...] = tuple(
    col for col in INTEGRITY_V2_1_COLUMNS if col != "gps_position_valid"
)

LEGACY_V1_SCHEMA = SchemaProfile(
    version="legacy_v1",
    description="Legacy M2 telemetry schema (38 columns)",
    columns=LEGACY_V1_COLUMNS,
    string_columns=frozenset({"received_at_utc", "message_type"}),
    boolean_columns=frozenset(),
    timestamp_domains={
        "received_at_utc": "host_utc_iso8601",
        "time_usec": "onboard_usec_untagged",
        "time_boot_ms": "onboard_boot_ms",
    },
)

INTEGRITY_V2_SCHEMA = SchemaProfile(
    version="integrity_v2",
    description="Integrity M2.0 pre-validity telemetry schema (85 columns)",
    columns=INTEGRITY_V2_COLUMNS,
    string_columns=frozenset(
        {"received_at_utc", "message_type", "time_usec_domain"}
    ),
    boolean_columns=frozenset(),
    timestamp_domains={
        "received_at_utc": "host_utc_iso8601",
        "received_mono_ns": "host_monotonic_ns",
        "time_usec": "onboard_usec_tagged",
        "time_boot_ms": "onboard_boot_ms",
    },
)

INTEGRITY_V2_1_SCHEMA = SchemaProfile(
    version="integrity_v2.1",
    description="Integrity M2.1 telemetry schema (86 columns)",
    columns=INTEGRITY_V2_1_COLUMNS,
    string_columns=frozenset(
        {"received_at_utc", "message_type", "time_usec_domain"}
    ),
    boolean_columns=frozenset({"gps_position_valid"}),
    timestamp_domains={
        "received_at_utc": "host_utc_iso8601",
        "received_mono_ns": "host_monotonic_ns",
        "time_usec": "onboard_usec_tagged",
        "time_boot_ms": "onboard_boot_ms",
    },
)

SCHEMA_PROFILES: tuple[SchemaProfile, ...] = (
    LEGACY_V1_SCHEMA,
    INTEGRITY_V2_SCHEMA,
    INTEGRITY_V2_1_SCHEMA,
)


def find_duplicate_columns(columns: Sequence[str]) -> list[str]:
    """Return duplicate column names while preserving order of detection."""
    seen: set[str] = set()
    duplicates: list[str] = []
    for name in columns:
        if name in seen and name not in duplicates:
            duplicates.append(name)
        seen.add(name)
    return duplicates


def read_csv_header(csv_path: str | os.PathLike[str]) -> list[str]:
    """Read only the header row of a CSV file without modifying the file."""
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"Telemetry CSV not found: {path}")
    if path.is_dir():
        raise IsADirectoryError(f"Expected a CSV file, got directory: {path}")

    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)

    if header is None or (len(header) == 0) or (len(header) == 1 and header[0] == ""):
        raise SchemaValidationError(
            f"Telemetry CSV is empty or missing a header row: {path}",
            path=path,
            header=header,
        )
    return header


def _closest_profile(header: Sequence[str]) -> SchemaProfile:
    header_set = set(header)

    def _score(profile: SchemaProfile) -> tuple[int, int]:
        profile_set = set(profile.columns)
        overlap = len(header_set & profile_set)
        diff = len(header_set ^ profile_set)
        return (overlap, -diff)

    return max(SCHEMA_PROFILES, key=_score)


def detect_schema(
    header: Sequence[str],
    *,
    path: str | os.PathLike[str] | None = None,
) -> SchemaProfile:
    """Identify an exact supported schema profile or raise SchemaValidationError."""
    header_tuple = tuple(header)
    if not header_tuple:
        raise SchemaValidationError(
            "Telemetry CSV header is empty.",
            path=path,
            header=header_tuple,
        )

    duplicates = find_duplicate_columns(header_tuple)
    if duplicates:
        raise SchemaValidationError(
            f"Duplicate column names in CSV header: {', '.join(duplicates)}",
            path=path,
            header=header_tuple,
            duplicate_columns=duplicates,
        )

    for profile in SCHEMA_PROFILES:
        if header_tuple == profile.columns:
            return profile

    closest = _closest_profile(header_tuple)
    header_set = set(header_tuple)
    expected_set = set(closest.columns)
    missing = [col for col in closest.columns if col not in header_set]
    unexpected = [col for col in header_tuple if col not in expected_set]

    if not missing and not unexpected:
        detail = (
            f"columns match '{closest.version}' ({closest.column_count} cols) "
            "but are in an invalid order"
        )
    else:
        parts: list[str] = []
        if missing:
            parts.append(f"missing={missing}")
        if unexpected:
            parts.append(f"unexpected={unexpected}")
        detail = "; ".join(parts)

    raise SchemaValidationError(
        f"Unsupported telemetry CSV schema (closest: {closest.version}): {detail}",
        path=path,
        header=header_tuple,
        missing_columns=missing,
        unexpected_columns=unexpected,
    )


def validate_csv_header(csv_path: str | os.PathLike[str]) -> SchemaProfile:
    """Read and validate the header of a telemetry CSV file."""
    header = read_csv_header(csv_path)
    return detect_schema(header, path=csv_path)
