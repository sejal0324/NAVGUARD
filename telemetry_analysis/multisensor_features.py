"""Multi-sensor navigation consistency features (M3.6) built on M3.3.1/M3.3.2 alignment."""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Literal, Mapping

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
from telemetry_analysis.navigation_features import (
    _SATELLITES_UNKNOWN_SENTINEL,
    _LEGACY_EPH_UNKNOWN_SENTINEL,
    _evaluate_gps_quality,
    _finite_non_negative_float,
    _row_fix_validity,
    NavigationFeatureConfig,
)

FeatureStatus = Literal["VALID", "UNAVAILABLE", "STALE", "INVALID", "NOT_APPLICABLE"]

FEATURE_STATUS_VALID: FeatureStatus = "VALID"
FEATURE_STATUS_UNAVAILABLE: FeatureStatus = "UNAVAILABLE"
FEATURE_STATUS_STALE: FeatureStatus = "STALE"
FEATURE_STATUS_INVALID: FeatureStatus = "INVALID"
FEATURE_STATUS_NOT_APPLICABLE: FeatureStatus = "NOT_APPLICABLE"

GRAVITY_STANDARD_MPS2 = 9.80665

# HIGHRES_IMU.imu_fields_updated hardware update bitmasks (MAVLink/PX4).
IMU_ACCEL_GYRO_MASK = 0x003F  # bits 0..5: xacc, yacc, zacc, xgyro, ygyro, zgyro
IMU_MAG_MASK = 0x01C0  # bits 6..8: xmag, ymag, zmag
IMU_BARO_ALT_MASK = 0x0A00  # bits 9 (abs_pressure) and 11 (pressure_alt)

HEARTBEAT_ARMED_FLAG = 128  # MAV_MODE_FLAG_SAFETY_ARMED

# Verified MAVLink ESTIMATOR_STATUS_FLAGS bit positions (common dialect).
ESTIMATOR_FLAG_BITS: Mapping[str, int] = {
    "ESTIMATOR_ATTITUDE": 1 << 0,
    "ESTIMATOR_VELOCITY_HORIZ": 1 << 1,
    "ESTIMATOR_VELOCITY_VERT": 1 << 2,
    "ESTIMATOR_POS_HORIZ_REL": 1 << 3,
    "ESTIMATOR_POS_HORIZ_ABS": 1 << 4,
    "ESTIMATOR_POS_VERT_ABS": 1 << 5,
    "ESTIMATOR_POS_VERT_AGL": 1 << 6,
    "ESTIMATOR_CONST_POS_MODE": 1 << 7,
    "ESTIMATOR_PRED_POS_HORIZ_REL": 1 << 8,
    "ESTIMATOR_PRED_POS_HORIZ_ABS": 1 << 9,
    "ESTIMATOR_GPS_GLITCH": 1 << 10,
    "ESTIMATOR_ACCEL_ERROR": 1 << 11,
}


class MultiSensorFeatureError(ValueError):
    """Raised when multi-sensor feature configuration or inputs are invalid."""


@dataclass(frozen=True)
class MultiSensorFeatureConfig:
    """Configuration for read-only M3.6 multi-sensor consistency feature extraction.

    All thresholds are configurable rather than final baseline-calibrated cutoffs.
    Cross-stream pairing uses host receive timestamps via ``AlignmentConfig`` and
    respects ``imu_fields_updated`` bitmasks without zero-imputing stale or
    unpopulated fields.
    """

    alignment_config: AlignmentConfig = field(default_factory=AlignmentConfig)
    min_moving_speed_mps: float = 1.0
    min_satellites: int = 6
    max_hdop: float = 2.5
    max_h_acc_m: float = 10.0
    require_quality_metric_for_qualification: bool = True
    min_baro_delta_dt_ns: int = 5_000_000
    max_baro_delta_gap_ns: int = 5_000_000_000
    max_estimator_age_ns: int | None = None
    enable_mag_heading_comparison: bool = False
    min_mag_horiz_gauss: float = 1e-4

    def __post_init__(self) -> None:
        if not math.isfinite(self.min_moving_speed_mps) or self.min_moving_speed_mps <= 0.0:
            raise MultiSensorFeatureError("min_moving_speed_mps must be finite and > 0.")
        if self.min_satellites < 0:
            raise MultiSensorFeatureError("min_satellites must be >= 0.")
        if not math.isfinite(self.max_hdop) or self.max_hdop <= 0.0:
            raise MultiSensorFeatureError("max_hdop must be finite and > 0.")
        if not math.isfinite(self.max_h_acc_m) or self.max_h_acc_m <= 0.0:
            raise MultiSensorFeatureError("max_h_acc_m must be finite and > 0.")
        if self.min_baro_delta_dt_ns <= 0:
            raise MultiSensorFeatureError("min_baro_delta_dt_ns must be > 0.")
        if self.max_baro_delta_gap_ns < self.min_baro_delta_dt_ns:
            raise MultiSensorFeatureError(
                "max_baro_delta_gap_ns must be >= min_baro_delta_dt_ns."
            )
        if self.max_estimator_age_ns is not None and self.max_estimator_age_ns <= 0:
            raise MultiSensorFeatureError("max_estimator_age_ns must be > 0 when set.")
        if not math.isfinite(self.min_mag_horiz_gauss) or self.min_mag_horiz_gauss <= 0.0:
            raise MultiSensorFeatureError("min_mag_horiz_gauss must be finite and > 0.")


@dataclass(frozen=True)
class MultiSensorFeatureResult:
    """Read-only M3.6 multi-sensor feature tables, provenance, and summary metrics."""

    imu_features_frame: pd.DataFrame
    nav_features_frame: pd.DataFrame
    imu_alignment_result: AlignmentResult
    nav_alignment_result: AlignmentResult
    schema_version: str
    alignment_clock: str
    is_degraded_clock: bool
    summary: dict[str, Any]
    provenance: dict[str, Any]
    limitations: tuple[str, ...]


def body_to_ned_down_component(
    accel_x: float,
    accel_y: float,
    accel_z: float,
    roll_rad: float,
    pitch_rad: float,
) -> float:
    """Project FRD body-frame specific force onto the NED Down axis.

    Under aerospace ZYX Euler angles (roll phi, pitch theta), the third row of
    R_body_to_ned is ``[-sin(theta), cos(theta)*sin(phi), cos(theta)*cos(phi)]``.
    At stationary level hover, PX4 HIGHRES_IMU measures ``accel_z ~ -g``, so
    this projection equals ``-9.80665 m/s^2`` before adding gravity ``+g``.
    """
    return (
        -math.sin(pitch_rad) * accel_x
        + math.cos(pitch_rad) * math.sin(roll_rad) * accel_y
        + math.cos(pitch_rad) * math.cos(roll_rad) * accel_z
    )


def tilt_compensated_mag_heading_rad(
    mag_x: float,
    mag_y: float,
    mag_z: float,
    roll_rad: float,
    pitch_rad: float,
    *,
    min_horiz_gauss: float = 1e-4,
) -> float | None:
    """Compute tilt-compensated magnetic azimuth in radians (-pi, pi] if well-defined."""
    sin_r = math.sin(roll_rad)
    cos_r = math.cos(roll_rad)
    sin_p = math.sin(pitch_rad)
    cos_p = math.cos(pitch_rad)

    mh_x = mag_x * cos_p + mag_y * sin_r * sin_p + mag_z * cos_r * sin_p
    mh_y = mag_y * cos_r - mag_z * sin_r
    if math.hypot(mh_x, mh_y) <= min_horiz_gauss:
        return None
    return math.atan2(-mh_y, mh_x)


def wrap_angle_diff_deg(angle_deg_a: float, angle_deg_b: float) -> float:
    """Return signed wrapped difference ``(angle_deg_a - angle_deg_b)`` in [-180, 180)."""
    return ((angle_deg_a - angle_deg_b + 180.0) % 360.0) - 180.0


def decode_estimator_flags(flags_int: int) -> dict[str, bool]:
    """Decode verified MAVLink ESTIMATOR_STATUS_FLAGS bits into named booleans."""
    return {name: bool(flags_int & bit) for name, bit in ESTIMATOR_FLAG_BITS.items()}


def _is_finite_int(raw: Any) -> int | None:
    if pd.isna(raw) or isinstance(raw, (bool, np.bool_)):
        return None
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return None
    return val


def _is_finite_float(raw: Any) -> float | None:
    if pd.isna(raw) or isinstance(raw, (bool, np.bool_)):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _valid_float_col(frame: pd.DataFrame, col: str) -> np.ndarray:
    if col not in frame.columns:
        return np.full(len(frame), np.nan, dtype="float64")
    arr = pd.to_numeric(frame[col], errors="coerce").to_numpy(dtype="float64")
    return np.where(np.isfinite(arr), arr, np.nan)


def _has_raw_col(frame: pd.DataFrame, col: str) -> np.ndarray:
    if col not in frame.columns:
        return np.zeros(len(frame), dtype=bool)
    return ~frame[col].isna().to_numpy(dtype=bool)


