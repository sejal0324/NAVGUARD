"""Controlled offline telemetry fault-injection framework (NAVGUARD M3.7 Stage A).

Operates strictly read-only on validated TelemetryDataset sources, working on
independent DataFrame copies to produce deterministic labelled telemetry faults,
machine-readable ground-truth manifests, and reproducible CSV artifacts without
modifying timestamps, schema, column order, or unrelated streams.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

import numpy as np
import pandas as pd

from telemetry_analysis.alignment import (
    _extract_host_clock_ns,
    _row_source_group,
    _segment_sessions_with_stats,
    select_alignment_clock,
    AlignmentConfig,
)
from telemetry_analysis.loader import TelemetryDataset, load_telemetry_csv
from telemetry_analysis.multisensor_features import (
    IMU_ACCEL_GYRO_MASK,
    IMU_BARO_ALT_MASK,
    IMU_MAG_MASK,
    MultiSensorFeatureConfig,
    extract_multisensor_features,
)
from telemetry_analysis.navigation_features import (
    EARTH_MEAN_RADIUS_M,
    NavigationFeatureConfig,
    extract_gps_consistency_features,
    validate_wgs84_coordinates,
)

FaultType = Literal[
    "gps_constant_offset",
    "gps_gradual_drift",
    "gps_position_freeze",
    "gps_missing_data",
    "gps_invalid_measurement",
    "imu_accel_bias",
    "imu_accel_spike",
    "imu_gyro_bias",
    "baro_bias",
    "baro_freeze",
    "mag_disturbance",
]

SUPPORTED_FAULT_TYPES: frozenset[str] = frozenset(
    {
        "gps_constant_offset",
        "gps_gradual_drift",
        "gps_position_freeze",
        "gps_missing_data",
        "gps_invalid_measurement",
        "imu_accel_bias",
        "imu_accel_spike",
        "imu_gyro_bias",
        "baro_bias",
        "baro_freeze",
        "mag_disturbance",
    }
)

_GPS_AXIS_FIELDS: Mapping[str, tuple[str, str]] = {
    "legacy_v1": ("latitude_deg", "longitude_deg"),
    "integrity_v2": ("gps_latitude_deg", "gps_longitude_deg"),
    "integrity_v2.1": ("gps_latitude_deg", "gps_longitude_deg"),
}

_DEFAULT_EXPECTED_GROUPS: Mapping[str, tuple[str, ...]] = {
    "gps_constant_offset": ("M3.3.3_GPS_vs_GPOS_horizontal_residual",),
    "gps_gradual_drift": ("M3.3.3_GPS_vs_GPOS_horizontal_residual", "M3.3.3_residual_rate"),
    "gps_position_freeze": ("M3.3.3_GPS_vs_GPOS_horizontal_residual",),
    "gps_missing_data": (
        "M3.3.2_alignment_exclusion",
        "M3.3.3_GPS_consistency",
        "M3.6_C_GPS_and_navigation_consistency",
        "M3.6_E_timing_and_availability",
    ),
    "gps_invalid_measurement": (
        "M3.3.3_invalid_coordinates",
        "M3.6_E_timing_and_availability",
    ),
    "imu_accel_bias": (
        "M3.6_A_accel_norm",
        "M3.6_A_ned_specific_force_vertical_residual",
    ),
    "imu_accel_spike": (
        "M3.6_A_accel_norm",
        "M3.6_A_ned_specific_force_vertical_residual",
    ),
    "imu_gyro_bias": (
        "M3.6_A_gyro_norm",
        "M3.6_B_gyro_vs_attitude_rate_consistency",
    ),
    "baro_bias": (
        "M3.6_A_baro_vs_gpos_alt_step_diff",
        "M3.6_A_baro_vs_gpos_session_alt_diff",
    ),
    "baro_freeze": (
        "M3.6_A_baro_vs_gpos_session_alt_diff",
        "M3.6_A_baro_vs_gpos_alt_step_diff",
    ),
    "mag_disturbance": (
        "M3.6_A_mag_norm",
    ),
}

_SCENARIO_DEFAULT_LIMITATIONS: Mapping[str, tuple[str, ...]] = {
    "gps_constant_offset": (
        "Offline post-capture telemetry injection modifies GPS_RAW_INT latitude/longitude only; coupled PX4 EKF2 outputs (GLOBAL_POSITION_INT, ESTIMATOR_STATUS) retain nominal flight behavior and do not experience closed-loop feedback.",
        "Synthetic coordinate offsets do not model real-world RF GPS spoofing waveforms, PRN capture, or lock loss.",
    ),
    "gps_gradual_drift": (
        "Linear horizontal coordinate drift over captured telemetry does not model closed-loop PX4 EKF2 innovation pull or slow spoofing tracker dynamics.",
    ),
    "gps_position_freeze": (
        "Freezing latitude/longitude leaves timestamps, satellites, HDOP, and GPS velocity intact unless separately altered; in real GNSS outages or holdover spoofing, velocity/DOP fields often degrade simultaneously.",
    ),
    "gps_missing_data": (
        "Controlled schema-compatible missingness alters selected GPS fields in-place while preserving CSV row count and host timestamps.",
    ),
    "gps_invalid_measurement": (
        "Injected out-of-range WGS-84 coordinates represent deterministic schema-valid bounds violations for data-quality/validation verification, not physical multipath errors.",
    ),
    "imu_accel_bias": (
        "Additive bias on HIGHRES_IMU accelerometers tests open-loop IMU magnitude and NED specific-force residual sensitivity only; EKF2 attitude/position estimates remain unperturbed, so real closed-loop EKF divergence is not reproduced.",
        "Accelerometers remain specific-force sensors and are not equivalent to direct position errors.",
    ),
    "imu_accel_spike": (
        "Synthetic transient accelerometer spikes cannot distinguish single-axis sensor glitches from real airframe vibration or impact disturbances on physical hardware.",
    ),
    "imu_gyro_bias": (
        "Additive bias on HIGHRES_IMU gyroscopes leaves EKF2 ATTITUDE rates unchanged, representing open-loop body-rate discrepancy rather than closed-loop attitude divergence.",
    ),
    "baro_bias": (
        "Offline barometer altitude bias shifts HIGHRES_IMU pressure_alt_m and abs_pressure_hpa on fresh IMU_BARO_ALT_MASK ticks only; EKF2 GLOBAL_POSITION_INT retains nominal altitude and cannot distinguish QNH weather drift from sensor offset.",
    ),
    "baro_freeze": (
        "Offline barometer payload freeze holds pressure_alt_m and abs_pressure_hpa at a climb reference across fresh IMU_BARO_ALT_MASK ticks while preserving imu_fields_updated masks; constant-altitude segments would produce near-zero divergence.",
    ),
    "mag_disturbance": (
        "Offline magnetometer disturbance modifies fresh IMU_MAG_MASK rows in HIGHRES_IMU without disturbing EKF2 heading fusion or yaw rates.",
    ),
}


class FaultInjectionError(ValueError):
    """Raised when fault-injection parameters, intervals, or dataset states are invalid."""


@dataclass(frozen=True)
class FaultScenarioConfig:
    """Validated specification for one reproducible Stage-A telemetry fault scenario."""

    scenario_id: str
    scenario_name: str
    description: str
    fault_type: FaultType
    start_row: int
    end_row: int
    seed: int | None = 42
    target_fields: tuple[str, ...] = ()
    params: Mapping[str, Any] = field(default_factory=dict)
    src_system: int | None = None
    src_component: int | None = None
    session_id: int | None = None
    isolate_single_session_and_source: bool = True
    expected_affected_feature_groups: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    evaluation_group: str = "development"

    def __post_init__(self) -> None:
        if not self.scenario_id.strip():
            raise FaultInjectionError("scenario_id must be non-empty.")
        if not self.scenario_name.strip():
            raise FaultInjectionError("scenario_name must be non-empty.")
        if self.fault_type not in SUPPORTED_FAULT_TYPES:
            raise FaultInjectionError(
                f"Unsupported fault_type '{self.fault_type}'. "
                f"Supported: {sorted(SUPPORTED_FAULT_TYPES)}."
            )
        if self.start_row < 0 or self.end_row < self.start_row:
            raise FaultInjectionError(
                f"Invalid positional row range [{self.start_row}, {self.end_row}]."
            )
        if self.seed is not None and self.seed < 0:
            raise FaultInjectionError("seed must be >= 0 when provided.")

    @property
    def target_message_type(self) -> str:
        if self.fault_type.startswith("gps_"):
            return "GPS_RAW_INT"
        return "HIGHRES_IMU"


@dataclass(frozen=True)
class FaultInjectionResult:
    """Modified dataset copy, machine-readable manifest, and SHA-256 provenance."""

    scenario: FaultScenarioConfig
    dataset: TelemetryDataset
    manifest: dict[str, Any]
    source_sha256: str
    generated_sha256: str | None = None
    generated_csv_path: Path | None = None
    manifest_path: Path | None = None


def compute_file_sha256(path: str | os.PathLike[str]) -> str:
    """Compute SHA-256 hex digest of a file without modifying it."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _json_safe(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, np.ndarray):
        return [_json_safe(v) for v in value.tolist()]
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


def _offset_wgs84(
    lat_deg: float,
    lon_deg: float,
    north_m: float,
    east_m: float,
) -> tuple[float, float]:
    """Shift a finite WGS-84 coordinate by North/East meters using EARTH_MEAN_RADIUS_M."""
    ok, reason = validate_wgs84_coordinates(lat_deg, lon_deg)
    if not ok:
        raise FaultInjectionError(f"Base coordinate invalid ({reason}): ({lat_deg}, {lon_deg}).")
    if not (math.isfinite(north_m) and math.isfinite(east_m)):
        raise FaultInjectionError("North/East displacement must be finite.")

    cos_lat = math.cos(math.radians(lat_deg))
    if abs(cos_lat) < 1e-6:
        raise FaultInjectionError("Cannot compute East-meter longitude offset near geographic pole.")

    new_lat = lat_deg + math.degrees(north_m / EARTH_MEAN_RADIUS_M)
    new_lon = lon_deg + math.degrees(east_m / (EARTH_MEAN_RADIUS_M * cos_lat))

    if new_lon > 180.0:
        new_lon = ((new_lon + 180.0) % 360.0) - 180.0
    elif new_lon < -180.0:
        new_lon = ((new_lon + 180.0) % 360.0) - 180.0

    ok_new, reason_new = validate_wgs84_coordinates(new_lat, new_lon)
    if not ok_new:
        raise FaultInjectionError(
            f"Injected displacement pushed coordinate out of WGS-84 range ({reason_new}): "
            f"({new_lat}, {new_lon})."
        )
    return float(new_lat), float(new_lon)


