import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from telemetry_analysis.fault_injection import (
    FaultInjectionError,
    FaultScenarioConfig,
    build_standard_m37_scenarios,
    compute_file_sha256,
    evaluate_scenario_feature_response,
    inject_fault_scenario,
    inject_fault_scenarios,
    save_injected_experiment,
    validate_source_dataset_for_injection,
    verify_injection_integrity,
)
from telemetry_analysis.loader import TelemetryDataset, load_telemetry_csv
from telemetry_analysis.multisensor_features import (
    FEATURE_STATUS_VALID,
    GRAVITY_STANDARD_MPS2,
    extract_multisensor_features,
)
from telemetry_analysis.navigation_features import (
    extract_gps_consistency_features,
    haversine_distance_m,
)
from telemetry_analysis.schema import INTEGRITY_V2_1_SCHEMA


def _make_dataset(profile, rows: list[dict[str, object]]) -> TelemetryDataset:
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
        source_path=Path("synthetic_source.csv"),
        metadata={
            "num_records": len(df),
            "num_columns": len(df.columns),
            "schema_version": profile.version,
            "schema_description": profile.description,
            "column_validation_status": "VALID",
            "missing_value_count": int(df.isna().sum().sum()),
            "invalid_numeric_count": 0,
            "invalid_boolean_count": 0,
            "columns": profile.columns,
            "timestamp_domains": dict(profile.timestamp_domains),
        },
    )


def _synthetic_flight_rows() -> list[dict[str, object]]:
    """Build deterministic multi-tick synthetic telemetry covering pre, fault, and post recovery windows."""
    rows: list[dict[str, object]] = []
    lat0 = 47.3979711
    lon0 = 8.5461637
    # 12 ticks spaced by 50 ms: 3 pre, 5 injection window, 4 post recovery
    for idx in range(12):
        t_ns = 1_000_000_000 + idx * 50_000_000
        east_m = idx * 0.25  # moving East at 5.0 m/s
        lon_step = lon0 + math.degrees(east_m / (6_371_008.8 * math.cos(math.radians(lat0))))
        rows.append(
            {
                "received_at_utc": f"2026-12-07T09:00:00.{idx * 50:03d}000+00:00",
                "received_mono_ns": t_ns,
                "message_type": "ATTITUDE",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 1000 + idx * 50,
                "roll_rad": 0.0,
                "pitch_rad": 0.0,
                "yaw_rad": math.pi / 2.0,
                "roll_speed_rad_s": 0.0,
                "pitch_speed_rad_s": 0.0,
                "yaw_speed_rad_s": 0.0,
            }
        )
        rows.append(
            {
                "received_at_utc": f"2026-12-07T09:00:00.{idx * 50 + 5:03d}000+00:00",
                "received_mono_ns": t_ns + 5_000_000,
                "message_type": "HIGHRES_IMU",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_005_000 + idx * 50_000,
                "time_usec_domain": "boot_us",
                "accel_x_mps2": 0.0,
                "accel_y_mps2": 0.0,
                "accel_z_mps2": -GRAVITY_STANDARD_MPS2,
                "gyro_x_rad_s": 0.0,
                "gyro_y_rad_s": 0.0,
                "gyro_z_rad_s": 0.0,
                "mag_x_gauss": 0.0,
                "mag_y_gauss": -0.25,
                "mag_z_gauss": 0.42,
                "abs_pressure_hpa": 955.0,
                "diff_pressure_hpa": 0.0,
                "pressure_alt_m": 500.0,
                "temperature_c": 15.0,
                "imu_fields_updated": 7167,
            }
        )
        rows.append(
            {
                "received_at_utc": f"2026-12-07T09:00:00.{idx * 50 + 10:03d}000+00:00",
                "received_mono_ns": t_ns + 10_000_000,
                "message_type": "GLOBAL_POSITION_INT",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 1010 + idx * 50,
                "gpos_latitude_deg": lat0,
                "gpos_longitude_deg": lon_step,
                "gpos_altitude_m": 503.0,
                "gpos_relative_altitude_m": 15.0,
                "gpos_velocity_x_mps": 0.0,
                "gpos_velocity_y_mps": 5.0,
                "gpos_velocity_z_mps": 0.0,
                "gpos_heading_deg": 90.0,
            }
        )
        rows.append(
            {
                "received_at_utc": f"2026-12-07T09:00:00.{idx * 50 + 15:03d}000+00:00",
                "received_mono_ns": t_ns + 15_000_000,
                "message_type": "LOCAL_POSITION_NED",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 1015 + idx * 50,
                "position_x_m": 0.0,
                "position_y_m": east_m,
                "position_z_m": -15.0,
                "local_velocity_x_mps": 0.0,
                "local_velocity_y_mps": 5.0,
                "local_velocity_z_mps": 0.0,
            }
        )
        rows.append(
            {
                "received_at_utc": f"2026-12-07T09:00:00.{idx * 50 + 20:03d}000+00:00",
                "received_mono_ns": t_ns + 20_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_020_000 + idx * 50_000,
                "time_usec_domain": "boot_us",
                "gps_latitude_deg": lat0,
                "gps_longitude_deg": lon_step,
                "gps_altitude_m": 503.0,
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 10,
                "gps_hdop": 0.7,
                "gps_h_acc_m": 0.9,
                "gps_velocity_mps": 5.0,
                "gps_course_deg": 90.0,
            }
        )
        if idx in (0, 6):
            rows.append(
                {
                    "received_at_utc": f"2026-12-07T09:00:00.{idx * 50 + 22:03d}000+00:00",
                    "received_mono_ns": t_ns + 22_000_000,
                    "message_type": "ESTIMATOR_STATUS",
                    "src_system": 1,
                    "src_component": 1,
                    "time_usec": 1_022_000 + idx * 50_000,
                    "time_usec_domain": "boot_us",
                    "est_flags": 831,
                    "est_vel_ratio": 0.01,
                    "est_pos_horiz_ratio": 0.01,
                    "est_pos_vert_ratio": 0.01,
                    "est_mag_ratio": 0.01,
                    "est_pos_horiz_accuracy_m": 0.15,
                    "est_pos_vert_accuracy_m": 0.17,
                }
            )
    return rows


