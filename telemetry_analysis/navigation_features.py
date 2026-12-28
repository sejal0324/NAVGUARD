"""GPS vs fused global position consistency features built on M3.3.2 alignment."""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from telemetry_analysis.alignment import (
    AlignmentConfig,
    AlignmentResult,
    align_reference_stream,
    get_first_target_host_ns_by_stream,
)
from telemetry_analysis.applicability import get_schema_applicability
from telemetry_analysis.loader import TelemetryDataset

EARTH_MEAN_RADIUS_M = 6_371_008.8  # IUGG mean spherical Earth radius (meters)
_SATELLITES_UNKNOWN_SENTINEL = 255
_LEGACY_EPH_UNKNOWN_SENTINEL = 655.35  # Legacy M2 collector divided UINT16_MAX (65535) by 100 without filtering
_SYS_STATUS_GPS_BIT = 32  # MAV_SYS_STATUS_SENSOR_GPS
_EST_FLAG_VEL_HORIZ = 2  # ESTIMATOR_VELOCITY_HORIZ
_EST_FLAG_POS_HORIZ_ABS = 16  # ESTIMATOR_POS_HORIZ_ABS
_EST_FLAG_PRED_POS_HORIZ_ABS = 512  # ESTIMATOR_PRED_POS_HORIZ_ABS
_EST_FLAG_GPS_GLITCH = 1024  # ESTIMATOR_GPS_GLITCH


class NavigationFeatureError(ValueError):
    """Raised when navigation feature configuration or inputs are invalid."""


@dataclass(frozen=True)
class NavigationFeatureConfig:
    """Configuration for GPS_RAW_INT vs GLOBAL_POSITION_INT consistency features.

    Thresholds are explicit configuration parameters, not universal constants.
    Host residual-rate intervals (`min_residual_rate_dt_ns`,
    `max_residual_rate_gap_ns`) are inclusive bounds on host receive-clock
    deltas and guard against both packet-burst compression and multi-second gaps.
    """

    alignment_config: AlignmentConfig = field(default_factory=AlignmentConfig)
    residual_consistency_threshold_m: float = 15.0
    min_usable_gps_fix_type: int = 3
    min_satellites: int = 6
    max_hdop: float = 2.5
    max_h_acc_m: float = 10.0
    min_residual_rate_dt_ns: int = 5_000_000  # 5.0 ms inclusive lower bound
    max_residual_rate_gap_ns: int = 1_500_000_000  # 1.5 s inclusive upper bound
    state_context_max_age_ns: int | None = None
    allow_rate_across_missing_samples: bool = False
    reject_zero_origin_coordinates: bool = False
    require_quality_metric_for_qualification: bool = True

    def __post_init__(self) -> None:
        if (
            not math.isfinite(self.residual_consistency_threshold_m)
            or self.residual_consistency_threshold_m < 0.0
        ):
            raise NavigationFeatureError(
                "residual_consistency_threshold_m must be finite and >= 0."
            )
        if self.min_usable_gps_fix_type < 2:
            raise NavigationFeatureError("min_usable_gps_fix_type must be >= 2.")
        if self.min_satellites < 0:
            raise NavigationFeatureError("min_satellites must be >= 0.")
        if not math.isfinite(self.max_hdop) or self.max_hdop <= 0.0:
            raise NavigationFeatureError("max_hdop must be finite and > 0.")
        if not math.isfinite(self.max_h_acc_m) or self.max_h_acc_m <= 0.0:
            raise NavigationFeatureError("max_h_acc_m must be finite and > 0.")
        if self.min_residual_rate_dt_ns <= 0:
            raise NavigationFeatureError("min_residual_rate_dt_ns must be > 0.")
        if self.max_residual_rate_gap_ns <= 0:
            raise NavigationFeatureError("max_residual_rate_gap_ns must be > 0.")
        if self.min_residual_rate_dt_ns > self.max_residual_rate_gap_ns:
            raise NavigationFeatureError(
                "min_residual_rate_dt_ns must be <= max_residual_rate_gap_ns."
            )
        if self.state_context_max_age_ns is not None and self.state_context_max_age_ns <= 0:
            raise NavigationFeatureError(
                "state_context_max_age_ns must be > 0 when set."
            )


@dataclass(frozen=True)
class NavigationFeatureResult:
    """Read-only navigation consistency feature table, summary metrics, and provenance."""

    features_frame: pd.DataFrame
    alignment_result: AlignmentResult
    schema_version: str
    alignment_clock: str
    is_degraded_clock: bool
    summary: dict[str, Any]
    provenance: dict[str, Any]
    limitations: tuple[str, ...]


def validate_wgs84_coordinates(
    lat_deg: Any,
    lon_deg: Any,
    *,
    reject_zero_origin: bool = False,
) -> tuple[bool, str | None]:
    """Validate latitude/longitude pairs in degrees against finite WGS-84 bounds."""
    if pd.isna(lat_deg) or pd.isna(lon_deg):
        return False, "missing_coordinate"
    if isinstance(lat_deg, (bool, np.bool_)) or isinstance(lon_deg, (bool, np.bool_)):
        return False, "non_numeric_coordinate"
    try:
        lat = float(lat_deg)
        lon = float(lon_deg)
    except (TypeError, ValueError):
        return False, "non_numeric_coordinate"
    if not math.isfinite(lat) or not math.isfinite(lon):
        return False, "non_finite_coordinate"
    if lat < -90.0 or lat > 90.0 or lon < -180.0 or lon > 180.0:
        return False, "out_of_range_wgs84"
    if reject_zero_origin and lat == 0.0 and lon == 0.0:
        return False, "zero_origin_uninitialized"
    return True, None


