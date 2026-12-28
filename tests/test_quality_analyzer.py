import hashlib
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from telemetry_analysis.applicability import (
    INTEGRITY_MESSAGE_TYPES,
    LEGACY_MESSAGE_TYPES,
    PX4_AUTOPILOT_ID,
)
from telemetry_analysis.loader import TelemetryDataset, load_telemetry_csv
from telemetry_analysis.quality_analyzer import analyze_telemetry_quality
from telemetry_analysis.schema import (
    INTEGRITY_V2_1_SCHEMA,
    INTEGRITY_V2_SCHEMA,
    LEGACY_V1_SCHEMA,
    SCHEMA_PROFILES,
)


def _make_dataset(
    profile,
    rows: list[dict[str, object]],
    *,
    invalid_numeric_count: int = 0,
    invalid_boolean_count: int = 0,
    source_path: str = "synthetic.csv",
) -> TelemetryDataset:
    data: dict[str, list[object]] = {col: [] for col in profile.columns}
    for row in rows:
        for col in profile.columns:
            if col in row and row[col] is not None:
                data[col].append(row[col])
            elif col in profile.string_columns or col in profile.boolean_columns:
                data[col].append(pd.NA)
            else:
                data[col].append(np.nan)

    df = pd.DataFrame(data, columns=list(profile.columns))
    for col in profile.boolean_columns:
        df[col] = df[col].astype("boolean")
    for col in (
        "received_mono_ns",
        "time_usec",
        "time_boot_ms",
        "src_system",
        "src_component",
        "gps_fix_type",
        "satellites_visible",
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
        "sys_sensors_present",
        "sys_sensors_enabled",
        "sys_sensors_health",
        "sys_sensors_present_extended",
        "sys_sensors_enabled_extended",
        "sys_sensors_health_extended",
        "sys_errors_comm",
    ):
        if col in df.columns:
            df[col] = df[col].astype(
                "UInt64"
                if col in ("received_mono_ns", "time_usec")
                else "UInt32"
                if col
                in (
                    "time_boot_ms",
                    "hb_custom_mode",
                    "sys_sensors_present",
                    "sys_sensors_enabled",
                    "sys_sensors_health",
                    "sys_sensors_present_extended",
                    "sys_sensors_enabled_extended",
                    "sys_sensors_health_extended",
                )
                else "UInt16"
                if col in ("imu_fields_updated", "est_flags", "sys_errors_comm")
                else "UInt8"
            )
    if "sys_battery_remaining_pct" in df.columns:
        df["sys_battery_remaining_pct"] = df["sys_battery_remaining_pct"].astype("Int8")

    missing_count = int(df.isna().sum().sum())
    return TelemetryDataset(
        dataframe=df,
        schema_version=profile.version,
        schema_profile=profile,
        source_path=Path(source_path),
        metadata={
            "num_records": len(df),
            "num_columns": len(df.columns),
            "schema_version": profile.version,
            "schema_description": profile.description,
            "column_validation_status": "VALID",
            "missing_value_count": missing_count,
            "invalid_numeric_count": invalid_numeric_count,
            "invalid_boolean_count": invalid_boolean_count,
            "columns": profile.columns,
            "timestamp_domains": dict(profile.timestamp_domains),
        },
    )


