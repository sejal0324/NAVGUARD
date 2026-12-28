import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from telemetry_analysis.alignment import AlignmentConfig, AlignmentError
from telemetry_analysis.loader import TelemetryDataset, load_telemetry_csv
from telemetry_analysis.navigation_features import (
    EARTH_MEAN_RADIUS_M,
    NavigationFeatureConfig,
    NavigationFeatureError,
    extract_gps_consistency_features,
    haversine_distance_m,
    validate_wgs84_coordinates,
)
from telemetry_analysis.schema import (
    INTEGRITY_V2_1_SCHEMA,
    INTEGRITY_V2_SCHEMA,
    LEGACY_V1_SCHEMA,
)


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
        source_path=Path("synthetic.csv"),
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


def test_haversine_known_distances_and_identical_coordinates():
    assert haversine_distance_m(47.397742, 8.545594, 47.397742, 8.545594) == 0.0
    assert haversine_distance_m(0.0, 0.0, 0.0, 0.0) == 0.0

    # 1 degree along the equator equals EARTH_MEAN_RADIUS_M * pi / 180
    equator_1deg = haversine_distance_m(0.0, 0.0, 0.0, 1.0)
    assert equator_1deg == pytest.approx(
        EARTH_MEAN_RADIUS_M * math.radians(1.0), rel=1e-12
    )

    # Known ~11.12 m northward shift at 47.397742 N (0.0001 deg latitude)
    north_step = haversine_distance_m(47.397742, 8.545594, 47.397842, 8.545594)
    assert north_step == pytest.approx(11.1195, abs=0.01)

    with pytest.raises(NavigationFeatureError, match="out_of_range_wgs84"):
        haversine_distance_m(91.0, 0.0, 0.0, 0.0)
    with pytest.raises(NavigationFeatureError, match="missing_coordinate"):
        haversine_distance_m(float("nan"), 0.0, 0.0, 0.0)
    with pytest.raises(NavigationFeatureError, match="non_finite_coordinate"):
        haversine_distance_m(float("inf"), 0.0, 0.0, 0.0)

    assert validate_wgs84_coordinates(0.0, 0.0, reject_zero_origin=True) == (
        False,
        "zero_origin_uninitialized",
    )


def test_invalid_and_missing_coordinates_excluded_and_documented():
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            {
                "received_mono_ns": 1_000_000_000,
                "message_type": "GLOBAL_POSITION_INT",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 1000,
                "gpos_latitude_deg": 47.397742,
                "gpos_longitude_deg": 8.545594,
            },
            # Out-of-range latitude (e.g., unscaled 1e7 value)
            {
                "received_mono_ns": 1_010_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_010_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 10,
                "gps_hdop": 0.8,
                "gps_h_acc_m": 1.2,
                "gps_latitude_deg": 473977420.0,
                "gps_longitude_deg": 8.545594,
            },
            # Missing GPS longitude
            {
                "received_mono_ns": 1_210_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_210_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 10,
                "gps_hdop": 0.8,
                "gps_h_acc_m": 1.2,
                "gps_latitude_deg": 47.397742,
            },
        ],
    )

    res = extract_gps_consistency_features(ds)
    ff = res.features_frame

    assert len(ff) == 2
    assert bool(ff.loc[0, "coordinates_valid"]) is False
    assert ff.loc[0, "coordinate_exclusion_reason"] == "gps:out_of_range_wgs84"
    assert pd.isna(ff.loc[0, "horizontal_residual_m"])
    assert ff.loc[0, "consistency_indicator"] == "invalid_coordinates"

    assert bool(ff.loc[1, "coordinates_valid"]) is False
    assert ff.loc[1, "coordinate_exclusion_reason"] == "gps:missing_coordinate"
    assert pd.isna(ff.loc[1, "horizontal_residual_m"])

    assert res.summary["excluded_invalid_coordinate_pairs"] == 2
    assert res.summary["valid_horizontal_residual_count"] == 0
    assert any("WGS-84 bounds" in msg for msg in res.limitations)


