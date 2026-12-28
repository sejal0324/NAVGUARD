import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from telemetry_analysis.baseline_analyzer import (
    REQUIRED_NORMAL_MESSAGE_TYPES,
    BaselineAcceptanceCriteria,
    BaselineAnalysisError,
    aggregate_baseline_runs,
    compute_numeric_distribution,
    evaluate_baseline_run,
)
from telemetry_analysis.loader import TelemetryDataset, load_telemetry_csv
from telemetry_analysis.schema import (
    INTEGRITY_V2_1_SCHEMA,
    INTEGRITY_V2_SCHEMA,
    SchemaProfile,
)


def _make_dataset(profile: SchemaProfile, rows: list[dict[str, object]]) -> TelemetryDataset:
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

    int_dtypes = {
        "received_mono_ns": "UInt64",
        "time_usec": "UInt64",
        "time_boot_ms": "UInt32",
        "src_system": "UInt8",
        "src_component": "UInt8",
        "gps_fix_type": "UInt8",
        "satellites_visible": "UInt8",
        "imu_fields_updated": "UInt16",
        "hb_type": "UInt8",
        "hb_autopilot": "UInt8",
        "hb_base_mode": "UInt8",
        "hb_custom_mode": "UInt32",
        "hb_px4_main_mode": "UInt8",
        "hb_px4_sub_mode": "UInt8",
        "hb_system_status": "UInt8",
        "hb_mavlink_version": "UInt8",
        "est_flags": "UInt16",
        "sys_sensors_present": "UInt32",
        "sys_sensors_enabled": "UInt32",
        "sys_sensors_health": "UInt32",
        "sys_sensors_present_extended": "UInt32",
        "sys_sensors_enabled_extended": "UInt32",
        "sys_sensors_health_extended": "UInt32",
        "sys_battery_remaining_pct": "Int8",
        "sys_errors_comm": "UInt16",
    }
    for col, dt in int_dtypes.items():
        if col in df.columns:
            df[col] = df[col].astype(dt)

    return TelemetryDataset(
        dataframe=df,
        schema_version=profile.version,
        schema_profile=profile,
        source_path=Path("synthetic_normal.csv"),
        metadata={
            "num_records": len(df),
            "num_columns": len(df.columns),
            "schema_version": profile.version,
            "schema_description": profile.description,
            "column_validation_status": "VALID",
            "missing_value_count": int(df.isna().sum().sum()),
            "invalid_numeric_count": 0,
            "invalid_boolean_count": 0,
            "columns": tuple(df.columns),
            "timestamp_domains": dict(profile.timestamp_domains),
        },
    )