def _status_counts(statuses: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for st in statuses:
        counts[st] = counts.get(st, 0) + 1
    return dict(sorted(counts.items()))


def _numeric_summary_from_series(series: pd.Series) -> dict[str, Any]:
    arr = pd.to_numeric(series, errors="coerce").to_numpy(dtype="float64")
    finite = arr[np.isfinite(arr)]
    if len(finite) == 0:
        return {
            "count": 0,
            "min": None,
            "median": None,
            "mean": None,
            "p95": None,
            "max": None,
        }
    return {
        "count": int(len(finite)),
        "min": float(np.min(finite)),
        "median": float(statistics.median(finite.tolist())),
        "mean": float(np.mean(finite)),
        "p95": float(np.percentile(finite, 95)),
        "max": float(np.max(finite)),
    }


def _evaluate_imu_rate_features(
    af: pd.DataFrame,
    schema_version: str,
    cfg: MultiSensorFeatureConfig,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    n = len(af)
    has_mask_col = "ref_imu_fields_updated" in af.columns
    has_baro_col = "ref_pressure_alt_m" in af.columns
    mag_cols = (
        ("ref_mag_x_gauss", "ref_mag_y_gauss", "ref_mag_z_gauss")
        if schema_version != "legacy_v1"
        else ("ref_mag_x", "ref_mag_y", "ref_mag_z")
    )

    ax = _valid_float_col(af, "ref_accel_x_mps2")
    ay = _valid_float_col(af, "ref_accel_y_mps2")
    az = _valid_float_col(af, "ref_accel_z_mps2")
    ax_raw = _has_raw_col(af, "ref_accel_x_mps2")
    ay_raw = _has_raw_col(af, "ref_accel_y_mps2")
    az_raw = _has_raw_col(af, "ref_accel_z_mps2")

    gx = _valid_float_col(af, "ref_gyro_x_rad_s")
    gy = _valid_float_col(af, "ref_gyro_y_rad_s")
    gz = _valid_float_col(af, "ref_gyro_z_rad_s")
    gx_raw = _has_raw_col(af, "ref_gyro_x_rad_s")
    gy_raw = _has_raw_col(af, "ref_gyro_y_rad_s")
    gz_raw = _has_raw_col(af, "ref_gyro_z_rad_s")

    mx = _valid_float_col(af, mag_cols[0])
    my = _valid_float_col(af, mag_cols[1])
    mz = _valid_float_col(af, mag_cols[2])
    mx_raw = _has_raw_col(af, mag_cols[0])
    my_raw = _has_raw_col(af, mag_cols[1])
    mz_raw = _has_raw_col(af, mag_cols[2])

    baro_alt = _valid_float_col(af, "ref_pressure_alt_m")
    baro_raw = _has_raw_col(af, "ref_pressure_alt_m")

    att_matched = (
        af["attitude__matched"].fillna(False).to_numpy(dtype=bool)
        if "attitude__matched" in af.columns
        else np.zeros(n, dtype=bool)
    )
    roll = _valid_float_col(af, "attitude__roll_rad")
    pitch = _valid_float_col(af, "attitude__pitch_rad")
    yaw = _valid_float_col(af, "attitude__yaw_rad")
    rs = _valid_float_col(af, "attitude__roll_speed_rad_s")
    ps = _valid_float_col(af, "attitude__pitch_speed_rad_s")
    ys = _valid_float_col(af, "attitude__yaw_speed_rad_s")
    att_angles_raw = (
        _has_raw_col(af, "attitude__roll_rad")
        & _has_raw_col(af, "attitude__pitch_rad")
        & _has_raw_col(af, "attitude__yaw_rad")
    )
    att_rates_raw = (
        _has_raw_col(af, "attitude__roll_speed_rad_s")
        & _has_raw_col(af, "attitude__pitch_speed_rad_s")
        & _has_raw_col(af, "attitude__yaw_speed_rad_s")
    )

    gpos_matched = (
        af["global_position_int__matched"].fillna(False).to_numpy(dtype=bool)
        if "global_position_int__matched" in af.columns
        else np.zeros(n, dtype=bool)
    )
    gpos_alt_col = (
        "global_position_int__gpos_altitude_m"
        if schema_version != "legacy_v1"
        else "global_position_int__altitude_m"
    )
    gpos_alt = _valid_float_col(af, gpos_alt_col)
    gpos_alt_raw = _has_raw_col(af, gpos_alt_col)

    hb_matched = (
        af["heartbeat__matched"].fillna(False).to_numpy(dtype=bool)
        if "heartbeat__matched" in af.columns
        else np.zeros(n, dtype=bool)
    )
    hb_armed_vals: list[Any] = []
    if "heartbeat__hb_base_mode" in af.columns:
        for i in range(n):
            raw_bm = af["heartbeat__hb_base_mode"].iloc[i]
            if not hb_matched[i] or pd.isna(raw_bm):
                hb_armed_vals.append(pd.NA)
            else:
                hb_armed_vals.append(bool(int(raw_bm) & HEARTBEAT_ARMED_FLAG))
    else:
        hb_armed_vals = [pd.NA] * n

    imu_masks: list[Any] = []
    accel_gyro_fresh_out: list[Any] = []
    mag_fresh_out: list[Any] = []
    baro_fresh_out: list[Any] = []

    accel_norm_out: list[float] = []
    accel_norm_st: list[str] = []
    gyro_norm_out: list[float] = []
    gyro_norm_st: list[str] = []

    sf_down_out: list[float] = []
    sf_vert_res_out: list[float] = []
    sf_vert_res_st: list[str] = []

    att_rate_norm_out: list[float] = []
    att_rate_norm_st: list[str] = []
    gyro_att_vec_diff_out: list[float] = []
    gyro_att_vec_diff_st: list[str] = []
    gyro_att_norm_diff_out: list[float] = []
    gyro_att_norm_diff_st: list[str] = []

    mag_norm_out: list[float] = []
    mag_norm_st: list[str] = []
    mag_head_diff_out: list[float] = []
    mag_head_diff_st: list[str] = []

    baro_step_diff_out: list[float] = []
    baro_step_diff_st: list[str] = []
    baro_sess_diff_out: list[float] = []
    baro_sess_diff_st: list[str] = []

    # Causal per-(source, session) barometer tracking: (host_ns, time_usec, domain, baro_alt, gpos_alt).
    # Never leaks future data and resets cleanly on session breaks or distinct MAVLink sources.
    baro_prev: dict[
        tuple[int | None, int | None, int], tuple[int, int | None, str | None, float, float]
    ] = {}
    baro_anchor: dict[tuple[int | None, int | None, int], tuple[float, float]] = {}

    for pos in range(n):
        sess_id = int(af["alignment_session_id"].iloc[pos])
        ts_ns = int(af["alignment_clock_ns"].iloc[pos])
        raw_sys = af["ref_src_system"].iloc[pos]
        raw_comp = af["ref_src_component"].iloc[pos]
        stream_key = (
            None if pd.isna(raw_sys) else int(raw_sys),
            None if pd.isna(raw_comp) else int(raw_comp),
            sess_id,
        )

        # Update mask provenance
        if has_mask_col:
            raw_m = af["ref_imu_fields_updated"].iloc[pos]
            if pd.isna(raw_m):
                mask_int = None
                ag_fresh: Any = pd.NA
                m_fresh: Any = pd.NA
                b_fresh: Any = pd.NA
            else:
                mask_int = int(raw_m)
                ag_fresh = bool((mask_int & IMU_ACCEL_GYRO_MASK) == IMU_ACCEL_GYRO_MASK)
                m_fresh = bool((mask_int & IMU_MAG_MASK) != 0)
                b_fresh = bool((mask_int & IMU_BARO_ALT_MASK) != 0)
        else:
            mask_int = None
            ag_fresh = pd.NA
            m_fresh = pd.NA
            b_fresh = pd.NA

        imu_masks.append(pd.NA if mask_int is None else mask_int)
        accel_gyro_fresh_out.append(ag_fresh)
        mag_fresh_out.append(m_fresh)
        baro_fresh_out.append(b_fresh)

        # 1. Accel magnitude (Group A)
        if not (ax_raw[pos] and ay_raw[pos] and az_raw[pos]):
            a_val = float("nan")
            a_st = FEATURE_STATUS_UNAVAILABLE
        elif not (math.isfinite(ax[pos]) and math.isfinite(ay[pos]) and math.isfinite(az[pos])):
            a_val = float("nan")
            a_st = FEATURE_STATUS_INVALID
        elif has_mask_col and ag_fresh is False:
            a_val = float("nan")
            a_st = FEATURE_STATUS_STALE
        else:
            a_val = math.sqrt(ax[pos] ** 2 + ay[pos] ** 2 + az[pos] ** 2)
            a_st = FEATURE_STATUS_VALID
        accel_norm_out.append(a_val)
        accel_norm_st.append(a_st)

        # 2. Gyro magnitude (Group A)
        if not (gx_raw[pos] and gy_raw[pos] and gz_raw[pos]):
            g_val = float("nan")
            g_st = FEATURE_STATUS_UNAVAILABLE
        elif not (math.isfinite(gx[pos]) and math.isfinite(gy[pos]) and math.isfinite(gz[pos])):
            g_val = float("nan")
            g_st = FEATURE_STATUS_INVALID
        elif has_mask_col and ag_fresh is False:
            g_val = float("nan")
            g_st = FEATURE_STATUS_STALE
        else:
            g_val = math.sqrt(gx[pos] ** 2 + gy[pos] ** 2 + gz[pos] ** 2)
            g_st = FEATURE_STATUS_VALID
        gyro_norm_out.append(g_val)
        gyro_norm_st.append(g_st)

        # 3. Earth-vertical specific force residual (Group A)
        if a_st in (FEATURE_STATUS_UNAVAILABLE, FEATURE_STATUS_INVALID, FEATURE_STATUS_STALE):
            sf_down_val = float("nan")
            sf_res_val = float("nan")
            sf_st = a_st
        elif not att_matched[pos]:
            sf_down_val = float("nan")
            sf_res_val = float("nan")
            sf_st = FEATURE_STATUS_STALE
        elif not (_has_raw_col(af, "attitude__roll_rad")[pos] and _has_raw_col(af, "attitude__pitch_rad")[pos]):
            sf_down_val = float("nan")
            sf_res_val = float("nan")
            sf_st = FEATURE_STATUS_UNAVAILABLE
        elif not (math.isfinite(roll[pos]) and math.isfinite(pitch[pos])):
            sf_down_val = float("nan")
            sf_res_val = float("nan")
            sf_st = FEATURE_STATUS_INVALID
        else:
            sf_down_val = body_to_ned_down_component(
                ax[pos], ay[pos], az[pos], roll[pos], pitch[pos]
            )
            sf_res_val = sf_down_val + GRAVITY_STANDARD_MPS2
            sf_st = FEATURE_STATUS_VALID
        sf_down_out.append(sf_down_val)
        sf_vert_res_out.append(sf_res_val)
        sf_vert_res_st.append(sf_st)

        # 4. Attitude rate & gyro consistency (Group B)
        if not att_matched[pos]:
            ar_val = float("nan")
            ar_st = FEATURE_STATUS_STALE
        elif not att_rates_raw[pos]:
            ar_val = float("nan")
            ar_st = FEATURE_STATUS_UNAVAILABLE
        elif not (math.isfinite(rs[pos]) and math.isfinite(ps[pos]) and math.isfinite(ys[pos])):
            ar_val = float("nan")
            ar_st = FEATURE_STATUS_INVALID
        else:
            ar_val = math.sqrt(rs[pos] ** 2 + ps[pos] ** 2 + ys[pos] ** 2)
            ar_st = FEATURE_STATUS_VALID
        att_rate_norm_out.append(ar_val)
        att_rate_norm_st.append(ar_st)

        if g_st != FEATURE_STATUS_VALID:
            vec_diff = float("nan")
            norm_diff = float("nan")
            rate_pair_st = g_st
        elif ar_st != FEATURE_STATUS_VALID:
            vec_diff = float("nan")
            norm_diff = float("nan")
            rate_pair_st = ar_st
        else:
            vec_diff = math.sqrt(
                (gx[pos] - rs[pos]) ** 2
                + (gy[pos] - ps[pos]) ** 2
                + (gz[pos] - ys[pos]) ** 2
            )
            norm_diff = g_val - ar_val
            rate_pair_st = FEATURE_STATUS_VALID
        gyro_att_vec_diff_out.append(vec_diff)
        gyro_att_vec_diff_st.append(rate_pair_st)
        gyro_att_norm_diff_out.append(norm_diff)
        gyro_att_norm_diff_st.append(rate_pair_st)

        # 5. Freshness-gated magnetometer norm & optional heading (Group A / B)
        if not has_mask_col:
            m_norm = float("nan")
            m_st = FEATURE_STATUS_UNAVAILABLE
        elif not (mx_raw[pos] and my_raw[pos] and mz_raw[pos]):
            m_norm = float("nan")
            m_st = FEATURE_STATUS_UNAVAILABLE
        elif m_fresh is not True:
            m_norm = float("nan")
            m_st = FEATURE_STATUS_STALE
        elif not (math.isfinite(mx[pos]) and math.isfinite(my[pos]) and math.isfinite(mz[pos])):
            m_norm = float("nan")
            m_st = FEATURE_STATUS_INVALID
        else:
            m_norm = math.sqrt(mx[pos] ** 2 + my[pos] ** 2 + mz[pos] ** 2)
            m_st = FEATURE_STATUS_VALID
        mag_norm_out.append(m_norm)
        mag_norm_st.append(m_st)

        if not cfg.enable_mag_heading_comparison:
            mh_diff = float("nan")
            mh_st = FEATURE_STATUS_NOT_APPLICABLE
        elif m_st != FEATURE_STATUS_VALID:
            mh_diff = float("nan")
            mh_st = m_st
        elif not att_matched[pos]:
            mh_diff = float("nan")
            mh_st = FEATURE_STATUS_STALE
        elif not att_angles_raw[pos]:
            mh_diff = float("nan")
            mh_st = FEATURE_STATUS_UNAVAILABLE
        elif not (math.isfinite(roll[pos]) and math.isfinite(pitch[pos]) and math.isfinite(yaw[pos])):
            mh_diff = float("nan")
            mh_st = FEATURE_STATUS_INVALID
        else:
            psi_mag = tilt_compensated_mag_heading_rad(
                mx[pos],
                my[pos],
                mz[pos],
                roll[pos],
                pitch[pos],
                min_horiz_gauss=cfg.min_mag_horiz_gauss,
            )
            if psi_mag is None:
                mh_diff = float("nan")
                mh_st = FEATURE_STATUS_INVALID
            else:
                mh_diff = wrap_angle_diff_deg(math.degrees(psi_mag), math.degrees(yaw[pos]))
                mh_st = FEATURE_STATUS_VALID
        mag_head_diff_out.append(mh_diff)
        mag_head_diff_st.append(mh_st)

        # 6. Freshness-gated barometer relative altitude changes vs GPOS (Group A)
        if not (has_mask_col and has_baro_col) or not baro_raw[pos]:
            b_step_val = float("nan")
            b_step_st = FEATURE_STATUS_UNAVAILABLE
            b_sess_val = float("nan")
            b_sess_st = FEATURE_STATUS_UNAVAILABLE
        elif b_fresh is not True:
            b_step_val = float("nan")
            b_step_st = FEATURE_STATUS_STALE
            b_sess_val = float("nan")
            b_sess_st = FEATURE_STATUS_STALE
        elif not math.isfinite(baro_alt[pos]):
            b_step_val = float("nan")
            b_step_st = FEATURE_STATUS_INVALID
            b_sess_val = float("nan")
            b_sess_st = FEATURE_STATUS_INVALID
        elif not gpos_matched[pos]:
            b_step_val = float("nan")
            b_step_st = FEATURE_STATUS_STALE
            b_sess_val = float("nan")
            b_sess_st = FEATURE_STATUS_STALE
        elif not gpos_alt_raw[pos]:
            b_step_val = float("nan")
            b_step_st = FEATURE_STATUS_UNAVAILABLE
            b_sess_val = float("nan")
            b_sess_st = FEATURE_STATUS_UNAVAILABLE
        elif not math.isfinite(gpos_alt[pos]):
            b_step_val = float("nan")
            b_step_st = FEATURE_STATUS_INVALID
            b_sess_val = float("nan")
            b_sess_st = FEATURE_STATUS_INVALID
        else:
            curr_b = baro_alt[pos]
            curr_g = gpos_alt[pos]
            anchor = baro_anchor.get(stream_key)
            if anchor is None:
                baro_anchor[stream_key] = (curr_b, curr_g)
                b_sess_val = 0.0
            else:
                b_sess_val = (curr_b - anchor[0]) - (curr_g - anchor[1])
            b_sess_st = FEATURE_STATUS_VALID

            curr_usec = (
                _is_finite_int(af["ref_time_usec"].iloc[pos])
                if "ref_time_usec" in af.columns
                else None
            )
            curr_dom = (
                None
                if (
                    "ref_time_usec_domain" not in af.columns
                    or pd.isna(af["ref_time_usec_domain"].iloc[pos])
                )
                else str(af["ref_time_usec_domain"].iloc[pos])
            )

            prev = baro_prev.get(stream_key)
            if prev is None:
                baro_prev[stream_key] = (ts_ns, curr_usec, curr_dom, curr_b, curr_g)
                b_step_val = float("nan")
                b_step_st = FEATURE_STATUS_NOT_APPLICABLE
            else:
                prev_ts_ns, prev_usec, prev_dom, prev_b, prev_g = prev
                if curr_usec is None or prev_usec is None or curr_dom is None or prev_dom is None:
                    # Cannot establish onboard barometer interval reliably without inventing timing precision.
                    baro_prev[stream_key] = (ts_ns, curr_usec, curr_dom, curr_b, curr_g)
                    b_step_val = float("nan")
                    b_step_st = FEATURE_STATUS_UNAVAILABLE
                elif curr_dom != prev_dom:
                    baro_prev[stream_key] = (ts_ns, curr_usec, curr_dom, curr_b, curr_g)
                    b_step_val = float("nan")
                    b_step_st = FEATURE_STATUS_NOT_APPLICABLE
                else:
                    dt_usec = curr_usec - prev_usec
                    dt_host_ns = ts_ns - prev_ts_ns
                    if dt_usec == 0:
                        # Duplicate onboard sensor timestamp: keep prior sample untouched.
                        b_step_val = float("nan")
                        b_step_st = FEATURE_STATUS_STALE
                    elif dt_usec < 0:
                        baro_prev[stream_key] = (ts_ns, curr_usec, curr_dom, curr_b, curr_g)
                        b_step_val = float("nan")
                        b_step_st = FEATURE_STATUS_INVALID
                    elif dt_host_ns <= 0 or dt_host_ns < cfg.min_baro_delta_dt_ns:
                        # Host arrival burst / batching prevents clean GPOS step pairing.
                        baro_prev[stream_key] = (ts_ns, curr_usec, curr_dom, curr_b, curr_g)
                        b_step_val = float("nan")
                        b_step_st = FEATURE_STATUS_NOT_APPLICABLE
                    elif (
                        dt_host_ns > cfg.max_baro_delta_gap_ns
                        or (dt_usec * 1_000) > cfg.max_baro_delta_gap_ns
                    ):
                        baro_prev[stream_key] = (ts_ns, curr_usec, curr_dom, curr_b, curr_g)
                        b_step_val = float("nan")
                        b_step_st = FEATURE_STATUS_STALE
                    else:
                        baro_prev[stream_key] = (ts_ns, curr_usec, curr_dom, curr_b, curr_g)
                        b_step_val = (curr_b - prev_b) - (curr_g - prev_g)
                        b_step_st = FEATURE_STATUS_VALID

        baro_step_diff_out.append(b_step_val)
        baro_step_diff_st.append(b_step_st)
        baro_sess_diff_out.append(b_sess_val)
        baro_sess_diff_st.append(b_sess_st)

    att_age_ns = (
        af["attitude__age_ns"]
        if "attitude__age_ns" in af.columns
        else pd.Series([pd.NA] * n, dtype="UInt64")
    )
    att_age_ms = (
        af["attitude__age_ms"]
        if "attitude__age_ms" in af.columns
        else pd.Series([np.nan] * n, dtype="float64")
    )
    att_row_index = (
        af["attitude__row_index"]
        if "attitude__row_index" in af.columns
        else pd.Series([pd.NA] * n, dtype="Int64")
    )
    gpos_age_ns = (
        af["global_position_int__age_ns"]
        if "global_position_int__age_ns" in af.columns
        else pd.Series([pd.NA] * n, dtype="UInt64")
    )
    gpos_age_ms = (
        af["global_position_int__age_ms"]
        if "global_position_int__age_ms" in af.columns
        else pd.Series([np.nan] * n, dtype="float64")
    )
    gpos_row_index = (
        af["global_position_int__row_index"]
        if "global_position_int__row_index" in af.columns
        else pd.Series([pd.NA] * n, dtype="Int64")
    )

    frame = pd.DataFrame(
        {
            "alignment_session_id": af["alignment_session_id"],
            "alignment_clock_ns": af["alignment_clock_ns"],
            "ref_row_index": af["ref_row_index"],
            "src_system": af["ref_src_system"],
            "src_component": af["ref_src_component"],
            "imu_fields_updated": pd.Series(imu_masks, dtype="UInt16"),
            "imu_accel_gyro_fresh": pd.Series(accel_gyro_fresh_out, dtype="boolean"),
            "imu_mag_fresh": pd.Series(mag_fresh_out, dtype="boolean"),
            "imu_baro_fresh": pd.Series(baro_fresh_out, dtype="boolean"),
            "att_matched": pd.Series(att_matched, dtype="boolean"),
            "att_row_index": att_row_index,
            "att_age_ns": att_age_ns,
            "att_age_ms": att_age_ms,
            "gpos_matched": pd.Series(gpos_matched, dtype="boolean"),
            "gpos_row_index": gpos_row_index,
            "gpos_age_ns": gpos_age_ns,
            "gpos_age_ms": gpos_age_ms,
            "hb_matched": pd.Series(hb_matched, dtype="boolean"),
            "hb_armed": pd.Series(hb_armed_vals, dtype="boolean"),
            "accel_norm_mps2": pd.Series(accel_norm_out, dtype="float64"),
            "accel_norm_status": pd.Series(accel_norm_st, dtype="string"),
            "gyro_norm_rad_s": pd.Series(gyro_norm_out, dtype="float64"),
            "gyro_norm_status": pd.Series(gyro_norm_st, dtype="string"),
            "specific_force_down_mps2": pd.Series(sf_down_out, dtype="float64"),
            "ned_specific_force_vert_residual_mps2": pd.Series(sf_vert_res_out, dtype="float64"),
            "ned_specific_force_vert_residual_status": pd.Series(sf_vert_res_st, dtype="string"),
            "att_rate_norm_rad_s": pd.Series(att_rate_norm_out, dtype="float64"),
            "att_rate_norm_status": pd.Series(att_rate_norm_st, dtype="string"),
            "gyro_vs_att_rate_vector_diff_rad_s": pd.Series(gyro_att_vec_diff_out, dtype="float64"),
            "gyro_vs_att_rate_vector_diff_status": pd.Series(gyro_att_vec_diff_st, dtype="string"),
            "gyro_vs_att_rate_norm_diff_rad_s": pd.Series(gyro_att_norm_diff_out, dtype="float64"),
            "gyro_vs_att_rate_norm_diff_status": pd.Series(gyro_att_norm_diff_st, dtype="string"),
            "mag_norm_gauss": pd.Series(mag_norm_out, dtype="float64"),
            "mag_norm_status": pd.Series(mag_norm_st, dtype="string"),
            "mag_heading_vs_yaw_diff_deg": pd.Series(mag_head_diff_out, dtype="float64"),
            "mag_heading_vs_yaw_diff_status": pd.Series(mag_head_diff_st, dtype="string"),
            "baro_vs_gpos_alt_step_diff_m": pd.Series(baro_step_diff_out, dtype="float64"),
            "baro_vs_gpos_alt_step_diff_status": pd.Series(baro_step_diff_st, dtype="string"),
            "baro_vs_gpos_session_alt_diff_m": pd.Series(baro_sess_diff_out, dtype="float64"),
            "baro_vs_gpos_session_alt_diff_status": pd.Series(baro_sess_diff_st, dtype="string"),
        }
    )

    stats = {
        "imu_rows_aligned": n,
        "freshness_counts": {
            "accel_gyro_fresh": int(frame["imu_accel_gyro_fresh"].fillna(False).sum()),
            "mag_fresh": int(frame["imu_mag_fresh"].fillna(False).sum()),
            "baro_fresh": int(frame["imu_baro_fresh"].fillna(False).sum()),
        },
        "status_distributions": {
            "accel_norm_status": _status_counts(accel_norm_st),
            "gyro_norm_status": _status_counts(gyro_norm_st),
            "ned_specific_force_vert_residual_status": _status_counts(sf_vert_res_st),
            "att_rate_norm_status": _status_counts(att_rate_norm_st),
            "gyro_vs_att_rate_vector_diff_status": _status_counts(gyro_att_vec_diff_st),
            "mag_norm_status": _status_counts(mag_norm_st),
            "mag_heading_vs_yaw_diff_status": _status_counts(mag_head_diff_st),
            "baro_vs_gpos_alt_step_diff_status": _status_counts(baro_step_diff_st),
            "baro_vs_gpos_session_alt_diff_status": _status_counts(baro_sess_diff_st),
        },
        "numeric_stats": {
            "accel_norm_mps2": _numeric_summary_from_series(frame["accel_norm_mps2"]),
            "gyro_norm_rad_s": _numeric_summary_from_series(frame["gyro_norm_rad_s"]),
            "ned_specific_force_vert_residual_mps2": _numeric_summary_from_series(
                frame["ned_specific_force_vert_residual_mps2"]
            ),
            "att_rate_norm_rad_s": _numeric_summary_from_series(frame["att_rate_norm_rad_s"]),
            "gyro_vs_att_rate_vector_diff_rad_s": _numeric_summary_from_series(
                frame["gyro_vs_att_rate_vector_diff_rad_s"]
            ),
            "gyro_vs_att_rate_norm_diff_rad_s": _numeric_summary_from_series(
                frame["gyro_vs_att_rate_norm_diff_rad_s"]
            ),
            "mag_norm_gauss": _numeric_summary_from_series(frame["mag_norm_gauss"]),
            "mag_heading_vs_yaw_diff_deg": _numeric_summary_from_series(
                frame["mag_heading_vs_yaw_diff_deg"]
            ),
            "baro_vs_gpos_alt_step_diff_m": _numeric_summary_from_series(
                frame["baro_vs_gpos_alt_step_diff_m"]
            ),
            "baro_vs_gpos_session_alt_diff_m": _numeric_summary_from_series(
                frame["baro_vs_gpos_session_alt_diff_m"]
            ),
            "att_age_ms": _numeric_summary_from_series(frame["att_age_ms"]),
            "gpos_age_ms": _numeric_summary_from_series(frame["gpos_age_ms"]),
        },
    }
    return frame, stats


def _resolve_horiz_speed(
    *,
    matched: bool,
    vx_raw: bool,
    vy_raw: bool,
    vx: float,
    vy: float,
) -> tuple[float, str]:
    """Compute horizontal Euclidean speed for an aligned NED velocity stream."""
    if not matched:
        return float("nan"), FEATURE_STATUS_STALE
    if not (vx_raw and vy_raw):
        return float("nan"), FEATURE_STATUS_UNAVAILABLE
    if not (math.isfinite(vx) and math.isfinite(vy)):
        return float("nan"), FEATURE_STATUS_INVALID
    return math.hypot(vx, vy), FEATURE_STATUS_VALID


def _compare_gps_and_target_speed(
    *,
    fix_ok: bool,
    gps_spd_raw: bool,
    gps_spd: float,
    target_spd: float,
    target_status: str,
) -> tuple[float, str]:
    """Compare raw GPS ground speed against an independently resolved target horizontal speed."""
    if not gps_spd_raw:
        return float("nan"), FEATURE_STATUS_UNAVAILABLE
    if not math.isfinite(gps_spd) or gps_spd < 0.0 or not fix_ok:
        return float("nan"), FEATURE_STATUS_INVALID
    if target_status != FEATURE_STATUS_VALID:
        return float("nan"), target_status
    return gps_spd - target_spd, FEATURE_STATUS_VALID


def _evaluate_nav_rate_features(
    af: pd.DataFrame,
    schema_version: str,
    cfg: MultiSensorFeatureConfig,
    first_est_ns_by_stream: Mapping[tuple[int | None, int | None, int], int] | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    n = len(af)
    is_legacy = schema_version == "legacy_v1"

    gpos_vx_col = (
        "global_position_int__velocity_x_mps"
        if is_legacy
        else "global_position_int__gpos_velocity_x_mps"
    )
    gpos_vy_col = (
        "global_position_int__velocity_y_mps"
        if is_legacy
        else "global_position_int__gpos_velocity_y_mps"
    )
    gpos_alt_col = (
        "global_position_int__altitude_m"
        if is_legacy
        else "global_position_int__gpos_altitude_m"
    )
    gps_alt_col = "ref_altitude_m" if is_legacy else "ref_gps_altitude_m"
    hdop_col = "ref_gps_eph_m" if is_legacy else "ref_gps_hdop"
    h_acc_col = None if is_legacy else "ref_gps_h_acc_m"

    gpos_matched = (
        af["global_position_int__matched"].fillna(False).to_numpy(dtype=bool)
        if "global_position_int__matched" in af.columns
        else np.zeros(n, dtype=bool)
    )
    lpn_matched = (
        af["local_position_ned__matched"].fillna(False).to_numpy(dtype=bool)
        if "local_position_ned__matched" in af.columns
        else np.zeros(n, dtype=bool)
    )
    est_matched = (
        af["estimator_status__matched"].fillna(False).to_numpy(dtype=bool)
        if "estimator_status__matched" in af.columns
        else np.zeros(n, dtype=bool)
    )
    sys_matched = (
        af["sys_status__matched"].fillna(False).to_numpy(dtype=bool)
        if "sys_status__matched" in af.columns
        else np.zeros(n, dtype=bool)
    )
    hb_matched = (
        af["heartbeat__matched"].fillna(False).to_numpy(dtype=bool)
        if "heartbeat__matched" in af.columns
        else np.zeros(n, dtype=bool)
    )

    gps_spd = _valid_float_col(af, "ref_gps_velocity_mps")
    gps_spd_raw = _has_raw_col(af, "ref_gps_velocity_mps")
    gps_course = _valid_float_col(af, "ref_gps_course_deg")
    gps_course_raw = _has_raw_col(af, "ref_gps_course_deg")
    gps_alt = _valid_float_col(af, gps_alt_col)
    gps_alt_raw = _has_raw_col(af, gps_alt_col)

    gpos_vx = _valid_float_col(af, gpos_vx_col)
    gpos_vy = _valid_float_col(af, gpos_vy_col)
    gpos_vx_raw = _has_raw_col(af, gpos_vx_col)
    gpos_vy_raw = _has_raw_col(af, gpos_vy_col)
    gpos_alt = _valid_float_col(af, gpos_alt_col)
    gpos_alt_raw = _has_raw_col(af, gpos_alt_col)

    lpn_vx = _valid_float_col(af, "local_position_ned__local_velocity_x_mps")
    lpn_vy = _valid_float_col(af, "local_position_ned__local_velocity_y_mps")
    lpn_vx_raw = _has_raw_col(af, "local_position_ned__local_velocity_x_mps")
    lpn_vy_raw = _has_raw_col(af, "local_position_ned__local_velocity_y_mps")

    qual_helper_cfg = NavigationFeatureConfig(
        alignment_config=cfg.alignment_config,
        min_satellites=cfg.min_satellites,
        max_hdop=cfg.max_hdop,
        max_h_acc_m=cfg.max_h_acc_m,
        require_quality_metric_for_qualification=cfg.require_quality_metric_for_qualification,
    )

    fix_valid_out: list[bool] = []
    q_status_out: list[str] = []
    q_qualified_out: list[bool] = []
    q_feat_status_out: list[str] = []

    gps_spd_out: list[float] = []
    gpos_spd_out: list[float] = []
    gps_gpos_spd_diff_out: list[float] = []
    gps_gpos_spd_diff_st: list[str] = []

    lpn_spd_out: list[float] = []
    gps_lpn_spd_diff_out: list[float] = []
    gps_lpn_spd_diff_st: list[str] = []

    course_diff_out: list[float] = []
    course_diff_st: list[str] = []

    alt_diff_out: list[float] = []
    alt_diff_st: list[str] = []

    # Estimator diagnostics (Group D - strictly non-independent coupled EKF evidence)
    has_est_schema = not is_legacy
    est_ratios = {
        "est_vel_ratio": _valid_float_col(af, "estimator_status__est_vel_ratio"),
        "est_pos_horiz_ratio": _valid_float_col(af, "estimator_status__est_pos_horiz_ratio"),
        "est_pos_vert_ratio": _valid_float_col(af, "estimator_status__est_pos_vert_ratio"),
        "est_mag_ratio": _valid_float_col(af, "estimator_status__est_mag_ratio"),
    }
    est_ratio_raw = {
        k: _has_raw_col(af, f"estimator_status__{k}") for k in est_ratios
    }
    est_h_acc = _valid_float_col(af, "estimator_status__est_pos_horiz_accuracy_m")
    est_v_acc = _valid_float_col(af, "estimator_status__est_pos_vert_accuracy_m")

    est_fresh_out: list[bool] = []
    est_max_ratio_out: list[float] = []
    est_h_acc_out: list[float] = []
    est_v_acc_out: list[float] = []
    est_innov_st: list[str] = []
    est_flags_out: list[Any] = []
    est_gps_glitch_out: list[Any] = []
    est_accel_err_out: list[Any] = []
    est_const_pos_out: list[Any] = []
    est_flags_st: list[str] = []

    hb_armed_out: list[Any] = []
    sys_drop_out: list[float] = []
    sys_err_out: list[Any] = []
    sys_status_st: list[str] = []

    first_est_map = first_est_ns_by_stream or {}

    for pos in range(n):
        sess_id = int(af["alignment_session_id"].iloc[pos])
        ts_ns = int(af["alignment_clock_ns"].iloc[pos])
        raw_sys = af["ref_src_system"].iloc[pos]
        raw_comp = af["ref_src_component"].iloc[pos]
        stream_key = (
            None if pd.isna(raw_sys) else int(raw_sys),
            None if pd.isna(raw_comp) else int(raw_comp),
            sess_id,
        )
        _, _, fix_ok = _row_fix_validity(af, pos, schema_version)
        fix_valid_out.append(fix_ok)

        raw_sat = (
            af["ref_satellites_visible"].iloc[pos]
            if "ref_satellites_visible" in af.columns
            else pd.NA
        )
        sat_val: Any = pd.NA
        if not pd.isna(raw_sat) and int(raw_sat) != _SATELLITES_UNKNOWN_SENTINEL:
            sat_val = int(raw_sat)

        hdop_val = (
            _finite_non_negative_float(af[hdop_col].iloc[pos])
            if hdop_col in af.columns
            else float("nan")
        )
        if is_legacy and math.isfinite(hdop_val) and math.isclose(
            hdop_val, _LEGACY_EPH_UNKNOWN_SENTINEL, rel_tol=0.0, abs_tol=1e-9
        ):
            hdop_val = float("nan")
        h_acc_val = (
            _finite_non_negative_float(af[h_acc_col].iloc[pos])
            if (h_acc_col is not None and h_acc_col in af.columns)
            else float("nan")
        )

        q_status, q_qualified = _evaluate_gps_quality(
            fix_valid=fix_ok,
            satellites=sat_val,
            hdop=hdop_val,
            h_acc_m=h_acc_val,
            cfg=qual_helper_cfg,
        )
        q_status_out.append(q_status)
        q_qualified_out.append(q_qualified)
        if not fix_ok:
            q_feat_status_out.append(FEATURE_STATUS_INVALID)
        elif q_status == "unverified":
            q_feat_status_out.append(FEATURE_STATUS_UNAVAILABLE)
        else:
            q_feat_status_out.append(FEATURE_STATUS_VALID)

        # Speed comparisons (Group C)
        gps_spd_val = (
            gps_spd[pos]
            if (gps_spd_raw[pos] and math.isfinite(gps_spd[pos]) and gps_spd[pos] >= 0.0)
            else float("nan")
        )
        gps_spd_out.append(gps_spd_val)

        g_spd, g_spd_st = _resolve_horiz_speed(
            matched=gpos_matched[pos],
            vx_raw=gpos_vx_raw[pos],
            vy_raw=gpos_vy_raw[pos],
            vx=gpos_vx[pos],
            vy=gpos_vy[pos],
        )
        d_gpos, st_gpos = _compare_gps_and_target_speed(
            fix_ok=fix_ok,
            gps_spd_raw=gps_spd_raw[pos],
            gps_spd=gps_spd[pos],
            target_spd=g_spd,
            target_status=g_spd_st,
        )
        gpos_spd_out.append(g_spd)
        gps_gpos_spd_diff_out.append(d_gpos)
        gps_gpos_spd_diff_st.append(st_gpos)

        l_spd, l_spd_st = _resolve_horiz_speed(
            matched=lpn_matched[pos],
            vx_raw=lpn_vx_raw[pos],
            vy_raw=lpn_vy_raw[pos],
            vx=lpn_vx[pos],
            vy=lpn_vy[pos],
        )
        d_lpn, st_lpn = _compare_gps_and_target_speed(
            fix_ok=fix_ok,
            gps_spd_raw=gps_spd_raw[pos],
            gps_spd=gps_spd[pos],
            target_spd=l_spd,
            target_status=l_spd_st,
        )
        lpn_spd_out.append(l_spd)
        gps_lpn_spd_diff_out.append(d_lpn)
        gps_lpn_spd_diff_st.append(st_lpn)

        # Speed-gated GPS course vs GPOS velocity track (Group C)
        if not (gps_course_raw[pos] and gps_spd_raw[pos]):
            c_diff = float("nan")
            c_st = FEATURE_STATUS_UNAVAILABLE
        elif not fix_ok or not (math.isfinite(gps_spd[pos]) and gps_spd[pos] >= 0.0):
            c_diff = float("nan")
            c_st = FEATURE_STATUS_INVALID
        elif not (math.isfinite(gps_course[pos]) and 0.0 <= gps_course[pos] <= 360.0):
            c_diff = float("nan")
            c_st = FEATURE_STATUS_INVALID
        elif not gpos_matched[pos]:
            c_diff = float("nan")
            c_st = FEATURE_STATUS_STALE
        elif not (gpos_vx_raw[pos] and gpos_vy_raw[pos]):
            c_diff = float("nan")
            c_st = FEATURE_STATUS_UNAVAILABLE
        elif not (math.isfinite(gpos_vx[pos]) and math.isfinite(gpos_vy[pos])):
            c_diff = float("nan")
            c_st = FEATURE_STATUS_INVALID
        else:
            vel_spd = math.hypot(gpos_vx[pos], gpos_vy[pos])
            if gps_spd[pos] < cfg.min_moving_speed_mps or vel_spd < cfg.min_moving_speed_mps:
                c_diff = float("nan")
                c_st = FEATURE_STATUS_NOT_APPLICABLE
            else:
                track_deg = (math.degrees(math.atan2(gpos_vy[pos], gpos_vx[pos])) + 360.0) % 360.0
                c_diff = wrap_angle_diff_deg(gps_course[pos], track_deg)
                c_st = FEATURE_STATUS_VALID
        course_diff_out.append(c_diff)
        course_diff_st.append(c_st)

        # GPS vs GPOS AMSL altitude comparison (Group C, with datum caveats)
        if not gps_alt_raw[pos]:
            a_diff = float("nan")
            a_st = FEATURE_STATUS_UNAVAILABLE
        elif not math.isfinite(gps_alt[pos]):
            a_diff = float("nan")
            a_st = FEATURE_STATUS_INVALID
        elif not fix_ok:
            a_diff = float("nan")
            a_st = FEATURE_STATUS_INVALID
        elif not gpos_matched[pos]:
            a_diff = float("nan")
            a_st = FEATURE_STATUS_STALE
        elif not gpos_alt_raw[pos]:
            a_diff = float("nan")
            a_st = FEATURE_STATUS_UNAVAILABLE
        elif not math.isfinite(gpos_alt[pos]):
            a_diff = float("nan")
            a_st = FEATURE_STATUS_INVALID
        else:
            a_diff = gps_alt[pos] - gpos_alt[pos]
            a_st = FEATURE_STATUS_VALID
        alt_diff_out.append(a_diff)
        alt_diff_st.append(a_st)

        # Group D: Coupled EKF2 diagnostics (unavailable on legacy_v1; stale values never passed downstream)
        first_est_ts = first_est_map.get(stream_key)
        raw_est_age = (
            af["estimator_status__age_ns"].iloc[pos]
            if "estimator_status__age_ns" in af.columns
            else pd.NA
        )
        est_age_val = None if pd.isna(raw_est_age) else int(raw_est_age)
        exceeds_feat_age = (
            cfg.max_estimator_age_ns is not None
            and est_age_val is not None
            and est_age_val > cfg.max_estimator_age_ns
        )

        if not has_est_schema or first_est_ts is None or ts_ns < first_est_ts:
            # Missing stream or unmatched GPS row arriving before first ESTIMATOR_STATUS in (source, session).
            est_fresh_out.append(False)
            est_max_ratio_out.append(float("nan"))
            est_h_acc_out.append(float("nan"))
            est_v_acc_out.append(float("nan"))
            est_innov_st.append(FEATURE_STATUS_UNAVAILABLE)
            est_flags_out.append(pd.NA)
            est_gps_glitch_out.append(pd.NA)
            est_accel_err_out.append(pd.NA)
            est_const_pos_out.append(pd.NA)
            est_flags_st.append(FEATURE_STATUS_UNAVAILABLE)
        elif not est_matched[pos] or exceeds_feat_age:
            # Prior ESTIMATOR_STATUS existed in this (source, session), but aged out of tolerance.
            est_fresh_out.append(False)
            est_max_ratio_out.append(float("nan"))
            est_h_acc_out.append(float("nan"))
            est_v_acc_out.append(float("nan"))
            est_innov_st.append(FEATURE_STATUS_STALE)
            est_flags_out.append(pd.NA)
            est_gps_glitch_out.append(pd.NA)
            est_accel_err_out.append(pd.NA)
            est_const_pos_out.append(pd.NA)
            est_flags_st.append(FEATURE_STATUS_STALE)
        else:
            est_fresh_out.append(True)
            r_vals = [est_ratios[k][pos] for k in est_ratios]
            has_invalid_ratio = any(
                (est_ratio_raw[k][pos] and math.isnan(est_ratios[k][pos]))
                or (not math.isnan(est_ratios[k][pos]) and est_ratios[k][pos] < 0.0)
                for k in est_ratios
            )
            has_missing_ratio = any(not est_ratio_raw[k][pos] for k in est_ratios)
            if has_invalid_ratio:
                est_max_ratio_out.append(float("nan"))
                est_innov_st.append(FEATURE_STATUS_INVALID)
            elif has_missing_ratio:
                est_max_ratio_out.append(float("nan"))
                est_innov_st.append(FEATURE_STATUS_UNAVAILABLE)
            else:
                est_max_ratio_out.append(max(r_vals))
                est_innov_st.append(FEATURE_STATUS_VALID)

            est_h_acc_out.append(
                est_h_acc[pos]
                if (math.isfinite(est_h_acc[pos]) and est_h_acc[pos] >= 0.0)
                else float("nan")
            )
            est_v_acc_out.append(
                est_v_acc[pos]
                if (math.isfinite(est_v_acc[pos]) and est_v_acc[pos] >= 0.0)
                else float("nan")
            )

            raw_flags = (
                af["estimator_status__est_flags"].iloc[pos]
                if "estimator_status__est_flags" in af.columns
                else pd.NA
            )
            if pd.isna(raw_flags):
                est_flags_out.append(pd.NA)
                est_gps_glitch_out.append(pd.NA)
                est_accel_err_out.append(pd.NA)
                est_const_pos_out.append(pd.NA)
                est_flags_st.append(FEATURE_STATUS_UNAVAILABLE)
            else:
                flags_i = int(raw_flags)
                decoded = decode_estimator_flags(flags_i)
                est_flags_out.append(flags_i)
                est_gps_glitch_out.append(decoded["ESTIMATOR_GPS_GLITCH"])
                est_accel_err_out.append(decoded["ESTIMATOR_ACCEL_ERROR"])
                est_const_pos_out.append(decoded["ESTIMATOR_CONST_POS_MODE"])
                est_flags_st.append(FEATURE_STATUS_VALID)

        # HEARTBEAT & SYS_STATUS provenance
        if not is_legacy and "heartbeat__hb_base_mode" in af.columns and hb_matched[pos]:
            raw_bm = af["heartbeat__hb_base_mode"].iloc[pos]
            hb_armed_out.append(
                pd.NA if pd.isna(raw_bm) else bool(int(raw_bm) & HEARTBEAT_ARMED_FLAG)
            )
        else:
            hb_armed_out.append(pd.NA)

        if is_legacy or "sys_status__sys_drop_rate_comm_pct" not in af.columns:
            sys_drop_out.append(float("nan"))
            sys_err_out.append(pd.NA)
            sys_status_st.append(FEATURE_STATUS_UNAVAILABLE)
        elif not sys_matched[pos]:
            sys_drop_out.append(float("nan"))
            sys_err_out.append(pd.NA)
            sys_status_st.append(FEATURE_STATUS_STALE)
        else:
            raw_drop = _is_finite_float(af["sys_status__sys_drop_rate_comm_pct"].iloc[pos])
            raw_err = af["sys_status__sys_errors_comm"].iloc[pos]
            if raw_drop is None or pd.isna(raw_err):
                sys_drop_out.append(float("nan"))
                sys_err_out.append(pd.NA)
                sys_status_st.append(FEATURE_STATUS_UNAVAILABLE)
            else:
                sys_drop_out.append(raw_drop)
                sys_err_out.append(int(raw_err))
                sys_status_st.append(FEATURE_STATUS_VALID)

    def _target_meta(prefix: str) -> tuple[pd.Series, pd.Series, pd.Series]:
        row_col = f"{prefix}__row_index"
        age_ns_col = f"{prefix}__age_ns"
        age_ms_col = f"{prefix}__age_ms"
        return (
            af[row_col] if row_col in af.columns else pd.Series([pd.NA] * n, dtype="Int64"),
            af[age_ns_col] if age_ns_col in af.columns else pd.Series([pd.NA] * n, dtype="UInt64"),
            af[age_ms_col] if age_ms_col in af.columns else pd.Series([np.nan] * n, dtype="float64"),
        )

    gpos_r, gpos_ns, gpos_ms = _target_meta("global_position_int")
    lpn_r, lpn_ns, lpn_ms = _target_meta("local_position_ned")
    est_r, est_ns, est_ms = _target_meta("estimator_status")

    frame = pd.DataFrame(
        {
            "alignment_session_id": af["alignment_session_id"],
            "alignment_clock_ns": af["alignment_clock_ns"],
            "ref_row_index": af["ref_row_index"],
            "src_system": af["ref_src_system"],
            "src_component": af["ref_src_component"],
            "gpos_matched": pd.Series(gpos_matched, dtype="boolean"),
            "gpos_row_index": gpos_r,
            "gpos_age_ns": gpos_ns,
            "gpos_age_ms": gpos_ms,
            "lpn_matched": pd.Series(lpn_matched, dtype="boolean"),
            "lpn_row_index": lpn_r,
            "lpn_age_ns": lpn_ns,
            "lpn_age_ms": lpn_ms,
            "est_matched": pd.Series(est_matched, dtype="boolean"),
            "est_fresh": pd.Series(est_fresh_out, dtype="boolean"),
            "est_row_index": est_r,
            "est_age_ns": est_ns,
            "est_age_ms": est_ms,
            "sys_matched": pd.Series(sys_matched, dtype="boolean"),
            "hb_matched": pd.Series(hb_matched, dtype="boolean"),
            "hb_armed": pd.Series(hb_armed_out, dtype="boolean"),
            "gps_fix_valid": pd.Series(fix_valid_out, dtype="boolean"),
            "gps_quality_status": pd.Series(q_status_out, dtype="string"),
            "gps_quality_qualified": pd.Series(q_qualified_out, dtype="boolean"),
            "gps_quality_feature_status": pd.Series(q_feat_status_out, dtype="string"),
            "gps_speed_mps": pd.Series(gps_spd_out, dtype="float64"),
            "gpos_horiz_speed_mps": pd.Series(gpos_spd_out, dtype="float64"),
            "gps_vs_gpos_speed_diff_mps": pd.Series(gps_gpos_spd_diff_out, dtype="float64"),
            "gps_vs_gpos_speed_diff_status": pd.Series(gps_gpos_spd_diff_st, dtype="string"),
            "local_horiz_speed_mps": pd.Series(lpn_spd_out, dtype="float64"),
            "gps_vs_local_speed_diff_mps": pd.Series(gps_lpn_spd_diff_out, dtype="float64"),
            "gps_vs_local_speed_diff_status": pd.Series(gps_lpn_spd_diff_st, dtype="string"),
            "gps_course_vs_vel_track_diff_deg": pd.Series(course_diff_out, dtype="float64"),
            "gps_course_vs_vel_track_diff_status": pd.Series(course_diff_st, dtype="string"),
            "gps_vs_gpos_alt_diff_m": pd.Series(alt_diff_out, dtype="float64"),
            "gps_vs_gpos_alt_diff_status": pd.Series(alt_diff_st, dtype="string"),
            "est_vel_ratio": pd.Series(
                np.where(
                    np.asarray(est_fresh_out, dtype=bool)
                    & (pd.Series(est_innov_st) == FEATURE_STATUS_VALID).to_numpy(),
                    est_ratios["est_vel_ratio"],
                    np.nan,
                ),
                dtype="float64",
            ),
            "est_pos_horiz_ratio": pd.Series(
                np.where(
                    np.asarray(est_fresh_out, dtype=bool)
                    & (pd.Series(est_innov_st) == FEATURE_STATUS_VALID).to_numpy(),
                    est_ratios["est_pos_horiz_ratio"],
                    np.nan,
                ),
                dtype="float64",
            ),
            "est_pos_vert_ratio": pd.Series(
                np.where(
                    np.asarray(est_fresh_out, dtype=bool)
                    & (pd.Series(est_innov_st) == FEATURE_STATUS_VALID).to_numpy(),
                    est_ratios["est_pos_vert_ratio"],
                    np.nan,
                ),
                dtype="float64",
            ),
            "est_mag_ratio": pd.Series(
                np.where(
                    np.asarray(est_fresh_out, dtype=bool)
                    & (pd.Series(est_innov_st) == FEATURE_STATUS_VALID).to_numpy(),
                    est_ratios["est_mag_ratio"],
                    np.nan,
                ),
                dtype="float64",
            ),
            "est_max_innovation_ratio": pd.Series(est_max_ratio_out, dtype="float64"),
            "est_pos_horiz_accuracy_m": pd.Series(est_h_acc_out, dtype="float64"),
            "est_pos_vert_accuracy_m": pd.Series(est_v_acc_out, dtype="float64"),
            "est_innovation_status": pd.Series(est_innov_st, dtype="string"),
            "est_flags": pd.Series(est_flags_out, dtype="UInt16"),
            "est_flag_gps_glitch": pd.Series(est_gps_glitch_out, dtype="boolean"),
            "est_flag_accel_error": pd.Series(est_accel_err_out, dtype="boolean"),
            "est_flag_const_pos_mode": pd.Series(est_const_pos_out, dtype="boolean"),
            "est_flags_status": pd.Series(est_flags_st, dtype="string"),
            "sys_comm_drop_rate_pct": pd.Series(sys_drop_out, dtype="float64"),
            "sys_comm_errors": pd.Series(sys_err_out, dtype="UInt16"),
            "sys_health_status": pd.Series(sys_status_st, dtype="string"),
        }
    )

    stats = {
        "nav_rows_aligned": n,
        "est_matched_count": int(frame["est_matched"].fillna(False).sum()),
        "est_fresh_count": int(frame["est_fresh"].fillna(False).sum()),
        "status_distributions": {
            "gps_quality_feature_status": _status_counts(q_feat_status_out),
            "gps_vs_gpos_speed_diff_status": _status_counts(gps_gpos_spd_diff_st),
            "gps_vs_local_speed_diff_status": _status_counts(gps_lpn_spd_diff_st),
            "gps_course_vs_vel_track_diff_status": _status_counts(course_diff_st),
            "gps_vs_gpos_alt_diff_status": _status_counts(alt_diff_st),
            "est_innovation_status": _status_counts(est_innov_st),
            "est_flags_status": _status_counts(est_flags_st),
            "sys_health_status": _status_counts(sys_status_st),
        },
        "numeric_stats": {
            "gps_speed_mps": _numeric_summary_from_series(frame["gps_speed_mps"]),
            "gps_vs_gpos_speed_diff_mps": _numeric_summary_from_series(
                frame["gps_vs_gpos_speed_diff_mps"]
            ),
            "gps_vs_local_speed_diff_mps": _numeric_summary_from_series(
                frame["gps_vs_local_speed_diff_mps"]
            ),
            "gps_course_vs_vel_track_diff_deg": _numeric_summary_from_series(
                frame["gps_course_vs_vel_track_diff_deg"]
            ),
            "gps_vs_gpos_alt_diff_m": _numeric_summary_from_series(
                frame["gps_vs_gpos_alt_diff_m"]
            ),
            "est_max_innovation_ratio": _numeric_summary_from_series(
                frame["est_max_innovation_ratio"]
            ),
            "est_pos_horiz_accuracy_m": _numeric_summary_from_series(
                frame["est_pos_horiz_accuracy_m"]
            ),
            "gpos_age_ms": _numeric_summary_from_series(frame["gpos_age_ms"]),
            "lpn_age_ms": _numeric_summary_from_series(frame["lpn_age_ms"]),
            "est_age_ms": _numeric_summary_from_series(frame["est_age_ms"]),
        },
        "excluded_unavailable_signals": {
            "est_hagl_ratio": {"status": FEATURE_STATUS_UNAVAILABLE},
            "est_tas_ratio": {"status": FEATURE_STATUS_UNAVAILABLE},
            "gps_yaw_deg": {"status": FEATURE_STATUS_UNAVAILABLE},
            "sys_battery_current_a": {"status": FEATURE_STATUS_UNAVAILABLE},
            "diff_pressure_hpa": {"status": FEATURE_STATUS_NOT_APPLICABLE},
            "temperature_c": {"status": FEATURE_STATUS_NOT_APPLICABLE},
        },
    }
    return frame, stats


def _collect_onboard_domain_notes(alignment_result: AlignmentResult) -> list[str]:
    """Summarize onboard time_usec domains without comparing timestamps across incompatible domains."""
    onboard = alignment_result.diagnostics.get("onboard_stream_groups", [])
    domains = sorted(
        {
            str(entry["clock_domain"])
            for entry in onboard
            if entry.get("onboard_clock") == "time_usec"
            and entry.get("clock_domain") in {"boot_us", "unix_epoch_us"}
        }
    )
    if len(domains) > 1:
        return [
            f"Mixed onboard time_usec domains observed across streams ({domains}); direct cross-stream time_usec comparison is disabled and host clock '{alignment_result.alignment_clock}' is used exclusively."
        ]
    return []


def extract_multisensor_features(
    dataset: TelemetryDataset,
    config: MultiSensorFeatureConfig | None = None,
) -> MultiSensorFeatureResult:
    """Extract read-only M3.6 multi-sensor consistency features across IMU, attitude, GNSS, and EKF2.

    Uses M3.3.1/M3.3.2 host-clock backward-asof alignment (``received_mono_ns``
    preferred) without modifying input DataFrames, leaking future rows,
    interpolating across discontinuities, or zero-imputing unavailable signals.
    """
    if not isinstance(dataset, TelemetryDataset):
        raise TypeError(f"Expected TelemetryDataset, got {type(dataset).__name__}")

    cfg = config if config is not None else MultiSensorFeatureConfig()
    schema_version = dataset.schema_version
    applicability = get_schema_applicability(schema_version)

    imu_targets = tuple(
        t
        for t in ("ATTITUDE", "GLOBAL_POSITION_INT", "HEARTBEAT")
        if t in applicability
    )
    nav_targets = tuple(
        t
        for t in (
            "GLOBAL_POSITION_INT",
            "LOCAL_POSITION_NED",
            "ESTIMATOR_STATUS",
            "SYS_STATUS",
            "HEARTBEAT",
        )
        if t in applicability
    )

    imu_alignment = align_reference_stream(
        dataset,
        reference_message_type="HIGHRES_IMU",
        target_message_types=imu_targets,
        config=cfg.alignment_config,
    )
    nav_alignment = align_reference_stream(
        dataset,
        reference_message_type="GPS_RAW_INT",
        target_message_types=nav_targets,
        config=cfg.alignment_config,
    )

    domain_notes = _collect_onboard_domain_notes(imu_alignment)
    first_est_ns = (
        get_first_target_host_ns_by_stream(
            dataset,
            "ESTIMATOR_STATUS",
            nav_alignment.alignment_clock,
            cfg.alignment_config.session_gap_threshold_ns,
        )
        if "ESTIMATOR_STATUS" in applicability
        else {}
    )

    imu_frame, imu_stats = _evaluate_imu_rate_features(
        imu_alignment.aligned_frame, schema_version, cfg
    )
    nav_frame, nav_stats = _evaluate_nav_rate_features(
        nav_alignment.aligned_frame, schema_version, cfg, first_est_ns
    )

    limitations: list[str] = list(
        dict.fromkeys([*imu_alignment.limitations, *nav_alignment.limitations, *domain_notes])
    )
    limitations.extend(
        [
            "Body-frame acceleration is specific force in FRD; never interpret raw body acceleration as NED acceleration or double-integrate it into position.",
            "ned_specific_force_vert_residual_mps2 equals Earth-Down kinematic acceleration (f_D + g) using EKF2 ATTITUDE roll/pitch; normal climbs and braking produce non-zero residuals.",
            "ATTITUDE angular rates are treated directly as body rates (empirically verified on PX4 Run01); cross-stream pairing still reflects host arrival lag.",
            "Magnetometer and barometer channels are gated strictly by HIGHRES_IMU.imu_fields_updated masks; cached repeat ticks are marked STALE with NaN values.",
            "Barometer step differences additionally require valid same-domain onboard time_usec advancement (dt_usec > 0) and host interval >= min_baro_delta_dt_ns (default 5 ms batching guard); duplicate onboard timestamps map to STALE and missing onboard timestamps map to UNAVAILABLE without inventing timing precision.",
            "Barometer altitude comparisons cancel arbitrary QNH/reference offsets via session-anchored deltas and step differences; absolute MSL barometer differences are not interpreted as faults.",
            "gps_course_vs_vel_track_diff_deg is strictly gated on moving speed >= min_moving_speed_mps (stationary GNSS course jitter is marked NOT_APPLICABLE).",
            "ESTIMATOR_STATUS (~1 Hz) distinguishes causal matching (est_matched) from freshness (est_fresh under max_estimator_age_ns or state_context_tolerance_ns=2.0 s); stale or unmatched estimator samples are nulled out (STALE/UNAVAILABLE). Ratios remain coupled EKF2 evidence, not independent physical sensors.",
            "Unpopulated optional fields in X500 SITL (est_hagl_ratio, est_tas_ratio, gps_yaw_deg, sys_battery_current_a) remain UNAVAILABLE without zero imputation.",
        ]
    )
    if not cfg.enable_mag_heading_comparison:
        limitations.append(
            "Optional magnetometer heading comparison is disabled (NOT_APPLICABLE); uncalibrated magnetometer heading carries unknown hard/soft iron bias and local declination."
        )
    if schema_version == "legacy_v1":
        limitations.append(
            "legacy_v1 lacks imu_fields_updated, pressure_alt_m, local_velocity_*_mps, ESTIMATOR_STATUS, SYS_STATUS, and HEARTBEAT; dependent features are marked UNAVAILABLE."
        )

    summary: dict[str, Any] = {
        "schema_version": schema_version,
        "alignment_clock": imu_alignment.alignment_clock,
        "is_degraded_clock": imu_alignment.is_degraded_clock,
        "imu_session_count": imu_alignment.session_count,
        "nav_session_count": nav_alignment.session_count,
        "imu_source_groups": [list(s) for s in imu_alignment.source_groups],
        "nav_source_groups": [list(s) for s in nav_alignment.source_groups],
        "imu_alignment_diagnostics": imu_alignment.diagnostics,
        "nav_alignment_diagnostics": nav_alignment.diagnostics,
        "imu_features": imu_stats,
        "nav_features": nav_stats,
    }

    provenance: dict[str, Any] = {
        "schema_version": schema_version,
        "alignment_clock": imu_alignment.alignment_clock,
        "is_degraded_clock": imu_alignment.is_degraded_clock,
        "frame_conventions": {
            "HIGHRES_IMU_accel": "FRD body-frame specific force (m/s^2); stationary level z ~ -9.80665",
            "HIGHRES_IMU_gyro": "FRD body-frame angular velocity (rad/s)",
            "ATTITUDE_angles": "ZYX aerospace Euler (roll, pitch, yaw in rad)",
            "ATTITUDE_rates": "Body angular rates matching PX4 ATTITUDE output (rad/s)",
            "NED_projection": "f_D = -sin(pitch)*ax + cos(pitch)*sin(roll)*ay + cos(pitch)*cos(roll)*az; residual = f_D + 9.80665",
        },
        "evidence_categories": {
            "direct_physical_sensor": [
                "accel_norm_mps2",
                "gyro_norm_rad_s",
                "mag_norm_gauss",
                "gps_quality_status",
            ],
            "hybrid_sensor_vs_ekf": [
                "ned_specific_force_vert_residual_mps2",
                "gyro_vs_att_rate_vector_diff_rad_s",
                "gyro_vs_att_rate_norm_diff_rad_s",
                "mag_heading_vs_yaw_diff_deg",
                "baro_vs_gpos_alt_step_diff_m",
                "baro_vs_gpos_session_alt_diff_m",
                "gps_vs_gpos_speed_diff_mps",
                "gps_vs_local_speed_diff_mps",
                "gps_course_vs_vel_track_diff_deg",
                "gps_vs_gpos_alt_diff_m",
            ],
            "coupled_estimator_diagnostic": [
                "est_vel_ratio",
                "est_pos_horiz_ratio",
                "est_pos_vert_ratio",
                "est_mag_ratio",
                "est_max_innovation_ratio",
                "est_pos_horiz_accuracy_m",
                "est_pos_vert_accuracy_m",
                "est_flag_gps_glitch",
                "est_flag_accel_error",
                "est_flag_const_pos_mode",
            ],
            "timing_and_availability_provenance": [
                "imu_accel_gyro_fresh",
                "imu_mag_fresh",
                "imu_baro_fresh",
                "att_age_ms",
                "gpos_age_ms",
                "lpn_age_ms",
                "est_matched",
                "est_fresh",
                "est_age_ms",
                "sys_health_status",
            ],
        },
        "imu_bitmasks": {
            "IMU_ACCEL_GYRO_MASK": IMU_ACCEL_GYRO_MASK,
            "IMU_MAG_MASK": IMU_MAG_MASK,
            "IMU_BARO_ALT_MASK": IMU_BARO_ALT_MASK,
        },
        "estimator_flag_bits": dict(ESTIMATOR_FLAG_BITS),
        "config": {
            "min_moving_speed_mps": cfg.min_moving_speed_mps,
            "min_satellites": cfg.min_satellites,
            "max_hdop": cfg.max_hdop,
            "max_h_acc_m": cfg.max_h_acc_m,
            "require_quality_metric_for_qualification": cfg.require_quality_metric_for_qualification,
            "min_baro_delta_dt_ns": cfg.min_baro_delta_dt_ns,
            "max_baro_delta_gap_ns": cfg.max_baro_delta_gap_ns,
            "max_estimator_age_ns": cfg.max_estimator_age_ns,
            "enable_mag_heading_comparison": cfg.enable_mag_heading_comparison,
            "min_mag_horiz_gauss": cfg.min_mag_horiz_gauss,
        },
    }

    return MultiSensorFeatureResult(
        imu_features_frame=imu_frame,
        nav_features_frame=nav_frame,
        imu_alignment_result=imu_alignment,
        nav_alignment_result=nav_alignment,
        schema_version=schema_version,
        alignment_clock=imu_alignment.alignment_clock,
        is_degraded_clock=imu_alignment.is_degraded_clock,
        summary=summary,
        provenance=provenance,
        limitations=tuple(limitations),
    )