def _all_integrity_rows(include_gps_valid: bool) -> list[dict[str, object]]:
    gps_row: dict[str, object] = {
        "received_at_utc": "2026-12-07T00:00:00.100000+00:00",
        "received_mono_ns": 1000,
        "message_type": "GPS_RAW_INT",
        "src_system": 1,
        "src_component": 1,
        "time_usec": 2_000_000,
        "time_usec_domain": "boot_us",
        "gps_latitude_deg": 47.39,
        "gps_longitude_deg": 8.54,
        "gps_altitude_m": 488.0,
        "gps_fix_type": 3,
        "satellites_visible": 10,
        "gps_hdop": 0.7,
        "gps_vdop": 1.1,
        "gps_velocity_mps": 0.2,
        "gps_course_deg": 90.0,
    }
    if include_gps_valid:
        gps_row["gps_position_valid"] = True

    return [
        gps_row,
        {
            "received_at_utc": "2026-12-07T00:00:00.200000+00:00",
            "received_mono_ns": 2000,
            "message_type": "GLOBAL_POSITION_INT",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 2000,
            "gpos_latitude_deg": 47.39,
            "gpos_longitude_deg": 8.54,
            "gpos_altitude_m": 488.0,
            "gpos_relative_altitude_m": 0.0,
            "gpos_velocity_x_mps": 0.0,
            "gpos_velocity_y_mps": 0.0,
            "gpos_velocity_z_mps": 0.0,
        },
        {
            "received_at_utc": "2026-12-07T00:00:00.300000+00:00",
            "received_mono_ns": 3000,
            "message_type": "ATTITUDE",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 2000,
            "roll_rad": 0.01,
            "pitch_rad": 0.02,
            "yaw_rad": 1.5,
            "roll_speed_rad_s": 0.0,
            "pitch_speed_rad_s": 0.0,
            "yaw_speed_rad_s": 0.0,
        },
        {
            "received_at_utc": "2026-12-07T00:00:00.400000+00:00",
            "received_mono_ns": 4000,
            "message_type": "LOCAL_POSITION_NED",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 2010,
            "position_x_m": 0.0,
            "position_y_m": 0.0,
            "position_z_m": 0.0,
            "local_velocity_x_mps": 0.0,
            "local_velocity_y_mps": 0.0,
            "local_velocity_z_mps": 0.0,
        },
        {
            "received_at_utc": "2026-12-07T00:00:00.500000+00:00",
            "received_mono_ns": 5000,
            "message_type": "HIGHRES_IMU",
            "src_system": 1,
            "src_component": 1,
            "time_usec": 2_010_000,
            "time_usec_domain": "boot_us",
            "accel_x_mps2": 0.0,
            "accel_y_mps2": 0.0,
            "accel_z_mps2": -9.81,
            "gyro_x_rad_s": 0.0,
            "gyro_y_rad_s": 0.0,
            "gyro_z_rad_s": 0.0,
            "mag_x_gauss": 0.1,
            "mag_y_gauss": -0.2,
            "mag_z_gauss": 0.4,
            "abs_pressure_hpa": 955.0,
            "diff_pressure_hpa": 0.0,
            "pressure_alt_m": 488.0,
            "temperature_c": 15.0,
            "imu_fields_updated": 63,
        },
        {
            "received_at_utc": "2026-12-07T00:00:00.600000+00:00",
            "received_mono_ns": 6000,
            "message_type": "HEARTBEAT",
            "src_system": 1,
            "src_component": 1,
            "hb_type": 2,
            "hb_autopilot": PX4_AUTOPILOT_ID,
            "hb_base_mode": 29,
            "hb_custom_mode": 50593792,
            "hb_px4_main_mode": 4,
            "hb_px4_sub_mode": 3,
            "hb_system_status": 3,
            "hb_mavlink_version": 3,
        },
        {
            "received_at_utc": "2026-12-07T00:00:00.700000+00:00",
            "received_mono_ns": 7000,
            "message_type": "ESTIMATOR_STATUS",
            "src_system": 1,
            "src_component": 1,
            "time_usec": 2_020_000,
            "time_usec_domain": "boot_us",
            "est_flags": 959,
            "est_vel_ratio": 0.01,
            "est_pos_horiz_ratio": 0.01,
            "est_pos_vert_ratio": 0.01,
            "est_mag_ratio": 0.02,
            "est_pos_horiz_accuracy_m": 0.2,
            "est_pos_vert_accuracy_m": 0.3,
        },
        {
            "received_at_utc": "2026-12-07T00:00:00.800000+00:00",
            "received_mono_ns": 8000,
            "message_type": "SYS_STATUS",
            "src_system": 1,
            "src_component": 1,
            "sys_sensors_present": 1124122671,
            "sys_sensors_enabled": 1124188207,
            "sys_sensors_health": 1126222143,
            "sys_cpu_load_pct": 35.0,
            "sys_drop_rate_comm_pct": 0.0,
            "sys_errors_comm": 0,
        },
    ]