def test_invalid_gps_fix_gating_default_and_override():
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            {
                "received_mono_ns": 1_000_000_000,
                "message_type": "GLOBAL_POSITION_INT",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 1000,
                "gpos_latitude_deg": 47.397742,
                "gpos_longitude_deg": 8.545594,
            },
            {
                "received_mono_ns": 1_050_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 0,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 1,
                "gps_position_valid": False,
                "gps_latitude_deg": 47.0,
                "gps_longitude_deg": 8.0,
            },
        ],
    )

    default_res = extract_gps_consistency_features(ds)
    assert len(default_res.features_frame) == 0
    assert default_res.summary["excluded_invalid_gps_rows_by_alignment"] == 1
    assert default_res.summary["valid_horizontal_residual_count"] == 0

    override_cfg = NavigationFeatureConfig(
        alignment_config=AlignmentConfig(require_valid_gps_fix=False)
    )
    unfiltered_res = extract_gps_consistency_features(ds, override_cfg)
    ff = unfiltered_res.features_frame
    assert len(ff) == 1
    assert bool(ff.loc[0, "gps_fix_valid"]) is False
    assert pd.isna(ff.loc[0, "horizontal_residual_m"])
    assert ff.loc[0, "consistency_indicator"] == "invalid_gps_fix"
    assert bool(ff.loc[0, "gps_quality_qualified"]) is False


def test_missing_accuracy_fields_and_missing_or_sentinel_satellites():
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            {
                "received_mono_ns": 1_000_000_000,
                "message_type": "GLOBAL_POSITION_INT",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 1000,
                "gpos_latitude_deg": 47.397742,
                "gpos_longitude_deg": 8.545594,
                "gpos_altitude_m": 400.0,
            },
            # Missing sats, hdop, h_acc -> unverified quality (compatible position still measured)
            {
                "received_mono_ns": 1_020_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_020_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "gps_latitude_deg": 47.397742,
                "gps_longitude_deg": 8.545594,
                "gps_altitude_m": 900.0,
            },
            # Sentinel 255 satellites + poor HDOP -> low GPS quality
            {
                "received_mono_ns": 1_220_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_220_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 255,
                "gps_hdop": 4.5,
                "gps_latitude_deg": 47.398742,
                "gps_longitude_deg": 8.545594,
                "gps_altitude_m": 900.0,
            },
            # Missing sats only, valid HDOP and h_acc -> adequate quality (within 250 ms tolerance)
            {
                "received_mono_ns": 1_240_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_240_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "gps_hdop": 0.9,
                "gps_h_acc_m": 1.5,
                "gps_latitude_deg": 47.398742,
                "gps_longitude_deg": 8.545594,
            },
        ],
    )

    res = extract_gps_consistency_features(ds)
    ff = res.features_frame

    # No altitude residual even with 500 m difference between GPS and GPOS altitudes
    assert res.provenance["altitude_comparison_performed"] is False
    assert ff["altitude_residual_m"].isna().all()
    assert any("Altitude comparison is omitted" in msg for msg in res.limitations)

    assert ff.loc[0, "horizontal_residual_m"] == 0.0
    assert ff.loc[0, "gps_quality_status"] == "unverified"
    assert bool(ff.loc[0, "gps_quality_qualified"]) is False
    assert ff.loc[0, "consistency_indicator"] == "consistent_unverified_quality"

    # Sentinel 255 converted to NA; ~111 m offset with HDOP 4.5 > 2.5 -> divergent_low_gps_quality
    assert pd.isna(ff.loc[1, "satellites_visible"])
    assert res.summary["excluded_sentinel_satellites_255"] == 1
    assert ff.loc[1, "horizontal_residual_m"] > 100.0
    assert ff.loc[1, "gps_quality_status"] == "poor"
    assert bool(ff.loc[1, "gps_quality_qualified"]) is False
    assert ff.loc[1, "consistency_indicator"] == "divergent_low_gps_quality"

    # Adequate quality with missing satellites but valid HDOP and h_acc
    assert pd.isna(ff.loc[2, "satellites_visible"])
    assert ff.loc[2, "gps_quality_status"] == "adequate"
    assert bool(ff.loc[2, "gps_quality_qualified"]) is True
    assert ff.loc[2, "consistency_indicator"] == "divergent"


