import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from telemetry_analysis.alignment import AlignmentConfig
from telemetry_analysis.anomaly_detector import (
    AnomalyConfig,
    AnomalyDetectionError,
    analyze_navigation_anomalies,
    detect_navigation_anomalies,
)
from telemetry_analysis.loader import TelemetryDataset, load_telemetry_csv
from telemetry_analysis.navigation_features import (
    NavigationFeatureConfig,
    extract_gps_consistency_features,
    haversine_distance_m,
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


def _gps_row(
    mono_ns: int,
    lat: float,
    lon: float = 8.545594,
    *,
    sys_id: int = 1,
    comp_id: int = 1,
    fix_type: int = 3,
    pos_valid: bool | None = True,
    sats: int | None = 10,
    hdop: float | None = 0.8,
    h_acc: float | None = 1.0,
) -> dict[str, object]:
    row: dict[str, object] = {
        "received_mono_ns": mono_ns,
        "message_type": "GPS_RAW_INT",
        "src_system": sys_id,
        "src_component": comp_id,
        "time_usec": mono_ns // 1000,
        "time_usec_domain": "boot_us",
        "gps_fix_type": fix_type,
        "gps_latitude_deg": lat,
        "gps_longitude_deg": lon,
    }
    if pos_valid is not None:
        row["gps_position_valid"] = pos_valid
    if sats is not None:
        row["satellites_visible"] = sats
    if hdop is not None:
        row["gps_hdop"] = hdop
    if h_acc is not None:
        row["gps_h_acc_m"] = h_acc
    return row


def _gpos_row(
    mono_ns: int,
    lat: float = 47.397742,
    lon: float = 8.545594,
    *,
    sys_id: int = 1,
    comp_id: int = 1,
) -> dict[str, object]:
    return {
        "received_mono_ns": mono_ns,
        "message_type": "GLOBAL_POSITION_INT",
        "src_system": sys_id,
        "src_component": comp_id,
        "time_boot_ms": mono_ns // 1_000_000,
        "gpos_latitude_deg": lat,
        "gpos_longitude_deg": lon,
    }


def test_config_validation_and_empty_dataset():
    with pytest.raises(AnomalyDetectionError, match="min_sustained_divergence_samples"):
        AnomalyConfig(min_sustained_divergence_samples=1)
    with pytest.raises(AnomalyDetectionError, match="max_abs_host_residual_rate_mps"):
        AnomalyConfig(max_abs_host_residual_rate_mps=0.0)
    with pytest.raises(AnomalyDetectionError, match="horizontal_residual_threshold_m"):
        AnomalyConfig(horizontal_residual_threshold_m=-0.1)
    with pytest.raises(AnomalyDetectionError, match="max_divergence_gap_s"):
        AnomalyConfig(max_divergence_gap_s=0.0)
    with pytest.raises(AnomalyDetectionError, match="max_divergence_gap_s"):
        AnomalyConfig(max_divergence_gap_s=float("inf"))

    empty_ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, [])
    res = analyze_navigation_anomalies(empty_ds)
    assert res.events == ()
    assert len(res.events_frame) == 0
    assert res.summary["total_events"] == 0
    assert res.provenance["threshold_status"] == "initial_engineering_defaults_not_field_validated"
    assert any("RF GPS spoofing" in m for m in res.limitations)
    json.dumps(res.to_dict(), allow_nan=False)


def test_single_transient_sustained_divergence_and_exact_threshold():
    lat0 = 47.397742
    # Compute exact lat offsets for ~15m threshold test and ~50m clear divergence
    lat_div = 47.398242  # ~55.6 m north of lat0
    # Construct offset giving slightly <= 15m and slightly > 15m
    # 0.0001 deg lat ~ 11.12 m, 0.00013 deg ~ 14.46 m, 0.00014 deg ~ 15.57 m
    lat_exact_below = 47.397742 + 0.000134
    dist_exact_below = haversine_distance_m(lat0, 8.545594, lat_exact_below, 8.545594)
    assert dist_exact_below < 15.0

    rows = [
        _gpos_row(1_000_000_000, lat0),
        # Equal/below exact threshold (custom override sets exact boundary on next sample)
        _gps_row(1_010_000_000, lat_exact_below),
        # Single-sample divergence (1 row > 15 m, then returns consistent)
        _gps_row(1_050_000_000, lat_div),
        _gps_row(1_090_000_000, lat0),
        # Transient multi-sample divergence (2 consecutive rows > 15 m < min_sustained=3)
        _gps_row(1_130_000_000, lat_div),
        _gps_row(1_170_000_000, lat_div),
        _gps_row(1_210_000_000, lat0),
        # Re-anchor GPOS and add 3 consecutive divergent rows -> sustained divergence
        _gpos_row(1_240_000_000, lat0),
        _gps_row(1_250_000_000, lat_div),
        _gps_row(1_290_000_000, lat_div),
        _gps_row(1_330_000_000, lat_div),
    ]
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows)
    res = analyze_navigation_anomalies(
        ds,
        feature_config=NavigationFeatureConfig(
            residual_consistency_threshold_m=dist_exact_below,
            max_residual_rate_gap_ns=1_500_000_000,
        ),
        anomaly_config=AnomalyConfig(
            min_sustained_divergence_samples=3,
            max_abs_host_residual_rate_mps=5000.0,  # isolate divergence rules
        ),
    )

    div_events = [
        e for e in res.events if e.category == "gps_fused_position_divergence"
    ]
    assert [e.rule_id for e in div_events] == [
        "NAV_POS_SINGLE_SAMPLE_DIVERGENCE",
        "NAV_POS_TRANSIENT_DIVERGENCE",
        "NAV_POS_SUSTAINED_DIVERGENCE",
    ]
    assert [e.sample_count for e in div_events] == [1, 2, 3]
    assert [e.severity for e in div_events] == ["warning", "warning", "high"]
    assert all(e.comparison_qualified for e in div_events)
    assert res.provenance["effective_thresholds"]["horizontal_residual_threshold_m"] == {
        "value": dist_exact_below,
        "source": "inherited_from_navigation_features",
    }

    # Duration gate demotes 3-sample burst with 80ms span (<0.5s) to TRANSIENT, never SINGLE_SAMPLE
    dur_res = analyze_navigation_anomalies(
        ds,
        anomaly_config=AnomalyConfig(
            horizontal_residual_threshold_m=15.0,
            min_sustained_divergence_samples=3,
            min_sustained_divergence_duration_s=0.5,
            max_abs_host_residual_rate_mps=5000.0,
        ),
    )
    dur_div = [e for e in dur_res.events if e.category == "gps_fused_position_divergence"]
    assert [e.rule_id for e in dur_div] == [
        "NAV_POS_SINGLE_SAMPLE_DIVERGENCE",
        "NAV_POS_TRANSIENT_DIVERGENCE",
        "NAV_POS_TRANSIENT_DIVERGENCE",
    ]
    assert dur_res.provenance["effective_thresholds"]["horizontal_residual_threshold_m"][
        "source"
    ] == "anomaly_config_override"