def _build_synthetic_flight_rows(
    *,
    num_steps: int = 40,
    dt_ns: int = 100_000_000,
    airborne: bool = True,
    gps_offset_lon_deg: float = 0.0,
    include_estimator: bool = True,
    invalid_gps_indices: set[int] | None = None,
    missing_hdop_on_step: int | None = None,
    schema_profile: SchemaProfile = INTEGRITY_V2_1_SCHEMA,
) -> list[dict[str, object]]:
    """Build a complete synthetic flight dataset across all 8 required message types."""
    rows: list[dict[str, object]] = []
    invalid_gps_indices = invalid_gps_indices or set()
    t0_mono = 1_000_000_000_000
    base_lat = 47.397742
    base_lon = 8.545594

    for idx in range(num_steps):
        mono_base = t0_mono + idx * dt_ns
        frac = idx / max(1, num_steps - 1)
        rel_alt = 15.0 * math_tri(frac) if airborne else 0.01
        north_m = 25.0 * frac if airborne else 0.0
        east_m = 10.0 * math_tri(frac) if airborne else 0.0
        vel_x = 3.5 if airborne and 0.1 < frac < 0.9 else 0.01
        vel_y = 1.2 if airborne and 0.2 < frac < 0.8 else 0.0
        lat = base_lat + north_m / 111_111.0
        lon = base_lon + east_m / (111_111.0 * 0.6769)
        boot_ms = 1_000 + idx * (dt_ns // 1_000_000)
        boot_us = boot_ms * 1_000

        def _ts_fields(offset_ns: int) -> dict[str, object]:
            t_mono = mono_base + offset_ns
            sec = t_mono // 1_000_000_000
            nsec = t_mono % 1_000_000_000
            return {
                "received_at_utc": f"2026-12-07T07:00:{sec % 60:02d}.{nsec // 1000:06d}+00:00",
                "received_mono_ns": t_mono,
                "src_system": 1,
                "src_component": 1,
            }

        # Note: make strict monotonically increasing seconds using sequential formatting.
        def _ts(offset_ns: int) -> dict[str, object]:
            t_mono = mono_base + offset_ns
            rel_s = (t_mono - t0_mono) / 1e9
            mins = int(rel_s // 60)
            rem_s = rel_s - mins * 60
            return {
                "received_at_utc": f"2026-12-07T07:{mins:02d}:{rem_s:09.6f}+00:00",
                "received_mono_ns": t_mono,
                "src_system": 1,
                "src_component": 1,
            }

        # 1. GLOBAL_POSITION_INT slightly before GPS_RAW_INT
        gpos_row = {
            **_ts(1_000_000),
            "message_type": "GLOBAL_POSITION_INT",
            "time_boot_ms": boot_ms,
            "gpos_latitude_deg": lat,
            "gpos_longitude_deg": lon,
            "gpos_altitude_m": 488.2 + rel_alt,
            "gpos_relative_altitude_m": rel_alt,
            "gpos_velocity_x_mps": vel_x,
            "gpos_velocity_y_mps": vel_y,
            "gpos_velocity_z_mps": 0.0,
            "gpos_heading_deg": 90.0,
        }
        rows.append(gpos_row)

        # 2. GPS_RAW_INT
        fix_valid = idx not in invalid_gps_indices
        gps_row: dict[str, object] = {
            **_ts(2_000_000),
            "message_type": "GPS_RAW_INT",
            "time_usec": boot_us,
            "time_usec_domain": "boot_us",
            "gps_latitude_deg": lat,
            "gps_longitude_deg": lon + gps_offset_lon_deg,
            "gps_altitude_m": 488.2 + rel_alt,
            "gps_alt_ellipsoid_m": 535.0 + rel_alt,
            "gps_fix_type": 3 if fix_valid else 1,
            "satellites_visible": 10,
            "gps_hdop": np.nan if idx == missing_hdop_on_step else 0.75,
            "gps_vdop": 1.1,
            "gps_h_acc_m": 0.9,
            "gps_v_acc_m": 1.78,
            "gps_vel_acc_mps": 0.4,
            "gps_velocity_mps": float(np.hypot(vel_x, vel_y)),
            "gps_course_deg": 20.0,
            # Intentionally leave gps_yaw_deg unpopulated (0% optional as in SITL)
        }
        if "gps_position_valid" in schema_profile.columns:
            gps_row["gps_position_valid"] = fix_valid
        rows.append(gps_row)

        # 3. LOCAL_POSITION_NED
        rows.append(
            {
                **_ts(3_000_000),
                "message_type": "LOCAL_POSITION_NED",
                "time_boot_ms": boot_ms,
                "position_x_m": north_m,
                "position_y_m": east_m,
                "position_z_m": -rel_alt,
                "local_velocity_x_mps": vel_x,
                "local_velocity_y_mps": vel_y,
                "local_velocity_z_mps": 0.0,
            }
        )

        # 4. ATTITUDE
        rows.append(
            {
                **_ts(4_000_000),
                "message_type": "ATTITUDE",
                "time_boot_ms": boot_ms,
                "roll_rad": 0.02 if airborne else 0.0,
                "pitch_rad": -0.04 if airborne else 0.0,
                "yaw_rad": 1.58,
                "roll_speed_rad_s": 0.01,
                "pitch_speed_rad_s": 0.01,
                "yaw_speed_rad_s": 0.0,
            }
        )

        # 5. HIGHRES_IMU (alternate full vs partial mask to mimic SITL caching)
        rows.append(
            {
                **_ts(5_000_000),
                "message_type": "HIGHRES_IMU",
                "time_usec": boot_us,
                "time_usec_domain": "boot_us",
                "accel_x_mps2": 0.1,
                "accel_y_mps2": -0.05,
                "accel_z_mps2": -9.81,
                "gyro_x_rad_s": 0.002,
                "gyro_y_rad_s": -0.001,
                "gyro_z_rad_s": 0.0,
                "mag_x_gauss": 0.21,
                "mag_y_gauss": 0.01,
                "mag_z_gauss": 0.43,
                "abs_pressure_hpa": 955.0 - 0.12 * rel_alt,
                "diff_pressure_hpa": 0.0,
                "pressure_alt_m": 488.2 + rel_alt,
                "temperature_c": 24.5,
                "imu_fields_updated": 7167 if idx % 2 == 0 else 63,
            }
        )

        if idx % 5 == 0:
            rows.append(
                {
                    **_ts(6_000_000),
                    "message_type": "SYS_STATUS",
                    "sys_sensors_present": 1124122671,
                    "sys_sensors_enabled": 1124188207,
                    "sys_sensors_health": 1126222143,
                    "sys_sensors_present_extended": 0,
                    "sys_sensors_enabled_extended": 0,
                    "sys_sensors_health_extended": 1,
                    "sys_cpu_load_pct": 45.0,
                    "sys_battery_voltage_v": 16.4,
                    # sys_battery_current_a intentionally omitted (0% optional)
                    "sys_battery_remaining_pct": 95,
                    "sys_drop_rate_comm_pct": 0.0,
                    "sys_errors_comm": 0,
                }
            )
            if include_estimator:
                rows.append(
                    {
                        **_ts(7_000_000),
                        "message_type": "ESTIMATOR_STATUS",
                        "time_usec": boot_us,
                        "time_usec_domain": "boot_us",
                        "est_flags": 959,
                        "est_vel_ratio": 0.02,
                        "est_pos_horiz_ratio": 0.015,
                        "est_pos_vert_ratio": 0.01,
                        "est_mag_ratio": 0.025,
                        # est_hagl_ratio & est_tas_ratio intentionally omitted (0% optional)
                        "est_pos_horiz_accuracy_m": 0.18,
                        "est_pos_vert_accuracy_m": 0.22,
                    }
                )
            rows.append(
                {
                    **_ts(8_000_000),
                    "message_type": "HEARTBEAT",
                    "hb_type": 2,
                    "hb_autopilot": 12,
                    "hb_base_mode": 157 if airborne else 29,
                    "hb_custom_mode": 50593792,
                    "hb_px4_main_mode": 4,
                    "hb_px4_sub_mode": 3,
                    "hb_system_status": 4 if airborne else 0,
                    "hb_mavlink_version": 3,
                }
            )

    return rows


def math_tri(frac: float) -> float:
    """Smooth triangle ramp from 0 -> 1 -> 0 over [0, 1]."""
    return 2.0 * frac if frac <= 0.5 else 2.0 * (1.0 - frac)


def _test_criteria(**overrides: object) -> BaselineAcceptanceCriteria:
    defaults: dict[str, object] = {
        "min_duration_s": 3.0,
        "min_gps_rows": 20,
    }
    defaults.update(overrides)
    return BaselineAcceptanceCriteria(**defaults)


def test_normal_flight_run_accepted_and_stats_computed():
    rows = _build_synthetic_flight_rows(num_steps=40, dt_ns=100_000_000, airborne=True)
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows)
    df_before = ds.dataframe.copy(deep=True)

    result = evaluate_baseline_run(ds, run_id="normal_01", criteria=_test_criteria())

    assert result.acceptance.passed is True
    assert result.acceptance.verdict == "ACCEPTED"
    assert result.acceptance.rejection_reasons == ()
    assert result.schema_version == "integrity_v2.1"
    assert result.gps_raw_int_count == 40
    assert result.flight_kinematics["altitude_excursion_m"] >= 14.0
    assert result.flight_kinematics["horizontal_path_span_m"] >= 25.0
    assert result.flight_kinematics["peak_horizontal_speed_mps"] >= 3.0

    # Unpopulated optional fields must remain explicit available=False, never imputed as 0.
    assert result.signal_statistics["gps_raw_int"]["gps_yaw_deg"]["available"] is False
    assert result.signal_statistics["gps_raw_int"]["gps_yaw_deg"]["median"] is None
    assert result.signal_statistics["estimator_status"]["est_hagl_ratio"]["available"] is False
    assert result.signal_statistics["sys_status"]["sys_battery_current_a"]["available"] is False

    # IMU mask provenance and caching note preserved.
    imu_stats = result.signal_statistics["highres_imu"]
    assert imu_stats["imu_fields_updated_mask_counts"] == {"63": 20, "7167": 20}
    assert "cached" in imu_stats["caching_note"].lower()
    assert len(result.correlation_and_provenance_notes) >= 3

    # Strict allow_nan=False JSON serialization must succeed cleanly.
    parsed = json.loads(result.to_json())
    assert parsed["acceptance"]["verdict"] == "ACCEPTED"

    # Input DataFrame must remain completely unmutated.
    pd.testing.assert_frame_equal(ds.dataframe, df_before)


def test_static_ground_capture_rejected_by_flight_criteria():
    rows = _build_synthetic_flight_rows(num_steps=40, dt_ns=100_000_000, airborne=False)
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows)

    flight_eval = evaluate_baseline_run(ds, run_id="static_ground", criteria=_test_criteria())
    assert flight_eval.acceptance.passed is False
    assert flight_eval.acceptance.verdict == "REJECTED"
    assert len(flight_eval.acceptance.rejection_reasons) == 3
    assert any("altitude excursion" in r.lower() for r in flight_eval.acceptance.rejection_reasons)
    assert any("horizontal span" in r.lower() for r in flight_eval.acceptance.rejection_reasons)
    assert any("horizontal speed" in r.lower() for r in flight_eval.acceptance.rejection_reasons)

    # Disabling airborne motion accepts it as a pure pipeline/static diagnostic capture.
    static_eval = evaluate_baseline_run(
        ds,
        run_id="static_diag",
        criteria=_test_criteria(require_airborne_motion=False),
    )
    assert static_eval.acceptance.passed is True