def test_residual_rate_timing_gaps_missing_samples_and_duplicates():
    # Lat step of 0.0001 deg ~ 11.1195 m
    lat0 = 47.397742
    lat1 = 47.397842
    step_m = haversine_distance_m(lat0, 8.545594, lat1, 8.545594)

    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            {
                "received_mono_ns": 1_000_000_000,
                "message_type": "GLOBAL_POSITION_INT",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 1000,
                "gpos_latitude_deg": lat0,
                "gpos_longitude_deg": 8.545594,
            },
            # GPS 0 at t=1.0s: r=0
            {
                "received_mono_ns": 1_000_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_000_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 10,
                "gps_hdop": 0.8,
                "gps_latitude_deg": lat0,
                "gps_longitude_deg": 8.545594,
            },
            # GPS 1 at t=1.5s: r=step_m -> rate = step_m / 0.5
            {
                "received_mono_ns": 1_500_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_500_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 10,
                "gps_hdop": 0.8,
                "gps_latitude_deg": lat1,
                "gps_longitude_deg": 8.545594,
            },
            # GPS 2 at duplicate t=1.5s -> duplicate_timestamp
            {
                "received_mono_ns": 1_500_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_500_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 10,
                "gps_hdop": 0.8,
                "gps_latitude_deg": lat0,
                "gps_longitude_deg": 8.545594,
            },
            # GPS 3 at t=2.0s: GPOS matched is invalid -> missing_current_residual (due to lat=NaN)
            {
                "received_mono_ns": 2_000_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 2_000_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 10,
                "gps_hdop": 0.8,
                "gps_latitude_deg": float("nan"),
                "gps_longitude_deg": 8.545594,
            },
            # GPS 4 at t=2.2s -> missing_previous_sample (default strict)
            {
                "received_mono_ns": 2_200_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 2_200_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 10,
                "gps_hdop": 0.8,
                "gps_latitude_deg": lat1,
                "gps_longitude_deg": 8.545594,
            },
            # Re-anchor GPOS at t=4.2s and GPS 5 at t=4.2s -> timing_gap_exceeded (dt=2.0s > 1.5s)
            {
                "received_mono_ns": 4_200_000_000,
                "message_type": "GLOBAL_POSITION_INT",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 4200,
                "gpos_latitude_deg": lat0,
                "gpos_longitude_deg": 8.545594,
            },
            {
                "received_mono_ns": 4_200_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 4_200_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 10,
                "gps_hdop": 0.8,
                "gps_latitude_deg": lat0,
                "gps_longitude_deg": 8.545594,
            },
        ],
    )

    cfg = NavigationFeatureConfig(
        alignment_config=AlignmentConfig(default_tolerance_ns=2_000_000_000),
        max_residual_rate_gap_ns=1_500_000_000,
    )
    res = extract_gps_consistency_features(ds, cfg)
    ff = res.features_frame

    assert list(ff["residual_rate_status"]) == [
        "stream_start",
        "ok",
        "duplicate_timestamp",
        "missing_current_residual",
        "missing_previous_sample",
        "timing_gap_exceeded",
    ]
    assert pd.isna(ff.loc[0, "residual_rate_mps"])
    assert ff.loc[1, "residual_rate_mps"] == pytest.approx(step_m / 0.5, rel=1e-9)
    assert pd.isna(ff.loc[2, "residual_rate_mps"])
    assert pd.isna(ff.loc[3, "residual_rate_mps"])
    assert pd.isna(ff.loc[4, "residual_rate_mps"])
    assert pd.isna(ff.loc[5, "residual_rate_mps"])

    # Opt-in bridging across the missing GPS 3 sample: dt from GPS 2 (1.5s) to GPS 4 (2.2s) is 0.7s <= 1.5s
    bridge_cfg = NavigationFeatureConfig(
        alignment_config=AlignmentConfig(default_tolerance_ns=2_000_000_000),
        max_residual_rate_gap_ns=1_500_000_000,
        allow_rate_across_missing_samples=True,
    )
    bridge_res = extract_gps_consistency_features(ds, bridge_cfg)
    bff = bridge_res.features_frame
    assert bff.loc[4, "residual_rate_status"] == "ok"
    assert bff.loc[4, "residual_rate_mps"] == pytest.approx(step_m / 0.7, rel=1e-9)