def _resolve_target_positions(
    dataset: TelemetryDataset,
    scenario: FaultScenarioConfig,
    alignment_cfg: AlignmentConfig,
) -> tuple[list[int], list[int | None]]:
    """Select matching zero-based positional row indices within [start_row, end_row]."""
    df = dataset.dataframe
    n = len(df)
    if scenario.end_row >= n:
        raise FaultInjectionError(
            f"end_row={scenario.end_row} exceeds dataset row count ({n})."
        )

    clock, _ = select_alignment_clock(dataset, alignment_cfg)
    host_ns_list = _extract_host_clock_ns(df, clock)
    session_list, _, _ = _segment_sessions_with_stats(
        host_ns_list, alignment_cfg.session_gap_threshold_ns
    )
    has_source = "src_system" in df.columns and "src_component" in df.columns

    selected: list[int] = []
    observed_sources: set[tuple[int | None, int | None]] = set()
    observed_sessions: set[int] = set()

    for pos in range(scenario.start_row, scenario.end_row + 1):
        raw_msg = df["message_type"].iloc[pos]
        if pd.isna(raw_msg) or str(raw_msg) != scenario.target_message_type:
            continue

        if scenario.fault_type in ("baro_bias", "baro_freeze") and "imu_fields_updated" in df.columns:
            raw_m = df["imu_fields_updated"].iloc[pos]
            if pd.isna(raw_m) or (int(raw_m) & IMU_BARO_ALT_MASK) == 0:
                continue
        elif scenario.fault_type == "mag_disturbance" and "imu_fields_updated" in df.columns:
            raw_m = df["imu_fields_updated"].iloc[pos]
            if pd.isna(raw_m) or (int(raw_m) & IMU_MAG_MASK) == 0:
                continue

        src_group = _row_source_group(df, pos, has_source)
        if scenario.src_system is not None and src_group[0] != scenario.src_system:
            continue
        if scenario.src_component is not None and src_group[1] != scenario.src_component:
            continue

        raw_sess = session_list[pos]
        sess_val = None if pd.isna(raw_sess) else int(raw_sess)
        if scenario.session_id is not None and sess_val != scenario.session_id:
            continue

        selected.append(pos)
        observed_sources.add(src_group)
        if sess_val is not None:
            observed_sessions.add(sess_val)

    if not selected:
        raise FaultInjectionError(
            f"No '{scenario.target_message_type}' rows matched within positional range "
            f"[{scenario.start_row}, {scenario.end_row}] for scenario '{scenario.scenario_id}'."
        )

    if scenario.isolate_single_session_and_source:
        if len(observed_sources) > 1:
            raise FaultInjectionError(
                f"Scenario '{scenario.scenario_id}' spans multiple sources {sorted(observed_sources)}; "
                "specify src_system/src_component to isolate a single source."
            )
        if len(observed_sessions) > 1:
            raise FaultInjectionError(
                f"Scenario '{scenario.scenario_id}' spans multiple host sessions {sorted(observed_sessions)}; "
                "specify session_id or adjust row bounds to isolate a single session."
            )

    return selected, host_ns_list


def _validate_target_fields(
    dataset: TelemetryDataset,
    scenario: FaultScenarioConfig,
    candidate_fields: Sequence[str],
) -> tuple[str, ...]:
    cols = set(dataset.schema_profile.columns)
    for f_name in candidate_fields:
        if f_name not in cols:
            raise FaultInjectionError(
                f"Field '{f_name}' does not exist in schema '{dataset.schema_version}'."
            )
        if f_name in {"received_at_utc", "received_mono_ns", "message_type", "time_usec", "time_usec_domain", "time_boot_ms", "src_system", "src_component"}:
            raise FaultInjectionError(
                f"Timestamps, source IDs, and message_type ('{f_name}') are immutable under Stage-A fault injection."
            )
    return tuple(candidate_fields)


def _clone_dataset(dataset: TelemetryDataset, df_copy: pd.DataFrame) -> TelemetryDataset:
    meta = dict(dataset.metadata)
    meta["missing_value_count"] = int(df_copy.isna().sum().sum())
    return TelemetryDataset(
        dataframe=df_copy,
        schema_version=dataset.schema_version,
        schema_profile=dataset.schema_profile,
        source_path=dataset.source_path,
        metadata=meta,
    )


def _apply_gps_constant_offset(
    df: pd.DataFrame,
    positions: list[int],
    scenario: FaultScenarioConfig,
    schema_version: str,
) -> tuple[tuple[str, ...], list[dict[str, Any]], dict[str, Any]]:
    lat_col, lon_col = _GPS_AXIS_FIELDS[schema_version]
    params = dict(scenario.params)
    north_m = float(params.get("offset_north_m", 0.0))
    east_m = float(params.get("offset_east_m", 0.0))
    if not (math.isfinite(north_m) and math.isfinite(east_m)):
        raise FaultInjectionError("offset_north_m and offset_east_m must be finite.")
    if north_m == 0.0 and east_m == 0.0:
        raise FaultInjectionError("gps_constant_offset requires a non-zero offset.")

    records: list[dict[str, Any]] = []
    for pos in positions:
        orig_lat = df[lat_col].iloc[pos]
        orig_lon = df[lon_col].iloc[pos]
        if pd.isna(orig_lat) or pd.isna(orig_lon):
            raise FaultInjectionError(
                f"Row {pos} has missing GPS coordinates; cannot apply offset cleanly."
            )
        new_lat, new_lon = _offset_wgs84(float(orig_lat), float(orig_lon), north_m, east_m)
        df.iat[pos, df.columns.get_loc(lat_col)] = new_lat
        df.iat[pos, df.columns.get_loc(lon_col)] = new_lon
        records.append(
            {
                "row_index": pos,
                "original": {lat_col: float(orig_lat), lon_col: float(orig_lon)},
                "injected": {lat_col: new_lat, lon_col: new_lon},
                "details": {
                    "offset_north_m": north_m,
                    "offset_east_m": east_m,
                    "offset_magnitude_m": math.hypot(north_m, east_m),
                },
            }
        )
    norm_params = {
        "offset_north_m": north_m,
        "offset_east_m": east_m,
        "offset_magnitude_m": math.hypot(north_m, east_m),
        "direction_deg": (math.degrees(math.atan2(east_m, north_m)) + 360.0) % 360.0,
    }
    return (lat_col, lon_col), records, norm_params


def _apply_gps_gradual_drift(
    df: pd.DataFrame,
    positions: list[int],
    host_ns_list: list[int | None],
    scenario: FaultScenarioConfig,
    schema_version: str,
) -> tuple[tuple[str, ...], list[dict[str, Any]], dict[str, Any]]:
    if len(positions) < 2:
        raise FaultInjectionError("gps_gradual_drift requires at least 2 GPS rows.")
    lat_col, lon_col = _GPS_AXIS_FIELDS[schema_version]
    params = dict(scenario.params)
    start_n = float(params.get("start_north_m", 0.0))
    start_e = float(params.get("start_east_m", 0.0))
    end_n = float(params.get("end_north_m", 0.0))
    end_e = float(params.get("end_east_m", 0.0))
    for v in (start_n, start_e, end_n, end_e):
        if not math.isfinite(v):
            raise FaultInjectionError("Drift start/end displacements must be finite.")
    if start_n == end_n and start_e == end_e:
        raise FaultInjectionError("gps_gradual_drift start and end displacement cannot be identical.")

    t0 = host_ns_list[positions[0]]
    t1 = host_ns_list[positions[-1]]
    use_time = t0 is not None and t1 is not None and t1 > t0

    records: list[dict[str, Any]] = []
    for k, pos in enumerate(positions):
        if use_time and host_ns_list[pos] is not None:
            frac = (int(host_ns_list[pos]) - int(t0)) / (int(t1) - int(t0))  # type: ignore[arg-type]
        else:
            frac = k / (len(positions) - 1)
        frac = min(1.0, max(0.0, frac))

        n_m = start_n + frac * (end_n - start_n)
        e_m = start_e + frac * (end_e - start_e)
        orig_lat = df[lat_col].iloc[pos]
        orig_lon = df[lon_col].iloc[pos]
        if pd.isna(orig_lat) or pd.isna(orig_lon):
            raise FaultInjectionError(
                f"Row {pos} has missing GPS coordinates; cannot apply drift."
            )
        new_lat, new_lon = _offset_wgs84(float(orig_lat), float(orig_lon), n_m, e_m)
        df.iat[pos, df.columns.get_loc(lat_col)] = new_lat
        df.iat[pos, df.columns.get_loc(lon_col)] = new_lon
        records.append(
            {
                "row_index": pos,
                "original": {lat_col: float(orig_lat), lon_col: float(orig_lon)},
                "injected": {lat_col: new_lat, lon_col: new_lon},
                "details": {
                    "progress_fraction": frac,
                    "drift_north_m": n_m,
                    "drift_east_m": e_m,
                    "drift_magnitude_m": math.hypot(n_m, e_m),
                },
            }
        )
    norm_params = {
        "start_north_m": start_n,
        "start_east_m": start_e,
        "end_north_m": end_n,
        "end_east_m": end_e,
        "end_magnitude_m": math.hypot(end_n, end_e),
        "interpolation_basis": "host_time_linear" if use_time else "sample_index_linear",
    }
    return (lat_col, lon_col), records, norm_params


def _apply_gps_position_freeze(
    df: pd.DataFrame,
    positions: list[int],
    scenario: FaultScenarioConfig,
    schema_version: str,
) -> tuple[tuple[str, ...], list[dict[str, Any]], dict[str, Any]]:
    if len(positions) < 2:
        raise FaultInjectionError("gps_position_freeze requires at least 2 GPS rows.")
    lat_col, lon_col = _GPS_AXIS_FIELDS[schema_version]
    ref_row = int(scenario.params.get("reference_row_index", positions[0]))
    if ref_row < 0 or ref_row >= len(df):
        raise FaultInjectionError(f"reference_row_index {ref_row} out of range.")
    if str(df["message_type"].iloc[ref_row]) != "GPS_RAW_INT":
        raise FaultInjectionError(f"reference_row_index {ref_row} is not a GPS_RAW_INT row.")

    frozen_lat_raw = df[lat_col].iloc[ref_row]
    frozen_lon_raw = df[lon_col].iloc[ref_row]
    ok, reason = validate_wgs84_coordinates(frozen_lat_raw, frozen_lon_raw)
    if not ok:
        raise FaultInjectionError(
            f"Freeze reference row {ref_row} has invalid coordinates ({reason})."
        )
    frozen_lat = float(frozen_lat_raw)
    frozen_lon = float(frozen_lon_raw)

    records: list[dict[str, Any]] = []
    for pos in positions:
        orig_lat = float(df[lat_col].iloc[pos]) if not pd.isna(df[lat_col].iloc[pos]) else None
        orig_lon = float(df[lon_col].iloc[pos]) if not pd.isna(df[lon_col].iloc[pos]) else None
        df.iat[pos, df.columns.get_loc(lat_col)] = frozen_lat
        df.iat[pos, df.columns.get_loc(lon_col)] = frozen_lon
        records.append(
            {
                "row_index": pos,
                "original": {lat_col: orig_lat, lon_col: orig_lon},
                "injected": {lat_col: frozen_lat, lon_col: frozen_lon},
            }
        )
    norm_params = {
        "reference_row_index": ref_row,
        "frozen_latitude_deg": frozen_lat,
        "frozen_longitude_deg": frozen_lon,
    }
    return (lat_col, lon_col), records, norm_params