def test_all_supported_schemas_and_message_types():
    v1_rows = [
        {
            "received_at_utc": "2026-12-07T00:00:00.100000+00:00",
            "message_type": "GPS_RAW_INT",
            "time_usec": 1000,
            "latitude_deg": 47.0,
            "longitude_deg": 8.0,
            "altitude_m": 488.0,
            "gps_fix_type": 3,
            "satellites_visible": 10,
            "gps_eph_m": 0.7,
            "gps_epv_m": 1.1,
            "gps_velocity_mps": 0.1,
            "gps_course_deg": 180.0,
        },
        {
            "received_at_utc": "2026-12-07T00:00:00.200000+00:00",
            "message_type": "GLOBAL_POSITION_INT",
            "time_boot_ms": 100,
            "latitude_deg": 47.0,
            "longitude_deg": 8.0,
            "altitude_m": 488.0,
            "relative_altitude_m": 0.0,
            "velocity_x_mps": 0.0,
            "velocity_y_mps": 0.0,
            "velocity_z_mps": 0.0,
        },
        {
            "received_at_utc": "2026-12-07T00:00:00.300000+00:00",
            "message_type": "ATTITUDE",
            "time_boot_ms": 110,
            "roll_rad": 0.0,
            "pitch_rad": 0.0,
            "yaw_rad": 1.5,
            "roll_speed_rad_s": 0.0,
            "pitch_speed_rad_s": 0.0,
            "yaw_speed_rad_s": 0.0,
        },
        {
            "received_at_utc": "2026-12-07T00:00:00.400000+00:00",
            "message_type": "LOCAL_POSITION_NED",
            "time_boot_ms": 120,
            "position_x_m": 0.0,
            "position_y_m": 0.0,
            "position_z_m": 0.0,
            "velocity_x_mps": 0.0,
            "velocity_y_mps": 0.0,
            "velocity_z_mps": 0.0,
        },
        {
            "received_at_utc": "2026-12-07T00:00:00.500000+00:00",
            "message_type": "HIGHRES_IMU",
            "time_usec": 1050,
            "accel_x_mps2": 0.0,
            "accel_y_mps2": 0.0,
            "accel_z_mps2": -9.81,
            "gyro_x_rad_s": 0.0,
            "gyro_y_rad_s": 0.0,
            "gyro_z_rad_s": 0.0,
            "mag_x": 0.1,
            "mag_y": -0.2,
            "mag_z": 0.4,
            "pressure_hpa": 955.0,
            "temperature_c": 15.0,
        },
    ]

    rep_v1 = analyze_telemetry_quality(_make_dataset(LEGACY_V1_SCHEMA, v1_rows))
    rep_v2 = analyze_telemetry_quality(
        _make_dataset(INTEGRITY_V2_SCHEMA, _all_integrity_rows(False))
    )
    rep_v21 = analyze_telemetry_quality(
        _make_dataset(INTEGRITY_V2_1_SCHEMA, _all_integrity_rows(True))
    )

    assert rep_v1["dataset_summary"]["supported_message_types_observed"] == sorted(
        LEGACY_MESSAGE_TYPES
    )
    assert rep_v1["field_completeness"]["overall_completeness_pct"] == 100.0
    assert rep_v2["dataset_summary"]["supported_message_types_observed"] == sorted(
        INTEGRITY_MESSAGE_TYPES
    )
    assert rep_v2["field_completeness"]["overall_completeness_pct"] == 100.0
    assert rep_v21["dataset_summary"]["supported_message_types_observed"] == sorted(
        INTEGRITY_MESSAGE_TYPES
    )
    assert rep_v21["field_completeness"]["overall_completeness_pct"] == 100.0


@pytest.mark.parametrize("profile", SCHEMA_PROFILES)
def test_empty_dataset_handled_safely(profile):
    ds = _make_dataset(profile, [])
    rep = analyze_telemetry_quality(ds)

    assert rep["dataset_summary"]["is_empty_dataset"] is True
    assert rep["dataset_summary"]["total_records"] == 0
    assert rep["dataset_summary"]["empty_records"] == 0
    assert rep["field_completeness"]["overall_completeness_pct"] is None
    assert rep["message_distribution"]["unknown_record_percentage"] is None
    assert rep["gps_quality"]["validity"]["valid_position_pct"] is None
    assert rep["duplicate_analysis"]["exact_duplicate_pct"] is None
    assert any("zero telemetry records" in msg for msg in rep["limitations"])