def test_immutability_determinism_ground_truth_and_save_roundtrip(tmp_path: Path):
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, _synthetic_flight_rows())
    df_orig = ds.dataframe.copy(deep=True)

    # Rows 15..39 span ticks 3..7 (5 GPS_RAW_INT rows)
    sc = FaultScenarioConfig(
        scenario_id="unit_offset",
        scenario_name="Unit GPS Offset",
        description="30 m North + 40 m East -> 50 m offset",
        fault_type="gps_constant_offset",
        start_row=15,
        end_row=39,
        seed=42,
        params={"offset_north_m": 30.0, "offset_east_m": 40.0},
    )

    res_a = inject_fault_scenario(ds, sc)
    res_b = inject_fault_scenario(ds, sc)

    # Original dataset completely unmodified
    pd.testing.assert_frame_equal(ds.dataframe, df_orig)
    # Deterministic output & manifest
    pd.testing.assert_frame_equal(res_a.dataset.dataframe, res_b.dataset.dataframe)
    assert res_a.manifest == res_b.manifest

    saved = save_injected_experiment(res_a, tmp_path / "m3_7")
    assert saved.generated_csv_path is not None and saved.generated_csv_path.exists()
    assert saved.manifest_path is not None and saved.manifest_path.exists()
    assert saved.generated_sha256 == compute_file_sha256(saved.generated_csv_path)

    # Reload via official NAVGUARD loader cleanly
    reloaded = load_telemetry_csv(saved.generated_csv_path)
    assert reloaded.schema_version == "integrity_v2.1"
    assert len(reloaded.dataframe) == len(ds.dataframe)
    assert reloaded.metadata["invalid_numeric_count"] == 0
    assert reloaded.metadata["invalid_boolean_count"] == 0

    # Manifest parses with strict valid JSON and matches expected row count
    parsed_manifest = json.loads(saved.manifest_path.read_text(encoding="utf-8"))
    assert parsed_manifest["modified_row_count"] == 5
    assert parsed_manifest["modified_fields"] == ["gps_latitude_deg", "gps_longitude_deg"]
    assert parsed_manifest["generated_dataset_sha256"] == saved.generated_sha256