def haversine_distance_m(
    lat1_deg: float,
    lon1_deg: float,
    lat2_deg: float,
    lon2_deg: float,
) -> float:
    """Return great-circle horizontal distance in meters using the atan2 haversine formula."""
    ok1, reason1 = validate_wgs84_coordinates(lat1_deg, lon1_deg)
    if not ok1:
        raise NavigationFeatureError(f"Invalid first coordinate: {reason1}")
    ok2, reason2 = validate_wgs84_coordinates(lat2_deg, lon2_deg)
    if not ok2:
        raise NavigationFeatureError(f"Invalid second coordinate: {reason2}")

    lat1 = float(lat1_deg)
    lon1 = float(lon1_deg)
    lat2 = float(lat2_deg)
    lon2 = float(lon2_deg)

    if abs(lat1) == 90.0 and lat1 == lat2:
        return 0.0
    if lat1 == lat2 and (
        lon1 == lon2 or (abs(lon1) == 180.0 and abs(lon2) == 180.0)
    ):
        return 0.0

    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lon_deg = lon2 - lon1
    if d_lon_deg > 180.0:
        d_lon_deg -= 360.0
    elif d_lon_deg < -180.0:
        d_lon_deg += 360.0
    d_lambda = math.radians(d_lon_deg)

    sin_half_phi = math.sin(d_phi * 0.5)
    sin_half_lambda = math.sin(d_lambda * 0.5)
    a = (
        sin_half_phi * sin_half_phi
        + math.cos(phi1) * math.cos(phi2) * sin_half_lambda * sin_half_lambda
    )
    clamped_a = min(1.0, max(0.0, a))
    central_angle = 2.0 * math.atan2(
        math.sqrt(clamped_a), math.sqrt(max(0.0, 1.0 - clamped_a))
    )
    return EARTH_MEAN_RADIUS_M * central_angle


def _resolve_coord_columns(schema_version: str) -> tuple[str, str, str, str, str, str | None]:
    if schema_version == "legacy_v1":
        return (
            "ref_latitude_deg",
            "ref_longitude_deg",
            "global_position_int__latitude_deg",
            "global_position_int__longitude_deg",
            "ref_gps_eph_m",
            None,
        )
    return (
        "ref_gps_latitude_deg",
        "ref_gps_longitude_deg",
        "global_position_int__gpos_latitude_deg",
        "global_position_int__gpos_longitude_deg",
        "ref_gps_hdop",
        "ref_gps_h_acc_m",
    )


def _finite_non_negative_float(raw: Any) -> float:
    if pd.isna(raw):
        return float("nan")
    val = float(raw)
    if not math.isfinite(val) or val < 0.0:
        return float("nan")
    return val


def _row_fix_validity(
    af: pd.DataFrame,
    pos: int,
    schema_version: str,
    min_fix_type: int = 3,
) -> tuple[Any, Any, bool]:
    """Return ``(gps_fix_type, raw_gps_position_valid, gps_fix_usable)``."""
    raw_fix = af["ref_gps_fix_type"].iloc[pos] if "ref_gps_fix_type" in af.columns else pd.NA
    fix_val = pd.NA if pd.isna(raw_fix) else int(raw_fix)

    has_valid_col = schema_version == "integrity_v2.1" and "ref_gps_position_valid" in af.columns
    if has_valid_col:
        raw_pos_valid = af["ref_gps_position_valid"].iloc[pos]
        pos_valid_val: Any = pd.NA if pd.isna(raw_pos_valid) else bool(raw_pos_valid)
        fix_usable = (pos_valid_val is True) and (
            pd.isna(fix_val) or int(fix_val) >= min_fix_type
        )
        return fix_val, pos_valid_val, fix_usable

    fix_usable = (not pd.isna(fix_val)) and int(fix_val) >= min_fix_type
    return fix_val, pd.NA, fix_usable


