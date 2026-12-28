"""NAVGUARD M3.5 normal baseline validation and signal characterization engine.

Evaluates telemetry captures against M3.5 normal-flight acceptance criteria,
computes signal-appropriate statistical baselines across observed telemetry
streams without assuming independence between coupled EKF/GNSS outputs or
imputing unpopulated optional fields, and aggregates multiple validated runs
(targeting N=3 normal SITL baseline flights).
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from typing import Any, Literal, Sequence

import numpy as np
import pandas as pd

from telemetry_analysis.anomaly_detector import (
    AnomalyConfig,
    AnomalyDetectionResult,
    detect_navigation_anomalies,
)
from telemetry_analysis.loader import TelemetryDataset, load_telemetry_csv
from telemetry_analysis.navigation_features import (
    NavigationFeatureConfig,
    NavigationFeatureResult,
    extract_gps_consistency_features,
)
from telemetry_analysis.quality_analyzer import analyze_telemetry_quality


class BaselineAnalysisError(ValueError):
    """Raised when M3.5 baseline configuration or inputs are invalid."""


REQUIRED_NORMAL_MESSAGE_TYPES: tuple[str, ...] = (
    "HEARTBEAT",
    "SYS_STATUS",
    "GPS_RAW_INT",
    "GLOBAL_POSITION_INT",
    "ATTITUDE",
    "LOCAL_POSITION_NED",
    "HIGHRES_IMU",
    "ESTIMATOR_STATUS",
)

# Declarative table mapping logical signal groups -> (message_type filter, fields).
# A None message_type reads directly from the aligned NavigationFeatureResult frame.
_MESSAGE_SIGNAL_SPEC: dict[str, tuple[str, tuple[str, ...]]] = {
    "gps_raw_int": (
        "GPS_RAW_INT",
        (
            "gps_fix_type",
            "satellites_visible",
            "gps_hdop",
            "gps_vdop",
            "gps_h_acc_m",
            "gps_v_acc_m",
            "gps_vel_acc_mps",
            "gps_velocity_mps",
            "gps_course_deg",
            "gps_yaw_deg",
        ),
    ),
    "global_position_int": (
        "GLOBAL_POSITION_INT",
        (
            "gpos_altitude_m",
            "gpos_relative_altitude_m",
            "gpos_velocity_x_mps",
            "gpos_velocity_y_mps",
            "gpos_velocity_z_mps",
            "gpos_heading_deg",
        ),
    ),
    "local_position_ned": (
        "LOCAL_POSITION_NED",
        (
            "position_x_m",
            "position_y_m",
            "position_z_m",
            "local_velocity_x_mps",
            "local_velocity_y_mps",
            "local_velocity_z_mps",
        ),
    ),
    "attitude": (
        "ATTITUDE",
        (
            "roll_rad",
            "pitch_rad",
            "yaw_rad",
            "roll_speed_rad_s",
            "pitch_speed_rad_s",
            "yaw_speed_rad_s",
        ),
    ),
    "highres_imu": (
        "HIGHRES_IMU",
        (
            "accel_x_mps2",
            "accel_y_mps2",
            "accel_z_mps2",
            "gyro_x_rad_s",
            "gyro_y_rad_s",
            "gyro_z_rad_s",
            "mag_x_gauss",
            "mag_y_gauss",
            "mag_z_gauss",
            "abs_pressure_hpa",
            "diff_pressure_hpa",
            "pressure_alt_m",
            "temperature_c",
        ),
    ),
    "estimator_status": (
        "ESTIMATOR_STATUS",
        (
            "est_vel_ratio",
            "est_pos_horiz_ratio",
            "est_pos_vert_ratio",
            "est_mag_ratio",
            "est_hagl_ratio",
            "est_tas_ratio",
            "est_pos_horiz_accuracy_m",
            "est_pos_vert_accuracy_m",
        ),
    ),
    "sys_status": (
        "SYS_STATUS",
        (
            "sys_cpu_load_pct",
            "sys_battery_voltage_v",
            "sys_battery_current_a",
            "sys_battery_remaining_pct",
            "sys_drop_rate_comm_pct",
            "sys_errors_comm",
        ),
    ),
}

_CORRELATION_AND_PROVENANCE_NOTES: tuple[str, ...] = (
    (
        "GLOBAL_POSITION_INT, LOCAL_POSITION_NED, ATTITUDE, and ESTIMATOR_STATUS "
        "are coupled PX4 EKF2 outputs conditioned on HIGHRES_IMU and GPS_RAW_INT; "
        "their signal statistics are not statistically independent."
    ),
    (
        "HIGHRES_IMU carries bitmask imu_fields_updated; magnetometer and barometric "
        "fields may repeat cached hardware readings on ticks where only accel/gyro updated."
    ),
    (
        "M3.3.3 host_residual_rate_mps is computed over host receive intervals "
        "(received_mono_ns or fallback received_at_utc) and reflects UDP batching and "
        "backward-asof matching lag (gpos_age_ms) as well as physical dynamics."
    ),
    (
        "Unpopulated optional telemetry fields (e.g., gps_yaw_deg, sys_battery_current_a, "
        "est_hagl_ratio, est_tas_ratio in standard X500 SITL) report available=False with "
        "null summary statistics and are never zero-imputed."
    ),
)

# Representative cross-run summary targets: (group_name, signal_name).
_AGGREGATE_SIGNAL_TARGETS: tuple[tuple[str, str], ...] = (
    ("navigation_consistency", "horizontal_residual_m"),
    ("navigation_consistency", "abs_host_residual_rate_mps"),
    ("navigation_consistency", "gpos_age_ms"),
    ("gps_raw_int", "satellites_visible"),
    ("gps_raw_int", "gps_hdop"),
    ("gps_raw_int", "gps_h_acc_m"),
    ("gps_raw_int", "gps_velocity_mps"),
    ("global_position_int", "gpos_relative_altitude_m"),
    ("global_position_int", "gpos_horizontal_speed_mps"),
    ("local_position_ned", "local_horizontal_speed_mps"),
    ("estimator_status", "est_vel_ratio"),
    ("estimator_status", "est_pos_horiz_ratio"),
    ("estimator_status", "est_pos_vert_ratio"),
    ("estimator_status", "est_mag_ratio"),
    ("estimator_status", "est_pos_horiz_accuracy_m"),
    ("estimator_status", "est_pos_vert_accuracy_m"),
    ("sys_status", "sys_cpu_load_pct"),
)


def _to_json_scalar(value: Any) -> Any:
    """Convert NumPy/Pandas scalars cleanly and coerce non-finite floats to None."""
    if value is None:
        return None
    if isinstance(value, dict):
        return {str(k): _to_json_scalar(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_json_scalar(v) for v in value]
    if isinstance(value, np.ndarray):
        return [_to_json_scalar(v) for v in value.tolist()]
    if pd.isna(value):
        return None
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        fval = float(value)
        return fval if math.isfinite(fval) else None
    return str(value)


def _to_finite_float_array(series: pd.Series) -> tuple[np.ndarray, int]:
    """Return finite float64 values and total element count for a Pandas Series."""
    total_len = int(len(series))
    if total_len == 0:
        return np.empty(0, dtype="float64"), 0
    numeric = pd.to_numeric(series, errors="coerce").to_numpy(dtype="float64")
    return numeric[np.isfinite(numeric)], total_len


def _integer_value_counts(series: pd.Series) -> dict[str, int]:
    """Return sorted stringified value counts for finite integer/code columns."""
    if len(series) == 0:
        return {}
    finite, _ = _to_finite_float_array(series)
    if len(finite) == 0:
        return {}
    counts: dict[str, int] = {}
    unique_vals, freqs = np.unique(finite, return_counts=True)
    for val, freq in zip(unique_vals.tolist(), freqs.tolist()):
        key = str(int(round(val))) if float(val).is_integer() else str(float(val))
        counts[key] = int(freq)
    return counts


def compute_numeric_distribution(series: pd.Series) -> dict[str, Any]:
    """Compute JSON-safe distribution summary metrics for one numeric series."""
    finite, total_len = _to_finite_float_array(series)
    populated = int(len(finite))
    missing = int(total_len - populated)
    if populated == 0:
        return {
            "available": False,
            "populated_count": 0,
            "missing_count": missing,
            "min": None,
            "p05": None,
            "median": None,
            "mean": None,
            "std": None,
            "iqr": None,
            "p95": None,
            "max": None,
        }

    q05, q25, q50, q75, q95 = np.percentile(finite, [5.0, 25.0, 50.0, 75.0, 95.0])
    std_val = float(np.std(finite, ddof=1)) if populated >= 2 else 0.0
    return {
        "available": True,
        "populated_count": populated,
        "missing_count": missing,
        "min": _to_json_scalar(np.min(finite)),
        "p05": _to_json_scalar(q05),
        "median": _to_json_scalar(q50),
        "mean": _to_json_scalar(np.mean(finite)),
        "std": _to_json_scalar(std_val),
        "iqr": _to_json_scalar(q75 - q25),
        "p95": _to_json_scalar(q95),
        "max": _to_json_scalar(np.max(finite)),
    }


def _compute_boolean_counts(series: pd.Series) -> dict[str, Any]:
    """Summarize true/false/missing counts for a boolean telemetry Series."""
    total_len = int(len(series))
    if total_len == 0:
        return {
            "available": False,
            "true_count": 0,
            "false_count": 0,
            "missing_count": 0,
            "true_pct": None,
        }
    non_null = series.dropna()
    missing = int(total_len - len(non_null))
    true_count = int(non_null.astype(bool).sum())
    false_count = int(len(non_null) - true_count)
    return {
        "available": len(non_null) > 0,
        "true_count": true_count,
        "false_count": false_count,
        "missing_count": missing,
        "true_pct": (
            _to_json_scalar(round((true_count / len(non_null)) * 100.0, 4))
            if len(non_null) > 0
            else None
        ),
    }


@dataclass(frozen=True)
class BaselineAcceptanceCriteria:
    """Quantitative pass/fail criteria for accepting a normal-flight baseline run."""

    required_schema_version: str = "integrity_v2.1"
    min_duration_s: float = 120.0
    required_message_types: tuple[str, ...] = REQUIRED_NORMAL_MESSAGE_TYPES
    min_gps_rows: int = 300
    min_expected_completeness_pct: float = 100.0
    min_gps_valid_fix_pct: float = 99.0
    max_unknown_record_count: int = 0
    max_invalid_numeric_count: int = 0
    max_invalid_boolean_count: int = 0
    max_missing_received_mono_ns: int = 0
    max_out_of_order_received_mono_ns: int = 0
    max_excluded_invalid_gps_rows: int = 0
    max_unmatched_gpos_rows: int = 0
    max_navigation_consistency_anomalies: int = 0
    require_single_session: bool = True
    require_single_source: bool = True
    require_airborne_motion: bool = True
    min_altitude_excursion_m: float = 3.0
    min_horizontal_displacement_m: float = 5.0
    min_peak_horizontal_speed_mps: float = 1.0

    def __post_init__(self) -> None:
        if not self.required_schema_version:
            raise BaselineAnalysisError("required_schema_version cannot be empty.")
        if not math.isfinite(self.min_duration_s) or self.min_duration_s < 0.0:
            raise BaselineAnalysisError("min_duration_s must be finite and >= 0.")
        if self.min_gps_rows < 0:
            raise BaselineAnalysisError("min_gps_rows must be >= 0.")
        if (
            not math.isfinite(self.min_expected_completeness_pct)
            or not (0.0 <= self.min_expected_completeness_pct <= 100.0)
        ):
            raise BaselineAnalysisError(
                "min_expected_completeness_pct must be between 0 and 100."
            )
        if (
            not math.isfinite(self.min_gps_valid_fix_pct)
            or not (0.0 <= self.min_gps_valid_fix_pct <= 100.0)
        ):
            raise BaselineAnalysisError(
                "min_gps_valid_fix_pct must be between 0 and 100."
            )
        non_neg_ints = (
            ("max_unknown_record_count", self.max_unknown_record_count),
            ("max_invalid_numeric_count", self.max_invalid_numeric_count),
            ("max_invalid_boolean_count", self.max_invalid_boolean_count),
            ("max_missing_received_mono_ns", self.max_missing_received_mono_ns),
            ("max_out_of_order_received_mono_ns", self.max_out_of_order_received_mono_ns),
            ("max_excluded_invalid_gps_rows", self.max_excluded_invalid_gps_rows),
            ("max_unmatched_gpos_rows", self.max_unmatched_gpos_rows),
            (
                "max_navigation_consistency_anomalies",
                self.max_navigation_consistency_anomalies,
            ),
        )
        for field_name, val in non_neg_ints:
            if val < 0:
                raise BaselineAnalysisError(f"{field_name} must be >= 0.")
        non_neg_floats = (
            ("min_altitude_excursion_m", self.min_altitude_excursion_m),
            ("min_horizontal_displacement_m", self.min_horizontal_displacement_m),
            ("min_peak_horizontal_speed_mps", self.min_peak_horizontal_speed_mps),
        )
        for field_name, val in non_neg_floats:
            if not math.isfinite(val) or val < 0.0:
                raise BaselineAnalysisError(f"{field_name} must be finite and >= 0.")


@dataclass(frozen=True)
class BaselineAcceptanceReport:
    """Detailed pass/fail breakdown against M3.5 BaselineAcceptanceCriteria."""

    passed: bool
    verdict: Literal["ACCEPTED", "REJECTED"]
    checks: dict[str, dict[str, Any]]
    rejection_reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "verdict": self.verdict,
            "checks": _to_json_scalar(self.checks),
            "rejection_reasons": list(self.rejection_reasons),
        }


@dataclass(frozen=True)
class BaselineRunEvaluation:
    """Complete M3.5 acceptance evaluation and baseline statistics for one telemetry run."""

    run_id: str
    source_path: str
    schema_version: str
    duration_s: float | None
    total_records: int
    gps_raw_int_count: int
    acceptance: BaselineAcceptanceReport
    flight_kinematics: dict[str, Any]
    signal_statistics: dict[str, Any]
    sensor_availability_summary: dict[str, Any]
    anomaly_summary: dict[str, Any]
    correlation_and_provenance_notes: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "source_path": self.source_path,
            "schema_version": self.schema_version,
            "duration_s": _to_json_scalar(self.duration_s),
            "total_records": self.total_records,
            "gps_raw_int_count": self.gps_raw_int_count,
            "acceptance": self.acceptance.to_dict(),
            "flight_kinematics": _to_json_scalar(self.flight_kinematics),
            "signal_statistics": _to_json_scalar(self.signal_statistics),
            "sensor_availability_summary": _to_json_scalar(
                self.sensor_availability_summary
            ),
            "anomaly_summary": _to_json_scalar(self.anomaly_summary),
            "correlation_and_provenance_notes": list(
                self.correlation_and_provenance_notes
            ),
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, allow_nan=False)


@dataclass(frozen=True)
class BaselineAggregateResult:
    """Multi-run M3.5 baseline summary and completeness check across normal flights."""

    run_count: int
    accepted_run_count: int
    rejected_run_count: int
    expected_run_count: int
    is_complete_baseline_set: bool
    schema_versions: tuple[str, ...]
    accepted_run_ids: tuple[str, ...]
    rejected_run_ids: tuple[str, ...]
    per_run_summaries: tuple[dict[str, Any], ...]
    cross_run_summary: dict[str, Any]
    notes: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_count": self.run_count,
            "accepted_run_count": self.accepted_run_count,
            "rejected_run_count": self.rejected_run_count,
            "expected_run_count": self.expected_run_count,
            "is_complete_baseline_set": self.is_complete_baseline_set,
            "schema_versions": list(self.schema_versions),
            "accepted_run_ids": list(self.accepted_run_ids),
            "rejected_run_ids": list(self.rejected_run_ids),
            "per_run_summaries": _to_json_scalar(list(self.per_run_summaries)),
            "cross_run_summary": _to_json_scalar(self.cross_run_summary),
            "notes": list(self.notes),
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, allow_nan=False)


def _compute_duration_seconds(df: pd.DataFrame) -> float | None:
    """Compute host monotonic duration in seconds when >= 2 valid received_mono_ns exist."""
    if "received_mono_ns" not in df.columns:
        return None
    mono_vals, _ = _to_finite_float_array(df["received_mono_ns"])
    if len(mono_vals) < 2:
        return None
    span_ns = float(mono_vals[-1] - mono_vals[0])
    return span_ns / 1e9 if span_ns >= 0.0 else None


def _compute_horizontal_speed_series(df_msg: pd.DataFrame, x_col: str, y_col: str) -> pd.Series:
    """Return derived Euclidean horizontal speed Series for populated x/y velocity columns."""
    if x_col not in df_msg.columns or y_col not in df_msg.columns or len(df_msg) == 0:
        return pd.Series(dtype="float64")
    vx = pd.to_numeric(df_msg[x_col], errors="coerce").to_numpy(dtype="float64")
    vy = pd.to_numeric(df_msg[y_col], errors="coerce").to_numpy(dtype="float64")
    valid = np.isfinite(vx) & np.isfinite(vy)
    if not np.any(valid):
        return pd.Series(dtype="float64")
    return pd.Series(np.hypot(vx[valid], vy[valid]), dtype="float64")


def _compute_flight_kinematics(df: pd.DataFrame) -> dict[str, Any]:
    """Compute observed flight envelope metrics for airborne vs. static discrimination."""
    if "message_type" not in df.columns or len(df) == 0:
        return {
            "gpos_altitude_excursion_m": None,
            "local_ned_altitude_excursion_m": None,
            "altitude_excursion_m": None,
            "horizontal_path_span_m": None,
            "max_horizontal_displacement_m": None,
            "local_peak_horizontal_speed_mps": None,
            "gpos_peak_horizontal_speed_mps": None,
            "gps_peak_horizontal_speed_mps": None,
            "peak_horizontal_speed_mps": None,
        }

    gpos_rows = df.loc[df["message_type"] == "GLOBAL_POSITION_INT"]
    lpos_rows = df.loc[df["message_type"] == "LOCAL_POSITION_NED"]
    gps_rows = df.loc[df["message_type"] == "GPS_RAW_INT"]

    gpos_alt_excursion: float | None = None
    if "gpos_relative_altitude_m" in gpos_rows.columns:
        alt_arr, _ = _to_finite_float_array(gpos_rows["gpos_relative_altitude_m"])
        if len(alt_arr) >= 2:
            gpos_alt_excursion = float(np.max(alt_arr) - np.min(alt_arr))

    ned_alt_excursion: float | None = None
    if "position_z_m" in lpos_rows.columns:
        z_arr, _ = _to_finite_float_array(lpos_rows["position_z_m"])
        if len(z_arr) >= 2:
            ned_alt_excursion = float(np.max(z_arr) - np.min(z_arr))

    primary_alt_excursion = (
        gpos_alt_excursion if gpos_alt_excursion is not None else ned_alt_excursion
    )

    horiz_span: float | None = None
    max_disp: float | None = None
    if "position_x_m" in lpos_rows.columns and "position_y_m" in lpos_rows.columns:
        px = pd.to_numeric(lpos_rows["position_x_m"], errors="coerce").to_numpy(
            dtype="float64"
        )
        py = pd.to_numeric(lpos_rows["position_y_m"], errors="coerce").to_numpy(
            dtype="float64"
        )
        valid_xy = np.isfinite(px) & np.isfinite(py)
        px_v = px[valid_xy]
        py_v = py[valid_xy]
        if len(px_v) >= 2:
            horiz_span = float(
                math.hypot(float(np.max(px_v) - np.min(px_v)), float(np.max(py_v) - np.min(py_v)))
            )
            max_disp = float(np.max(np.hypot(px_v - px_v[0], py_v - py_v[0])))

    local_speed_s = _compute_horizontal_speed_series(
        lpos_rows, "local_velocity_x_mps", "local_velocity_y_mps"
    )
    gpos_speed_s = _compute_horizontal_speed_series(
        gpos_rows, "gpos_velocity_x_mps", "gpos_velocity_y_mps"
    )
    gps_speed_arr, _ = (
        _to_finite_float_array(gps_rows["gps_velocity_mps"])
        if "gps_velocity_mps" in gps_rows.columns
        else (np.empty(0, dtype="float64"), 0)
    )

    local_peak_spd = float(local_speed_s.max()) if len(local_speed_s) > 0 else None
    gpos_peak_spd = float(gpos_speed_s.max()) if len(gpos_speed_s) > 0 else None
    gps_peak_spd = float(np.max(gps_speed_arr)) if len(gps_speed_arr) > 0 else None

    primary_peak_spd = (
        local_peak_spd
        if local_peak_spd is not None
        else (gpos_peak_spd if gpos_peak_spd is not None else gps_peak_spd)
    )

    return {
        "gpos_altitude_excursion_m": _to_json_scalar(gpos_alt_excursion),
        "local_ned_altitude_excursion_m": _to_json_scalar(ned_alt_excursion),
        "altitude_excursion_m": _to_json_scalar(primary_alt_excursion),
        "horizontal_path_span_m": _to_json_scalar(horiz_span),
        "max_horizontal_displacement_m": _to_json_scalar(max_disp),
        "local_peak_horizontal_speed_mps": _to_json_scalar(local_peak_spd),
        "gpos_peak_horizontal_speed_mps": _to_json_scalar(gpos_peak_spd),
        "gps_peak_horizontal_speed_mps": _to_json_scalar(gps_peak_spd),
        "peak_horizontal_speed_mps": _to_json_scalar(primary_peak_spd),
    }


def compute_signal_statistics(
    dataset: TelemetryDataset,
    feature_result: NavigationFeatureResult | None = None,
) -> dict[str, Any]:
    """Compute baseline signal distributions grouped by MAVLink stream and M3.3.3 outputs."""
    df = dataset.dataframe
    result: dict[str, Any] = {}

    for group_name, (msg_type, cols) in _MESSAGE_SIGNAL_SPEC.items():
        msg_df = (
            df.loc[df["message_type"] == msg_type]
            if "message_type" in df.columns
            else df.iloc[0:0]
        )
        group_stats: dict[str, Any] = {"record_count": int(len(msg_df))}
        for col in cols:
            if col in msg_df.columns:
                group_stats[col] = compute_numeric_distribution(msg_df[col])
            else:
                group_stats[col] = {
                    "available": False,
                    "in_schema": False,
                    "populated_count": 0,
                    "missing_count": int(len(msg_df)),
                    "min": None,
                    "p05": None,
                    "median": None,
                    "mean": None,
                    "std": None,
                    "iqr": None,
                    "p95": None,
                    "max": None,
                }

        if group_name == "gps_raw_int":
            if "gps_position_valid" in msg_df.columns:
                group_stats["gps_position_valid"] = _compute_boolean_counts(
                    msg_df["gps_position_valid"]
                )
            else:
                group_stats["gps_position_valid"] = {
                    "available": False,
                    "in_schema": False,
                    "true_count": 0,
                    "false_count": 0,
                    "missing_count": int(len(msg_df)),
                    "true_pct": None,
                }
        elif group_name == "global_position_int":
            group_stats["gpos_horizontal_speed_mps"] = compute_numeric_distribution(
                _compute_horizontal_speed_series(
                    msg_df, "gpos_velocity_x_mps", "gpos_velocity_y_mps"
                )
            )
        elif group_name == "local_position_ned":
            group_stats["local_horizontal_speed_mps"] = compute_numeric_distribution(
                _compute_horizontal_speed_series(
                    msg_df, "local_velocity_x_mps", "local_velocity_y_mps"
                )
            )
        elif group_name == "highres_imu":
            group_stats["imu_fields_updated_mask_counts"] = (
                _integer_value_counts(msg_df["imu_fields_updated"])
                if "imu_fields_updated" in msg_df.columns
                else {}
            )
            group_stats["caching_note"] = (
                "Partial masks in imu_fields_updated denote cached mag/baro values on "
                "high-rate IMU ticks; compute dynamic IMU statistics on unique changes "
                "or filter by mask when measuring raw update noise."
            )
        elif group_name == "estimator_status":
            group_stats["est_flags_counts"] = (
                _integer_value_counts(msg_df["est_flags"])
                if "est_flags" in msg_df.columns
                else {}
            )
        elif group_name == "sys_status":
            mask_summary: dict[str, dict[str, int]] = {}
            for mask_col in (
                "sys_sensors_present",
                "sys_sensors_enabled",
                "sys_sensors_health",
                "sys_sensors_present_extended",
                "sys_sensors_enabled_extended",
                "sys_sensors_health_extended",
            ):
                if mask_col in msg_df.columns:
                    mask_summary[mask_col] = _integer_value_counts(msg_df[mask_col])
            group_stats["sensor_mask_counts"] = mask_summary

        result[group_name] = group_stats

    # Heartbeat observed mode summary (non-continuous categorical state flags).
    hb_rows = (
        df.loc[df["message_type"] == "HEARTBEAT"]
        if "message_type" in df.columns
        else df.iloc[0:0]
    )
    hb_summary: dict[str, Any] = {"record_count": int(len(hb_rows))}
    for hb_col in (
        "hb_base_mode",
        "hb_px4_main_mode",
        "hb_px4_sub_mode",
        "hb_system_status",
    ):
        if hb_col in hb_rows.columns:
            hb_summary[f"{hb_col}_counts"] = _integer_value_counts(hb_rows[hb_col])
    result["heartbeat"] = hb_summary

    # M3.3.3 aligned GPS vs GLOBAL_POSITION_INT consistency distributions.
    if feature_result is not None and len(feature_result.features_frame) > 0:
        ff = feature_result.features_frame
        abs_rate = pd.to_numeric(ff["host_residual_rate_mps"], errors="coerce").abs()
        result["navigation_consistency"] = {
            "aligned_gps_rows": int(len(ff)),
            "horizontal_residual_m": compute_numeric_distribution(
                ff["horizontal_residual_m"]
            ),
            "host_residual_rate_mps": compute_numeric_distribution(
                ff["host_residual_rate_mps"]
            ),
            "abs_host_residual_rate_mps": compute_numeric_distribution(abs_rate),
            "gpos_age_ms": compute_numeric_distribution(ff["gpos_age_ms"]),
        }
    else:
        empty_series = pd.Series(dtype="float64")
        result["navigation_consistency"] = {
            "aligned_gps_rows": 0,
            "horizontal_residual_m": compute_numeric_distribution(empty_series),
            "host_residual_rate_mps": compute_numeric_distribution(empty_series),
            "abs_host_residual_rate_mps": compute_numeric_distribution(empty_series),
            "gpos_age_ms": compute_numeric_distribution(empty_series),
        }

    return result


def _summarize_sensor_availability(quality_report: dict[str, Any]) -> dict[str, Any]:
    """Extract concise per-field availability lists from M3.2 quality analysis."""
    unpopulated: list[str] = []
    populated_optional: list[str] = []

    field_comp = quality_report.get("field_completeness", {}).get("by_message_type", {})
    for msg_type, msg_info in field_comp.items():
        for field_name, stats in msg_info.get("optional_fields", {}).items():
            if int(stats.get("populated", 0)) == 0:
                unpopulated.append(f"{msg_type}.{field_name}")
            else:
                populated_optional.append(f"{msg_type}.{field_name}")

    return {
        "observed_message_types": list(
            quality_report.get("dataset_summary", {}).get(
                "supported_message_types_observed", []
            )
        ),
        "unknown_message_types": list(
            quality_report.get("dataset_summary", {}).get(
                "unknown_message_types_observed", []
            )
        ),
        "overall_completeness_pct": quality_report.get("field_completeness", {}).get(
            "overall_completeness_pct"
        ),
        "unpopulated_optional_fields": sorted(unpopulated),
        "populated_optional_fields": sorted(populated_optional),
    }


def evaluate_baseline_acceptance(
    dataset: TelemetryDataset,
    quality_report: dict[str, Any],
    feature_result: NavigationFeatureResult,
    anomaly_result: AnomalyDetectionResult,
    flight_kinematics: dict[str, Any],
    duration_s: float | None,
    criteria: BaselineAcceptanceCriteria,
) -> BaselineAcceptanceReport:
    """Evaluate one telemetry run against all M3.5 acceptance criteria."""
    checks: dict[str, dict[str, Any]] = {}
    rejection_reasons: list[str] = []

    def _record_check(
        name: str, passed: bool, observed: Any, expected: str, fail_reason: str
    ) -> None:
        checks[name] = {
            "passed": bool(passed),
            "observed": _to_json_scalar(observed),
            "expected": expected,
        }
        if not passed:
            rejection_reasons.append(fail_reason)

    # 1. Schema version and header validity.
    schema_ok = dataset.schema_version == criteria.required_schema_version
    _record_check(
        "schema_version",
        schema_ok,
        dataset.schema_version,
        f"== {criteria.required_schema_version}",
        f"Schema version {dataset.schema_version!r} != required {criteria.required_schema_version!r}.",
    )

    col_status = dataset.metadata.get("column_validation_status")
    _record_check(
        "column_validation",
        col_status == "VALID",
        col_status,
        "== VALID",
        f"Column validation status is {col_status!r}, expected 'VALID'.",
    )

    # 2. Numeric/boolean parsing validity & unknown records.
    num_val = quality_report.get("numeric_validity", {})
    inv_num = int(num_val.get("invalid_numeric_count", 0))
    _record_check(
        "invalid_numeric_count",
        inv_num <= criteria.max_invalid_numeric_count,
        inv_num,
        f"<= {criteria.max_invalid_numeric_count}",
        f"Observed {inv_num} invalid numeric values (max {criteria.max_invalid_numeric_count}).",
    )
    inv_bool = int(num_val.get("invalid_boolean_count", 0))
    _record_check(
        "invalid_boolean_count",
        inv_bool <= criteria.max_invalid_boolean_count,
        inv_bool,
        f"<= {criteria.max_invalid_boolean_count}",
        f"Observed {inv_bool} invalid boolean values (max {criteria.max_invalid_boolean_count}).",
    )
    unk_cnt = int(quality_report.get("message_distribution", {}).get("unknown_record_count", 0))
    _record_check(
        "unknown_record_count",
        unk_cnt <= criteria.max_unknown_record_count,
        unk_cnt,
        f"<= {criteria.max_unknown_record_count}",
        f"Observed {unk_cnt} unknown MAVLink records (max {criteria.max_unknown_record_count}).",
    )

    # 3. Required message types and field completeness.
    observed_types = set(
        quality_report.get("dataset_summary", {}).get(
            "supported_message_types_observed", []
        )
    )
    missing_types = [m for m in criteria.required_message_types if m not in observed_types]
    _record_check(
        "required_message_types",
        len(missing_types) == 0,
        sorted(observed_types),
        f"contains {list(criteria.required_message_types)}",
        f"Missing required MAVLink message types: {missing_types}.",
    )

    completeness_pct = quality_report.get("field_completeness", {}).get(
        "overall_completeness_pct"
    )
    comp_ok = (
        completeness_pct is not None
        and float(completeness_pct) >= criteria.min_expected_completeness_pct
    )
    _record_check(
        "expected_field_completeness_pct",
        comp_ok,
        completeness_pct,
        f">= {criteria.min_expected_completeness_pct}%",
        f"Expected field completeness {completeness_pct}% < {criteria.min_expected_completeness_pct}%.",
    )

    # 4. Monotonic host clock integrity & minimum duration.
    mono_q = quality_report.get("timestamp_quality", {}).get("received_mono_ns", {})
    mono_missing = int(
        mono_q.get(
            "missing_count",
            quality_report.get("dataset_summary", {}).get("total_records", 0),
        )
    )
    mono_ooo = int(mono_q.get("out_of_order_count", 0))
    _record_check(
        "missing_received_mono_ns",
        mono_missing <= criteria.max_missing_received_mono_ns,
        mono_missing,
        f"<= {criteria.max_missing_received_mono_ns}",
        f"Missing received_mono_ns count {mono_missing} > {criteria.max_missing_received_mono_ns}.",
    )
    _record_check(
        "out_of_order_received_mono_ns",
        mono_ooo <= criteria.max_out_of_order_received_mono_ns,
        mono_ooo,
        f"<= {criteria.max_out_of_order_received_mono_ns}",
        f"Out-of-order received_mono_ns count {mono_ooo} > {criteria.max_out_of_order_received_mono_ns}.",
    )
    dur_ok = duration_s is not None and duration_s >= criteria.min_duration_s
    _record_check(
        "duration_s",
        dur_ok,
        duration_s,
        f">= {criteria.min_duration_s} s",
        f"Capture duration {duration_s} s < required {criteria.min_duration_s} s.",
    )

    # 5. Single session & single source checks.
    feat_summary = feature_result.summary
    session_count = int(feat_summary.get("session_count", 0))
    if criteria.require_single_session:
        _record_check(
            "single_session",
            session_count == 1,
            session_count,
            "== 1",
            f"Expected single continuous alignment session, observed {session_count}.",
        )
    source_groups = feat_summary.get("source_groups", [])
    if criteria.require_single_source:
        _record_check(
            "single_source",
            len(source_groups) == 1,
            source_groups,
            "== 1 (src_system, src_component) group",
            f"Expected single telemetry source group, observed {source_groups}.",
        )

    # 6. GPS count, fix validity, and alignment retention.
    gps_count = int(quality_report.get("gps_quality", {}).get("gps_raw_int_count", 0))
    _record_check(
        "gps_raw_int_count",
        gps_count >= criteria.min_gps_rows,
        gps_count,
        f">= {criteria.min_gps_rows}",
        f"GPS_RAW_INT count {gps_count} < required {criteria.min_gps_rows}.",
    )

    valid_fix_pct = (
        quality_report.get("gps_quality", {})
        .get("validity", {})
        .get("valid_position_pct")
    )
    fix_ok = (
        valid_fix_pct is not None
        and float(valid_fix_pct) >= criteria.min_gps_valid_fix_pct
    )
    _record_check(
        "gps_valid_fix_pct",
        fix_ok,
        valid_fix_pct,
        f">= {criteria.min_gps_valid_fix_pct}%",
        f"Valid GPS fix percentage {valid_fix_pct}% < {criteria.min_gps_valid_fix_pct}%.",
    )

    excluded_gps = int(feat_summary.get("excluded_invalid_gps_rows_by_alignment", 0))
    _record_check(
        "excluded_invalid_gps_rows",
        excluded_gps <= criteria.max_excluded_invalid_gps_rows,
        excluded_gps,
        f"<= {criteria.max_excluded_invalid_gps_rows}",
        f"Excluded invalid GPS fix rows {excluded_gps} > {criteria.max_excluded_invalid_gps_rows}.",
    )

    unmatched_gpos = int(feat_summary.get("unmatched_gpos_rows", 0))
    _record_check(
        "unmatched_gpos_rows",
        unmatched_gpos <= criteria.max_unmatched_gpos_rows,
        unmatched_gpos,
        f"<= {criteria.max_unmatched_gpos_rows}",
        f"Unmatched GLOBAL_POSITION_INT rows {unmatched_gpos} > {criteria.max_unmatched_gpos_rows}.",
    )

    # 7. Zero M3.4.1 navigation consistency anomalies.
    nav_anom = int(anomaly_result.summary.get("navigation_consistency_event_count", 0))
    _record_check(
        "navigation_consistency_anomalies",
        nav_anom <= criteria.max_navigation_consistency_anomalies,
        nav_anom,
        f"<= {criteria.max_navigation_consistency_anomalies}",
        f"Observed {nav_anom} M3.4.1 navigation consistency anomaly event(s).",
    )

    # 8. Airborne flight motion verification (rejects static ground captures).
    if criteria.require_airborne_motion:
        alt_exc = flight_kinematics.get("altitude_excursion_m")
        _record_check(
            "airborne_altitude_excursion_m",
            alt_exc is not None and float(alt_exc) >= criteria.min_altitude_excursion_m,
            alt_exc,
            f">= {criteria.min_altitude_excursion_m} m",
            (
                f"Static or insufficient altitude excursion ({alt_exc} m < "
                f"{criteria.min_altitude_excursion_m} m); vehicle did not fly baseline climb."
            ),
        )
        horiz_span = flight_kinematics.get("horizontal_path_span_m")
        _record_check(
            "airborne_horizontal_span_m",
            horiz_span is not None
            and float(horiz_span) >= criteria.min_horizontal_displacement_m,
            horiz_span,
            f">= {criteria.min_horizontal_displacement_m} m",
            (
                f"Static or insufficient horizontal span ({horiz_span} m < "
                f"{criteria.min_horizontal_displacement_m} m)."
            ),
        )
        peak_spd = flight_kinematics.get("peak_horizontal_speed_mps")
        _record_check(
            "airborne_peak_horizontal_speed_mps",
            peak_spd is not None
            and float(peak_spd) >= criteria.min_peak_horizontal_speed_mps,
            peak_spd,
            f">= {criteria.min_peak_horizontal_speed_mps} m/s",
            (
                f"Static or insufficient horizontal speed ({peak_spd} m/s < "
                f"{criteria.min_peak_horizontal_speed_mps} m/s)."
            ),
        )

    passed = len(rejection_reasons) == 0
    return BaselineAcceptanceReport(
        passed=passed,
        verdict="ACCEPTED" if passed else "REJECTED",
        checks=checks,
        rejection_reasons=tuple(rejection_reasons),
    )


def evaluate_baseline_run(
    csv_path_or_dataset: str | os.PathLike[str] | TelemetryDataset,
    *,
    run_id: str | None = None,
    criteria: BaselineAcceptanceCriteria | None = None,
    feature_config: NavigationFeatureConfig | None = None,
    anomaly_config: AnomalyConfig | None = None,
) -> BaselineRunEvaluation:
    """Load (if path) and run complete M3.1-M3.5 validation & statistics on one dataset."""
    if isinstance(csv_path_or_dataset, TelemetryDataset):
        dataset = csv_path_or_dataset
    elif isinstance(csv_path_or_dataset, (str, os.PathLike)):
        dataset = load_telemetry_csv(csv_path_or_dataset)
    else:
        raise BaselineAnalysisError(
            "csv_path_or_dataset must be a file path or TelemetryDataset."
        )

    crit = criteria if criteria is not None else BaselineAcceptanceCriteria()
    resolved_run_id = run_id or (
        os.path.splitext(os.path.basename(dataset.source_path))[0]
        if dataset.source_path
        else "in_memory_run"
    )

    quality_report = analyze_telemetry_quality(dataset)
    feature_result = extract_gps_consistency_features(dataset, config=feature_config)
    anomaly_result = detect_navigation_anomalies(feature_result, config=anomaly_config)

    df = dataset.dataframe
    duration_s = _compute_duration_seconds(df)
    flight_kinematics = _compute_flight_kinematics(df)
    signal_stats = compute_signal_statistics(dataset, feature_result=feature_result)
    availability_summary = _summarize_sensor_availability(quality_report)
    acceptance = evaluate_baseline_acceptance(
        dataset=dataset,
        quality_report=quality_report,
        feature_result=feature_result,
        anomaly_result=anomaly_result,
        flight_kinematics=flight_kinematics,
        duration_s=duration_s,
        criteria=crit,
    )

    return BaselineRunEvaluation(
        run_id=resolved_run_id,
        source_path=str(dataset.source_path) if dataset.source_path is not None else "",
        schema_version=dataset.schema_version,
        duration_s=_to_json_scalar(duration_s),
        total_records=int(len(df)),
        gps_raw_int_count=int(
            quality_report.get("gps_quality", {}).get("gps_raw_int_count", 0)
        ),
        acceptance=acceptance,
        flight_kinematics=flight_kinematics,
        signal_statistics=signal_stats,
        sensor_availability_summary=availability_summary,
        anomaly_summary=dict(anomaly_result.summary),
        correlation_and_provenance_notes=_CORRELATION_AND_PROVENANCE_NOTES,
    )


def aggregate_baseline_runs(
    run_evaluations: Sequence[BaselineRunEvaluation],
    *,
    require_all_accepted: bool = True,
    expected_run_count: int = 3,
) -> BaselineAggregateResult:
    """Aggregate validated normal-flight runs into a cross-run M3.5 baseline summary."""
    if expected_run_count < 1:
        raise BaselineAnalysisError("expected_run_count must be >= 1.")
    if not run_evaluations:
        raise BaselineAnalysisError("run_evaluations cannot be empty.")

    accepted = [r for r in run_evaluations if r.acceptance.passed]
    rejected = [r for r in run_evaluations if not r.acceptance.passed]
    schema_versions = tuple(sorted({r.schema_version for r in run_evaluations}))

    notes: list[str] = [
        "Cross-run metrics summarize dispersion across run-level distributions rather than pooling uncalibrated raw packets across sessions."
    ]
    if len(schema_versions) > 1:
        notes.append(
            f"Mixed schema versions observed across runs: {list(schema_versions)}."
        )
    if rejected:
        notes.append(
            f"{len(rejected)} run(s) failed M3.5 acceptance criteria and are excluded from accepted cross-run baseline bounds: {[r.run_id for r in rejected]}."
        )

    runs_for_stats = accepted if accepted else list(run_evaluations)
    cross_run_summary: dict[str, Any] = {}
    for group_name, signal_name in _AGGREGATE_SIGNAL_TARGETS:
        avail_stats = []
        for run in runs_for_stats:
            sig = run.signal_statistics.get(group_name, {}).get(signal_name)
            if isinstance(sig, dict) and sig.get("available"):
                avail_stats.append(sig)
        if not avail_stats:
            cross_run_summary[f"{group_name}.{signal_name}"] = {
                "available_run_count": 0,
                "min_of_mins": None,
                "median_of_medians": None,
                "median_of_p95s": None,
                "max_of_p95s": None,
                "max_of_maxes": None,
            }
            continue

        mins = [float(s["min"]) for s in avail_stats if s.get("min") is not None]
        meds = [float(s["median"]) for s in avail_stats if s.get("median") is not None]
        p95s = [float(s["p95"]) for s in avail_stats if s.get("p95") is not None]
        maxs = [float(s["max"]) for s in avail_stats if s.get("max") is not None]

        cross_run_summary[f"{group_name}.{signal_name}"] = {
            "available_run_count": int(len(avail_stats)),
            "min_of_mins": _to_json_scalar(min(mins)) if mins else None,
            "median_of_medians": _to_json_scalar(np.median(meds)) if meds else None,
            "min_run_median": _to_json_scalar(min(meds)) if meds else None,
            "max_run_median": _to_json_scalar(max(meds)) if meds else None,
            "median_of_p95s": _to_json_scalar(np.median(p95s)) if p95s else None,
            "max_of_p95s": _to_json_scalar(max(p95s)) if p95s else None,
            "max_of_maxes": _to_json_scalar(max(maxs)) if maxs else None,
        }

    per_run_summaries = tuple(
        {
            "run_id": r.run_id,
            "source_path": r.source_path,
            "schema_version": r.schema_version,
            "verdict": r.acceptance.verdict,
            "duration_s": _to_json_scalar(r.duration_s),
            "total_records": r.total_records,
            "gps_raw_int_count": r.gps_raw_int_count,
            "altitude_excursion_m": _to_json_scalar(
                r.flight_kinematics.get("altitude_excursion_m")
            ),
            "horizontal_path_span_m": _to_json_scalar(
                r.flight_kinematics.get("horizontal_path_span_m")
            ),
            "peak_horizontal_speed_mps": _to_json_scalar(
                r.flight_kinematics.get("peak_horizontal_speed_mps")
            ),
            "navigation_consistency_event_count": r.anomaly_summary.get(
                "navigation_consistency_event_count"
            ),
            "rejection_reasons": list(r.acceptance.rejection_reasons),
        }
        for r in run_evaluations
    )

    is_complete = (
        len(accepted) >= expected_run_count
        and (not require_all_accepted or len(rejected) == 0)
        and len(schema_versions) == 1
    )
    if len(accepted) < expected_run_count:
        notes.append(
            f"Accepted run count ({len(accepted)}) is below target expected_run_count ({expected_run_count}); baseline set is incomplete."
        )

    return BaselineAggregateResult(
        run_count=len(run_evaluations),
        accepted_run_count=len(accepted),
        rejected_run_count=len(rejected),
        expected_run_count=expected_run_count,
        is_complete_baseline_set=is_complete,
        schema_versions=schema_versions,
        accepted_run_ids=tuple(r.run_id for r in accepted),
        rejected_run_ids=tuple(r.run_id for r in rejected),
        per_run_summaries=per_run_summaries,
        cross_run_summary=cross_run_summary,
        notes=tuple(notes),
    )
