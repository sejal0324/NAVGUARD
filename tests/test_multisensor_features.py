import hashlib
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from telemetry_analysis.alignment import AlignmentConfig, AlignmentError
from telemetry_analysis.loader import TelemetryDataset, load_telemetry_csv
from telemetry_analysis.multisensor_features import (
    FEATURE_STATUS_INVALID,
    FEATURE_STATUS_NOT_APPLICABLE,
    FEATURE_STATUS_STALE,
    FEATURE_STATUS_UNAVAILABLE,
    FEATURE_STATUS_VALID,
    GRAVITY_STANDARD_MPS2,
    IMU_ACCEL_GYRO_MASK,
    IMU_BARO_ALT_MASK,
    IMU_MAG_MASK,
    MultiSensorFeatureConfig,
    MultiSensorFeatureError,
    body_to_ned_down_component,
    decode_estimator_flags,
    extract_multisensor_features,
    tilt_compensated_mag_heading_rad,
    wrap_angle_diff_deg,
)
from telemetry_analysis.schema import (
    INTEGRITY_V2_1_SCHEMA,
    LEGACY_V1_SCHEMA,
)


def _make_dataset(
    profile,
    rows: list[dict[str, object]],
    *,
    custom_index: object | None = None,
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

    if custom_index is not None:
        df.index = custom_index

    return TelemetryDataset(
        dataframe=df,
        schema_version=profile.version,
        schema_profile=profile,
        source_path=Path("synthetic_multisensor.csv"),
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


def _imu_row(
    t_ns: int,
    *,
    src_system: int = 1,
    src_component: int = 1,
    ax: float = 0.0,
    ay: float = 0.0,
    az: float = -GRAVITY_STANDARD_MPS2,
    gx: float = 0.0,
    gy: float = 0.0,
    gz: float = 0.0,
    mx: float = 0.25,
    my: float = 0.0,
    mz: float = 0.42,
    pressure_alt_m: float = 500.0,
    abs_pressure_hpa: float = 955.0,
    mask: int = 7167,
) -> dict[str, object]:
    return {
        "received_at_utc": "2026-12-07T09:00:00+00:00",
        "received_mono_ns": t_ns,
        "message_type": "HIGHRES_IMU",
        "src_system": src_system,
        "src_component": src_component,
        "time_usec": t_ns // 1000,
        "time_usec_domain": "boot_us",
        "accel_x_mps2": ax,
        "accel_y_mps2": ay,
        "accel_z_mps2": az,
        "gyro_x_rad_s": gx,
        "gyro_y_rad_s": gy,
        "gyro_z_rad_s": gz,
        "mag_x_gauss": mx,
        "mag_y_gauss": my,
        "mag_z_gauss": mz,
        "abs_pressure_hpa": abs_pressure_hpa,
        "diff_pressure_hpa": 0.0,
        "pressure_alt_m": pressure_alt_m,
        "temperature_c": 15.0,
        "imu_fields_updated": mask,
    }


def _att_row(
    t_ns: int,
    *,
    src_system: int = 1,
    src_component: int = 1,
    roll: float = 0.0,
    pitch: float = 0.0,
    yaw: float = 0.0,
    rs: float = 0.0,
    ps: float = 0.0,
    ys: float = 0.0,
) -> dict[str, object]:
    return {
        "received_at_utc": "2026-12-07T09:00:00+00:00",
        "received_mono_ns": t_ns,
        "message_type": "ATTITUDE",
        "src_system": src_system,
        "src_component": src_component,
        "time_boot_ms": t_ns // 1_000_000,
        "roll_rad": roll,
        "pitch_rad": pitch,
        "yaw_rad": yaw,
        "roll_speed_rad_s": rs,
        "pitch_speed_rad_s": ps,
        "yaw_speed_rad_s": ys,
    }


def _gpos_row(
    t_ns: int,
    *,
    src_system: int = 1,
    src_component: int = 1,
    lat: float = 47.3979711,
    lon: float = 8.5461637,
    alt_m: float = 488.2,
    rel_alt_m: float = 0.0,
    vx: float = 0.0,
    vy: float = 0.0,
    vz: float = 0.0,
    hdg: float = 0.0,
) -> dict[str, object]:
    return {
        "received_at_utc": "2026-12-07T09:00:00+00:00",
        "received_mono_ns": t_ns,
        "message_type": "GLOBAL_POSITION_INT",
        "src_system": src_system,
        "src_component": src_component,
        "time_boot_ms": t_ns // 1_000_000,
        "gpos_latitude_deg": lat,
        "gpos_longitude_deg": lon,
        "gpos_altitude_m": alt_m,
        "gpos_relative_altitude_m": rel_alt_m,
        "gpos_velocity_x_mps": vx,
        "gpos_velocity_y_mps": vy,
        "gpos_velocity_z_mps": vz,
        "gpos_heading_deg": hdg,
    }


def _lpn_row(
    t_ns: int,
    *,
    src_system: int = 1,
    src_component: int = 1,
    vx: float = 0.0,
    vy: float = 0.0,
    vz: float = 0.0,
) -> dict[str, object]:
    return {
        "received_at_utc": "2026-12-07T09:00:00+00:00",
        "received_mono_ns": t_ns,
        "message_type": "LOCAL_POSITION_NED",
        "src_system": src_system,
        "src_component": src_component,
        "time_boot_ms": t_ns // 1_000_000,
        "position_x_m": 0.0,
        "position_y_m": 0.0,
        "position_z_m": 0.0,
        "local_velocity_x_mps": vx,
        "local_velocity_y_mps": vy,
        "local_velocity_z_mps": vz,
    }


def _gps_row(
    t_ns: int,
    *,
    src_system: int = 1,
    src_component: int = 1,
    lat: float = 47.3979711,
    lon: float = 8.5461637,
    alt_m: float = 488.2,
    fix_type: int = 3,
    pos_valid: bool = True,
    sats: int = 10,
    hdop: float = 0.7,
    h_acc: float = 0.9,
    speed: float = 0.0,
    course: float = 0.0,
) -> dict[str, object]:
    return {
        "received_at_utc": "2026-12-07T09:00:00+00:00",
        "received_mono_ns": t_ns,
        "message_type": "GPS_RAW_INT",
        "src_system": src_system,
        "src_component": src_component,
        "time_usec": t_ns // 1000,
        "time_usec_domain": "boot_us",
        "gps_latitude_deg": lat,
        "gps_longitude_deg": lon,
        "gps_altitude_m": alt_m,
        "gps_fix_type": fix_type,
        "gps_position_valid": pos_valid,
        "satellites_visible": sats,
        "gps_hdop": hdop,
        "gps_h_acc_m": h_acc,
        "gps_velocity_mps": speed,
        "gps_course_deg": course,
    }


def _est_row(
    t_ns: int,
    *,
    src_system: int = 1,
    src_component: int = 1,
    vel_ratio: float = 0.01,
    horiz_ratio: float = 0.01,
    vert_ratio: float = 0.01,
    mag_ratio: float = 0.01,
    flags: int = 959,
) -> dict[str, object]:
    return {
        "received_at_utc": "2026-12-07T09:00:00+00:00",
        "received_mono_ns": t_ns,
        "message_type": "ESTIMATOR_STATUS",
        "src_system": src_system,
        "src_component": src_component,
        "time_usec": t_ns // 1000,
        "time_usec_domain": "boot_us",
        "est_flags": flags,
        "est_vel_ratio": vel_ratio,
        "est_pos_horiz_ratio": horiz_ratio,
        "est_pos_vert_ratio": vert_ratio,
        "est_mag_ratio": mag_ratio,
        "est_pos_horiz_accuracy_m": 0.15,
        "est_pos_vert_accuracy_m": 0.17,
    }


def _hb_row(
    t_ns: int,
    *,
    src_system: int = 1,
    src_component: int = 1,
    armed: bool = False,
) -> dict[str, object]:
    return {
        "received_at_utc": "2026-12-07T09:00:00+00:00",
        "received_mono_ns": t_ns,
        "message_type": "HEARTBEAT",
        "src_system": src_system,
        "src_component": src_component,
        "hb_base_mode": 157 if armed else 29,
        "hb_px4_main_mode": 4,
        "hb_px4_sub_mode": 4 if armed else 3,
        "hb_system_status": 4 if armed else 3,
    }


def _sys_row(
    t_ns: int,
    *,
    src_system: int = 1,
    src_component: int = 1,
    drop: float = 0.0,
    errs: int = 0,
    health: int = 1394657599,
) -> dict[str, object]:
    return {
        "received_at_utc": "2026-12-07T09:00:00+00:00",
        "received_mono_ns": t_ns,
        "message_type": "SYS_STATUS",
        "src_system": src_system,
        "src_component": src_component,
        "sys_sensors_health": health,
        "sys_cpu_load_pct": 35.0,
        "sys_battery_voltage_v": 16.5,
        "sys_battery_remaining_pct": 90,
        "sys_drop_rate_comm_pct": drop,
        "sys_errors_comm": errs,
    }


def test_config_and_type_validation():
    with pytest.raises(MultiSensorFeatureError, match="min_moving_speed_mps"):
        MultiSensorFeatureConfig(min_moving_speed_mps=0.0)
    with pytest.raises(MultiSensorFeatureError, match="max_hdop"):
        MultiSensorFeatureConfig(max_hdop=-1.0)
    with pytest.raises(MultiSensorFeatureError, match="max_baro_delta_gap_ns"):
        MultiSensorFeatureConfig(min_baro_delta_dt_ns=100, max_baro_delta_gap_ns=50)
    with pytest.raises(MultiSensorFeatureError, match="max_estimator_age_ns"):
        MultiSensorFeatureConfig(max_estimator_age_ns=0)
    with pytest.raises(TypeError, match="TelemetryDataset"):
        extract_multisensor_features(pd.DataFrame())  # type: ignore[arg-type]


def test_acceleration_frame_transformation_and_gravity():
    # Static banked right by 30 deg: gravity projects along body +y and +z,
    # so IMU specific force measures ay = -g*sin(30 deg), az = -g*cos(30 deg).
    phi = math.radians(30.0)
    ax, ay, az = 0.0, -GRAVITY_STANDARD_MPS2 * math.sin(phi), -GRAVITY_STANDARD_MPS2 * math.cos(phi)
    f_down = body_to_ned_down_component(ax, ay, az, phi, 0.0)
    assert f_down == pytest.approx(-GRAVITY_STANDARD_MPS2, abs=1e-9)

    # Full pipeline verification across level hover, banked static hover, and upward climb thrust
    rows = [
        _att_row(1_000_000_000, roll=0.0, pitch=0.0),
        _imu_row(1_005_000_000, ax=0.0, ay=0.0, az=-GRAVITY_STANDARD_MPS2),
        _att_row(1_020_000_000, roll=phi, pitch=0.0),
        _imu_row(1_025_000_000, ax=0.0, ay=ay, az=az),
        _att_row(1_040_000_000, roll=0.0, pitch=0.0),
        _imu_row(1_045_000_000, ax=0.0, ay=0.0, az=-(GRAVITY_STANDARD_MPS2 + 2.0)),
    ]
    res = extract_multisensor_features(_make_dataset(INTEGRITY_V2_1_SCHEMA, rows))
    imu_f = res.imu_features_frame

    assert list(imu_f["ned_specific_force_vert_residual_status"]) == [FEATURE_STATUS_VALID] * 3
    assert imu_f["accel_norm_mps2"].iloc[0] == pytest.approx(GRAVITY_STANDARD_MPS2, abs=1e-9)
    assert imu_f["ned_specific_force_vert_residual_mps2"].iloc[0] == pytest.approx(0.0, abs=1e-9)
    assert imu_f["ned_specific_force_vert_residual_mps2"].iloc[1] == pytest.approx(0.0, abs=1e-9)
    # Upward climb acceleration (2 m/s^2 upward -> -2.0 m/s^2 in NED Down)
    assert imu_f["ned_specific_force_vert_residual_mps2"].iloc[2] == pytest.approx(-2.0, abs=1e-9)


def test_angular_rate_compatibility_and_stale_invalid_handling():
    rows = [
        _att_row(1_000_000_000, roll=0.3, pitch=-0.2, rs=0.1, ps=-0.2, ys=0.3),
        _imu_row(1_010_000_000, gx=0.1, gy=-0.2, gz=0.3),
        # Perturbed gyro vector (diff = 0.05 rad/s)
        _att_row(1_020_000_000, roll=0.3, pitch=-0.2, rs=0.1, ps=-0.2, ys=0.3),
        _imu_row(1_030_000_000, gx=0.15, gy=-0.2, gz=0.3),
        # Stale attitude (> 250 ms gap)
        _imu_row(1_500_000_000, gx=0.1, gy=-0.2, gz=0.3),
        # Non-finite gyro value
        _att_row(1_595_000_000, rs=0.0, ps=0.0, ys=0.0),
        _imu_row(1_600_000_000, gx=float("inf"), gy=0.0, gz=0.0),
    ]
    res = extract_multisensor_features(_make_dataset(INTEGRITY_V2_1_SCHEMA, rows))
    imu_f = res.imu_features_frame

    assert imu_f["gyro_vs_att_rate_vector_diff_status"].iloc[0] == FEATURE_STATUS_VALID
    assert imu_f["gyro_vs_att_rate_vector_diff_rad_s"].iloc[0] == pytest.approx(0.0, abs=1e-12)
    assert imu_f["gyro_vs_att_rate_vector_diff_rad_s"].iloc[1] == pytest.approx(0.05, abs=1e-12)
    assert imu_f["gyro_vs_att_rate_vector_diff_status"].iloc[2] == FEATURE_STATUS_STALE
    assert math.isnan(imu_f["gyro_vs_att_rate_vector_diff_rad_s"].iloc[2])
    assert imu_f["gyro_vs_att_rate_vector_diff_status"].iloc[3] == FEATURE_STATUS_INVALID
    assert math.isnan(imu_f["gyro_vs_att_rate_vector_diff_rad_s"].iloc[3])


def test_imu_update_mask_freshness_and_optional_mag_heading():
    # Default config keeps optional mag heading disabled -> NOT_APPLICABLE
    yaw_45 = math.radians(45.0)
    mh_n, mh_e = 0.25, 0.0
    # Body rotated +45 deg CW sees North rotated -45 deg in body frame:
    mx = mh_n * math.cos(yaw_45)
    my = -mh_n * math.sin(yaw_45)
    rows = [
        _att_row(1_000_000_000, roll=0.0, pitch=0.0, yaw=yaw_45),
        _gpos_row(1_000_000_000, alt_m=500.0),
        _imu_row(1_010_000_000, mx=mx, my=my, mz=0.4, mask=63),    # accel+gyro only (mag/baro cached)
        _imu_row(1_030_000_000, mx=mx, my=my, mz=0.4, mask=511),   # fresh mag only
        _imu_row(1_050_000_000, mx=mx, my=my, mz=0.4, mask=6719),  # fresh baro only
        _imu_row(1_070_000_000, mx=mx, my=my, mz=0.4, mask=7167),  # fresh mag + baro
    ]
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows)

    res_default = extract_multisensor_features(ds)
    f_def = res_default.imu_features_frame
    assert list(f_def["imu_mag_fresh"]) == [False, True, False, True]
    assert list(f_def["imu_baro_fresh"]) == [False, False, True, True]
    assert list(f_def["mag_norm_status"]) == [
        FEATURE_STATUS_STALE,
        FEATURE_STATUS_VALID,
        FEATURE_STATUS_STALE,
        FEATURE_STATUS_VALID,
    ]
    assert math.isnan(f_def["mag_norm_gauss"].iloc[0])
    assert f_def["mag_norm_gauss"].iloc[1] == pytest.approx(math.hypot(0.25, 0.4), abs=1e-9)
    assert list(f_def["mag_heading_vs_yaw_diff_status"]) == [FEATURE_STATUS_NOT_APPLICABLE] * 4

    # Enabled optional mag heading respects mag freshness and recovers 0 deg discrepancy
    assert tilt_compensated_mag_heading_rad(mx, my, 0.4, 0.0, 0.0) == pytest.approx(yaw_45, abs=1e-9)
    res_opt = extract_multisensor_features(
        ds, MultiSensorFeatureConfig(enable_mag_heading_comparison=True)
    )
    f_opt = res_opt.imu_features_frame
    assert list(f_opt["mag_heading_vs_yaw_diff_status"]) == [
        FEATURE_STATUS_STALE,
        FEATURE_STATUS_VALID,
        FEATURE_STATUS_STALE,
        FEATURE_STATUS_VALID,
    ]
    assert f_opt["mag_heading_vs_yaw_diff_deg"].iloc[1] == pytest.approx(0.0, abs=1e-9)


def test_barometer_reference_offset_cancellation_and_gap_handling():
    # Baro has +120 m absolute pressure offset vs GPS/GPOS altitude (~500 m vs ~380 m).
    # Relative climbs agree at t=1.02s (+5 m), diverge by +2.5 m at t=1.04s,
    # then a 6 s baro step gap triggers STALE step diff without interpolating.
    rows = [
        _att_row(1_000_000_000),
        _gpos_row(1_000_000_000, alt_m=380.0),
        _imu_row(1_010_000_000, pressure_alt_m=500.0, mask=7167),
        _gpos_row(1_050_000_000, alt_m=385.0),
        _imu_row(1_060_000_000, pressure_alt_m=505.0, mask=6719),
        _gpos_row(1_100_000_000, alt_m=385.0),
        _imu_row(1_110_000_000, pressure_alt_m=507.5, mask=6719),
        # 5.5 s later? Keep within default session gap (5s threshold splits sessions! Test 3s within session vs max_baro_delta_gap_ns=2s)
        _att_row(3_500_000_000),
        _gpos_row(3_500_000_000, alt_m=386.0),
        _imu_row(3_510_000_000, pressure_alt_m=508.5, mask=6719),
    ]
    cfg = MultiSensorFeatureConfig(max_baro_delta_gap_ns=1_000_000_000)
    res = extract_multisensor_features(_make_dataset(INTEGRITY_V2_1_SCHEMA, rows), cfg)
    imu_f = res.imu_features_frame

    assert list(imu_f["baro_vs_gpos_session_alt_diff_status"]) == [FEATURE_STATUS_VALID] * 4
    assert imu_f["baro_vs_gpos_session_alt_diff_m"].iloc[0] == pytest.approx(0.0, abs=1e-9)
    assert imu_f["baro_vs_gpos_session_alt_diff_m"].iloc[1] == pytest.approx(0.0, abs=1e-9)
    assert imu_f["baro_vs_gpos_session_alt_diff_m"].iloc[2] == pytest.approx(2.5, abs=1e-9)

    assert imu_f["baro_vs_gpos_alt_step_diff_status"].iloc[0] == FEATURE_STATUS_NOT_APPLICABLE
    assert imu_f["baro_vs_gpos_alt_step_diff_status"].iloc[1] == FEATURE_STATUS_VALID
    assert imu_f["baro_vs_gpos_alt_step_diff_m"].iloc[1] == pytest.approx(0.0, abs=1e-9)
    assert imu_f["baro_vs_gpos_alt_step_diff_m"].iloc[2] == pytest.approx(2.5, abs=1e-9)
    assert imu_f["baro_vs_gpos_alt_step_diff_status"].iloc[3] == FEATURE_STATUS_STALE
    assert math.isnan(imu_f["baro_vs_gpos_alt_step_diff_m"].iloc[3])


def test_gps_course_speed_gating_and_stationary_behavior():
    rows = [
        _hb_row(1_000_000_000, armed=False),
        _est_row(1_000_000_000, flags=959),
        _gpos_row(1_000_000_000, vx=0.05, vy=0.0, alt_m=488.2),
        _lpn_row(1_000_000_000, vx=0.04, vy=0.0),
        # Stationary GPS with 180 deg opposing noise course -> must be NOT_APPLICABLE
        _gps_row(1_010_000_000, speed=0.05, course=180.0, alt_m=488.25),
        # Moving flight: velocity East (vx=0, vy=4.0 => 90 deg), GPS reports 100 deg (+10 deg wrap)
        _gpos_row(1_050_000_000, vx=0.0, vy=4.0, alt_m=488.2),
        _lpn_row(1_050_000_000, vx=0.0, vy=4.1),
        _gps_row(1_060_000_000, speed=4.2, course=100.0, alt_m=488.3),
        # Moving wraparound across 0/360 deg: track=350 deg (vx=cos(-10), vy=sin(-10)), GPS=10 deg -> +20 deg
        _gpos_row(1_100_000_000, vx=3.0 * math.cos(math.radians(-10.0)), vy=3.0 * math.sin(math.radians(-10.0)), alt_m=488.2),
        _lpn_row(1_100_000_000, vx=3.0, vy=0.0),
        _gps_row(1_110_000_000, speed=3.0, course=10.0, alt_m=488.2),
    ]
    res = extract_multisensor_features(_make_dataset(INTEGRITY_V2_1_SCHEMA, rows))
    nav = res.nav_features_frame

    assert wrap_angle_diff_deg(10.0, 350.0) == pytest.approx(20.0, abs=1e-9)
    assert nav["gps_course_vs_vel_track_diff_status"].iloc[0] == FEATURE_STATUS_NOT_APPLICABLE
    assert math.isnan(nav["gps_course_vs_vel_track_diff_deg"].iloc[0])
    assert bool(nav["est_flag_const_pos_mode"].iloc[0]) is True
    assert nav["gps_vs_gpos_speed_diff_status"].iloc[0] == FEATURE_STATUS_VALID
    assert nav["gps_vs_gpos_speed_diff_mps"].iloc[0] == pytest.approx(0.0, abs=1e-9)

    assert nav["gps_course_vs_vel_track_diff_status"].iloc[1] == FEATURE_STATUS_VALID
    assert nav["gps_course_vs_vel_track_diff_deg"].iloc[1] == pytest.approx(10.0, abs=1e-6)
    assert nav["gps_vs_gpos_speed_diff_mps"].iloc[1] == pytest.approx(0.2, abs=1e-9)
    assert nav["gps_vs_local_speed_diff_mps"].iloc[1] == pytest.approx(0.1, abs=1e-9)
    assert nav["gps_vs_gpos_alt_diff_mps" if False else "gps_vs_gpos_alt_diff_m"].iloc[1] == pytest.approx(0.1, abs=1e-9)

    assert nav["gps_course_vs_vel_track_diff_status"].iloc[2] == FEATURE_STATUS_VALID
    assert nav["gps_course_vs_vel_track_diff_deg"].iloc[2] == pytest.approx(20.0, abs=1e-6)


def test_stale_missing_invalid_and_no_zero_imputation():
    rows = [
        # Missing estimator, missing LPN, negative GPS speed, invalid course 400 deg, sentinel sats 255, bad fix allowed through
        _gpos_row(1_000_000_000, vx=2.0, vy=0.0, alt_m=488.0),
        _gps_row(1_010_000_000, fix_type=1, pos_valid=False, sats=255, speed=-1.0, course=400.0),
        # Valid GPS without matching GPOS/LPN/EST/SYS within tolerance
        _gps_row(2_000_000_000, fix_type=3, pos_valid=True, sats=10, speed=2.5, course=20.0),
    ]
    cfg = MultiSensorFeatureConfig(alignment_config=AlignmentConfig(require_valid_gps_fix=False))
    res = extract_multisensor_features(_make_dataset(INTEGRITY_V2_1_SCHEMA, rows), cfg)
    nav = res.nav_features_frame

    assert nav["gps_vs_gpos_speed_diff_status"].iloc[0] == FEATURE_STATUS_INVALID
    assert nav["gps_course_vs_vel_track_diff_status"].iloc[0] == FEATURE_STATUS_INVALID
    assert nav["gps_vs_gpos_alt_diff_status"].iloc[0] == FEATURE_STATUS_INVALID
    assert pd.isna(nav["est_max_innovation_ratio"].iloc[0])
    assert bool(nav["est_fresh"].iloc[0]) is False
    # No ESTIMATOR_STATUS rows exist anywhere in this dataset -> UNAVAILABLE (missing stream).
    assert nav["est_innovation_status"].iloc[0] == FEATURE_STATUS_UNAVAILABLE

    # Row 1: GPOS/LPN stale -> STALE and NaN (no zero imputation)
    assert nav["gps_vs_gpos_speed_diff_status"].iloc[1] == FEATURE_STATUS_STALE
    assert math.isnan(nav["gps_vs_gpos_speed_diff_mps"].iloc[1])
    assert nav["gps_vs_local_speed_diff_status"].iloc[1] == FEATURE_STATUS_STALE
    assert math.isnan(nav["gps_vs_local_speed_diff_mps"].iloc[1])
    assert nav["est_innovation_status"].iloc[1] == FEATURE_STATUS_UNAVAILABLE
    assert nav["sys_health_status"].iloc[1] == FEATURE_STATUS_STALE
    # Always unavailable X500 SITL optional fields stay UNAVAILABLE in summary
    assert res.summary["nav_features"]["excluded_unavailable_signals"]["est_hagl_ratio"]["status"] == FEATURE_STATUS_UNAVAILABLE
    assert res.summary["nav_features"]["excluded_unavailable_signals"]["gps_yaw_deg"]["status"] == FEATURE_STATUS_UNAVAILABLE


def test_clock_domain_mismatch_and_legacy_fallback():
    legacy_rows = [
        {
            "received_at_utc": "2026-12-07T09:00:00.000000+00:00",
            "message_type": "ATTITUDE",
            "time_boot_ms": 1000,
            "roll_rad": 0.0,
            "pitch_rad": 0.0,
            "yaw_rad": 0.0,
            "roll_speed_rad_s": 0.0,
            "pitch_speed_rad_s": 0.0,
            "yaw_speed_rad_s": 0.0,
        },
        {
            "received_at_utc": "2026-12-07T09:00:00.010000+00:00",
            "message_type": "HIGHRES_IMU",
            "time_usec": 1010000,
            "accel_x_mps2": 0.0,
            "accel_y_mps2": 0.0,
            "accel_z_mps2": -GRAVITY_STANDARD_MPS2,
            "gyro_x_rad_s": 0.0,
            "gyro_y_rad_s": 0.0,
            "gyro_z_rad_s": 0.0,
            "mag_x": 0.2,
            "mag_y": 0.0,
            "mag_z": 0.4,
            "pressure_hpa": 955.0,
            "temperature_c": 15.0,
        },
        {
            "received_at_utc": "2026-12-07T09:00:00.020000+00:00",
            "message_type": "GLOBAL_POSITION_INT",
            "time_boot_ms": 1020,
            "latitude_deg": 47.3979,
            "longitude_deg": 8.5461,
            "altitude_m": 488.0,
            "relative_altitude_m": 0.0,
            "velocity_x_mps": 2.0,
            "velocity_y_mps": 0.0,
            "velocity_z_mps": 0.0,
            "heading_deg": 0.0,
        },
        {
            "received_at_utc": "2026-12-07T09:00:00.030000+00:00",
            "message_type": "GPS_RAW_INT",
            "time_usec": 1030000,
            "latitude_deg": 47.3979,
            "longitude_deg": 8.5461,
            "altitude_m": 488.0,
            "gps_fix_type": 3,
            "satellites_visible": 9,
            "gps_eph_m": 655.35,
            "gps_velocity_mps": 2.0,
            "gps_course_deg": 0.0,
        },
    ]
    legacy_ds = _make_dataset(LEGACY_V1_SCHEMA, legacy_rows)
    with pytest.raises(AlignmentError, match="received_mono_ns"):
        extract_multisensor_features(legacy_ds)

    res = extract_multisensor_features(
        legacy_ds,
        MultiSensorFeatureConfig(alignment_config=AlignmentConfig(allow_legacy_utc_fallback=True)),
    )
    assert res.is_degraded_clock is True
    assert res.alignment_clock == "received_at_utc"
    assert res.imu_features_frame["mag_norm_status"].iloc[0] == FEATURE_STATUS_UNAVAILABLE
    assert res.imu_features_frame["baro_vs_gpos_alt_step_diff_status"].iloc[0] == FEATURE_STATUS_UNAVAILABLE
    assert res.nav_features_frame["est_innovation_status"].iloc[0] == FEATURE_STATUS_UNAVAILABLE
    assert res.nav_features_frame["gps_vs_gpos_speed_diff_status"].iloc[0] == FEATURE_STATUS_VALID

    # Missing time_usec_domain row in integrity_v2.1 is excluded safely by alignment
    bad_domain_imu = _imu_row(1_010_000_000)
    bad_domain_imu["time_usec_domain"] = pd.NA
    rows_domain = [
        _att_row(1_000_000_000),
        bad_domain_imu,
        _imu_row(1_020_000_000),
    ]
    res_dom = extract_multisensor_features(_make_dataset(INTEGRITY_V2_1_SCHEMA, rows_domain))
    assert len(res_dom.imu_features_frame) == 1
    assert res_dom.summary["imu_alignment_diagnostics"]["excluded_invalid_domain_rows"] == 1


def test_source_session_isolation_immutability_index_determinism_and_no_future_leakage():
    rows = [
        # Session 0, src (1,1)
        _att_row(1_000_000_000, src_system=1, src_component=1),
        _gpos_row(1_000_000_000, src_system=1, src_component=1, alt_m=480.0, vx=2.0),
        _gps_row(1_005_000_000, src_system=1, src_component=1, alt_m=480.0, speed=2.0),
        _imu_row(1_010_000_000, src_system=1, src_component=1, pressure_alt_m=500.0, mask=7167),
        _gpos_row(1_040_000_000, src_system=1, src_component=1, alt_m=482.0, vx=2.0),
        _imu_row(1_050_000_000, src_system=1, src_component=1, pressure_alt_m=502.0, mask=6719),
        # Different source (2,1) in same timestamp region -> must stay isolated
        _att_row(1_060_000_000, src_system=2, src_component=1),
        _gpos_row(1_060_000_000, src_system=2, src_component=1, alt_m=490.0),
        _imu_row(1_070_000_000, src_system=2, src_component=1, pressure_alt_m=510.0, mask=6719),
        # Session 1 (> 5s gap), src (1,1) -> new baro anchor & NOT_APPLICABLE step start
        _att_row(8_000_000_000, src_system=1, src_component=1),
        _gpos_row(8_000_000_000, src_system=1, src_component=1, alt_m=485.0),
        _imu_row(8_010_000_000, src_system=1, src_component=1, pressure_alt_m=506.0, mask=6719),
    ]
    base_ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows)
    df_before = base_ds.dataframe.copy(deep=True)

    # Custom descending/duplicate string index
    custom_ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        rows,
        custom_index=pd.Index(["x", "x", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k"]),
    )

    res_a = extract_multisensor_features(base_ds)
    res_b = extract_multisensor_features(base_ds)
    res_custom = extract_multisensor_features(custom_ds)

    # Immutability + determinism + index independence
    pd.testing.assert_frame_equal(base_ds.dataframe, df_before)
    pd.testing.assert_frame_equal(res_a.imu_features_frame, res_b.imu_features_frame)
    pd.testing.assert_frame_equal(res_a.nav_features_frame, res_b.nav_features_frame)
    pd.testing.assert_frame_equal(res_a.imu_features_frame, res_custom.imu_features_frame)
    pd.testing.assert_frame_equal(res_a.nav_features_frame, res_custom.nav_features_frame)

    imu_f = res_a.imu_features_frame
    # ref_row_index uses zero-based positional indices regardless of custom index labels
    assert list(imu_f["ref_row_index"]) == [3, 5, 8, 11]
    assert list(imu_f["alignment_session_id"]) == [0, 0, 0, 1]
    assert list(imu_f["baro_vs_gpos_alt_step_diff_status"]) == [
        FEATURE_STATUS_NOT_APPLICABLE,  # src (1,1) sess 0 start
        FEATURE_STATUS_VALID,           # src (1,1) sess 0 step 2
        FEATURE_STATUS_NOT_APPLICABLE,  # src (2,1) sess 0 start
        FEATURE_STATUS_NOT_APPLICABLE,  # src (1,1) sess 1 reset
    ]
    assert imu_f["baro_vs_gpos_session_alt_diff_m"].iloc[2] == pytest.approx(0.0, abs=1e-9)
    assert imu_f["baro_vs_gpos_session_alt_diff_m"].iloc[3] == pytest.approx(0.0, abs=1e-9)

    # No future-data leakage: appending extreme outlier in future keeps all earlier rows identical
    future_rows = rows + [
        _att_row(9_000_000_000, src_system=1, src_component=1, roll=0.9),
        _gpos_row(9_000_000_000, src_system=1, src_component=1, alt_m=600.0, vx=30.0),
        _imu_row(9_010_000_000, src_system=1, src_component=1, ax=50.0, pressure_alt_m=900.0, mask=7167),
        _gps_row(9_015_000_000, src_system=1, src_component=1, speed=50.0, course=120.0),
    ]
    res_future = extract_multisensor_features(_make_dataset(INTEGRITY_V2_1_SCHEMA, future_rows))
    pd.testing.assert_frame_equal(
        res_future.imu_features_frame.iloc[: len(res_a.imu_features_frame)].reset_index(drop=True),
        res_a.imu_features_frame.reset_index(drop=True),
    )
    pd.testing.assert_frame_equal(
        res_future.nav_features_frame.iloc[: len(res_a.nav_features_frame)].reset_index(drop=True),
        res_a.nav_features_frame.reset_index(drop=True),
    )


def test_decode_estimator_flags_subset():
    flags = decode_estimator_flags(959)
    assert flags["ESTIMATOR_CONST_POS_MODE"] is True
    assert flags["ESTIMATOR_GPS_GLITCH"] is False
    assert flags["ESTIMATOR_ACCEL_ERROR"] is False

    flags_glitch = decode_estimator_flags(831 | (1 << 10))
    assert flags_glitch["ESTIMATOR_CONST_POS_MODE"] is False
    assert flags_glitch["ESTIMATOR_GPS_GLITCH"] is True


def test_estimator_fresh_stale_unmatched_missing_and_isolation():
    est_missing_mag = _est_row(5_100_000_000, vel_ratio=0.02, flags=831)
    est_missing_mag["est_mag_ratio"] = np.nan
    est_neg_vel = _est_row(5_500_000_000, vel_ratio=-0.05, flags=831)

    rows = [
        # Session 0, src (1,1): unmatched GPS before first ESTIMATOR_STATUS
        _gps_row(1_000_000_000, src_system=1, src_component=1),
        _est_row(1_100_000_000, src_system=1, src_component=1, vel_ratio=0.015, flags=959),
        # Fresh (age = 100 ms <= 500 ms)
        _gps_row(1_200_000_000, src_system=1, src_component=1),
        # Causally matched (age = 700 ms <= 2.0 s), yet STALE under max_estimator_age_ns=500 ms
        _gps_row(1_800_000_000, src_system=1, src_component=1),
        # Stale past AlignmentConfig state_context_tolerance_ns (age = 2.9 s > 2.0 s)
        _gps_row(4_000_000_000, src_system=1, src_component=1),
        # Different source (2,1) before any (2,1) estimator -> UNAVAILABLE (source isolated)
        _gps_row(4_100_000_000, src_system=2, src_component=1),
        # Missing field inside fresh estimator packet -> UNAVAILABLE ratios, VALID flags
        est_missing_mag,
        _gps_row(5_150_000_000, src_system=1, src_component=1),
        # Negative invalid ratio -> INVALID ratios, NaN max ratio
        est_neg_vel,
        _gps_row(5_550_000_000, src_system=1, src_component=1),
        # Session 1 (> 5 s gap) before first session-1 estimator -> UNAVAILABLE (session isolated)
        _gps_row(12_000_000_000, src_system=1, src_component=1),
    ]
    cfg = MultiSensorFeatureConfig(max_estimator_age_ns=500_000_000)
    res = extract_multisensor_features(_make_dataset(INTEGRITY_V2_1_SCHEMA, rows), cfg)
    nav = res.nav_features_frame

    # 0: unmatched prior to first ESTIMATOR_STATUS -> UNAVAILABLE
    assert bool(nav["est_matched"].iloc[0]) is False
    assert bool(nav["est_fresh"].iloc[0]) is False
    assert nav["est_innovation_status"].iloc[0] == FEATURE_STATUS_UNAVAILABLE
    assert nav["est_flags_status"].iloc[0] == FEATURE_STATUS_UNAVAILABLE
    assert math.isnan(nav["est_pos_horiz_accuracy_m"].iloc[0])

    # 1: fresh -> VALID and populated
    assert bool(nav["est_matched"].iloc[1]) is True
    assert bool(nav["est_fresh"].iloc[1]) is True
    assert nav["est_innovation_status"].iloc[1] == FEATURE_STATUS_VALID
    assert nav["est_max_innovation_ratio"].iloc[1] == pytest.approx(0.015)
    assert nav["est_pos_horiz_accuracy_m"].iloc[1] == pytest.approx(0.15)
    assert bool(nav["est_flag_const_pos_mode"].iloc[1]) is True

    # 2: causally matched but exceeds max_estimator_age_ns -> STALE and nulled downstream
    assert bool(nav["est_matched"].iloc[2]) is True
    assert bool(nav["est_fresh"].iloc[2]) is False
    assert nav["est_innovation_status"].iloc[2] == FEATURE_STATUS_STALE
    assert nav["est_flags_status"].iloc[2] == FEATURE_STATUS_STALE
    for col in (
        "est_vel_ratio",
        "est_pos_horiz_ratio",
        "est_pos_vert_ratio",
        "est_mag_ratio",
        "est_max_innovation_ratio",
        "est_pos_horiz_accuracy_m",
        "est_pos_vert_accuracy_m",
    ):
        assert math.isnan(nav[col].iloc[2])
    assert pd.isna(nav["est_flags"].iloc[2])
    assert pd.isna(nav["est_flag_gps_glitch"].iloc[2])

    # 3: stale past alignment tolerance -> STALE and nulled
    assert bool(nav["est_matched"].iloc[3]) is False
    assert bool(nav["est_fresh"].iloc[3]) is False
    assert nav["est_innovation_status"].iloc[3] == FEATURE_STATUS_STALE
    assert math.isnan(nav["est_max_innovation_ratio"].iloc[3])

    # 4: isolated source (2,1) has no estimator -> UNAVAILABLE
    assert nav["est_innovation_status"].iloc[4] == FEATURE_STATUS_UNAVAILABLE

    # 5: missing est_mag_ratio -> UNAVAILABLE ratios, VALID flags
    assert bool(nav["est_fresh"].iloc[5]) is True
    assert nav["est_innovation_status"].iloc[5] == FEATURE_STATUS_UNAVAILABLE
    assert nav["est_flags_status"].iloc[5] == FEATURE_STATUS_VALID

    # 6: negative velocity ratio -> INVALID ratios, NaN outputs
    assert nav["est_innovation_status"].iloc[6] == FEATURE_STATUS_INVALID
    assert math.isnan(nav["est_vel_ratio"].iloc[6])
    assert math.isnan(nav["est_max_innovation_ratio"].iloc[6])

    # 7: isolated session 1 prior to estimator -> UNAVAILABLE
    assert nav["alignment_session_id"].iloc[7] == 1
    assert nav["est_innovation_status"].iloc[7] == FEATURE_STATUS_UNAVAILABLE


def test_barometer_onboard_timing_duplicates_batched_missing_and_discontinuities():
    def _imu_custom(t_ns: int, *, usec: object, dom: object, b_alt: float, mask: int = 6719):
        row = _imu_row(t_ns, pressure_alt_m=b_alt, mask=mask)
        row["time_usec"] = usec
        row["time_usec_domain"] = dom
        return row

    rows = [
        _att_row(1_000_000_000),
        _gpos_row(1_000_000_000, alt_m=480.0),
        # 0: initial anchor (host=1.010s, usec=1010ms, b=500.0, g=480.0)
        _imu_custom(1_010_000_000, usec=1_010_000, dom="boot_us", b_alt=500.0),
        # 1: genuine 20 ms onboard update arriving at 17 ms host spacing (UDP jitter < 20 ms) -> VALID!
        _gpos_row(1_025_000_000, alt_m=481.0),
        _imu_custom(1_027_000_000, usec=1_030_000, dom="boot_us", b_alt=501.2),
        # 2: duplicate onboard timestamp (dt_usec == 0) despite fresh bitmask -> STALE; must not overwrite prev!
        _imu_custom(1_047_000_000, usec=1_030_000, dom="boot_us", b_alt=501.2),
        # 3: next real +20 ms advance compares cleanly against #1 (not #2!)
        _gpos_row(1_065_000_000, alt_m=482.0),
        _imu_custom(1_067_000_000, usec=1_050_000, dom="boot_us", b_alt=502.5),
        # 4: host UDP arrival batch (dt_host = 1 ms < 5 ms, dt_usec = 20 ms) -> NOT_APPLICABLE
        _imu_custom(1_068_000_000, usec=1_070_000, dom="boot_us", b_alt=502.6),
        # 5: missing onboard time_usec -> UNAVAILABLE (insufficient timing)
        _gpos_row(1_110_000_000, alt_m=482.5),
        _imu_custom(1_112_000_000, usec=None, dom="boot_us", b_alt=503.0),
        # 6: re-establish valid timestamp after missing -> UNAVAILABLE because prev time_usec was missing
        _imu_custom(1_152_000_000, usec=1_150_000, dom="boot_us", b_alt=503.5),
        # 7: onboard clock inversion (dt_usec < 0 within host session) -> INVALID
        _imu_custom(1_192_000_000, usec=1_140_000, dom="boot_us", b_alt=504.0),
        # 8: clock domain shift (boot_us -> unix_epoch_us) -> NOT_APPLICABLE
        _imu_custom(1_232_000_000, usec=1_700_000_000_000_000, dom="unix_epoch_us", b_alt=504.2),
        # 9: large gap discontinuity (> max_baro_delta_gap_ns = 1.0 s) -> STALE
        _att_row(3_000_000_000),
        _gpos_row(3_000_000_000, alt_m=483.0),
        _imu_custom(3_010_000_000, usec=1_700_000_002_000_000, dom="unix_epoch_us", b_alt=505.0),
    ]
    cfg = MultiSensorFeatureConfig(max_baro_delta_gap_ns=1_000_000_000)
    res = extract_multisensor_features(_make_dataset(INTEGRITY_V2_1_SCHEMA, rows), cfg)
    imu_f = res.imu_features_frame

    expected_statuses = [
        FEATURE_STATUS_NOT_APPLICABLE,  # 0: session start
        FEATURE_STATUS_VALID,           # 1: 17 ms host jitter with 20 ms onboard dt -> VALID
        FEATURE_STATUS_STALE,           # 2: duplicate time_usec -> STALE
        FEATURE_STATUS_VALID,           # 3: clean diff vs #1
        FEATURE_STATUS_NOT_APPLICABLE,  # 4: host UDP batching < 5 ms
        FEATURE_STATUS_UNAVAILABLE,     # 5: missing curr time_usec
        FEATURE_STATUS_UNAVAILABLE,     # 6: missing prev time_usec
        FEATURE_STATUS_INVALID,         # 7: onboard time_usec inversion
        FEATURE_STATUS_NOT_APPLICABLE,  # 8: domain switch boot_us -> unix_epoch_us
        FEATURE_STATUS_STALE,           # 9: > 1.0 s gap
    ]
    assert list(imu_f["baro_vs_gpos_alt_step_diff_status"]) == expected_statuses
    assert imu_f["baro_vs_gpos_alt_step_diff_m"].iloc[1] == pytest.approx((501.2 - 500.0) - (481.0 - 480.0), abs=1e-9)
    assert imu_f["baro_vs_gpos_alt_step_diff_m"].iloc[3] == pytest.approx((502.5 - 501.2) - (482.0 - 481.0), abs=1e-9)
    for bad_idx in (0, 2, 4, 5, 6, 7, 8, 9):
        assert math.isnan(imu_f["baro_vs_gpos_alt_step_diff_m"].iloc[bad_idx])


@pytest.mark.skipif(
    not Path("data/baseline_normal_run01_flight_20261207.csv").exists(),
    reason="Accepted Run01 telemetry CSV is required for integration check",
)
def test_run01_accepted_flight_multisensor_integration():
    csv_path = Path("data/baseline_normal_run01_flight_20261207.csv")
    pre_hash = hashlib.sha256(csv_path.read_bytes()).hexdigest()

    ds = load_telemetry_csv(csv_path)
    res = extract_multisensor_features(ds)

    assert res.schema_version == "integrity_v2.1"
    assert res.alignment_clock == "received_mono_ns"
    assert not res.is_degraded_clock
    assert len(res.imu_features_frame) == 23_329
    assert len(res.nav_features_frame) == 13_997

    imu_stats = res.summary["imu_features"]
    assert imu_stats["freshness_counts"]["accel_gyro_fresh"] == 23_329
    assert imu_stats["freshness_counts"]["mag_fresh"] == 6_665
    assert imu_stats["freshness_counts"]["baro_fresh"] == 9_332

    imu_num = imu_stats["numeric_stats"]
    assert imu_num["accel_norm_mps2"]["median"] == pytest.approx(9.811, abs=0.05)
    assert imu_num["ned_specific_force_vert_residual_mps2"]["median"] == pytest.approx(0.0, abs=0.05)
    assert imu_num["gyro_vs_att_rate_vector_diff_rad_s"]["p95"] < 0.02
    assert imu_num["mag_norm_gauss"]["count"] == 6_665
    assert imu_num["mag_norm_gauss"]["median"] == pytest.approx(0.4807, abs=0.01)
    assert imu_stats["status_distributions"]["baro_vs_gpos_alt_step_diff_status"][FEATURE_STATUS_VALID] == 9_330
    assert imu_stats["status_distributions"]["baro_vs_gpos_alt_step_diff_status"][FEATURE_STATUS_NOT_APPLICABLE] == 1

    nav_stats = res.summary["nav_features"]
    assert nav_stats["est_matched_count"] == 13_997
    assert nav_stats["est_fresh_count"] == 13_997
    assert bool(res.nav_features_frame["est_fresh"].all()) is True
    assert nav_stats["status_distributions"]["gps_course_vs_vel_track_diff_status"][FEATURE_STATUS_NOT_APPLICABLE] > 8_000
    assert nav_stats["status_distributions"]["gps_course_vs_vel_track_diff_status"][FEATURE_STATUS_VALID] > 3_000
    assert nav_stats["numeric_stats"]["gps_course_vs_vel_track_diff_deg"]["p95"] < 3.0
    assert nav_stats["numeric_stats"]["gps_vs_gpos_speed_diff_mps"]["max"] < 0.2
    assert nav_stats["numeric_stats"]["est_max_innovation_ratio"]["max"] < 0.05
    assert bool(res.nav_features_frame["est_flag_gps_glitch"].fillna(False).any()) is False
    assert bool(res.nav_features_frame["est_flag_accel_error"].fillna(False).any()) is False

    post_hash = hashlib.sha256(csv_path.read_bytes()).hexdigest()
    assert post_hash == pre_hash