def test_gps_constant_offset_latitude_scaling_and_unrelated_preservation():
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, _synthetic_flight_rows())
    df = ds.dataframe
    gps_rows = [i for i in range(len(df)) if df["message_type"].iloc[i] == "GPS_RAW_INT"]
    start_row, end_row = gps_rows[3], gps_rows[7]

    sc = FaultScenarioConfig(
        scenario_id="offset_50m",
        scenario_name="Offset 50 m East",
        description="50 m East offset at 47.4 N",
        fault_type="gps_constant_offset",
        start_row=start_row,
        end_row=end_row,
        params={"offset_north_m": 0.0, "offset_east_m": 50.0},
    )
    res = inject_fault_scenario(ds, sc)
    inj_df = res.dataset.dataframe

    # Fused GPOS outputs, timestamps, and pre/post GPS rows unchanged
    for col in ("received_mono_ns", "received_at_utc", "gpos_latitude_deg", "gpos_longitude_deg", "accel_z_mps2"):
        pd.testing.assert_series_equal(inj_df[col], df[col])

    # Pre and post recovery GPS rows identical
    for idx in gps_rows[:3] + gps_rows[8:]:
        assert inj_df["gps_latitude_deg"].iloc[idx] == df["gps_latitude_deg"].iloc[idx]
        assert inj_df["gps_longitude_deg"].iloc[idx] == df["gps_longitude_deg"].iloc[idx]

    # Inside window: haversine offset == 50.0 m accurately using cosine latitude scaling
    for idx in gps_rows[3:8]:
        dist = haversine_distance_m(
            float(df["gps_latitude_deg"].iloc[idx]),
            float(df["gps_longitude_deg"].iloc[idx]),
            float(inj_df["gps_latitude_deg"].iloc[idx]),
            float(inj_df["gps_longitude_deg"].iloc[idx]),
        )
        assert dist == pytest.approx(50.0, abs=1e-3)

    resp = evaluate_scenario_feature_response(ds, res)
    assert resp["m33_feature_responses"]["horizontal_residual_m"]["in_window_stats"]["median"] == pytest.approx(50.0, abs=0.2)
    assert resp["m33_feature_responses"]["horizontal_residual_m"]["max_abs_delta_post_window"] == pytest.approx(0.0, abs=1e-9)