def test_multi_source_and_multi_session_isolation():
    lat0 = 47.397742
    lat1 = 47.397842
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            # Source (1, 1), Session 0
            {
                "received_mono_ns": 1_000_000_000,
                "message_type": "GLOBAL_POSITION_INT",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 1000,
                "gpos_latitude_deg": lat0,
                "gpos_longitude_deg": 8.545594,
            },
            {
                "received_mono_ns": 1_010_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_010_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 9,
                "gps_hdop": 1.0,
                "gps_latitude_deg": lat0,
                "gps_longitude_deg": 8.545594,
            },
            # Interleaved Source (2, 1), Session 0 -> no GPOS for sys=2, independent rate stream
            {
                "received_mono_ns": 1_050_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 2,
                "src_component": 1,
                "time_usec": 50_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 9,
                "gps_hdop": 1.0,
                "gps_latitude_deg": lat1,
                "gps_longitude_deg": 8.545594,
            },
            # Back to Source (1, 1), Session 0 at t=1.21s -> pairs with sys=1 GPS 0 (dt=0.2s)
            {
                "received_mono_ns": 1_210_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_210_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 9,
                "gps_hdop": 1.0,
                "gps_latitude_deg": lat1,
                "gps_longitude_deg": 8.545594,
            },
            # Large gap > 5s triggers Session 1 for Source (1, 1) -> stream_start again
            {
                "received_mono_ns": 7_000_000_000,
                "message_type": "GLOBAL_POSITION_INT",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 7000,
                "gpos_latitude_deg": lat0,
                "gpos_longitude_deg": 8.545594,
            },
            {
                "received_mono_ns": 7_010_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 7_010_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 9,
                "gps_hdop": 1.0,
                "gps_latitude_deg": lat0,
                "gps_longitude_deg": 8.545594,
            },
        ],
    )

    res = extract_gps_consistency_features(ds)
    ff = res.features_frame

    assert res.summary["session_count"] == 2
    assert res.summary["source_groups"] == [[1, 1], [2, 1]]

    # Row 0: sys=1 sess=0 start
    assert ff.loc[0, "residual_rate_status"] == "stream_start"
    # Row 1: sys=2 sess=0 unmatched GPOS, independent stream_start
    assert bool(ff.loc[1, "gpos_matched"]) is False
    assert ff.loc[1, "consistency_indicator"] == "unmatched_fused_position"
    assert ff.loc[1, "residual_rate_status"] == "stream_start"
    # Row 2: sys=1 sess=0 second sample -> dt = 0.2s ignoring interleaved sys=2 row
    assert ff.loc[2, "residual_dt_s"] == pytest.approx(0.2, rel=1e-9)
    assert ff.loc[2, "residual_rate_status"] == "ok"
    # Row 3: sys=1 sess=1 -> new session resets stream
    assert int(ff.loc[3, "alignment_session_id"]) == 1
    assert ff.loc[3, "residual_rate_status"] == "stream_start"
    assert pd.isna(ff.loc[3, "residual_rate_mps"])