def test_empty_records_and_unknown_message_types():
    rows = [
        {},  # completely empty record
        {
            "received_at_utc": "2026-12-07T00:00:00+00:00",
            "received_mono_ns": 100,
            "message_type": "CUSTOM_UNKNOWN",
            "src_system": 1,
            "src_component": 1,
        },
        {
            "received_at_utc": "2026-12-07T00:00:01+00:00",
            "received_mono_ns": 200,
            "message_type": "ATTITUDE",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 100,
            "roll_rad": 0.1,
            "pitch_rad": 0.2,
            "yaw_rad": 0.3,
            "roll_speed_rad_s": 0.0,
            "pitch_speed_rad_s": 0.0,
            "yaw_speed_rad_s": 0.0,
        },
    ]
    rep = analyze_telemetry_quality(_make_dataset(INTEGRITY_V2_1_SCHEMA, rows))

    assert rep["dataset_summary"]["empty_records"] == 1
    assert rep["dataset_summary"]["unknown_message_types_observed"] == ["CUSTOM_UNKNOWN"]
    assert rep["message_distribution"]["missing_message_type_count"] == 1
    assert rep["message_distribution"]["unknown_message_types"] == {
        "CUSTOM_UNKNOWN": {"count": 1, "percentage": pytest.approx(33.3333)}
    }
    assert rep["message_distribution"]["unknown_record_count"] == 2
    assert rep["field_completeness"]["unassessed_record_count"] == 2
    assert rep["field_completeness"]["by_message_type"]["ATTITUDE"]["completeness_pct"] == 100.0


def test_px4_conditional_heartbeat_and_completeness_math():
    rows = [
        # Non-PX4 heartbeat without px4 modes -> 100% expected completeness
        {
            "received_at_utc": "2026-12-07T00:00:00+00:00",
            "received_mono_ns": 100,
            "message_type": "HEARTBEAT",
            "src_system": 1,
            "src_component": 1,
            "hb_type": 2,
            "hb_autopilot": 3,  # ArduPilot, not PX4
            "hb_base_mode": 1,
            "hb_custom_mode": 0,
            "hb_system_status": 3,
            "hb_mavlink_version": 3,
        },
        # PX4 heartbeat missing hb_px4_sub_mode -> 1 missing conditional cell
        {
            "received_at_utc": "2026-12-07T00:00:01+00:00",
            "received_mono_ns": 200,
            "message_type": "HEARTBEAT",
            "src_system": 1,
            "src_component": 1,
            "hb_type": 2,
            "hb_autopilot": PX4_AUTOPILOT_ID,
            "hb_base_mode": 29,
            "hb_custom_mode": 50593792,
            "hb_px4_main_mode": 4,
            "hb_system_status": 3,
            "hb_mavlink_version": 3,
        },
    ]
    rep = analyze_telemetry_quality(_make_dataset(INTEGRITY_V2_1_SCHEMA, rows))
    hb = rep["field_completeness"]["by_message_type"]["HEARTBEAT"]

    # 11 expected fields * 2 rows = 22, plus 2 conditional fields * 1 PX4 row = 24
    assert hb["applicable_expected_cells"] == 24
    assert hb["populated_expected_cells"] == 23
    assert hb["missing_expected_cells"] == 1
    assert hb["completeness_pct"] == pytest.approx((23 / 24) * 100.0, rel=1e-4)
    assert hb["conditional_fields"]["hb_px4_main_mode"]["applicable"] == 1
    assert hb["conditional_fields"]["hb_px4_sub_mode"]["missing"] == 1


