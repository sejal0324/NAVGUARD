"""Comprehensive tests for M3.8 Unified Explainable Multi-Sensor Anomaly Detection."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from telemetry_analysis.alignment import AlignmentConfig
from telemetry_analysis.loader import load_telemetry_csv
from telemetry_analysis.multisensor_detector import (
    MultiSensorDetectionError,
    MultiSensorDetectorConfig,
    UnifiedAnomalyEvent,
    analyze_multisensor_navigation,
    build_diagnostic_report,
    correlate_anomaly_events,
    detect_multisensor_anomalies,
)
from telemetry_analysis.multisensor_features import MultiSensorFeatureConfig, extract_multisensor_features
from telemetry_analysis.navigation_features import NavigationFeatureConfig, extract_gps_consistency_features
from telemetry_analysis.anomaly_detector import detect_navigation_anomalies
from telemetry_analysis.schema import INTEGRITY_V2_1_SCHEMA, LEGACY_V1_SCHEMA


RUN01_CSV = Path("data/baseline_normal_run01_flight_20261207.csv")


def _base_row(schema_columns: tuple[str, ...]) -> dict[str, object]:
    return {col: np.nan for col in schema_columns}


def _make_integrity_dataset(
    tmp_path: Path,
    *,
    filename: str = "synthetic_v21.csv",
    n_steps: int = 80,
    dt_ns: int = 50_000_000,  # 20 Hz step cadence
    start_ns: int = 1_000_000_000_000,
    armed: bool = True,
    base_speed_mps: float = 4.0,
    src_system: int = 1,
    src_component: int = 1,
    include_streams: tuple[str, ...] = (
        "HEARTBEAT",
        "SYS_STATUS",
        "GPS_RAW_INT",
        "GLOBAL_POSITION_INT",
        "ATTITUDE",
        "LOCAL_POSITION_NED",
        "HIGHRES_IMU",
        "ESTIMATOR_STATUS",
    ),
    mutate_fn=None,
):
    """Build a valid nominal integrity_v2.1 CSV fixture with coupled synthetic kinematics."""
    cols = INTEGRITY_V2_1_SCHEMA.columns
    rows: list[dict[str, object]] = []

    lat0 = 47.397742
    lon0 = 8.545594
    alt0 = 500.0
    m_per_deg_lat = 111_132.0

    for i in range(n_steps):
        t_ns = start_ns + i * dt_ns
        t_s = i * (dt_ns / 1e9)
        north_m = base_speed_mps * t_s
        lat = lat0 + north_m / m_per_deg_lat
        lon = lon0
        vx = base_speed_mps
        vy = 0.0
        vz = 0.0
        t_usec = int(t_ns // 1000)
        t_ms = int(t_ns // 1_000_000)

        def new_msg(msg_type: str, offset_ns: int) -> dict[str, object]:
            r = _base_row(cols)
            ts = t_ns + offset_ns
            r["received_at_utc"] = (
                f"2026-12-07T10:00:{(ts // 1_000_000_000) % 60:02d}"
                f".{(ts % 1_000_000_000) // 1000:06d}+00:00"
            )
            r["received_mono_ns"] = ts
            r["message_type"] = msg_type
            r["src_system"] = src_system
            r["src_component"] = src_component
            return r

        if "HEARTBEAT" in include_streams and i % 10 == 0:
            r = new_msg("HEARTBEAT", 100_000)
            r["hb_type"] = 2
            r["hb_autopilot"] = 12
            r["hb_base_mode"] = 157 if armed else 29
            r["hb_system_status"] = 4 if armed else 3
            rows.append(r)

        if "SYS_STATUS" in include_streams and i % 4 == 0:
            r = new_msg("SYS_STATUS", 200_000)
            # Present/enabled/healthy: bits 1(gyro),2(accel),4(mag),8(baro),32(gps) = 47
            r["sys_sensors_present"] = 47
            r["sys_sensors_enabled"] = 47
            r["sys_sensors_health"] = 47
            r["sys_drop_rate_comm_pct"] = 0.0
            r["sys_errors_comm"] = 0
            rows.append(r)

        if "ATTITUDE" in include_streams:
            r = new_msg("ATTITUDE", 300_000)
            r["time_boot_ms"] = t_ms
            r["roll_rad"] = 0.0
            r["pitch_rad"] = 0.0
            r["yaw_rad"] = 0.0
            r["roll_speed_rad_s"] = 0.0
            r["pitch_speed_rad_s"] = 0.0
            r["yaw_speed_rad_s"] = 0.0
            rows.append(r)

        if "GLOBAL_POSITION_INT" in include_streams:
            r = new_msg("GLOBAL_POSITION_INT", 400_000)
            r["time_boot_ms"] = t_ms
            r["gpos_latitude_deg"] = lat
            r["gpos_longitude_deg"] = lon
            r["gpos_altitude_m"] = alt0
            r["gpos_relative_altitude_m"] = 10.0 if armed else 0.0
            r["gpos_velocity_x_mps"] = vx
            r["gpos_velocity_y_mps"] = vy
            r["gpos_velocity_z_mps"] = vz
            r["gpos_heading_deg"] = 0.0
            rows.append(r)

        if "LOCAL_POSITION_NED" in include_streams:
            r = new_msg("LOCAL_POSITION_NED", 500_000)
            r["time_boot_ms"] = t_ms
            r["position_x_m"] = north_m
            r["position_y_m"] = 0.0
            r["position_z_m"] = -10.0 if armed else 0.0
            r["local_velocity_x_mps"] = vx
            r["local_velocity_y_mps"] = vy
            r["local_velocity_z_mps"] = vz
            rows.append(r)

        if "ESTIMATOR_STATUS" in include_streams and i % 2 == 0:
            r = new_msg("ESTIMATOR_STATUS", 600_000)
            r["time_usec"] = t_usec
            r["time_usec_domain"] = "boot_us"
            # Run01 real bitmasks: 831 = armed healthy GNSS aiding; 959 = 831|128 (const_pos_mode)
            r["est_flags"] = 831 if armed else 959
            r["est_vel_ratio"] = 0.01
            r["est_pos_horiz_ratio"] = 0.01
            r["est_pos_vert_ratio"] = 0.01
            r["est_mag_ratio"] = 0.01
            r["est_hagl_ratio"] = 0.0
            r["est_tas_ratio"] = 0.0
            r["est_pos_horiz_accuracy_m"] = 0.15
            r["est_pos_vert_accuracy_m"] = 0.25
            rows.append(r)

        if "HIGHRES_IMU" in include_streams:
            r = new_msg("HIGHRES_IMU", 700_000)
            r["time_usec"] = t_usec
            r["time_usec_domain"] = "boot_us"
            r["accel_x_mps2"] = 0.0
            r["accel_y_mps2"] = 0.0
            r["accel_z_mps2"] = -9.80665
            r["gyro_x_rad_s"] = 0.0
            r["gyro_y_rad_s"] = 0.0
            r["gyro_z_rad_s"] = 0.0
            r["mag_x_gauss"] = 0.28
            r["mag_y_gauss"] = 0.0
            r["mag_z_gauss"] = 0.39
            r["abs_pressure_hpa"] = 954.6
            r["pressure_alt_m"] = alt0
            r["temperature_c"] = 20.0
            # Real Run01 bitmasks: 63=accel+gyro; 511=+mag(448); 6719=+baro(6656); 7167=all
            upd = 63
            if i % 4 == 0:
                upd |= 448
            if i % 2 == 0:
                upd |= 6656
            r["imu_fields_updated"] = upd
            rows.append(r)

        if "GPS_RAW_INT" in include_streams:
            r = new_msg("GPS_RAW_INT", 800_000)
            r["time_usec"] = t_usec
            r["time_usec_domain"] = "boot_us"
            r["gps_fix_type"] = 3
            r["gps_latitude_deg"] = lat
            r["gps_longitude_deg"] = lon
            r["gps_altitude_m"] = alt0
            r["gps_velocity_mps"] = base_speed_mps
            r["gps_course_deg"] = 0.0
            r["satellites_visible"] = 10
            r["gps_hdop"] = 0.8
            r["gps_vdop"] = 1.0
            r["gps_h_acc_m"] = 0.5
            r["gps_v_acc_m"] = 0.8
            r["gps_position_valid"] = True
            rows.append(r)

    df = pd.DataFrame(rows, columns=cols)
    if mutate_fn is not None:
        df = mutate_fn(df)
    int_cols = (
        "received_mono_ns", "src_system", "src_component", "time_usec", "time_boot_ms",
        "gps_fix_type", "satellites_visible", "imu_fields_updated", "hb_type", "hb_autopilot",
        "hb_base_mode", "hb_custom_mode", "hb_px4_main_mode", "hb_px4_sub_mode",
        "hb_system_status", "hb_mavlink_version", "est_flags", "sys_sensors_present",
        "sys_sensors_enabled", "sys_sensors_health", "sys_sensors_present_extended",
        "sys_sensors_enabled_extended", "sys_sensors_health_extended",
        "sys_battery_remaining_pct", "sys_errors_comm",
    )
    for col in int_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype("Int64")
    df = df.sort_values("received_mono_ns", kind="mergesort").reset_index(drop=True)
    csv_path = tmp_path / filename
    df.to_csv(csv_path, index=False)
    return load_telemetry_csv(csv_path)


def test_nominal_flight_clean_zero_anomalies(tmp_path: Path):
    ds = _make_integrity_dataset(tmp_path, n_steps=60, armed=True)
    res = analyze_multisensor_navigation(ds)
    assert res.events == ()
    assert res.correlated_diagnostics == ()
    assert res.summary["overall_status"] == "nominal"
    assert res.summary["highest_severity"] == "INFO"
    rep = build_diagnostic_report(res)
    assert rep["overall_status"] == "nominal"
    assert json.loads(res.to_json())["summary"]["overall_status"] == "nominal"


@pytest.mark.skipif(not RUN01_CSV.exists(), reason="Run01 baseline dataset not present")
def test_run01_real_normal_flight_zero_anomalies():
    ds = load_telemetry_csv(RUN01_CSV)
    res = analyze_multisensor_navigation(ds)
    assert res.summary["overall_status"] == "nominal", res.correlated_diagnostics
    assert res.events == ()
    assert res.correlated_diagnostics == ()


def test_gps_constant_offset_classified_as_navigation_inconsistency_not_critical(tmp_path: Path):
    def inject(df: pd.DataFrame) -> pd.DataFrame:
        gps_idx = df.index[df["message_type"] == "GPS_RAW_INT"]
        df.loc[gps_idx[25:40], "gps_latitude_deg"] += 25.0 / 111_132.0
        return df

    ds = _make_integrity_dataset(tmp_path, n_steps=70, mutate_fn=inject)
    res = analyze_multisensor_navigation(ds)
    assert res.summary["overall_status"] == "anomaly_detected"
    assert any(e.event_code == "NAV_POS_SUSTAINED_DIVERGENCE" for e in res.events)
    diags = [d for d in res.correlated_diagnostics if d.correlation_type == "navigation_inconsistency"]
    assert diags
    assert all(d.severity != "CRITICAL" for d in diags)
    assert all(d.independent_physical_sensor_count == 1 for d in diags)
    assert any("spoofing" in c.lower() for c in diags[0].cannot_conclude)


def test_gps_speed_and_course_mismatch_detected(tmp_path: Path):
    def inject(df: pd.DataFrame) -> pd.DataFrame:
        gps_idx = df.index[df["message_type"] == "GPS_RAW_INT"]
        df.loc[gps_idx[20:30], "gps_velocity_mps"] = 12.0  # +8 m/s above 4 m/s GPOS
        df.loc[gps_idx[20:30], "gps_course_deg"] = 90.0  # 90 deg off 0 deg track
        return df

    ds = _make_integrity_dataset(tmp_path, n_steps=50, mutate_fn=inject)
    res = analyze_multisensor_navigation(ds)
    codes = {e.event_code for e in res.events}
    assert "MS_GPS_GPOS_SPEED_MISMATCH" in codes
    assert "MS_GPS_COURSE_TRACK_MISMATCH" in codes


def test_gps_wrong_fix_downgrade_plus_estimator_rejection(tmp_path: Path):
    def inject(df: pd.DataFrame) -> pd.DataFrame:
        gps_idx = df.index[df["message_type"] == "GPS_RAW_INT"]
        sys_idx = df.index[df["message_type"] == "SYS_STATUS"]
        est_idx = df.index[df["message_type"] == "ESTIMATOR_STATUS"]
        # Simulate pre-hardening fix_type=2 while validity flag remained True + EKF2/SYS rejection
        df.loc[gps_idx[20:45], "gps_fix_type"] = 2
        df.loc[sys_idx[5:12], "sys_sensors_health"] = 15  # clear GPS bit 32
        df.loc[est_idx[10:23], "est_flags"] = 959 & ~16  # clear horizontal global aiding bit (16)
        df.loc[est_idx[10:23], "est_vel_ratio"] = 1.4
        return df

    ds = _make_integrity_dataset(tmp_path, n_steps=60, armed=False, base_speed_mps=0.0, mutate_fn=inject)
    res = analyze_multisensor_navigation(ds)
    codes = {e.event_code for e in res.events}
    assert "NAV_GPS_INSUFFICIENT_FIX" in codes
    assert "NAV_GPS_SENSOR_UNHEALTHY" in codes
    assert "NAV_GNSS_FUSION_UNAVAILABLE" in codes
    assert "MS_EST_INNOVATION_HIGH" in codes
    corr = [d for d in res.correlated_diagnostics if d.correlation_type == "correlated_estimator_and_physical_sensor"]
    assert corr
    # Coupled EKF2 + GPS must count as only 1 physical sensor modality
    assert corr[0].independent_physical_sensor_count == 1
    assert corr[0].includes_estimator_evidence is True
    assert corr[0].severity == "HIGH"
    assert corr[0].evidence_strength == "STRONG"


def test_imu_sustained_bias_detected_while_brief_maneuver_ignored(tmp_path: Path):
    def inject_brief(df: pd.DataFrame) -> pd.DataFrame:
        imu_idx = df.index[df["message_type"] == "HIGHRES_IMU"]
        df.loc[imu_idx[10:25], "accel_z_mps2"] = -9.80665 + 1.5
        return df

    ds_brief = _make_integrity_dataset(tmp_path, filename="brief.csv", n_steps=60, mutate_fn=inject_brief)
    res_brief = analyze_multisensor_navigation(ds_brief)
    assert res_brief.events == ()

    def inject_sustained(df: pd.DataFrame) -> pd.DataFrame:
        imu_idx = df.index[df["message_type"] == "HIGHRES_IMU"]
        df.loc[imu_idx[10:120], "accel_z_mps2"] = -9.80665 + 1.5
        return df

    ds_sust = _make_integrity_dataset(tmp_path, filename="sust.csv", n_steps=140, mutate_fn=inject_sustained)
    res_sust = analyze_multisensor_navigation(ds_sust)
    assert any(e.event_code == "MS_IMU_ACCEL_SUSTAINED_RESIDUAL" for e in res_sust.events)
    assert res_sust.correlated_diagnostics[0].correlation_type == "single_sensor_anomaly"
    assert res_sust.correlated_diagnostics[0].severity == "HIGH"


def test_imu_accel_spike_and_disarmed_garbage(tmp_path: Path):
    def inject_spike(df: pd.DataFrame) -> pd.DataFrame:
        imu_idx = df.index[df["message_type"] == "HIGHRES_IMU"]
        df.loc[imu_idx[20:24], "accel_z_mps2"] = -9.80665 + 12.0
        return df

    ds_spike = _make_integrity_dataset(tmp_path, filename="spike.csv", n_steps=50, mutate_fn=inject_spike)
    res_spike = analyze_multisensor_navigation(ds_spike)
    assert any(e.event_code == "MS_IMU_ACCEL_SPIKE" for e in res_spike.events)

    def inject_disarmed_noise(df: pd.DataFrame) -> pd.DataFrame:
        imu_idx = df.index[df["message_type"] == "HIGHRES_IMU"]
        df.loc[imu_idx[15:35], "accel_z_mps2"] = -9.80665 + 0.65
        return df

    ds_dis = _make_integrity_dataset(
        tmp_path, filename="disarmed.csv", n_steps=50, armed=False, base_speed_mps=0.0, mutate_fn=inject_disarmed_noise
    )
    res_dis = analyze_multisensor_navigation(ds_dis)
    assert any(e.event_code == "MS_IMU_ACCEL_DISARMED_INCONSISTENCY" for e in res_dis.events)


def test_imu_gyro_vs_attitude_rate_inconsistency(tmp_path: Path):
    def inject_gyro(df: pd.DataFrame) -> pd.DataFrame:
        imu_idx = df.index[df["message_type"] == "HIGHRES_IMU"]
        df.loc[imu_idx[15:35], "gyro_z_rad_s"] = 0.25
        return df

    ds = _make_integrity_dataset(tmp_path, n_steps=50, mutate_fn=inject_gyro)
    res = analyze_multisensor_navigation(ds)
    assert any(e.event_code == "MS_IMU_GYRO_ATT_RATE_INCONSISTENCY" for e in res.events)


def test_magnetometer_norm_anomaly_ignores_subrate_stale_rows(tmp_path: Path):
    def inject_mag(df: pd.DataFrame) -> pd.DataFrame:
        imu_idx = df.index[df["message_type"] == "HIGHRES_IMU"]
        fresh_mag = imu_idx[df.loc[imu_idx, "imu_fields_updated"].astype(int) & 448 != 0]
        df.loc[fresh_mag[2:8], "mag_z_gauss"] = 1.4  # norm ~ 1.43 > 0.75
        return df

    ds = _make_integrity_dataset(tmp_path, n_steps=60, mutate_fn=inject_mag)
    res = analyze_multisensor_navigation(ds)
    assert any(e.event_code == "MS_MAG_NORM_ANOMALY" for e in res.events)


def test_barometer_divergence_preserves_datum_caveats(tmp_path: Path):
    def inject_baro(df: pd.DataFrame) -> pd.DataFrame:
        imu_idx = df.index[df["message_type"] == "HIGHRES_IMU"]
        fresh_baro = imu_idx[df.loc[imu_idx, "imu_fields_updated"].astype(int) & 2048 != 0]
        df.loc[fresh_baro[10:25], "pressure_alt_m"] += 8.0
        return df

    ds = _make_integrity_dataset(tmp_path, n_steps=70, mutate_fn=inject_baro)
    res = analyze_multisensor_navigation(ds)
    baro_evs = [e for e in res.events if e.event_code in ("MS_BARO_ALT_STEP_DIVERGENCE", "MS_BARO_SESSION_ALT_DRIFT")]
    assert baro_evs
    assert any("datum" in lim.lower() or "drift" in lim.lower() for ev in baro_evs for lim in ev.limitations)


def test_estimator_const_pos_mode_armed_moving_vs_disarmed(tmp_path: Path):
    ds_disarmed = _make_integrity_dataset(tmp_path, filename="dis.csv", n_steps=40, armed=False, base_speed_mps=0.0)
    assert analyze_multisensor_navigation(ds_disarmed).events == ()

    def inject_cpm(df: pd.DataFrame) -> pd.DataFrame:
        est_idx = df.index[df["message_type"] == "ESTIMATOR_STATUS"]
        # Bit 128 = est_flag_const_pos_mode in PX4 EKF2 control_mode_flags (831 | 128 = 959)
        df.loc[est_idx[5:12], "est_flags"] = 959
        return df

    ds_armed = _make_integrity_dataset(tmp_path, filename="arm.csv", n_steps=40, armed=True, base_speed_mps=4.0, mutate_fn=inject_cpm)
    res = analyze_multisensor_navigation(ds_armed)
    assert any(e.event_code == "MS_EST_FLAG_ACTIVE" for e in res.events)


def test_non_gps_sys_status_health_and_comm_drop(tmp_path: Path):
    def inject_sys(df: pd.DataFrame) -> pd.DataFrame:
        sys_idx = df.index[df["message_type"] == "SYS_STATUS"]
        df.loc[sys_idx[3:8], "sys_sensors_health"] = 47 & ~2  # clear accel health bit 2
        df.loc[sys_idx[3:8], "sys_drop_rate_comm_pct"] = 18.0
        return df

    ds = _make_integrity_dataset(tmp_path, n_steps=50, mutate_fn=inject_sys)
    res = analyze_multisensor_navigation(ds)
    codes = {e.event_code for e in res.events}
    assert "MS_SYS_3D_ACCEL_UNHEALTHY" in codes
    assert "MS_SYS_COMM_DEGRADED" in codes


def test_multisensor_corroborated_anomaly_escalates_to_critical_strong(tmp_path: Path):
    def inject_multi(df: pd.DataFrame) -> pd.DataFrame:
        gps_idx = df.index[df["message_type"] == "GPS_RAW_INT"]
        imu_idx = df.index[df["message_type"] == "HIGHRES_IMU"]
        fresh_baro = imu_idx[df.loc[imu_idx, "imu_fields_updated"].astype(int) & 2048 != 0]
        df.loc[gps_idx[20:40], "gps_latitude_deg"] += 30.0 / 111_132.0
        df.loc[imu_idx[24:30], "accel_z_mps2"] = -9.80665 + 10.0
        df.loc[fresh_baro[11:18], "pressure_alt_m"] += 7.5
        return df

    ds = _make_integrity_dataset(tmp_path, n_steps=65, mutate_fn=inject_multi)
    res = analyze_multisensor_navigation(ds)
    multi = [d for d in res.correlated_diagnostics if d.correlation_type == "multi_sensor_corroborated_anomaly"]
    assert multi
    d = multi[0]
    assert d.severity == "CRITICAL"
    assert d.evidence_strength == "STRONG"
    assert d.independent_physical_sensor_count >= 2
    assert res.summary["highest_severity"] == "CRITICAL"


def test_correlation_respects_time_window_session_and_source_boundaries():
    e1 = UnifiedAnomalyEvent(
        event_id="A", event_code="MS_IMU_ACCEL_SPIKE", category="imu_anomaly", severity="HIGH",
        start_time=1_000_000_000, end_time=1_500_000_000, duration=0.5, sample_count=5,
        source_system=1, source_component=1, session_id=0, evidence={},
        contributing_signals=("imu_accel",), explanation="IMU spike", limitations=(),
    )
    e2_far = UnifiedAnomalyEvent(
        event_id="B", event_code="MS_MAG_NORM_ANOMALY", category="magnetometer_anomaly", severity="HIGH",
        start_time=10_000_000_000, end_time=11_000_000_000, duration=1.0, sample_count=5,
        source_system=1, source_component=1, session_id=0, evidence={},
        contributing_signals=("magnetometer",), explanation="Mag norm", limitations=(),
    )
    e3_sess = UnifiedAnomalyEvent(
        event_id="C", event_code="MS_BARO_ALT_STEP_DIVERGENCE", category="barometer_anomaly", severity="HIGH",
        start_time=1_100_000_000, end_time=1_400_000_000, duration=0.3, sample_count=5,
        source_system=1, source_component=1, session_id=1, evidence={},
        contributing_signals=("barometer",), explanation="Baro step", limitations=(),
    )
    e4_sys = UnifiedAnomalyEvent(
        event_id="D", event_code="MS_MAG_NORM_ANOMALY", category="magnetometer_anomaly", severity="HIGH",
        start_time=1_100_000_000, end_time=1_400_000_000, duration=0.3, sample_count=5,
        source_system=2, source_component=1, session_id=0, evidence={},
        contributing_signals=("magnetometer",), explanation="Other UAV mag", limitations=(),
    )

    updated, diags = correlate_anomaly_events([e1, e2_far, e3_sess, e4_sys])
    assert len(diags) == 4
    assert all(d.correlation_type == "single_sensor_anomaly" for d in diags)
    assert all(d.severity != "CRITICAL" for d in diags)
    assert all(ev.related_event_ids == () for ev in updated)


def test_missing_streams_produce_insufficient_evidence_never_physical_fault(tmp_path: Path):
    ds = _make_integrity_dataset(
        tmp_path,
        n_steps=40,
        include_streams=("HEARTBEAT", "SYS_STATUS", "GPS_RAW_INT", "GLOBAL_POSITION_INT"),
    )
    res = analyze_multisensor_navigation(ds)
    assert any(e.event_code == "MS_QUAL_MISSING_REQUIRED_STREAMS" for e in res.events)
    assert res.summary["overall_status"] == "insufficient_evidence"
    assert any(d.correlation_type == "insufficient_evidence" for d in res.correlated_diagnostics)
    assert all(d.evidence_strength == "LIMITED" for d in res.correlated_diagnostics)
    assert any(d.missing_telemetry for d in res.correlated_diagnostics)


def test_non_monotonic_timestamps_flagged_as_telemetry_quality(tmp_path: Path):
    ds = _make_integrity_dataset(tmp_path, n_steps=40)
    nf = extract_gps_consistency_features(ds)
    ms = extract_multisensor_features(ds)
    na = detect_navigation_anomalies(nf)
    q_rep = {
        "dataset_summary": {"schema_version": "integrity_v2.1"},
        "message_distribution": {
            "by_message_type": {
                m: {"count": 10}
                for m in (
                    "HEARTBEAT", "SYS_STATUS", "GPS_RAW_INT", "GLOBAL_POSITION_INT",
                    "ATTITUDE", "LOCAL_POSITION_NED", "HIGHRES_IMU", "ESTIMATOR_STATUS",
                )
            }
        },
        "timestamp_quality": {"received_mono_ns": {"out_of_order_count": 3, "missing_count": 0, "invalid_count": 0}},
    }
    res = detect_multisensor_anomalies(nf, ms, na, quality_report=q_rep, dataset=ds)
    assert any(e.event_code == "MS_QUAL_TIMESTAMP_DISCONTINUITY" for e in res.events)


def test_legacy_v1_compatibility_and_determinism(tmp_path: Path):
    cols = LEGACY_V1_SCHEMA.columns
    rows = []
    lat0, lon0, alt0 = 47.397742, 8.545594, 500.0
    for i in range(40):
        utc = f"2026-12-07T10:00:{10 + i // 10:02d}.{(i % 10) * 100000:06d}+00:00"
        lat = lat0 + (2.0 * i * 0.1) / 111_132.0
        for m, vals in (
            ("ATTITUDE", {"roll_rad": 0.0, "pitch_rad": 0.0, "yaw_rad": 0.0, "roll_speed_rad_s": 0.0, "pitch_speed_rad_s": 0.0, "yaw_speed_rad_s": 0.0}),
            ("GLOBAL_POSITION_INT", {"latitude_deg": lat, "longitude_deg": lon0, "altitude_m": alt0, "velocity_x_mps": 2.0, "velocity_y_mps": 0.0, "velocity_z_mps": 0.0}),
            ("LOCAL_POSITION_NED", {"position_x_m": 2.0 * i * 0.1, "position_y_m": 0.0, "position_z_m": -5.0, "velocity_x_mps": 2.0, "velocity_y_mps": 0.0, "velocity_z_mps": 0.0}),
            ("HIGHRES_IMU", {"accel_x_mps2": 0.0, "accel_y_mps2": 0.0, "accel_z_mps2": -9.80665, "gyro_x_rad_s": 0.0, "gyro_y_rad_s": 0.0, "gyro_z_rad_s": 0.0, "mag_x": 0.28, "mag_y": 0.0, "mag_z": 0.39, "pressure_hpa": 954.6}),
            ("GPS_RAW_INT", {"gps_fix_type": 3, "latitude_deg": lat + (35.0 / 111_132.0 if 15 <= i <= 30 else 0.0), "longitude_deg": lon0, "altitude_m": alt0, "gps_velocity_mps": 2.0, "gps_course_deg": 0.0, "satellites_visible": 10, "gps_eph_m": 0.8}),
        ):
            r = _base_row(cols)
            r["received_at_utc"] = utc
            r["message_type"] = m
            r.update(vals)
            rows.append(r)

    p = tmp_path / "legacy_v1.csv"
    df_v1 = pd.DataFrame(rows, columns=cols)
    for col in ("time_usec", "time_boot_ms", "gps_fix_type", "satellites_visible"):
        if col in df_v1.columns:
            df_v1[col] = pd.to_numeric(df_v1[col], errors="coerce").astype("Int64")
    df_v1.to_csv(p, index=False)
    ds = load_telemetry_csv(p)
    legacy_align = AlignmentConfig(allow_legacy_utc_fallback=True)
    r1 = analyze_multisensor_navigation(
        ds,
        nav_config=NavigationFeatureConfig(alignment_config=legacy_align),
        multisensor_config=MultiSensorFeatureConfig(alignment_config=legacy_align),
    )
    r2 = analyze_multisensor_navigation(
        ds,
        nav_config=NavigationFeatureConfig(alignment_config=legacy_align),
        multisensor_config=MultiSensorFeatureConfig(alignment_config=legacy_align),
    )
    assert r1.to_json() == r2.to_json()
    assert r1.summary["schema_version"] == "legacy_v1"
    assert any(e.event_code == "NAV_POS_SUSTAINED_DIVERGENCE" for e in r1.events)


def test_correlate_events_symmetry_and_invalid_inputs():
    with pytest.raises(MultiSensorDetectionError):
        MultiSensorDetectorConfig(correlation_window_ns=-1)
    with pytest.raises(MultiSensorDetectionError):
        MultiSensorDetectorConfig(gyro_att_rate_diff_warn_rad_s=0.5, gyro_att_rate_diff_high_rad_s=0.1)
    with pytest.raises(MultiSensorDetectionError):
        analyze_multisensor_navigation("not_a_dataset")  # type: ignore[arg-type]
    with pytest.raises(MultiSensorDetectionError):
        build_diagnostic_report("not_a_result")  # type: ignore[arg-type]

    e1 = UnifiedAnomalyEvent(
        event_id="X", event_code="MS_IMU_ACCEL_SPIKE", category="imu_anomaly", severity="HIGH",
        start_time=5_000_000_000, end_time=5_500_000_000, duration=0.5, sample_count=5,
        source_system=1, source_component=1, session_id=0, evidence={},
        contributing_signals=("imu_accel",), explanation="Accel spike", limitations=(),
    )
    e2 = UnifiedAnomalyEvent(
        event_id="Y", event_code="MS_BARO_ALT_STEP_DIVERGENCE", category="barometer_anomaly", severity="HIGH",
        start_time=5_800_000_000, end_time=6_100_000_000, duration=0.3, sample_count=5,
        source_system=1, source_component=1, session_id=0, evidence={},
        contributing_signals=("barometer",), explanation="Baro step", limitations=(),
    )
    updated, diags = correlate_anomaly_events([e2, e1])
    assert len(diags) == 1
    assert diags[0].correlation_type == "multi_sensor_corroborated_anomaly"
    assert diags[0].severity == "CRITICAL"
    assert updated[0].related_event_ids == (updated[1].event_id,)
    assert updated[1].related_event_ids == (updated[0].event_id,)


def test_trailing_stale_substream_freeze_detected(tmp_path: Path):
    """M3.9 robustness regression: permanent sub-stream freeze through session end must emit stale gap."""
    def freeze_baro_trailing(df: pd.DataFrame) -> pd.DataFrame:
        imu_idx = df.index[df["message_type"] == "HIGHRES_IMU"]
        # Keep baro fresh for the first 10 IMU steps (0.5 s), then freeze it until step 80 (3.5 s trailing stale).
        df.loc[imu_idx[10:], "imu_fields_updated"] = (
            df.loc[imu_idx[10:], "imu_fields_updated"].astype(int) & ~6656
        )
        return df

    ds = _make_integrity_dataset(tmp_path, n_steps=80, mutate_fn=freeze_baro_trailing)
    res = analyze_multisensor_navigation(ds)
    assert any(e.event_code == "MS_QUAL_BARO_STALE_GAP" for e in res.events)
    assert not any(e.event_code.startswith("MS_BARO_") for e in res.events)