def test_invalid_gps_fix_suppression_both_modes():
    lat0 = 47.397742
    lat_div = 47.41
    rows = [
        _gpos_row(1_000_000_000, lat0),
        _gps_row(1_020_000_000, lat_div, fix_type=1, pos_valid=False),
        _gps_row(1_060_000_000, lat_div, fix_type=0, pos_valid=False),
    ]
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows)

    # Default mode: excluded during alignment -> aggregate diagnostic event, zero timestamps invented
    default_res = analyze_navigation_anomalies(ds)
    assert [e.rule_id for e in default_res.events] == ["NAV_GPS_INVALID_FIX_EXCLUDED"]
    ev = default_res.events[0]
    assert ev.sample_count == 2
    assert ev.start_clock_ns is None
    assert ev.end_clock_ns is None
    assert ev.src_system is None
    assert ev.alignment_session_id is None
    assert ev.comparison_qualified is False

    # Unfiltered alignment mode: row-level NAV_GPS_INVALID_FIX, zero divergence/rate events
    unfiltered_res = analyze_navigation_anomalies(
        ds,
        feature_config=NavigationFeatureConfig(
            alignment_config=AlignmentConfig(require_valid_gps_fix=False)
        ),
    )
    assert [e.rule_id for e in unfiltered_res.events] == ["NAV_GPS_INVALID_FIX"]
    assert unfiltered_res.events[0].sample_count == 2
    assert unfiltered_res.summary["navigation_consistency_event_count"] == 0


def test_gps_quality_degradation_unverified_and_qualification_separation():
    lat0 = 47.397742
    rows = [
        _gpos_row(1_000_000_000, lat0),
        # 0: degraded quality (low sats, high hdop, high h_acc)
        _gps_row(1_010_000_000, lat0, sats=4, hdop=4.0, h_acc=20.0),
        # 1: partial unverified accuracy (sats=10, missing hdop & h_acc)
        _gps_row(1_050_000_000, lat0, sats=10, hdop=None, h_acc=None),
        # 2: all quality metrics missing -> fully unverified
        _gps_row(1_090_000_000, lat0, sats=None, hdop=None, h_acc=None),
        # 3: good GPS quality (adequate) BUT unmatched GPOS (outside 250ms tol from 1.000s) -> comparison_qualified=False!
        _gps_row(1_300_000_000, lat0, sats=10, hdop=0.8, h_acc=1.0),
    ]
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows)
    res = analyze_navigation_anomalies(ds)

    rules = [e.rule_id for e in res.events]
    assert rules == [
        "NAV_DATA_STALE_EXCLUDED_MATCHES",
        "NAV_GPS_QUALITY_DEGRADED",
        "NAV_GPS_HEALTH_OR_FUSION_UNKNOWN",
        "NAV_GPS_QUALITY_PARTIAL_UNVERIFIED",
        "NAV_GPS_QUALITY_UNVERIFIED",
        "NAV_DATA_UNMATCHED_FUSED_POSITION",
    ]
    degraded_ev = next(e for e in res.events if e.rule_id == "NAV_GPS_QUALITY_DEGRADED")
    assert degraded_ev.evidence["violated_metrics"] == [
        "satellites_visible",
        "gps_hdop",
        "gps_h_acc_m",
    ]
    # Qualification separation verified: row 3 had valid GPS quality without GPOS match
    assert res.summary["gps_quality_qualified_rows"] == 1
    assert res.summary["comparison_qualified_rows"] == 3
    assert res.summary["fully_qualified_comparison_rows"] == 0


def test_data_inconsistency_rules_and_aggregate_exclusions_separate():
    lat0 = 47.397742
    rows = [
        # Missing received_mono_ns row -> excluded missing timestamp aggregate diagnostic
        {
            "received_at_utc": "2026-12-07T00:00:00+00:00",
            "message_type": "ATTITUDE",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 100,
        },
        # Invalid time_usec_domain row -> excluded invalid clock domain aggregate diagnostic
        {
            "received_mono_ns": 1_000_000_000,
            "message_type": "GPS_RAW_INT",
            "src_system": 1,
            "src_component": 1,
            "time_usec": 1_000_000,
            "time_usec_domain": "bogus_domain",
            "gps_fix_type": 3,
            "gps_position_valid": True,
        },
        # GPOS anchor
        _gpos_row(1_000_000_000, lat0),
        # 1: Stale-within-tolerance match (gpos_age = 200ms > 150ms stale threshold, <= 250ms align tol)
        _gps_row(1_200_000_000, lat0),
        # 2: Invalid WGS-84 coordinate while matched to GPOS -> invalid coordinates rule
        _gps_row(1_240_000_000, 95.0),
        # 3: Stale-excluded GPOS match (> 250ms from 1.000s GPOS) -> unmatched + stale_excluded aggregate
        _gps_row(1_400_000_000, lat0),
    ]
    # Include GPOS re-anchor at 1.24s only? Wait: keep single GPOS at 1.000s so 1.240s is matched (240ms<=250ms) and 1.400s exceeds 250ms!
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows)
    res = analyze_navigation_anomalies(
        ds,
        anomaly_config=AnomalyConfig(
            stale_match_age_ms=150.0,
            max_abs_host_residual_rate_mps=5000.0,
        ),
    )

    rules = [e.rule_id for e in res.events]
    assert "NAV_DATA_STALE_FUSED_POSITION_MATCH" in rules
    assert "NAV_DATA_INVALID_COORDINATES" in rules
    assert "NAV_DATA_UNMATCHED_FUSED_POSITION" in rules
    assert "NAV_DATA_STALE_EXCLUDED_MATCHES" in rules
    assert "NAV_DATA_MISSING_TIMESTAMPS_EXCLUDED" in rules
    assert "NAV_DATA_INVALID_CLOCK_DOMAIN_EXCLUDED" in rules

    # Aggregate events never invent source/session/timestamp attribution
    agg_rules = {
        "NAV_DATA_STALE_EXCLUDED_MATCHES",
        "NAV_DATA_MISSING_TIMESTAMPS_EXCLUDED",
        "NAV_DATA_INVALID_CLOCK_DOMAIN_EXCLUDED",
    }
    for ev in res.events:
        if ev.rule_id in agg_rules:
            assert ev.src_system is None
            assert ev.alignment_session_id is None
            assert ev.start_clock_ns is None