def test_gps_gradual_drift_and_freeze():
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, _synthetic_flight_rows())
    gps_rows = [i for i in range(len(ds.dataframe)) if ds.dataframe["message_type"].iloc[i] == "GPS_RAW_INT"]

    # Gradual drift 0 -> 40 m North across 5 samples
    sc_drift = FaultScenarioConfig(
        scenario_id="drift_40m",
        scenario_name="Drift 0 to 40m",
        description="Linear northward drift",
        fault_type="gps_gradual_drift",
        start_row=gps_rows[3],
        end_row=gps_rows[7],
        params={"start_north_m": 0.0, "start_east_m": 0.0, "end_north_m": 40.0, "end_east_m": 0.0},
    )
    res_drift = inject_fault_scenario(ds, sc_drift)
    mags = [r["details"]["drift_magnitude_m"] for r in res_drift.manifest["row_modifications"]]
    assert mags[0] == pytest.approx(0.0, abs=1e-9)
    assert mags[-1] == pytest.approx(40.0, abs=1e-9)
    assert all(mags[i] < mags[i + 1] for i in range(len(mags) - 1))

    resp_drift = evaluate_scenario_feature_response(ds, res_drift)
    assert resp_drift["m33_feature_responses"]["horizontal_residual_m"]["in_window_stats"]["max"] == pytest.approx(40.0, abs=0.2)
    assert resp_drift["m33_feature_responses"]["horizontal_residual_m"]["max_abs_delta_post_window"] == pytest.approx(0.0, abs=1e-9)

    # GPS freeze over moving window
    sc_freeze = FaultScenarioConfig(
        scenario_id="freeze",
        scenario_name="GPS Freeze",
        description="Hold lat/lon at sample 3",
        fault_type="gps_position_freeze",
        start_row=gps_rows[3],
        end_row=gps_rows[7],
    )
    res_freeze = inject_fault_scenario(ds, sc_freeze)
    inj_freeze_df = res_freeze.dataset.dataframe
    ref_lat = ds.dataframe["gps_latitude_deg"].iloc[gps_rows[3]]
    ref_lon = ds.dataframe["gps_longitude_deg"].iloc[gps_rows[3]]
    for pos in gps_rows[3:8]:
        assert inj_freeze_df["gps_latitude_deg"].iloc[pos] == ref_lat
        assert inj_freeze_df["gps_longitude_deg"].iloc[pos] == ref_lon

    resp_freeze = evaluate_scenario_feature_response(ds, res_freeze)
    # 4 steps * 0.25 m/tick East = 1.0 m lag vs moving GPOS by end of freeze
    assert resp_freeze["m33_feature_responses"]["horizontal_residual_m"]["in_window_stats"]["max"] == pytest.approx(1.0, abs=0.05)


def test_gps_missing_and_invalid_measurement_and_roundtrip(tmp_path: Path):
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, _synthetic_flight_rows())
    gps_rows = [i for i in range(len(ds.dataframe)) if ds.dataframe["message_type"].iloc[i] == "GPS_RAW_INT"]

    # Missing GPS interval
    sc_miss = FaultScenarioConfig(
        scenario_id="missing_gps",
        scenario_name="Missing GPS",
        description="Schema-compatible missing GPS fields",
        fault_type="gps_missing_data",
        start_row=gps_rows[3],
        end_row=gps_rows[6],
    )
    res_miss = save_injected_experiment(inject_fault_scenario(ds, sc_miss), tmp_path)
    reloaded_miss = load_telemetry_csv(res_miss.generated_csv_path)  # type: ignore[arg-type]
    assert len(reloaded_miss.dataframe) == len(ds.dataframe)
    assert reloaded_miss.metadata["invalid_numeric_count"] == 0
    assert reloaded_miss.metadata["invalid_boolean_count"] == 0
    pd.testing.assert_series_equal(reloaded_miss.dataframe["received_mono_ns"], ds.dataframe["received_mono_ns"])

    resp_miss = evaluate_scenario_feature_response(ds, res_miss)
    assert resp_miss["m36_nav_aligned_injected"] == resp_miss["m36_nav_aligned_baseline"] - 4
    assert resp_miss["m36_nav_excluded_invalid_gps_injected"] == 4

    # Invalid GPS coordinates
    sc_inv = FaultScenarioConfig(
        scenario_id="invalid_gps",
        scenario_name="Invalid WGS84",
        description="Inject out-of-range finite WGS84 coordinates",
        fault_type="gps_invalid_measurement",
        start_row=gps_rows[4],
        end_row=gps_rows[6],
        params={"invalid_latitude_deg": 95.0, "invalid_longitude_deg": 185.0},
    )
    res_inv = save_injected_experiment(inject_fault_scenario(ds, sc_inv), tmp_path)
    reloaded_inv = load_telemetry_csv(res_inv.generated_csv_path)  # type: ignore[arg-type]
    assert reloaded_inv.metadata["invalid_numeric_count"] == 0
    m33_inv = extract_gps_consistency_features(reloaded_inv)
    assert m33_inv.summary["excluded_invalid_coordinate_pairs"] == 3
    assert m33_inv.summary["consistency_indicator_counts"]["invalid_coordinates"] == 3