def test_rejection_on_schema_missing_message_completeness_fix_and_anomalies():
    # 1. Wrong schema version (integrity_v2 instead of integrity_v2.1)
    v2_rows = _build_synthetic_flight_rows(
        num_steps=35, schema_profile=INTEGRITY_V2_SCHEMA
    )
    v2_eval = evaluate_baseline_run(
        _make_dataset(INTEGRITY_V2_SCHEMA, v2_rows),
        run_id="wrong_schema",
        criteria=_test_criteria(),
    )
    assert v2_eval.acceptance.passed is False
    assert any("Schema version" in r for r in v2_eval.acceptance.rejection_reasons)

    # 2. Missing required ESTIMATOR_STATUS message type
    no_est_rows = _build_synthetic_flight_rows(num_steps=35, include_estimator=False)
    no_est_eval = evaluate_baseline_run(
        _make_dataset(INTEGRITY_V2_1_SCHEMA, no_est_rows),
        run_id="no_est",
        criteria=_test_criteria(),
    )
    assert no_est_eval.acceptance.passed is False
    assert any("ESTIMATOR_STATUS" in r for r in no_est_eval.acceptance.rejection_reasons)

    # 3. Missing expected field value (<100% completeness)
    incomplete_rows = _build_synthetic_flight_rows(num_steps=35, missing_hdop_on_step=10)
    inc_eval = evaluate_baseline_run(
        _make_dataset(INTEGRITY_V2_1_SCHEMA, incomplete_rows),
        run_id="incomplete",
        criteria=_test_criteria(),
    )
    assert inc_eval.acceptance.passed is False
    assert any("completeness" in r.lower() for r in inc_eval.acceptance.rejection_reasons)

    # 4. Invalid GPS fix rows dropped by alignment
    bad_fix_rows = _build_synthetic_flight_rows(num_steps=35, invalid_gps_indices={12, 13})
    fix_eval = evaluate_baseline_run(
        _make_dataset(INTEGRITY_V2_1_SCHEMA, bad_fix_rows),
        run_id="bad_fix",
        criteria=_test_criteria(),
    )
    assert fix_eval.acceptance.passed is False
    assert any("GPS fix" in r for r in fix_eval.acceptance.rejection_reasons)

    # 5. M3.4.1 divergence anomaly (50 m longitude offset ~ 0.00067 deg)
    anom_rows = _build_synthetic_flight_rows(num_steps=35, gps_offset_lon_deg=0.001)
    anom_eval = evaluate_baseline_run(
        _make_dataset(INTEGRITY_V2_1_SCHEMA, anom_rows),
        run_id="divergent_anom",
        criteria=_test_criteria(),
    )
    assert anom_eval.acceptance.passed is False
    assert any("anomaly" in r.lower() for r in anom_eval.acceptance.rejection_reasons)