def test_legacy_shared_gps_and_global_position_separated():
    rows = [
        # GPS_RAW_INT with missing gps_eph_m
        {
            "received_at_utc": "2026-12-07T00:00:00+00:00",
            "message_type": "GPS_RAW_INT",
            "time_usec": 1000,
            "latitude_deg": 47.0,
            "longitude_deg": 8.0,
            "altitude_m": 488.0,
            "gps_fix_type": 3,
            "satellites_visible": 255,  # unfiltered legacy sentinel
            "gps_epv_m": 1.1,
            "gps_velocity_mps": 0.2,
            "gps_course_deg": 90.0,
        },
        # GLOBAL_POSITION_INT has no gps_fix_type or satellites_visible
        {
            "received_at_utc": "2026-12-07T00:00:01+00:00",
            "message_type": "GLOBAL_POSITION_INT",
            "time_boot_ms": 1000,
            "latitude_deg": 47.1,
            "longitude_deg": 8.1,
            "altitude_m": 490.0,
            "relative_altitude_m": 2.0,
            "velocity_x_mps": 0.0,
            "velocity_y_mps": 0.0,
            "velocity_z_mps": 0.0,
        },
    ]
    rep = analyze_telemetry_quality(_make_dataset(LEGACY_V1_SCHEMA, rows))

    assert rep["gps_quality"]["gps_raw_int_count"] == 1
    assert rep["gps_quality"]["global_position_int_count"] == 1
    assert rep["gps_quality"]["satellites_visible"]["unfiltered_sentinel_255_count"] == 1
    assert rep["gps_quality"]["satellites_visible"]["valid_count"] == 0
    assert rep["gps_quality"]["satellites_visible"]["min"] is None
    assert rep["gps_quality"]["satellites_visible"]["median"] is None
    assert rep["gps_quality"]["satellites_visible"]["max"] is None
    assert rep["gps_quality"]["shared_position_columns_with_global_position_int"] is True
    assert rep["field_completeness"]["by_message_type"]["GLOBAL_POSITION_INT"]["completeness_pct"] == 100.0
    assert rep["field_completeness"]["by_message_type"]["GPS_RAW_INT"]["missing_expected_cells"] == 1


def test_gps_completeness_valid_fix_no_fix_missing_fix_and_partial():
    # 1. Valid 3D fix with all fix-dependent fields populated -> 100% completeness
    valid_row = {
        "received_at_utc": "2026-12-07T00:00:00+00:00",
        "received_mono_ns": 100,
        "message_type": "GPS_RAW_INT",
        "src_system": 1,
        "src_component": 1,
        "time_usec": 1000,
        "time_usec_domain": "boot_us",
        "gps_fix_type": 3,
        "gps_position_valid": True,
        "gps_latitude_deg": 47.39,
        "gps_longitude_deg": 8.54,
        "gps_altitude_m": 488.0,
        "satellites_visible": 10,
        "gps_hdop": 0.7,
        "gps_vdop": 1.1,
        "gps_velocity_mps": 0.1,
        "gps_course_deg": 90.0,
    }
    rep_valid = analyze_telemetry_quality(
        _make_dataset(INTEGRITY_V2_1_SCHEMA, [valid_row])
    )
    gps_valid = rep_valid["field_completeness"]["by_message_type"]["GPS_RAW_INT"]
    # 9 expected + 8 conditional = 17 applicable cells
    assert gps_valid["applicable_expected_cells"] == 17
    assert gps_valid["missing_expected_cells"] == 0
    assert gps_valid["completeness_pct"] == 100.0

    # 2. No fix (fix_type == 0 and fix_type == 1) with sentinel-nulled fields -> NOT penalized
    no_gps_row = {
        "received_at_utc": "2026-12-07T00:00:01+00:00",
        "received_mono_ns": 200,
        "message_type": "GPS_RAW_INT",
        "src_system": 1,
        "src_component": 1,
        "time_usec": 0,
        "time_usec_domain": "boot_us",
        "gps_fix_type": 0,
        "gps_position_valid": False,
    }
    no_fix_row = {
        "received_at_utc": "2026-12-07T00:00:02+00:00",
        "received_mono_ns": 300,
        "message_type": "GPS_RAW_INT",
        "src_system": 1,
        "src_component": 1,
        "time_usec": 2000,
        "time_usec_domain": "boot_us",
        "gps_fix_type": 1,
        "gps_position_valid": False,
        "gps_latitude_deg": 0.0,
        "gps_longitude_deg": 0.0,
        "gps_altitude_m": 0.0,
    }
    rep_no_fix = analyze_telemetry_quality(
        _make_dataset(INTEGRITY_V2_1_SCHEMA, [no_gps_row, no_fix_row])
    )
    gps_no_fix = rep_no_fix["field_completeness"]["by_message_type"]["GPS_RAW_INT"]
    # Only 9 always-expected fields * 2 rows = 18; conditional fix fields excluded
    assert gps_no_fix["applicable_expected_cells"] == 18
    assert gps_no_fix["missing_expected_cells"] == 0
    assert gps_no_fix["completeness_pct"] == 100.0

    # 3. Missing fix_type -> gps_fix_type itself is penalized, fix-dependent fields not
    missing_fix_row = {
        "received_at_utc": "2026-12-07T00:00:03+00:00",
        "received_mono_ns": 400,
        "message_type": "GPS_RAW_INT",
        "src_system": 1,
        "src_component": 1,
        "time_usec": 3000,
        "time_usec_domain": "boot_us",
        "gps_position_valid": False,
    }
    rep_missing_fix = analyze_telemetry_quality(
        _make_dataset(INTEGRITY_V2_1_SCHEMA, [missing_fix_row])
    )
    gps_missing_fix = rep_missing_fix["field_completeness"]["by_message_type"]["GPS_RAW_INT"]
    assert gps_missing_fix["applicable_expected_cells"] == 9
    assert gps_missing_fix["missing_expected_cells"] == 1
    assert gps_missing_fix["expected_fields"]["gps_fix_type"]["missing"] == 1

    # 4. Partially populated valid-fix GPS message (lat/lon/alt present; hdop/vdop/sats/vel/cog missing)
    partial_valid_row = {
        "received_at_utc": "2026-12-07T00:00:04+00:00",
        "received_mono_ns": 500,
        "message_type": "GPS_RAW_INT",
        "src_system": 1,
        "src_component": 1,
        "time_usec": 4000,
        "time_usec_domain": "boot_us",
        "gps_fix_type": 3,
        "gps_position_valid": True,
        "gps_latitude_deg": 47.39,
        "gps_longitude_deg": 8.54,
        "gps_altitude_m": 488.0,
    }
    rep_partial = analyze_telemetry_quality(
        _make_dataset(INTEGRITY_V2_1_SCHEMA, [partial_valid_row])
    )
    gps_partial = rep_partial["field_completeness"]["by_message_type"]["GPS_RAW_INT"]
    assert gps_partial["applicable_expected_cells"] == 17
    assert gps_partial["populated_expected_cells"] == 12
    assert gps_partial["missing_expected_cells"] == 5
    assert gps_partial["conditional_fields"]["gps_latitude_deg"]["missing"] == 0
    assert gps_partial["conditional_fields"]["gps_hdop"]["missing"] == 1
    assert gps_partial["conditional_fields"]["satellites_visible"]["missing"] == 1


