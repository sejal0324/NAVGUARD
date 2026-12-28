"""NAVGUARD M3.8 — Unified Explainable Multi-Sensor Anomaly Detection Engine.

Combines M3.2 telemetry quality analysis, M3.3.3 GPS-vs-fused-position features,
M3.4.1 navigation anomaly events, and M3.6 multi-sensor IMU/mag/baro/estimator/system
features into a single rule-based, evidence-driven diagnostic result.

Scope constraints:
- Rule-based and deterministic (no ML/DL, no percentage confidence scores).
- Read-only telemetry analysis; preserves coupled EKF2 caveats and never claims
  real-world RF GPS spoofing proof from SITL or telemetry residuals alone.
- Causal same-(src_system, src_component, session_id) correlation without future leakage.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
import json
import math
from typing import Any, Literal, Mapping, Sequence

import pandas as pd

from telemetry_analysis.anomaly_detector import (
    AnomalyConfig,
    AnomalyDetectionResult,
    AnomalyEvent,
    detect_navigation_anomalies,
)
from telemetry_analysis.applicability import (
    INTEGRITY_MESSAGE_TYPES,
    LEGACY_MESSAGE_TYPES,
)
from telemetry_analysis.loader import TelemetryDataset
from telemetry_analysis.multisensor_features import (
    FEATURE_STATUS_VALID,
    MultiSensorFeatureConfig,
    MultiSensorFeatureResult,
    extract_multisensor_features,
)
from telemetry_analysis.navigation_features import (
    NavigationFeatureConfig,
    NavigationFeatureResult,
    extract_gps_consistency_features,
)
from telemetry_analysis.quality_analyzer import analyze_telemetry_quality

UnifiedSeverity = Literal["INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"]
EvidenceStrength = Literal["LIMITED", "MODERATE", "STRONG"]
CorrelationType = Literal[
    "single_sensor_anomaly",
    "multi_sensor_corroborated_anomaly",
    "correlated_estimator_and_physical_sensor",
    "navigation_inconsistency",
    "telemetry_quality_issue",
    "insufficient_evidence",
]

SEVERITY_ORDER: dict[str, int] = {
    "INFO": 0,
    "LOW": 1,
    "MEDIUM": 2,
    "HIGH": 3,
    "CRITICAL": 4,
}

GRAVITY_MPS2 = 9.80665

# Physical sensor modality families vs coupled/quality domains.
# Estimator outputs (EKF2 states/flags/ATTITUDE/GPOS/LPN) are coupled and NEVER
# counted as independent physical sensors when grading multi-sensor corroboration.
PHYSICAL_SENSOR_FAMILIES: frozenset[str] = frozenset(
    {"gps", "imu_accel", "imu_gyro", "magnetometer", "barometer"}
)
ESTIMATOR_FAMILY = "estimator"
TELEMETRY_QUALITY_FAMILY = "telemetry_quality"

# MAV_SYS_STATUS_SENSOR non-GPS bitmasks (GPS handled by M3.4.1 / NAV_GPS_SENSOR_UNHEALTHY)
_NON_GPS_SYS_STATUS_MASKS: tuple[tuple[int, str, str], ...] = (
    (1, "imu_gyro", "3d_gyro"),
    (2, "imu_accel", "3d_accel"),
    (4, "magnetometer", "3d_mag"),
    (8, "barometer", "abs_pressure_baro"),
)

_BASELINE_LIMITATIONS: tuple[str, ...] = (
    "Rule-based telemetry consistency engine: detects observable disagreements across "
    "recorded MAVLink streams and does not use ML/DL or probabilistic confidence scores.",
    "SITL/PX4 estimator outputs (GLOBAL_POSITION_INT, LOCAL_POSITION_NED, ATTITUDE, "
    "ESTIMATOR_STATUS) are coupled EKF2 estimates rather than independent ground truth.",
    "Observable anomalies (residual divergence, IMU biases/spikes, EKF2 aiding rejection) "
    "cannot by themselves distinguish RF spoofing from sensor hardware faults, wiring glitches, "
    "magnetic interference, barometric datum drift, or estimator configuration effects.",
    "Correlation groups temporal evidence within causal windows inside identical "
    "(src_system, src_component, session_id) boundaries; missing or stale streams yield "
    "INSUFFICIENT_EVIDENCE / LIMITED strength rather than confirmed physical fault claims.",
)


class MultiSensorDetectionError(ValueError):
    """Raised when M3.8 multi-sensor detection inputs or config are invalid."""


@dataclass(frozen=True)
class MultiSensorDetectorConfig:
    """Explicit, empirically grounded thresholds for M3.8 unified anomaly detection."""

    # Correlation & temporal clustering
    correlation_window_ns: int = 2_000_000_000  # 2.0 s
    cluster_gap_ns: int = 1_500_000_000  # 1.5 s intra-rule contiguity gap

    # Group A: M3.6 GPS vs fused kinematic consistency (beyond scalar horizontal position)
    gps_speed_diff_threshold_mps: float = 0.75
    gps_course_diff_threshold_deg: float = 20.0
    min_nav_diff_samples: int = 3

    # Group B: IMU accelerometer & gyroscope consistency
    # Calibrated against Run01 nominal dynamic flight (max |ned_sf| = 2.68 m/s^2 for <=31 samples;
    # max disarmed |ned_sf| = 0.020 m/s^2; max gyro_vs_att_rate_vector_diff = 0.040 rad/s).
    accel_norm_min_mps2: float = 4.5
    accel_norm_max_mps2: float = 16.5
    accel_vert_residual_spike_mps2: float = 4.0
    accel_vert_residual_sustained_mps2: float = 1.2
    min_sustained_accel_samples: int = 100  # ~2.0 s at 50 Hz
    disarmed_accel_residual_mps2: float = 0.25
    min_disarmed_imu_samples: int = 10

    gyro_norm_max_rad_s: float = 8.0
    gyro_att_rate_diff_warn_rad_s: float = 0.05
    gyro_att_rate_diff_high_rad_s: float = 0.15
    min_gyro_diff_samples: int = 5
    min_sustained_gyro_samples: int = 50

    # Group C: Magnetometer
    mag_norm_min_gauss: float = 0.20
    mag_norm_max_gauss: float = 0.75
    enable_mag_heading_check: bool = True
    mag_heading_diff_threshold_deg: float = 35.0
    min_mag_anomaly_samples: int = 5

    # Group D: Barometer
    baro_alt_step_diff_threshold_m: float = 3.0
    baro_session_alt_diff_threshold_m: float = 5.0
    min_baro_anomaly_samples: int = 5
    min_baro_session_drift_samples: int = 10

    # Group E: Coupled EKF2 Estimator
    est_innovation_warn_ratio: float = 0.50
    est_innovation_high_ratio: float = 1.00
    min_est_anomaly_samples: int = 3
    min_est_flag_samples: int = 2

    # Group F: System Health & Telemetry Quality
    max_comm_drop_rate_pct: float = 5.0
    min_sys_health_fault_samples: int = 3
    max_imu_stream_gap_s: float = 2.0
    max_mag_baro_stale_gap_s: float = 2.0
    max_gps_stream_gap_s: float = 2.0
    emit_quality_advisories: bool = True

    def __post_init__(self) -> None:
        if self.correlation_window_ns < 0:
            raise MultiSensorDetectionError("correlation_window_ns must be >= 0")
        if self.cluster_gap_ns < 0:
            raise MultiSensorDetectionError("cluster_gap_ns must be >= 0")
        if self.gps_speed_diff_threshold_mps <= 0:
            raise MultiSensorDetectionError("gps_speed_diff_threshold_mps must be > 0")
        if not (0 < self.gps_course_diff_threshold_deg <= 180):
            raise MultiSensorDetectionError("gps_course_diff_threshold_deg must be in (0, 180]")
        if self.accel_norm_min_mps2 < 0 or self.accel_norm_max_mps2 <= self.accel_norm_min_mps2:
            raise MultiSensorDetectionError("accel_norm bounds invalid")
        if self.accel_vert_residual_spike_mps2 <= 0 or self.accel_vert_residual_sustained_mps2 <= 0:
            raise MultiSensorDetectionError("accel vertical residual thresholds must be > 0")
        if self.gyro_att_rate_diff_warn_rad_s <= 0 or self.gyro_att_rate_diff_high_rad_s < self.gyro_att_rate_diff_warn_rad_s:
            raise MultiSensorDetectionError("gyro_att_rate_diff thresholds invalid")
        if self.mag_norm_min_gauss < 0 or self.mag_norm_max_gauss <= self.mag_norm_min_gauss:
            raise MultiSensorDetectionError("mag_norm bounds invalid")
        if self.baro_alt_step_diff_threshold_m <= 0 or self.baro_session_alt_diff_threshold_m <= 0:
            raise MultiSensorDetectionError("baro thresholds must be > 0")
        if self.est_innovation_warn_ratio <= 0 or self.est_innovation_high_ratio < self.est_innovation_warn_ratio:
            raise MultiSensorDetectionError("estimator innovation thresholds invalid")
        for attr in (
            "min_nav_diff_samples",
            "min_sustained_accel_samples",
            "min_disarmed_imu_samples",
            "min_gyro_diff_samples",
            "min_sustained_gyro_samples",
            "min_mag_anomaly_samples",
            "min_baro_anomaly_samples",
            "min_baro_session_drift_samples",
            "min_est_anomaly_samples",
            "min_est_flag_samples",
            "min_sys_health_fault_samples",
        ):
            if getattr(self, attr) < 1:
                raise MultiSensorDetectionError(f"{attr} must be >= 1")


def _to_builtin(value: Any) -> Any:
    """Convert numpy/pandas scalars and containers into pure JSON-safe Python objects."""
    if value is None:
        return None
    if isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return None if (math.isnan(value) or math.isinf(value)) else float(value)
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


def _safe_int(val: Any) -> int | None:
    b = _to_builtin(val)
    if b is None:
        return None
    return int(b)


def _safe_float(val: Any) -> float | None:
    b = _to_builtin(val)
    if b is None:
        return None
    return float(b)


@dataclass(frozen=True)
class UnifiedAnomalyEvent:
    """One explainable single-rule anomaly or telemetry quality finding."""

    event_id: str
    event_code: str
    category: str
    severity: UnifiedSeverity
    start_time: int | None
    end_time: int | None
    duration: float | None
    sample_count: int
    source_system: int | None
    source_component: int | None
    session_id: int | None
    evidence: Mapping[str, Any]
    contributing_signals: tuple[str, ...]
    explanation: str
    limitations: tuple[str, ...]
    related_event_ids: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "event_code": self.event_code,
            "category": self.category,
            "severity": self.severity,
            "start_time": _to_builtin(self.start_time),
            "end_time": _to_builtin(self.end_time),
            "duration": _to_builtin(self.duration),
            "sample_count": int(self.sample_count),
            "source_system": _to_builtin(self.source_system),
            "source_component": _to_builtin(self.source_component),
            "session_id": _to_builtin(self.session_id),
            "evidence": _to_builtin(dict(self.evidence)),
            "contributing_signals": list(self.contributing_signals),
            "explanation": self.explanation,
            "limitations": list(self.limitations),
            "related_event_ids": list(self.related_event_ids),
        }


@dataclass(frozen=True)
class CorrelatedDiagnostic:
    """Correlated diagnostic synthesis across temporally related events in one source/session."""

    diagnostic_id: str
    correlation_type: CorrelationType
    severity: UnifiedSeverity
    evidence_strength: EvidenceStrength
    start_time: int | None
    end_time: int | None
    duration: float | None
    source_system: int | None
    source_component: int | None
    session_id: int | None
    event_ids: tuple[str, ...]
    event_codes: tuple[str, ...]
    contributing_signals: tuple[str, ...]
    independent_physical_sensor_count: int
    includes_estimator_evidence: bool
    summary: str
    what_was_observed: tuple[str, ...]
    why_classified: str
    alternative_explanations: tuple[str, ...]
    missing_telemetry: tuple[str, ...]
    cannot_conclude: tuple[str, ...]
    limitations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "diagnostic_id": self.diagnostic_id,
            "correlation_type": self.correlation_type,
            "severity": self.severity,
            "evidence_strength": self.evidence_strength,
            "start_time": _to_builtin(self.start_time),
            "end_time": _to_builtin(self.end_time),
            "duration": _to_builtin(self.duration),
            "source_system": _to_builtin(self.source_system),
            "source_component": _to_builtin(self.source_component),
            "session_id": _to_builtin(self.session_id),
            "event_ids": list(self.event_ids),
            "event_codes": list(self.event_codes),
            "contributing_signals": list(self.contributing_signals),
            "independent_physical_sensor_count": int(self.independent_physical_sensor_count),
            "includes_estimator_evidence": bool(self.includes_estimator_evidence),
            "summary": self.summary,
            "what_was_observed": list(self.what_was_observed),
            "why_classified": self.why_classified,
            "alternative_explanations": list(self.alternative_explanations),
            "missing_telemetry": list(self.missing_telemetry),
            "cannot_conclude": list(self.cannot_conclude),
            "limitations": list(self.limitations),
        }


@dataclass(frozen=True)
class MultiSensorDetectionResult:
    """Complete M3.8 unified explainable detection result."""

    events: tuple[UnifiedAnomalyEvent, ...]
    events_frame: pd.DataFrame
    correlated_diagnostics: tuple[CorrelatedDiagnostic, ...]
    summary: Mapping[str, Any]
    provenance: Mapping[str, Any]
    limitations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "events": [e.to_dict() for e in self.events],
            "correlated_diagnostics": [d.to_dict() for d in self.correlated_diagnostics],
            "summary": _to_builtin(dict(self.summary)),
            "provenance": _to_builtin(dict(self.provenance)),
            "limitations": list(self.limitations),
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=False)


# ---------------------------------------------------------------------------
# Internal helpers: episode clustering & event conversion
# ---------------------------------------------------------------------------

def _calc_duration_s(start_ns: int | None, end_ns: int | None) -> float | None:
    if start_ns is None or end_ns is None:
        return None
    return max(0.0, (int(end_ns) - int(start_ns)) / 1e9)


def _group_boolean_runs(
    df: pd.DataFrame,
    mask: pd.Series,
    *,
    min_samples: int,
    max_gap_ns: int,
) -> list[pd.DataFrame]:
    """Extract contiguous True runs within the same (src_system, src_component, session_id)
    and without jumping across gaps > max_gap_ns."""
    if df.empty or not bool(mask.any()):
        return []
    sub = df.loc[mask].copy()
    sub = sub.sort_values(
        ["src_system", "src_component", "alignment_session_id", "alignment_clock_ns", "ref_row_index"],
        kind="mergesort",
    )
    runs: list[list[int]] = []
    current_indices: list[int] = []
    prev_key: tuple[int | None, int | None, int | None] | None = None
    prev_ns: int | None = None

    for idx, row in sub.iterrows():
        key = (
            _safe_int(row.get("src_system")),
            _safe_int(row.get("src_component")),
            _safe_int(row.get("alignment_session_id")),
        )
        cur_ns = _safe_int(row.get("alignment_clock_ns"))
        new_run = False
        if not current_indices:
            new_run = False
        elif key != prev_key:
            new_run = True
        elif cur_ns is not None and prev_ns is not None and (cur_ns - prev_ns) > max_gap_ns:
            new_run = True

        if new_run and current_indices:
            if len(current_indices) >= min_samples:
                runs.append(current_indices)
            current_indices = []

        current_indices.append(idx)
        prev_key = key
        prev_ns = cur_ns

    if len(current_indices) >= min_samples:
        runs.append(current_indices)

    return [df.loc[r] for r in runs]


def _make_raw_event(
    *,
    event_code: str,
    category: str,
    severity: UnifiedSeverity,
    start_time: int | None,
    end_time: int | None,
    sample_count: int,
    source_system: int | None,
    source_component: int | None,
    session_id: int | None,
    evidence: Mapping[str, Any],
    contributing_signals: Sequence[str],
    explanation: str,
    limitations: Sequence[str],
) -> UnifiedAnomalyEvent:
    # Single-sensor / single-event ceiling rule: CRITICAL is reserved ONLY for
    # multi-sensor corroborated diagnostics, never for individual events.
    clamped_sev: UnifiedSeverity = "HIGH" if severity == "CRITICAL" else severity
    return UnifiedAnomalyEvent(
        event_id="UNASSIGNED",
        event_code=event_code,
        category=category,
        severity=clamped_sev,
        start_time=start_time,
        end_time=end_time,
        duration=_calc_duration_s(start_time, end_time),
        sample_count=int(sample_count),
        source_system=source_system,
        source_component=source_component,
        session_id=session_id,
        evidence=dict(evidence),
        contributing_signals=tuple(dict.fromkeys(contributing_signals)),
        explanation=explanation,
        limitations=tuple(dict.fromkeys(limitations)),
    )


def _map_m34_severity(rule_id: str, raw_severity: str, event_class: str) -> UnifiedSeverity:
    sev = str(raw_severity).lower()
    if event_class == "data_quality":
        if rule_id in ("NAV_GPS_SENSOR_UNHEALTHY",):
            return "HIGH"
        if rule_id in (
            "NAV_GPS_INSUFFICIENT_FIX",
            "NAV_GPS_INVALID_FIX",
            "NAV_DATA_INVALID_COORDINATES",
        ):
            return "MEDIUM"
        if rule_id in (
            "NAV_GPS_INVALID_FIX_EXCLUDED",
            "NAV_DATA_STALE_FUSED_POSITION_MATCH",
            "NAV_GPS_HEALTH_OR_FUSION_STALE",
            "NAV_GPS_QUALITY_DEGRADED",
            "NAV_GPS_QUALITY_PARTIAL_UNVERIFIED",
        ):
            return "LOW"
        return "INFO"

    if sev == "high":
        return "HIGH"
    if sev == "warning":
        if rule_id in (
            "NAV_POS_TRANSIENT_DIVERGENCE",
            "NAV_HOST_RESIDUAL_RATE_TRANSIENT",
            "NAV_GPS_QUALITY_DEGRADED",
        ):
            return "MEDIUM"
        return "LOW"
    return "INFO"


def _map_m34_signals_and_category(ev: AnomalyEvent) -> tuple[str, tuple[str, ...]]:
    rid = ev.rule_id
    if rid in (
        "NAV_POS_SINGLE_SAMPLE_DIVERGENCE",
        "NAV_POS_TRANSIENT_DIVERGENCE",
        "NAV_POS_SUSTAINED_DIVERGENCE",
        "NAV_HOST_RESIDUAL_RATE_SINGLE_SPIKE",
        "NAV_HOST_RESIDUAL_RATE_TRANSIENT",
        "NAV_HOST_RESIDUAL_RATE_SUSTAINED",
    ):
        return "navigation_inconsistency", ("gps", ESTIMATOR_FAMILY)
    if rid == "NAV_GNSS_FUSION_UNAVAILABLE":
        return "estimator_gnss_fusion", ("gps", ESTIMATOR_FAMILY)
    if rid == "NAV_GPS_SENSOR_UNHEALTHY":
        return "gps_system_health", ("gps",)
    if rid in (
        "NAV_GPS_QUALITY_DEGRADED",
        "NAV_GPS_INSUFFICIENT_FIX",
        "NAV_GPS_INVALID_FIX",
    ):
        return "gps_quality", ("gps",)
    if rid in (
        "NAV_GPS_QUALITY_PARTIAL_UNVERIFIED",
        "NAV_GPS_QUALITY_UNVERIFIED",
        "NAV_GPS_HEALTH_OR_FUSION_UNKNOWN",
        "NAV_DATA_UNMATCHED_FUSED_POSITION",
    ):
        return "insufficient_evidence", (TELEMETRY_QUALITY_FAMILY,)
    return "telemetry_quality", (TELEMETRY_QUALITY_FAMILY,)


def _convert_m34_events(nav_anomalies: AnomalyDetectionResult) -> list[UnifiedAnomalyEvent]:
    out: list[UnifiedAnomalyEvent] = []
    for ev in nav_anomalies.events:
        cat, sigs = _map_m34_signals_and_category(ev)
        sev = _map_m34_severity(ev.rule_id, ev.severity, ev.event_class)
        lim = [
            "Derived from M3.4.1 GPS/navigation consistency rules.",
            "GLOBAL_POSITION_INT and ESTIMATOR_STATUS represent coupled PX4 EKF2 outputs, not independent reference ground truth.",
        ]
        ev_payload = dict(ev.evidence)
        ev_payload["m34_event_class"] = ev.event_class
        ev_payload["comparison_qualified"] = bool(ev.comparison_qualified)
        ev_payload["gps_quality_qualified"] = bool(ev.gps_quality_qualified)
        if ev.thresholds:
            ev_payload["thresholds"] = dict(ev.thresholds)
        out.append(
            _make_raw_event(
                event_code=ev.rule_id,
                category=cat,
                severity=sev,
                start_time=_safe_int(ev.start_clock_ns),
                end_time=_safe_int(ev.end_clock_ns),
                sample_count=ev.sample_count,
                source_system=_safe_int(ev.src_system),
                source_component=_safe_int(ev.src_component),
                session_id=_safe_int(ev.alignment_session_id),
                evidence=ev_payload,
                contributing_signals=sigs,
                explanation=ev.explanation,
                limitations=lim,
            )
        )
    return out


# ---------------------------------------------------------------------------
# Evidence Groups A..F detectors on M3.6 frames & M3.2 quality
# ---------------------------------------------------------------------------

def _detect_group_a_gps_kinematics(
    nav_df: pd.DataFrame,
    config: MultiSensorDetectorConfig,
) -> list[UnifiedAnomalyEvent]:
    events: list[UnifiedAnomalyEvent] = []
    if nav_df.empty:
        return events

    # GPS speed vs fused GLOBAL_POSITION_INT speed
    if "gps_vs_gpos_speed_diff_status" in nav_df.columns:
        valid_spd = (nav_df["gps_vs_gpos_speed_diff_status"] == FEATURE_STATUS_VALID) & (
            nav_df["gps_vs_gpos_speed_diff_mps"].abs() >= config.gps_speed_diff_threshold_mps
        )
        for run in _group_boolean_runs(
            nav_df, valid_spd, min_samples=config.min_nav_diff_samples, max_gap_ns=config.cluster_gap_ns
        ):
            abs_diff = run["gps_vs_gpos_speed_diff_mps"].abs()
            sev: UnifiedSeverity = "HIGH" if abs_diff.max() >= 2.0 * config.gps_speed_diff_threshold_mps else "MEDIUM"
            lpn_max = (
                _safe_float(run["gps_vs_local_speed_diff_mps"].abs().max())
                if "gps_vs_local_speed_diff_mps" in run.columns
                else None
            )
            events.append(
                _make_raw_event(
                    event_code="MS_GPS_GPOS_SPEED_MISMATCH",
                    category="navigation_inconsistency",
                    severity=sev,
                    start_time=_safe_int(run["alignment_clock_ns"].min()),
                    end_time=_safe_int(run["alignment_clock_ns"].max()),
                    sample_count=len(run),
                    source_system=_safe_int(run["src_system"].iloc[0]),
                    source_component=_safe_int(run["src_component"].iloc[0]),
                    session_id=_safe_int(run["alignment_session_id"].iloc[0]),
                    evidence={
                        "max_abs_gps_vs_gpos_speed_diff_mps": float(abs_diff.max()),
                        "median_abs_gps_vs_gpos_speed_diff_mps": float(abs_diff.median()),
                        "max_abs_gps_vs_local_speed_diff_mps": lpn_max,
                        "threshold_mps": config.gps_speed_diff_threshold_mps,
                    },
                    contributing_signals=("gps", ESTIMATOR_FAMILY),
                    explanation=(
                        f"GPS_RAW_INT ground speed diverged from fused GLOBAL_POSITION_INT speed by up to "
                        f"{abs_diff.max():.3f} m/s across {len(run)} consecutive valid samples."
                    ),
                    limitations=(
                        "Compares raw GPS speed against coupled EKF2 GLOBAL_POSITION_INT speed; does not establish which source drifted without independent corroboration.",
                    ),
                )
            )

    # GPS course vs velocity track (evaluated strictly when speed-qualified VALID)
    if "gps_course_vs_vel_track_diff_status" in nav_df.columns:
        valid_crs = (nav_df["gps_course_vs_vel_track_diff_status"] == FEATURE_STATUS_VALID) & (
            nav_df["gps_course_vs_vel_track_diff_deg"].abs() >= config.gps_course_diff_threshold_deg
        )
        for run in _group_boolean_runs(
            nav_df, valid_crs, min_samples=config.min_nav_diff_samples, max_gap_ns=config.cluster_gap_ns
        ):
            abs_crs = run["gps_course_vs_vel_track_diff_deg"].abs()
            sev = "HIGH" if abs_crs.max() >= 45.0 else "MEDIUM"
            events.append(
                _make_raw_event(
                    event_code="MS_GPS_COURSE_TRACK_MISMATCH",
                    category="navigation_inconsistency",
                    severity=sev,
                    start_time=_safe_int(run["alignment_clock_ns"].min()),
                    end_time=_safe_int(run["alignment_clock_ns"].max()),
                    sample_count=len(run),
                    source_system=_safe_int(run["src_system"].iloc[0]),
                    source_component=_safe_int(run["src_component"].iloc[0]),
                    session_id=_safe_int(run["alignment_session_id"].iloc[0]),
                    evidence={
                        "max_abs_course_diff_deg": float(abs_crs.max()),
                        "median_abs_course_diff_deg": float(abs_crs.median()),
                        "threshold_deg": config.gps_course_diff_threshold_deg,
                    },
                    contributing_signals=("gps", ESTIMATOR_FAMILY),
                    explanation=(
                        f"GPS course-over-ground disagreed with fused velocity track by up to "
                        f"{abs_crs.max():.2f} deg across {len(run)} speed-qualified samples."
                    ),
                    limitations=(
                        "Course-over-ground noise increases at low horizontal speeds; M3.6 gates low-speed rows to NOT_APPLICABLE.",
                    ),
                )
            )

    return events


def _detect_group_b_imu(
    imu_df: pd.DataFrame,
    config: MultiSensorDetectorConfig,
) -> list[UnifiedAnomalyEvent]:
    events: list[UnifiedAnomalyEvent] = []
    if imu_df.empty:
        return events

    # B1. Severe accelerometer spike / out-of-range gravity norm (short bursts allowed)
    norm_valid = imu_df["accel_norm_status"] == FEATURE_STATUS_VALID
    sf_valid = imu_df["ned_specific_force_vert_residual_status"] == FEATURE_STATUS_VALID

    spike_mask = (
        norm_valid
        & (
            (imu_df["accel_norm_mps2"] < config.accel_norm_min_mps2)
            | (imu_df["accel_norm_mps2"] > config.accel_norm_max_mps2)
        )
    ) | (
        sf_valid
        & (imu_df["ned_specific_force_vert_residual_mps2"].abs() >= config.accel_vert_residual_spike_mps2)
    )
    for run in _group_boolean_runs(imu_df, spike_mask, min_samples=1, max_gap_ns=config.cluster_gap_ns):
        sf_vals = run.loc[run["ned_specific_force_vert_residual_status"] == FEATURE_STATUS_VALID, "ned_specific_force_vert_residual_mps2"].abs()
        anorm = run.loc[run["accel_norm_status"] == FEATURE_STATUS_VALID, "accel_norm_mps2"]
        max_sf = float(sf_vals.max()) if len(sf_vals) else None
        sev: UnifiedSeverity = "HIGH" if (max_sf is not None and max_sf >= 8.0) or len(run) >= 10 else "MEDIUM"
        events.append(
            _make_raw_event(
                event_code="MS_IMU_ACCEL_SPIKE",
                category="imu_anomaly",
                severity=sev,
                start_time=_safe_int(run["alignment_clock_ns"].min()),
                end_time=_safe_int(run["alignment_clock_ns"].max()),
                sample_count=len(run),
                source_system=_safe_int(run["src_system"].iloc[0]),
                source_component=_safe_int(run["src_component"].iloc[0]),
                session_id=_safe_int(run["alignment_session_id"].iloc[0]),
                evidence={
                    "max_abs_ned_vert_residual_mps2": max_sf,
                    "min_accel_norm_mps2": float(anorm.min()) if len(anorm) else None,
                    "max_accel_norm_mps2": float(anorm.max()) if len(anorm) else None,
                    "spike_threshold_mps2": config.accel_vert_residual_spike_mps2,
                    "accel_norm_bounds_mps2": [config.accel_norm_min_mps2, config.accel_norm_max_mps2],
                },
                contributing_signals=("imu_accel",),
                explanation=(
                    f"HIGHRES_IMU accelerometer exhibited extreme specific-force spike/excursion "
                    f"(max |vert_residual|={max_sf if max_sf is not None else 'n/a'} m/s^2) over {len(run)} sample(s)."
                ),
                limitations=(
                    "Extreme vertical accelerations or physical impacts can resemble injected accel spikes; check barometric/GPOS vertical response for corroboration.",
                ),
            )
        )

    # B2. Sustained vertical specific-force bias (duration-gated so normal flight maneuvers <=31 samples do not false-alarm)
    sustained_sf_mask = sf_valid & (
        imu_df["ned_specific_force_vert_residual_mps2"].abs() >= config.accel_vert_residual_sustained_mps2
    )
    for run in _group_boolean_runs(
        imu_df,
        sustained_sf_mask,
        min_samples=config.min_sustained_accel_samples,
        max_gap_ns=config.cluster_gap_ns,
    ):
        abs_sf = run["ned_specific_force_vert_residual_mps2"].abs()
        events.append(
            _make_raw_event(
                event_code="MS_IMU_ACCEL_SUSTAINED_RESIDUAL",
                category="imu_anomaly",
                severity="HIGH",
                start_time=_safe_int(run["alignment_clock_ns"].min()),
                end_time=_safe_int(run["alignment_clock_ns"].max()),
                sample_count=len(run),
                source_system=_safe_int(run["src_system"].iloc[0]),
                source_component=_safe_int(run["src_component"].iloc[0]),
                session_id=_safe_int(run["alignment_session_id"].iloc[0]),
                evidence={
                    "max_abs_ned_vert_residual_mps2": float(abs_sf.max()),
                    "median_ned_vert_residual_mps2": float(run["ned_specific_force_vert_residual_mps2"].median()),
                    "threshold_mps2": config.accel_vert_residual_sustained_mps2,
                    "min_sustained_samples": config.min_sustained_accel_samples,
                },
                contributing_signals=("imu_accel",),
                explanation=(
                    f"Sustained vertical specific-force residual >= {config.accel_vert_residual_sustained_mps2:.2f} m/s^2 "
                    f"(median {run['ned_specific_force_vert_residual_mps2'].median():.3f} m/s^2) persisted across {len(run)} consecutive samples."
                ),
                limitations=(
                    "Uses coupled ATTITUDE rotation to project body specific force into NED vertical frame; sustained bias indicates accelerometer offset or attitude pitch/roll error.",
                ),
            )
        )

    # B3. Disarmed / stationary accelerometer inconsistency (sensitive threshold when HEARTBEAT reports disarmed)
    disarmed_mask = (
        (imu_df["hb_matched"] == True)
        & (imu_df["hb_armed"] == False)
        & (
            (sf_valid & (imu_df["ned_specific_force_vert_residual_mps2"].abs() >= config.disarmed_accel_residual_mps2))
            | (norm_valid & ((imu_df["accel_norm_mps2"] - GRAVITY_MPS2).abs() >= config.disarmed_accel_residual_mps2))
        )
    )
    for run in _group_boolean_runs(
        imu_df,
        disarmed_mask,
        min_samples=config.min_disarmed_imu_samples,
        max_gap_ns=config.cluster_gap_ns,
    ):
        sf_sub = run.loc[run["ned_specific_force_vert_residual_status"] == FEATURE_STATUS_VALID, "ned_specific_force_vert_residual_mps2"].abs()
        norm_dev = (run.loc[run["accel_norm_status"] == FEATURE_STATUS_VALID, "accel_norm_mps2"] - GRAVITY_MPS2).abs()
        max_dev = float(max(sf_sub.max() if len(sf_sub) else 0.0, norm_dev.max() if len(norm_dev) else 0.0))
        events.append(
            _make_raw_event(
                event_code="MS_IMU_ACCEL_DISARMED_INCONSISTENCY",
                category="imu_anomaly",
                severity="HIGH",
                start_time=_safe_int(run["alignment_clock_ns"].min()),
                end_time=_safe_int(run["alignment_clock_ns"].max()),
                sample_count=len(run),
                source_system=_safe_int(run["src_system"].iloc[0]),
                source_component=_safe_int(run["src_component"].iloc[0]),
                session_id=_safe_int(run["alignment_session_id"].iloc[0]),
                evidence={
                    "max_abs_gravity_deviation_mps2": max_dev,
                    "disarmed_threshold_mps2": config.disarmed_accel_residual_mps2,
                    "hb_armed": False,
                },
                contributing_signals=("imu_accel",),
                explanation=(
                    f"While vehicle HEARTBEAT reported disarmed, HIGHRES_IMU accelerometer deviated from stationary gravity "
                    f"by up to {max_dev:.3f} m/s^2 across {len(run)} samples (nominal disarmed Run01 max is 0.020 m/s^2)."
                ),
                limitations=(
                    "Assumes vehicle is not being physically carried/shaken by hand while disarmed.",
                ),
            )
        )

    # B4. Gyroscope rate vs ATTITUDE rate consistency (plus extreme raw gyro rate)
    gyro_valid = imu_df["gyro_norm_status"] == FEATURE_STATUS_VALID
    gdiff_valid = imu_df["gyro_vs_att_rate_vector_diff_status"] == FEATURE_STATUS_VALID
    gyro_mask = (
        gdiff_valid & (imu_df["gyro_vs_att_rate_vector_diff_rad_s"] >= config.gyro_att_rate_diff_warn_rad_s)
    ) | (
        gyro_valid & (imu_df["gyro_norm_rad_s"] >= config.gyro_norm_max_rad_s)
    )
    for run in _group_boolean_runs(
        imu_df,
        gyro_mask,
        min_samples=config.min_gyro_diff_samples,
        max_gap_ns=config.cluster_gap_ns,
    ):
        gdiff = run.loc[run["gyro_vs_att_rate_vector_diff_status"] == FEATURE_STATUS_VALID, "gyro_vs_att_rate_vector_diff_rad_s"]
        gnorm = run.loc[run["gyro_norm_status"] == FEATURE_STATUS_VALID, "gyro_norm_rad_s"]
        max_diff = float(gdiff.max()) if len(gdiff) else 0.0
        max_norm = float(gnorm.max()) if len(gnorm) else 0.0
        is_high = (
            max_diff >= config.gyro_att_rate_diff_high_rad_s
            or max_norm >= config.gyro_norm_max_rad_s
            or len(run) >= config.min_sustained_gyro_samples
        )
        events.append(
            _make_raw_event(
                event_code="MS_IMU_GYRO_ATT_RATE_INCONSISTENCY",
                category="imu_anomaly",
                severity="HIGH" if is_high else "MEDIUM",
                start_time=_safe_int(run["alignment_clock_ns"].min()),
                end_time=_safe_int(run["alignment_clock_ns"].max()),
                sample_count=len(run),
                source_system=_safe_int(run["src_system"].iloc[0]),
                source_component=_safe_int(run["src_component"].iloc[0]),
                session_id=_safe_int(run["alignment_session_id"].iloc[0]),
                evidence={
                    "max_gyro_vs_att_rate_diff_rad_s": max_diff,
                    "median_gyro_vs_att_rate_diff_rad_s": float(gdiff.median()) if len(gdiff) else None,
                    "max_gyro_norm_rad_s": max_norm,
                    "warn_threshold_rad_s": config.gyro_att_rate_diff_warn_rad_s,
                    "high_threshold_rad_s": config.gyro_att_rate_diff_high_rad_s,
                },
                contributing_signals=("imu_gyro", ESTIMATOR_FAMILY),
                explanation=(
                    f"HIGHRES_IMU gyroscope vector disagreed with fused ATTITUDE angular rate by up to "
                    f"{max_diff:.4f} rad/s across {len(run)} samples (Run01 flight max is 0.040 rad/s)."
                ),
                limitations=(
                    "Compares raw HIGHRES_IMU gyro rates against coupled EKF2 ATTITUDE rates; large persistent discrepancies "
                    "typically reflect uncompensated gyro bias/noise or estimator attitude-rate divergence.",
                ),
            )
        )

    return events


def _detect_group_c_magnetometer(
    imu_df: pd.DataFrame,
    config: MultiSensorDetectorConfig,
) -> list[UnifiedAnomalyEvent]:
    events: list[UnifiedAnomalyEvent] = []
    if imu_df.empty:
        return events

    # Evaluate strictly where mag_norm_status == VALID (never flag intermediate non-mag-update IMU rows)
    mag_valid = imu_df["mag_norm_status"] == FEATURE_STATUS_VALID
    mag_mask = mag_valid & (
        (imu_df["mag_norm_gauss"] < config.mag_norm_min_gauss)
        | (imu_df["mag_norm_gauss"] > config.mag_norm_max_gauss)
    )
    for run in _group_boolean_runs(
        imu_df, mag_mask, min_samples=config.min_mag_anomaly_samples, max_gap_ns=config.cluster_gap_ns
    ):
        mnorm = run["mag_norm_gauss"]
        sev: UnifiedSeverity = "HIGH" if len(run) >= 25 or mnorm.min() < 0.05 or mnorm.max() > 1.5 else "MEDIUM"
        events.append(
            _make_raw_event(
                event_code="MS_MAG_NORM_ANOMALY",
                category="magnetometer_anomaly",
                severity=sev,
                start_time=_safe_int(run["alignment_clock_ns"].min()),
                end_time=_safe_int(run["alignment_clock_ns"].max()),
                sample_count=len(run),
                source_system=_safe_int(run["src_system"].iloc[0]),
                source_component=_safe_int(run["src_component"].iloc[0]),
                session_id=_safe_int(run["alignment_session_id"].iloc[0]),
                evidence={
                    "min_mag_norm_gauss": float(mnorm.min()),
                    "max_mag_norm_gauss": float(mnorm.max()),
                    "allowed_bounds_gauss": [config.mag_norm_min_gauss, config.mag_norm_max_gauss],
                },
                contributing_signals=("magnetometer",),
                explanation=(
                    f"Magnetometer total field norm exited nominal Earth-field bounds "
                    f"[{config.mag_norm_min_gauss}, {config.mag_norm_max_gauss}] G "
                    f"(observed [{mnorm.min():.3f}, {mnorm.max():.3f}] G across {len(run)} fresh samples)."
                ),
                limitations=(
                    "Magnetic field anomalies may arise from local electromagnetic/metallic interference, calibration offset, or sensor fault rather than GPS faults.",
                ),
            )
        )

    if config.enable_mag_heading_check and "mag_heading_vs_yaw_diff_status" in imu_df.columns:
        hdg_valid = imu_df["mag_heading_vs_yaw_diff_status"] == FEATURE_STATUS_VALID
        hdg_mask = hdg_valid & (imu_df["mag_heading_vs_yaw_diff_deg"].abs() >= config.mag_heading_diff_threshold_deg)
        for run in _group_boolean_runs(
            imu_df, hdg_mask, min_samples=config.min_mag_anomaly_samples, max_gap_ns=config.cluster_gap_ns
        ):
            abs_h = run["mag_heading_vs_yaw_diff_deg"].abs()
            sev = "HIGH" if abs_h.max() >= 60.0 and len(run) >= 20 else "MEDIUM"
            events.append(
                _make_raw_event(
                    event_code="MS_MAG_HEADING_YAW_DIVERGENCE",
                    category="magnetometer_anomaly",
                    severity=sev,
                    start_time=_safe_int(run["alignment_clock_ns"].min()),
                    end_time=_safe_int(run["alignment_clock_ns"].max()),
                    sample_count=len(run),
                    source_system=_safe_int(run["src_system"].iloc[0]),
                    source_component=_safe_int(run["src_component"].iloc[0]),
                    session_id=_safe_int(run["alignment_session_id"].iloc[0]),
                    evidence={
                        "max_abs_heading_diff_deg": float(abs_h.max()),
                        "threshold_deg": config.mag_heading_diff_threshold_deg,
                    },
                    contributing_signals=("magnetometer", ESTIMATOR_FAMILY),
                    explanation=(
                        f"Tilt-compensated magnetometer heading diverged from ATTITUDE yaw by up to "
                        f"{abs_h.max():.2f} deg across {len(run)} qualified samples."
                    ),
                    limitations=(
                        "Only evaluated when magnetic declination/sensor-frame alignment is calibrated; sensitive to unmodeled hard-iron interference.",
                    ),
                )
            )

    return events


def _detect_group_d_barometer(
    imu_df: pd.DataFrame,
    config: MultiSensorDetectorConfig,
) -> list[UnifiedAnomalyEvent]:
    events: list[UnifiedAnomalyEvent] = []
    if imu_df.empty:
        return events

    step_valid = imu_df["baro_vs_gpos_alt_step_diff_status"] == FEATURE_STATUS_VALID
    step_mask = step_valid & (
        imu_df["baro_vs_gpos_alt_step_diff_m"].abs() >= config.baro_alt_step_diff_threshold_m
    )
    for run in _group_boolean_runs(
        imu_df, step_mask, min_samples=config.min_baro_anomaly_samples, max_gap_ns=config.cluster_gap_ns
    ):
        abs_s = run["baro_vs_gpos_alt_step_diff_m"].abs()
        sev: UnifiedSeverity = "HIGH" if abs_s.max() >= 6.0 or len(run) >= 20 else "MEDIUM"
        events.append(
            _make_raw_event(
                event_code="MS_BARO_ALT_STEP_DIVERGENCE",
                category="barometer_anomaly",
                severity=sev,
                start_time=_safe_int(run["alignment_clock_ns"].min()),
                end_time=_safe_int(run["alignment_clock_ns"].max()),
                sample_count=len(run),
                source_system=_safe_int(run["src_system"].iloc[0]),
                source_component=_safe_int(run["src_component"].iloc[0]),
                session_id=_safe_int(run["alignment_session_id"].iloc[0]),
                evidence={
                    "max_abs_baro_step_diff_m": float(abs_s.max()),
                    "threshold_m": config.baro_alt_step_diff_threshold_m,
                },
                contributing_signals=("barometer", ESTIMATOR_FAMILY),
                explanation=(
                    f"Relative barometric altitude change diverged from fused GLOBAL_POSITION_INT altitude change "
                    f"by up to {abs_s.max():.2f} m across {len(run)} fresh baro updates."
                ),
                limitations=(
                    "Barometric pressure altitude is subject to local pressure datum shifts, propwash/ground-effect, and atmospheric drift; "
                    "does not distinguish baro fault from fused vertical estimate error alone.",
                ),
            )
        )

    sess_valid = imu_df["baro_vs_gpos_session_alt_diff_status"] == FEATURE_STATUS_VALID
    sess_mask = sess_valid & (
        imu_df["baro_vs_gpos_session_alt_diff_m"].abs() >= config.baro_session_alt_diff_threshold_m
    )
    for run in _group_boolean_runs(
        imu_df, sess_mask, min_samples=config.min_baro_session_drift_samples, max_gap_ns=config.cluster_gap_ns
    ):
        abs_d = run["baro_vs_gpos_session_alt_diff_m"].abs()
        events.append(
            _make_raw_event(
                event_code="MS_BARO_SESSION_ALT_DRIFT",
                category="barometer_anomaly",
                severity="HIGH" if abs_d.max() >= 10.0 else "MEDIUM",
                start_time=_safe_int(run["alignment_clock_ns"].min()),
                end_time=_safe_int(run["alignment_clock_ns"].max()),
                sample_count=len(run),
                source_system=_safe_int(run["src_system"].iloc[0]),
                source_component=_safe_int(run["src_component"].iloc[0]),
                session_id=_safe_int(run["alignment_session_id"].iloc[0]),
                evidence={
                    "max_abs_session_alt_diff_m": float(abs_d.max()),
                    "threshold_m": config.baro_session_alt_diff_threshold_m,
                },
                contributing_signals=("barometer", ESTIMATOR_FAMILY),
                explanation=(
                    f"Session-baseline barometric altitude drifted from fused altitude by up to "
                    f"{abs_d.max():.2f} m across {len(run)} fresh baro samples."
                ),
                limitations=(
                    "Session-anchored comparison preserves QNH/weather drift caveats over long flights.",
                ),
            )
        )

    return events


def _detect_group_e_estimator(
    nav_df: pd.DataFrame,
    config: MultiSensorDetectorConfig,
) -> list[UnifiedAnomalyEvent]:
    events: list[UnifiedAnomalyEvent] = []
    if nav_df.empty:
        return events

    innov_mask = (
        (nav_df["est_innovation_status"] == FEATURE_STATUS_VALID)
        & (nav_df["est_fresh"] == True)
        & (nav_df["est_max_innovation_ratio"] >= config.est_innovation_warn_ratio)
    )
    for run in _group_boolean_runs(
        nav_df, innov_mask, min_samples=config.min_est_anomaly_samples, max_gap_ns=config.cluster_gap_ns
    ):
        max_ratio = float(run["est_max_innovation_ratio"].max())
        sev: UnifiedSeverity = "HIGH" if max_ratio >= config.est_innovation_high_ratio else "MEDIUM"
        ratio_peaks = {}
        for col in ("est_vel_ratio", "est_pos_horiz_ratio", "est_pos_vert_ratio", "est_mag_ratio"):
            if col in run.columns and run[col].notna().any():
                ratio_peaks[col] = float(run[col].abs().max())
        events.append(
            _make_raw_event(
                event_code="MS_EST_INNOVATION_HIGH",
                category="estimator_state",
                severity=sev,
                start_time=_safe_int(run["alignment_clock_ns"].min()),
                end_time=_safe_int(run["alignment_clock_ns"].max()),
                sample_count=len(run),
                source_system=_safe_int(run["src_system"].iloc[0]),
                source_component=_safe_int(run["src_component"].iloc[0]),
                session_id=_safe_int(run["alignment_session_id"].iloc[0]),
                evidence={
                    "max_est_max_innovation_ratio": max_ratio,
                    "ratio_peaks": ratio_peaks,
                    "warn_threshold": config.est_innovation_warn_ratio,
                    "high_threshold": config.est_innovation_high_ratio,
                },
                contributing_signals=(ESTIMATOR_FAMILY,),
                explanation=(
                    f"EKF2 ESTIMATOR_STATUS reported elevated normalized innovation ratio up to {max_ratio:.3f} "
                    f"across {len(run)} fresh estimator updates (coupled EKF2 state)."
                ),
                limitations=(
                    "EKF2 innovation ratios reflect internal coupled filter state; elevated ratios cannot confirm spoofing or pinpoint faulty hardware without physical corroboration.",
                ),
            )
        )

    fault_masks: dict[str, pd.Series] = {}
    for col in ("est_flag_gps_glitch", "est_flag_accel_error"):
        if col in nav_df.columns:
            fault_masks[col] = nav_df[col] == True
    if "est_flag_const_pos_mode" in nav_df.columns:
        # Constant-position aiding mode is nominal on ground while disarmed or
        # during stationary pre-takeoff spool-up; flag only while armed and moving.
        horiz_spd = (
            nav_df["gpos_horiz_speed_mps"].fillna(0.0)
            if "gpos_horiz_speed_mps" in nav_df.columns
            else pd.Series(0.0, index=nav_df.index)
        )
        fault_masks["est_flag_const_pos_mode"] = (
            (nav_df["est_flag_const_pos_mode"] == True)
            & (nav_df["hb_matched"] == True)
            & (nav_df["hb_armed"] == True)
            & (horiz_spd >= 0.5)
        )

    if fault_masks:
        any_flag = pd.Series(False, index=nav_df.index)
        for m in fault_masks.values():
            any_flag = any_flag | m
        flag_mask = (nav_df["est_flags_status"] == FEATURE_STATUS_VALID) & (nav_df["est_fresh"] == True) & any_flag
        for run in _group_boolean_runs(
            nav_df, flag_mask, min_samples=config.min_est_flag_samples, max_gap_ns=config.cluster_gap_ns
        ):
            active_flags = [
                col for col, m in fault_masks.items() if bool(m.loc[run.index].any())
            ]
            events.append(
                _make_raw_event(
                    event_code="MS_EST_FLAG_ACTIVE",
                    category="estimator_state",
                    severity="HIGH",
                    start_time=_safe_int(run["alignment_clock_ns"].min()),
                    end_time=_safe_int(run["alignment_clock_ns"].max()),
                    sample_count=len(run),
                    source_system=_safe_int(run["src_system"].iloc[0]),
                    source_component=_safe_int(run["src_component"].iloc[0]),
                    session_id=_safe_int(run["alignment_session_id"].iloc[0]),
                    evidence={"active_flags": active_flags},
                    contributing_signals=(ESTIMATOR_FAMILY,),
                    explanation=(
                        f"EKF2 ESTIMATOR_STATUS asserted diagnostic flags {active_flags} across {len(run)} fresh samples."
                    ),
                    limitations=(
                        "Estimator flags reflect PX4 internal filter heuristics, not independent physical sensor ground truth.",
                    ),
                )
            )

    return events


def _detect_group_f_system_and_quality(
    dataset: TelemetryDataset | None,
    nav_features: NavigationFeatureResult,
    multisensor_features: MultiSensorFeatureResult,
    quality_report: Mapping[str, Any] | None,
    nav_anomalies: AnomalyDetectionResult,
    config: MultiSensorDetectorConfig,
) -> list[UnifiedAnomalyEvent]:
    events: list[UnifiedAnomalyEvent] = []
    nav_df = multisensor_features.nav_features_frame
    imu_df = multisensor_features.imu_features_frame
    existing_rules = {e.rule_id for e in nav_anomalies.events}

    # F1. Communication drop rate from SYS_STATUS aligned in nav_features_frame
    if not nav_df.empty and "sys_comm_drop_rate_pct" in nav_df.columns:
        drop_mask = (
            (nav_df["sys_health_status"] == FEATURE_STATUS_VALID)
            & nav_df["sys_comm_drop_rate_pct"].notna()
            & (nav_df["sys_comm_drop_rate_pct"] >= config.max_comm_drop_rate_pct)
        )
        for run in _group_boolean_runs(
            nav_df, drop_mask, min_samples=config.min_sys_health_fault_samples, max_gap_ns=config.cluster_gap_ns
        ):
            max_drop = float(run["sys_comm_drop_rate_pct"].max())
            events.append(
                _make_raw_event(
                    event_code="MS_SYS_COMM_DEGRADED",
                    category="telemetry_quality",
                    severity="MEDIUM" if max_drop >= 15.0 else "LOW",
                    start_time=_safe_int(run["alignment_clock_ns"].min()),
                    end_time=_safe_int(run["alignment_clock_ns"].max()),
                    sample_count=len(run),
                    source_system=_safe_int(run["src_system"].iloc[0]),
                    source_component=_safe_int(run["src_component"].iloc[0]),
                    session_id=_safe_int(run["alignment_session_id"].iloc[0]),
                    evidence={
                        "max_comm_drop_rate_pct": max_drop,
                        "threshold_pct": config.max_comm_drop_rate_pct,
                    },
                    contributing_signals=(TELEMETRY_QUALITY_FAMILY,),
                    explanation=(
                        f"SYS_STATUS reported MAVLink communication drop rate up to {max_drop:.2f}% across {len(run)} samples."
                    ),
                    limitations=("Telemetry link drop degrades stream completeness but is not a physical sensor fault.",),
                )
            )

    # F2. Non-GPS SYS_STATUS onboard sensor health bitmasks (if dataset DataFrame is available)
    if dataset is not None:
        raw_df = dataset.dataframe
        needed_cols = {
            "message_type",
            "sys_sensors_enabled",
            "sys_sensors_health",
            "src_system",
            "src_component",
        }
        clock_col = multisensor_features.alignment_clock
        if needed_cols.issubset(raw_df.columns) and clock_col in raw_df.columns:
            sys_rows = raw_df.loc[raw_df["message_type"] == "SYS_STATUS"].copy()
            if not sys_rows.empty:
                sys_rows["alignment_clock_ns"] = pd.to_numeric(sys_rows[clock_col], errors="coerce")
                sys_rows = sys_rows.dropna(subset=["alignment_clock_ns"]).copy()
                if not sys_rows.empty:
                    sys_rows["ref_row_index"] = range(len(sys_rows))
                    sys_rows["alignment_session_id"] = 0  # conservative default when unsegmented
                    if not nav_df.empty:
                        bounds_df = (
                            nav_df.groupby(["src_system", "src_component", "alignment_session_id"])["alignment_clock_ns"]
                            .agg(["min", "max"])
                            .reset_index()
                        )
                        bounds = [
                            (_safe_int(r["src_system"]), _safe_int(r["src_component"]), int(r["alignment_session_id"]), int(r["min"]), int(r["max"]))
                            for _, r in bounds_df.iterrows()
                        ]
                        sess_col: list[int] = []
                        for s_sys, s_comp, t_val in zip(
                            sys_rows["src_system"], sys_rows["src_component"], sys_rows["alignment_clock_ns"]
                        ):
                            si, ci, ti = _safe_int(s_sys), _safe_int(s_comp), int(t_val)
                            matched_s = 0
                            for b_sys, b_comp, b_sess, b_min, b_max in bounds:
                                if b_sys == si and b_comp == ci and (b_min - 2_000_000_000) <= ti <= (b_max + 2_000_000_000):
                                    matched_s = b_sess
                                    break
                            sess_col.append(matched_s)
                        sys_rows["alignment_session_id"] = sess_col

                    enabled = pd.to_numeric(sys_rows["sys_sensors_enabled"], errors="coerce").fillna(0).astype(int)
                    health = pd.to_numeric(sys_rows["sys_sensors_health"], errors="coerce").fillna(0).astype(int)
                    for mask_bit, signal_name, label in _NON_GPS_SYS_STATUS_MASKS:
                        unhealthy_mask = ((enabled & mask_bit) != 0) & ((health & mask_bit) == 0)
                        for run in _group_boolean_runs(
                            sys_rows,
                            unhealthy_mask,
                            min_samples=config.min_sys_health_fault_samples,
                            max_gap_ns=config.cluster_gap_ns,
                        ):
                            events.append(
                                _make_raw_event(
                                    event_code=f"MS_SYS_{label.upper()}_UNHEALTHY",
                                    category="system_health",
                                    severity="HIGH",
                                    start_time=_safe_int(run["alignment_clock_ns"].min()),
                                    end_time=_safe_int(run["alignment_clock_ns"].max()),
                                    sample_count=len(run),
                                    source_system=_safe_int(run["src_system"].iloc[0]),
                                    source_component=_safe_int(run["src_component"].iloc[0]),
                                    session_id=_safe_int(run["alignment_session_id"].iloc[0]),
                                    evidence={
                                        "sensor_bitmask": mask_bit,
                                        "sensor_label": label,
                                    },
                                    contributing_signals=(signal_name, TELEMETRY_QUALITY_FAMILY),
                                    explanation=(
                                        f"SYS_STATUS reported enabled sensor {label} unhealthy (health bit {mask_bit} clear) "
                                        f"across {len(run)} messages."
                                    ),
                                    limitations=(
                                        "SYS_STATUS bitmasks reflect autopilot subsystem health status flags.",
                                    ),
                                )
                            )

    if not config.emit_quality_advisories:
        return events

    # F3. Stream freshness gaps & missing sub-streams within HIGHRES_IMU sessions
    if not imu_df.empty:
        for (sys_id, comp_id, sess_id), grp in imu_df.groupby(
            ["src_system", "src_component", "alignment_session_id"], dropna=False
        ):
            grp_sorted = grp.sort_values("alignment_clock_ns", kind="mergesort")
            s_sys, s_comp, s_sess = _safe_int(sys_id), _safe_int(comp_id), _safe_int(sess_id)
            t_min = _safe_int(grp_sorted["alignment_clock_ns"].min())
            t_max = _safe_int(grp_sorted["alignment_clock_ns"].max())

            # Check sub-streams mag & baro: unavailable for whole session vs extended gap > threshold
            for fresh_col, code_prefix, label in (
                ("imu_mag_fresh", "MAG", "Magnetometer"),
                ("imu_baro_fresh", "BARO", "Barometer"),
            ):
                if fresh_col not in grp_sorted.columns:
                    continue
                fresh_rows = grp_sorted.loc[grp_sorted[fresh_col] == True, "alignment_clock_ns"]
                if fresh_rows.empty:
                    events.append(
                        _make_raw_event(
                            event_code=f"MS_QUAL_{code_prefix}_UNAVAILABLE",
                            category="insufficient_evidence",
                            severity="INFO",
                            start_time=t_min,
                            end_time=t_max,
                            sample_count=len(grp_sorted),
                            source_system=s_sys,
                            source_component=s_comp,
                            session_id=s_sess,
                            evidence={"fresh_count": 0, "total_imu_rows": len(grp_sorted)},
                            contributing_signals=(TELEMETRY_QUALITY_FAMILY,),
                            explanation=(
                                f"{label} fields were never updated (0 fresh samples) across {len(grp_sorted)} HIGHRES_IMU records in session {s_sess}."
                            ),
                            limitations=(
                                f"Missing {label.lower()} telemetry reduces corroboration capacity (insufficient evidence), not a confirmed hardware fault.",
                            ),
                        )
                    )
                else:
                    thr_ns = int(config.max_mag_baro_stale_gap_s * 1e9)
                    gap_intervals: list[tuple[int, int, int]] = []
                    if len(fresh_rows) >= 2:
                        gaps = fresh_rows.diff()
                        for idx in gaps[gaps > thr_ns].index:
                            pos_loc = fresh_rows.index.get_loc(idx)
                            g0 = _safe_int(fresh_rows.iloc[max(0, pos_loc - 1)])
                            g1 = _safe_int(fresh_rows.loc[idx])
                            if g0 is not None and g1 is not None:
                                gap_intervals.append((g0, g1, int(gaps.loc[idx])))
                    last_fresh = _safe_int(fresh_rows.iloc[-1])
                    if t_max is not None and last_fresh is not None and (t_max - last_fresh) > thr_ns:
                        gap_intervals.append((last_fresh, t_max, int(t_max - last_fresh)))
                    first_fresh = _safe_int(fresh_rows.iloc[0])
                    if t_min is not None and first_fresh is not None and (first_fresh - t_min) > thr_ns:
                        gap_intervals.append((t_min, first_fresh, int(first_fresh - t_min)))
                    if gap_intervals:
                        gap_intervals.sort(key=lambda item: item[0])
                        max_gap_ns = max(item[2] for item in gap_intervals)
                        events.append(
                            _make_raw_event(
                                event_code=f"MS_QUAL_{code_prefix}_STALE_GAP",
                                category="telemetry_quality",
                                severity="LOW",
                                start_time=gap_intervals[0][0],
                                end_time=gap_intervals[-1][1],
                                sample_count=len(gap_intervals),
                                source_system=s_sys,
                                source_component=s_comp,
                                session_id=s_sess,
                                evidence={
                                    "gap_count": len(gap_intervals),
                                    "max_gap_s": float(max_gap_ns / 1e9),
                                    "threshold_s": config.max_mag_baro_stale_gap_s,
                                },
                                contributing_signals=(TELEMETRY_QUALITY_FAMILY,),
                                explanation=(
                                    f"{label} fresh-update stream experienced {len(gap_intervals)} gap(s) exceeding "
                                    f"{config.max_mag_baro_stale_gap_s:.2f} s (max {max_gap_ns / 1e9:.2f} s)."
                                ),
                                limitations=("Sub-rate sensor gaps may reflect MAVLink update scheduling or bus dropouts.",),
                            )
                        )

    # F4. GPS stream continuity gaps on nav_features_frame
    if not nav_df.empty:
        for (sys_id, comp_id, sess_id), grp in nav_df.groupby(
            ["src_system", "src_component", "alignment_session_id"], dropna=False
        ):
            grp_sorted = grp.sort_values("alignment_clock_ns", kind="mergesort")
            t_col = grp_sorted["alignment_clock_ns"]
            diffs = t_col.diff()
            gap_thr_ns = int(config.max_gps_stream_gap_s * 1e9)
            big = diffs[diffs > gap_thr_ns]
            for idx in big.index:
                pos_loc = t_col.index.get_loc(idx)
                t0 = _safe_int(t_col.iloc[max(0, pos_loc - 1)])
                t1 = _safe_int(t_col.loc[idx])
                events.append(
                    _make_raw_event(
                        event_code="MS_QUAL_GPS_STREAM_GAP",
                        category="telemetry_quality",
                        severity="LOW",
                        start_time=t0,
                        end_time=t1,
                        sample_count=1,
                        source_system=_safe_int(sys_id),
                        source_component=_safe_int(comp_id),
                        session_id=_safe_int(sess_id),
                        evidence={
                            "gap_s": float(big.loc[idx] / 1e9),
                            "threshold_s": config.max_gps_stream_gap_s,
                        },
                        contributing_signals=(TELEMETRY_QUALITY_FAMILY,),
                        explanation=(
                            f"Valid aligned GPS_RAW_INT cadence had a {big.loc[idx] / 1e9:.2f} s discontinuity within session {_safe_int(sess_id)}."
                        ),
                        limitations=("Represents missing/excluded GPS telemetry interval rather than verified position divergence.",),
                    )
                )

    # F5. Dataset-wide quality checks from M3.2 quality_report (missing required streams & timestamp issues)
    if quality_report is not None:
        ds_summary = quality_report.get("dataset_summary", {})
        schema_ver = str(ds_summary.get("schema_version", multisensor_features.schema_version))
        expected_streams = (
            LEGACY_MESSAGE_TYPES if schema_ver == "legacy_v1" else INTEGRITY_MESSAGE_TYPES
        )
        missing_streams = [
            m for m in expected_streams if _stream_record_count(quality_report, m) == 0
        ]
        if missing_streams:
            events.append(
                _make_raw_event(
                    event_code="MS_QUAL_MISSING_REQUIRED_STREAMS",
                    category="insufficient_evidence",
                    severity="MEDIUM" if any(m in ("HIGHRES_IMU", "GPS_RAW_INT") for m in missing_streams) else "LOW",
                    start_time=None,
                    end_time=None,
                    sample_count=len(missing_streams),
                    source_system=None,
                    source_component=None,
                    session_id=None,
                    evidence={"missing_streams": missing_streams, "schema_version": schema_ver},
                    contributing_signals=(TELEMETRY_QUALITY_FAMILY,),
                    explanation=(
                        f"Required MAVLink telemetry stream(s) missing from dataset: {missing_streams}. "
                        "Multi-sensor checks depending on missing streams are marked INSUFFICIENT_EVIDENCE."
                    ),
                    limitations=("Absence of a telemetry stream precludes confirmation or refutation of faults in that modality.",),
                )
            )

        ts_qual = quality_report.get("timestamp_quality", {})
        mono = ts_qual.get("received_mono_ns", {}) if isinstance(ts_qual, Mapping) else {}
        out_of_order = int(mono.get("out_of_order_count", 0) or 0)
        missing_mono = int(mono.get("missing_count", 0) or 0)
        invalid_mono = int(mono.get("invalid_count", 0) or 0)
        if (
            (out_of_order > 0 or missing_mono > 0 or invalid_mono > 0)
            and "NAV_DATA_MISSING_TIMESTAMPS_EXCLUDED" not in existing_rules
            and "NAV_DATA_INVALID_CLOCK_DOMAIN_EXCLUDED" not in existing_rules
        ):
            events.append(
                _make_raw_event(
                    event_code="MS_QUAL_TIMESTAMP_DISCONTINUITY",
                    category="telemetry_quality",
                    severity="MEDIUM" if out_of_order > 0 else "LOW",
                    start_time=None,
                    end_time=None,
                    sample_count=out_of_order + missing_mono + invalid_mono,
                    source_system=None,
                    source_component=None,
                    session_id=None,
                    evidence={
                        "out_of_order_count": out_of_order,
                        "missing_count": missing_mono,
                        "invalid_count": invalid_mono,
                    },
                    contributing_signals=(TELEMETRY_QUALITY_FAMILY,),
                    explanation=(
                        f"Host monotonic clock quality reported out_of_order={out_of_order}, missing={missing_mono}, invalid={invalid_mono}."
                    ),
                    limitations=("Non-monotonic or missing host timestamps require causal session splitting and reduce temporal alignment confidence.",),
                )
            )

    return events


# ---------------------------------------------------------------------------
# Causal Correlation & Explainable Diagnostic Synthesis
# ---------------------------------------------------------------------------

def _stream_record_count(quality_report: Mapping[str, Any] | None, stream_name: str) -> int:
    if not isinstance(quality_report, Mapping):
        return 0
    msg_dist = quality_report.get("message_distribution", {})
    counts = msg_dist.get("by_message_type", msg_dist) if isinstance(msg_dist, Mapping) else {}
    entry = counts.get(stream_name, 0)
    if isinstance(entry, Mapping):
        return int(entry.get("count", 0) or 0)
    return int(entry or 0)


def _assign_deterministic_event_ids(events: Sequence[UnifiedAnomalyEvent]) -> list[UnifiedAnomalyEvent]:
    sorted_evs = sorted(
        events,
        key=lambda e: (
            -1 if e.session_id is None else e.session_id,
            -1 if e.start_time is None else e.start_time,
            -1 if e.source_system is None else e.source_system,
            -1 if e.source_component is None else e.source_component,
            e.event_code,
            e.sample_count,
        ),
    )
    return [replace(ev, event_id=f"EVT-{i:04d}") for i, ev in enumerate(sorted_evs, start=1)]


def _extract_missing_telemetry_notes(
    quality_report: Mapping[str, Any] | None,
    nav_summary: Mapping[str, Any] | None,
    m36_summary: Mapping[str, Any] | None,
    cluster_events: Sequence[UnifiedAnomalyEvent],
) -> tuple[str, ...]:
    notes: list[str] = []
    for ev in cluster_events:
        if ev.event_code == "MS_QUAL_MISSING_REQUIRED_STREAMS":
            notes.append(f"Missing required streams: {ev.evidence.get('missing_streams')}")
        elif ev.event_code == "MS_QUAL_MAG_UNAVAILABLE":
            notes.append("Magnetometer updates unavailable across session HIGHRES_IMU rows.")
        elif ev.event_code == "MS_QUAL_BARO_UNAVAILABLE":
            notes.append("Barometer updates unavailable across session HIGHRES_IMU rows.")
        elif ev.event_code in ("NAV_GPS_INVALID_FIX_EXCLUDED", "NAV_GPS_INVALID_FIX", "NAV_GPS_INSUFFICIENT_FIX"):
            notes.append(f"GPS position fix unusable or excluded ({ev.event_code}, n={ev.sample_count}).")
        elif ev.event_code in ("NAV_DATA_UNMATCHED_FUSED_POSITION", "NAV_DATA_STALE_FUSED_POSITION_MATCH", "NAV_GPS_HEALTH_OR_FUSION_STALE"):
            notes.append(f"Stale or unmatched state context ({ev.event_code}).")
    if m36_summary:
        imu_status = m36_summary.get("imu_feature_status_counts", {})
        if isinstance(imu_status, Mapping):
            hdg = imu_status.get("mag_heading_vs_yaw_diff_status", {})
            if isinstance(hdg, Mapping) and hdg.get("VALID", 0) == 0 and hdg:
                notes.append("Tilt-compensated magnetometer heading vs yaw marked NOT_APPLICABLE (declination/orientation uncalibrated).")
    if quality_report:
        if _stream_record_count(quality_report, "ATTITUDE") == 0:
            notes.append("ATTITUDE stream absent: body-to-NED rotation and gyro-vs-attitude comparisons unavailable.")
        if _stream_record_count(quality_report, "ESTIMATOR_STATUS") == 0:
            notes.append("ESTIMATOR_STATUS stream absent: EKF2 innovation ratios and fusion flags unavailable.")
    return tuple(dict.fromkeys(notes))


def correlate_anomaly_events(
    events: Sequence[UnifiedAnomalyEvent],
    *,
    config: MultiSensorDetectorConfig | None = None,
    quality_report: Mapping[str, Any] | None = None,
    nav_summary: Mapping[str, Any] | None = None,
    m36_summary: Mapping[str, Any] | None = None,
) -> tuple[tuple[UnifiedAnomalyEvent, ...], tuple[CorrelatedDiagnostic, ...]]:
    """Group causally related UnifiedAnomalyEvents within (src_system, src_component, session_id)
    using causal sweep-line correlation without cross-session or future-leakage contamination."""
    cfg = config or MultiSensorDetectorConfig()
    assigned = _assign_deterministic_event_ids(events)
    if not assigned:
        return (), ()

    # Partition into (source_system, source_component, session_id).
    # Aggregate events with missing timestamps/session_id cluster only among themselves.
    buckets: dict[tuple[int | None, int | None, int | None, bool], list[UnifiedAnomalyEvent]] = {}
    for ev in assigned:
        has_time = ev.start_time is not None and ev.end_time is not None and ev.session_id is not None
        bkey = (ev.source_system, ev.source_component, ev.session_id, has_time)
        buckets.setdefault(bkey, []).append(ev)

    clusters: list[list[UnifiedAnomalyEvent]] = []
    for bkey in sorted(
        buckets.keys(),
        key=lambda k: (k[3], -1 if k[2] is None else k[2], -1 if k[0] is None else k[0], -1 if k[1] is None else k[1]),
    ):
        group = buckets[bkey]
        has_time = bkey[3]
        if not has_time:
            for ev in group:
                clusters.append([ev])
            continue

        # Causal sweep-line clustering sorted by start_time
        group_sorted = sorted(group, key=lambda e: (e.start_time or 0, e.end_time or 0, e.event_id))
        cur_cluster: list[UnifiedAnomalyEvent] = []
        cur_end = -1
        for ev in group_sorted:
            ev_start = ev.start_time or 0
            ev_end = ev.end_time or ev_start
            if not cur_cluster:
                cur_cluster = [ev]
                cur_end = ev_end
            elif ev_start <= cur_end + cfg.correlation_window_ns:
                cur_cluster.append(ev)
                cur_end = max(cur_end, ev_end)
            else:
                clusters.append(cur_cluster)
                cur_cluster = [ev]
                cur_end = ev_end
        if cur_cluster:
            clusters.append(cur_cluster)

    # Sort clusters canonically for deterministic diagnostic IDs
    clusters.sort(
        key=lambda cl: (
            -1 if cl[0].session_id is None else cl[0].session_id,
            -1 if cl[0].start_time is None else min(e.start_time for e in cl if e.start_time is not None),
            cl[0].event_id,
        )
    )

    # Build related_event_ids mapping & CorrelatedDiagnostic objects
    peer_map: dict[str, tuple[str, ...]] = {}
    diagnostics: list[CorrelatedDiagnostic] = []
    for i, cl in enumerate(clusters, start=1):
        did = f"DIAG-{i:04d}"
        eids = tuple(e.event_id for e in cl)
        for eid in eids:
            peer_map[eid] = tuple(other for other in eids if other != eid)

        timed_starts = [e.start_time for e in cl if e.start_time is not None]
        timed_ends = [e.end_time for e in cl if e.end_time is not None]
        st = min(timed_starts) if timed_starts else None
        en = max(timed_ends) if timed_ends else None
        missing_tel = _extract_missing_telemetry_notes(quality_report, nav_summary, m36_summary, cl)
        (
            ctype,
            sev,
            strength,
            phys_cnt,
            has_est,
            summary,
            observations,
            why,
            alts,
            cannot_conclude,
            lims,
        ) = _classify_cluster_full(cl, missing_tel)

        diagnostics.append(
            CorrelatedDiagnostic(
                diagnostic_id=did,
                correlation_type=ctype,
                severity=sev,
                evidence_strength=strength,
                start_time=st,
                end_time=en,
                duration=_calc_duration_s(st, en),
                source_system=cl[0].source_system,
                source_component=cl[0].source_component,
                session_id=cl[0].session_id,
                event_ids=eids,
                event_codes=tuple(dict.fromkeys(e.event_code for e in cl)),
                contributing_signals=tuple(sorted({s for e in cl for s in e.contributing_signals})),
                independent_physical_sensor_count=phys_cnt,
                includes_estimator_evidence=has_est,
                summary=summary,
                what_was_observed=observations,
                why_classified=why,
                alternative_explanations=alts,
                missing_telemetry=missing_tel,
                cannot_conclude=cannot_conclude,
                limitations=lims,
            )
        )

    updated_events = tuple(
        replace(ev, related_event_ids=peer_map.get(ev.event_id, ()))
        for ev in assigned
    )
    return updated_events, tuple(diagnostics)


def _classify_cluster_full(
    cluster: Sequence[UnifiedAnomalyEvent],
    missing_telemetry: tuple[str, ...],
) -> tuple[
    CorrelationType,
    UnifiedSeverity,
    EvidenceStrength,
    int,
    bool,
    str,
    tuple[str, ...],
    str,
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
]:
    all_signals = {sig for ev in cluster for sig in ev.contributing_signals}
    phys_signals = sorted(s for s in all_signals if s in PHYSICAL_SENSOR_FAMILIES)
    has_estimator = ESTIMATOR_FAMILY in all_signals
    max_ev_sev_rank = max(SEVERITY_ORDER[ev.severity] for ev in cluster)
    rank_to_sev = {v: k for k, v in SEVERITY_ORDER.items()}
    base_sev: UnifiedSeverity = rank_to_sev[min(max_ev_sev_rank, SEVERITY_ORDER["HIGH"])]

    only_quality_or_insuff = not phys_signals and not has_estimator
    has_insuff_code = any(ev.category == "insufficient_evidence" for ev in cluster)
    has_physical_non_gps = bool(set(phys_signals) - {"gps"})
    has_gps = "gps" in phys_signals
    has_explicit_est_rule = any(
        ev.event_code in ("MS_EST_INNOVATION_HIGH", "MS_EST_FLAG_ACTIVE", "NAV_GNSS_FUSION_UNAVAILABLE")
        or ev.category == "gps_system_health"
        or ev.category == "system_health"
        for ev in cluster
    )
    has_sustained_gps_nav_div = any(
        ev.event_code in (
            "NAV_POS_SUSTAINED_DIVERGENCE",
            "NAV_POS_TRANSIENT_DIVERGENCE",
            "NAV_HOST_RESIDUAL_RATE_SUSTAINED",
            "MS_GPS_GPOS_SPEED_MISMATCH",
            "MS_GPS_COURSE_TRACK_MISMATCH",
        )
        for ev in cluster
    )

    if only_quality_or_insuff:
        ctype: CorrelationType = "insufficient_evidence" if has_insuff_code else "telemetry_quality_issue"
        sev: UnifiedSeverity = base_sev if base_sev in ("INFO", "LOW", "MEDIUM") else "LOW"
        strength: EvidenceStrength = "LIMITED"
        summary = f"Telemetry quality / observability limitation ({', '.join(sorted({e.event_code for e in cluster}))})."
        why = (
            "Classified based on missing streams, invalid/excluded records, stale context, or timing discontinuities "
            "without direct physical sensor fault confirmation."
        )
        alts = (
            "Scheduled pre-fix period, sub-rate stream timing, logging/link dropout, or incomplete vehicle stream configuration.",
        )
        cannot = (
            "Cannot confirm physical sensor hardware faults, navigation spoofing, or estimator integrity failures where telemetry is missing or degraded.",
        )
    elif len(phys_signals) >= 2:
        ctype = "multi_sensor_corroborated_anomaly"
        sev = "CRITICAL" if max_ev_sev_rank >= SEVERITY_ORDER["HIGH"] else "HIGH"
        strength = "STRONG"
        summary = f"Multi-sensor corroborated anomaly across independent physical modalities {phys_signals}."
        why = (
            f"Classified as multi_sensor_corroborated_anomaly because {len(phys_signals)} independent physical "
            f"modalities ({', '.join(phys_signals)}) exhibited anomalies within the causal correlation window"
            + (" with coupled estimator evidence." if has_estimator else ".")
        )
        alts = (
            "Concurrent environmental disturbance (high vibration, EM interference), physical airframe shock, "
            "or shared power/bus disruption affecting multiple sensors.",
        )
        cannot = (
            "Cannot prove intentional RF GPS spoofing or determine mechanical root cause beyond recorded telemetry disagreements.",
        )
    elif has_gps and not has_physical_non_gps and not has_explicit_est_rule and has_sustained_gps_nav_div:
        ctype = "navigation_inconsistency"
        sev = base_sev
        strength = "MODERATE" if max_ev_sev_rank >= SEVERITY_ORDER["HIGH"] else "LIMITED"
        summary = "GPS-vs-fused navigation inconsistency without independent physical or explicit EKF2 rejection corroboration."
        why = (
            "GPS_RAW_INT position/speed/course disagreed with coupled GLOBAL_POSITION_INT/LOCAL_POSITION_NED estimates "
            "while independent IMU/mag/baro sensors stayed within bounds and no explicit EKF2 rejection fired."
        )
        alts = (
            "Corrupted GPS measurements/offset/drift, coupled EKF2 dead-reckoning drift, or transient fix degradation.",
        )
        cannot = (
            "Cannot isolate GPS vs fused-position error source from GPS-vs-GPOS comparison alone and cannot prove RF spoofing.",
        )
    elif (len(phys_signals) == 1) and (has_estimator or has_explicit_est_rule):
        if has_explicit_est_rule and any(
            ev.event_code in (
                "NAV_GNSS_FUSION_UNAVAILABLE",
                "MS_EST_INNOVATION_HIGH",
                "MS_EST_FLAG_ACTIVE",
                "NAV_GPS_SENSOR_UNHEALTHY",
            )
            or ev.category == "system_health"
            for ev in cluster
        ):
            ctype = "correlated_estimator_and_physical_sensor"
            sev = base_sev
            strength = "STRONG" if max_ev_sev_rank >= SEVERITY_ORDER["HIGH"] else "MODERATE"
            summary = f"Correlated {phys_signals[0]} anomaly and EKF2/subsystem diagnostic."
            why = (
                f"Anomaly in {phys_signals[0]} coincided temporally with explicit EKF2 aiding/innovation/flag response "
                "or autopilot SYS_STATUS sensor health degradation in the same source and session."
            )
            alts = (
                f"Genuine {phys_signals[0]} fault/loss rejected by PX4 EKF2, or subsystem reconfiguration/health flag change.",
            )
            cannot = (
                "Coupled EKF2 response and one physical sensor are NOT two independent physical sensors; cannot prove external RF spoofing.",
            )
        else:
            ctype = "single_sensor_anomaly"
            sev = base_sev
            strength = "MODERATE" if max_ev_sev_rank >= SEVERITY_ORDER["MEDIUM"] else "LIMITED"
            summary = f"Single-modality {phys_signals[0]} anomaly relative to coupled reference state."
            why = (
                f"Anomaly was observed in {phys_signals[0]} compared against coupled estimator state without "
                "independent non-GPS physical sensor corroboration."
            )
            alts = (
                f"Bias, spike, or noise in {phys_signals[0]}; OR coupled reference state (ATTITUDE/GLOBAL_POSITION_INT) drift.",
            )
            cannot = (
                "Cannot eliminate coupled reference state error or confirm multi-sensor failure or RF spoofing.",
            )
    elif not phys_signals and has_estimator:
        ctype = "navigation_inconsistency"
        sev = base_sev
        strength = "MODERATE" if max_ev_sev_rank >= SEVERITY_ORDER["HIGH"] else "LIMITED"
        summary = "Coupled EKF2 estimator state/innovation anomaly without physical sensor fault threshold breach."
        why = (
            "ESTIMATOR_STATUS reported elevated innovations or internal filter flags while recorded physical sensor "
            "features stayed within individual anomaly thresholds."
        )
        alts = (
            "Sub-threshold physical disturbance rejected by EKF2 gating, filter tuning sensitivity, or unmodeled dynamic maneuver.",
        )
        cannot = (
            "Coupled estimator alerts alone cannot identify a specific faulty physical sensor or prove RF GPS spoofing.",
        )
    else:
        ctype = "single_sensor_anomaly"
        sev = base_sev
        strength = "MODERATE" if max_ev_sev_rank >= SEVERITY_ORDER["MEDIUM"] else "LIMITED"
        sig_label = phys_signals[0] if phys_signals else "unknown_sensor"
        summary = f"Isolated single-sensor anomaly in {sig_label}."
        why = (
            f"Only physical modality {sig_label} crossed configured anomaly thresholds within this temporal window."
        )
        alts = (
            f"Sensor bias/noise burst in {sig_label}, unmodeled airframe vibration, or transient maneuver acceleration.",
        )
        cannot = (
            "Single-sensor anomaly cannot confirm systemic navigation failure or RF GPS spoofing.",
        )

    observations = tuple(ev.explanation for ev in cluster)
    lims = list(_BASELINE_LIMITATIONS[:3])
    for ev in cluster:
        for l in ev.limitations:
            if l not in lims:
                lims.append(l)

    return (
        ctype,
        sev,
        strength,
        len(phys_signals),
        has_estimator,
        summary,
        observations,
        why,
        alts,
        cannot,
        tuple(lims),
    )


def _events_to_frame(events: Sequence[UnifiedAnomalyEvent]) -> pd.DataFrame:
    cols = [
        "event_id",
        "event_code",
        "category",
        "severity",
        "start_time",
        "end_time",
        "duration",
        "sample_count",
        "source_system",
        "source_component",
        "session_id",
        "contributing_signals",
        "related_event_ids",
        "explanation",
    ]
    if not events:
        return pd.DataFrame(columns=cols)
    rows = []
    for ev in events:
        rows.append(
            {
                "event_id": ev.event_id,
                "event_code": ev.event_code,
                "category": ev.category,
                "severity": ev.severity,
                "start_time": ev.start_time,
                "end_time": ev.end_time,
                "duration": ev.duration,
                "sample_count": ev.sample_count,
                "source_system": ev.source_system,
                "source_component": ev.source_component,
                "session_id": ev.session_id,
                "contributing_signals": ",".join(ev.contributing_signals),
                "related_event_ids": ",".join(ev.related_event_ids),
                "explanation": ev.explanation,
            }
        )
    return pd.DataFrame(rows, columns=cols)


def detect_multisensor_anomalies(
    nav_features: NavigationFeatureResult,
    multisensor_features: MultiSensorFeatureResult,
    nav_anomalies: AnomalyDetectionResult,
    *,
    quality_report: Mapping[str, Any] | None = None,
    dataset: TelemetryDataset | None = None,
    config: MultiSensorDetectorConfig | None = None,
) -> MultiSensorDetectionResult:
    """Fuse existing M3.2 quality, M3.3.3 navigation features, M3.4.1 nav anomalies,
    and M3.6 multi-sensor features into an explainable unified diagnostic result."""
    if not isinstance(nav_features, NavigationFeatureResult):
        raise MultiSensorDetectionError("nav_features must be a NavigationFeatureResult")
    if not isinstance(multisensor_features, MultiSensorFeatureResult):
        raise MultiSensorDetectionError("multisensor_features must be a MultiSensorFeatureResult")
    if not isinstance(nav_anomalies, AnomalyDetectionResult):
        raise MultiSensorDetectionError("nav_anomalies must be an AnomalyDetectionResult")

    cfg = config or MultiSensorDetectorConfig()
    if quality_report is None and dataset is not None:
        quality_report = analyze_telemetry_quality(dataset)

    raw_events: list[UnifiedAnomalyEvent] = []
    raw_events.extend(_convert_m34_events(nav_anomalies))
    raw_events.extend(_detect_group_a_gps_kinematics(multisensor_features.nav_features_frame, cfg))
    raw_events.extend(_detect_group_b_imu(multisensor_features.imu_features_frame, cfg))
    raw_events.extend(_detect_group_c_magnetometer(multisensor_features.imu_features_frame, cfg))
    raw_events.extend(_detect_group_d_barometer(multisensor_features.imu_features_frame, cfg))
    raw_events.extend(_detect_group_e_estimator(multisensor_features.nav_features_frame, cfg))
    raw_events.extend(
        _detect_group_f_system_and_quality(
            dataset,
            nav_features,
            multisensor_features,
            quality_report,
            nav_anomalies,
            cfg,
        )
    )

    events, diagnostics = correlate_anomaly_events(
        raw_events,
        config=cfg,
        quality_report=quality_report,
        nav_summary=nav_features.summary,
        m36_summary=multisensor_features.summary,
    )
    events_frame = _events_to_frame(events)

    sev_counts = dict(Counter(e.severity for e in events))
    diag_type_counts = dict(Counter(d.correlation_type for d in diagnostics))
    highest_sev = (
        max((e.severity for e in events), key=lambda s: SEVERITY_ORDER[s])
        if not diagnostics
        else max((d.severity for d in diagnostics), key=lambda s: SEVERITY_ORDER[s])
    ) if (events or diagnostics) else "INFO"

    non_quality_diagnostics = [
        d for d in diagnostics if d.correlation_type not in ("telemetry_quality_issue", "insufficient_evidence")
    ]
    overall_status = (
        "anomaly_detected"
        if non_quality_diagnostics
        else (
            "insufficient_evidence"
            if any(d.correlation_type == "insufficient_evidence" for d in diagnostics)
            else ("quality_advisory" if diagnostics else "nominal")
        )
    )

    summary = {
        "overall_status": overall_status,
        "highest_severity": highest_sev,
        "total_events": len(events),
        "total_correlated_diagnostics": len(diagnostics),
        "non_quality_diagnostic_count": len(non_quality_diagnostics),
        "event_counts_by_severity": sev_counts,
        "event_counts_by_code": dict(Counter(e.event_code for e in events)),
        "diagnostic_counts_by_type": diag_type_counts,
        "diagnostic_counts_by_strength": dict(Counter(d.evidence_strength for d in diagnostics)),
        "schema_version": multisensor_features.schema_version,
        "alignment_clock": multisensor_features.alignment_clock,
        "is_degraded_clock": bool(multisensor_features.is_degraded_clock),
    }

    provenance = {
        "detector_milestone": "M3.8",
        "rule_based_only": True,
        "reused_modules": [
            "telemetry_analysis.quality_analyzer",
            "telemetry_analysis.navigation_features",
            "telemetry_analysis.anomaly_detector",
            "telemetry_analysis.multisensor_features",
        ],
        "source_path": str(dataset.source_path) if dataset is not None else nav_features.provenance.get("source_path"),
        "schema_version": multisensor_features.schema_version,
        "alignment_clock": multisensor_features.alignment_clock,
        "config": {
            "correlation_window_ns": cfg.correlation_window_ns,
            "accel_vert_residual_sustained_mps2": cfg.accel_vert_residual_sustained_mps2,
            "min_sustained_accel_samples": cfg.min_sustained_accel_samples,
            "accel_vert_residual_spike_mps2": cfg.accel_vert_residual_spike_mps2,
            "disarmed_accel_residual_mps2": cfg.disarmed_accel_residual_mps2,
            "gyro_att_rate_diff_warn_rad_s": cfg.gyro_att_rate_diff_warn_rad_s,
            "mag_norm_bounds_gauss": [cfg.mag_norm_min_gauss, cfg.mag_norm_max_gauss],
            "baro_alt_step_diff_threshold_m": cfg.baro_alt_step_diff_threshold_m,
            "est_innovation_warn_ratio": cfg.est_innovation_warn_ratio,
        },
        "quality_summary": (
            {
                "dataset_summary": _to_builtin(quality_report.get("dataset_summary", {})),
                "gps_quality": _to_builtin(quality_report.get("gps_quality", {})),
            }
            if quality_report is not None
            else None
        ),
    }

    combined_lims = list(_BASELINE_LIMITATIONS)
    for src_lim in (*nav_anomalies.limitations, *multisensor_features.limitations):
        if src_lim not in combined_lims:
            combined_lims.append(src_lim)

    return MultiSensorDetectionResult(
        events=events,
        events_frame=events_frame,
        correlated_diagnostics=diagnostics,
        summary=summary,
        provenance=provenance,
        limitations=tuple(combined_lims),
    )


def analyze_multisensor_navigation(
    dataset: TelemetryDataset,
    *,
    nav_config: NavigationFeatureConfig | None = None,
    multisensor_config: MultiSensorFeatureConfig | None = None,
    nav_anomaly_config: AnomalyConfig | None = None,
    detector_config: MultiSensorDetectorConfig | None = None,
) -> MultiSensorDetectionResult:
    """End-to-end M3.8 entry point starting from a validated TelemetryDataset."""
    if not isinstance(dataset, TelemetryDataset):
        raise MultiSensorDetectionError("dataset must be a TelemetryDataset")

    quality_report = analyze_telemetry_quality(dataset)
    nav_features = extract_gps_consistency_features(dataset, config=nav_config)
    multisensor_features = extract_multisensor_features(dataset, config=multisensor_config)
    nav_anomalies = detect_navigation_anomalies(nav_features, config=nav_anomaly_config)

    return detect_multisensor_anomalies(
        nav_features,
        multisensor_features,
        nav_anomalies,
        quality_report=quality_report,
        dataset=dataset,
        config=detector_config,
    )


def build_diagnostic_report(result: MultiSensorDetectionResult) -> dict[str, Any]:
    """Generate a structured, human- and JSON-readable explainable diagnostic report."""
    if not isinstance(result, MultiSensorDetectionResult):
        raise MultiSensorDetectionError("result must be a MultiSensorDetectionResult")

    return {
        "report_type": "NAVGUARD_M3_8_DIAGNOSTIC_REPORT",
        "overall_status": result.summary.get("overall_status"),
        "highest_severity": result.summary.get("highest_severity"),
        "schema_version": result.summary.get("schema_version"),
        "alignment_clock": result.summary.get("alignment_clock"),
        "is_degraded_clock": result.summary.get("is_degraded_clock"),
        "counts": {
            "events": result.summary.get("total_events", 0),
            "correlated_diagnostics": result.summary.get("total_correlated_diagnostics", 0),
            "non_quality_diagnostics": result.summary.get("non_quality_diagnostic_count", 0),
            "events_by_severity": _to_builtin(result.summary.get("event_counts_by_severity", {})),
            "diagnostics_by_correlation_type": _to_builtin(
                result.summary.get("diagnostic_counts_by_type", {})
            ),
            "diagnostics_by_evidence_strength": _to_builtin(
                result.summary.get("diagnostic_counts_by_strength", {})
            ),
        },
        "diagnostics": [d.to_dict() for d in result.correlated_diagnostics],
        "events": [e.to_dict() for e in result.events],
        "telemetry_quality": _to_builtin(result.provenance.get("quality_summary")),
        "provenance": _to_builtin(result.provenance),
        "limitations": list(result.limitations),
    }


__all__ = [
    "CorrelationType",
    "CorrelatedDiagnostic",
    "EvidenceStrength",
    "MultiSensorDetectionError",
    "MultiSensorDetectionResult",
    "MultiSensorDetectorConfig",
    "UnifiedAnomalyEvent",
    "UnifiedSeverity",
    "analyze_multisensor_navigation",
    "build_diagnostic_report",
    "correlate_anomaly_events",
    "detect_multisensor_anomalies",
]