def _apply_gps_missing_data(
    df: pd.DataFrame,
    positions: list[int],
    dataset: TelemetryDataset,
    scenario: FaultScenarioConfig,
) -> tuple[tuple[str, ...], list[dict[str, Any]], dict[str, Any]]:
    default_fields = (
        (
            "gps_latitude_deg",
            "gps_longitude_deg",
            "gps_altitude_m",
            "gps_velocity_mps",
            "gps_course_deg",
            "gps_position_valid",
        )
        if dataset.schema_version == "integrity_v2.1"
        else (
            "gps_latitude_deg",
            "gps_longitude_deg",
            "gps_altitude_m",
            "gps_velocity_mps",
            "gps_course_deg",
        )
        if dataset.schema_version == "integrity_v2"
        else ("latitude_deg", "longitude_deg", "altitude_m", "gps_velocity_mps", "gps_course_deg")
    )
    fields = _validate_target_fields(
        dataset,
        scenario,
        scenario.target_fields or default_fields,
    )

    records: list[dict[str, Any]] = []
    for pos in positions:
        orig_map: dict[str, Any] = {}
        inj_map: dict[str, Any] = {}
        for col in fields:
            orig_map[col] = _json_safe(df[col].iloc[pos])
            missing_val = (
                pd.NA
                if (col in dataset.schema_profile.boolean_columns or pd.api.types.is_integer_dtype(df[col].dtype))
                else np.nan
            )
            df.iat[pos, df.columns.get_loc(col)] = missing_val
            inj_map[col] = None
        records.append(
            {
                "row_index": pos,
                "original": orig_map,
                "injected": inj_map,
            }
        )
    return fields, records, {"missing_fields": list(fields)}


def _apply_gps_invalid_measurement(
    df: pd.DataFrame,
    positions: list[int],
    scenario: FaultScenarioConfig,
    schema_version: str,
) -> tuple[tuple[str, ...], list[dict[str, Any]], dict[str, Any]]:
    lat_col, lon_col = _GPS_AXIS_FIELDS[schema_version]
    params = dict(scenario.params)
    inv_lat = float(params.get("invalid_latitude_deg", 95.0))
    inv_lon = float(params.get("invalid_longitude_deg", 185.0))
    if not (math.isfinite(inv_lat) and math.isfinite(inv_lon)):
        raise FaultInjectionError("Injected invalid coordinates must be finite floats in schema.")
    ok, _ = validate_wgs84_coordinates(inv_lat, inv_lon, reject_zero_origin=True)
    if ok:
        raise FaultInjectionError(
            f"gps_invalid_measurement coordinates ({inv_lat}, {inv_lon}) are unexpectedly valid WGS-84."
        )

    records: list[dict[str, Any]] = []
    for pos in positions:
        orig_lat = _json_safe(df[lat_col].iloc[pos])
        orig_lon = _json_safe(df[lon_col].iloc[pos])
        df.iat[pos, df.columns.get_loc(lat_col)] = inv_lat
        df.iat[pos, df.columns.get_loc(lon_col)] = inv_lon
        records.append(
            {
                "row_index": pos,
                "original": {lat_col: orig_lat, lon_col: orig_lon},
                "injected": {lat_col: inv_lat, lon_col: inv_lon},
            }
        )
    return (lat_col, lon_col), records, {
        "invalid_latitude_deg": inv_lat,
        "invalid_longitude_deg": inv_lon,
    }


def _verify_imu_update_mask(
    df: pd.DataFrame,
    pos: int,
    schema_version: str,
    *,
    required_mask: int = IMU_ACCEL_GYRO_MASK,
    require_all_bits: bool = True,
    label: str = "accel/gyro",
) -> None:
    if schema_version == "legacy_v1" or "imu_fields_updated" not in df.columns:
        return
    raw_mask = df["imu_fields_updated"].iloc[pos]
    if pd.isna(raw_mask):
        raise FaultInjectionError(
            f"HIGHRES_IMU row {pos} lacks imu_fields_updated; refusing blind {label} injection."
        )
    masked = int(raw_mask) & required_mask
    ok = (masked == required_mask) if require_all_bits else (masked != 0)
    if not ok:
        raise FaultInjectionError(
            f"HIGHRES_IMU row {pos} mask={int(raw_mask)} does not mark {label} updated; refusing injection."
        )


def _apply_imu_constant_bias(
    df: pd.DataFrame,
    positions: list[int],
    dataset: TelemetryDataset,
    scenario: FaultScenarioConfig,
    *,
    allowed_axes: frozenset[str],
    default_axis: str,
    param_key: str,
) -> tuple[tuple[str, ...], list[dict[str, Any]], dict[str, Any]]:
    axis_map: dict[str, float] = dict(scenario.params.get(param_key, {}))
    if not axis_map:
        bias_val = float(scenario.params.get("bias", 0.0))
        axes = scenario.target_fields or (default_axis,)
        axis_map = {ax: bias_val for ax in axes}

    fields = _validate_target_fields(dataset, scenario, tuple(axis_map.keys()))
    for ax in fields:
        if ax not in allowed_axes:
            raise FaultInjectionError(
                f"Axis '{ax}' is not valid for fault_type '{scenario.fault_type}'; allowed={sorted(allowed_axes)}."
            )
        if not math.isfinite(float(axis_map[ax])) or float(axis_map[ax]) == 0.0:
            raise FaultInjectionError(f"Bias for '{ax}' must be finite and non-zero.")

    records: list[dict[str, Any]] = []
    for pos in positions:
        _verify_imu_update_mask(df, pos, dataset.schema_version)
        orig_map: dict[str, Any] = {}
        inj_map: dict[str, Any] = {}
        for ax in fields:
            raw_v = df[ax].iloc[pos]
            if pd.isna(raw_v) or not math.isfinite(float(raw_v)):
                raise FaultInjectionError(f"HIGHRES_IMU row {pos} field '{ax}' is missing/non-finite.")
            orig_f = float(raw_v)
            new_f = orig_f + float(axis_map[ax])
            df.iat[pos, df.columns.get_loc(ax)] = new_f
            orig_map[ax] = orig_f
            inj_map[ax] = new_f
        records.append({"row_index": pos, "original": orig_map, "injected": inj_map})

    return fields, records, {param_key: {k: float(v) for k, v in axis_map.items()}}


def _apply_imu_accel_spike(
    df: pd.DataFrame,
    positions: list[int],
    dataset: TelemetryDataset,
    scenario: FaultScenarioConfig,
) -> tuple[tuple[str, ...], list[dict[str, Any]], dict[str, Any]]:
    allowed = frozenset({"accel_x_mps2", "accel_y_mps2", "accel_z_mps2"})
    params = dict(scenario.params)
    axis = str(params.get("axis", (scenario.target_fields[0] if scenario.target_fields else "accel_z_mps2")))
    fields = _validate_target_fields(dataset, scenario, (axis,))
    if axis not in allowed:
        raise FaultInjectionError(f"Invalid accelerometer spike axis '{axis}'.")

    spike_mps2 = float(params.get("spike_mps2", 0.0))
    if not math.isfinite(spike_mps2) or spike_mps2 == 0.0:
        raise FaultInjectionError("spike_mps2 must be finite and non-zero.")

    jitter_std = float(params.get("jitter_std_mps2", 0.0))
    if not math.isfinite(jitter_std) or jitter_std < 0.0:
        raise FaultInjectionError("jitter_std_mps2 must be finite and >= 0.")

    rng = np.random.default_rng(scenario.seed if scenario.seed is not None else 0)
    records: list[dict[str, Any]] = []
    for pos in positions:
        _verify_imu_update_mask(df, pos, dataset.schema_version)
        raw_v = df[axis].iloc[pos]
        if pd.isna(raw_v) or not math.isfinite(float(raw_v)):
            raise FaultInjectionError(f"HIGHRES_IMU row {pos} field '{axis}' is missing/non-finite.")
        orig_f = float(raw_v)
        delta = spike_mps2 + (float(rng.normal(0.0, jitter_std)) if jitter_std > 0.0 else 0.0)
        new_f = orig_f + delta
        df.iat[pos, df.columns.get_loc(axis)] = new_f
        records.append(
            {
                "row_index": pos,
                "original": {axis: orig_f},
                "injected": {axis: new_f},
                "details": {"delta_mps2": delta},
            }
        )
    return fields, records, {
        "axis": axis,
        "spike_mps2": spike_mps2,
        "jitter_std_mps2": jitter_std,
    }


def _apply_baro_bias(
    df: pd.DataFrame,
    positions: list[int],
    dataset: TelemetryDataset,
    scenario: FaultScenarioConfig,
) -> tuple[tuple[str, ...], list[dict[str, Any]], dict[str, Any]]:
    if dataset.schema_version == "legacy_v1":
        raise FaultInjectionError("baro_bias requires integrity_v2/integrity_v2.1 barometer columns.")
    params = dict(scenario.params)
    bias_m = float(params.get("bias_m", 0.0))
    if not math.isfinite(bias_m) or bias_m == 0.0:
        raise FaultInjectionError("baro_bias requires finite non-zero bias_m.")
    shift_pressure_hpa = bool(params.get("shift_abs_pressure_hpa", True))
    candidate_fields = ("pressure_alt_m", "abs_pressure_hpa") if shift_pressure_hpa else ("pressure_alt_m",)
    fields = _validate_target_fields(dataset, scenario, candidate_fields)

    records: list[dict[str, Any]] = []
    for pos in positions:
        _verify_imu_update_mask(
            df, pos, dataset.schema_version, required_mask=IMU_BARO_ALT_MASK, require_all_bits=False, label="barometer"
        )
        raw_alt = df["pressure_alt_m"].iloc[pos]
        if pd.isna(raw_alt) or not math.isfinite(float(raw_alt)):
            raise FaultInjectionError(f"HIGHRES_IMU row {pos} lacks finite pressure_alt_m.")
        orig_alt = float(raw_alt)
        new_alt = orig_alt + bias_m
        df.iat[pos, df.columns.get_loc("pressure_alt_m")] = new_alt
        orig_map: dict[str, Any] = {"pressure_alt_m": orig_alt}
        inj_map: dict[str, Any] = {"pressure_alt_m": new_alt}
        if shift_pressure_hpa:
            raw_p = df["abs_pressure_hpa"].iloc[pos]
            if pd.isna(raw_p) or not math.isfinite(float(raw_p)):
                raise FaultInjectionError(f"HIGHRES_IMU row {pos} lacks finite abs_pressure_hpa.")
            orig_p = float(raw_p)
            # Linearized hydrostatic pressure lapse near sea-level/500m (~ -0.115 hPa per +1 m altitude)
            new_p = orig_p - 0.115 * bias_m
            df.iat[pos, df.columns.get_loc("abs_pressure_hpa")] = new_p
            orig_map["abs_pressure_hpa"] = orig_p
            inj_map["abs_pressure_hpa"] = new_p
        records.append({"row_index": pos, "original": orig_map, "injected": inj_map})

    return fields, records, {
        "bias_m": bias_m,
        "shift_abs_pressure_hpa": shift_pressure_hpa,
    }