def _evaluate_gps_health_context(
    af: pd.DataFrame,
    pos: int,
    *,
    has_sys_schema: bool,
    first_sys_ts: int | None,
    ts_ns: int,
    cfg: NavigationFeatureConfig,
) -> tuple[bool, str, str, bool, float]:
    """Return ``(health_known, health_status, health_detail, sys_matched, sys_age_ms)``."""
    if not has_sys_schema:
        return False, "unknown", "unavailable_in_schema", False, float("nan")
    if first_sys_ts is None or ts_ns < first_sys_ts:
        return False, "unknown", "unavailable", False, float("nan")

    matched = (
        bool(af["sys_status__matched"].iloc[pos])
        if "sys_status__matched" in af.columns and not pd.isna(af["sys_status__matched"].iloc[pos])
        else False
    )
    raw_age = af["sys_status__age_ns"].iloc[pos] if "sys_status__age_ns" in af.columns else pd.NA
    age_ns = None if pd.isna(raw_age) else int(raw_age)
    exceeds_max = (
        cfg.state_context_max_age_ns is not None
        and age_ns is not None
        and age_ns > cfg.state_context_max_age_ns
    )
    if not matched or exceeds_max:
        return False, "stale", "stale", False, float("nan")

    age_ms = float(age_ns / 1_000_000.0) if age_ns is not None else float("nan")
    raw_health = (
        af["sys_status__sys_sensors_health"].iloc[pos]
        if "sys_status__sys_sensors_health" in af.columns
        else pd.NA
    )
    if pd.isna(raw_health):
        return False, "unknown", "missing_health_field", True, age_ms

    health_ok = (int(raw_health) & _SYS_STATUS_GPS_BIT) != 0
    raw_present = (
        af["sys_status__sys_sensors_present"].iloc[pos]
        if "sys_status__sys_sensors_present" in af.columns
        else pd.NA
    )
    raw_enabled = (
        af["sys_status__sys_sensors_enabled"].iloc[pos]
        if "sys_status__sys_sensors_enabled" in af.columns
        else pd.NA
    )
    present_ok = True if pd.isna(raw_present) else ((int(raw_present) & _SYS_STATUS_GPS_BIT) != 0)
    enabled_ok = True if pd.isna(raw_enabled) else ((int(raw_enabled) & _SYS_STATUS_GPS_BIT) != 0)

    if not health_ok:
        return True, "unhealthy", "health_bit_clear", True, age_ms
    if not present_ok or not enabled_ok:
        return True, "unhealthy", "not_present_or_disabled", True, age_ms
    return True, "healthy", "ok", True, age_ms


def _evaluate_gps_fusion_context(
    af: pd.DataFrame,
    pos: int,
    *,
    has_est_schema: bool,
    first_est_ts: int | None,
    ts_ns: int,
    cfg: NavigationFeatureConfig,
) -> tuple[bool, str, str, bool, float]:
    """Return ``(fusion_known, fusion_status, fusion_detail, est_matched, est_age_ms)``."""
    if not has_est_schema:
        return False, "unknown", "unavailable_in_schema", False, float("nan")
    if first_est_ts is None or ts_ns < first_est_ts:
        return False, "unknown", "unavailable", False, float("nan")

    matched = (
        bool(af["estimator_status__matched"].iloc[pos])
        if "estimator_status__matched" in af.columns
        and not pd.isna(af["estimator_status__matched"].iloc[pos])
        else False
    )
    raw_age = (
        af["estimator_status__age_ns"].iloc[pos]
        if "estimator_status__age_ns" in af.columns
        else pd.NA
    )
    age_ns = None if pd.isna(raw_age) else int(raw_age)
    exceeds_max = (
        cfg.state_context_max_age_ns is not None
        and age_ns is not None
        and age_ns > cfg.state_context_max_age_ns
    )
    if not matched or exceeds_max:
        return False, "stale", "stale", False, float("nan")

    age_ms = float(age_ns / 1_000_000.0) if age_ns is not None else float("nan")
    raw_flags = (
        af["estimator_status__est_flags"].iloc[pos]
        if "estimator_status__est_flags" in af.columns
        else pd.NA
    )
    if pd.isna(raw_flags):
        return False, "unknown", "missing_est_flags", True, age_ms

    flags_i = int(raw_flags)
    if flags_i & _EST_FLAG_GPS_GLITCH:
        return True, "rejected_or_unavailable", "gps_glitch_flagged", True, age_ms
    if (
        (flags_i & _EST_FLAG_POS_HORIZ_ABS) == 0
        or (flags_i & _EST_FLAG_PRED_POS_HORIZ_ABS) == 0
        or (flags_i & _EST_FLAG_VEL_HORIZ) == 0
    ):
        return True, "rejected_or_unavailable", "horiz_pos_vel_aiding_inactive", True, age_ms
    return True, "active", "gnss_aiding_active", True, age_ms


def _evaluate_gps_quality(
    *,
    fix_valid: bool,
    satellites: Any,
    hdop: float,
    h_acc_m: float,
    cfg: NavigationFeatureConfig,
) -> tuple[str, bool]:
    """Evaluate GPS signal quality without treating missing accuracy/DOP as adequate."""
    if not fix_valid:
        return "poor", False

    has_sat = not pd.isna(satellites)
    has_hdop = math.isfinite(hdop)
    has_h_acc = math.isfinite(h_acc_m)

    if has_sat and int(satellites) < cfg.min_satellites:
        return "poor", False
    if has_hdop and hdop > cfg.max_hdop:
        return "poor", False
    if has_h_acc and h_acc_m > cfg.max_h_acc_m:
        return "poor", False

    has_horiz_uncertainty = has_hdop or has_h_acc
    if not (has_sat or has_horiz_uncertainty):
        qualified = not cfg.require_quality_metric_for_qualification
        return "unverified", qualified

    if not has_horiz_uncertainty:
        # Only satellite count is populated; both HDOP and h_acc_m are missing.
        qualified = not cfg.require_quality_metric_for_qualification
        return "partial_unverified_accuracy", qualified

    return "adequate", True