def test_imu_accel_bias_spike_and_gyro_bias_and_mask_enforcement():
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, _synthetic_flight_rows())
    imu_rows = [i for i in range(len(ds.dataframe)) if ds.dataframe["message_type"].iloc[i] == "HIGHRES_IMU"]

    # F: Accelerometer bias +2.0 m/s^2 on Z -> accel_norm drops ~2 m/s^2 (since az=-9.80665), vert residual +2.0
    sc_ab = FaultScenarioConfig(
        scenario_id="imu_ab",
        scenario_name="IMU Accel Bias",
        description="Constant +2.0 m/s^2 on accel_z",
        fault_type="imu_accel_bias",
        start_row=imu_rows[3],
        end_row=imu_rows[7],
        params={"axis_biases_mps2": {"accel_z_mps2": 2.0}},
    )
    res_ab = inject_fault_scenario(ds, sc_ab)
    pd.testing.assert_series_equal(res_ab.dataset.dataframe["imu_fields_updated"], ds.dataframe["imu_fields_updated"])
    pd.testing.assert_series_equal(res_ab.dataset.dataframe["accel_x_mps2"], ds.dataframe["accel_x_mps2"])
    resp_ab = evaluate_scenario_feature_response(ds, res_ab)
    assert resp_ab["m36_imu_feature_responses"]["ned_specific_force_vert_residual_mps2"]["max_abs_delta_in_window"] == pytest.approx(2.0, abs=1e-9)
    assert resp_ab["m36_imu_feature_responses"]["ned_specific_force_vert_residual_mps2"]["max_abs_delta_post_window"] == pytest.approx(0.0, abs=1e-9)

    # G: Accelerometer spike +12.0 m/s^2 with seeded noise (deterministic across runs)
    sc_sp = FaultScenarioConfig(
        scenario_id="imu_sp",
        scenario_name="IMU Accel Spike",
        description="Short transient spike",
        fault_type="imu_accel_spike",
        start_row=imu_rows[5],
        end_row=imu_rows[6],
        seed=99,
        params={"axis": "accel_x_mps2", "spike_mps2": 12.0, "jitter_std_mps2": 0.5},
    )
    res_sp1 = inject_fault_scenario(ds, sc_sp)
    res_sp2 = inject_fault_scenario(ds, sc_sp)
    pd.testing.assert_frame_equal(res_sp1.dataset.dataframe, res_sp2.dataset.dataframe)
    resp_sp = evaluate_scenario_feature_response(ds, res_sp1)
    assert resp_sp["m36_imu_feature_responses"]["accel_norm_mps2"]["max_abs_delta_in_window"] > 4.0
    assert resp_sp["m36_imu_feature_responses"]["accel_norm_mps2"]["max_abs_delta_post_window"] == pytest.approx(0.0, abs=1e-9)

    # H: Gyroscope bias +0.3 rad/s on gyro_z
    sc_gb = FaultScenarioConfig(
        scenario_id="imu_gb",
        scenario_name="IMU Gyro Bias",
        description="Constant +0.3 rad/s on gyro_z",
        fault_type="imu_gyro_bias",
        start_row=imu_rows[3],
        end_row=imu_rows[7],
        params={"axis_biases_rad_s": {"gyro_z_rad_s": 0.3}},
    )
    res_gb = inject_fault_scenario(ds, sc_gb)
    resp_gb = evaluate_scenario_feature_response(ds, res_gb)
    assert resp_gb["m36_imu_feature_responses"]["gyro_vs_att_rate_vector_diff_rad_s"]["max_abs_delta_in_window"] == pytest.approx(0.3, abs=1e-9)
    assert resp_gb["m36_imu_feature_responses"]["gyro_vs_att_rate_vector_diff_rad_s"]["max_abs_delta_post_window"] == pytest.approx(0.0, abs=1e-9)

    # Refuse IMU injection when imu_fields_updated marks accel/gyro not updated
    bad_mask_rows = _synthetic_flight_rows()
    bad_mask_rows[1]["imu_fields_updated"] = 0
    ds_bad = _make_dataset(INTEGRITY_V2_1_SCHEMA, bad_mask_rows)
    with pytest.raises(FaultInjectionError, match="does not mark accel/gyro updated"):
        inject_fault_scenario(
            ds_bad,
            FaultScenarioConfig(
                scenario_id="bad_mask",
                scenario_name="Bad Mask",
                description="Must fail mask check",
                fault_type="imu_accel_bias",
                start_row=0,
                end_row=4,
                params={"axis_biases_mps2": {"accel_z_mps2": 1.0}},
            ),
        )