def _apply_baro_freeze(
    df: pd.DataFrame,
    positions: list[int],
    dataset: TelemetryDataset,
    scenario: FaultScenarioConfig,
) -> tuple[tuple[str, ...], list[dict[str, Any]], dict[str, Any]]:
    if dataset.schema_version == "legacy_v1":
        raise FaultInjectionError("baro_freeze requires integrity_v2/integrity_v2.1 barometer columns.")
    if len(positions) < 2:
        raise FaultInjectionError("baro_freeze requires at least 2 fresh barometer rows.")
    params = dict(scenario.params)
    ref_row = int(params.get("reference_row_index", positions[0]))
    if ref_row < 0 or ref_row >= len(df):
        raise FaultInjectionError(f"reference_row_index {ref_row} out of range.")
    if str(df["message_type"].iloc[ref_row]) != "HIGHRES_IMU":
        raise FaultInjectionError(f"reference_row_index {ref_row} is not a HIGHRES_IMU row.")
    _verify_imu_update_mask(
        df, ref_row, dataset.schema_version, required_mask=IMU_BARO_ALT_MASK, require_all_bits=False, label="barometer"
    )

    raw_ref_alt = df["pressure_alt_m"].iloc[ref_row]
    if pd.isna(raw_ref_alt) or not math.isfinite(float(raw_ref_alt)):
        raise FaultInjectionError(f"Barometer freeze reference row {ref_row} lacks finite pressure_alt_m.")
    frozen_alt = float(raw_ref_alt)

    freeze_p = "abs_pressure_hpa" in df.columns and not pd.isna(df["abs_pressure_hpa"].iloc[ref_row])
    frozen_p = float(df["abs_pressure_hpa"].iloc[ref_row]) if freeze_p else None
    fields = _validate_target_fields(
        dataset, scenario, ("pressure_alt_m", "abs_pressure_hpa") if frozen_p is not None else ("pressure_alt_m",)
    )

    orig_alts: list[float] = []
    records: list[dict[str, Any]] = []
    for pos in positions:
        _verify_imu_update_mask(
            df, pos, dataset.schema_version, required_mask=IMU_BARO_ALT_MASK, require_all_bits=False, label="barometer"
        )
        raw_alt = df["pressure_alt_m"].iloc[pos]
        if pd.isna(raw_alt) or not math.isfinite(float(raw_alt)):
            raise FaultInjectionError(f"HIGHRES_IMU row {pos} lacks finite pressure_alt_m.")
        orig_alt = float(raw_alt)
        orig_alts.append(orig_alt)
        df.iat[pos, df.columns.get_loc("pressure_alt_m")] = frozen_alt
        orig_map: dict[str, Any] = {"pressure_alt_m": orig_alt}
        inj_map: dict[str, Any] = {"pressure_alt_m": frozen_alt}
        if frozen_p is not None:
            raw_p = df["abs_pressure_hpa"].iloc[pos]
            orig_p = float(raw_p) if not pd.isna(raw_p) else None
            df.iat[pos, df.columns.get_loc("abs_pressure_hpa")] = frozen_p
            orig_map["abs_pressure_hpa"] = orig_p
            inj_map["abs_pressure_hpa"] = frozen_p
        records.append({"row_index": pos, "original": orig_map, "injected": inj_map})

    min_span = float(params.get("min_altitude_span_m", 0.5))
    alt_span = max(orig_alts) - min(orig_alts)
    if alt_span < min_span:
        raise FaultInjectionError(
            f"baro_freeze source altitude span ({alt_span:.3f} m) < min_altitude_span_m ({min_span:.3f} m); "
            "freezing constant-altitude barometer produces no physical divergence."
        )

    return fields, records, {
        "reference_row_index": ref_row,
        "frozen_pressure_alt_m": frozen_alt,
        "frozen_abs_pressure_hpa": frozen_p,
        "source_altitude_span_m": alt_span,
    }


def _apply_mag_disturbance(
    df: pd.DataFrame,
    positions: list[int],
    dataset: TelemetryDataset,
    scenario: FaultScenarioConfig,
) -> tuple[tuple[str, ...], list[dict[str, Any]], dict[str, Any]]:
    if dataset.schema_version == "legacy_v1":
        raise FaultInjectionError("mag_disturbance requires integrity_v2/integrity_v2.1 magnetometer columns.")
    params = dict(scenario.params)
    bias_raw = dict(params.get("bias_gauss", {}))
    scale = float(params.get("scale", 1.0))
    noise_std = float(params.get("noise_std_gauss", 0.0))
    if not math.isfinite(scale) or scale <= 0.0:
        raise FaultInjectionError("mag_disturbance scale must be finite and > 0.")
    if not math.isfinite(noise_std) or noise_std < 0.0:
        raise FaultInjectionError("mag_disturbance noise_std_gauss must be finite and >= 0.")

    axes = ("mag_x_gauss", "mag_y_gauss", "mag_z_gauss")
    bias_map = {ax: float(bias_raw.get(ax, 0.0)) for ax in axes}
    for ax, bval in bias_map.items():
        if not math.isfinite(bval):
            raise FaultInjectionError(f"Non-finite magnetometer bias for '{ax}'.")
    if scale == 1.0 and noise_std == 0.0 and all(v == 0.0 for v in bias_map.values()):
        raise FaultInjectionError("mag_disturbance requires non-trivial bias_gauss, scale != 1.0, or noise_std_gauss > 0.")

    fields = _validate_target_fields(dataset, scenario, axes)
    rng = np.random.default_rng(scenario.seed if scenario.seed is not None else 0)
    records: list[dict[str, Any]] = []
    for pos in positions:
        _verify_imu_update_mask(
            df, pos, dataset.schema_version, required_mask=IMU_MAG_MASK, require_all_bits=False, label="magnetometer"
        )
        orig_map: dict[str, Any] = {}
        inj_map: dict[str, Any] = {}
        for ax in fields:
            raw_v = df[ax].iloc[pos]
            if pd.isna(raw_v) or not math.isfinite(float(raw_v)):
                raise FaultInjectionError(f"HIGHRES_IMU row {pos} field '{ax}' is missing/non-finite.")
            orig_f = float(raw_v)
            jitter = float(rng.normal(0.0, noise_std)) if noise_std > 0.0 else 0.0
            new_f = orig_f * scale + bias_map[ax] + jitter
            df.iat[pos, df.columns.get_loc(ax)] = new_f
            orig_map[ax] = orig_f
            inj_map[ax] = new_f
        records.append({"row_index": pos, "original": orig_map, "injected": inj_map})

    return fields, records, {
        "scale": scale,
        "bias_gauss": bias_map,
        "noise_std_gauss": noise_std,
    }


def inject_fault_scenario(
    dataset: TelemetryDataset,
    scenario: FaultScenarioConfig,
    *,
    source_sha256: str | None = None,
    alignment_config: AlignmentConfig | None = None,
) -> FaultInjectionResult:
    """Inject one controlled telemetry fault into an independent DataFrame copy."""
    if not isinstance(dataset, TelemetryDataset):
        raise TypeError(f"Expected TelemetryDataset, got {type(dataset).__name__}")
    if not isinstance(scenario, FaultScenarioConfig):
        raise TypeError(f"Expected FaultScenarioConfig, got {type(scenario).__name__}")

    align_cfg = alignment_config if alignment_config is not None else AlignmentConfig()
    positions, host_ns_list = _resolve_target_positions(dataset, scenario, align_cfg)

    df_copy = dataset.dataframe.copy(deep=True)
    schema_version = dataset.schema_version

    if scenario.fault_type == "gps_constant_offset":
        fields, row_records, norm_params = _apply_gps_constant_offset(
            df_copy, positions, scenario, schema_version
        )
    elif scenario.fault_type == "gps_gradual_drift":
        fields, row_records, norm_params = _apply_gps_gradual_drift(
            df_copy, positions, host_ns_list, scenario, schema_version
        )
    elif scenario.fault_type == "gps_position_freeze":
        fields, row_records, norm_params = _apply_gps_position_freeze(
            df_copy, positions, scenario, schema_version
        )
    elif scenario.fault_type == "gps_missing_data":
        fields, row_records, norm_params = _apply_gps_missing_data(
            df_copy, positions, dataset, scenario
        )
    elif scenario.fault_type == "gps_invalid_measurement":
        fields, row_records, norm_params = _apply_gps_invalid_measurement(
            df_copy, positions, scenario, schema_version
        )
    elif scenario.fault_type == "imu_accel_bias":
        fields, row_records, norm_params = _apply_imu_constant_bias(
            df_copy,
            positions,
            dataset,
            scenario,
            allowed_axes=frozenset({"accel_x_mps2", "accel_y_mps2", "accel_z_mps2"}),
            default_axis="accel_z_mps2",
            param_key="axis_biases_mps2",
        )
    elif scenario.fault_type == "imu_accel_spike":
        fields, row_records, norm_params = _apply_imu_accel_spike(
            df_copy, positions, dataset, scenario
        )
    elif scenario.fault_type == "imu_gyro_bias":
        fields, row_records, norm_params = _apply_imu_constant_bias(
            df_copy,
            positions,
            dataset,
            scenario,
            allowed_axes=frozenset({"gyro_x_rad_s", "gyro_y_rad_s", "gyro_z_rad_s"}),
            default_axis="gyro_z_rad_s",
            param_key="axis_biases_rad_s",
        )
    elif scenario.fault_type == "baro_bias":
        fields, row_records, norm_params = _apply_baro_bias(
            df_copy, positions, dataset, scenario
        )
    elif scenario.fault_type == "baro_freeze":
        fields, row_records, norm_params = _apply_baro_freeze(
            df_copy, positions, dataset, scenario
        )
    elif scenario.fault_type == "mag_disturbance":
        fields, row_records, norm_params = _apply_mag_disturbance(
            df_copy, positions, dataset, scenario
        )
    else:
        raise FaultInjectionError(f"Unsupported fault_type '{scenario.fault_type}'.")

    src_hash = (
        source_sha256
        if source_sha256 is not None
        else (
            compute_file_sha256(dataset.source_path)
            if dataset.source_path.exists()
            else "in_memory_source"
        )
    )

    first_pos = positions[0]
    last_pos = positions[-1]
    start_utc = _json_safe(df_copy["received_at_utc"].iloc[first_pos])
    end_utc = _json_safe(df_copy["received_at_utc"].iloc[last_pos])
    start_mono = _json_safe(host_ns_list[first_pos])
    end_mono = _json_safe(host_ns_list[last_pos])

    for rec in row_records:
        pos = rec["row_index"]
        rec["received_at_utc"] = _json_safe(df_copy["received_at_utc"].iloc[pos])
        rec["received_mono_ns"] = _json_safe(host_ns_list[pos])

    expected_groups = (
        list(scenario.expected_affected_feature_groups)
        if scenario.expected_affected_feature_groups
        else list(_DEFAULT_EXPECTED_GROUPS[scenario.fault_type])
    )
    limitations = (
        list(scenario.limitations)
        if scenario.limitations
        else list(_SCENARIO_DEFAULT_LIMITATIONS[scenario.fault_type])
    )

    manifest: dict[str, Any] = {
        "scenario_id": scenario.scenario_id,
        "scenario_name": scenario.scenario_name,
        "description": scenario.description,
        "evaluation_group": scenario.evaluation_group,
        "schema_version": schema_version,
        "source_dataset_path": str(dataset.source_path),
        "source_dataset_sha256": src_hash,
        "generated_dataset_path": None,
        "generated_dataset_sha256": None,
        "seed": scenario.seed,
        "fault_type": scenario.fault_type,
        "start_row_index": int(first_pos),
        "end_row_index": int(last_pos),
        "requested_start_row": int(scenario.start_row),
        "requested_end_row": int(scenario.end_row),
        "start_timestamp_utc": start_utc,
        "end_timestamp_utc": end_utc,
        "start_timestamp_mono_ns": start_mono,
        "end_timestamp_mono_ns": end_mono,
        "modified_message_type": scenario.target_message_type,
        "modified_fields": list(fields),
        "modified_row_count": len(positions),
        "modified_row_indices": positions,
        "parameters": _json_safe(norm_params),
        "expected_affected_feature_groups": expected_groups,
        "limitations": limitations,
        "row_modifications": row_records,
    }

    return FaultInjectionResult(
        scenario=scenario,
        dataset=_clone_dataset(dataset, df_copy),
        manifest=manifest,
        source_sha256=src_hash,
    )