def test_legacy_v1_opt_in_immutability_and_real_datasets_determinism():
    root = Path(__file__).resolve().parent.parent
    v1_path = root / "data" / "telemetry.csv"
    v2_path = root / "data" / "telemetry_v2.csv"
    v1_hash = hashlib.sha256(v1_path.read_bytes()).hexdigest()
    v2_hash = hashlib.sha256(v2_path.read_bytes()).hexdigest()

    v1_ds = load_telemetry_csv(v1_path)
    v1_copy = v1_ds.dataframe.copy(deep=True)
    with pytest.raises(AlignmentError, match="allow_legacy_utc_fallback=True"):
        extract_gps_consistency_features(v1_ds)

    v1_cfg = NavigationFeatureConfig(
        alignment_config=AlignmentConfig(allow_legacy_utc_fallback=True)
    )
    v1_res = extract_gps_consistency_features(v1_ds, v1_cfg)
    assert v1_res.schema_version == "legacy_v1"
    assert v1_res.alignment_clock == "received_at_utc"
    assert v1_res.is_degraded_clock is True
    assert v1_res.features_frame["gps_h_acc_m"].isna().all()
    assert v1_res.features_frame["altitude_residual_m"].isna().all()
    assert v1_res.summary["valid_horizontal_residual_count"] == 3154
    pd.testing.assert_frame_equal(v1_ds.dataframe, v1_copy)

    v2_ds = load_telemetry_csv(v2_path)
    v2_copy = v2_ds.dataframe.copy(deep=True)
    v2_res1 = extract_gps_consistency_features(v2_ds)
    v2_res2 = extract_gps_consistency_features(v2_ds)

    assert v2_res1.schema_version == "integrity_v2"
    assert v2_res1.alignment_clock == "received_mono_ns"
    assert v2_res1.is_degraded_clock is False
    assert v2_res1.features_frame["altitude_residual_m"].isna().all()
    assert v2_res1.summary["valid_horizontal_residual_count"] == 67
    assert any("do not classify or prove real-world RF GPS spoofing" in m for m in v2_res1.limitations)

    pd.testing.assert_frame_equal(v2_ds.dataframe, v2_copy)
    pd.testing.assert_frame_equal(v2_res1.features_frame, v2_res2.features_frame)
    assert v2_res1.summary == v2_res2.summary
    assert v2_res1.provenance == v2_res2.provenance
    assert v2_res1.limitations == v2_res2.limitations

    # Ensure summary and provenance are strictly JSON serializable
    json.dumps({"summary": v2_res1.summary, "provenance": v2_res1.provenance})

    assert hashlib.sha256(v1_path.read_bytes()).hexdigest() == v1_hash
    assert hashlib.sha256(v2_path.read_bytes()).hexdigest() == v2_hash