def test_validation_guards_overlaps_and_source_session_isolation():
    rows = _synthetic_flight_rows()
    # Add second source (2, 1) row and session 1 (> 5 s gap) row
    rows.append(
        {
            "received_at_utc": "2026-12-07T09:00:01.000000+00:00",
            "received_mono_ns": 2_000_000_000,
            "message_type": "GPS_RAW_INT",
            "src_system": 2,
            "src_component": 1,
            "time_usec": 2_000_000,
            "time_usec_domain": "boot_us",
            "gps_latitude_deg": 47.4,
            "gps_longitude_deg": 8.5,
            "gps_fix_type": 3,
            "gps_position_valid": True,
        }
    )
    rows.append(
        {
            "received_at_utc": "2026-12-07T09:00:10.000000+00:00",
            "received_mono_ns": 10_000_000_000,
            "message_type": "GPS_RAW_INT",
            "src_system": 1,
            "src_component": 1,
            "time_usec": 10_000_000,
            "time_usec_domain": "boot_us",
            "gps_latitude_deg": 47.4,
            "gps_longitude_deg": 8.5,
            "gps_fix_type": 3,
            "gps_position_valid": True,
        }
    )
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows)
    n = len(ds.dataframe)

    # Multi-source span rejected unless src_system filtered
    with pytest.raises(FaultInjectionError, match="multiple sources"):
        inject_fault_scenario(
            ds,
            FaultScenarioConfig(
                scenario_id="multi_src",
                scenario_name="Multi Source",
                description="Must fail isolation",
                fault_type="gps_constant_offset",
                start_row=0,
                end_row=n - 2,
                params={"offset_north_m": 10.0, "offset_east_m": 0.0},
            ),
        )

    # Multi-session span rejected unless session_id filtered
    with pytest.raises(FaultInjectionError, match="multiple host sessions"):
        inject_fault_scenario(
            ds,
            FaultScenarioConfig(
                scenario_id="multi_sess",
                scenario_name="Multi Session",
                description="Must fail isolation",
                fault_type="gps_constant_offset",
                start_row=0,
                end_row=n - 1,
                src_system=1,
                src_component=1,
                params={"offset_north_m": 10.0, "offset_east_m": 0.0},
            ),
        )

    # Overlapping scenarios rejected when allow_overlaps=False
    sc1 = FaultScenarioConfig(
        scenario_id="s1",
        scenario_name="S1",
        description="First",
        fault_type="gps_constant_offset",
        start_row=0,
        end_row=25,
        params={"offset_north_m": 10.0, "offset_east_m": 0.0},
    )
    sc2 = FaultScenarioConfig(
        scenario_id="s2",
        scenario_name="S2",
        description="Overlap",
        fault_type="gps_constant_offset",
        start_row=10,
        end_row=35,
        params={"offset_north_m": 0.0, "offset_east_m": 10.0},
    )
    with pytest.raises(FaultInjectionError, match="Overlapping fault scenarios"):
        inject_fault_scenarios(ds, [sc1, sc2], allow_overlaps=False)

    # Invalid parameters / immutable fields / out-of-range index
    with pytest.raises(FaultInjectionError, match="Invalid positional row range"):
        FaultScenarioConfig(
            scenario_id="bad_row",
            scenario_name="Bad Row",
            description="end < start",
            fault_type="gps_constant_offset",
            start_row=10,
            end_row=5,
        )
    with pytest.raises(FaultInjectionError, match="exceeds dataset row count"):
        inject_fault_scenario(
            ds,
            FaultScenarioConfig(
                scenario_id="oob",
                scenario_name="OOB",
                description="OOB",
                fault_type="gps_constant_offset",
                start_row=0,
                end_row=n + 5,
                params={"offset_north_m": 10.0, "offset_east_m": 0.0},
            ),
        )
    with pytest.raises(FaultInjectionError, match="immutable"):
        inject_fault_scenario(
            ds,
            FaultScenarioConfig(
                scenario_id="bad_ts",
                scenario_name="Bad TS",
                description="Immutable ts",
                fault_type="gps_missing_data",
                start_row=0,
                end_row=25,
                target_fields=("received_mono_ns",),
            ),
        )
    with pytest.raises(FaultInjectionError, match="not valid for fault_type"):
        inject_fault_scenario(
            ds,
            FaultScenarioConfig(
                scenario_id="bad_ax",
                scenario_name="Bad Axis",
                description="Gyro axis on accel fault",
                fault_type="imu_accel_bias",
                start_row=0,
                end_row=25,
                params={"axis_biases_mps2": {"gyro_z_rad_s": 0.5}},
            ),
        )