def test_aggregate_three_runs_and_partial_set_handling():
    crit = _test_criteria()
    runs = []
    for idx in range(1, 4):
        rows = _build_synthetic_flight_rows(num_steps=35, dt_ns=100_000_000, airborne=True)
        runs.append(
            evaluate_baseline_run(
                _make_dataset(INTEGRITY_V2_1_SCHEMA, rows),
                run_id=f"run0{idx}",
                criteria=crit,
            )
        )

    agg = aggregate_baseline_runs(runs, expected_run_count=3)
    assert agg.run_count == 3
    assert agg.accepted_run_count == 3
    assert agg.rejected_run_count == 0
    assert agg.is_complete_baseline_set is True
    assert agg.schema_versions == ("integrity_v2.1",)
    assert agg.cross_run_summary["navigation_consistency.horizontal_residual_m"]["available_run_count"] == 3
    assert agg.cross_run_summary["gps_raw_int.satellites_visible"]["median_of_medians"] == 10.0

    # Strict JSON check
    parsed = json.loads(agg.to_json())
    assert parsed["is_complete_baseline_set"] is True

    # Two runs (< expected 3) OR presence of 1 rejected run must be marked incomplete.
    partial_agg = aggregate_baseline_runs(runs[:2], expected_run_count=3)
    assert partial_agg.is_complete_baseline_set is False

    static_ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        _build_synthetic_flight_rows(num_steps=35, airborne=False),
    )
    static_eval = evaluate_baseline_run(static_ds, run_id="static_reject", criteria=crit)
    mixed_agg = aggregate_baseline_runs([*runs, static_eval], expected_run_count=3)
    assert mixed_agg.accepted_run_count == 3
    assert mixed_agg.rejected_run_count == 1
    assert mixed_agg.is_complete_baseline_set is False
    assert mixed_agg.rejected_run_ids == ("static_reject",)


