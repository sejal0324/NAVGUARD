"""NAVGUARD M3.9 — Rigorous Experimental Evaluation & Generalization Framework.

Provides structured dataset registry management, explicit train/calibration vs.
development vs. held-out separation, ground-truth interval loading, deterministic
event matching (without double-counting correlated manifestations), comparative
benchmarking between M3.4.1 and M3.8, Wilson-score statistical uncertainty,
and read-only robustness stress checks.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

import numpy as np
import pandas as pd

from telemetry_analysis.alignment import AlignmentConfig
from telemetry_analysis.anomaly_detector import (
    AnomalyConfig,
    AnomalyDetectionResult,
    detect_navigation_anomalies,
)
from telemetry_analysis.baseline_analyzer import (
    BaselineAcceptanceCriteria,
    _compute_duration_seconds,
    _compute_flight_kinematics,
    evaluate_baseline_run,
)
from telemetry_analysis.loader import TelemetryDataset, load_telemetry_csv
from telemetry_analysis.multisensor_detector import (
    CorrelationType,
    MultiSensorDetectionResult,
    MultiSensorDetectorConfig,
    analyze_multisensor_navigation,
    build_diagnostic_report,
)
from telemetry_analysis.multisensor_features import MultiSensorFeatureConfig
from telemetry_analysis.navigation_features import (
    NavigationFeatureConfig,
    extract_gps_consistency_features,
)
from telemetry_analysis.quality_analyzer import analyze_telemetry_quality
from telemetry_analysis.schema import INTEGRITY_V2_1_SCHEMA

DatasetSplit = Literal["calibration", "development", "held_out"]
LabelKind = Literal["normal_flight", "injected_fault", "stationary_control", "archival"]
FlightStatus = Literal["airborne_flight", "disarmed_ground", "stationary_ground", "unknown"]
MatchOutcome = Literal["TP", "FP", "FN"]

# z-score map for standard symmetric confidence levels
_Z_BY_CONFIDENCE: dict[float, float] = {
    0.90: 1.6448536269514722,
    0.95: 1.959963984540054,
    0.99: 2.5758293035489004,
}

# Expected SHA-256 checksums for protected immutable datasets tracked in M3.5 / M3.7 / M3.8 / M3.9
PROTECTED_DATASET_SHA256: Mapping[str, str] = {
    "data/baseline_normal_run01_flight_20261207.csv": "9f0800f9a0bced54f13daad37535b7278b2324092f222c74eee736ea4071a730",
    "data/baseline_normal_run02_flight_20261207_final_retry.csv": "c08aac310edda89b66ba12ed09ea0f1d5ed046c41875653840c8f0fca28295a1",
    "data/baseline_normal_run03_flight_20261207.csv": "10178225d76e4baba1a77549ab4910ed661b80a51cce34a7cbdd3b7f698132fb",
    "data/experiments/m3_7/m3_7_A_gps_constant_offset.csv": "486eeb8195507bd7a91064204547419af771d81c8cfe3a1a15f7aaab9f4cf3d2",
    "data/experiments/m3_7/m3_7_B_gps_gradual_drift.csv": "bad87f50634f41a2225aab2b104cfb2d728048a4c8d9f6f733bbf00c4cc32dd7",
    "data/experiments/m3_7/m3_7_C_gps_position_freeze.csv": "1d967f779c07edec8b055270ba067263d09cde87a1be19746a03f816b03985db",
    "data/experiments/m3_7/m3_7_D_gps_missing_data.csv": "316af6ced30aed3d93fe6e3d820a2cd21dd16f367ebc344399472bcaf3614452",
    "data/experiments/m3_7/m3_7_E_gps_invalid_measurement.csv": "49a877932510c5e07be07b024f7310e4feb8ab7a1f068b2d47e6b555904a5010",
    "data/experiments/m3_7/m3_7_F_imu_accel_bias.csv": "0950df329aba0e0b1f2695505df040554b5aad8cea1f1a71100ecd9c11b06d1c",
    "data/experiments/m3_7/m3_7_G_imu_accel_spike.csv": "3ff636baf38dbd36ce52100f1e5429a0a201b194d30bffd720df16bcd0c974af",
    "data/experiments/m3_7/m3_7_H_imu_gyro_bias.csv": "879753d8fe98b5ac43d8ae228fc58ebf83bb916027d95a16de05beae54f4c4d1",
    "data/experiments/m3_7b/sitl_gps_loss.csv": "287f660288d6e2eb03342264c60a47274ba8d451f256df312f73bae058a1de02",
    "data/experiments/m3_7b/sitl_gps_wrong.csv": "d2aa374d82909cab936c1b6e11992d6e57d52c9650ca9872d541b0f8635ec0bc",
    "data/experiments/m3_7b/sitl_imu_accel_garbage.csv": "e3dfa00959a5b9ce796a7f3ab0bde83d88808dd6e4f605bf5777e68ba5049a08",
    "data/experiments/m3_7b/sitl_imu_gyro_garbage.csv": "a1c746ec3055a434a0a23f00221c4bead88bbb6d5c5c0887d2cd2d598c13d8e4",
    "data/experiments/m3_7b/sitl_gps_stuck_handshake.csv": "77153cb34c3ed443d441b2c764f93708c50af6b5a0658d7a49150a9c7a5cacb1",
}

# Mapping from fault injection fault_type to normalized GroundTruthEvent fault_category
FAULT_TYPE_TO_CATEGORY: Mapping[str, str] = {
    "gps_constant_offset": "gps_position_fault",
    "gps_gradual_drift": "gps_position_fault",
    "gps_position_freeze": "gps_position_fault",
    "gps_missing_data": "gps_data_quality",
    "gps_invalid_measurement": "gps_data_quality",
    "gps_loss": "gps_sitl_fault",
    "gps_wrong": "gps_sitl_fault",
    "imu_accel_bias": "imu_accel",
    "imu_accel_spike": "imu_accel",
    "imu_accel_garbage": "imu_accel",
    "imu_gyro_bias": "imu_gyro",
    "imu_gyro_garbage": "imu_gyro",
    "mag_anomaly": "magnetometer",
    "mag_disturbance": "magnetometer",
    "baro_anomaly": "barometer",
    "baro_bias": "barometer",
    "baro_freeze": "barometer",
    "multi_sensor": "multi_sensor",
    "gps_plus_baro": "multi_sensor",
    "gps_plus_accel": "multi_sensor",
}

# Category compatibility rules mapping GT fault_category -> allowed signals/event-code prefixes/correlation types
_CATEGORY_COMPAT_RULES: Mapping[str, dict[str, tuple[str, ...]]] = {
    "gps_position_fault": {
        "signals": ("gps",),
        "code_prefixes": ("NAV_POS_", "NAV_HOST_RESIDUAL_RATE_", "MS_GPS_"),
        "correlation_types": (
            "navigation_inconsistency",
            "correlated_estimator_and_physical_sensor",
            "multi_sensor_corroborated_anomaly",
            "single_sensor_anomaly",
        ),
    },
    "gps_data_quality": {
        "signals": ("gps", "telemetry_quality"),
        "code_prefixes": (
            "NAV_GPS_INVALID_FIX",
            "NAV_GPS_INSUFFICIENT_FIX",
            "NAV_DATA_INVALID_COORDINATES",
            "MS_QUAL_GPS_",
        ),
        "correlation_types": (
            "telemetry_quality_issue",
            "insufficient_evidence",
            "navigation_inconsistency",
            "correlated_estimator_and_physical_sensor",
            "single_sensor_anomaly",
        ),
    },
    "gps_sitl_fault": {
        "signals": ("gps", "telemetry_quality"),
        "code_prefixes": (
            "NAV_GPS_",
            "NAV_GNSS_FUSION_UNAVAILABLE",
            "MS_QUAL_GPS_",
            "MS_EST_",
        ),
        "correlation_types": (
            "correlated_estimator_and_physical_sensor",
            "navigation_inconsistency",
            "telemetry_quality_issue",
            "multi_sensor_corroborated_anomaly",
            "single_sensor_anomaly",
        ),
    },
    "imu_accel": {
        "signals": ("imu_accel",),
        "code_prefixes": ("MS_IMU_ACCEL_", "MS_SYS_3D_ACCEL_"),
        "correlation_types": (
            "single_sensor_anomaly",
            "correlated_estimator_and_physical_sensor",
            "multi_sensor_corroborated_anomaly",
        ),
    },
    "imu_gyro": {
        "signals": ("imu_gyro",),
        "code_prefixes": ("MS_IMU_GYRO_", "MS_SYS_3D_GYRO_"),
        "correlation_types": (
            "single_sensor_anomaly",
            "correlated_estimator_and_physical_sensor",
            "multi_sensor_corroborated_anomaly",
        ),
    },
    "magnetometer": {
        "signals": ("magnetometer",),
        "code_prefixes": ("MS_MAG_", "MS_SYS_3D_MAG_"),
        "correlation_types": (
            "single_sensor_anomaly",
            "correlated_estimator_and_physical_sensor",
            "multi_sensor_corroborated_anomaly",
        ),
    },
    "barometer": {
        "signals": ("barometer",),
        "code_prefixes": ("MS_BARO_", "MS_SYS_ABS_PRESSURE_BARO_"),
        "correlation_types": (
            "single_sensor_anomaly",
            "correlated_estimator_and_physical_sensor",
            "multi_sensor_corroborated_anomaly",
        ),
    },
    "multi_sensor": {
        "signals": ("gps", "imu_accel", "imu_gyro", "magnetometer", "barometer"),
        "code_prefixes": ("NAV_", "MS_"),
        "correlation_types": (
            "multi_sensor_corroborated_anomaly",
            "correlated_estimator_and_physical_sensor",
            "single_sensor_anomaly",
            "navigation_inconsistency",
        ),
    },
}

_AGGREGATE_COMPANION_CODES: frozenset[str] = frozenset(
    {
        "NAV_GPS_INVALID_FIX_EXCLUDED",
        "NAV_DATA_STALE_EXCLUDED_MATCHES",
        "NAV_DATA_MISSING_TIMESTAMPS_EXCLUDED",
        "NAV_DATA_INVALID_CLOCK_DOMAIN_EXCLUDED",
    }
)


class EvaluationError(ValueError):
    """Raised when M3.9 evaluation inputs, registry entries, or metadata are invalid."""


def _to_builtin(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return None if (math.isnan(value) or math.isinf(value)) else float(value)
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "item") and callable(value.item):
        try:
            return _to_builtin(value.item())
        except Exception:
            pass
    if isinstance(value, Mapping):
        return {str(k): _to_builtin(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_builtin(v) for v in value]
    if pd.isna(value):
        return None
    return value


def compute_sha256(path: str | Path) -> str:
    """Compute SHA-256 hex digest of a file without modifying it."""
    p = Path(path)
    if not p.is_file():
        raise EvaluationError(f"Dataset file not found for SHA-256 verification: {p}")
    h = hashlib.sha256()
    with p.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


@dataclass(frozen=True)
class EvaluationConfig:
    """Configuration parameters for event matching, tolerance, and statistical reporting."""

    onset_tolerance_ns: int = 2_000_000_000  # 2.0 s
    end_tolerance_ns: int = 2_000_000_000  # 2.0 s
    min_overlap_ns: int = 0
    require_category_match: bool = True
    require_source_session_match: bool = True
    verify_dataset_sha256: bool = True
    confidence_level: float = 0.95
    min_p95_samples: int = 20
    detector_version: str = "M3.8-v1"

    def __post_init__(self) -> None:
        if self.onset_tolerance_ns < 0:
            raise EvaluationError("onset_tolerance_ns must be >= 0")
        if self.end_tolerance_ns < 0:
            raise EvaluationError("end_tolerance_ns must be >= 0")
        if self.min_overlap_ns < 0:
            raise EvaluationError("min_overlap_ns must be >= 0")
        if self.confidence_level not in _Z_BY_CONFIDENCE:
            raise EvaluationError(
                f"Unsupported confidence_level {self.confidence_level}; choose one of {sorted(_Z_BY_CONFIDENCE)}"
            )
        if self.min_p95_samples < 2:
            raise EvaluationError("min_p95_samples must be >= 2")


@dataclass(frozen=True)
class GroundTruthEvent:
    """Explicit ground-truth injected or verified fault interval."""

    gt_id: str
    scenario_id: str
    dataset_id: str
    fault_category: str
    fault_type: str
    source_system: int | None
    source_component: int | None
    session_id: int | None
    start_time_ns: int
    end_time_ns: int
    recovery_time_ns: int | None = None
    ground_truth_source: str = "manual"
    limitations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.end_time_ns < self.start_time_ns:
            raise EvaluationError(
                f"GroundTruthEvent {self.gt_id}: end_time_ns ({self.end_time_ns}) < start_time_ns ({self.start_time_ns})"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "gt_id": self.gt_id,
            "scenario_id": self.scenario_id,
            "dataset_id": self.dataset_id,
            "fault_category": self.fault_category,
            "fault_type": self.fault_type,
            "source_system": self.source_system,
            "source_component": self.source_component,
            "session_id": self.session_id,
            "start_time_ns": int(self.start_time_ns),
            "end_time_ns": int(self.end_time_ns),
            "duration_s": (self.end_time_ns - self.start_time_ns) / 1e9,
            "recovery_time_ns": self.recovery_time_ns,
            "ground_truth_source": self.ground_truth_source,
            "limitations": list(self.limitations),
        }


@dataclass(frozen=True)
class EvaluationDataset:
    """Registry descriptor for a telemetry capture evaluated by M3.9."""

    dataset_id: str
    scenario_id: str
    dataset_path: Path
    dataset_profile: str
    split: DatasetSplit
    label_kind: LabelKind
    flight_status: FlightStatus
    has_ground_truth: bool
    has_injection_metadata: bool
    eligible_for_evaluation: bool
    expected_sha256: str | None = None
    metadata_path: Path | None = None
    exclusion_reason: str | None = None
    ground_truth_events: tuple[GroundTruthEvent, ...] = ()
    notes: tuple[str, ...] = ()
    evaluation_group: str = ""

    def to_dict(self) -> dict[str, Any]:
        actual_sha = compute_sha256(self.dataset_path) if self.dataset_path.is_file() else None
        return {
            "dataset_id": self.dataset_id,
            "scenario_id": self.scenario_id,
            "dataset_path": str(self.dataset_path),
            "expected_sha256": self.expected_sha256,
            "actual_sha256": actual_sha,
            "sha256_verified": (
                None if self.expected_sha256 is None or actual_sha is None else (actual_sha == self.expected_sha256)
            ),
            "dataset_profile": self.dataset_profile,
            "split": self.split,
            "evaluation_group": self.evaluation_group,
            "label_kind": self.label_kind,
            "flight_status": self.flight_status,
            "has_ground_truth": self.has_ground_truth,
            "has_injection_metadata": self.has_injection_metadata,
            "metadata_path": str(self.metadata_path) if self.metadata_path else None,
            "eligible_for_evaluation": self.eligible_for_evaluation,
            "exclusion_reason": self.exclusion_reason,
            "ground_truth_event_count": len(self.ground_truth_events),
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class NormalizedDetection:
    """Uniform view over M3.8 CorrelatedDiagnostic or M3.4.1 AnomalyEvent for identical matching."""

    record_id: str
    source_detector: str
    correlation_type: str
    severity: str
    evidence_strength: str
    start_time_ns: int | None
    end_time_ns: int | None
    source_system: int | None
    source_component: int | None
    session_id: int | None
    event_codes: tuple[str, ...]
    contributing_signals: tuple[str, ...]
    is_aggregate: bool
    is_non_quality: bool
    has_explainability: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_id": self.record_id,
            "source_detector": self.source_detector,
            "correlation_type": self.correlation_type,
            "severity": self.severity,
            "evidence_strength": self.evidence_strength,
            "start_time_ns": self.start_time_ns,
            "end_time_ns": self.end_time_ns,
            "source_system": self.source_system,
            "source_component": self.source_component,
            "session_id": self.session_id,
            "event_codes": list(self.event_codes),
            "contributing_signals": list(self.contributing_signals),
            "is_aggregate": self.is_aggregate,
            "is_non_quality": self.is_non_quality,
        }


@dataclass(frozen=True)
class EventMatch:
    """Single episode-level TP, FP, or FN matching outcome."""

    match_id: str
    outcome: MatchOutcome
    gt_id: str | None
    primary_record_id: str | None
    duplicate_record_ids: tuple[str, ...] = ()
    secondary_record_ids: tuple[str, ...] = ()
    detected_codes: tuple[str, ...] = ()
    overlap_ns: int | None = None
    latency_s: float | None = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "match_id": self.match_id,
            "outcome": self.outcome,
            "gt_id": self.gt_id,
            "primary_record_id": self.primary_record_id,
            "duplicate_record_ids": list(self.duplicate_record_ids),
            "secondary_record_ids": list(self.secondary_record_ids),
            "detected_codes": list(self.detected_codes),
            "overlap_ns": self.overlap_ns,
            "latency_s": _to_builtin(self.latency_s),
            "reason": self.reason,
        }


@dataclass(frozen=True)
class EvaluationMetrics:
    """Aggregate event-level, false-positive, latency, and diagnostic metrics for one detector."""

    detector_name: str
    detector_version: str
    datasets_evaluated: int
    normal_flights_evaluated: int
    fault_scenarios_evaluated: int
    total_gt_events: int
    tp: int
    fp: int
    fn: int
    duplicate_suppressed_count: int
    precision: float | None
    recall: float | None
    f1: float | None
    precision_ci_95: tuple[float, float] | None
    recall_ci_95: tuple[float, float] | None
    scenario_detection_rate: float | None
    detection_rate_by_category: Mapping[str, Mapping[str, Any]]
    latency_stats_s: Mapping[str, Any]
    false_positive_metrics: Mapping[str, Any]
    diagnostic_metrics: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "detector_name": self.detector_name,
            "detector_version": self.detector_version,
            "datasets_evaluated": self.datasets_evaluated,
            "normal_flights_evaluated": self.normal_flights_evaluated,
            "fault_scenarios_evaluated": self.fault_scenarios_evaluated,
            "total_gt_events": self.total_gt_events,
            "tp": self.tp,
            "fp": self.fp,
            "fn": self.fn,
            "duplicate_suppressed_count": self.duplicate_suppressed_count,
            "precision": _to_builtin(self.precision),
            "recall": _to_builtin(self.recall),
            "f1": _to_builtin(self.f1),
            "precision_ci_95": list(self.precision_ci_95) if self.precision_ci_95 else None,
            "recall_ci_95": list(self.recall_ci_95) if self.recall_ci_95 else None,
            "scenario_detection_rate": _to_builtin(self.scenario_detection_rate),
            "detection_rate_by_category": _to_builtin(dict(self.detection_rate_by_category)),
            "latency_stats_s": _to_builtin(dict(self.latency_stats_s)),
            "false_positive_metrics": _to_builtin(dict(self.false_positive_metrics)),
            "diagnostic_metrics": _to_builtin(dict(self.diagnostic_metrics)),
        }


@dataclass(frozen=True)
class EvaluationReport:
    """Complete M3.9 experimental evaluation, comparison, robustness, and registry report."""

    registry: tuple[EvaluationDataset, ...]
    m3_8_metrics: EvaluationMetrics
    m3_4_1_metrics: EvaluationMetrics
    comparison: Mapping[str, Any]
    per_dataset_results: tuple[Mapping[str, Any], ...]
    robustness_results: Mapping[str, Any]
    independent_validation_status: Mapping[str, Any]
    statistical_limitations: tuple[str, ...]
    provenance: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "report_type": "NAVGUARD_M3_9_EVALUATION_REPORT",
            "registry": [d.to_dict() for d in self.registry],
            "m3_8_metrics": self.m3_8_metrics.to_dict(),
            "m3_4_1_metrics": self.m3_4_1_metrics.to_dict(),
            "comparison": _to_builtin(dict(self.comparison)),
            "per_dataset_results": [_to_builtin(dict(r)) for r in self.per_dataset_results],
            "robustness_results": _to_builtin(dict(self.robustness_results)),
            "independent_validation_status": _to_builtin(dict(self.independent_validation_status)),
            "statistical_limitations": list(self.statistical_limitations),
            "provenance": _to_builtin(dict(self.provenance)),
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=False)


# ---------------------------------------------------------------------------
# Statistical & Ground-Truth Metadata Helpers
# ---------------------------------------------------------------------------

def wilson_confidence_interval(
    successes: int,
    trials: int,
    *,
    confidence_level: float = 0.95,
) -> tuple[float, float] | None:
    """Compute Wilson score binomial confidence interval, returning None if trials == 0."""
    if trials <= 0:
        return None
    if confidence_level not in _Z_BY_CONFIDENCE:
        raise EvaluationError(f"Unsupported confidence_level: {confidence_level}")
    z = _Z_BY_CONFIDENCE[confidence_level]
    n = float(trials)
    p_hat = float(successes) / n
    denom = 1.0 + (z * z) / n
    center = (p_hat + (z * z) / (2.0 * n)) / denom
    margin = (z * math.sqrt((p_hat * (1.0 - p_hat) / n) + (z * z) / (4.0 * n * n))) / denom
    return (round(max(0.0, center - margin), 4), round(min(1.0, center + margin), 4))


def calculate_detection_latency(
    gt_event: GroundTruthEvent,
    detected_record: NormalizedDetection,
) -> float | None:
    """Return signed detection onset latency in seconds (preserves negative latencies)."""
    if detected_record.start_time_ns is None:
        return None
    return (int(detected_record.start_time_ns) - int(gt_event.start_time_ns)) / 1e9


def _parse_stage_a_manifest(
    manifest_path: Path,
    *,
    dataset_id: str,
    scenario_id: str,
    expected_csv_sha256: str | None = None,
) -> GroundTruthEvent:
    try:
        meta = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise EvaluationError(f"Failed to parse Stage A manifest {manifest_path}: {exc}") from exc

    required = ("fault_type", "start_timestamp_mono_ns", "end_timestamp_mono_ns")
    for k in required:
        if k not in meta or meta[k] is None:
            raise EvaluationError(f"Malformed Stage A manifest {manifest_path}: missing required key '{k}'")

    if expected_csv_sha256 and meta.get("generated_dataset_sha256") and meta["generated_dataset_sha256"] != expected_csv_sha256:
        raise EvaluationError(
            f"Manifest hash mismatch in {manifest_path}: expected {expected_csv_sha256}, "
            f"manifest says {meta['generated_dataset_sha256']}"
        )

    ftype = str(meta["fault_type"])
    fcat = FAULT_TYPE_TO_CATEGORY.get(ftype)
    if fcat is None:
        raise EvaluationError(f"Unrecognized Stage A fault_type '{ftype}' in {manifest_path}")

    return GroundTruthEvent(
        gt_id=f"GT-{scenario_id}",
        scenario_id=scenario_id,
        dataset_id=dataset_id,
        fault_category=fcat,
        fault_type=ftype,
        source_system=1,
        source_component=1,
        session_id=0,
        start_time_ns=int(meta["start_timestamp_mono_ns"]),
        end_time_ns=int(meta["end_timestamp_mono_ns"]),
        recovery_time_ns=None,
        ground_truth_source=str(manifest_path),
        limitations=tuple(str(x) for x in meta.get("limitations", ())),
    )


def _parse_stage_b_meta(
    meta_path: Path,
    *,
    dataset_id: str,
    scenario_id: str,
    expected_csv_sha256: str | None = None,
) -> GroundTruthEvent:
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise EvaluationError(f"Failed to parse Stage B metadata {meta_path}: {exc}") from exc

    for k in ("fault_unit", "fault_type", "fault_activated_mono_ns", "fault_cleared_mono_ns"):
        if k not in meta or meta[k] is None:
            raise EvaluationError(f"Malformed Stage B metadata {meta_path}: missing required key '{k}'")

    if expected_csv_sha256 and meta.get("dataset_sha256") and meta["dataset_sha256"] != expected_csv_sha256:
        raise EvaluationError(
            f"Metadata hash mismatch in {meta_path}: expected {expected_csv_sha256}, "
            f"meta says {meta['dataset_sha256']}"
        )

    unit = str(meta["fault_unit"])
    raw_type = str(meta["fault_type"])
    if unit == "gps" and raw_type == "off":
        composite_type = "gps_loss"
    elif unit == "gps" and raw_type == "wrong":
        composite_type = "gps_wrong"
    elif unit in ("accel", "gyro") and raw_type == "garbage":
        composite_type = f"imu_{unit}_garbage"
    else:
        composite_type = f"{unit}_{raw_type}"

    fcat = FAULT_TYPE_TO_CATEGORY.get(composite_type)
    if fcat is None:
        raise EvaluationError(f"Unsupported Stage B composite fault type '{composite_type}' in {meta_path}")

    src_ids = meta.get("source_ids", {})
    sys_id = int(src_ids["src_system"][0]) if isinstance(src_ids.get("src_system"), list) and src_ids["src_system"] else 1
    comp_id = int(src_ids["src_component"][0]) if isinstance(src_ids.get("src_component"), list) and src_ids["src_component"] else 1

    return GroundTruthEvent(
        gt_id=f"GT-{scenario_id}",
        scenario_id=scenario_id,
        dataset_id=dataset_id,
        fault_category=fcat,
        fault_type=composite_type,
        source_system=sys_id,
        source_component=comp_id,
        session_id=0,
        start_time_ns=int(meta["fault_activated_mono_ns"]),
        end_time_ns=int(meta["fault_cleared_mono_ns"]),
        recovery_time_ns=int(meta["completed_mono_ns"]) if meta.get("completed_mono_ns") is not None else None,
        ground_truth_source=str(meta_path),
        limitations=(
            "Disarmed ground PX4 SITL capture; closed-loop airborne flight response is not tested here.",
        ),
    )


def load_ground_truth_for_dataset(entry: EvaluationDataset) -> tuple[GroundTruthEvent, ...]:
    """Load and validate GroundTruthEvents for an EvaluationDataset from manifest/sidecar metadata."""
    if entry.ground_truth_events:
        return entry.ground_truth_events
    if not entry.has_ground_truth:
        return ()
    if entry.metadata_path is None or not entry.metadata_path.is_file():
        raise EvaluationError(
            f"Dataset {entry.dataset_id} requires ground-truth metadata at {entry.metadata_path}, which is missing."
        )
    if entry.metadata_path.name.endswith(".manifest.json"):
        return (
            _parse_stage_a_manifest(
                entry.metadata_path,
                dataset_id=entry.dataset_id,
                scenario_id=entry.scenario_id,
                expected_csv_sha256=entry.expected_sha256,
            ),
        )
    return (
        _parse_stage_b_meta(
            entry.metadata_path,
            dataset_id=entry.dataset_id,
            scenario_id=entry.scenario_id,
            expected_csv_sha256=entry.expected_sha256,
        ),
    )


def _validate_heldout_normal_candidate(
    csv_path: Path,
    meta_path: Path,
) -> tuple[bool, FlightStatus, str | None, str | None]:
    """Verify a Run02/Run03 candidate satisfies the independent validation protocol.

    Validates companion mission metadata, schema/quality completeness, duration, and
    airborne flight kinematics without gating on detector outputs (non-circularity).
    """
    if not meta_path.is_file():
        return (
            False,
            "unknown",
            "Missing companion .meta.json mission metadata; excluded from held-out flight evaluation.",
            None,
        )

    try:
        meta_obj = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return (
            False,
            "unknown",
            "Malformed companion .meta.json mission metadata; excluded from held-out flight evaluation.",
            None,
        )

    meta_status = meta_obj.get("status")
    abort_reason = meta_obj.get("abort_reason")
    condition = meta_obj.get("condition")
    recovery_verified = meta_obj.get("recovery_verified")
    if meta_status != "COMPLETED_NOMINAL":
        return (
            False,
            "stationary_ground",
            (
                f"Rejected aborted ground capture (meta status={meta_status}; "
                f"abort_reason={abort_reason}); excluded from held-out flight evaluation."
            ),
            None,
        )
    if condition != "normal_nominal" or recovery_verified is not True or abort_reason is not None:
        return (
            False,
            "unknown",
            (
                f"Incomplete/non-nominal held-out metadata (condition={condition}, "
                f"recovery_verified={recovery_verified}, abort_reason={abort_reason}); excluded."
            ),
            None,
        )

    try:
        ds = load_telemetry_csv(csv_path)
    except Exception as err:
        return (
            False,
            "unknown",
            f"Telemetry CSV failed schema load/validation ({err}); excluded.",
            None,
        )

    criteria = BaselineAcceptanceCriteria()
    q = analyze_telemetry_quality(ds)
    dur_s = _compute_duration_seconds(ds.dataframe)
    kin = _compute_flight_kinematics(ds.dataframe)
    alt_exc = kin.get("altitude_excursion_m")
    horiz_span = kin.get("horizontal_path_span_m")
    peak_spd = kin.get("peak_horizontal_speed_mps")
    is_airborne = (
        alt_exc is not None
        and float(alt_exc) >= criteria.min_altitude_excursion_m
        and horiz_span is not None
        and float(horiz_span) >= criteria.min_horizontal_displacement_m
        and peak_spd is not None
        and float(peak_spd) >= criteria.min_peak_horizontal_speed_mps
    )
    flight_status: FlightStatus = "airborne_flight" if is_airborne else "stationary_ground"

    reasons: list[str] = []
    if ds.schema_version != criteria.required_schema_version:
        reasons.append(f"schema={ds.schema_version!r}")
    if ds.metadata.get("column_validation_status") != "VALID":
        reasons.append(f"column_validation={ds.metadata.get('column_validation_status')!r}")
    num_val = q.get("numeric_validity", {})
    if int(num_val.get("invalid_numeric_count", 0)) > criteria.max_invalid_numeric_count:
        reasons.append("invalid_numeric_count>0")
    if int(num_val.get("invalid_boolean_count", 0)) > criteria.max_invalid_boolean_count:
        reasons.append("invalid_boolean_count>0")
    if int(q.get("message_distribution", {}).get("unknown_record_count", 0)) > criteria.max_unknown_record_count:
        reasons.append("unknown_record_count>0")
    observed_types = set(q.get("dataset_summary", {}).get("supported_message_types_observed", []))
    missing_types = [m for m in criteria.required_message_types if m not in observed_types]
    if missing_types:
        reasons.append(f"missing_message_types={missing_types}")
    comp_pct = q.get("field_completeness", {}).get("overall_completeness_pct")
    if comp_pct is None or float(comp_pct) < criteria.min_expected_completeness_pct:
        reasons.append(f"completeness_pct={comp_pct}")
    mono_q = q.get("timestamp_quality", {}).get("received_mono_ns", {})
    if int(mono_q.get("missing_count", 0)) > criteria.max_missing_received_mono_ns:
        reasons.append("missing_received_mono_ns>0")
    if int(mono_q.get("out_of_order_count", 0)) > criteria.max_out_of_order_received_mono_ns:
        reasons.append("out_of_order_received_mono_ns>0")
    if dur_s is None or dur_s < criteria.min_duration_s:
        reasons.append(f"duration_s={dur_s}<{criteria.min_duration_s}")
    gps_count = int(q.get("gps_quality", {}).get("gps_raw_int_count", 0))
    if gps_count < criteria.min_gps_rows:
        reasons.append(f"gps_raw_int_count={gps_count}<{criteria.min_gps_rows}")
    valid_fix_pct = q.get("gps_quality", {}).get("validity", {}).get("valid_position_pct")
    if valid_fix_pct is None or float(valid_fix_pct) < criteria.min_gps_valid_fix_pct:
        reasons.append(f"gps_valid_fix_pct={valid_fix_pct}")
    if not is_airborne:
        reasons.append(
            f"non-airborne motion (alt_exc={alt_exc}, horiz_span={horiz_span}, peak_speed={peak_spd})"
        )

    if reasons:
        return (
            False,
            flight_status,
            f"Rejected held-out candidate ({'; '.join(reasons)}); excluded from held-out flight evaluation.",
            None,
        )

    note = (
        f"Validated held-out normal flight ({dur_s:.2f} s, alt_exc={float(alt_exc):.2f} m, "
        f"horiz_span={float(horiz_span):.2f} m, peak_speed={float(peak_spd):.2f} m/s, "
        "COMPLETED_NOMINAL + M3.5 protocol gates verified)."
    )
    return True, "airborne_flight", None, note


def build_default_dataset_registry(repo_root: str | Path = ".") -> tuple[EvaluationDataset, ...]:
    """Construct the structured M3.9 dataset registry with calibration/dev/held-out honesty."""
    root = Path(repo_root)
    entries: list[EvaluationDataset] = []

    # 1. Calibration + Development Normal Flight (Run01)
    run01_csv = root / "data/baseline_normal_run01_flight_20261207.csv"
    run01_meta = root / "data/baseline_normal_run01_flight_20261207.meta.json"
    entries.append(
        EvaluationDataset(
            dataset_id="run01_normal_flight",
            scenario_id="Run01_normal",
            dataset_path=run01_csv,
            expected_sha256=PROTECTED_DATASET_SHA256["data/baseline_normal_run01_flight_20261207.csv"],
            dataset_profile="integrity_v2.1",
            split="calibration",
            label_kind="normal_flight",
            flight_status="airborne_flight",
            evaluation_group="calibration_normal",
            has_ground_truth=False,
            has_injection_metadata=run01_meta.is_file(),
            metadata_path=run01_meta if run01_meta.is_file() else None,
            eligible_for_evaluation=run01_csv.is_file(),
            exclusion_reason=None if run01_csv.is_file() else "Dataset file missing.",
            notes=(
                "Accepted 20/20 M3.5 Run01 airborne flight (466.601 s, 124,576 rows). "
                "Used to calibrate M3.8 empirical IMU/gyro/baro/mag/const_pos_mode bounds; "
                "MUST NOT be reported as independent held-out validation.",
            ),
        )
    )

    # 2. M3.7 Stage A Development Fault Scenarios (A..H, offline perturbations of Run01)
    stage_a_specs = (
        ("stage_a_A", "StageA_A_gps_constant_offset", "m3_7_A_gps_constant_offset"),
        ("stage_a_B", "StageA_B_gps_gradual_drift", "m3_7_B_gps_gradual_drift"),
        ("stage_a_C", "StageA_C_gps_position_freeze", "m3_7_C_gps_position_freeze"),
        ("stage_a_D", "StageA_D_gps_missing_data", "m3_7_D_gps_missing_data"),
        ("stage_a_E", "StageA_E_gps_invalid_measurement", "m3_7_E_gps_invalid_measurement"),
        ("stage_a_F", "StageA_F_imu_accel_bias", "m3_7_F_imu_accel_bias"),
        ("stage_a_G", "StageA_G_imu_accel_spike", "m3_7_G_imu_accel_spike"),
        ("stage_a_H", "StageA_H_imu_gyro_bias", "m3_7_H_imu_gyro_bias"),
    )
    for did, sid, stem in stage_a_specs:
        rel_csv = f"data/experiments/m3_7/{stem}.csv"
        csv_p = root / rel_csv
        manifest_p = root / f"data/experiments/m3_7/{stem}.manifest.json"
        sha = PROTECTED_DATASET_SHA256.get(rel_csv)
        base_entry = EvaluationDataset(
            dataset_id=did,
            scenario_id=sid,
            dataset_path=csv_p,
            expected_sha256=sha,
            dataset_profile="integrity_v2.1",
            split="development",
            label_kind="injected_fault",
            flight_status="airborne_flight",
            evaluation_group="development_fault_benchmark",
            has_ground_truth=manifest_p.is_file(),
            has_injection_metadata=manifest_p.is_file(),
            metadata_path=manifest_p if manifest_p.is_file() else None,
            eligible_for_evaluation=csv_p.is_file() and manifest_p.is_file(),
            exclusion_reason=None if (csv_p.is_file() and manifest_p.is_file()) else "Missing CSV or manifest.",
            notes=(
                "Derived offline from Run01 baseline flight; inspected during M3.8 development. "
                "Not independent from Run01 background trajectories.",
            ),
        )
        gt = load_ground_truth_for_dataset(base_entry) if base_entry.eligible_for_evaluation else ()
        entries.append(replace(base_entry, ground_truth_events=gt))

    # 3. M3.7 Stage B Disarmed SITL Experiments
    stage_b_specs = (
        ("stage_b_gps_loss", "StageB_sitl_gps_loss", "sitl_gps_loss", True),
        ("stage_b_gps_wrong", "StageB_sitl_gps_wrong", "sitl_gps_wrong", True),
        ("stage_b_imu_accel_garbage", "StageB_sitl_imu_accel_garbage", "sitl_imu_accel_garbage", True),
        ("stage_b_imu_gyro_garbage", "StageB_sitl_imu_gyro_garbage", "sitl_imu_gyro_garbage", True),
        ("stage_b_gps_stuck_handshake", "StageB_sitl_gps_stuck_handshake", "sitl_gps_stuck_handshake", False),
    )
    for did, sid, stem, active_fault_eligible in stage_b_specs:
        rel_csv = f"data/experiments/m3_7b/{stem}.csv"
        csv_p = root / rel_csv
        meta_p = root / f"data/experiments/m3_7b/{stem}.meta.json"
        sha = PROTECTED_DATASET_SHA256.get(rel_csv)
        base_entry = EvaluationDataset(
            dataset_id=did,
            scenario_id=sid,
            dataset_path=csv_p,
            expected_sha256=sha,
            dataset_profile="integrity_v2.1",
            split="development",
            label_kind="injected_fault" if active_fault_eligible else "stationary_control",
            flight_status="disarmed_ground",
            evaluation_group="development_fault_benchmark" if active_fault_eligible else "excluded_control",
            has_ground_truth=meta_p.is_file(),
            has_injection_metadata=meta_p.is_file(),
            metadata_path=meta_p if meta_p.is_file() else None,
            eligible_for_evaluation=(csv_p.is_file() and meta_p.is_file() and active_fault_eligible),
            exclusion_reason=(
                None
                if active_fault_eligible
                else "Stationary disarmed GPS-stuck handshake control: true vehicle does not move, so frozen GPS cannot diverge; excluded from fault-recall benchmark (FP safety check only)."
            ),
            notes=(
                "Disarmed PX4 SITL experiment collected during M3.7 Stage B and inspected during M3.8 development.",
            ),
        )
        gt = load_ground_truth_for_dataset(base_entry) if (active_fault_eligible and csv_p.is_file() and meta_p.is_file()) else ()
        entries.append(replace(base_entry, ground_truth_events=gt))

    # 4. Archival / Rejected Non-Flight Captures (Explicitly Excluded)
    archival_specs = (
        (
            "archival_run01_preflight",
            "Archival_run01_preflight",
            "data/baseline_normal_run01_20261207.csv",
            "integrity_v2.1",
            "stationary_ground",
            "Excluded by M3.5 baseline checks (alt_exc=0.133 m < 3.0 m, horizontal_span=0.170 m < 5.0 m): preflight stationary capture, not airborne flight.",
        ),
        (
            "archival_telemetry_m2_1",
            "Archival_telemetry_m2_1",
            "data/telemetry_m2_1.csv",
            "integrity_v2.1",
            "stationary_ground",
            "Excluded: M2.1/M3.5 static ground diagnostic dataset (alt_exc=0.093 m), not a flight baseline.",
        ),
        (
            "archival_telemetry_v2",
            "Archival_telemetry_v2",
            "data/telemetry_v2.csv",
            "integrity_v2",
            "stationary_ground",
            "Excluded: short 600-row integrity_v2 schema archival capture without baseline mission metadata.",
        ),
        (
            "archival_telemetry_v1",
            "Archival_telemetry_v1",
            "data/telemetry.csv",
            "legacy_v1",
            "stationary_ground",
            "Excluded: legacy_v1 38-column static capture lacking monotonic clock and required telemetry streams.",
        ),
    )
    for did, sid, rel_path, prof, fstatus, reason in archival_specs:
        entries.append(
            EvaluationDataset(
                dataset_id=did,
                scenario_id=sid,
                dataset_path=root / rel_path,
                dataset_profile=prof,
                split="development",
                label_kind="archival",
                flight_status=fstatus,
                has_ground_truth=False,
                has_injection_metadata=False,
                eligible_for_evaluation=False,
                exclusion_reason=reason,
            )
        )

    # 5. Held-out Run02 / Run03 check (exclude rejected/aborted captures and never fabricate missing flights!)
    for idx, did, sid in ((2, "run02_heldout_flight", "Run02_heldout"), (3, "run03_heldout_flight", "Run03_heldout")):
        candidates = sorted((root / "data").glob(f"baseline_normal_run0{idx}*.csv"))
        valid_candidates: list[tuple[Path, Path, str]] = []
        for p in candidates:
            meta_p = p.with_suffix(".meta.json")
            is_valid, fstatus, excl_reason, acc_note = _validate_heldout_normal_candidate(p, meta_p)
            if not is_valid:
                entries.append(
                    EvaluationDataset(
                        dataset_id=f"rejected_{p.stem}",
                        scenario_id=f"Rejected_{p.stem}",
                        dataset_path=p,
                        dataset_profile="integrity_v2.1",
                        split="development",
                        label_kind="archival",
                        flight_status=fstatus,
                        has_ground_truth=False,
                        has_injection_metadata=meta_p.is_file(),
                        metadata_path=meta_p if meta_p.is_file() else None,
                        eligible_for_evaluation=False,
                        exclusion_reason=excl_reason,
                    )
                )
            else:
                valid_candidates.append((p, meta_p, acc_note or "Validated held-out normal flight."))

        if valid_candidates:
            p, mp, acc_note = valid_candidates[0]
            rel_csv = f"data/{p.name}"
            entries.append(
                EvaluationDataset(
                    dataset_id=did,
                    scenario_id=sid,
                    dataset_path=p,
                    expected_sha256=PROTECTED_DATASET_SHA256.get(rel_csv),
                    dataset_profile="integrity_v2.1",
                    split="held_out",
                    label_kind="normal_flight",
                    flight_status="airborne_flight",
                    evaluation_group="heldout_normal",
                    has_ground_truth=False,
                    has_injection_metadata=True,
                    metadata_path=mp,
                    eligible_for_evaluation=True,
                    notes=(acc_note,),
                )
            )
        else:
            entries.append(
                EvaluationDataset(
                    dataset_id=did,
                    scenario_id=sid,
                    dataset_path=root / f"data/baseline_normal_run0{idx}_flight_PENDING.csv",
                    dataset_profile="integrity_v2.1",
                    split="held_out",
                    label_kind="normal_flight",
                    flight_status="unknown",
                    evaluation_group="heldout_normal",
                    has_ground_truth=False,
                    has_injection_metadata=False,
                    eligible_for_evaluation=False,
                    exclusion_reason=(
                        f"Independent normal-flight baseline Run0{idx} has not yet been collected; held-out validation pending."
                    ),
                )
            )

    # 6. M3.9.2 Independent Held-Out Fault Experiments (derived strictly from validated Run02 / Run03)
    valid_heldout_src_hashes = {
        compute_sha256(e.dataset_path)
        for e in entries
        if e.split == "held_out" and e.label_kind == "normal_flight" and e.eligible_for_evaluation and e.dataset_path.is_file()
    }
    m392_dir = root / "data/experiments/m3_9_2"
    if m392_dir.is_dir():
        for manifest_p in sorted(m392_dir.glob("*.manifest.json")):
            stem = manifest_p.name[: -len(".manifest.json")]
            csv_p = manifest_p.with_name(f"{stem}.csv")
            excl_reason: str | None = None
            eval_group = "heldout_unseen_fault"
            src_hash_ok = False
            exp_csv_hash: str | None = None
            try:
                m_obj = json.loads(manifest_p.read_text(encoding="utf-8"))
                eval_group = str(m_obj.get("evaluation_group") or "")
                src_sha = m_obj.get("source_dataset_sha256")
                exp_csv_hash = m_obj.get("generated_dataset_sha256")
                st_ns = m_obj.get("start_timestamp_mono_ns")
                en_ns = m_obj.get("end_timestamp_mono_ns")
                if not csv_p.is_file():
                    excl_reason = f"Missing CSV file for M3.9.2 manifest {manifest_p.name}."
                elif eval_group not in ("heldout_unseen_fault", "heldout_known_replication"):
                    excl_reason = f"Invalid evaluation_group={eval_group!r}; must explicitly distinguish unseen fault vs replication."
                elif src_sha not in valid_heldout_src_hashes:
                    excl_reason = (
                        f"Source dataset hash {src_sha!r} is not an eligible held-out Run02/Run03 flight (data-leakage guard)."
                    )
                elif exp_csv_hash and compute_sha256(csv_p) != exp_csv_hash:
                    excl_reason = f"Generated CSV SHA-256 mismatch vs manifest {manifest_p.name}."
                elif st_ns is None or en_ns is None or int(en_ns) < int(st_ns):
                    excl_reason = f"Invalid injection timestamp interval in {manifest_p.name}."
                else:
                    src_hash_ok = True
            except Exception as exc:
                excl_reason = f"Malformed M3.9.2 manifest {manifest_p.name}: {exc}"

            base_entry = EvaluationDataset(
                dataset_id=stem,
                scenario_id=stem,
                dataset_path=csv_p,
                expected_sha256=exp_csv_hash,
                dataset_profile="integrity_v2.1",
                split="held_out" if src_hash_ok else "development",
                label_kind="injected_fault" if src_hash_ok else "archival",
                flight_status="airborne_flight",
                evaluation_group=eval_group if src_hash_ok else "excluded_invalid_m392",
                has_ground_truth=src_hash_ok,
                has_injection_metadata=True,
                metadata_path=manifest_p,
                eligible_for_evaluation=src_hash_ok,
                exclusion_reason=excl_reason,
                notes=(
                    f"M3.9.2 offline held-out injection derived from validated independent normal flight ({eval_group}).",
                ),
            )
            gt = load_ground_truth_for_dataset(base_entry) if src_hash_ok else ()
            entries.append(replace(base_entry, ground_truth_events=gt))

    return tuple(entries)


# ---------------------------------------------------------------------------
# Uniform Detector Normalization & Deterministic Event Matching
# ---------------------------------------------------------------------------

def normalize_detector_records(
    result: MultiSensorDetectionResult | AnomalyDetectionResult,
) -> tuple[NormalizedDetection, ...]:
    """Normalize M3.8 CorrelatedDiagnostics OR M3.4.1 AnomalyEvents for identical matching."""
    if isinstance(result, MultiSensorDetectionResult):
        out: list[NormalizedDetection] = []
        for d in result.correlated_diagnostics:
            explainable = bool(
                d.summary
                and d.what_was_observed
                and d.why_classified
                and d.alternative_explanations
                and d.cannot_conclude
            )
            out.append(
                NormalizedDetection(
                    record_id=d.diagnostic_id,
                    source_detector="M3.8",
                    correlation_type=d.correlation_type,
                    severity=d.severity,
                    evidence_strength=d.evidence_strength,
                    start_time_ns=d.start_time,
                    end_time_ns=d.end_time,
                    source_system=d.source_system,
                    source_component=d.source_component,
                    session_id=d.session_id,
                    event_codes=d.event_codes,
                    contributing_signals=d.contributing_signals,
                    is_aggregate=(d.start_time is None and set(d.event_codes).issubset(_AGGREGATE_COMPANION_CODES)),
                    is_non_quality=d.correlation_type not in ("telemetry_quality_issue", "insufficient_evidence"),
                    has_explainability=explainable,
                )
            )
        return tuple(out)

    if isinstance(result, AnomalyDetectionResult):
        out = []
        for idx, ev in enumerate(result.events, start=1):
            sev = {"info": "INFO", "warning": "LOW", "high": "HIGH"}.get(str(ev.severity).lower(), "LOW")
            sigs = ("gps", "estimator") if ev.event_class == "navigation_consistency" else ("telemetry_quality",)
            if ev.rule_id in ("NAV_GPS_SENSOR_UNHEALTHY", "NAV_GPS_INSUFFICIENT_FIX", "NAV_GPS_INVALID_FIX", "NAV_GPS_QUALITY_DEGRADED"):
                sigs = ("gps",)
            out.append(
                NormalizedDetection(
                    record_id=f"M34-{idx:04d}",
                    source_detector="M3.4.1",
                    correlation_type=(
                        "navigation_inconsistency"
                        if ev.event_class == "navigation_consistency"
                        else "telemetry_quality_issue"
                    ),
                    severity=sev,
                    evidence_strength="LIMITED",
                    start_time_ns=ev.start_clock_ns,
                    end_time_ns=ev.end_clock_ns,
                    source_system=ev.src_system,
                    source_component=ev.src_component,
                    session_id=ev.alignment_session_id,
                    event_codes=(ev.rule_id,),
                    contributing_signals=sigs,
                    is_aggregate=(ev.start_clock_ns is None and ev.rule_id in _AGGREGATE_COMPANION_CODES),
                    is_non_quality=(ev.event_class == "navigation_consistency"),
                    has_explainability=bool(ev.explanation),
                )
            )
        return tuple(out)

    raise EvaluationError(f"Expected MultiSensorDetectionResult or AnomalyDetectionResult, got {type(result).__name__}")


def _are_categories_compatible(gt: GroundTruthEvent, rec: NormalizedDetection) -> bool:
    spec = _CATEGORY_COMPAT_RULES.get(gt.fault_category)
    if spec is None:
        return True
    allowed_signals = set(spec["signals"])
    allowed_prefixes = spec["code_prefixes"]
    code_match = any(code.startswith(allowed_prefixes) for code in rec.event_codes)
    sig_match = bool(set(rec.contributing_signals) & allowed_signals)
    return code_match or (sig_match and rec.correlation_type in spec["correlation_types"])


def _is_source_session_compatible(gt: GroundTruthEvent, rec: NormalizedDetection) -> bool:
    if gt.source_system is not None and rec.source_system is not None and gt.source_system != rec.source_system:
        return False
    if gt.source_component is not None and rec.source_component is not None and gt.source_component != rec.source_component:
        return False
    if gt.session_id is not None and rec.session_id is not None and gt.session_id != rec.session_id:
        return False
    return True


def _temporal_overlap_with_tolerance(
    gt: GroundTruthEvent,
    rec: NormalizedDetection,
    cfg: EvaluationConfig,
) -> tuple[bool, int]:
    """Return (matches_within_tolerance, raw_interval_overlap_ns)."""
    if rec.start_time_ns is None or rec.end_time_ns is None:
        return False, 0
    window_start = gt.start_time_ns - cfg.onset_tolerance_ns
    window_end = gt.end_time_ns + cfg.end_tolerance_ns
    tol_overlap = min(window_end, rec.end_time_ns) - max(window_start, rec.start_time_ns)
    if tol_overlap < 0:
        return False, 0
    raw_overlap = max(0, min(gt.end_time_ns, rec.end_time_ns) - max(gt.start_time_ns, rec.start_time_ns))
    if raw_overlap < cfg.min_overlap_ns:
        return False, raw_overlap
    return True, raw_overlap


def match_detected_events(
    gt_events: Sequence[GroundTruthEvent],
    detected_records: Sequence[NormalizedDetection],
    *,
    config: EvaluationConfig | None = None,
) -> tuple[EventMatch, ...]:
    """Deterministically match detected diagnostics/events against ground-truth episodes.

    Guarantees:
    - At most ONE primary TP detection outcome per GroundTruthEvent.
    - Duplicate or multi-burst detections overlapping an already-matched GT interval of
      compatible category & source/session are suppressed into ``duplicate_record_ids``
      rather than counted as extra TPs or penalized as FPs.
    - Companion aggregate diagnostics (e.g., ``NAV_GPS_INVALID_FIX_EXCLUDED`` without
      timestamps) are attached as ``secondary_record_ids`` when a timed primary match
      already exists, or satisfy a compatible GT alone with ``latency_s=None``.
    """
    cfg = config or EvaluationConfig()
    sorted_gt = sorted(gt_events, key=lambda g: (g.start_time_ns, g.end_time_ns, g.gt_id))
    sorted_rec = sorted(
        detected_records,
        key=lambda r: (
            1 if r.start_time_ns is None else 0,
            -1 if r.start_time_ns is None else r.start_time_ns,
            r.record_id,
        ),
    )

    # Separate timed detections vs aggregate untimed detections
    timed_recs = [r for r in sorted_rec if r.start_time_ns is not None and r.end_time_ns is not None]
    agg_recs = [r for r in sorted_rec if r.start_time_ns is None or r.end_time_ns is None]

    # Build candidate (gt_idx, rec_idx, score) pairs
    candidates: list[tuple[int, int, int, int]] = []
    for gi, gt in enumerate(sorted_gt):
        for ri, rec in enumerate(timed_recs):
            if cfg.require_source_session_match and not _is_source_session_compatible(gt, rec):
                continue
            if cfg.require_category_match and not _are_categories_compatible(gt, rec):
                continue
            ok, raw_overlap = _temporal_overlap_with_tolerance(gt, rec, cfg)
            if not ok:
                continue
            # Rank: highest raw overlap, earliest detection start
            lat_abs = abs((rec.start_time_ns or 0) - gt.start_time_ns)
            candidates.append((raw_overlap, -lat_abs, gi, ri))

    # Greedy assignment maximizing overlap while enforcing 1-to-1 primary match first
    candidates.sort(key=lambda t: (-t[0], -t[1], t[2], t[3]))
    matched_gt_primary: dict[int, int] = {}
    assigned_rec_to_gt: dict[int, int] = {}
    assigned_overlap: dict[int, int] = {}

    for raw_overlap, _, gi, ri in candidates:
        if gi not in matched_gt_primary and ri not in assigned_rec_to_gt:
            matched_gt_primary[gi] = ri
            assigned_rec_to_gt[ri] = gi
            assigned_overlap[gi] = raw_overlap

    # Any remaining compatible timed candidate for an already-matched GT is suppressed as a duplicate
    duplicate_recs_for_gt: dict[int, list[int]] = {gi: [] for gi in range(len(sorted_gt))}
    for raw_overlap, _, gi, ri in candidates:
        if ri not in assigned_rec_to_gt and gi in matched_gt_primary:
            assigned_rec_to_gt[ri] = gi
            duplicate_recs_for_gt[gi].append(ri)

    # Assign compatible untimed aggregate records as secondary or fallback primary (latency=None)
    agg_assigned: dict[int, int] = {}
    secondary_for_gt: dict[int, list[str]] = {gi: [] for gi in range(len(sorted_gt))}
    fallback_agg_for_gt: dict[int, NormalizedDetection] = {}

    for ai, rec in enumerate(agg_recs):
        for gi, gt in enumerate(sorted_gt):
            if cfg.require_source_session_match and not _is_source_session_compatible(gt, rec):
                continue
            if cfg.require_category_match and not _are_categories_compatible(gt, rec):
                continue
            if not rec.is_aggregate:
                continue
            agg_assigned[ai] = gi
            if gi in matched_gt_primary or gi in fallback_agg_for_gt:
                secondary_for_gt[gi].append(rec.record_id)
            else:
                fallback_agg_for_gt[gi] = rec
            break

    matches: list[EventMatch] = []
    m_idx = 1

    # Emit GT outcomes (TP / FN)
    for gi, gt in enumerate(sorted_gt):
        if gi in matched_gt_primary:
            ri = matched_gt_primary[gi]
            prim = timed_recs[ri]
            dups = tuple(timed_recs[d].record_id for d in duplicate_recs_for_gt[gi])
            secs = tuple(secondary_for_gt[gi])
            all_codes = tuple(
                dict.fromkeys(
                    c
                    for r in [prim, *(timed_recs[d] for d in duplicate_recs_for_gt[gi])]
                    for c in r.event_codes
                )
            )
            matches.append(
                EventMatch(
                    match_id=f"M-{m_idx:04d}",
                    outcome="TP",
                    gt_id=gt.gt_id,
                    primary_record_id=prim.record_id,
                    duplicate_record_ids=dups,
                    secondary_record_ids=secs,
                    detected_codes=all_codes,
                    overlap_ns=assigned_overlap[gi],
                    latency_s=calculate_detection_latency(gt, prim),
                    reason=(
                        f"Matched {prim.record_id} ({prim.correlation_type}) within tolerance; "
                        f"{len(dups)} duplicate(s) suppressed."
                    ),
                )
            )
        elif gi in fallback_agg_for_gt:
            prim = fallback_agg_for_gt[gi]
            matches.append(
                EventMatch(
                    match_id=f"M-{m_idx:04d}",
                    outcome="TP",
                    gt_id=gt.gt_id,
                    primary_record_id=prim.record_id,
                    duplicate_record_ids=(),
                    secondary_record_ids=tuple(secondary_for_gt[gi]),
                    detected_codes=prim.event_codes,
                    overlap_ns=None,
                    latency_s=None,  # Aggregate excluded-count diagnostics lack localization timestamps
                    reason=f"Matched untimed aggregate record {prim.record_id} (latency unavailable).",
                )
            )
        else:
            matches.append(
                EventMatch(
                    match_id=f"M-{m_idx:04d}",
                    outcome="FN",
                    gt_id=gt.gt_id,
                    primary_record_id=None,
                    reason=f"No compatible detection overlapped {gt.gt_id} ({gt.fault_category}) within tolerance.",
                )
            )
        m_idx += 1

    # Emit False Positives for unmatched timed & unmatched non-companion untimed records
    for ri, rec in enumerate(timed_recs):
        if ri not in assigned_rec_to_gt:
            matches.append(
                EventMatch(
                    match_id=f"M-{m_idx:04d}",
                    outcome="FP",
                    gt_id=None,
                    primary_record_id=rec.record_id,
                    detected_codes=rec.event_codes,
                    reason=(
                        f"Unmatched timed detection {rec.record_id} ({rec.correlation_type}: "
                        f"{list(rec.event_codes)})."
                    ),
                )
            )
            m_idx += 1

    for ai, rec in enumerate(agg_recs):
        if ai not in agg_assigned:
            matches.append(
                EventMatch(
                    match_id=f"M-{m_idx:04d}",
                    outcome="FP",
                    gt_id=None,
                    primary_record_id=rec.record_id,
                    detected_codes=rec.event_codes,
                    reason=f"Unmatched untimed detection {rec.record_id} ({list(rec.event_codes)}).",
                )
            )
            m_idx += 1

    return tuple(matches)


def calculate_event_metrics(
    matches: Sequence[EventMatch],
    gt_events: Sequence[GroundTruthEvent],
    all_records: Sequence[NormalizedDetection],
    *,
    detector_name: str,
    detector_version: str,
    datasets_evaluated: int,
    normal_flights_evaluated: int,
    fault_scenarios_evaluated: int,
    fault_scenarios_detected: int,
    normal_flight_fp_count: int,
    total_normal_flight_hours: float,
    config: EvaluationConfig | None = None,
) -> EvaluationMetrics:
    """Compute exact M3.9 event-level, latency, false-positive, and diagnostic metrics."""
    cfg = config or EvaluationConfig()
    tp = sum(1 for m in matches if m.outcome == "TP")
    fp = sum(1 for m in matches if m.outcome == "FP")
    fn = sum(1 for m in matches if m.outcome == "FN")
    dup_suppressed = sum(len(m.duplicate_record_ids) for m in matches if m.outcome == "TP")

    precision = (tp / (tp + fp)) if (tp + fp) > 0 else None
    recall = (tp / (tp + fn)) if (tp + fn) > 0 else None
    f1 = (
        (2.0 * precision * recall / (precision + recall))
        if (precision is not None and recall is not None and (precision + recall) > 0)
        else (0.0 if (precision == 0.0 or recall == 0.0) and (precision is not None and recall is not None) else None)
    )

    prec_ci = wilson_confidence_interval(tp, tp + fp, confidence_level=cfg.confidence_level)
    rec_ci = wilson_confidence_interval(tp, tp + fn, confidence_level=cfg.confidence_level)

    scen_rate = (
        (fault_scenarios_detected / fault_scenarios_evaluated)
        if fault_scenarios_evaluated > 0
        else None
    )

    # Category detection breakdown
    gt_by_id = {g.gt_id: g for g in gt_events}
    cat_totals: Counter[str] = Counter(g.fault_category for g in gt_events)
    cat_hits: Counter[str] = Counter()
    for m in matches:
        if m.outcome == "TP" and m.gt_id in gt_by_id:
            cat_hits[gt_by_id[m.gt_id].fault_category] += 1

    by_category: dict[str, dict[str, Any]] = {}
    for cat, total in sorted(cat_totals.items()):
        hits = cat_hits[cat]
        by_category[cat] = {
            "total": total,
            "detected": hits,
            "missed": total - hits,
            "detection_rate": round(hits / total, 4) if total > 0 else None,
        }

    # Latency distribution (preserve negative latencies faithfully!)
    latencies = [float(m.latency_s) for m in matches if m.outcome == "TP" and m.latency_s is not None]
    if latencies:
        arr = np.asarray(latencies, dtype=float)
        p95_val: float | None = (
            float(np.percentile(arr, 95)) if len(arr) >= cfg.min_p95_samples else None
        )
        latency_stats: dict[str, Any] = {
            "count": int(len(arr)),
            "min": round(float(np.min(arr)), 4),
            "median": round(float(np.median(arr)), 4),
            "mean": round(float(np.mean(arr)), 4),
            "max": round(float(np.max(arr)), 4),
            "p95": round(p95_val, 4) if p95_val is not None else None,
            "p95_note": (
                None
                if p95_val is not None
                else f"Undefined/NA: N={len(arr)} < min_p95_samples={cfg.min_p95_samples}"
            ),
            "negative_latency_count": int(np.sum(arr < 0.0)),
            "latencies_s": [round(float(x), 4) for x in latencies],
        }
    else:
        latency_stats = {
            "count": 0,
            "min": None,
            "median": None,
            "mean": None,
            "max": None,
            "p95": None,
            "p95_note": "No timed detections available.",
            "negative_latency_count": 0,
            "latencies_s": [],
        }

    # False-positive metrics (undefined/NA on zero denominators)
    fp_metrics = {
        "normal_flights_evaluated": normal_flights_evaluated,
        "total_normal_flight_hours": round(total_normal_flight_hours, 6) if normal_flights_evaluated > 0 else None,
        "fp_on_normal_flights": normal_flight_fp_count if normal_flights_evaluated > 0 else None,
        "fp_per_normal_flight": (
            round(normal_flight_fp_count / normal_flights_evaluated, 4)
            if normal_flights_evaluated > 0
            else None
        ),
        "fp_per_normal_flight_hour": (
            round(normal_flight_fp_count / total_normal_flight_hours, 4)
            if (normal_flights_evaluated > 0 and total_normal_flight_hours > 0.0)
            else None
        ),
        "normal_flight_false_alarm_rate": (
            round(normal_flight_fp_count / normal_flights_evaluated, 4)
            if normal_flights_evaluated > 0
            else None
        ),
        "total_fp_across_all_datasets": fp,
    }

    sev_dist = dict(Counter(r.severity for r in all_records))
    str_dist = dict(Counter(r.evidence_strength for r in all_records))
    corr_dist = dict(Counter(r.correlation_type for r in all_records))
    exp_pct = (
        round(100.0 * sum(1 for r in all_records if r.has_explainability) / len(all_records), 2)
        if all_records
        else None
    )
    diag_metrics = {
        "total_records_emitted": len(all_records),
        "duplicate_event_suppression_count": dup_suppressed,
        "severity_distribution": sev_dist,
        "evidence_strength_distribution": str_dist,
        "correlation_type_distribution": corr_dist,
        "explainability_completeness_pct": exp_pct,
    }

    return EvaluationMetrics(
        detector_name=detector_name,
        detector_version=detector_version,
        datasets_evaluated=datasets_evaluated,
        normal_flights_evaluated=normal_flights_evaluated,
        fault_scenarios_evaluated=fault_scenarios_evaluated,
        total_gt_events=len(gt_events),
        tp=tp,
        fp=fp,
        fn=fn,
        duplicate_suppressed_count=dup_suppressed,
        precision=round(precision, 4) if precision is not None else None,
        recall=round(recall, 4) if recall is not None else None,
        f1=round(f1, 4) if f1 is not None else None,
        precision_ci_95=prec_ci,
        recall_ci_95=rec_ci,
        scenario_detection_rate=round(scen_rate, 4) if scen_rate is not None else None,
        detection_rate_by_category=by_category,
        latency_stats_s=latency_stats,
        false_positive_metrics=fp_metrics,
        diagnostic_metrics=diag_metrics,
    )


# ---------------------------------------------------------------------------
# Dataset Evaluation, M3.4.1 vs M3.8 Comparison, and Robustness Stress Suite
# ---------------------------------------------------------------------------

def _dataset_duration_hours(ds: TelemetryDataset) -> float:
    df = ds.dataframe
    if "received_mono_ns" in df.columns and df["received_mono_ns"].notna().sum() >= 2:
        t = df["received_mono_ns"].dropna()
        return max(0.0, float(t.max() - t.min()) / 3.6e12)
    return 0.0


def evaluate_dataset(
    entry: EvaluationDataset,
    *,
    detector_config: MultiSensorDetectorConfig | None = None,
    nav_config: NavigationFeatureConfig | None = None,
    multisensor_config: MultiSensorFeatureConfig | None = None,
    nav_anomaly_config: AnomalyConfig | None = None,
    eval_config: EvaluationConfig | None = None,
    run_m341: bool = True,
) -> dict[str, Any]:
    """Evaluate a single EvaluationDataset with unmodified M3.8 and M3.4.1 detectors."""
    if not isinstance(entry, EvaluationDataset):
        raise EvaluationError("entry must be an EvaluationDataset")
    cfg = eval_config or EvaluationConfig()

    if cfg.verify_dataset_sha256 and entry.expected_sha256 is not None:
        actual_sha = compute_sha256(entry.dataset_path)
        if actual_sha != entry.expected_sha256:
            raise EvaluationError(
                f"SHA-256 mismatch for {entry.dataset_path}: expected {entry.expected_sha256}, observed {actual_sha}"
            )

    gt_events = load_ground_truth_for_dataset(entry)
    ds = load_telemetry_csv(entry.dataset_path)
    duration_h = _dataset_duration_hours(ds)

    nav_features = extract_gps_consistency_features(ds, config=nav_config)
    nav_anomalies = detect_navigation_anomalies(nav_features, config=nav_anomaly_config)
    m38_result = analyze_multisensor_navigation(
        ds,
        nav_config=nav_config,
        multisensor_config=multisensor_config,
        nav_anomaly_config=nav_anomaly_config,
        detector_config=detector_config,
    )

    m38_records = normalize_detector_records(m38_result)
    m38_matches = match_detected_events(gt_events, m38_records, config=cfg)

    m341_records: tuple[NormalizedDetection, ...] = ()
    m341_matches: tuple[EventMatch, ...] = ()
    if run_m341:
        m341_records = normalize_detector_records(nav_anomalies)
        m341_matches = match_detected_events(gt_events, m341_records, config=cfg)

    return {
        "dataset_id": entry.dataset_id,
        "scenario_id": entry.scenario_id,
        "split": entry.split,
        "label_kind": entry.label_kind,
        "flight_status": entry.flight_status,
        "row_count": len(ds.dataframe),
        "duration_hours": round(duration_h, 6),
        "gt_events": gt_events,
        "m3_8_status": m38_result.summary.get("overall_status"),
        "m3_8_highest_severity": m38_result.summary.get("highest_severity"),
        "m3_8_records": m38_records,
        "m3_8_matches": m38_matches,
        "m3_4_1_records": m341_records,
        "m3_4_1_matches": m341_matches,
        "m3_8_report": build_diagnostic_report(m38_result),
    }


def _build_synthetic_nominal_frame(
    *,
    n_steps: int = 80,
    dt_ns: int = 50_000_000,
    start_ns: int = 2_000_000_000_000,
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
    subrate_baro_step: int = 2,
    session_gap_at: int | None = None,
    stale_baro_after_step: int | None = None,
    invalid_wgs84_slice: slice | None = None,
    reverse_ts_pair: tuple[int, int] | None = None,
    inject_accel_spike_slice: slice | None = None,
) -> pd.DataFrame:
    """Create a deterministic in-memory integrity_v2.1 DataFrame for robustness verification."""
    cols = INTEGRITY_V2_1_SCHEMA.columns
    rows: list[dict[str, object]] = []
    lat0, lon0, alt0 = 47.397742, 8.545594, 500.0
    speed = 4.0

    for i in range(n_steps):
        gap_ns = 7_000_000_000 if (session_gap_at is not None and i >= session_gap_at) else 0
        t_ns = start_ns + i * dt_ns + gap_ns
        t_s = i * (dt_ns / 1e9)
        north_m = speed * t_s
        lat = lat0 + north_m / 111_132.0
        t_usec = int(t_ns // 1000)

        def row(msg: str, off: int) -> dict[str, object]:
            r = {c: np.nan for c in cols}
            ts = t_ns + off
            r["received_at_utc"] = (
                f"2026-12-07T11:{(ts // 60_000_000_000) % 60:02d}:"
                f"{(ts // 1_000_000_000) % 60:02d}.{(ts % 1_000_000_000) // 1000:06d}+00:00"
            )
            r["received_mono_ns"] = ts
            r["message_type"] = msg
            r["src_system"] = 1
            r["src_component"] = 1
            return r

        if "HEARTBEAT" in include_streams and i % 10 == 0:
            r = row("HEARTBEAT", 100_000)
            r.update({"hb_type": 2, "hb_autopilot": 12, "hb_base_mode": 157, "hb_system_status": 4})
            rows.append(r)
        if "SYS_STATUS" in include_streams and i % 4 == 0:
            r = row("SYS_STATUS", 200_000)
            r.update({"sys_sensors_present": 47, "sys_sensors_enabled": 47, "sys_sensors_health": 47, "sys_drop_rate_comm_pct": 0.0, "sys_errors_comm": 0})
            rows.append(r)
        if "ATTITUDE" in include_streams:
            r = row("ATTITUDE", 300_000)
            r.update({"time_boot_ms": int(t_ns // 1_000_000), "roll_rad": 0.0, "pitch_rad": 0.0, "yaw_rad": 0.0, "roll_speed_rad_s": 0.0, "pitch_speed_rad_s": 0.0, "yaw_speed_rad_s": 0.0})
            rows.append(r)
        if "GLOBAL_POSITION_INT" in include_streams:
            r = row("GLOBAL_POSITION_INT", 400_000)
            r.update({"time_boot_ms": int(t_ns // 1_000_000), "gpos_latitude_deg": lat, "gpos_longitude_deg": lon0, "gpos_altitude_m": alt0, "gpos_relative_altitude_m": 10.0, "gpos_velocity_x_mps": speed, "gpos_velocity_y_mps": 0.0, "gpos_velocity_z_mps": 0.0, "gpos_heading_deg": 0.0})
            rows.append(r)
        if "LOCAL_POSITION_NED" in include_streams:
            r = row("LOCAL_POSITION_NED", 500_000)
            r.update({"time_boot_ms": int(t_ns // 1_000_000), "position_x_m": north_m, "position_y_m": 0.0, "position_z_m": -10.0, "local_velocity_x_mps": speed, "local_velocity_y_mps": 0.0, "local_velocity_z_mps": 0.0})
            rows.append(r)
        if "ESTIMATOR_STATUS" in include_streams and i % 2 == 0:
            r = row("ESTIMATOR_STATUS", 600_000)
            r.update({"time_usec": t_usec, "time_usec_domain": "boot_us", "est_flags": 831, "est_vel_ratio": 0.01, "est_pos_horiz_ratio": 0.01, "est_pos_vert_ratio": 0.01, "est_mag_ratio": 0.01, "est_hagl_ratio": 0.0, "est_tas_ratio": 0.0, "est_pos_horiz_accuracy_m": 0.15, "est_pos_vert_accuracy_m": 0.25})
            rows.append(r)
        if "HIGHRES_IMU" in include_streams:
            r = row("HIGHRES_IMU", 700_000)
            in_spike = inject_accel_spike_slice is not None and (inject_accel_spike_slice.start <= i < inject_accel_spike_slice.stop)
            upd = 63
            if i % 4 == 0:
                upd |= 448
            if (stale_baro_after_step is None or i < stale_baro_after_step) and (i % subrate_baro_step == 0):
                upd |= 6656
            r.update({
                "time_usec": t_usec, "time_usec_domain": "boot_us",
                "accel_x_mps2": 0.0, "accel_y_mps2": 0.0, "accel_z_mps2": (-9.80665 + 12.0) if in_spike else -9.80665,
                "gyro_x_rad_s": 0.0, "gyro_y_rad_s": 0.0, "gyro_z_rad_s": 0.0,
                "mag_x_gauss": 0.28, "mag_y_gauss": 0.0, "mag_z_gauss": 0.39,
                "abs_pressure_hpa": 954.6, "pressure_alt_m": alt0, "temperature_c": 20.0,
                "imu_fields_updated": upd,
            })
            rows.append(r)
        if "GPS_RAW_INT" in include_streams:
            r = row("GPS_RAW_INT", 800_000)
            is_bad = invalid_wgs84_slice is not None and (invalid_wgs84_slice.start <= i < invalid_wgs84_slice.stop)
            r.update({
                "time_usec": t_usec, "time_usec_domain": "boot_us", "gps_fix_type": 3,
                "gps_latitude_deg": 95.0 if is_bad else lat,
                "gps_longitude_deg": 185.0 if is_bad else lon0,
                "gps_altitude_m": alt0, "gps_velocity_mps": speed, "gps_course_deg": 0.0,
                "satellites_visible": 10, "gps_hdop": 0.8, "gps_vdop": 1.0,
                "gps_h_acc_m": 0.5, "gps_v_acc_m": 0.8, "gps_position_valid": True,
            })
            rows.append(r)

    df = pd.DataFrame(rows, columns=cols)
    int_cols = (
        "received_mono_ns", "src_system", "src_component", "time_usec", "time_boot_ms",
        "gps_fix_type", "satellites_visible", "imu_fields_updated", "hb_type", "hb_autopilot",
        "hb_base_mode", "hb_system_status", "est_flags", "sys_sensors_present",
        "sys_sensors_enabled", "sys_sensors_health", "sys_errors_comm",
    )
    for col in int_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype("Int64")
    if reverse_ts_pair is not None and len(df) > max(reverse_ts_pair):
        a, b = reverse_ts_pair
        va = df.at[a, "received_mono_ns"]
        vb = df.at[b, "received_mono_ns"]
        df.at[a, "received_mono_ns"] = vb
        df.at[b, "received_mono_ns"] = va
    else:
        df = df.sort_values("received_mono_ns", kind="mergesort").reset_index(drop=True)
    return df


def _in_memory_dataset(df: pd.DataFrame, name: str) -> TelemetryDataset:
    return TelemetryDataset(
        dataframe=df,
        schema_version="integrity_v2.1",
        schema_profile=INTEGRITY_V2_1_SCHEMA,
        source_path=Path(name),
        metadata={"synthetic_robustness_fixture": True},
    )


def evaluate_robustness_suite(
    detector_config: MultiSensorDetectorConfig | None = None,
) -> dict[str, Any]:
    """Run controlled read-only robustness checks under M3.9 across degraded telemetry conditions."""
    scenarios: list[dict[str, Any]] = []

    # 1. Missing streams (ATTITUDE & HIGHRES_IMU absent) -> must yield insufficient_evidence / LIMITED, not physical fault
    ds_miss = _in_memory_dataset(
        _build_synthetic_nominal_frame(include_streams=("HEARTBEAT", "SYS_STATUS", "GPS_RAW_INT", "GLOBAL_POSITION_INT")),
        "robustness_missing_streams.csv",
    )
    res_miss = analyze_multisensor_navigation(ds_miss, detector_config=detector_config)
    scenarios.append({
        "check_id": "missing_streams",
        "overall_status": res_miss.summary["overall_status"],
        "event_codes": [e.event_code for e in res_miss.events],
        "physical_faults_claimed": sum(d.independent_physical_sensor_count for d in res_miss.correlated_diagnostics),
        "passed": (
            res_miss.summary["overall_status"] == "insufficient_evidence"
            and "MS_QUAL_MISSING_REQUIRED_STREAMS" in {e.event_code for e in res_miss.events}
            and all(d.evidence_strength == "LIMITED" for d in res_miss.correlated_diagnostics)
        ),
    })

    # 2. Stale barometer updates (> 2.0 s gap) -> emits quality gap advisory, not false barometer fault
    ds_stale = _in_memory_dataset(
        _build_synthetic_nominal_frame(n_steps=80, stale_baro_after_step=10),
        "robustness_stale_baro.csv",
    )
    res_stale = analyze_multisensor_navigation(ds_stale, detector_config=detector_config)
    codes_stale = {e.event_code for e in res_stale.events}
    scenarios.append({
        "check_id": "stale_telemetry_gap",
        "overall_status": res_stale.summary["overall_status"],
        "event_codes": sorted(codes_stale),
        "passed": (
            "MS_QUAL_BARO_STALE_GAP" in codes_stale
            and not any(c.startswith("MS_BARO_") for c in codes_stale)
        ),
    })

    # 3. Invalid WGS-84 coordinates -> handled gracefully via NAV_DATA_INVALID_COORDINATES (no crash, quality advisory)
    ds_inv = _in_memory_dataset(
        _build_synthetic_nominal_frame(n_steps=50, invalid_wgs84_slice=slice(15, 25)),
        "robustness_invalid_fields.csv",
    )
    res_inv = analyze_multisensor_navigation(ds_inv, detector_config=detector_config)
    codes_inv = {e.event_code for e in res_inv.events}
    scenarios.append({
        "check_id": "invalid_wgs84_fields",
        "overall_status": res_inv.summary["overall_status"],
        "event_codes": sorted(codes_inv),
        "passed": (
            "NAV_DATA_INVALID_COORDINATES" in codes_inv
            and res_inv.summary["overall_status"] == "quality_advisory"
        ),
    })

    # 4. Different message rates (barometer every 4 steps vs 2 steps, 10Hz-equivalent GPS cadence) -> 0 false alarms
    ds_rate = _in_memory_dataset(
        _build_synthetic_nominal_frame(n_steps=40, dt_ns=100_000_000, subrate_baro_step=4),
        "robustness_altered_rate.csv",
    )
    res_rate = analyze_multisensor_navigation(ds_rate, detector_config=detector_config)
    scenarios.append({
        "check_id": "altered_message_rate_nominal",
        "overall_status": res_rate.summary["overall_status"],
        "event_codes": [e.event_code for e in res_rate.events],
        "passed": res_rate.summary["overall_status"] == "nominal" and len(res_rate.events) == 0,
    })

    # 5. Session boundary (>5s gap splitting into session 0 and session 1) + accel spike near boundary -> strictly isolated
    ds_sess = _in_memory_dataset(
        _build_synthetic_nominal_frame(n_steps=60, session_gap_at=30, inject_accel_spike_slice=slice(26, 34)),
        "robustness_session_boundary.csv",
    )
    res_sess = analyze_multisensor_navigation(ds_sess, detector_config=detector_config)
    sess_ids = sorted({e.session_id for e in res_sess.events if e.event_code == "MS_IMU_ACCEL_SPIKE" and e.session_id is not None})
    diag_sess = sorted({d.session_id for d in res_sess.correlated_diagnostics if d.session_id is not None})
    scenarios.append({
        "check_id": "session_boundary_isolation",
        "overall_status": res_sess.summary["overall_status"],
        "session_ids_detected": sess_ids,
        "diagnostic_sessions": diag_sess,
        "passed": sess_ids == [0, 1] and diag_sess == [0, 1],
    })

    # 6. Degraded timestamp quality (non-monotonic host timestamp regression) -> detected as telemetry_quality_issue
    ds_ts = _in_memory_dataset(
        _build_synthetic_nominal_frame(n_steps=30, reverse_ts_pair=(20, 21)),
        "robustness_timestamp_regression.csv",
    )
    res_ts = analyze_multisensor_navigation(ds_ts, detector_config=detector_config)
    codes_ts = {e.event_code for e in res_ts.events}
    scenarios.append({
        "check_id": "degraded_timestamp_ordering",
        "overall_status": res_ts.summary["overall_status"],
        "event_codes": sorted(codes_ts),
        "passed": any(c in codes_ts for c in ("MS_QUAL_TIMESTAMP_DISCONTINUITY", "MS_QUAL_GPS_STREAM_GAP")),
    })

    return {
        "total_checks": len(scenarios),
        "passed_checks": sum(1 for s in scenarios if s["passed"]),
        "all_passed": all(s["passed"] for s in scenarios),
        "checks": scenarios,
    }


def evaluate_scenario_registry(
    registry: Sequence[EvaluationDataset] | None = None,
    *,
    repo_root: str | Path = ".",
    detector_config: MultiSensorDetectorConfig | None = None,
    nav_config: NavigationFeatureConfig | None = None,
    multisensor_config: MultiSensorFeatureConfig | None = None,
    nav_anomaly_config: AnomalyConfig | None = None,
    eval_config: EvaluationConfig | None = None,
    include_calibration_dev: bool = True,
    run_robustness: bool = True,
) -> EvaluationReport:
    """Evaluate all eligible scenarios in a dataset registry for both M3.4.1 and M3.8."""
    cfg = eval_config or EvaluationConfig()
    reg = tuple(registry) if registry is not None else build_default_dataset_registry(repo_root)

    eligible = [
        d
        for d in reg
        if d.eligible_for_evaluation
        and (include_calibration_dev or d.split == "held_out")
    ]

    all_gt: list[GroundTruthEvent] = []
    m38_all_records: list[NormalizedDetection] = []
    m38_all_matches: list[EventMatch] = []
    m341_all_records: list[NormalizedDetection] = []
    m341_all_matches: list[EventMatch] = []

    per_ds_summaries: list[dict[str, Any]] = []
    normal_count = 0
    normal_hours = 0.0
    m38_normal_fp = 0
    m341_normal_fp = 0
    fault_scenarios = 0
    m38_fault_scen_det = 0
    m341_fault_scen_det = 0

    group_buckets: dict[str, dict[str, Any]] = {}

    def _get_bucket(grp: str) -> dict[str, Any]:
        if grp not in group_buckets:
            group_buckets[grp] = {
                "datasets": 0,
                "normal_count": 0,
                "normal_hours": 0.0,
                "m38_normal_fp": 0,
                "m341_normal_fp": 0,
                "fault_scenarios": 0,
                "m38_fault_det": 0,
                "m341_fault_det": 0,
                "gt": [],
                "m38_recs": [],
                "m38_matches": [],
                "m341_recs": [],
                "m341_matches": [],
            }
        return group_buckets[grp]

    for entry in eligible:
        res = evaluate_dataset(
            entry,
            detector_config=detector_config,
            nav_config=nav_config,
            multisensor_config=multisensor_config,
            nav_anomaly_config=nav_anomaly_config,
            eval_config=cfg,
            run_m341=True,
        )
        gt = list(res["gt_events"])
        all_gt.extend(gt)
        m38_all_records.extend(res["m3_8_records"])
        m38_all_matches.extend(res["m3_8_matches"])
        m341_all_records.extend(res["m3_4_1_records"])
        m341_all_matches.extend(res["m3_4_1_matches"])

        grp_key = entry.evaluation_group or (
            "heldout_normal" if (entry.split == "held_out" and entry.label_kind == "normal_flight")
            else "heldout_unseen_fault" if (entry.split == "held_out" and entry.label_kind == "injected_fault")
            else "calibration_normal" if entry.split == "calibration"
            else "development_fault_benchmark"
        )
        b = _get_bucket(grp_key)
        b["datasets"] += 1
        b["gt"].extend(gt)
        b["m38_recs"].extend(res["m3_8_records"])
        b["m38_matches"].extend(res["m3_8_matches"])
        b["m341_recs"].extend(res["m3_4_1_records"])
        b["m341_matches"].extend(res["m3_4_1_matches"])

        if entry.label_kind == "normal_flight":
            normal_count += 1
            normal_hours += res["duration_hours"]
            fp38 = sum(1 for m in res["m3_8_matches"] if m.outcome == "FP")
            fp341 = sum(1 for m in res["m3_4_1_matches"] if m.outcome == "FP")
            m38_normal_fp += fp38
            m341_normal_fp += fp341
            b["normal_count"] += 1
            b["normal_hours"] += res["duration_hours"]
            b["m38_normal_fp"] += fp38
            b["m341_normal_fp"] += fp341
        elif entry.label_kind == "injected_fault":
            fault_scenarios += 1
            det38 = any(m.outcome == "TP" for m in res["m3_8_matches"])
            det341 = any(m.outcome == "TP" for m in res["m3_4_1_matches"])
            if det38:
                m38_fault_scen_det += 1
            if det341:
                m341_fault_scen_det += 1
            b["fault_scenarios"] += 1
            b["m38_fault_det"] += int(det38)
            b["m341_fault_det"] += int(det341)

        per_ds_summaries.append(
            {
                "dataset_id": entry.dataset_id,
                "scenario_id": entry.scenario_id,
                "split": entry.split,
                "evaluation_group": grp_key,
                "label_kind": entry.label_kind,
                "flight_status": entry.flight_status,
                "row_count": res["row_count"],
                "duration_hours": res["duration_hours"],
                "gt_events": [g.to_dict() for g in gt],
                "m3_8_status": res["m3_8_status"],
                "m3_8_highest_severity": res["m3_8_highest_severity"],
                "m3_8_records": [r.to_dict() for r in res["m3_8_records"]],
                "m3_8_matches": [m.to_dict() for m in res["m3_8_matches"]],
                "m3_4_1_records": [r.to_dict() for r in res["m3_4_1_records"]],
                "m3_4_1_matches": [m.to_dict() for m in res["m3_4_1_matches"]],
            }
        )

    m38_metrics = calculate_event_metrics(
        m38_all_matches,
        all_gt,
        m38_all_records,
        detector_name="M3.8",
        detector_version=cfg.detector_version,
        datasets_evaluated=len(eligible),
        normal_flights_evaluated=normal_count,
        fault_scenarios_evaluated=fault_scenarios,
        fault_scenarios_detected=m38_fault_scen_det,
        normal_flight_fp_count=m38_normal_fp,
        total_normal_flight_hours=normal_hours,
        config=cfg,
    )
    m341_metrics = calculate_event_metrics(
        m341_all_matches,
        all_gt,
        m341_all_records,
        detector_name="M3.4.1",
        detector_version="M3.4.1-v1",
        datasets_evaluated=len(eligible),
        normal_flights_evaluated=normal_count,
        fault_scenarios_evaluated=fault_scenarios,
        fault_scenarios_detected=m341_fault_scen_det,
        normal_flight_fp_count=m341_normal_fp,
        total_normal_flight_hours=normal_hours,
        config=cfg,
    )

    # Head-to-head comparison over IDENTICAL eligible datasets & IDENTICAL ground-truth matching
    missed_m341 = [
        p["scenario_id"]
        for p in per_ds_summaries
        if p["label_kind"] == "injected_fault" and not any(m["outcome"] == "TP" for m in p["m3_4_1_matches"])
    ]
    missed_m38 = [
        p["scenario_id"]
        for p in per_ds_summaries
        if p["label_kind"] == "injected_fault" and not any(m["outcome"] == "TP" for m in p["m3_8_matches"])
    ]
    category_breakdown: dict[str, Any] = {}
    for grp_name, b in sorted(group_buckets.items()):
        m38_grp = calculate_event_metrics(
            b["m38_matches"],
            b["gt"],
            b["m38_recs"],
            detector_name="M3.8",
            detector_version=cfg.detector_version,
            datasets_evaluated=b["datasets"],
            normal_flights_evaluated=b["normal_count"],
            fault_scenarios_evaluated=b["fault_scenarios"],
            fault_scenarios_detected=b["m38_fault_det"],
            normal_flight_fp_count=b["m38_normal_fp"],
            total_normal_flight_hours=b["normal_hours"],
            config=cfg,
        )
        m341_grp = calculate_event_metrics(
            b["m341_matches"],
            b["gt"],
            b["m341_recs"],
            detector_name="M3.4.1",
            detector_version="M3.4.1-v1",
            datasets_evaluated=b["datasets"],
            normal_flights_evaluated=b["normal_count"],
            fault_scenarios_evaluated=b["fault_scenarios"],
            fault_scenarios_detected=b["m341_fault_det"],
            normal_flight_fp_count=b["m341_normal_fp"],
            total_normal_flight_hours=b["normal_hours"],
            config=cfg,
        )
        category_breakdown[grp_name] = {
            "m3_8": m38_grp.to_dict(),
            "m3_4_1": m341_grp.to_dict(),
        }

    comparison = {
        "evaluation_population_identical": True,
        "datasets_evaluated": len(eligible),
        "fault_scenarios_evaluated": fault_scenarios,
        "m3_4_1_detected_episodes": m341_metrics.tp,
        "m3_8_detected_episodes": m38_metrics.tp,
        "m3_4_1_missed_scenarios": missed_m341,
        "m3_8_missed_scenarios": missed_m38,
        "m3_4_1_tp": m341_metrics.tp,
        "m3_4_1_fp": m341_metrics.fp,
        "m3_4_1_fn": m341_metrics.fn,
        "m3_4_1_precision": m341_metrics.precision,
        "m3_4_1_recall": m341_metrics.recall,
        "m3_4_1_f1": m341_metrics.f1,
        "m3_8_tp": m38_metrics.tp,
        "m3_8_fp": m38_metrics.fp,
        "m3_8_fn": m38_metrics.fn,
        "m3_8_precision": m38_metrics.precision,
        "m3_8_recall": m38_metrics.recall,
        "m3_8_f1": m38_metrics.f1,
        "category_breakdown": category_breakdown,
        "where_m38_adds_value": (
            "Detects open-loop and disarmed IMU accelerometer/gyroscope faults, barometer faults, magnetometer disturbances, "
            "and concurrent multi-sensor corroborations invisible to GPS-vs-fused position comparison alone, "
            "adds onset localization for GPS missingness via MS_QUAL_GPS_STREAM_GAP, and consolidates multi-burst "
            "manifestations via causal correlation."
        ),
        "where_m38_does_not_improve": (
            "Pure single-axis GPS position offset/drift/freeze without IMU/baro/mag perturbation yields similar onset timing "
            "to M3.4.1 because inertial sensors remain physically nominal; stationary GPS-stuck handshake still produces "
            "zero divergence without motion."
        ),
    }

    robustness = evaluate_robustness_suite(detector_config=detector_config) if run_robustness else {"skipped": True}

    heldout_eligible = [d for d in reg if d.split == "held_out" and d.eligible_for_evaluation]
    heldout_normal = [d for d in heldout_eligible if d.label_kind == "normal_flight"]
    heldout_fault = [d for d in heldout_eligible if d.label_kind == "injected_fault"]
    heldout_unseen = [d for d in heldout_fault if d.evaluation_group == "heldout_unseen_fault"]
    heldout_replications = [d for d in heldout_fault if d.evaluation_group == "heldout_known_replication"]
    heldout_closed_loop_fault = [
        d for d in heldout_fault if d.evaluation_group not in ("heldout_unseen_fault", "heldout_known_replication")
    ]
    run03_pending = any(
        d.dataset_id == "run03_heldout_flight" and not d.eligible_for_evaluation for d in reg
    )
    blocking_gaps: list[str] = []
    if len(heldout_normal) == 0:
        blocking_gaps.append("Independent held-out normal flight baselines (Run02, Run03) not yet collected.")
    elif run03_pending:
        blocking_gaps.append("Additional planned held-out normal flight baseline (Run03) not yet collected.")
    if len(heldout_fault) == 0:
        blocking_gaps.append(
            "Independent held-out fault scenarios (unseen airborne SITL or fresh fault flights) unavailable."
        )
    elif len(heldout_closed_loop_fault) == 0:
        blocking_gaps.append(
            "Closed-loop airborne SITL fault flights (Tier 3) have not yet been collected (M3.9.2 fault scenarios are offline held-out injections without EKF2 feedback)."
        )

    validation_status = {
        "m3_9_fully_validated": bool(heldout_normal and heldout_closed_loop_fault),
        "m3_9_offline_heldout_validated": bool(heldout_normal and heldout_unseen and heldout_replications),
        "held_out_normal_flights_available": len(heldout_normal),
        "held_out_fault_scenarios_available": len(heldout_fault),
        "held_out_unseen_fault_scenarios_available": len(heldout_unseen),
        "held_out_known_replication_scenarios_available": len(heldout_replications),
        "held_out_closed_loop_fault_flights_available": len(heldout_closed_loop_fault),
        "calibration_normal_flights": len([d for d in reg if d.split == "calibration" and d.label_kind == "normal_flight" and d.eligible_for_evaluation]),
        "development_fault_scenarios": len([d for d in reg if d.split == "development" and d.label_kind == "injected_fault" and d.eligible_for_evaluation]),
        "blocking_gaps": blocking_gaps,
    }

    total_h = round(normal_hours, 4)
    if len(heldout_normal) == 0:
        scope_note = (
            "All current eligible scenarios (Run01 calibration + Stage A derived from Run01 + Stage B disarmed captures) "
            "belong to calibration/development data; results do NOT constitute independent held-out generalization proof."
        )
    elif len(heldout_closed_loop_fault) == 0 and len(heldout_fault) > 0:
        scope_note = (
            f"Evaluated {len(heldout_normal)} independent held-out normal flights, {len(heldout_unseen)} held-out unseen-fault scenarios, "
            f"and {len(heldout_replications)} held-out known-fault replications cleanly separated; closed-loop armed SITL fault flights remain pending."
        )
    else:
        scope_note = (
            f"Evaluated {len(heldout_normal)} independent held-out normal flight(s) ({normal_count} total normal flights, "
            f"{total_h:.4f} h); independent held-out fault flights remain pending ({len(heldout_fault)} available), so "
            "fault generalization remains unvalidated on unseen fault trajectories."
        )

    stat_limitations = (
        scope_note,
        f"Small scenario sample size (N_fault={fault_scenarios}, N_normal={normal_count}): Wilson 95% confidence intervals remain wide even at 100% point recall.",
        "Offline fault injections within the same source flight (Run01, Run02, or Run03) share that source trajectory and do not reproduce closed-loop EKF2 feedback or PX4 failsafe behavior.",
        f"Zero observed false positives on {normal_count} normal flight(s) ({total_h:.4f} h) does not establish a zero false-positive rate in unseen weather, wind, or urban RF conditions.",
        "Telemetry gaps detected before recorded command ACK times produce genuine negative latencies (e.g., MS_QUAL_GPS_STREAM_GAP anchored to last pre-dropout packet); preserved without clamping.",
    )

    provenance = {
        "milestone": "M3.9",
        "detector_version": cfg.detector_version,
        "include_calibration_dev": include_calibration_dev,
        "eval_config": {
            "onset_tolerance_ns": cfg.onset_tolerance_ns,
            "end_tolerance_ns": cfg.end_tolerance_ns,
            "min_overlap_ns": cfg.min_overlap_ns,
            "require_category_match": cfg.require_category_match,
            "require_source_session_match": cfg.require_source_session_match,
            "confidence_level": cfg.confidence_level,
            "min_p95_samples": cfg.min_p95_samples,
        },
        "zero_detector_modification": True,
    }

    return EvaluationReport(
        registry=reg,
        m3_8_metrics=m38_metrics,
        m3_4_1_metrics=m341_metrics,
        comparison=comparison,
        per_dataset_results=tuple(per_ds_summaries),
        robustness_results=robustness,
        independent_validation_status=validation_status,
        statistical_limitations=stat_limitations,
        provenance=provenance,
    )


def build_evaluation_report(report: EvaluationReport) -> dict[str, Any]:
    """Serialize an EvaluationReport into a structured, JSON-ready dictionary."""
    if not isinstance(report, EvaluationReport):
        raise EvaluationError("report must be an EvaluationReport")
    return report.to_dict()


__all__ = [
    "DatasetSplit",
    "EvaluationConfig",
    "EvaluationDataset",
    "EvaluationError",
    "EvaluationMetrics",
    "EvaluationReport",
    "EventMatch",
    "FlightStatus",
    "GroundTruthEvent",
    "LabelKind",
    "MatchOutcome",
    "NormalizedDetection",
    "PROTECTED_DATASET_SHA256",
    "build_default_dataset_registry",
    "build_evaluation_report",
    "calculate_detection_latency",
    "calculate_event_metrics",
    "compute_sha256",
    "evaluate_dataset",
    "evaluate_robustness_suite",
    "evaluate_scenario_registry",
    "load_ground_truth_for_dataset",
    "match_detected_events",
    "normalize_detector_records",
    "wilson_confidence_interval",
]