def test_partial_gps_quality_qualification_matrix():
    lat0 = 47.397742
    lat_div = 47.398742  # ~111 m divergent from lat0
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            {
                "received_mono_ns": 1_000_000_000,
                "message_type": "GLOBAL_POSITION_INT",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 1000,
                "gpos_latitude_deg": lat0,
                "gpos_longitude_deg": 8.545594,
            },
            # 1. Satellites available (>=6), HDOP missing, h_acc missing -> unverified accuracy
            {
                "received_mono_ns": 1_010_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_010_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 10,
                "gps_latitude_deg": lat_div,
                "gps_longitude_deg": 8.545594,
            },
            # 2. Satellites and HDOP available -> adequate
            {
                "received_mono_ns": 1_030_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_030_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 10,
                "gps_hdop": 0.9,
                "gps_latitude_deg": lat0,
                "gps_longitude_deg": 8.545594,
            },
            # 3. Satellites and h_acc available -> adequate
            {
                "received_mono_ns": 1_050_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_050_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 10,
                "gps_h_acc_m": 1.2,
                "gps_latitude_deg": lat0,
                "gps_longitude_deg": 8.545594,
            },
            # 4. All GPS quality metrics missing -> unverified
            {
                "received_mono_ns": 1_070_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_070_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "gps_latitude_deg": lat0,
                "gps_longitude_deg": 8.545594,
            },
            # 5. Poor HDOP with good satellite count -> poor
            {
                "received_mono_ns": 1_090_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_090_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 12,
                "gps_hdop": 3.5,
                "gps_latitude_deg": lat0,
                "gps_longitude_deg": 8.545594,
            },
            # 6. Good HDOP with insufficient satellite count -> poor
            {
                "received_mono_ns": 1_110_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_110_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 4,
                "gps_hdop": 0.8,
                "gps_latitude_deg": lat0,
                "gps_longitude_deg": 8.545594,
            },
        ],
    )

    res = extract_gps_consistency_features(ds)
    ff = res.features_frame

    assert ff.loc[0, "gps_quality_status"] == "partial_unverified_accuracy"
    assert bool(ff.loc[0, "gps_quality_qualified"]) is False
    assert ff.loc[0, "consistency_indicator"] == "divergent_unverified_accuracy"

    # Rows without SYS_STATUS/ESTIMATOR_STATUS carry unknown health & fusion -> consistent_health_unknown
    assert ff.loc[1, "gps_quality_status"] == "adequate"
    assert bool(ff.loc[1, "gps_quality_qualified"]) is True
    assert ff.loc[1, "gps_health_status"] == "unknown"
    assert ff.loc[1, "gps_fusion_status"] == "unknown"
    assert ff.loc[1, "consistency_indicator"] == "consistent_health_unknown"

    assert ff.loc[2, "gps_quality_status"] == "adequate"
    assert bool(ff.loc[2, "gps_quality_qualified"]) is True
    assert ff.loc[2, "consistency_indicator"] == "consistent_health_unknown"

    assert ff.loc[3, "gps_quality_status"] == "unverified"
    assert bool(ff.loc[3, "gps_quality_qualified"]) is False
    assert ff.loc[3, "consistency_indicator"] == "consistent_unverified_quality"

    assert ff.loc[4, "gps_quality_status"] == "poor"
    assert bool(ff.loc[4, "gps_quality_qualified"]) is False
    assert ff.loc[4, "consistency_indicator"] == "consistent_low_gps_quality"

    assert ff.loc[5, "gps_quality_status"] == "poor"
    assert bool(ff.loc[5, "gps_quality_qualified"]) is False
    assert ff.loc[5, "consistency_indicator"] == "consistent_low_gps_quality"