def inject_fault_scenarios(
    dataset: TelemetryDataset,
    scenarios: Sequence[FaultScenarioConfig],
    *,
    allow_overlaps: bool = False,
    source_sha256: str | None = None,
    alignment_config: AlignmentConfig | None = None,
    combined_scenario_id: str | None = None,
    combined_scenario_name: str | None = None,
    combined_description: str | None = None,
    combined_fault_type: str = "multi_sensor",
    evaluation_group: str = "heldout_unseen_fault",
) -> FaultInjectionResult:
    """Apply multiple non-overlapping scenarios sequentially when explicitly combined."""
    if not scenarios:
        raise FaultInjectionError("scenarios sequence cannot be empty.")

    if not allow_overlaps and len(scenarios) > 1:
        align_cfg = alignment_config if alignment_config is not None else AlignmentConfig()
        claimed: dict[str, set[int]] = {}
        for sc in scenarios:
            pos_list, _ = _resolve_target_positions(dataset, sc, align_cfg)
            msg_claimed = claimed.setdefault(sc.target_message_type, set())
            overlap = msg_claimed.intersection(pos_list)
            if overlap:
                raise FaultInjectionError(
                    f"Overlapping fault scenarios on '{sc.target_message_type}' "
                    f"(first overlapping row {min(overlap)})."
                )
            msg_claimed.update(pos_list)

    current = dataset
    manifests: list[dict[str, Any]] = []
    src_hash = (
        source_sha256
        if source_sha256 is not None
        else (
            compute_file_sha256(dataset.source_path)
            if dataset.source_path.exists()
            else "in_memory_source"
        )
    )
    for sc in scenarios:
        res = inject_fault_scenario(
            current,
            sc,
            source_sha256=src_hash,
            alignment_config=alignment_config,
        )
        current = res.dataset
        manifests.append(res.manifest)

    all_rows = sorted({int(r) for m in manifests for r in m["modified_row_indices"]})
    all_fields = tuple(dict.fromkeys(f for m in manifests for f in m["modified_fields"]))
    all_msg_types = tuple(dict.fromkeys(str(m["modified_message_type"]) for m in manifests))
    start_ts = min(int(m["start_timestamp_mono_ns"]) for m in manifests if m.get("start_timestamp_mono_ns") is not None)
    end_ts = max(int(m["end_timestamp_mono_ns"]) for m in manifests if m.get("end_timestamp_mono_ns") is not None)
    comb_id = combined_scenario_id or scenarios[0].scenario_id

    combined_manifest: dict[str, Any] = {
        "combined": True,
        "scenario_count": len(manifests),
        "scenario_id": comb_id,
        "scenario_name": combined_scenario_name or scenarios[0].scenario_name,
        "description": combined_description or scenarios[0].description,
        "evaluation_group": evaluation_group,
        "schema_version": dataset.schema_version,
        "source_dataset_path": str(dataset.source_path),
        "source_dataset_sha256": src_hash,
        "generated_dataset_path": None,
        "generated_dataset_sha256": None,
        "fault_type": combined_fault_type,
        "component_fault_types": [str(m["fault_type"]) for m in manifests],
        "start_row_index": int(min(all_rows)),
        "end_row_index": int(max(all_rows)),
        "start_timestamp_mono_ns": int(start_ts),
        "end_timestamp_mono_ns": int(end_ts),
        "modified_message_type": "+".join(all_msg_types),
        "modified_fields": list(all_fields),
        "modified_row_count": len(all_rows),
        "modified_row_indices": all_rows,
        "limitations": [lim for m in manifests for lim in m.get("limitations", ())],
        "scenarios": manifests,
    }
    return FaultInjectionResult(
        scenario=scenarios[0],
        dataset=current,
        manifest=combined_manifest,
        source_sha256=src_hash,
    )