def test_host_residual_rate_anomalies_ignore_unreliable_statuses():
    lat0 = 47.397742
    lat_jump = 47.397942  # ~22.24 m step
    rows = [
        _gpos_row(1_000_000_000, lat0),
        _gps_row(1_000_000_000, lat0),          # 0: stream_start (r=0)
        _gps_row(1_001_000_000, lat_jump),      # 1: 1 ms (<5 ms min_dt) -> interval_below_min_dt -> IGNORED by rate rule
        _gps_row(1_050_000_000, lat0),          # 2: 49 ms ok, delta=-22.24m -> |-453 m/s| -> SINGLE SPIKE
        _gps_row(1_150_000_000, lat_jump),      # 3: 100 ms ok -> ~222 m/s (1)
        _gps_row(1_250_000_000, lat0),          # 4: 100 ms ok -> ~-222 m/s (2 -> sustained at idx 3..4? Notice idx 2,3,4 are 3 consecutive 'ok' spikes!)
    ]
    # Add consistent baseline sample between row 2 and row 3 to test isolated single spike vs 2-sample sustained cleanly
    rows_separated = [
        _gpos_row(1_000_000_000, lat0),
        _gps_row(1_000_000_000, lat0),          # 0: r=0 stream_start
        _gps_row(1_001_000_000, lat_jump),      # 1: r=22.24 interval_below_min_dt -> ignored
        _gps_row(1_050_000_000, lat0),          # 2: r=0 ok, rate=-453 -> single spike
        _gps_row(1_100_000_000, lat0),          # 3: r=0 ok, rate=0 -> breaks spike run
        _gps_row(1_150_000_000, lat_jump),      # 4: r=22.24 ok, rate=+445
        _gps_row(1_200_000_000, lat0),          # 5: r=0 ok, rate=-445 -> rows 4..5 sustained (count=2)
        _gps_row(3_000_000_000, lat_jump),      # 6: 1.8 s (>1.5s gap) timing_gap_exceeded -> ignored
    ]
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows_separated)
    res = analyze_navigation_anomalies(
        ds,
        feature_config=NavigationFeatureConfig(
            alignment_config=AlignmentConfig(default_tolerance_ns=3_000_000_000),
            min_residual_rate_dt_ns=5_000_000,
            max_residual_rate_gap_ns=1_500_000_000,
        ),
        anomaly_config=AnomalyConfig(
            horizontal_residual_threshold_m=100.0,  # suppress pos divergence
            max_abs_host_residual_rate_mps=5.0,
            min_sustained_rate_samples=2,
            stale_match_age_ms=None,
        ),
    )

    rate_events = [e for e in res.events if e.category == "residual_rate_anomaly"]
    assert [e.rule_id for e in rate_events] == [
        "NAV_HOST_RESIDUAL_RATE_SINGLE_SPIKE",
        "NAV_HOST_RESIDUAL_RATE_SUSTAINED",
    ]
    assert [e.sample_count for e in rate_events] == [1, 2]
    assert "max_gpos_age_ms" in rate_events[0].evidence
    assert "host-arrival timing" in rate_events[0].explanation


def test_multi_source_and_multi_session_isolation_prevents_run_merging():
    lat0 = 47.397742
    lat_div = 47.398742
    rows = [
        # Session 0: source (1,1) has 2 divergent samples, interleaved with source (2,1)
        _gpos_row(1_000_000_000, lat0, sys_id=1),
        _gpos_row(1_000_000_000, lat0, sys_id=2),
        _gps_row(1_010_000_000, lat_div, sys_id=1),
        _gps_row(1_020_000_000, lat_div, sys_id=2),
        _gps_row(1_030_000_000, lat_div, sys_id=1),
        # Gap > 5s forces Session 1 -> another 2 divergent samples for source (1,1)
        _gpos_row(7_000_000_000, lat0, sys_id=1),
        _gps_row(7_010_000_000, lat_div, sys_id=1),
        _gps_row(7_030_000_000, lat_div, sys_id=1),
    ]
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows)
    res = analyze_navigation_anomalies(
        ds,
        anomaly_config=AnomalyConfig(
            min_sustained_divergence_samples=3,
            max_abs_host_residual_rate_mps=5000.0,
        ),
    )

    div_events = [e for e in res.events if e.category == "gps_fused_position_divergence"]
    # Neither (sys=1 sess 0) + (sys=1 sess 1) nor (sys=1) + (sys=2) ever merges into count >= 3
    assert [e.rule_id for e in div_events] == [
        "NAV_POS_TRANSIENT_DIVERGENCE",     # sys=1, sess=0 (count=2)
        "NAV_POS_SINGLE_SAMPLE_DIVERGENCE", # sys=2, sess=0 (count=1)
        "NAV_POS_TRANSIENT_DIVERGENCE",     # sys=1, sess=1 (count=2)
    ]
    assert [(e.src_system, e.alignment_session_id, e.sample_count) for e in div_events] == [
        (1, 0, 2),
        (2, 0, 1),
        (1, 1, 2),
    ]