def test_legacy_hdop_sentinel_655_35_filtering():
    ds = _make_dataset(
        LEGACY_V1_SCHEMA,
        [
            {
                "received_at_utc": "2026-12-07T00:00:00.000000+00:00",
                "message_type": "GLOBAL_POSITION_INT",
                "time_boot_ms": 1000,
                "latitude_deg": 47.397742,
                "longitude_deg": 8.545594,
            },
            # Sentinel 655.35 with sats=10 -> NaN HDOP, partial_unverified_accuracy (NOT poor)
            {
                "received_at_utc": "2026-12-07T00:00:00.020000+00:00",
                "message_type": "GPS_RAW_INT",
                "time_usec": 1_020_000,
                "gps_fix_type": 3,
                "satellites_visible": 10,
                "gps_eph_m": 655.35,
                "latitude_deg": 47.397742,
                "longitude_deg": 8.545594,
            },
            # Sentinel 655.35 with missing sats -> NaN HDOP, unverified (NOT poor)
            {
                "received_at_utc": "2026-12-07T00:00:00.060000+00:00",
                "message_type": "GPS_RAW_INT",
                "time_usec": 1_060_000,
                "gps_fix_type": 3,
                "gps_eph_m": 655.35,
                "latitude_deg": 47.397742,
                "longitude_deg": 8.545594,
            },
            # Normal legacy HDOP 0.7 -> adequate
            {
                "received_at_utc": "2026-12-07T00:00:00.100000+00:00",
                "message_type": "GPS_RAW_INT",
                "time_usec": 1_100_000,
                "gps_fix_type": 3,
                "satellites_visible": 10,
                "gps_eph_m": 0.7,
                "latitude_deg": 47.397742,
                "longitude_deg": 8.545594,
            },
            # Missing legacy HDOP with sats=10 -> partial_unverified_accuracy
            {
                "received_at_utc": "2026-12-07T00:00:00.140000+00:00",
                "message_type": "GPS_RAW_INT",
                "time_usec": 1_140_000,
                "gps_fix_type": 3,
                "satellites_visible": 10,
                "latitude_deg": 47.397742,
                "longitude_deg": 8.545594,
            },
        ],
    )

    cfg = NavigationFeatureConfig(
        alignment_config=AlignmentConfig(allow_legacy_utc_fallback=True)
    )
    res = extract_gps_consistency_features(ds, cfg)
    ff = res.features_frame

    assert res.is_degraded_clock is True
    assert res.summary["excluded_sentinel_legacy_eph"] == 2
    assert any("gps_eph_m==655.35" in msg for msg in res.limitations)

    assert pd.isna(ff.loc[0, "gps_hdop"])
    assert ff.loc[0, "gps_quality_status"] == "partial_unverified_accuracy"
    assert ff.loc[0, "consistency_indicator"] == "consistent_unverified_accuracy"

    assert pd.isna(ff.loc[1, "gps_hdop"])
    assert ff.loc[1, "gps_quality_status"] == "unverified"
    assert ff.loc[1, "consistency_indicator"] == "consistent_unverified_quality"

    assert ff.loc[2, "gps_hdop"] == pytest.approx(0.7)
    assert ff.loc[2, "gps_quality_status"] == "adequate"
    assert ff.loc[2, "gps_health_status"] == "unknown"
    assert ff.loc[2, "gps_fusion_status"] == "unknown"
    assert ff.loc[2, "consistency_indicator"] == "consistent_health_unknown"

    assert pd.isna(ff.loc[3, "gps_hdop"])
    assert ff.loc[3, "gps_quality_status"] == "partial_unverified_accuracy"


def test_host_residual_rate_boundaries_burst_protection_and_alias():
    lat0 = 47.397742
    lat1 = 47.397842
    step_m = haversine_distance_m(lat0, 8.545594, lat1, 8.545594)
    min_dt = 5_000_000  # 5.0 ms
    max_dt = 100_000_000  # 100.0 ms

    # Timestamps and coordinates crafted to cover every boundary transition
    timestamps_and_lats = [
        (1_000_000_000, lat0),  # 0: stream_start (r=0)
        (1_020_000_000, lat1),  # 1: normal +20ms (r=step_m) -> ok
        (1_020_000_000, lat0),  # 2: zero dt -> duplicate_timestamp (r=0)
        (1_020_500_000, lat1),  # 3: sub-ms +0.5ms -> interval_below_min_dt (r=step_m)
        (1_020_500_000 + (min_dt - 1), lat0),  # 4: min-1 ns -> interval_below_min_dt (r=0)
        (1_020_500_000 + (min_dt - 1) + min_dt, lat1),  # 5: exact min_dt -> ok (r=step_m)
        (1_020_500_000 + (min_dt - 1) + min_dt + max_dt, lat0),  # 6: exact max_dt -> ok (r=0)
        (1_020_500_000 + (min_dt - 1) + min_dt + max_dt + max_dt + 1, lat1),  # 7: max+1 ns -> timing_gap_exceeded
    ]

    rows: list[dict[str, object]] = [
        {
            "received_mono_ns": 1_000_000_000,
            "message_type": "GLOBAL_POSITION_INT",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 1000,
            "gpos_latitude_deg": lat0,
            "gpos_longitude_deg": 8.545594,
        }
    ]
    for ts, lat in timestamps_and_lats:
        rows.append(
            {
                "received_mono_ns": ts,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": ts // 1000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "satellites_visible": 10,
                "gps_hdop": 0.8,
                "gps_latitude_deg": lat,
                "gps_longitude_deg": 8.545594,
            }
        )

    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows)
    cfg = NavigationFeatureConfig(
        alignment_config=AlignmentConfig(default_tolerance_ns=500_000_000),
        min_residual_rate_dt_ns=min_dt,
        max_residual_rate_gap_ns=max_dt,
    )
    res = extract_gps_consistency_features(ds, cfg)
    ff = res.features_frame

    assert list(ff["residual_rate_status"]) == [
        "stream_start",
        "ok",
        "duplicate_timestamp",
        "interval_below_min_dt",
        "interval_below_min_dt",
        "ok",
        "ok",
        "timing_gap_exceeded",
    ]
    pd.testing.assert_series_equal(
        ff["host_residual_rate_mps"], ff["residual_rate_mps"], check_names=False
    )
    assert ff.loc[1, "host_residual_rate_mps"] == pytest.approx(step_m / 0.02, rel=1e-9)
    assert pd.isna(ff.loc[2, "host_residual_rate_mps"])
    assert pd.isna(ff.loc[3, "host_residual_rate_mps"])
    assert pd.isna(ff.loc[4, "host_residual_rate_mps"])
    assert ff.loc[5, "host_residual_rate_mps"] == pytest.approx(step_m / 0.005, rel=1e-9)
    assert ff.loc[6, "host_residual_rate_mps"] == pytest.approx(-step_m / 0.1, rel=1e-9)
    assert pd.isna(ff.loc[7, "host_residual_rate_mps"])

    assert res.provenance["thresholds"]["min_residual_rate_dt_ns"] == min_dt
    assert "host receive-clock" in res.provenance["host_residual_rate_semantics"]
    assert any("UDP batching" in msg and "gpos_age_ms" in msg for msg in res.limitations)


