"""Regression tests for GPS validity separation, health/fusion context, and sitl_gps_wrong."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from telemetry_analysis.alignment import AlignmentConfig
from telemetry_analysis.anomaly_detector import (
    AnomalyConfig,
    analyze_navigation_anomalies,
    detect_navigation_anomalies,
)
from telemetry_analysis.loader import TelemetryDataset, load_telemetry_csv
from telemetry_analysis.navigation_features import (
    NavigationFeatureConfig,
    extract_gps_consistency_features,
)
from telemetry_analysis.schema import (
    INTEGRITY_V2_1_SCHEMA,
    LEGACY_V1_SCHEMA,
    SchemaProfile,
)

# Verified PX4 SITL bitmask constants
_SYS_GPS_BIT = 32
_SYS_ALL_NOMINAL = 1394657599
_SYS_GPS_UNHEALTHY = _SYS_ALL_NOMINAL & ~_SYS_GPS_BIT
_EST_NOMINAL_ACTIVE = 959  # ATTITUDE|VEL_H|VEL_V|POS_H_REL|POS_H_ABS|POS_V_ABS|CONST_POS|PRED_REL|PRED_ABS
_EST_REJECTED_165 = 165    # GNSS horiz aiding & pred cleared (CONST_POS|POS_V_ABS|VEL_V|ATTITUDE)
_EST_GPS_GLITCH = _EST_NOMINAL_ACTIVE | 1024


def _make_dataset(
    schema_profile: SchemaProfile, rows: list[dict[str, Any]]
) -> TelemetryDataset:
    records = [{col: row.get(col, pd.NA) for col in schema_profile.columns} for row in rows]
    df = pd.DataFrame(records)
    for col in (
        "received_mono_ns",
        "time_usec",
        "time_boot_ms",
        "src_system",
        "src_component",
        "gps_fix_type",
        "satellites_visible",
        "est_flags",
        "sys_sensors_present",
        "sys_sensors_enabled",
        "sys_sensors_health",
    ):
        if col in df.columns:
            dtype = (
                "UInt64"
                if col in ("received_mono_ns", "time_usec")
                else "UInt16"
                if col == "est_flags"
                else "UInt8"
                if col in ("src_system", "src_component", "gps_fix_type", "satellites_visible")
                else "UInt32"
            )
            df[col] = pd.to_numeric(df[col], errors="coerce").astype(dtype)
    for col in (
        "gps_latitude_deg",
        "gps_longitude_deg",
        "gpos_latitude_deg",
        "gpos_longitude_deg",
        "latitude_deg",
        "longitude_deg",
        "gps_hdop",
        "gps_eph_m",
        "gps_h_acc_m",
    ):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype("float64")
    if "gps_position_valid" in df.columns:
        df["gps_position_valid"] = df["gps_position_valid"].astype("boolean")
    return TelemetryDataset(
        dataframe=df,
        schema_version=schema_profile.version,
        schema_profile=schema_profile,
        source_path=Path("synthetic_gps_validity.csv"),
        metadata={},
    )


def _gps(
    mono_ns: int,
    *,
    fix_type: int = 3,
    pos_valid: bool | None = True,
    lat: float | None = 47.397971,
    lon: float | None = 8.546164,
    sats: int | None = 10,
    hdop: float | None = 0.7,
    h_acc: float | None = 0.9,
) -> dict[str, Any]:
    return {
        "received_mono_ns": mono_ns,
        "message_type": "GPS_RAW_INT",
        "src_system": 1,
        "src_component": 1,
        "time_usec": mono_ns // 1_000,
        "time_usec_domain": "boot_us",
        "gps_fix_type": fix_type,
        "gps_position_valid": pos_valid,
        "gps_latitude_deg": lat,
        "gps_longitude_deg": lon,
        "satellites_visible": sats,
        "gps_hdop": hdop,
        "gps_h_acc_m": h_acc,
    }


def _gpos(mono_ns: int, *, lat: float = 47.397971, lon: float = 8.546164) -> dict[str, Any]:
    return {
        "received_mono_ns": mono_ns,
        "message_type": "GLOBAL_POSITION_INT",
        "src_system": 1,
        "src_component": 1,
        "time_boot_ms": mono_ns // 1_000_000,
        "gpos_latitude_deg": lat,
        "gpos_longitude_deg": lon,
    }


def _sys(
    mono_ns: int,
    *,
    health: int = _SYS_ALL_NOMINAL,
    present: int | None = _SYS_ALL_NOMINAL,
    enabled: int | None = _SYS_ALL_NOMINAL,
) -> dict[str, Any]:
    return {
        "received_mono_ns": mono_ns,
        "message_type": "SYS_STATUS",
        "src_system": 1,
        "src_component": 1,
        "sys_sensors_health": health,
        "sys_sensors_present": present,
        "sys_sensors_enabled": enabled,
    }


def _est(mono_ns: int, *, flags: int = _EST_NOMINAL_ACTIVE) -> dict[str, Any]:
    return {
        "received_mono_ns": mono_ns,
        "message_type": "ESTIMATOR_STATUS",
        "src_system": 1,
        "src_component": 1,
        "time_usec": mono_ns // 1_000,
        "time_usec_domain": "boot_us",
        "est_flags": flags,
    }


def _assert_no_spoofing_labels(res: Any) -> None:
    for ev in res.events:
        assert "spoof" not in ev.rule_id.lower()
        assert "spoof" not in ev.category.lower()


def test_case1_case7_fix3_valid_healthy_and_active_fusion() -> None:
    """Cases 1 & 7: fix_type=3 + valid coords + healthy SYS_STATUS + active EKF -> consistent, 0 events."""
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _sys(1_000_000_000, health=_SYS_ALL_NOMINAL),
            _est(1_000_000_000, flags=_EST_NOMINAL_ACTIVE),
            _gpos(1_000_000_000),
            _gps(1_020_000_000, fix_type=3, pos_valid=True),
        ],
    )
    feat = extract_gps_consistency_features(ds)
    ff = feat.features_frame
    assert len(ff) == 1
    assert bool(ff.loc[0, "gps_coordinates_available"]) is True
    assert bool(ff.loc[0, "gps_fix_usable"]) is True
    assert ff.loc[0, "gps_health_status"] == "healthy"
    assert ff.loc[0, "gps_fusion_status"] == "active"
    assert ff.loc[0, "consistency_indicator"] == "consistent"
    anom = detect_navigation_anomalies(feat)
    assert anom.events == ()
    _assert_no_spoofing_labels(anom)


def test_case2_fix2_valid_coords_is_insufficient_not_consistent() -> None:
    """Case 2: fix_type=2 even with pos_valid=True -> gps_fix_usable=False, insufficient_gps_fix."""
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _sys(1_000_000_000, health=_SYS_ALL_NOMINAL),
            _est(1_000_000_000, flags=_EST_NOMINAL_ACTIVE),
            _gpos(1_000_000_000),
            _gps(1_020_000_000, fix_type=2, pos_valid=True),
            _gps(1_053_000_000, fix_type=2, pos_valid=True),
        ],
    )
    feat = extract_gps_consistency_features(ds)
    ff = feat.features_frame
    assert len(ff) == 2
    assert ff["gps_coordinates_available"].all()
    assert not ff["gps_fix_usable"].any()
    assert (ff["consistency_indicator"] == "insufficient_gps_fix").all()
    assert ff["horizontal_residual_m"].isna().all()

    anom = detect_navigation_anomalies(feat)
    assert [e.rule_id for e in anom.events] == ["NAV_GPS_INSUFFICIENT_FIX"]
    ev = anom.events[0]
    assert ev.sample_count == 2
    assert ev.evidence["observed_gps_fix_types"] == [2]
    assert ev.evidence["gps_coordinates_available_count"] == 2
    _assert_no_spoofing_labels(anom)


def test_case3_case4_fix1_and_fix0_behavior() -> None:
    """Cases 3 & 4: fix_type=1 (with valid coords) and fix_type=0 (NO_GPS) rejected cleanly."""
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _sys(1_000_000_000),
            _est(1_000_000_000),
            _gpos(1_000_000_000),
            _gps(1_020_000_000, fix_type=1, pos_valid=False),
            _gps(1_060_000_000, fix_type=0, pos_valid=False, lat=0.0, lon=0.0, sats=None, hdop=None, h_acc=None),
        ],
    )
    # Default alignment excludes both invalid fixes
    default_anom = analyze_navigation_anomalies(ds)
    assert [e.rule_id for e in default_anom.events] == ["NAV_GPS_INVALID_FIX_EXCLUDED"]

    # Unfiltered inspection separates coordinate availability vs unusable fix
    feat_unfiltered = extract_gps_consistency_features(
        ds,
        NavigationFeatureConfig(
            alignment_config=AlignmentConfig(require_valid_gps_fix=False),
            reject_zero_origin_coordinates=True,
        ),
    )
    ff = feat_unfiltered.features_frame
    assert bool(ff.loc[0, "gps_coordinates_available"]) is True
    assert bool(ff.loc[1, "gps_coordinates_available"]) is False
    assert not ff["gps_fix_usable"].any()
    assert (ff["consistency_indicator"] == "invalid_gps_fix").all()
    anom = detect_navigation_anomalies(feat_unfiltered)
    assert [e.rule_id for e in anom.events] == ["NAV_GPS_INVALID_FIX"]
    assert anom.events[0].sample_count == 2


def test_case5_invalid_lat_lon() -> None:
    """Case 5: out-of-range WGS-84 coordinates flagged invalid_coordinates without residual."""
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _sys(1_000_000_000),
            _est(1_000_000_000),
            _gpos(1_000_000_000),
            _gps(1_020_000_000, fix_type=3, lat=95.0, lon=185.0),
        ],
    )
    feat = extract_gps_consistency_features(ds)
    assert bool(feat.features_frame.loc[0, "gps_coordinates_available"]) is False
    assert feat.features_frame.loc[0, "consistency_indicator"] == "invalid_coordinates"
    anom = detect_navigation_anomalies(feat)
    assert [e.rule_id for e in anom.events] == ["NAV_DATA_INVALID_COORDINATES"]
    _assert_no_spoofing_labels(anom)


def test_case6_gps_health_explicitly_unhealthy() -> None:
    """Case 6: SYS_STATUS GPS unhealthy bit clear surfaced even if fix_type==3 and coords match."""
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _sys(1_000_000_000, health=_SYS_GPS_UNHEALTHY),
            _est(1_000_000_000, flags=_EST_NOMINAL_ACTIVE),
            _gpos(1_000_000_000),
            _gps(1_020_000_000, fix_type=3),
            _gps(1_053_000_000, fix_type=3),
            _gps(1_086_000_000, fix_type=3),
        ],
    )
    feat = extract_gps_consistency_features(ds)
    ff = feat.features_frame
    assert (ff["gps_health_status"] == "unhealthy").all()
    assert (ff["consistency_indicator"] == "gps_health_degraded").all()
    anom = detect_navigation_anomalies(feat)
    assert [e.rule_id for e in anom.events] == ["NAV_GPS_SENSOR_UNHEALTHY"]
    assert anom.events[0].severity == "high"
    assert anom.events[0].sample_count == 3
    _assert_no_spoofing_labels(anom)


def test_case8_and_case12_unavailable_sys_or_estimator_status_is_unknown() -> None:
    """Cases 8 & 12: missing SYS_STATUS or ESTIMATOR_STATUS stays unknown, never unhealthy."""
    # Case 8: EST active, SYS_STATUS absent
    ds_no_sys = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _est(1_000_000_000, flags=_EST_NOMINAL_ACTIVE),
            _gpos(1_000_000_000),
            _gps(1_020_000_000, fix_type=3),
        ],
    )
    feat_no_sys = extract_gps_consistency_features(ds_no_sys)
    ff1 = feat_no_sys.features_frame
    assert ff1.loc[0, "gps_health_status"] == "unknown"
    assert ff1.loc[0, "gps_fusion_status"] == "active"
    assert ff1.loc[0, "consistency_indicator"] == "consistent_health_unknown"
    anom1 = detect_navigation_anomalies(feat_no_sys)
    assert [e.rule_id for e in anom1.events] == ["NAV_GPS_HEALTH_OR_FUSION_UNKNOWN"]
    assert anom1.events[0].severity == "info"
    assert anom1.events[0].evidence["health_unknown_count"] == 1
    assert anom1.events[0].evidence["fusion_unknown_count"] == 0

    # Case 12: SYS healthy, ESTIMATOR_STATUS absent
    ds_no_est = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _sys(1_000_000_000, health=_SYS_ALL_NOMINAL),
            _gpos(1_000_000_000),
            _gps(1_020_000_000, fix_type=3),
        ],
    )
    feat_no_est = extract_gps_consistency_features(ds_no_est)
    ff2 = feat_no_est.features_frame
    assert ff2.loc[0, "gps_health_status"] == "healthy"
    assert ff2.loc[0, "gps_fusion_status"] == "unknown"
    assert ff2.loc[0, "consistency_indicator"] == "consistent_health_unknown"
    anom2 = detect_navigation_anomalies(feat_no_est)
    assert [e.rule_id for e in anom2.events] == ["NAV_GPS_HEALTH_OR_FUSION_UNKNOWN"]
    assert anom2.events[0].evidence["fusion_unknown_count"] == 1
    _assert_no_spoofing_labels(anom2)


def test_case9_gnss_fusion_rejected_while_coordinates_available() -> None:
    """Case 9: EKF2 stops horizontal aiding / flags glitch while coordinates remain valid."""
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _sys(1_000_000_000, health=_SYS_ALL_NOMINAL),
            _est(1_000_000_000, flags=_EST_REJECTED_165),
            _gpos(1_000_000_000),
            _gps(1_020_000_000, fix_type=3),
            _est(1_100_000_000, flags=_EST_GPS_GLITCH),
            _gpos(1_100_000_000),
            _gps(1_120_000_000, fix_type=3),
            _gps(1_153_000_000, fix_type=3),
        ],
    )
    feat = extract_gps_consistency_features(ds)
    ff = feat.features_frame
    assert (ff["gps_fusion_status"] == "rejected_or_unavailable").all()
    assert (ff["consistency_indicator"] == "gnss_fusion_unavailable").all()
    anom = detect_navigation_anomalies(feat)
    assert [e.rule_id for e in anom.events] == ["NAV_GNSS_FUSION_UNAVAILABLE"]
    assert anom.events[0].severity == "high"
    assert sorted(anom.events[0].evidence["fusion_rejection_details"]) == [
        "gps_glitch_flagged",
        "horiz_pos_vel_aiding_inactive",
    ]
    _assert_no_spoofing_labels(anom)


def test_case10_legacy_v1_dataset_without_sys_status() -> None:
    """Case 10: legacy_v1 has unknown health & fusion, never marked unhealthy or consistent-confirmed."""
    ds = _make_dataset(
        LEGACY_V1_SCHEMA,
        [
            {
                "received_at_utc": "2026-12-07T00:00:00.000000+00:00",
                "message_type": "GLOBAL_POSITION_INT",
                "time_boot_ms": 1000,
                "latitude_deg": 47.397971,
                "longitude_deg": 8.546164,
            },
            {
                "received_at_utc": "2026-12-07T00:00:00.050000+00:00",
                "message_type": "GPS_RAW_INT",
                "time_usec": 1_050_000,
                "gps_fix_type": 3,
                "satellites_visible": 10,
                "gps_eph_m": 0.8,
                "latitude_deg": 47.397971,
                "longitude_deg": 8.546164,
            },
        ],
    )
    feat = extract_gps_consistency_features(
        ds, NavigationFeatureConfig(alignment_config=AlignmentConfig(allow_legacy_utc_fallback=True))
    )
    ff = feat.features_frame
    assert ff.loc[0, "gps_health_status"] == "unknown"
    assert ff.loc[0, "gps_fusion_status"] == "unknown"
    assert ff.loc[0, "consistency_indicator"] == "consistent_health_unknown"


def test_case11_stale_health_telemetry() -> None:
    """Case 11: prior SYS_STATUS that ages out of tolerance -> stale, NOT healthy or unhealthy."""
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _sys(1_000_000_000, health=_SYS_ALL_NOMINAL),
            _est(1_000_000_000, flags=_EST_NOMINAL_ACTIVE),
            _gpos(1_000_000_000),
            _gps(1_020_000_000, fix_type=3),
            # 2.5 s later: SYS_STATUS stopped (>2.0 s default state tolerance), GPOS & EST keep updating
            _est(3_500_000_000, flags=_EST_NOMINAL_ACTIVE),
            _gpos(3_500_000_000),
            _gps(3_520_000_000, fix_type=3),
        ],
    )
    feat = extract_gps_consistency_features(ds)
    ff = feat.features_frame
    assert ff.loc[0, "gps_health_status"] == "healthy"
    assert ff.loc[1, "gps_health_status"] == "stale"
    assert ff.loc[1, "consistency_indicator"] == "consistent_health_or_fusion_stale"
    anom = detect_navigation_anomalies(feat)
    assert [e.rule_id for e in anom.events] == ["NAV_GPS_HEALTH_OR_FUSION_STALE"]


def test_case13_and_case14_mixed_rates_and_no_future_leakage() -> None:
    """Cases 13 & 14: multi-rate 30Hz GPS + 5Hz SYS + 1Hz EST with strict causal non-leakage."""
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            _gpos(1_000_000_000),
            # GPS before ANY SYS_STATUS or ESTIMATOR_STATUS arrives -> MUST remain unknown (no future leak!)
            _gps(1_010_000_000, fix_type=3),
            # Future SYS_STATUS unhealthy and EST active arrive at t=1.20s
            _sys(1_200_000_000, health=_SYS_GPS_UNHEALTHY),
            _est(1_200_000_000, flags=_EST_NOMINAL_ACTIVE),
            _gpos(1_200_000_000),
            # High-rate GPS samples share prior causal state within tolerance
            _gps(1_233_000_000, fix_type=3),
            _gps(1_266_000_000, fix_type=3),
            _sys(1_400_000_000, health=_SYS_ALL_NOMINAL),
            _gpos(1_400_000_000),
            _gps(1_410_000_000, fix_type=3),
        ],
    )
    feat = extract_gps_consistency_features(ds)
    ff = feat.features_frame
    assert ff.loc[0, "gps_health_status"] == "unknown"
    assert ff.loc[0, "gps_fusion_status"] == "unknown"
    assert ff.loc[1, "gps_health_status"] == "unhealthy"
    assert ff.loc[2, "gps_health_status"] == "unhealthy"
    assert ff.loc[3, "gps_health_status"] == "healthy"
    assert ff.loc[3, "consistency_indicator"] == "consistent"


def test_sitl_gps_wrong_synthetic_reproduction_and_real_dataset() -> None:
    """Reproduce exact sitl_gps_wrong transition (pre -> fix=2 -> SYS unhealthy -> EKF reject -> recover)."""
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            # Pre-fault healthy
            _sys(1_000_000_000, health=_SYS_ALL_NOMINAL),
            _est(1_000_000_000, flags=_EST_NOMINAL_ACTIVE),
            _gpos(1_000_000_000),
            _gps(1_020_000_000, fix_type=3, pos_valid=True),
            # Fault injected: fix_type=2 (pos_valid=True per collector), then SYS_STATUS clears GPS, then EKF stops aiding
            _gpos(1_100_000_000),
            _gps(1_110_000_000, fix_type=2, pos_valid=True),
            _sys(1_200_000_000, health=_SYS_GPS_UNHEALTHY),
            _gps(1_210_000_000, fix_type=2, pos_valid=True),
            _est(1_500_000_000, flags=_EST_REJECTED_165),
            _gpos(1_500_000_000),
            _gps(1_510_000_000, fix_type=2, pos_valid=True),
            _gps(1_543_000_000, fix_type=2, pos_valid=True),
            _gps(1_576_000_000, fix_type=2, pos_valid=True),
            # Recovery
            _sys(2_000_000_000, health=_SYS_ALL_NOMINAL),
            _est(2_000_000_000, flags=_EST_NOMINAL_ACTIVE),
            _gpos(2_000_000_000),
            _gps(2_020_000_000, fix_type=3, pos_valid=True),
        ],
    )
    feat = extract_gps_consistency_features(ds)
    ff = feat.features_frame
    assert ff.loc[0, "consistency_indicator"] == "consistent"
    assert list(ff.loc[1:5, "consistency_indicator"]) == ["insufficient_gps_fix"] * 5
    assert ff.loc[6, "consistency_indicator"] == "consistent"

    anom = detect_navigation_anomalies(feat)
    rules = {e.rule_id: e for e in anom.events}
    assert set(rules.keys()) == {
        "NAV_GPS_INSUFFICIENT_FIX",
        "NAV_GPS_SENSOR_UNHEALTHY",
        "NAV_GNSS_FUSION_UNAVAILABLE",
    }
    assert rules["NAV_GPS_INSUFFICIENT_FIX"].sample_count == 5
    assert rules["NAV_GPS_SENSOR_UNHEALTHY"].sample_count == 4
    assert rules["NAV_GNSS_FUSION_UNAVAILABLE"].sample_count == 3
    _assert_no_spoofing_labels(anom)

    # Verify against real Stage B sitl_gps_wrong.csv if present on disk (read-only)
    real_wrong = Path(__file__).resolve().parent.parent / "data" / "experiments" / "m3_7b" / "sitl_gps_wrong.csv"
    if real_wrong.exists():
        real_ds = load_telemetry_csv(real_wrong)
        real_feat = extract_gps_consistency_features(real_ds)
        counts = real_feat.summary["consistency_indicator_counts"]
        assert counts["insufficient_gps_fix"] == 541
        assert counts.get("consistent", 0) < 831  # only truly healthy+active post/pre rows
        real_anom = analyze_navigation_anomalies(real_ds)
        assert real_anom.summary["counts_by_rule_id"]["NAV_GPS_INSUFFICIENT_FIX"] >= 1
        assert real_anom.summary["counts_by_rule_id"]["NAV_GPS_SENSOR_UNHEALTHY"] >= 1
        assert real_anom.summary["counts_by_rule_id"]["NAV_GNSS_FUSION_UNAVAILABLE"] >= 1
        _assert_no_spoofing_labels(real_anom)