def test_real_datasets_determinism_json_serialization_and_immutability():
    root = Path(__file__).resolve().parent.parent
    v1_path = root / "data" / "telemetry.csv"
    v2_path = root / "data" / "telemetry_v2.csv"
    v1_hash = hashlib.sha256(v1_path.read_bytes()).hexdigest()
    v2_hash = hashlib.sha256(v2_path.read_bytes()).hexdigest()

    v1_ds = load_telemetry_csv(v1_path)
    v1_copy = v1_ds.dataframe.copy(deep=True)
    v1_res = analyze_navigation_anomalies(
        v1_ds,
        feature_config=NavigationFeatureConfig(
            alignment_config=AlignmentConfig(allow_legacy_utc_fallback=True)
        ),
    )
    assert v1_res.schema_version == "legacy_v1"
    assert v1_res.is_degraded_clock is True
    assert v1_res.summary["navigation_consistency_event_count"] == 0
    assert [e.rule_id for e in v1_res.events] == [
        "NAV_LEGACY_UTC_CLOCK_DEGRADED",
        "NAV_GPS_HEALTH_OR_FUSION_UNKNOWN",
    ]
    pd.testing.assert_frame_equal(v1_ds.dataframe, v1_copy)
    json.dumps(v1_res.to_dict(), allow_nan=False)

    v2_ds = load_telemetry_csv(v2_path)
    v2_copy = v2_ds.dataframe.copy(deep=True)
    v2_feat = extract_gps_consistency_features(v2_ds)
    v2_feat_copy = v2_feat.features_frame.copy(deep=True)

    v2_res1 = detect_navigation_anomalies(v2_feat)
    v2_res2 = detect_navigation_anomalies(v2_feat)
    assert v2_res1.schema_version == "integrity_v2"
    assert v2_res1.events == ()
    assert v2_res1.summary["total_events"] == 0
    assert v2_res1.summary["fully_qualified_comparison_rows"] == 67

    pd.testing.assert_frame_equal(v2_ds.dataframe, v2_copy)
    pd.testing.assert_frame_equal(v2_feat.features_frame, v2_feat_copy)
    pd.testing.assert_frame_equal(v2_res1.events_frame, v2_res2.events_frame)
    assert v2_res1.summary == v2_res2.summary
    assert v2_res1.provenance == v2_res2.provenance
    assert v2_res1.limitations == v2_res2.limitations
    json.dumps(v2_res1.to_dict(), allow_nan=False)

    assert hashlib.sha256(v1_path.read_bytes()).hexdigest() == v1_hash
    assert hashlib.sha256(v2_path.read_bytes()).hexdigest() == v2_hash


def test_sustained_severity_requires_all_samples_gps_qualified_and_mixed_runs():
    lat0 = 47.397742
    lat_div = 47.398742  # ~111 m

    # Case 1: All 3 samples GPS-qualified -> high severity
    ds_all = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _gpos_row(1_000_000_000, lat0),
            _gps_row(1_010_000_000, lat_div, sats=10, hdop=0.8),
            _gps_row(1_050_000_000, lat_div, sats=10, hdop=0.8),
            _gps_row(1_090_000_000, lat_div, sats=10, hdop=0.8),
        ],
    )
    res_all = analyze_navigation_anomalies(
        ds_all, anomaly_config=AnomalyConfig(max_abs_host_residual_rate_mps=5000.0)
    )
    ev_all = next(e for e in res_all.events if e.rule_id == "NAV_POS_SUSTAINED_DIVERGENCE")
    assert ev_all.severity == "high"
    assert ev_all.gps_quality_qualified is True
    assert ev_all.comparison_qualified is True
    assert ev_all.evidence["gps_quality_qualified_sample_count"] == 3
    assert ev_all.evidence["gps_quality_unqualified_sample_count"] == 0

    # Case 2: No samples GPS-qualified -> warning severity
    ds_none = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _gpos_row(1_000_000_000, lat0),
            _gps_row(1_010_000_000, lat_div, sats=3, hdop=6.0),
            _gps_row(1_050_000_000, lat_div, sats=3, hdop=6.0),
            _gps_row(1_090_000_000, lat_div, sats=3, hdop=6.0),
        ],
    )
    res_none = analyze_navigation_anomalies(
        ds_none, anomaly_config=AnomalyConfig(max_abs_host_residual_rate_mps=5000.0)
    )
    ev_none = next(e for e in res_none.events if e.rule_id == "NAV_POS_SUSTAINED_DIVERGENCE")
    assert ev_none.severity == "warning"
    assert ev_none.gps_quality_qualified is False
    assert ev_none.evidence["gps_quality_qualified_sample_count"] == 0
    assert ev_none.evidence["gps_quality_unqualified_sample_count"] == 3

    # Case 3: Mixed divergence run with ONLY 1 qualified sample out of 3 -> MUST stay warning
    ds_mixed = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _gpos_row(1_000_000_000, lat0),
            _gps_row(1_010_000_000, lat_div, sats=3, hdop=6.0),
            _gps_row(1_050_000_000, lat_div, sats=3, hdop=6.0),
            _gps_row(1_090_000_000, lat_div, sats=10, hdop=0.8),
        ],
    )
    res_mixed = analyze_navigation_anomalies(
        ds_mixed, anomaly_config=AnomalyConfig(max_abs_host_residual_rate_mps=5000.0)
    )
    ev_mixed = next(e for e in res_mixed.events if e.rule_id == "NAV_POS_SUSTAINED_DIVERGENCE")
    assert ev_mixed.severity == "warning"
    assert ev_mixed.gps_quality_qualified is False
    assert ev_mixed.comparison_qualified is True
    assert ev_mixed.evidence["gps_quality_qualified_sample_count"] == 1
    assert ev_mixed.evidence["gps_quality_unqualified_sample_count"] == 2

    # Case 4: Mixed sustained host residual-rate run (1 poor + 1 qualified) -> warning, not high
    ds_mixed_rate = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _gpos_row(1_000_000_000, lat0),
            _gps_row(1_000_000_000, lat0, sats=10, hdop=0.8),      # r=0 stream_start
            _gps_row(1_050_000_000, lat_div, sats=3, hdop=6.0),    # +50ms, rate>5, poor GPS
            _gps_row(1_100_000_000, lat0, sats=10, hdop=0.8),      # +50ms, |rate|>5, adequate GPS
        ],
    )
    res_rate = analyze_navigation_anomalies(
        ds_mixed_rate,
        anomaly_config=AnomalyConfig(
            horizontal_residual_threshold_m=500.0,
            max_abs_host_residual_rate_mps=5.0,
            min_sustained_rate_samples=2,
        ),
    )
    rate_ev = next(e for e in res_rate.events if e.rule_id == "NAV_HOST_RESIDUAL_RATE_SUSTAINED")
    assert rate_ev.severity == "warning"
    assert rate_ev.gps_quality_qualified is False
    assert rate_ev.evidence["gps_quality_qualified_sample_count"] == 1
    assert rate_ev.evidence["gps_quality_unqualified_sample_count"] == 1