def save_injected_experiment(
    result: FaultInjectionResult,
    output_dir: str | os.PathLike[str],
    *,
    overwrite: bool = False,
) -> FaultInjectionResult:
    """Write generated scenario CSV and deterministic manifest JSON under output_dir."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    sc_id = str(result.manifest.get("scenario_id") or result.scenario.scenario_id)
    csv_path = out_dir / f"{sc_id}.csv"
    manifest_path = out_dir / f"{sc_id}.manifest.json"

    if not overwrite and (csv_path.exists() or manifest_path.exists()):
        raise FaultInjectionError(
            f"Refusing to overwrite existing experiment artifact in {out_dir} for '{sc_id}'."
        )

    # Refuse writing back onto the protected source dataset path.
    if result.dataset.source_path.exists() and csv_path.resolve() == result.dataset.source_path.resolve():
        raise FaultInjectionError("Output path cannot match immutable source dataset path.")

    result.dataset.dataframe.to_csv(csv_path, index=False)
    gen_hash = compute_file_sha256(csv_path)

    manifest_out = dict(result.manifest)
    manifest_out["generated_dataset_path"] = str(csv_path)
    manifest_out["generated_dataset_sha256"] = gen_hash

    manifest_json = json.dumps(_json_safe(manifest_out), indent=2, allow_nan=False)
    manifest_path.write_text(manifest_json + "\n", encoding="utf-8")

    return FaultInjectionResult(
        scenario=result.scenario,
        dataset=result.dataset,
        manifest=manifest_out,
        source_sha256=result.source_sha256,
        generated_sha256=gen_hash,
        generated_csv_path=csv_path,
        manifest_path=manifest_path,
    )


def _summarize_interval_values(series: pd.Series, mask: pd.Series) -> dict[str, Any]:
    sub = pd.to_numeric(series[mask], errors="coerce").dropna().to_numpy(dtype="float64")
    if len(sub) == 0:
        return {"count": 0, "min": None, "median": None, "mean": None, "p95": None, "max": None}
    return {
        "count": int(len(sub)),
        "min": float(np.min(sub)),
        "median": float(np.median(sub)),
        "mean": float(np.mean(sub)),
        "p95": float(np.percentile(sub, 95)),
        "max": float(np.max(sub)),
    }


def evaluate_scenario_feature_response(
    baseline_dataset: TelemetryDataset,
    injected_result: FaultInjectionResult,
    *,
    multisensor_config: MultiSensorFeatureConfig | None = None,
    nav_config: NavigationFeatureConfig | None = None,
    baseline_m36: Any | None = None,
    baseline_m33: Any | None = None,
) -> dict[str, Any]:
    """Compare M3.6 + M3.3.3 feature responses of an injected scenario against baseline control."""
    manifest = injected_result.manifest
    start_row = int(manifest["start_row_index"])
    end_row = int(manifest["end_row_index"])
    target_msg = str(manifest["modified_message_type"])
    injected_rows = set(int(r) for r in manifest["modified_row_indices"])

    base_m36 = (
        baseline_m36
        if baseline_m36 is not None
        else extract_multisensor_features(baseline_dataset, multisensor_config)
    )
    inj_m36 = extract_multisensor_features(injected_result.dataset, multisensor_config)

    base_m33 = (
        baseline_m33
        if baseline_m33 is not None
        else extract_gps_consistency_features(baseline_dataset, nav_config)
    )
    inj_m33 = extract_gps_consistency_features(injected_result.dataset, nav_config)

    def _window_masks(frame: pd.DataFrame) -> tuple[pd.Series, pd.Series, pd.Series]:
        ref_idx = pd.to_numeric(frame["ref_row_index"], errors="coerce")
        in_win = ref_idx.isin(injected_rows)
        pre_win = ref_idx < start_row
        post_win = ref_idx > end_row
        return pre_win, in_win, post_win

    def _compare_numeric_delta(
        base_df: pd.DataFrame, inj_df: pd.DataFrame, col: str, in_mask: pd.Series, post_mask: pd.Series
    ) -> dict[str, Any]:
        # Align strictly on positional index length; for GPS missing data where aligned rows shrink,
        # align on ref_row_index so same-row comparisons remain exact.
        b_map = base_df.set_index("ref_row_index")[col]
        i_map = inj_df.set_index("ref_row_index")[col]
        common = b_map.index.intersection(i_map.index)
        b_vals = pd.to_numeric(b_map.loc[common], errors="coerce")
        i_vals = pd.to_numeric(i_map.loc[common], errors="coerce")
        diff = (i_vals - b_vals).dropna()

        in_refs = set(inj_df.loc[in_mask, "ref_row_index"].dropna().astype(int).tolist())
        post_refs = set(inj_df.loc[post_mask, "ref_row_index"].dropna().astype(int).tolist())

        in_diff = diff[diff.index.isin(in_refs)].abs()
        post_diff = diff[diff.index.isin(post_refs)].abs()
        return {
            "in_window_stats": _summarize_interval_values(inj_df[col], in_mask),
            "baseline_window_stats": _summarize_interval_values(
                base_df[col], base_df["ref_row_index"].isin(injected_rows)
            ),
            "post_window_stats": _summarize_interval_values(inj_df[col], post_mask),
            "max_abs_delta_in_window": float(in_diff.max()) if len(in_diff) else 0.0,
            "mean_abs_delta_in_window": float(in_diff.mean()) if len(in_diff) else 0.0,
            "max_abs_delta_post_window": float(post_diff.max()) if len(post_diff) else 0.0,
        }

    imu_pre, imu_in, imu_post = _window_masks(inj_m36.imu_features_frame)
    nav_pre, nav_in, nav_post = _window_masks(inj_m36.nav_features_frame)
    m33_pre, m33_in, m33_post = _window_masks(inj_m33.features_frame)

    m36_imu_deltas = {
        col: _compare_numeric_delta(
            base_m36.imu_features_frame, inj_m36.imu_features_frame, col, imu_in, imu_post
        )
        for col in (
            "accel_norm_mps2",
            "ned_specific_force_vert_residual_mps2",
            "gyro_norm_rad_s",
            "gyro_vs_att_rate_vector_diff_rad_s",
        )
    }
    m36_nav_deltas = {
        col: _compare_numeric_delta(
            base_m36.nav_features_frame, inj_m36.nav_features_frame, col, nav_in, nav_post
        )
        for col in (
            "gps_vs_gpos_speed_diff_mps",
            "gps_vs_local_speed_diff_mps",
            "gps_course_vs_vel_track_diff_deg",
            "gps_vs_gpos_alt_diff_m",
            "est_max_innovation_ratio",
        )
    }
    m33_deltas = {
        "horizontal_residual_m": _compare_numeric_delta(
            base_m33.features_frame, inj_m33.features_frame, "horizontal_residual_m", m33_in, m33_post
        ),
        "host_residual_rate_mps": _compare_numeric_delta(
            base_m33.features_frame, inj_m33.features_frame, "host_residual_rate_mps", m33_in, m33_post
        ),
    }

    return {
        "scenario_id": manifest["scenario_id"],
        "fault_type": manifest["fault_type"],
        "target_message_type": target_msg,
        "modified_row_count": manifest["modified_row_count"],
        "start_row_index": start_row,
        "end_row_index": end_row,
        "m36_imu_status_baseline": base_m36.summary["imu_features"]["status_distributions"],
        "m36_imu_status_injected": inj_m36.summary["imu_features"]["status_distributions"],
        "m36_nav_status_baseline": base_m36.summary["nav_features"]["status_distributions"],
        "m36_nav_status_injected": inj_m36.summary["nav_features"]["status_distributions"],
        "m36_nav_aligned_baseline": base_m36.summary["nav_features"]["nav_rows_aligned"],
        "m36_nav_aligned_injected": inj_m36.summary["nav_features"]["nav_rows_aligned"],
        "m36_nav_excluded_invalid_gps_injected": inj_m36.summary["nav_alignment_diagnostics"][
            "excluded_invalid_gps_rows"
        ],
        "m33_consistency_baseline": base_m33.summary["consistency_indicator_counts"],
        "m33_consistency_injected": inj_m33.summary["consistency_indicator_counts"],
        "m33_excluded_invalid_coords_injected": inj_m33.summary[
            "excluded_invalid_coordinate_pairs"
        ],
        "m36_imu_feature_responses": m36_imu_deltas,
        "m36_nav_feature_responses": m36_nav_deltas,
        "m33_feature_responses": m33_deltas,
    }


def build_standard_m37_scenarios(dataset: TelemetryDataset) -> list[FaultScenarioConfig]:
    """Construct the 8 isolated Stage-A benchmark fault scenarios inside Run01 cruise flight."""
    df = dataset.dataframe
    msg_col = df["message_type"].to_numpy()
    mono_col = pd.to_numeric(df["received_mono_ns"], errors="coerce").to_numpy(dtype="float64")
    rel_alt_col = pd.to_numeric(df["gpos_relative_altitude_m"], errors="coerce").to_numpy(
        dtype="float64"
    )

    airborne_ts = [
        int(mono_col[pos])
        for pos in range(len(df))
        if msg_col[pos] == "GLOBAL_POSITION_INT"
        and math.isfinite(rel_alt_col[pos])
        and rel_alt_col[pos] >= 14.0
        and math.isfinite(mono_col[pos])
    ]
    if not airborne_ts:
        raise FaultInjectionError(
            "Dataset has no sustained cruise rows (>= 14 m AGL) for standard scenarios."
        )

    t_cruise_start = airborne_ts[0] + 15_000_000_000
    t_cruise_end = airborne_ts[-1] - 15_000_000_000
    cruise_gps_pos = [
        pos
        for pos in range(len(df))
        if msg_col[pos] == "GPS_RAW_INT"
        and math.isfinite(mono_col[pos])
        and t_cruise_start <= int(mono_col[pos]) <= t_cruise_end
    ]
    cruise_imu_pos = [
        pos
        for pos in range(len(df))
        if msg_col[pos] == "HIGHRES_IMU"
        and math.isfinite(mono_col[pos])
        and t_cruise_start <= int(mono_col[pos]) <= t_cruise_end
    ]
    if len(cruise_gps_pos) < 3600 or len(cruise_imu_pos) < 4200:
        raise FaultInjectionError("Insufficient cruise window samples to place 8 standard scenarios.")

    def _gps_span(offset_idx: int, count: int) -> tuple[int, int]:
        return int(cruise_gps_pos[offset_idx]), int(cruise_gps_pos[offset_idx + count - 1])

    def _imu_span(offset_idx: int, count: int) -> tuple[int, int]:
        return int(cruise_imu_pos[offset_idx]), int(cruise_imu_pos[offset_idx + count - 1])

    # Place distinct non-overlapping cruise intervals across ~180 s cruise flight (~31 Hz GPS, ~50 Hz IMU)
    s_a = _gps_span(200, 625)    # ~20 s GPS constant 25 m NE offset
    s_b = _gps_span(1000, 940)   # ~30 s GPS gradual drift 0 -> 40 m North
    s_c = _gps_span(2100, 625)   # ~20 s GPS position freeze
    s_d = _gps_span(2900, 315)   # ~10 s GPS missing data
    s_e = _gps_span(3400, 160)   # ~5 s GPS invalid WGS-84 measurement

    s_f = _imu_span(500, 1000)   # ~20 s IMU Z-axis accelerometer bias (+1.5 m/s^2)
    s_g = _imu_span(2000, 25)    # ~0.5 s IMU Z-axis accelerometer spike (+12.0 m/s^2)
    s_h = _imu_span(3000, 1000)  # ~20 s IMU Z-axis gyro bias (+0.25 rad/s)

    return [
        FaultScenarioConfig(
            scenario_id="m3_7_A_gps_constant_offset",
            scenario_name="Scenario A: GPS Constant Position Offset (25 m East)",
            description="Injects a constant +25.0 m East horizontal offset into GPS_RAW_INT during cruise while preserving EKF2 fused outputs and timestamps.",
            fault_type="gps_constant_offset",
            start_row=s_a[0],
            end_row=s_a[1],
            seed=42,
            params={"offset_north_m": 0.0, "offset_east_m": 25.0},
        ),
        FaultScenarioConfig(
            scenario_id="m3_7_B_gps_gradual_drift",
            scenario_name="Scenario B: Gradual GPS Position Drift (0 to 40 m North)",
            description="Injects a deterministic linear horizontal drift from 0.0 m to 40.0 m North on GPS_RAW_INT over ~30 s of cruise.",
            fault_type="gps_gradual_drift",
            start_row=s_b[0],
            end_row=s_b[1],
            seed=42,
            params={
                "start_north_m": 0.0,
                "start_east_m": 0.0,
                "end_north_m": 40.0,
                "end_east_m": 0.0,
            },
        ),
        FaultScenarioConfig(
            scenario_id="m3_7_C_gps_position_freeze",
            scenario_name="Scenario C: GPS Position Freeze (~20 s)",
            description="Freezes GPS_RAW_INT latitude and longitude at the first valid sample in the cruise window over ~20 s while the UAV flies the box trajectory.",
            fault_type="gps_position_freeze",
            start_row=s_c[0],
            end_row=s_c[1],
            seed=42,
        ),
        FaultScenarioConfig(
            scenario_id="m3_7_D_gps_missing_data",
            scenario_name="Scenario D: Controlled Missing GPS Interval (~10 s)",
            description="Replaces GPS_RAW_INT coordinates, altitude, speed, course, and validity flag with schema-compatible missing values while retaining timestamps and rows.",
            fault_type="gps_missing_data",
            start_row=s_d[0],
            end_row=s_d[1],
            seed=42,
        ),
        FaultScenarioConfig(
            scenario_id="m3_7_E_gps_invalid_measurement",
            scenario_name="Scenario E: Invalid GPS Coordinate Injection (~5 s)",
            description="Injects schema-valid finite out-of-range WGS-84 coordinates (95.0 deg lat, 185.0 deg lon) into GPS_RAW_INT to test coordinate validation.",
            fault_type="gps_invalid_measurement",
            start_row=s_e[0],
            end_row=s_e[1],
            seed=42,
            params={"invalid_latitude_deg": 95.0, "invalid_longitude_deg": 185.0},
        ),
        FaultScenarioConfig(
            scenario_id="m3_7_F_imu_accel_bias",
            scenario_name="Scenario F: IMU Accelerometer Constant Bias (+1.5 m/s^2 on Z)",
            description="Adds +1.5 m/s^2 constant bias on HIGHRES_IMU.accel_z_mps2 for ~20 s while preserving imu_fields_updated masks and ATTITUDE.",
            fault_type="imu_accel_bias",
            start_row=s_f[0],
            end_row=s_f[1],
            seed=42,
            params={"axis_biases_mps2": {"accel_z_mps2": 1.5}},
        ),
        FaultScenarioConfig(
            scenario_id="m3_7_G_imu_accel_spike",
            scenario_name="Scenario G: IMU Accelerometer Short-Duration Spike (+12.0 m/s^2 on Z)",
            description="Injects a +12.0 m/s^2 transient spike on HIGHRES_IMU.accel_z_mps2 over ~0.5 s while preserving unrelated axes and masks.",
            fault_type="imu_accel_spike",
            start_row=s_g[0],
            end_row=s_g[1],
            seed=42,
            params={"axis": "accel_z_mps2", "spike_mps2": 12.0, "jitter_std_mps2": 0.0},
        ),
        FaultScenarioConfig(
            scenario_id="m3_7_H_imu_gyro_bias",
            scenario_name="Scenario H: IMU Gyroscope Constant Bias (+0.25 rad/s on yaw Z)",
            description="Adds +0.25 rad/s constant bias on HIGHRES_IMU.gyro_z_rad_s for ~20 s while preserving imu_fields_updated masks and ATTITUDE rates.",
            fault_type="imu_gyro_bias",
            start_row=s_h[0],
            end_row=s_h[1],
            seed=42,
            params={"axis_biases_rad_s": {"gyro_z_rad_s": 0.25}},
        ),
    ]


def validate_source_dataset_for_injection(
    dataset: TelemetryDataset,
    *,
    min_duration_s: float = 120.0,
) -> float:
    """Verify source dataset schema, finite monotonic host clock, and minimum duration."""
    if dataset.schema_version != "integrity_v2.1" or len(dataset.schema_profile.columns) != 86:
        raise FaultInjectionError(
            f"Expected integrity_v2.1 (86 cols); got {dataset.schema_version!r} ({len(dataset.schema_profile.columns)} cols)."
        )
    df = dataset.dataframe
    mono = pd.to_numeric(df["received_mono_ns"], errors="coerce")
    if mono.isna().any() or len(mono) < 2:
        raise FaultInjectionError("Source dataset has missing or insufficient received_mono_ns timestamps.")
    arr = mono.to_numpy(dtype="int64")
    if (np.diff(arr) < 0).any():
        raise FaultInjectionError("Source dataset has out-of-order received_mono_ns timestamps.")
    dur_s = float(arr[-1] - arr[0]) / 1e9
    if dur_s < min_duration_s:
        raise FaultInjectionError(
            f"Source dataset duration {dur_s:.2f} s < required minimum {min_duration_s:.2f} s."
        )
    return dur_s


def verify_injection_integrity(
    source_dataset: TelemetryDataset,
    injected_result: FaultInjectionResult,
) -> dict[str, Any]:
    """Verify immutable columns, schema, unrelated rows/fields, and intended signal change."""
    src_df = source_dataset.dataframe
    inj_df = injected_result.dataset.dataframe
    manifest = injected_result.manifest

    if injected_result.dataset.schema_version != source_dataset.schema_version:
        raise FaultInjectionError("Injected dataset altered schema_version.")
    if list(inj_df.columns) != list(src_df.columns) or len(inj_df) != len(src_df):
        raise FaultInjectionError("Injected dataset altered columns or row count.")

    immutable_cols = (
        "received_at_utc", "received_mono_ns", "message_type",
        "src_system", "src_component", "time_usec", "time_usec_domain",
        "time_boot_ms", "imu_fields_updated",
    )
    for col in immutable_cols:
        if col in src_df.columns and not src_df[col].equals(inj_df[col]):
            raise FaultInjectionError(f"Immutable column '{col}' was modified.")

    mod_rows = sorted({int(r) for r in manifest["modified_row_indices"]})
    mod_fields = set(manifest["modified_fields"])
    other_mask = np.ones(len(src_df), dtype=bool)
    other_mask[mod_rows] = False

    # Check every non-modified column across ALL rows, and modified columns outside mod_rows
    for col in src_df.columns:
        if col not in mod_fields:
            if not src_df[col].equals(inj_df[col]):
                raise FaultInjectionError(f"Unrelated column '{col}' changed unexpectedly.")
        elif other_mask.any():
            if not src_df.loc[other_mask, col].equals(inj_df.loc[other_mask, col]):
                raise FaultInjectionError(f"Column '{col}' modified outside injected row interval.")

    # Confirm intended target fields actually changed inside the target window
    changed_rows = 0
    for col in mod_fields:
        sub_s = src_df.iloc[mod_rows][col]
        sub_i = inj_df.iloc[mod_rows][col]
        # Treat NA == NA as unchanged; value != value or NA flip as changed
        neq = (sub_s.isna() != sub_i.isna()) | ((~sub_s.isna()) & (~sub_i.isna()) & (sub_s.astype(str) != sub_i.astype(str)))
        changed_rows = max(changed_rows, int(neq.sum()))
    if changed_rows == 0:
        raise FaultInjectionError(
            f"Injection '{manifest.get('scenario_id')}' produced zero signal changes in target fields {sorted(mod_fields)}."
        )

    return {
        "schema_preserved": True,
        "timestamps_and_source_preserved": True,
        "unrelated_signals_preserved": True,
        "changed_target_rows_max": changed_rows,
        "modified_row_count": len(mod_rows),
    }


def _find_flight_window_positions(
    dataset: TelemetryDataset,
    *,
    min_cruise_alt_m: float,
    include_climb_start_alt_m: float | None = None,
) -> tuple[list[int], list[int], list[int]]:
    """Return (cruise_gps_rows, cruise_imu_rows, climb_imu_rows) with safe buffers."""
    df = dataset.dataframe
    msg = df["message_type"].to_numpy()
    mono = pd.to_numeric(df["received_mono_ns"], errors="coerce").to_numpy(dtype="float64")
    alt = pd.to_numeric(df["gpos_relative_altitude_m"], errors="coerce").to_numpy(dtype="float64")

    cruise_ts = [
        int(mono[p])
        for p in range(len(df))
        if msg[p] == "GLOBAL_POSITION_INT" and math.isfinite(alt[p]) and alt[p] >= min_cruise_alt_m and math.isfinite(mono[p])
    ]
    if not cruise_ts:
        raise FaultInjectionError(f"No cruise telemetry found with gpos_relative_altitude_m >= {min_cruise_alt_m} m.")

    t0 = cruise_ts[0] + 10_000_000_000
    t1 = cruise_ts[-1] - 10_000_000_000
    if t1 <= t0:
        raise FaultInjectionError("Cruise duration insufficient after +/-10 s safety margins.")

    cruise_gps = [p for p in range(len(df)) if msg[p] == "GPS_RAW_INT" and math.isfinite(mono[p]) and t0 <= int(mono[p]) <= t1]
    cruise_imu = [p for p in range(len(df)) if msg[p] == "HIGHRES_IMU" and math.isfinite(mono[p]) and t0 <= int(mono[p]) <= t1]

    climb_imu: list[int] = []
    if include_climb_start_alt_m is not None:
        climb_ts = [
            int(mono[p])
            for p in range(len(df))
            if msg[p] == "GLOBAL_POSITION_INT" and math.isfinite(alt[p]) and alt[p] >= include_climb_start_alt_m and math.isfinite(mono[p])
        ]
        if climb_ts:
            tc0 = climb_ts[0]
            tc1 = tc0 + 25_000_000_000
            climb_imu = [p for p in range(len(df)) if msg[p] == "HIGHRES_IMU" and math.isfinite(mono[p]) and tc0 <= int(mono[p]) <= tc1]

    return cruise_gps, cruise_imu, climb_imu


def build_m392_heldout_scenarios(
    run02_dataset: TelemetryDataset,
    run03_dataset: TelemetryDataset,
) -> tuple[
    list[tuple[TelemetryDataset, FaultScenarioConfig]],
    list[tuple[TelemetryDataset, tuple[FaultScenarioConfig, ...], dict[str, Any]]],
    list[tuple[TelemetryDataset, FaultScenarioConfig]],
]:
    """Construct the M3.9.2 independent held-out Group A & Group B scenario specifications."""
    validate_source_dataset_for_injection(run02_dataset, min_duration_s=120.0)
    validate_source_dataset_for_injection(run03_dataset, min_duration_s=120.0)

    r2_gps, r2_imu, _ = _find_flight_window_positions(run02_dataset, min_cruise_alt_m=9.0)
    r3_gps, r3_imu, r3_climb_imu = _find_flight_window_positions(
        run03_dataset, min_cruise_alt_m=24.0, include_climb_start_alt_m=2.0
    )
    if len(r2_gps) < 3500 or len(r2_imu) < 6000:
        raise FaultInjectionError("Insufficient Run02 cruise samples for M3.9.2 placement.")
    if len(r3_gps) < 3500 or len(r3_imu) < 6000 or len(r3_climb_imu) < 800:
        raise FaultInjectionError("Insufficient Run03 cruise/climb samples for M3.9.2 placement.")

    # Match GPS & HIGHRES_IMU start/end rows chronologically by monotonic timestamp for concurrent faults
    def _concurrent_pair(
        ds: TelemetryDataset,
        gps_list: list[int],
        imu_list: list[int],
        gps_offset: int,
        duration_s: float,
    ) -> tuple[tuple[int, int], tuple[int, int]]:
        mono = ds.dataframe["received_mono_ns"]
        t_start = int(mono.iloc[gps_list[gps_offset]])
        t_end = t_start + int(duration_s * 1e9)
        g_rows = [p for p in gps_list if t_start <= int(mono.iloc[p]) <= t_end]
        i_rows = [p for p in imu_list if t_start <= int(mono.iloc[p]) <= t_end]
        if len(g_rows) < 5 or len(i_rows) < 20:
            raise FaultInjectionError("Failed to find concurrent GPS + IMU rows.")
        return (g_rows[0], g_rows[-1]), (i_rows[0], i_rows[-1])

    # Group A: Previously unseen fault types (4 single + 2 combined)
    a1_span = (r2_imu[400], r2_imu[1399])  # ~20 s Run02 baro bias
    a2_span = (r3_climb_imu[0], r3_climb_imu[min(len(r3_climb_imu) - 1, 999)])  # ~20 s Run03 baro freeze across climb
    a3_span = (r2_imu[2000], r2_imu[2999])  # ~20 s Run02 mag disturbance high norm
    a4_span = (r3_imu[1200], r3_imu[2199])  # ~20 s Run03 mag disturbance low norm

    a5_gps, a5_baro = _concurrent_pair(run02_dataset, r2_gps, r2_imu, 1200, 20.0)
    a6_gps, a6_acc = _concurrent_pair(run03_dataset, r3_gps, r3_imu, 1100, 25.0)

    group_a_single: list[tuple[TelemetryDataset, FaultScenarioConfig]] = [
        (
            run02_dataset,
            FaultScenarioConfig(
                scenario_id="m3_9_2_A1_run02_baro_bias",
                scenario_name="M3.9.2 A1: Run02 Barometer Altitude Bias (+7.5 m)",
                description="Previously unseen barometer bias (+7.5 m altitude shift & hydrostatic pressure shift) on fresh Run02 cruise updates.",
                fault_type="baro_bias",
                start_row=a1_span[0],
                end_row=a1_span[1],
                seed=101,
                params={"bias_m": 7.5},
                evaluation_group="heldout_unseen_fault",
            ),
        ),
        (
            run03_dataset,
            FaultScenarioConfig(
                scenario_id="m3_9_2_A2_run03_baro_freeze",
                scenario_name="M3.9.2 A2: Run03 Barometer Freeze During Climb",
                description="Previously unseen barometer freeze holding early-climb pressure_alt_m & abs_pressure_hpa fixed across 2->25 m Run03 climb.",
                fault_type="baro_freeze",
                start_row=a2_span[0],
                end_row=a2_span[1],
                seed=102,
                params={"min_altitude_span_m": 5.0},
                evaluation_group="heldout_unseen_fault",
            ),
        ),
        (
            run02_dataset,
            FaultScenarioConfig(
                scenario_id="m3_9_2_A3_run02_mag_disturbance",
                scenario_name="M3.9.2 A3: Run02 Magnetometer High-Norm Disturbance",
                description="Previously unseen magnetometer vector disturbance (+0.55, +0.45, +0.40 G + noise) pushing field norm above 0.75 G.",
                fault_type="mag_disturbance",
                start_row=a3_span[0],
                end_row=a3_span[1],
                seed=103,
                params={"bias_gauss": {"mag_x_gauss": 0.55, "mag_y_gauss": 0.45, "mag_z_gauss": 0.40}, "noise_std_gauss": 0.02},
                evaluation_group="heldout_unseen_fault",
            ),
        ),
        (
            run03_dataset,
            FaultScenarioConfig(
                scenario_id="m3_9_2_A4_run03_mag_disturbance_drop",
                scenario_name="M3.9.2 A4: Run03 Magnetometer Attenuation Disturbance",
                description="Previously unseen magnetometer field attenuation (0.25x scale + noise) pulling field norm below 0.20 G.",
                fault_type="mag_disturbance",
                start_row=a4_span[0],
                end_row=a4_span[1],
                seed=104,
                params={"scale": 0.25, "noise_std_gauss": 0.005},
                evaluation_group="heldout_unseen_fault",
            ),
        ),
    ]

    group_a_combined: list[tuple[TelemetryDataset, tuple[FaultScenarioConfig, ...], dict[str, Any]]] = [
        (
            run02_dataset,
            (
                FaultScenarioConfig(
                    scenario_id="m3_9_2_A5_run02_gps_plus_baro__gps",
                    scenario_name="M3.9.2 A5 GPS Component (-20 m West)",
                    description="GPS -20.0 m West component of concurrent GPS+Baro scenario on Run02.",
                    fault_type="gps_constant_offset",
                    start_row=a5_gps[0],
                    end_row=a5_gps[1],
                    seed=105,
                    params={"offset_north_m": 0.0, "offset_east_m": -20.0},
                    evaluation_group="heldout_unseen_fault",
                ),
                FaultScenarioConfig(
                    scenario_id="m3_9_2_A5_run02_gps_plus_baro__baro",
                    scenario_name="M3.9.2 A5 Barometer Component (+7.5 m)",
                    description="Barometer +7.5 m bias component of concurrent GPS+Baro scenario on Run02.",
                    fault_type="baro_bias",
                    start_row=a5_baro[0],
                    end_row=a5_baro[1],
                    seed=105,
                    params={"bias_m": 7.5},
                    evaluation_group="heldout_unseen_fault",
                ),
            ),
            {
                "combined_scenario_id": "m3_9_2_A5_run02_gps_plus_baro",
                "combined_scenario_name": "M3.9.2 A5: Run02 Combined GPS (-20 m W) + Barometer Bias (+7.5 m)",
                "combined_description": "Concurrent independent GPS horizontal offset and barometer altitude bias over overlapping 20 s Run02 cruise window.",
                "combined_fault_type": "gps_plus_baro",
                "evaluation_group": "heldout_unseen_fault",
            },
        ),
        (
            run03_dataset,
            (
                FaultScenarioConfig(
                    scenario_id="m3_9_2_A6_run03_gps_plus_accel__gps",
                    scenario_name="M3.9.2 A6 GPS Drift Component (0->30 m East)",
                    description="GPS 0 -> +30.0 m East linear drift component of concurrent GPS+Accel scenario on Run03.",
                    fault_type="gps_gradual_drift",
                    start_row=a6_gps[0],
                    end_row=a6_gps[1],
                    seed=106,
                    params={"start_north_m": 0.0, "start_east_m": 0.0, "end_north_m": 0.0, "end_east_m": 30.0},
                    evaluation_group="heldout_unseen_fault",
                ),
                FaultScenarioConfig(
                    scenario_id="m3_9_2_A6_run03_gps_plus_accel__accel",
                    scenario_name="M3.9.2 A6 Accelerometer Bias Component (+1.6 m/s^2)",
                    description="IMU Z accel +1.6 m/s^2 bias component of concurrent GPS+Accel scenario on Run03.",
                    fault_type="imu_accel_bias",
                    start_row=a6_acc[0],
                    end_row=a6_acc[1],
                    seed=106,
                    params={"axis_biases_mps2": {"accel_z_mps2": 1.6}},
                    evaluation_group="heldout_unseen_fault",
                ),
            ),
            {
                "combined_scenario_id": "m3_9_2_A6_run03_gps_plus_accel",
                "combined_scenario_name": "M3.9.2 A6: Run03 Combined GPS Drift + Accel Bias (+1.6 m/s^2)",
                "combined_description": "Concurrent independent GPS gradual East drift and Z-axis accelerometer bias over overlapping 25 s Run03 cruise window.",
                "combined_fault_type": "gps_plus_accel",
                "evaluation_group": "heldout_unseen_fault",
            },
        ),
    ]

    # Group B: Independent-source replications of known fault types across Run02 & Run03
    group_b_replications: list[tuple[TelemetryDataset, FaultScenarioConfig]] = [
        (
            run02_dataset,
            FaultScenarioConfig(
                scenario_id="m3_9_2_B1_run02_gps_constant_offset",
                scenario_name="M3.9.2 B1: Run02 GPS Constant Offset (+18 N, -12 E m)",
                description="Independent-source replication of gps_constant_offset on Run02 10 m AGL flight.",
                fault_type="gps_constant_offset",
                start_row=r2_gps[200],
                end_row=r2_gps[824],
                seed=201,
                params={"offset_north_m": 18.0, "offset_east_m": -12.0},
                evaluation_group="heldout_known_replication",
            ),
        ),
        (
            run03_dataset,
            FaultScenarioConfig(
                scenario_id="m3_9_2_B2_run03_gps_gradual_drift",
                scenario_name="M3.9.2 B2: Run03 GPS Gradual Drift (0 -> +32 m East)",
                description="Independent-source replication of gps_gradual_drift on Run03 25 m AGL cruise.",
                fault_type="gps_gradual_drift",
                start_row=r3_gps[200],
                end_row=r3_gps[949],
                seed=202,
                params={"start_north_m": 0.0, "start_east_m": 0.0, "end_north_m": 0.0, "end_east_m": 32.0},
                evaluation_group="heldout_known_replication",
            ),
        ),
        (
            run02_dataset,
            FaultScenarioConfig(
                scenario_id="m3_9_2_B3_run02_gps_position_freeze",
                scenario_name="M3.9.2 B3: Run02 GPS Position Freeze (~20 s)",
                description="Independent-source replication of gps_position_freeze on Run02 dense-hover trajectory.",
                fault_type="gps_position_freeze",
                start_row=r2_gps[2100],
                end_row=r2_gps[2724],
                seed=203,
                evaluation_group="heldout_known_replication",
            ),
        ),
        (
            run03_dataset,
            FaultScenarioConfig(
                scenario_id="m3_9_2_B4_run03_gps_missing_data",
                scenario_name="M3.9.2 B4: Run03 GPS Missing Data (~10 s)",
                description="Independent-source replication of gps_missing_data on Run03.",
                fault_type="gps_missing_data",
                start_row=r3_gps[2300],
                end_row=r3_gps[2614],
                seed=204,
                evaluation_group="heldout_known_replication",
            ),
        ),
        (
            run02_dataset,
            FaultScenarioConfig(
                scenario_id="m3_9_2_B5_run02_gps_invalid_measurement",
                scenario_name="M3.9.2 B5: Run02 Invalid GPS Coordinate Injection (~5 s)",
                description="Independent-source replication of gps_invalid_measurement (92.5, -184.0) on Run02.",
                fault_type="gps_invalid_measurement",
                start_row=r2_gps[2900],
                end_row=r2_gps[3059],
                seed=205,
                params={"invalid_latitude_deg": 92.5, "invalid_longitude_deg": -184.0},
                evaluation_group="heldout_known_replication",
            ),
        ),
        (
            run03_dataset,
            FaultScenarioConfig(
                scenario_id="m3_9_2_B6_run03_imu_accel_bias",
                scenario_name="M3.9.2 B6: Run03 IMU Accel Bias (+1.4 m/s^2 on Z)",
                description="Independent-source replication of imu_accel_bias (+1.4 m/s^2) on Run03.",
                fault_type="imu_accel_bias",
                start_row=r3_imu[3100],
                end_row=r3_imu[4099],
                seed=206,
                params={"axis_biases_mps2": {"accel_z_mps2": 1.4}},
                evaluation_group="heldout_known_replication",
            ),
        ),
        (
            run02_dataset,
            FaultScenarioConfig(
                scenario_id="m3_9_2_B7_run02_imu_accel_spike",
                scenario_name="M3.9.2 B7: Run02 IMU Accel Spike (+10.5 m/s^2 on Z)",
                description="Independent-source replication of imu_accel_spike (+10.5 m/s^2) on Run02.",
                fault_type="imu_accel_spike",
                start_row=r2_imu[4000],
                end_row=r2_imu[4024],
                seed=207,
                params={"axis": "accel_z_mps2", "spike_mps2": 10.5, "jitter_std_mps2": 0.0},
                evaluation_group="heldout_known_replication",
            ),
        ),
        (
            run03_dataset,
            FaultScenarioConfig(
                scenario_id="m3_9_2_B8_run03_imu_gyro_bias",
                scenario_name="M3.9.2 B8: Run03 IMU Gyro Bias (-0.22 rad/s on Z)",
                description="Independent-source replication of imu_gyro_bias (-0.22 rad/s) on Run03.",
                fault_type="imu_gyro_bias",
                start_row=r3_imu[4400],
                end_row=r3_imu[5399],
                seed=208,
                params={"axis_biases_rad_s": {"gyro_z_rad_s": -0.22}},
                evaluation_group="heldout_known_replication",
            ),
        ),
    ]

    return group_a_single, group_a_combined, group_b_replications


def generate_m392_heldout_experiments(
    *,
    run02_csv: str | os.PathLike[str] = "data/baseline_normal_run02_flight_20261207_final_retry.csv",
    run03_csv: str | os.PathLike[str] = "data/baseline_normal_run03_flight_20261207.csv",
    output_dir: str | os.PathLike[str] = "data/experiments/m3_9_2",
    overwrite: bool = False,
) -> dict[str, Any]:
    """Generate, integrity-verify, and save all 14 M3.9.2 held-out fault scenarios."""
    p2, p3 = Path(run02_csv), Path(run03_csv)
    pre_h2, pre_h3 = compute_file_sha256(p2), compute_file_sha256(p3)
    ds2, ds3 = load_telemetry_csv(p2), load_telemetry_csv(p3)

    hash_by_src = {str(ds2.source_path): pre_h2, str(ds3.source_path): pre_h3}
    group_a_single, group_a_combined, group_b = build_m392_heldout_scenarios(ds2, ds3)

    generated: list[dict[str, Any]] = []
    # Phase 4 order: individual single-fault experiments first, then combined experiments.
    for src_ds, sc in [*group_a_single, *group_b]:
        res = inject_fault_scenario(src_ds, sc, source_sha256=hash_by_src[str(src_ds.source_path)])
        integrity = verify_injection_integrity(src_ds, res)
        saved = save_injected_experiment(res, output_dir, overwrite=overwrite)
        generated.append(
            {
                "scenario_id": saved.manifest["scenario_id"],
                "evaluation_group": saved.manifest["evaluation_group"],
                "fault_type": saved.manifest["fault_type"],
                "source_csv": str(src_ds.source_path),
                "source_sha256": saved.source_sha256,
                "generated_csv_path": str(saved.generated_csv_path),
                "manifest_path": str(saved.manifest_path),
                "generated_sha256": saved.generated_sha256,
                "integrity": integrity,
            }
        )

    for src_ds, comps, meta in group_a_combined:
        res = inject_fault_scenarios(
            src_ds,
            comps,
            allow_overlaps=False,
            source_sha256=hash_by_src[str(src_ds.source_path)],
            **meta,
        )
        integrity = verify_injection_integrity(src_ds, res)
        saved = save_injected_experiment(res, output_dir, overwrite=overwrite)
        generated.append(
            {
                "scenario_id": saved.manifest["scenario_id"],
                "evaluation_group": saved.manifest["evaluation_group"],
                "fault_type": saved.manifest["fault_type"],
                "source_csv": str(src_ds.source_path),
                "source_sha256": saved.source_sha256,
                "generated_csv_path": str(saved.generated_csv_path),
                "manifest_path": str(saved.manifest_path),
                "generated_sha256": saved.generated_sha256,
                "integrity": integrity,
            }
        )

    post_h2, post_h3 = compute_file_sha256(p2), compute_file_sha256(p3)
    if post_h2 != pre_h2 or post_h3 != pre_h3:
        raise FaultInjectionError("Source dataset hash changed unexpectedly during M3.9.2 generation!")

    return {
        "source_hashes_verified": {"run02": post_h2, "run03": post_h3},
        "generated_count": len(generated),
        "experiments": generated,
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Reproducible CLI runner for generating M3.7 Stage-A scenarios from an immutable CSV."""
    import argparse

    parser = argparse.ArgumentParser(
        description="NAVGUARD M3.7 Stage-A reproducible offline fault-injection runner."
    )
    parser.add_argument(
        "--source",
        default="data/baseline_normal_run01_flight_20261207.csv",
        help="Immutable baseline telemetry CSV path.",
    )
    parser.add_argument(
        "--output-dir",
        default="data/experiments/m3_7",
        help="Output directory for generated scenario CSVs and manifests.",
    )
    parser.add_argument(
        "--scenario-id",
        action="append",
        dest="scenario_ids",
        default=None,
        help="Optional scenario_id filter (repeatable; runs all 8 standard scenarios if omitted).",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Allow overwriting existing generated files inside --output-dir.",
    )
    parser.add_argument(
        "--evaluate",
        action="store_true",
        help="Run M3.6 + M3.3.3 feature-response comparison against the unmodified source.",
    )
    args = parser.parse_args(argv)

    src_path = Path(args.source)
    pre_sha = compute_file_sha256(src_path)
    ds = load_telemetry_csv(src_path)
    scenarios = build_standard_m37_scenarios(ds)
    if args.scenario_ids:
        wanted = set(args.scenario_ids)
        scenarios = [s for s in scenarios if s.scenario_id in wanted]
        if not scenarios:
            raise FaultInjectionError(f"No standard scenario matched {sorted(wanted)}.")

    base_m36 = extract_multisensor_features(ds) if args.evaluate else None
    base_m33 = extract_gps_consistency_features(ds) if args.evaluate else None

    summary: list[dict[str, Any]] = []
    for sc in scenarios:
        res = inject_fault_scenario(ds, sc, source_sha256=pre_sha)
        saved = save_injected_experiment(res, args.output_dir, overwrite=args.overwrite)
        entry: dict[str, Any] = {
            "scenario_id": sc.scenario_id,
            "generated_csv_path": str(saved.generated_csv_path),
            "manifest_path": str(saved.manifest_path),
            "generated_sha256": saved.generated_sha256,
            "modified_row_count": saved.manifest["modified_row_count"],
        }
        if args.evaluate:
            entry["response"] = evaluate_scenario_feature_response(
                ds, saved, baseline_m36=base_m36, baseline_m33=base_m33
            )
        summary.append(entry)

    post_sha = compute_file_sha256(src_path)
    if post_sha != pre_sha:
        raise FaultInjectionError("Source dataset hash changed unexpectedly during execution!")

    print(json.dumps({"source_sha256": post_sha, "scenarios": summary}, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
