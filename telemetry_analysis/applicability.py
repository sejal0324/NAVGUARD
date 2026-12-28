"""Message-aware field applicability definitions for NAVGUARD telemetry schemas."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

import pandas as pd

from telemetry_analysis.schema import (
    INTEGRITY_V2_1_SCHEMA,
    INTEGRITY_V2_SCHEMA,
    LEGACY_V1_SCHEMA,
    SCHEMA_PROFILES,
    SchemaProfile,
)

PX4_AUTOPILOT_ID = 12  # MAV_AUTOPILOT_PX4

LEGACY_MESSAGE_TYPES: tuple[str, ...] = (
    "GPS_RAW_INT",
    "GLOBAL_POSITION_INT",
    "ATTITUDE",
    "LOCAL_POSITION_NED",
    "HIGHRES_IMU",
)

INTEGRITY_MESSAGE_TYPES: tuple[str, ...] = (
    "HEARTBEAT",
    "SYS_STATUS",
    "GPS_RAW_INT",
    "GLOBAL_POSITION_INT",
    "ATTITUDE",
    "LOCAL_POSITION_NED",
    "HIGHRES_IMU",
    "ESTIMATOR_STATUS",
)


@dataclass(frozen=True)
class MessageApplicability:
    """Field applicability specification for one (schema_version, message_type) pair."""

    schema_version: str
    message_type: str
    expected_fields: tuple[str, ...]
    optional_fields: tuple[str, ...]
    conditional_fields: Mapping[str, str]
    non_applicable_fields: tuple[str, ...]
    notes: str = ""

    @property
    def applicable_fields(self) -> tuple[str, ...]:
        return (
            self.expected_fields
            + self.optional_fields
            + tuple(self.conditional_fields.keys())
        )


def _find_duplicates(fields: tuple[str, ...]) -> list[str]:
    seen: set[str] = set()
    dups: list[str] = []
    for name in fields:
        if name in seen and name not in dups:
            dups.append(name)
        seen.add(name)
    return dups


def _build_profile_mapping(
    profile: SchemaProfile,
    specs: Mapping[str, dict[str, object]],
) -> dict[str, MessageApplicability]:
    all_columns = profile.columns
    schema_col_set = set(all_columns)
    mapping: dict[str, MessageApplicability] = {}

    for msg_type, spec in specs.items():
        expected = tuple(spec["expected"])
        optional = tuple(spec.get("optional", ()))
        conditional = dict(spec.get("conditional", {}))
        notes = str(spec.get("notes", ""))

        for bucket_name, bucket in (("expected", expected), ("optional", optional)):
            dups = _find_duplicates(bucket)
            if dups:
                raise ValueError(
                    f"Invalid applicability for {profile.version}/{msg_type}: "
                    f"duplicate field(s) in {bucket_name}: {sorted(dups)}"
                )

        expected_set = set(expected)
        optional_set = set(optional)
        conditional_set = set(conditional.keys())

        overlaps = (
            (expected_set & optional_set)
            | (expected_set & conditional_set)
            | (optional_set & conditional_set)
        )
        if overlaps:
            raise ValueError(
                f"Invalid applicability for {profile.version}/{msg_type}: "
                f"field(s) classified in multiple categories: {sorted(overlaps)}"
            )

        accounted = expected_set | optional_set | conditional_set
        unknown = accounted - schema_col_set
        if unknown:
            raise ValueError(
                f"Invalid applicability for {profile.version}/{msg_type}: "
                f"unknown field(s) not in schema '{profile.version}': {sorted(unknown)}"
            )

        non_applicable = tuple(col for col in all_columns if col not in accounted)
        non_applicable_set = set(non_applicable)

        if (
            not accounted.isdisjoint(non_applicable_set)
            or (accounted | non_applicable_set) != schema_col_set
        ):
            raise ValueError(
                f"Invalid applicability for {profile.version}/{msg_type}: "
                "fields do not form a complete disjoint partition of schema columns."
            )

        mapping[msg_type] = MessageApplicability(
            schema_version=profile.version,
            message_type=msg_type,
            expected_fields=expected,
            optional_fields=optional,
            conditional_fields=conditional,
            non_applicable_fields=non_applicable,
            notes=notes,
        )

    return mapping


_LEGACY_V1_ENVELOPE = ("received_at_utc", "message_type")

_LEGACY_V1_SPECS: dict[str, dict[str, object]] = {
    "GPS_RAW_INT": {
        "expected": _LEGACY_V1_ENVELOPE
        + (
            "time_usec",
            "gps_fix_type",
        ),
        "optional": (),
        "conditional": {
            "latitude_deg": "Applicable when gps_fix_type >= 2 (valid GPS fix)",
            "longitude_deg": "Applicable when gps_fix_type >= 2 (valid GPS fix)",
            "altitude_m": "Applicable when gps_fix_type >= 2 (valid GPS fix)",
            "satellites_visible": "Applicable when gps_fix_type >= 2 (valid GPS fix)",
            "gps_eph_m": "Applicable when gps_fix_type >= 2 (valid GPS fix)",
            "gps_epv_m": "Applicable when gps_fix_type >= 2 (valid GPS fix)",
            "gps_velocity_mps": "Applicable when gps_fix_type >= 2 (valid GPS fix)",
            "gps_course_deg": "Applicable when gps_fix_type >= 2 (valid GPS fix)",
        },
        "notes": (
            "Legacy M2 collector populates latitude_deg, longitude_deg, and altitude_m "
            "(shared with GLOBAL_POSITION_INT) without MAVLink sentinel filtering; "
            "fix-dependent fields apply when gps_fix_type >= 2 and gps_eph_m/gps_epv_m "
            "hold unitless HDOP/VDOP."
        ),
    },
    "GLOBAL_POSITION_INT": {
        "expected": _LEGACY_V1_ENVELOPE
        + (
            "time_boot_ms",
            "latitude_deg",
            "longitude_deg",
            "altitude_m",
            "relative_altitude_m",
            "velocity_x_mps",
            "velocity_y_mps",
            "velocity_z_mps",
        ),
        "optional": ("heading_deg",),
        "notes": (
            "Legacy M2 shares latitude_deg/longitude_deg/altitude_m with GPS_RAW_INT "
            "and velocity_x/y/z_mps with LOCAL_POSITION_NED; heading_deg is None when hdg==65535."
        ),
    },
    "ATTITUDE": {
        "expected": _LEGACY_V1_ENVELOPE
        + (
            "time_boot_ms",
            "roll_rad",
            "pitch_rad",
            "yaw_rad",
            "roll_speed_rad_s",
            "pitch_speed_rad_s",
            "yaw_speed_rad_s",
        ),
        "optional": (),
    },
    "LOCAL_POSITION_NED": {
        "expected": _LEGACY_V1_ENVELOPE
        + (
            "time_boot_ms",
            "position_x_m",
            "position_y_m",
            "position_z_m",
            "velocity_x_mps",
            "velocity_y_mps",
            "velocity_z_mps",
        ),
        "optional": (),
        "notes": "Legacy M2 shares velocity_x/y/z_mps with GLOBAL_POSITION_INT.",
    },
    "HIGHRES_IMU": {
        "expected": _LEGACY_V1_ENVELOPE
        + (
            "time_usec",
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
        ),
        "optional": (),
    },
}


_INTEGRITY_ENVELOPE = (
    "received_at_utc",
    "received_mono_ns",
    "message_type",
    "src_system",
    "src_component",
)


def _build_integrity_specs(include_gps_position_valid: bool) -> dict[str, dict[str, object]]:
    gps_expected = _INTEGRITY_ENVELOPE + (
        "time_usec",
        "time_usec_domain",
        "gps_fix_type",
    )
    if include_gps_position_valid:
        gps_expected = gps_expected + ("gps_position_valid",)

    gps_fix_condition = (
        "Applicable when gps_fix_type >= 2 (2D or better fix reported; "
        "field-presence only, not 3D navigation usability or EKF health)"
    )
    gps_conditional = {
        "gps_latitude_deg": gps_fix_condition,
        "gps_longitude_deg": gps_fix_condition,
        "gps_altitude_m": gps_fix_condition,
        "satellites_visible": gps_fix_condition,
        "gps_hdop": gps_fix_condition,
        "gps_vdop": gps_fix_condition,
        "gps_velocity_mps": gps_fix_condition,
        "gps_course_deg": gps_fix_condition,
    }

    return {
        "GPS_RAW_INT": {
            "expected": gps_expected,
            "optional": (
                "gps_alt_ellipsoid_m",
                "gps_h_acc_m",
                "gps_v_acc_m",
                "gps_vel_acc_mps",
                "gps_yaw_deg",
            ),
            "conditional": gps_conditional,
            "notes": (
                "GPS position, velocity, course, satellites, and DOP fields apply "
                "when gps_fix_type >= 2 (2D+ fix reported; does not imply 3D navigation "
                "usability or estimator acceptance); gps_alt_ellipsoid_m, gps_h_acc_m, "
                "gps_v_acc_m, gps_vel_acc_mps, and gps_yaw_deg are optional MAVLink 2 "
                "extension fields (yaw==0 is invalid)."
            ),
        },
        "GLOBAL_POSITION_INT": {
            "expected": _INTEGRITY_ENVELOPE
            + (
                "time_boot_ms",
                "gpos_latitude_deg",
                "gpos_longitude_deg",
                "gpos_altitude_m",
                "gpos_relative_altitude_m",
                "gpos_velocity_x_mps",
                "gpos_velocity_y_mps",
                "gpos_velocity_z_mps",
            ),
            "optional": ("gpos_heading_deg",),
            "notes": "gpos_heading_deg is None when MAVLink hdg == 65535 (unknown).",
        },
        "ATTITUDE": {
            "expected": _INTEGRITY_ENVELOPE
            + (
                "time_boot_ms",
                "roll_rad",
                "pitch_rad",
                "yaw_rad",
                "roll_speed_rad_s",
                "pitch_speed_rad_s",
                "yaw_speed_rad_s",
            ),
            "optional": (),
        },
        "LOCAL_POSITION_NED": {
            "expected": _INTEGRITY_ENVELOPE
            + (
                "time_boot_ms",
                "position_x_m",
                "position_y_m",
                "position_z_m",
                "local_velocity_x_mps",
                "local_velocity_y_mps",
                "local_velocity_z_mps",
            ),
            "optional": (),
        },
        "HIGHRES_IMU": {
            "expected": _INTEGRITY_ENVELOPE
            + (
                "time_usec",
                "time_usec_domain",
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
            ),
            "optional": (),
        },
        "HEARTBEAT": {
            "expected": _INTEGRITY_ENVELOPE
            + (
                "hb_type",
                "hb_autopilot",
                "hb_base_mode",
                "hb_custom_mode",
                "hb_system_status",
                "hb_mavlink_version",
            ),
            "optional": (),
            "conditional": {
                "hb_px4_main_mode": f"Applicable only when hb_autopilot == {PX4_AUTOPILOT_ID} (MAV_AUTOPILOT_PX4)",
                "hb_px4_sub_mode": f"Applicable only when hb_autopilot == {PX4_AUTOPILOT_ID} (MAV_AUTOPILOT_PX4)",
            },
            "notes": (
                "HEARTBEAT carries no onboard timestamp. hb_px4_main_mode and "
                "hb_px4_sub_mode apply only when hb_autopilot == 12 (PX4)."
            ),
        },
        "ESTIMATOR_STATUS": {
            "expected": _INTEGRITY_ENVELOPE
            + (
                "time_usec",
                "time_usec_domain",
                "est_flags",
                "est_vel_ratio",
                "est_pos_horiz_ratio",
                "est_pos_vert_ratio",
                "est_mag_ratio",
                "est_pos_horiz_accuracy_m",
                "est_pos_vert_accuracy_m",
            ),
            "optional": (
                "est_hagl_ratio",
                "est_tas_ratio",
            ),
            "notes": (
                "est_hagl_ratio and est_tas_ratio are optional because PX4 EKF2 emits "
                "NaN when HAGL/rangefinder or airspeed measurements are inactive."
            ),
        },
        "SYS_STATUS": {
            "expected": _INTEGRITY_ENVELOPE
            + (
                "sys_sensors_present",
                "sys_sensors_enabled",
                "sys_sensors_health",
                "sys_cpu_load_pct",
                "sys_drop_rate_comm_pct",
                "sys_errors_comm",
            ),
            "optional": (
                "sys_sensors_present_extended",
                "sys_sensors_enabled_extended",
                "sys_sensors_health_extended",
                "sys_battery_voltage_v",
                "sys_battery_current_a",
                "sys_battery_remaining_pct",
            ),
            "notes": (
                "SYS_STATUS carries no onboard timestamp. Extended sensor masks are "
                "MAVLink 2 extensions; battery fields are optional when sensors report "
                "MAVLink invalid sentinels (65535 / -1)."
            ),
        },
    }


APPLICABILITY_BY_SCHEMA: dict[str, dict[str, MessageApplicability]] = {
    LEGACY_V1_SCHEMA.version: _build_profile_mapping(
        LEGACY_V1_SCHEMA, _LEGACY_V1_SPECS
    ),
    INTEGRITY_V2_SCHEMA.version: _build_profile_mapping(
        INTEGRITY_V2_SCHEMA, _build_integrity_specs(include_gps_position_valid=False)
    ),
    INTEGRITY_V2_1_SCHEMA.version: _build_profile_mapping(
        INTEGRITY_V2_1_SCHEMA, _build_integrity_specs(include_gps_position_valid=True)
    ),
}


def get_schema_applicability(schema_version: str) -> dict[str, MessageApplicability]:
    """Return the message applicability mapping for a supported schema version."""
    if schema_version not in APPLICABILITY_BY_SCHEMA:
        supported = ", ".join(p.version for p in SCHEMA_PROFILES)
        raise ValueError(
            f"Unsupported schema version '{schema_version}'. Expected one of: {supported}"
        )
    return APPLICABILITY_BY_SCHEMA[schema_version]


def get_message_applicability(
    schema_version: str, message_type: str
) -> MessageApplicability | None:
    """Return MessageApplicability for (schema_version, message_type), or None if unknown."""
    return get_schema_applicability(schema_version).get(message_type)


GPS_FIX_REQUIRED_FIELDS: frozenset[str] = frozenset(
    {
        "latitude_deg",
        "longitude_deg",
        "altitude_m",
        "gps_latitude_deg",
        "gps_longitude_deg",
        "gps_altitude_m",
        "satellites_visible",
        "gps_eph_m",
        "gps_epv_m",
        "gps_hdop",
        "gps_vdop",
        "gps_velocity_mps",
        "gps_course_deg",
    }
)
GPS_FIX_TYPE_2D_FIX = 2


def get_conditional_applicability_mask(
    frame: pd.DataFrame, column: str, message_type: str
) -> pd.Series:
    """Return boolean Series indicating which rows require a conditionally applicable field."""
    if message_type == "HEARTBEAT" and column in (
        "hb_px4_main_mode",
        "hb_px4_sub_mode",
    ):
        if "hb_autopilot" not in frame.columns:
            return pd.Series(False, index=frame.index, dtype=bool)
        return frame["hb_autopilot"].eq(PX4_AUTOPILOT_ID).fillna(False).astype(bool)

    if message_type == "GPS_RAW_INT" and column in GPS_FIX_REQUIRED_FIELDS:
        if "gps_fix_type" not in frame.columns:
            return pd.Series(False, index=frame.index, dtype=bool)
        return frame["gps_fix_type"].ge(GPS_FIX_TYPE_2D_FIX).fillna(False).astype(bool)

    return pd.Series(False, index=frame.index, dtype=bool)