def test_legacy_satellite_statistics_exclude_sentinel_255():
    rows = [
        {
            "received_at_utc": "2026-12-07T00:00:00+00:00",
            "message_type": "GPS_RAW_INT",
            "time_usec": 1000,
            "gps_fix_type": 3,
            "satellites_visible": 8,
        },
        {
            "received_at_utc": "2026-12-07T00:00:01+00:00",
            "message_type": "GPS_RAW_INT",
            "time_usec": 2000,
            "gps_fix_type": 3,
            "satellites_visible": 10,
        },
        {
            "received_at_utc": "2026-12-07T00:00:02+00:00",
            "message_type": "GPS_RAW_INT",
            "time_usec": 3000,
            "gps_fix_type": 3,
            "satellites_visible": 12,
        },
        {
            "received_at_utc": "2026-12-07T00:00:03+00:00",
            "message_type": "GPS_RAW_INT",
            "time_usec": 4000,
            "gps_fix_type": 0,
            "satellites_visible": 255,
        },
    ]
    rep = analyze_telemetry_quality(_make_dataset(LEGACY_V1_SCHEMA, rows))
    sats = rep["gps_quality"]["satellites_visible"]

    assert sats["populated_count"] == 4
    assert sats["valid_count"] == 3
    assert sats["unfiltered_sentinel_255_count"] == 1
    assert sats["min"] == 8
    assert sats["median"] == 10.0
    assert sats["max"] == 12