@pytest.mark.skipif(
    not Path("data/baseline_normal_run01_flight_20261207.csv").exists(),
    reason="Accepted Run01 telemetry CSV is required for M3.7 Stage-A experiment checks",
)
def test_run01_standard_m37_artifacts_schema_and_hashes_valid():
    src_path = Path("data/baseline_normal_run01_flight_20261207.csv")
    pre_hash = compute_file_sha256(src_path)
    ds = load_telemetry_csv(src_path)

    scenarios = build_standard_m37_scenarios(ds)
    assert len(scenarios) == 8

    # Verify non-overlapping, single-source, single-session scenarios and saved artifact integrity
    out_dir = Path("data/experiments/m3_7")
    for sc in scenarios:
        inj_mem = inject_fault_scenario(ds, sc, source_sha256=pre_hash)
        csv_file = out_dir / f"{sc.scenario_id}.csv"
        man_file = out_dir / f"{sc.scenario_id}.manifest.json"
        if csv_file.exists() and man_file.exists():
            manifest = json.loads(man_file.read_text(encoding="utf-8"))
            assert manifest["source_dataset_sha256"] == pre_hash
            assert manifest["generated_dataset_sha256"] == compute_file_sha256(csv_file)
            assert manifest["modified_row_count"] == inj_mem.manifest["modified_row_count"]
            reloaded = load_telemetry_csv(csv_file)
            assert reloaded.schema_version == "integrity_v2.1"
            assert len(reloaded.dataframe) == len(ds.dataframe)
            assert reloaded.metadata["invalid_numeric_count"] == 0
            assert reloaded.metadata["invalid_boolean_count"] == 0

    assert compute_file_sha256(src_path) == pre_hash