def test_haversine_coordinate_numerical_robustness():
    # Identical coordinates and antimeridian identical longitudes
    assert haversine_distance_m(0.0, 0.0, 0.0, 0.0) == 0.0
    assert haversine_distance_m(12.34, -180.0, 12.34, 180.0) == 0.0

    # Dateline crossing (+179.999 to -179.999 equals 0.002 deg on equator within float64 ULP at 180 deg)
    cross_dateline = haversine_distance_m(0.0, 179.999, 0.0, -179.999)
    ref_equator = haversine_distance_m(0.0, 0.0, 0.0, 0.002)
    assert cross_dateline == pytest.approx(ref_equator, rel=1e-10)

    # Exact north and south poles produce exact zero regardless of longitude
    assert haversine_distance_m(90.0, 0.0, 90.0, 137.5) == 0.0
    assert haversine_distance_m(-90.0, -45.0, -90.0, 90.0) == 0.0
    assert haversine_distance_m(90.0, 0.0, -90.0, 0.0) == pytest.approx(
        math.pi * EARTH_MEAN_RADIUS_M, rel=1e-12
    )

    # Near-pole positions converge smoothly without singularity
    near_pole = haversine_distance_m(89.999, 0.0, 89.999, 180.0)
    assert near_pole == pytest.approx(ref_equator, rel=1e-9)

    # Very small coordinate steps (MAVLink degE7 LSB = 1e-7 deg ~ 0.0111 m)
    tiny_step = haversine_distance_m(47.4, 8.5, 47.4000001, 8.5)
    assert tiny_step == pytest.approx(
        EARTH_MEAN_RADIUS_M * math.radians(47.4000001 - 47.4), rel=1e-12
    )
    assert tiny_step == pytest.approx(EARTH_MEAN_RADIUS_M * math.radians(1e-7), abs=1e-8)

    # Antipodal coordinates evaluate cleanly via atan2 formulation
    assert haversine_distance_m(0.0, 0.0, 0.0, 180.0) == pytest.approx(
        math.pi * EARTH_MEAN_RADIUS_M, rel=1e-12
    )
    assert haversine_distance_m(45.0, 10.0, -45.0, -170.0) == pytest.approx(
        math.pi * EARTH_MEAN_RADIUS_M, rel=1e-12
    )