def test_timestamp_domains_source_grouping_and_ordering():
    rows = [
        # sys=1 GPS boot_us
        {
            "received_at_utc": "2026-12-07T00:00:00+00:00",
            "received_mono_ns": 1000,
            "message_type": "GPS_RAW_INT",
            "src_system": 1,
            "src_component": 1,
            "time_usec": 2000,
            "time_usec_domain": "boot_us",
        },
        # sys=1 GPS unix_epoch_us (different clock domain - must NOT compare to boot_us)
        {
            "received_at_utc": "2026-12-07T00:00:01+00:00",
            "received_mono_ns": 2000,
            "message_type": "GPS_RAW_INT",
            "src_system": 1,
            "src_component": 1,
            "time_usec": 1_796_570_000_000_000,
            "time_usec_domain": "unix_epoch_us",
        },
        # sys=1 HIGHRES_IMU boot_us out-of-order (3000 -> 2500)
        {
            "received_at_utc": "2026-12-07T00:00:01+00:00",  # duplicate UTC timestamp
            "received_mono_ns": 3000,
            "message_type": "HIGHRES_IMU",
            "src_system": 1,
            "src_component": 1,
            "time_usec": 3000,
            "time_usec_domain": "boot_us",
        },
        {
            "received_at_utc": "2026-12-07T00:00:00.500000+00:00",  # out-of-order UTC
            "received_mono_ns": 2500,  # out-of-order mono_ns
            "message_type": "HIGHRES_IMU",
            "src_system": 1,
            "src_component": 1,
            "time_usec": 2500,
            "time_usec_domain": "boot_us",
        },
        # sys=2 ATTITUDE time_boot_ms=100 vs sys=1 ATTITUDE time_boot_ms=5000 (independent sources)
        {
            "received_at_utc": "2026-12-07T00:00:02+00:00",
            "received_mono_ns": 4000,
            "message_type": "ATTITUDE",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 5000,
        },
        {
            "received_at_utc": "naive-no-tz",  # invalid naive UTC timestamp
            "received_mono_ns": 5000,
            "message_type": "ATTITUDE",
            "src_system": 2,
            "src_component": 1,
            "time_boot_ms": 100,
        },
        # GLOBAL_POSITION_INT sharing time_boot_ms=5000 with sys=1 ATTITUDE (NOT duplicate row)
        {
            "received_at_utc": "2026-12-07T00:00:03+00:00",
            "received_mono_ns": 6000,
            "message_type": "GLOBAL_POSITION_INT",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 5000,
        },
    ]
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows)
    original_index = ds.dataframe.index.tolist()
    original_utc = ds.dataframe["received_at_utc"].tolist()

    rep = analyze_telemetry_quality(ds)
    ts = rep["timestamp_quality"]

    # DataFrame order was never mutated in place
    assert ds.dataframe.index.tolist() == original_index
    assert ds.dataframe["received_at_utc"].tolist() == original_utc

    assert ts["received_at_utc"]["duplicate_count"] == 1
    assert ts["received_at_utc"]["out_of_order_count"] == 1
    assert ts["received_at_utc"]["invalid_count"] == 1
    assert ts["received_mono_ns"]["out_of_order_count"] == 1
    assert ts["time_usec"]["clock_domain_status"] == "tagged"
    assert ts["time_usec"]["domains_observed"] == {"boot_us": 3, "unix_epoch_us": 1}
    assert ts["time_usec"]["by_stream"]["sys=1/comp=1/HIGHRES_IMU/boot_us"]["out_of_order_count"] == 1
    # sys=1 GPS_RAW_INT boot_us and unix_epoch_us are separate streams -> 0 out_of_order
    assert ts["time_usec"]["by_stream"]["sys=1/comp=1/GPS_RAW_INT/boot_us"]["out_of_order_count"] == 0
    # sys=2 time_boot_ms=100 after sys=1 time_boot_ms=5000 is NOT out-of-order across systems
    assert ts["time_boot_ms"]["out_of_order_count"] == 0
    # Repeated time_boot_ms across ATTITUDE and GLOBAL_POSITION_INT is NOT a duplicate sample
    assert rep["duplicate_analysis"]["exact_duplicate_rows"] == 0
    assert rep["duplicate_analysis"]["identifiable_sample_duplicates"]["total"] == 0