def test_baro_bias_baro_freeze_mag_disturbance_and_integrity_checks(tmp_path: Path):
    rows = _synthetic_flight_rows()
    # Add realistic climbing pressure_alt_m + mixed sub-stream masks on HIGHRES_IMU rows
    alt_step = 0
    for r in rows:
        if r["message_type"] == "HIGHRES_IMU":
            r["pressure_alt_m"] = 500.0 + alt_step * 1.5
            r["abs_pressure_hpa"] = 955.0 - alt_step * 0.17
            # Odd IMU rows mark accel+gyro only (63) to verify mask-gating leaves them untouched
            if alt_step % 2 == 1:
                r["imu_fields_updated"] = 63
            alt_step += 1
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows)

    # Reject short dataset (< 120 s)
    with pytest.raises(FaultInjectionError, match="duration"):
        validate_source_dataset_for_injection(ds, min_duration_s=120.0)

    # 1. baro_bias respects fresh IMU_BARO_ALT_MASK rows and leaves stale (mask=63) untouched
    res_bb = inject_fault_scenario(
        ds,
        FaultScenarioConfig(
            scenario_id="t_baro_bias",
            scenario_name="Test Baro Bias",
            description="+7.5 m bias",
            fault_type="baro_bias",
            start_row=0,
            end_row=len(rows) - 1,
            params={"bias_m": 7.5},
        ),
    )
    info_bb = verify_injection_integrity(ds, res_bb)
    assert info_bb["schema_preserved"] is True
    assert info_bb["unrelated_signals_preserved"] is True
    assert res_bb.manifest["modified_row_count"] == 6  # 6 even ticks out of 12 have baro mask

    # 2. baro_freeze freezes fresh baro rows across climb and rejects zero-span level cruise
    res_bf = inject_fault_scenario(
        ds,
        FaultScenarioConfig(
            scenario_id="t_baro_freeze",
            scenario_name="Test Baro Freeze",
            description="Freeze baro across climb",
            fault_type="baro_freeze",
            start_row=0,
            end_row=len(rows) - 1,
            params={"min_altitude_span_m": 1.0},
        ),
    )
    assert verify_injection_integrity(ds, res_bf)["changed_target_rows_max"] >= 5
    flat_rows = _synthetic_flight_rows()
    ds_flat = _make_dataset(INTEGRITY_V2_1_SCHEMA, flat_rows)
    with pytest.raises(FaultInjectionError, match="altitude span"):
        inject_fault_scenario(
            ds_flat,
            FaultScenarioConfig(
                scenario_id="t_baro_flat",
                scenario_name="Flat Freeze",
                description="Constant alt should fail",
                fault_type="baro_freeze",
                start_row=0,
                end_row=len(flat_rows) - 1,
            ),
        )

    # 3. mag_disturbance deterministic reproducibility with seed + mask filtering
    sc_mag = FaultScenarioConfig(
        scenario_id="t_mag_dist",
        scenario_name="Test Mag Disturbance",
        description="Deterministic mag disturbance",
        fault_type="mag_disturbance",
        start_row=0,
        end_row=len(rows) - 1,
        seed=103,
        params={"bias_gauss": {"mag_x_gauss": 0.55, "mag_y_gauss": 0.45}, "noise_std_gauss": 0.02},
        evaluation_group="heldout_unseen_fault",
    )
    res_m1 = inject_fault_scenario(ds, sc_mag)
    res_m2 = inject_fault_scenario(ds, sc_mag)
    assert verify_injection_integrity(ds, res_m1)["unrelated_signals_preserved"] is True
    assert res_m1.dataset.dataframe.equals(res_m2.dataset.dataframe)

    # 4. Combined independent faults (GPS + Baro) preserve provenance & unrelated columns
    comb_res = inject_fault_scenarios(
        ds,
        (
            FaultScenarioConfig(
                scenario_id="c_gps",
                scenario_name="GPS component",
                description="GPS offset",
                fault_type="gps_constant_offset",
                start_row=0,
                end_row=len(rows) - 1,
                params={"offset_north_m": 0.0, "offset_east_m": -20.0},
            ),
            FaultScenarioConfig(
                scenario_id="c_baro",
                scenario_name="Baro component",
                description="Baro bias",
                fault_type="baro_bias",
                start_row=0,
                end_row=len(rows) - 1,
                params={"bias_m": 7.5},
            ),
        ),
        allow_overlaps=False,
        combined_scenario_id="t_comb_gps_baro",
        combined_fault_type="gps_plus_baro",
        evaluation_group="heldout_unseen_fault",
    )
    assert comb_res.manifest["combined"] is True
    assert comb_res.manifest["fault_type"] == "gps_plus_baro"
    assert verify_injection_integrity(ds, comb_res)["unrelated_signals_preserved"] is True
    saved = save_injected_experiment(comb_res, tmp_path / "m392_out")
    assert saved.generated_csv_path == tmp_path / "m392_out" / "t_comb_gps_baro.csv"
    assert saved.manifest_path == tmp_path / "m392_out" / "t_comb_gps_baro.manifest.json"