def test_numeric_distribution_and_validation_errors():
    empty_dist = compute_numeric_distribution(pd.Series([np.nan, np.inf, -np.inf]))
    assert empty_dist["available"] is False
    assert empty_dist["populated_count"] == 0
    assert empty_dist["missing_count"] == 3
    assert empty_dist["median"] is None

    single_dist = compute_numeric_distribution(pd.Series([42.5, np.nan]))
    assert single_dist["available"] is True
    assert single_dist["populated_count"] == 1
    assert single_dist["missing_count"] == 1
    assert single_dist["std"] == 0.0
    assert single_dist["median"] == 42.5

    with pytest.raises(BaselineAnalysisError):
        BaselineAcceptanceCriteria(min_duration_s=-1.0)
    with pytest.raises(BaselineAnalysisError):
        aggregate_baseline_runs([])
    with pytest.raises(BaselineAnalysisError):
        evaluate_baseline_run(object())  # type: ignore[arg-type]


def test_real_diagnostic_capture_m2_1_evaluation_non_destructive():
    csv_path = Path("data/telemetry_m2_1.csv")
    if not csv_path.exists():
        pytest.skip("data/telemetry_m2_1.csv not present")

    sha_before = hashlib.sha256(csv_path.read_bytes()).hexdigest()
    dataset = load_telemetry_csv(csv_path)

    flight_eval = evaluate_baseline_run(dataset, run_id="telemetry_m2_1_flight_check")
    assert flight_eval.acceptance.passed is False
    assert flight_eval.schema_version == "integrity_v2.1"
    assert flight_eval.total_records == 78705
    assert flight_eval.gps_raw_int_count == 8843
    assert flight_eval.anomaly_summary["navigation_consistency_event_count"] == 0
    assert set(flight_eval.sensor_availability_summary["observed_message_types"]) == set(
        REQUIRED_NORMAL_MESSAGE_TYPES
    )
    assert flight_eval.sensor_availability_summary["unpopulated_optional_fields"] == [
        "ESTIMATOR_STATUS.est_hagl_ratio",
        "ESTIMATOR_STATUS.est_tas_ratio",
        "GPS_RAW_INT.gps_yaw_deg",
        "SYS_STATUS.sys_battery_current_a",
    ]

    static_eval = evaluate_baseline_run(
        dataset,
        run_id="telemetry_m2_1_static_check",
        criteria=BaselineAcceptanceCriteria(require_airborne_motion=False),
    )
    assert static_eval.acceptance.passed is True

    sha_after = hashlib.sha256(csv_path.read_bytes()).hexdigest()
    assert sha_before == sha_after