def test_event_class_semantics_warning_counts_and_provenance_deepcopy():
    lat0 = 47.397742
    lat_div = 47.398742
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _gpos_row(1_000_000_000, lat0),
            # Single-sample qualified divergence -> event_class="navigation_consistency", severity="warning"
            _gps_row(1_010_000_000, lat_div, sats=10, hdop=0.8),
            # Degraded GPS quality -> event_class="data_quality", severity="warning"
            _gps_row(1_050_000_000, lat0, sats=3, hdop=6.0),
        ],
    )
    feat = extract_gps_consistency_features(ds)
    res = detect_navigation_anomalies(
        feat,
        config=AnomalyConfig(max_abs_host_residual_rate_mps=5000.0),
    )

    assert all(
        ev.event_class in {"navigation_consistency", "data_quality"} for ev in res.events
    )
    assert "warning" not in res.summary["counts_by_event_class"]

    deg_ev = next(e for e in res.events if e.rule_id == "NAV_GPS_QUALITY_DEGRADED")
    div_ev = next(e for e in res.events if e.rule_id == "NAV_POS_SINGLE_SAMPLE_DIVERGENCE")
    assert deg_ev.event_class == "data_quality"
    assert deg_ev.severity == "warning"
    assert div_ev.event_class == "navigation_consistency"
    assert div_ev.severity == "warning"
    assert res.summary["warning_event_count"] == 2
    assert res.summary["warning_event_count"] == res.summary["counts_by_severity"]["warning"]

    # Provenance deepcopy isolation: mutating nested dict on result does not touch input feature provenance
    orig_min_sats = feat.provenance["thresholds"]["min_satellites"]
    res.provenance["upstream_feature_provenance"]["thresholds"]["min_satellites"] = 999
    assert feat.provenance["thresholds"]["min_satellites"] == orig_min_sats


def test_divergence_gap_threshold_inclusive_boundary_and_run_splitting():
    lat0 = 47.397742
    lat_div = 47.398742  # ~111 m
    gap_s = 1.5
    gap_ns = 1_500_000_000

    # Keep all samples inside a single host session (gap < 5s) with GPOS anchored near each
    # Exact gaps between consecutive GPS rows:
    # 0->1: 0.5s (< 1.5s), 1->2: 1.5s (== 1.5s inclusive -> stays in same sustained run of 3!)
    # 2->3: 1.500000001s (> 1.5s -> breaks run!)
    # 3->4: 0.5s (< 1.5s -> transient run of 2)
    t0 = 1_000_000_000
    t1 = t0 + 500_000_000
    t2 = t1 + gap_ns
    t3 = t2 + gap_ns + 1
    t4 = t3 + 500_000_000

    rows = [
        _gpos_row(t0, lat0),
        _gps_row(t0, lat_div),
        _gpos_row(t1, lat0),
        _gps_row(t1, lat_div),
        _gpos_row(t2, lat0),
        _gps_row(t2, lat_div),
        _gpos_row(t3, lat0),
        _gps_row(t3, lat_div),
        _gpos_row(t4, lat0),
        _gps_row(t4, lat_div),
    ]
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows)
    res = analyze_navigation_anomalies(
        ds,
        anomaly_config=AnomalyConfig(
            max_divergence_gap_s=gap_s,
            min_sustained_divergence_samples=3,
            max_abs_host_residual_rate_mps=5000.0,
        ),
    )

    assert res.alignment_clock == "received_mono_ns"
    div_events = [e for e in res.events if e.category == "gps_fused_position_divergence"]
    assert [e.rule_id for e in div_events] == [
        "NAV_POS_SUSTAINED_DIVERGENCE",
        "NAV_POS_TRANSIENT_DIVERGENCE",
    ]
    assert [e.sample_count for e in div_events] == [3, 2]
    assert div_events[0].alignment_session_id == 0
    assert div_events[1].alignment_session_id == 0
    assert res.provenance["effective_thresholds"]["max_divergence_gap_s"] == {
        "value": gap_s,
        "source": "anomaly_config",
        "boundary": "inclusive_le",
    }


def test_synthetic_schema_compatibility_legacy_v1_v2_and_v2_1():
    lat0 = 47.397742
    # 1. legacy_v1: 655.35 sentinel filtered -> unverified accuracy; 0.7 -> valid HDOP
    v1_ds = _make_dataset(
        LEGACY_V1_SCHEMA,
        [
            {
                "received_at_utc": "2026-12-07T00:00:00.000000+00:00",
                "message_type": "GLOBAL_POSITION_INT",
                "time_boot_ms": 1000,
                "latitude_deg": lat0,
                "longitude_deg": 8.545594,
            },
            {
                "received_at_utc": "2026-12-07T00:00:00.020000+00:00",
                "message_type": "GPS_RAW_INT",
                "time_usec": 1_020_000,
                "gps_fix_type": 3,
                "satellites_visible": 10,
                "gps_eph_m": 655.35,
                "latitude_deg": lat0,
                "longitude_deg": 8.545594,
            },
            {
                "received_at_utc": "2026-12-07T00:00:00.050000+00:00",
                "message_type": "GPS_RAW_INT",
                "time_usec": 1_050_000,
                "gps_fix_type": 3,
                "satellites_visible": 10,
                "gps_eph_m": 0.7,
                "latitude_deg": lat0,
                "longitude_deg": 8.545594,
            },
        ],
    )
    assert tuple(v1_ds.dataframe.columns) == LEGACY_V1_SCHEMA.columns
    v1_res = analyze_navigation_anomalies(
        v1_ds,
        feature_config=NavigationFeatureConfig(
            alignment_config=AlignmentConfig(allow_legacy_utc_fallback=True)
        ),
    )
    v1_rules = [e.rule_id for e in v1_res.events]
    assert "NAV_GPS_QUALITY_DEGRADED" not in v1_rules
    assert "NAV_GPS_QUALITY_PARTIAL_UNVERIFIED" in v1_rules
    assert "NAV_LEGACY_UTC_CLOCK_DEGRADED" in v1_rules

    # 2. integrity_v2 (85 cols, no gps_position_valid):
    # gps_hdop=655.35 MUST trigger NAV_GPS_QUALITY_DEGRADED (NOT legacy sentinel filter),
    # and gps_fix_type=1 MUST trigger fix exclusion without gps_position_valid column.
    v2_ds = _make_dataset(
        INTEGRITY_V2_SCHEMA,
        [
            _gpos_row(1_000_000_000, lat0),
            _gps_row(1_010_000_000, lat0, fix_type=1, pos_valid=None),
            _gps_row(1_050_000_000, lat0, fix_type=3, pos_valid=None, sats=10, hdop=655.35, h_acc=None),
        ],
    )
    assert tuple(v2_ds.dataframe.columns) == INTEGRITY_V2_SCHEMA.columns
    v2_res = analyze_navigation_anomalies(v2_ds)
    v2_rules = [e.rule_id for e in v2_res.events]
    assert "NAV_GPS_INVALID_FIX_EXCLUDED" in v2_rules
    assert "NAV_GPS_QUALITY_DEGRADED" in v2_rules
    deg_v2 = next(e for e in v2_res.events if e.rule_id == "NAV_GPS_QUALITY_DEGRADED")
    assert deg_v2.evidence["max_hdop_observed"] == pytest.approx(655.35)

    # 3. integrity_v2.1 (86 cols): gps_position_valid=False overrides fix gating cleanly
    v21_ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _gpos_row(1_000_000_000, lat0),
            _gps_row(1_010_000_000, lat0 + 0.01, fix_type=3, pos_valid=False),
            _gps_row(1_050_000_000, lat0, fix_type=3, pos_valid=True, hdop=0.8),
        ],
    )
    assert len(v21_ds.dataframe.columns) == 86
    assert tuple(v21_ds.dataframe.columns) == INTEGRITY_V2_1_SCHEMA.columns
    v21_res = analyze_navigation_anomalies(
        v21_ds,
        feature_config=NavigationFeatureConfig(
            alignment_config=AlignmentConfig(require_valid_gps_fix=False)
        ),
    )
    assert [e.rule_id for e in v21_res.events] == [
        "NAV_GPS_INVALID_FIX",
        "NAV_GPS_HEALTH_OR_FUSION_UNKNOWN",
    ]
    assert v21_res.summary["comparison_qualified_rows"] == 1
    assert v21_res.summary["navigation_consistency_event_count"] == 0