def test_legacy_untagged_timestamps_and_exact_duplicates():
    base_gps = {
        "received_at_utc": "2026-12-07T00:00:00+00:00",
        "message_type": "GPS_RAW_INT",
        "time_usec": 1000,
        "latitude_deg": 47.0,
        "longitude_deg": 8.0,
        "altitude_m": 488.0,
        "gps_fix_type": 3,
        "satellites_visible": 10,
        "gps_eph_m": 0.7,
        "gps_epv_m": 1.1,
        "gps_velocity_mps": 0.1,
        "gps_course_deg": 90.0,
    }
    imu_row = {
        "received_at_utc": "2026-12-07T00:00:01+00:00",
        "message_type": "HIGHRES_IMU",
        "time_usec": 500,  # smaller than GPS 1000, separate message stream -> not out of order
    }
    rep = analyze_telemetry_quality(
        _make_dataset(LEGACY_V1_SCHEMA, [base_gps, dict(base_gps), imu_row])
    )

    assert rep["timestamp_quality"]["received_mono_ns"]["present_in_schema"] is False
    assert rep["timestamp_quality"]["time_usec"]["clock_domain_status"] == "ambiguous_untagged"
    assert rep["timestamp_quality"]["time_usec"]["out_of_order_count"] == 0
    assert rep["duplicate_analysis"]["exact_duplicate_rows"] == 1
    assert rep["duplicate_analysis"]["identifiable_sample_duplicates"]["usec_stream_duplicates"] == 1


def test_gps_sensor_numeric_validity_and_determinism():
    rows = [
        {
            "received_at_utc": "2026-12-07T00:00:00+00:00",
            "received_mono_ns": 100,
            "message_type": "GPS_RAW_INT",
            "src_system": 1,
            "src_component": 1,
            "time_usec": 1000,
            "time_usec_domain": "boot_us",
            "gps_fix_type": 1,
            "gps_position_valid": False,
        },
        {
            "received_at_utc": "2026-12-07T00:00:01+00:00",
            "received_mono_ns": 200,
            "message_type": "GPS_RAW_INT",
            "src_system": 1,
            "src_component": 1,
            "time_usec": 2000,
            "time_usec_domain": "boot_us",
            "gps_fix_type": 3,
            "gps_position_valid": True,
            "satellites_visible": 11,
            "gps_hdop": 0.8,
            "gps_h_acc_m": 1.2,
        },
        {
            "received_at_utc": "2026-12-07T00:00:02+00:00",
            "received_mono_ns": 300,
            "message_type": "SYS_STATUS",
            "src_system": 1,
            "src_component": 1,
            "sys_sensors_present": 63,
            "sys_sensors_enabled": 63,
            "sys_sensors_health": 63,
            "sys_cpu_load_pct": 25.0,
        },
        {
            "received_at_utc": "2026-12-07T00:00:03+00:00",
            "received_mono_ns": 400,
            "message_type": "ESTIMATOR_STATUS",
            "src_system": 1,
            "src_component": 1,
            "time_usec": 3000,
            "time_usec_domain": "boot_us",
            "est_flags": 319,
            "est_vel_ratio": 0.1,
        },
    ]
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        rows,
        invalid_numeric_count=4,
        invalid_boolean_count=1,
    )
    rep1 = analyze_telemetry_quality(ds)
    rep2 = analyze_telemetry_quality(ds)

    assert rep1 == rep2
    assert rep1["gps_quality"]["fix_type_distribution"] == {"1": 1, "3": 1}
    assert rep1["gps_quality"]["validity"]["valid_position_count"] == 1
    assert rep1["gps_quality"]["validity"]["invalid_or_no_fix_count"] == 1
    assert rep1["gps_quality"]["satellites_visible"]["min"] == 11
    assert rep1["gps_quality"]["accuracy_fields"]["gps_h_acc_m"]["populated"] == 1
    assert rep1["sensor_availability"]["SYS_STATUS"]["observed_masks"]["sys_sensors_present"] == [63]
    assert rep1["sensor_availability"]["ESTIMATOR_STATUS"]["observed_flags"] == [319]
    assert rep1["numeric_validity"]["invalid_numeric_count"] == 4
    assert rep1["numeric_validity"]["invalid_boolean_count"] == 1


def test_real_datasets_quality_analysis_and_immutability():
    root = Path(__file__).resolve().parent.parent
    for rel, expected_ver in (
        ("data/telemetry.csv", "legacy_v1"),
        ("data/telemetry_v2.csv", "integrity_v2"),
    ):
        path = root / rel
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        ds = load_telemetry_csv(path)
        rep = analyze_telemetry_quality(ds)
        assert rep["dataset_summary"]["schema_version"] == expected_ver
        assert rep["field_completeness"]["overall_completeness_pct"] == 100.0
        assert rep["numeric_validity"]["invalid_numeric_count"] == 0
        assert hashlib.sha256(path.read_bytes()).hexdigest() == before