def _numeric_summary(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0, "min": None, "median": None, "p95": None, "max": None}
    return {
        "count": len(values),
        "min": float(min(values)),
        "median": float(statistics.median(values)),
        "p95": float(np.percentile(values, 95)),
        "max": float(max(values)),
    }


def extract_gps_consistency_features(
    dataset: TelemetryDataset,
    config: NavigationFeatureConfig | None = None,
) -> NavigationFeatureResult:
    """Extract GPS_RAW_INT vs GLOBAL_POSITION_INT consistency features using M3.3.2 alignment."""
    if not isinstance(dataset, TelemetryDataset):
        raise TypeError(f"Expected TelemetryDataset, got {type(dataset).__name__}")

    cfg = config if config is not None else NavigationFeatureConfig()
    applicability = get_schema_applicability(dataset.schema_version)
    has_sys_schema = "SYS_STATUS" in applicability
    has_est_schema = "ESTIMATOR_STATUS" in applicability
    targets: list[str] = ["GLOBAL_POSITION_INT"]
    if has_sys_schema:
        targets.append("SYS_STATUS")
    if has_est_schema:
        targets.append("ESTIMATOR_STATUS")

    alignment_result = align_reference_stream(
        dataset,
        reference_message_type="GPS_RAW_INT",
        target_message_types=tuple(targets),
        config=cfg.alignment_config,
    )
    af = alignment_result.aligned_frame
    schema_version = alignment_result.schema_version

    first_sys_map = (
        get_first_target_host_ns_by_stream(
            dataset,
            "SYS_STATUS",
            alignment_result.alignment_clock,
            cfg.alignment_config.session_gap_threshold_ns,
        )
        if has_sys_schema
        else {}
    )
    first_est_map = (
        get_first_target_host_ns_by_stream(
            dataset,
            "ESTIMATOR_STATUS",
            alignment_result.alignment_clock,
            cfg.alignment_config.session_gap_threshold_ns,
        )
        if has_est_schema
        else {}
    )

    gps_lat_col, gps_lon_col, gpos_lat_col, gpos_lon_col, hdop_col, h_acc_col = (
        _resolve_coord_columns(schema_version)
    )

    n = len(af)
    gps_lat_out: list[float] = []
    gps_lon_out: list[float] = []
    gpos_lat_out: list[float] = []
    gpos_lon_out: list[float] = []
    gps_coords_avail_out: list[bool] = []
    gpos_coords_avail_out: list[bool] = []
    coords_valid_out: list[bool] = []
    coord_reason_out: list[Any] = []

    fix_type_out: list[Any] = []
    pos_valid_out: list[Any] = []
    fix_usable_out: list[bool] = []
    sats_out: list[Any] = []
    hdop_out: list[float] = []
    h_acc_out: list[float] = []

    sys_matched_out: list[bool] = []
    sys_age_ms_out: list[float] = []
    health_known_out: list[bool] = []
    health_status_out: list[str] = []
    health_detail_out: list[str] = []

    est_matched_out: list[bool] = []
    est_age_ms_out: list[float] = []
    fusion_known_out: list[bool] = []
    fusion_status_out: list[str] = []
    fusion_detail_out: list[str] = []

    residual_out: list[float] = []
    alt_residual_out: list[float] = [float("nan")] * n

    dt_s_out: list[float] = []
    rate_mps_out: list[float] = []
    rate_status_out: list[str] = []

    quality_status_out: list[str] = []
    quality_qualified_out: list[bool] = []
    consistency_out: list[str] = []

    excluded_sentinel_sats = 0
    excluded_sentinel_legacy_eph = 0
    excluded_invalid_coords = 0
    invalid_fix_in_aligned = 0
    insufficient_fix_in_aligned = 0
    unmatched_gpos_count = 0
    coord_exclusion_breakdown: dict[str, int] = {}
    rate_status_counts: dict[str, int] = {}
    consistency_counts: dict[str, int] = {}
    health_status_counts: dict[str, int] = {}
    fusion_status_counts: dict[str, int] = {}
    valid_residuals: list[float] = []
    valid_rates: list[float] = []

    # Key rate history strictly by (src_system, src_component, alignment_session_id)
    # so missing/gap state never leaks across MAVLink sources or host sessions.
    stream_prev_row: dict[tuple[int | None, int | None, int], tuple[int, float | None]] = {}
    stream_last_valid: dict[tuple[int | None, int | None, int], tuple[int, float]] = {}

    for pos in range(n):
        sess_id = int(af["alignment_session_id"].iloc[pos])
        ts_ns = int(af["alignment_clock_ns"].iloc[pos])
        raw_sys = af["ref_src_system"].iloc[pos]
        raw_comp = af["ref_src_component"].iloc[pos]
        sys_id = None if pd.isna(raw_sys) else int(raw_sys)
        comp_id = None if pd.isna(raw_comp) else int(raw_comp)
        stream_key = (sys_id, comp_id, sess_id)

        gpos_matched = bool(af["global_position_int__matched"].iloc[pos])
        if not gpos_matched:
            unmatched_gpos_count += 1

        fix_val, pos_valid_val, fix_usable = _row_fix_validity(
            af, pos, schema_version, min_fix_type=cfg.min_usable_gps_fix_type
        )
        if not fix_usable:
            invalid_fix_in_aligned += 1
            if not pd.isna(fix_val) and 2 <= int(fix_val) < cfg.min_usable_gps_fix_type:
                insufficient_fix_in_aligned += 1
        fix_type_out.append(fix_val)
        pos_valid_out.append(pos_valid_val)
        fix_usable_out.append(fix_usable)

        h_known, h_status, h_detail, s_matched, s_age_ms = _evaluate_gps_health_context(
            af,
            pos,
            has_sys_schema=has_sys_schema,
            first_sys_ts=first_sys_map.get(stream_key),
            ts_ns=ts_ns,
            cfg=cfg,
        )
        sys_matched_out.append(s_matched)
        sys_age_ms_out.append(s_age_ms)
        health_known_out.append(h_known)
        health_status_out.append(h_status)
        health_detail_out.append(h_detail)
        health_status_counts[h_status] = health_status_counts.get(h_status, 0) + 1

        f_known, f_status, f_detail, e_matched, e_age_ms = _evaluate_gps_fusion_context(
            af,
            pos,
            has_est_schema=has_est_schema,
            first_est_ts=first_est_map.get(stream_key),
            ts_ns=ts_ns,
            cfg=cfg,
        )
        est_matched_out.append(e_matched)
        est_age_ms_out.append(e_age_ms)
        fusion_known_out.append(f_known)
        fusion_status_out.append(f_status)
        fusion_detail_out.append(f_detail)
        fusion_status_counts[f_status] = fusion_status_counts.get(f_status, 0) + 1

        raw_sat = (
            af["ref_satellites_visible"].iloc[pos]
            if "ref_satellites_visible" in af.columns
            else pd.NA
        )
        if pd.isna(raw_sat):
            sat_val: Any = pd.NA
        else:
            sat_int = int(raw_sat)
            if sat_int == _SATELLITES_UNKNOWN_SENTINEL:
                sat_val = pd.NA
                excluded_sentinel_sats += 1
            else:
                sat_val = sat_int
        sats_out.append(sat_val)

        hdop_val = (
            _finite_non_negative_float(af[hdop_col].iloc[pos])
            if hdop_col in af.columns
            else float("nan")
        )
        if (
            schema_version == "legacy_v1"
            and math.isfinite(hdop_val)
            and math.isclose(hdop_val, _LEGACY_EPH_UNKNOWN_SENTINEL, rel_tol=0.0, abs_tol=1e-9)
        ):
            hdop_val = float("nan")
            excluded_sentinel_legacy_eph += 1
        h_acc_val = (
            _finite_non_negative_float(af[h_acc_col].iloc[pos])
            if (h_acc_col is not None and h_acc_col in af.columns)
            else float("nan")
        )
        hdop_out.append(hdop_val)
        h_acc_out.append(h_acc_val)

        raw_gps_lat = af[gps_lat_col].iloc[pos] if gps_lat_col in af.columns else np.nan
        raw_gps_lon = af[gps_lon_col].iloc[pos] if gps_lon_col in af.columns else np.nan
        raw_gpos_lat = af[gpos_lat_col].iloc[pos] if gpos_lat_col in af.columns else np.nan
        raw_gpos_lon = af[gpos_lon_col].iloc[pos] if gpos_lon_col in af.columns else np.nan

        gps_lat_out.append(float("nan") if pd.isna(raw_gps_lat) else float(raw_gps_lat))
        gps_lon_out.append(float("nan") if pd.isna(raw_gps_lon) else float(raw_gps_lon))
        gpos_lat_out.append(float("nan") if pd.isna(raw_gpos_lat) else float(raw_gpos_lat))
        gpos_lon_out.append(float("nan") if pd.isna(raw_gpos_lon) else float(raw_gpos_lon))

        gps_ok, gps_reason = validate_wgs84_coordinates(
            raw_gps_lat,
            raw_gps_lon,
            reject_zero_origin=cfg.reject_zero_origin_coordinates,
        )
        gpos_ok, gpos_reason = validate_wgs84_coordinates(
            raw_gpos_lat,
            raw_gpos_lon,
            reject_zero_origin=cfg.reject_zero_origin_coordinates,
        )
        gps_coords_avail_out.append(gps_ok)
        gpos_coords_avail_out.append(bool(gpos_matched and gpos_ok))

        if not gpos_matched:
            coords_ok = False
            coord_reason: Any = "unmatched_gpos"
        elif not gps_ok:
            coords_ok = False
            coord_reason = f"gps:{gps_reason}"
        elif not gpos_ok:
            coords_ok = False
            coord_reason = f"gpos:{gpos_reason}"
        else:
            coords_ok = True
            coord_reason = pd.NA

        coords_valid_out.append(coords_ok)
        coord_reason_out.append(coord_reason)

        if fix_usable and gpos_matched and not coords_ok:
            excluded_invalid_coords += 1
            key_reason = str(coord_reason)
            coord_exclusion_breakdown[key_reason] = (
                coord_exclusion_breakdown.get(key_reason, 0) + 1
            )

        if fix_usable and gpos_matched and coords_ok:
            residual_m = haversine_distance_m(
                float(raw_gps_lat),
                float(raw_gps_lon),
                float(raw_gpos_lat),
                float(raw_gpos_lon),
            )
            residual_for_rate: float | None = residual_m
            valid_residuals.append(residual_m)
        else:
            residual_m = float("nan")
            residual_for_rate = None
        residual_out.append(residual_m)

        # Residual rate over host clock time within the same (source, session).
        prev_entry = stream_prev_row.get(stream_key)
        last_valid_entry = stream_last_valid.get(stream_key)

        if prev_entry is None:
            dt_s = float("nan")
            rate_mps = float("nan")
            rate_status = "stream_start"
        else:
            prev_ts_ns, prev_res = prev_entry
            row_dt_ns = ts_ns - prev_ts_ns
            dt_s = row_dt_ns / 1_000_000_000.0

            if residual_for_rate is None:
                rate_mps = float("nan")
                rate_status = "missing_current_residual"
            elif prev_res is None and not cfg.allow_rate_across_missing_samples:
                rate_mps = float("nan")
                rate_status = "missing_previous_sample"
            else:
                ref_entry = (
                    (prev_ts_ns, prev_res)
                    if prev_res is not None
                    else last_valid_entry
                )
                if ref_entry is None:
                    rate_mps = float("nan")
                    rate_status = "missing_previous_sample"
                else:
                    ref_ts_ns, ref_res = ref_entry
                    span_ns = ts_ns - ref_ts_ns
                    dt_s = span_ns / 1_000_000_000.0
                    if span_ns == 0:
                        rate_mps = float("nan")
                        rate_status = "duplicate_timestamp"
                    elif span_ns < 0:
                        rate_mps = float("nan")
                        rate_status = "non_positive_dt"
                    elif span_ns < cfg.min_residual_rate_dt_ns:
                        rate_mps = float("nan")
                        rate_status = "interval_below_min_dt"
                    elif span_ns > cfg.max_residual_rate_gap_ns:
                        rate_mps = float("nan")
                        rate_status = "timing_gap_exceeded"
                    else:
                        rate_mps = (residual_for_rate - ref_res) / dt_s
                        rate_status = "ok"
                        valid_rates.append(rate_mps)

        dt_s_out.append(dt_s)
        rate_mps_out.append(rate_mps)
        rate_status_out.append(rate_status)
        rate_status_counts[rate_status] = rate_status_counts.get(rate_status, 0) + 1

        stream_prev_row[stream_key] = (ts_ns, residual_for_rate)
        if residual_for_rate is not None:
            stream_last_valid[stream_key] = (ts_ns, residual_for_rate)

        # Quality-qualified position consistency indicator separated by fix, health, and fusion state.
        q_status, q_qualified = _evaluate_gps_quality(
            fix_valid=fix_usable,
            satellites=sat_val,
            hdop=hdop_val,
            h_acc_m=h_acc_val,
            cfg=cfg,
        )
        quality_status_out.append(q_status)
        quality_qualified_out.append(q_qualified)

        is_insufficient_fix = (
            not fix_usable
            and not pd.isna(fix_val)
            and 2 <= int(fix_val) < cfg.min_usable_gps_fix_type
        )
        if is_insufficient_fix:
            indicator = "insufficient_gps_fix"
        elif not fix_usable:
            indicator = "invalid_gps_fix"
        elif not gpos_matched:
            indicator = "unmatched_fused_position"
        elif not coords_ok:
            indicator = "invalid_coordinates"
        else:
            within_thresh = residual_m <= cfg.residual_consistency_threshold_m
            if h_status == "unhealthy":
                indicator = (
                    "gps_health_degraded"
                    if within_thresh
                    else "divergent_gps_health_degraded"
                )
            elif f_status == "rejected_or_unavailable":
                indicator = (
                    "gnss_fusion_unavailable"
                    if within_thresh
                    else "divergent_gnss_fusion_unavailable"
                )
            elif q_status == "poor":
                indicator = (
                    "consistent_low_gps_quality"
                    if within_thresh
                    else "divergent_low_gps_quality"
                )
            elif q_status == "partial_unverified_accuracy":
                indicator = (
                    "consistent_unverified_accuracy"
                    if within_thresh
                    else "divergent_unverified_accuracy"
                )
            elif q_status == "unverified":
                indicator = (
                    "consistent_unverified_quality"
                    if within_thresh
                    else "divergent_unverified_quality"
                )
            elif h_status == "stale" or f_status == "stale":
                indicator = (
                    "consistent_health_or_fusion_stale"
                    if within_thresh
                    else "divergent"
                )
            elif h_status == "unknown" or f_status == "unknown":
                indicator = (
                    "consistent_health_unknown"
                    if within_thresh
                    else "divergent"
                )
            else:
                indicator = "consistent" if within_thresh else "divergent"

        consistency_out.append(indicator)
        consistency_counts[indicator] = consistency_counts.get(indicator, 0) + 1

    features_frame = pd.DataFrame(
        {
            "alignment_session_id": af["alignment_session_id"],
            "alignment_clock_ns": af["alignment_clock_ns"],
            "ref_row_index": af["ref_row_index"],
            "src_system": af["ref_src_system"],
            "src_component": af["ref_src_component"],
            "gpos_matched": af["global_position_int__matched"],
            "gpos_row_index": af["global_position_int__row_index"],
            "gpos_age_ns": af["global_position_int__age_ns"],
            "gpos_age_ms": af["global_position_int__age_ms"],
            "sys_status_matched": pd.Series(sys_matched_out, dtype="boolean"),
            "sys_status_age_ms": pd.Series(sys_age_ms_out, dtype="float64"),
            "estimator_status_matched": pd.Series(est_matched_out, dtype="boolean"),
            "estimator_status_age_ms": pd.Series(est_age_ms_out, dtype="float64"),
            "gps_latitude_deg": pd.Series(gps_lat_out, dtype="float64"),
            "gps_longitude_deg": pd.Series(gps_lon_out, dtype="float64"),
            "gpos_latitude_deg": pd.Series(gpos_lat_out, dtype="float64"),
            "gpos_longitude_deg": pd.Series(gpos_lon_out, dtype="float64"),
            "gps_coordinates_available": pd.Series(gps_coords_avail_out, dtype="boolean"),
            "gpos_coordinates_available": pd.Series(gpos_coords_avail_out, dtype="boolean"),
            "coordinates_valid": pd.Series(coords_valid_out, dtype="boolean"),
            "coordinate_exclusion_reason": pd.Series(coord_reason_out, dtype="string"),
            "gps_fix_type": pd.Series(fix_type_out, dtype="UInt8"),
            "gps_position_valid": pd.Series(pos_valid_out, dtype="boolean"),
            "gps_fix_usable": pd.Series(fix_usable_out, dtype="boolean"),
            "gps_fix_valid": pd.Series(fix_usable_out, dtype="boolean"),
            "gps_health_known": pd.Series(health_known_out, dtype="boolean"),
            "gps_health_status": pd.Series(health_status_out, dtype="string"),
            "gps_health_detail": pd.Series(health_detail_out, dtype="string"),
            "gps_fusion_known": pd.Series(fusion_known_out, dtype="boolean"),
            "gps_fusion_status": pd.Series(fusion_status_out, dtype="string"),
            "gps_fusion_detail": pd.Series(fusion_detail_out, dtype="string"),
            "satellites_visible": pd.Series(sats_out, dtype="UInt8"),
            "gps_hdop": pd.Series(hdop_out, dtype="float64"),
            "gps_h_acc_m": pd.Series(h_acc_out, dtype="float64"),
            "horizontal_residual_m": pd.Series(residual_out, dtype="float64"),
            "altitude_residual_m": pd.Series(alt_residual_out, dtype="float64"),
            "residual_dt_s": pd.Series(dt_s_out, dtype="float64"),
            "host_residual_rate_mps": pd.Series(rate_mps_out, dtype="float64"),
            "residual_rate_mps": pd.Series(rate_mps_out, dtype="float64"),
            "residual_rate_status": pd.Series(rate_status_out, dtype="string"),
            "gps_quality_status": pd.Series(quality_status_out, dtype="string"),
            "gps_quality_qualified": pd.Series(quality_qualified_out, dtype="boolean"),
            "consistency_indicator": pd.Series(consistency_out, dtype="string"),
        }
    )

    limitations: list[str] = list(alignment_result.limitations)
    limitations.append(
        "Horizontal residuals use spherical haversine distance (R=6,371,008.8 m) rather than WGS-84 ellipsoidal geodesic (~<=0.3% flattening difference)."
    )
    limitations.append(
        "Altitude comparison is omitted (altitude_residual_m=NaN): GPS_RAW_INT and GLOBAL_POSITION_INT lack verified compatible altitude reference metadata across MSL/ellipsoid/barometric frames."
    )
    limitations.append(
        "host_residual_rate_mps (aliased as residual_rate_mps for compatibility) uses host receive-time intervals (received_mono_ns, or degraded received_at_utc); it is affected by UDP batching, scheduling jitter, and backward-asof GLOBAL_POSITION_INT matching lag (gpos_age_ms), and does not measure true onboard navigation-error dynamics."
    )
    limitations.append(
        "gps_fusion_status reflects coupled PX4 EKF2 estimator state rather than an independent sensor ground truth; missing SYS_STATUS or ESTIMATOR_STATUS is reported as unknown, never as unhealthy."
    )
    if schema_version == "legacy_v1":
        limitations.append(
            "legacy_v1 lacks gps_h_acc_m (always NaN); legacy_v1.gps_eph_m is mapped to unitless gps_hdop."
        )
    if excluded_sentinel_sats > 0:
        limitations.append(
            f"Converted {excluded_sentinel_sats} MAVLink sentinel satellites_visible==255 entries to <NA>."
        )
    if excluded_sentinel_legacy_eph > 0:
        limitations.append(
            f"Converted {excluded_sentinel_legacy_eph} legacy_v1 sentinel gps_eph_m==655.35 (UINT16_MAX/100) entries to NaN."
        )
    if excluded_invalid_coords > 0:
        limitations.append(
            f"Excluded {excluded_invalid_coords} matched GPS/GPOS coordinate pairs failing WGS-84 bounds or finiteness checks."
        )
    limitations.append(
        "These features quantify navigation consistency and data-quality evidence only; they do not classify or prove real-world RF GPS spoofing."
    )

    abs_rates = [abs(r) for r in valid_rates]
    rate_stats = _numeric_summary(valid_rates)
    abs_rate_stats = _numeric_summary(abs_rates)
    summary: dict[str, Any] = {
        "gps_rows_total_in_dataset": int(alignment_result.diagnostics["reference_rows_total"]),
        "aligned_gps_rows": n,
        "excluded_invalid_gps_rows_by_alignment": int(
            alignment_result.diagnostics["excluded_invalid_gps_rows"]
        ),
        "invalid_gps_fix_rows_in_aligned": invalid_fix_in_aligned,
        "insufficient_gps_fix_rows_in_aligned": insufficient_fix_in_aligned,
        "gps_fix_usable_rows": int(n - invalid_fix_in_aligned),
        "gps_coordinates_available_rows": int(sum(1 for x in gps_coords_avail_out if x)),
        "gps_health_status_counts": dict(sorted(health_status_counts.items())),
        "gps_fusion_status_counts": dict(sorted(fusion_status_counts.items())),
        "unmatched_gpos_rows": unmatched_gpos_count,
        "excluded_invalid_coordinate_pairs": excluded_invalid_coords,
        "coordinate_exclusion_breakdown": dict(sorted(coord_exclusion_breakdown.items())),
        "excluded_sentinel_satellites_255": excluded_sentinel_sats,
        "excluded_sentinel_legacy_eph": excluded_sentinel_legacy_eph,
        "valid_horizontal_residual_count": len(valid_residuals),
        "horizontal_residual_m_stats": _numeric_summary(valid_residuals),
        "valid_residual_rate_count": len(valid_rates),
        "host_residual_rate_mps_stats": rate_stats,
        "residual_rate_mps_stats": rate_stats,
        "abs_residual_rate_mps_stats": abs_rate_stats,
        "residual_rate_clock_basis": alignment_result.alignment_clock,
        "residual_rate_status_counts": dict(sorted(rate_status_counts.items())),
        "consistency_indicator_counts": dict(sorted(consistency_counts.items())),
        "session_count": alignment_result.session_count,
        "source_groups": [list(src) for src in alignment_result.source_groups],
    }

    provenance: dict[str, Any] = {
        "schema_version": schema_version,
        "alignment_clock": alignment_result.alignment_clock,
        "is_degraded_clock": alignment_result.is_degraded_clock,
        "reference_message_type": "GPS_RAW_INT",
        "target_message_types": targets,
        "geodetic_model": "spherical_haversine_atan2",
        "earth_radius_m": EARTH_MEAN_RADIUS_M,
        "altitude_comparison_performed": False,
        "altitude_skip_reason": (
            "Altitude reference compatibility between GPS_RAW_INT and GLOBAL_POSITION_INT is unverified."
        ),
        "host_residual_rate_semantics": (
            "Signed first difference over host receive-clock intervals (affected by UDP batching, OS scheduling jitter, and gpos_age_ms matching lag; not onboard navigation-error dynamics)."
        ),
        "hdop_source_column": hdop_col,
        "h_acc_source_column": h_acc_col,
        "thresholds": {
            "residual_consistency_threshold_m": cfg.residual_consistency_threshold_m,
            "min_usable_gps_fix_type": cfg.min_usable_gps_fix_type,
            "min_satellites": cfg.min_satellites,
            "max_hdop": cfg.max_hdop,
            "max_h_acc_m": cfg.max_h_acc_m,
            "min_residual_rate_dt_ns": cfg.min_residual_rate_dt_ns,
            "max_residual_rate_gap_ns": cfg.max_residual_rate_gap_ns,
            "alignment_default_tolerance_ns": cfg.alignment_config.default_tolerance_ns,
            "alignment_state_context_tolerance_ns": cfg.alignment_config.state_context_tolerance_ns,
            "state_context_max_age_ns": cfg.state_context_max_age_ns,
            "alignment_session_gap_threshold_ns": cfg.alignment_config.session_gap_threshold_ns,
            "require_valid_gps_fix": cfg.alignment_config.require_valid_gps_fix,
            "allow_rate_across_missing_samples": cfg.allow_rate_across_missing_samples,
            "reject_zero_origin_coordinates": cfg.reject_zero_origin_coordinates,
            "require_quality_metric_for_qualification": cfg.require_quality_metric_for_qualification,
        },
        "feature_units": {
            "alignment_clock_ns": "nanoseconds",
            "gpos_age_ns": "nanoseconds",
            "gpos_age_ms": "milliseconds",
            "gps_latitude_deg": "degrees",
            "gps_longitude_deg": "degrees",
            "gpos_latitude_deg": "degrees",
            "gpos_longitude_deg": "degrees",
            "satellites_visible": "count",
            "gps_hdop": "unitless",
            "gps_h_acc_m": "meters",
            "horizontal_residual_m": "meters",
            "altitude_residual_m": "meters (uncomputed/NaN)",
            "residual_dt_s": "seconds (host receive interval)",
            "host_residual_rate_mps": "meters_per_second (host receive-time rate)",
            "residual_rate_mps": "meters_per_second (compatibility alias for host_residual_rate_mps)",
        },
    }

    return NavigationFeatureResult(
        features_frame=features_frame,
        alignment_result=alignment_result,
        schema_version=schema_version,
        alignment_clock=alignment_result.alignment_clock,
        is_degraded_clock=alignment_result.is_degraded_clock,
        summary=summary,
        provenance=provenance,
        limitations=tuple(limitations),
    )