def test_upstream_excluded_invalid_fix_missing_ts_and_invalid_domain_break_continuity():
    lat0 = 47.397742
    lat_div = 47.398742  # ~111 m

    # A. Invalid GPS fix excluded upstream (exact reproduced defect scenario)
    ds_invalid_fix = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _gpos_row(1_000_000_000, lat0),
            _gps_row(1_010_000_000, lat_div, fix_type=3, pos_valid=True),
            _gps_row(1_050_000_000, lat0, fix_type=1, pos_valid=False),
            _gps_row(1_090_000_000, lat_div, fix_type=3, pos_valid=True),
            _gps_row(1_130_000_000, lat_div, fix_type=3, pos_valid=True),
        ],
    )
    assert len(ds_invalid_fix.dataframe.columns) == 86
    assert tuple(ds_invalid_fix.dataframe.columns) == INTEGRITY_V2_1_SCHEMA.columns

    feat_fix = extract_gps_consistency_features(ds_invalid_fix)
    assert feat_fix.alignment_result.diagnostics["excluded_reference_row_indices"] == (2,)
    res_fix = detect_navigation_anomalies(
        feat_fix,
        config=AnomalyConfig(
            max_abs_host_residual_rate_mps=5000.0,
            emit_unknown_health_or_fusion_events=False,
        ),
    )
    assert [e.rule_id for e in res_fix.events] == [
        "NAV_GPS_INVALID_FIX_EXCLUDED",
        "NAV_POS_SINGLE_SAMPLE_DIVERGENCE",
        "NAV_POS_TRANSIENT_DIVERGENCE",
    ]
    assert res_fix.events[1].sample_count == 1
    assert res_fix.events[2].sample_count == 2

    # B. Missing received_mono_ns on GPS_RAW_INT excluded upstream breaks continuity
    row_missing_ts = _gps_row(1_050_000_000, lat0)
    row_missing_ts["received_mono_ns"] = None
    ds_missing_ts = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _gpos_row(1_000_000_000, lat0),
            _gps_row(1_010_000_000, lat_div),
            row_missing_ts,
            _gps_row(1_090_000_000, lat_div),
            _gps_row(1_130_000_000, lat_div),
        ],
    )
    feat_ts = extract_gps_consistency_features(ds_missing_ts)
    assert feat_ts.alignment_result.diagnostics["excluded_reference_row_indices"] == (2,)
    res_ts = detect_navigation_anomalies(
        feat_ts,
        config=AnomalyConfig(
            max_abs_host_residual_rate_mps=5000.0,
            emit_unknown_health_or_fusion_events=False,
        ),
    )
    assert [e.rule_id for e in res_ts.events] == [
        "NAV_DATA_MISSING_TIMESTAMPS_EXCLUDED",
        "NAV_POS_SINGLE_SAMPLE_DIVERGENCE",
        "NAV_POS_TRANSIENT_DIVERGENCE",
    ]

    # C. Invalid time_usec_domain on GPS_RAW_INT excluded upstream breaks continuity
    row_bad_dom = _gps_row(1_050_000_000, lat0)
    row_bad_dom["time_usec_domain"] = "bogus_domain"
    ds_bad_dom = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _gpos_row(1_000_000_000, lat0),
            _gps_row(1_010_000_000, lat_div),
            row_bad_dom,
            _gps_row(1_090_000_000, lat_div),
            _gps_row(1_130_000_000, lat_div),
        ],
    )
    feat_dom = extract_gps_consistency_features(ds_bad_dom)
    assert feat_dom.alignment_result.diagnostics["excluded_reference_row_indices"] == (2,)
    res_dom = detect_navigation_anomalies(
        feat_dom,
        config=AnomalyConfig(
            max_abs_host_residual_rate_mps=5000.0,
            emit_unknown_health_or_fusion_events=False,
        ),
    )
    assert [e.rule_id for e in res_dom.events] == [
        "NAV_DATA_INVALID_CLOCK_DOMAIN_EXCLUDED",
        "NAV_POS_SINGLE_SAMPLE_DIVERGENCE",
        "NAV_POS_TRANSIENT_DIVERGENCE",
    ]


def test_normal_intervening_messages_and_other_source_exclusions_do_not_break_runs():
    lat0 = 47.397742
    lat_div = 47.398742

    # D & F: Intervening ATTITUDE, HIGHRES_IMU, GLOBAL_POSITION_INT AND an excluded
    # invalid GPS row from src_system=2 sitting between src_system=1 rows must NOT break sys=1.
    rows: list[dict[str, object]] = [
        _gpos_row(1_000_000_000, lat0, sys_id=1),
        _gps_row(1_010_000_000, lat_div, sys_id=1),
        {
            "received_mono_ns": 1_020_000_000,
            "message_type": "ATTITUDE",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 1020,
            "roll_rad": 0.01,
        },
        {
            "received_mono_ns": 1_030_000_000,
            "message_type": "HIGHRES_IMU",
            "src_system": 1,
            "src_component": 1,
            "time_usec": 1_030_000,
            "time_usec_domain": "boot_us",
            "accel_x_mps2": 0.1,
        },
        _gpos_row(1_040_000_000, lat0, sys_id=1),
        # Excluded invalid GPS fix belonging to src_system=2 (row index 5)
        _gps_row(1_045_000_000, lat0, sys_id=2, fix_type=1, pos_valid=False),
        _gps_row(1_050_000_000, lat_div, sys_id=1),
        {
            "received_mono_ns": 1_060_000_000,
            "message_type": "ATTITUDE",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 1060,
            "roll_rad": 0.02,
        },
        _gps_row(1_090_000_000, lat_div, sys_id=1),
    ]
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows)
    feat = extract_gps_consistency_features(ds)
    assert feat.alignment_result.diagnostics["excluded_reference_row_indices"] == (5,)
    assert feat.alignment_result.diagnostics["excluded_reference_row_context"] == {5: (2, 1, 0)}

    res = detect_navigation_anomalies(
        feat, config=AnomalyConfig(max_abs_host_residual_rate_mps=5000.0)
    )
    div_events = [e for e in res.events if e.category == "gps_fused_position_divergence"]
    assert [e.rule_id for e in div_events] == ["NAV_POS_SUSTAINED_DIVERGENCE"]
    assert div_events[0].sample_count == 3
    assert div_events[0].severity == "high"
    assert (div_events[0].src_system, div_events[0].alignment_session_id) == (1, 0)


def test_multiple_exclusions_sorted_deterministic_and_rate_continuity_broken():
    lat0 = 47.397742
    lat1 = 47.397942  # ~22.2 m jump
    lat2 = 47.398142  # ~44.5 m
    lat3 = 47.398342  # ~66.7 m

    bad_dom = _gps_row(1_090_000_000, lat0)
    bad_dom["time_usec_domain"] = "bad"
    missing_ts = _gps_row(1_170_000_000, lat0)
    missing_ts["received_mono_ns"] = None

    rows = [
        _gpos_row(1_000_000_000, lat0),
        _gps_row(1_000_000_000, lat0),  # 1: r=0 (stream_start)
        _gps_row(1_050_000_000, lat1),  # 2: r=22.2m -> rate=+445 m/s (spike 1)
        bad_dom,                        # 3: excluded invalid domain between rate spikes!
        _gps_row(1_130_000_000, lat2),  # 4: r=44.5m -> rate=+278 m/s (spike after excl)
        missing_ts,                     # 5: excluded missing ts
        _gps_row(1_210_000_000, lat3),  # 6: r=66.7m -> rate=+278 m/s (spike after second excl)
    ]
    ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows)
    feat = extract_gps_consistency_features(
        ds,
        config=NavigationFeatureConfig(
            alignment_config=AlignmentConfig(default_tolerance_ns=500_000_000)
        ),
    )
    assert feat.alignment_result.diagnostics["excluded_reference_row_indices"] == (3, 5)

    res1 = detect_navigation_anomalies(
        feat,
        config=AnomalyConfig(
            horizontal_residual_threshold_m=500.0,
            max_abs_host_residual_rate_mps=5.0,
            min_sustained_rate_samples=2,
            stale_match_age_ms=None,
        ),
    )
    res2 = detect_navigation_anomalies(
        feat,
        config=AnomalyConfig(
            horizontal_residual_threshold_m=500.0,
            max_abs_host_residual_rate_mps=5.0,
            min_sustained_rate_samples=2,
            stale_match_age_ms=None,
        ),
    )

    rate_events = [e for e in res1.events if e.category == "residual_rate_anomaly"]
    assert [e.rule_id for e in rate_events] == [
        "NAV_HOST_RESIDUAL_RATE_SINGLE_SPIKE",
        "NAV_HOST_RESIDUAL_RATE_SINGLE_SPIKE",
        "NAV_HOST_RESIDUAL_RATE_SINGLE_SPIKE",
    ]
    assert [e.sample_count for e in rate_events] == [1, 1, 1]
    pd.testing.assert_frame_equal(res1.events_frame, res2.events_frame)
    assert res1.summary == res2.summary
    assert res1.provenance == res2.provenance


def test_anomaly_events_invariant_across_arbitrary_dataframe_indices():
    lat0 = 47.397742
    lat_div = 47.398742  # ~111 m divergence -> large rate jump too

    # Sequence mixes: intervening non-GPS messages, duplicate-label risk on two excluded
    # rows from sys=1 and sys=2, retained divergent divergence + residual-rate samples,
    # and a multi-sample sustained segment on sys=1.
    rows: list[dict[str, object]] = [
        _gpos_row(1_000_000_000, lat0, sys_id=1),                                # 0: GPOS anchor
        _gps_row(1_000_000_000, lat0, sys_id=1),                                 # 1: baseline r=0
        _gps_row(1_050_000_000, lat_div, sys_id=1),                              # 2: divergent + rate spike (count 1)
        {
            "received_mono_ns": 1_060_000_000,
            "message_type": "ATTITUDE",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 1060,
            "roll_rad": 0.01,
        },                                                                       # 3: intervening non-GPS
        _gps_row(1_070_000_000, lat0, sys_id=1, fix_type=1, pos_valid=False),    # 4: excluded sys=1 invalid fix
        _gps_row(1_080_000_000, lat0, sys_id=2, fix_type=1, pos_valid=False),    # 5: excluded sys=2 invalid fix
        _gps_row(1_090_000_000, lat0, sys_id=1),                                 # 6: r=0 (rate spike broken after 4)
        _gps_row(1_130_000_000, lat_div, sys_id=1),                              # 7: divergent + rate spike
        _gps_row(1_170_000_000, lat_div, sys_id=1),                              # 8: divergent (transient 2 with 7)
    ]

    index_variants = [
        pd.RangeIndex(0, len(rows)),
        pd.Index([10, 25, 37, 42, 55, 61, 77, 88, 99]),
        pd.Index([90, 80, 70, 60, 50, 40, 30, 20, 10]),
        pd.Index([f"row-{i}" for i in range(len(rows))]),
        pd.Index([0, 5, 5, 5, 7, 7, 7, 12, 12]),
    ]

    cfg = AnomalyConfig(
        min_sustained_divergence_samples=3,
        max_abs_host_residual_rate_mps=5.0,
        min_sustained_rate_samples=2,
        max_divergence_gap_s=1.5,
    )

    baseline = analyze_navigation_anomalies(
        _make_dataset(INTEGRITY_V2_1_SCHEMA, rows), anomaly_config=cfg
    )
    assert [e.rule_id for e in baseline.events if e.category == "gps_fused_position_divergence"] == [
        "NAV_POS_SINGLE_SAMPLE_DIVERGENCE",
        "NAV_POS_TRANSIENT_DIVERGENCE",
    ]
    assert [e.rule_id for e in baseline.events if e.category == "residual_rate_anomaly"] == [
        "NAV_HOST_RESIDUAL_RATE_SINGLE_SPIKE",
        "NAV_HOST_RESIDUAL_RATE_SUSTAINED",
    ]

    for custom_idx in index_variants[1:]:
        ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows)
        ds_custom = TelemetryDataset(
            dataframe=ds.dataframe.set_axis(custom_idx, axis=0),
            schema_version=ds.schema_version,
            schema_profile=ds.schema_profile,
            source_path=ds.source_path,
            metadata=ds.metadata,
        )
        res = analyze_navigation_anomalies(ds_custom, anomaly_config=cfg)
        assert res.events == baseline.events
        pd.testing.assert_frame_equal(res.events_frame, baseline.events_frame)
        assert res.summary == baseline.summary


def test_missing_source_session_attribution_and_pre_post_boundary_exclusions():
    lat0 = 47.397742
    lat_div = 47.398742

    # 1. Pre-first and post-last excluded rows must NOT break sustained divergence between them.
    ds_bounds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _gps_row(900_000_000, lat0, fix_type=1, pos_valid=False),   # 0: before first retained
            _gpos_row(1_000_000_000, lat0),                             # 1
            _gps_row(1_010_000_000, lat_div),                           # 2: valid div 1
            _gps_row(1_050_000_000, lat_div),                           # 3: valid div 2
            _gps_row(1_090_000_000, lat_div),                           # 4: valid div 3
            _gps_row(1_130_000_000, lat0, fix_type=1, pos_valid=False), # 5: after last retained
        ],
    )
    res_bounds = analyze_navigation_anomalies(
        ds_bounds,
        anomaly_config=AnomalyConfig(max_abs_host_residual_rate_mps=5000.0),
    )
    div_bounds = [e for e in res_bounds.events if e.category == "gps_fused_position_divergence"]
    assert [e.rule_id for e in div_bounds] == ["NAV_POS_SUSTAINED_DIVERGENCE"]
    assert div_bounds[0].sample_count == 3
    assert (div_bounds[0].first_ref_row_index, div_bounds[0].last_ref_row_index) == (2, 4)

    # 2. Missing source & missing session attribution ((None, None, None)) breaks conservatively,
    # while missing-source exclusion in session 1 ((None, None, 1)) does NOT break session 0,
    # and partial source ((1, None, 0)) does NOT wildcard-break stream (1, 1, 0).
    unattr_missing_ts = _gps_row(1_050_000_000, lat0)
    unattr_missing_ts["src_system"] = None
    unattr_missing_ts["src_component"] = None
    unattr_missing_ts["received_mono_ns"] = None

    ds_unattr = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _gpos_row(1_000_000_000, lat0),
            _gps_row(1_010_000_000, lat_div),
            unattr_missing_ts,  # (None, None, None) strictly between 1 and 3 -> breaks!
            _gps_row(1_090_000_000, lat_div),
            _gps_row(1_130_000_000, lat_div),
        ],
    )
    feat_unattr = extract_gps_consistency_features(ds_unattr)
    assert feat_unattr.alignment_result.diagnostics["excluded_reference_row_context"] == {
        2: (None, None, None)
    }
    res_unattr = detect_navigation_anomalies(
        feat_unattr, config=AnomalyConfig(max_abs_host_residual_rate_mps=5000.0)
    )
    div_unattr = [e for e in res_unattr.events if e.category == "gps_fused_position_divergence"]
    assert [e.rule_id for e in div_unattr] == [
        "NAV_POS_SINGLE_SAMPLE_DIVERGENCE",
        "NAV_POS_TRANSIENT_DIVERGENCE",
    ]

    # Partial source (1, None, 0) & different-session missing source (None, None, 1) do NOT break (1, 1, 0)
    partial_src_excl = _gps_row(1_045_000_000, lat0, fix_type=1, pos_valid=False)
    partial_src_excl["src_component"] = None
    diff_sess_missing_src = _gps_row(500_000_000, lat0, fix_type=1, pos_valid=False)
    diff_sess_missing_src["src_system"] = None
    diff_sess_missing_src["src_component"] = None
    # Note: 1_045_000_000 -> 500_000_000 is negative delta (session 1), then next 1_050_000_000 starts session 2!
    # Put diff-session exclusion AFTER session 0 (gap > 5s) instead so session 0 stays contiguous:
    diff_sess_missing_src_later = _gps_row(8_000_000_000, lat0, fix_type=1, pos_valid=False)
    diff_sess_missing_src_later["src_system"] = None
    diff_sess_missing_src_later["src_component"] = None

    ds_iso = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _gpos_row(1_000_000_000, lat0, sys_id=1),
            _gps_row(1_010_000_000, lat_div, sys_id=1),
            partial_src_excl,  # (1, None, 0) -> isolated from (1, 1, 0)
            _gps_row(1_050_000_000, lat_div, sys_id=1),
            _gps_row(1_090_000_000, lat_div, sys_id=1),
            diff_sess_missing_src_later,  # (None, None, 1) after sustained run in session 0
        ],
    )
    res_iso = analyze_navigation_anomalies(
        ds_iso, anomaly_config=AnomalyConfig(max_abs_host_residual_rate_mps=5000.0)
    )
    div_iso = [e for e in res_iso.events if e.category == "gps_fused_position_divergence"]
    assert [e.rule_id for e in div_iso] == ["NAV_POS_SUSTAINED_DIVERGENCE"]
    assert div_iso[0].sample_count == 3
