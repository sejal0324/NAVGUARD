"""Deterministic rule-based navigation consistency & data-quality anomaly engine."""

from __future__ import annotations

import copy
import math
from bisect import bisect_right
from dataclasses import dataclass, field
from typing import Any, Literal, Mapping

import pandas as pd

from telemetry_analysis.loader import TelemetryDataset
from telemetry_analysis.navigation_features import (
    NavigationFeatureConfig,
    NavigationFeatureResult,
    extract_gps_consistency_features,
)

Severity = Literal["info", "warning", "high"]
EventCategory = Literal[
    "gps_fused_position_divergence",
    "gps_quality_degradation",
    "invalid_gps_fix",
    "gps_sensor_unhealthy",
    "gnss_fusion_unavailable",
    "gps_health_or_fusion_unknown",
    "navigation_data_inconsistency",
    "residual_rate_anomaly",
]
EventClass = Literal["navigation_consistency", "data_quality"]

_SEVERITY_ORDER: dict[str, int] = {"high": 0, "warning": 1, "info": 2}


class AnomalyDetectionError(ValueError):
    """Raised when anomaly detection configuration or inputs are invalid."""


@dataclass(frozen=True)
class AnomalyConfig:
    """Configuration for M3.4.1 rule-based navigation anomaly detection.

    All defaults are initial engineering thresholds for diagnostic separation
    and telemetry triage—not validated real-world operational detection limits.
    When ``horizontal_residual_threshold_m`` is None, the threshold from
    ``NavigationFeatureResult.provenance["thresholds"]`` is reused.
    ``max_divergence_gap_s`` is an inclusive upper bound on host alignment-clock
    spacing between consecutive valid samples in one divergence run
    (``0 <= dt_s <= max_divergence_gap_s`` stays grouped; ``dt_s > max_divergence_gap_s``
    splits the run even within the same host session).
    """

    horizontal_residual_threshold_m: float | None = None
    min_sustained_divergence_samples: int = 3
    min_sustained_divergence_duration_s: float = 0.0
    max_divergence_gap_s: float = 1.5
    max_abs_host_residual_rate_mps: float = 5.0
    min_sustained_rate_samples: int = 2
    stale_match_age_ms: float | None = 150.0
    min_sustained_health_fault_samples: int = 3
    emit_unverified_quality_events: bool = True
    emit_unknown_health_or_fusion_events: bool = True
    emit_legacy_clock_warning: bool = True

    def __post_init__(self) -> None:
        if self.horizontal_residual_threshold_m is not None and (
            not math.isfinite(self.horizontal_residual_threshold_m)
            or self.horizontal_residual_threshold_m < 0.0
        ):
            raise AnomalyDetectionError(
                "horizontal_residual_threshold_m must be finite and >= 0."
            )
        if self.min_sustained_divergence_samples < 2:
            raise AnomalyDetectionError(
                "min_sustained_divergence_samples must be >= 2."
            )
        if (
            not math.isfinite(self.min_sustained_divergence_duration_s)
            or self.min_sustained_divergence_duration_s < 0.0
        ):
            raise AnomalyDetectionError(
                "min_sustained_divergence_duration_s must be finite and >= 0."
            )
        if not math.isfinite(self.max_divergence_gap_s) or self.max_divergence_gap_s <= 0.0:
            raise AnomalyDetectionError(
                "max_divergence_gap_s must be finite and > 0."
            )
        if (
            not math.isfinite(self.max_abs_host_residual_rate_mps)
            or self.max_abs_host_residual_rate_mps <= 0.0
        ):
            raise AnomalyDetectionError(
                "max_abs_host_residual_rate_mps must be finite and > 0."
            )
        if self.min_sustained_rate_samples < 2:
            raise AnomalyDetectionError("min_sustained_rate_samples must be >= 2.")
        if self.stale_match_age_ms is not None and (
            not math.isfinite(self.stale_match_age_ms)
            or self.stale_match_age_ms <= 0.0
        ):
            raise AnomalyDetectionError("stale_match_age_ms must be finite and > 0.")
        if self.min_sustained_health_fault_samples < 2:
            raise AnomalyDetectionError(
                "min_sustained_health_fault_samples must be >= 2."
            )


@dataclass(frozen=True)
class AnomalyEvent:
    """Deterministic, auditable rule-based navigation or data-quality event.

    ``first_ref_row_index`` and ``last_ref_row_index`` record zero-based
    positional row ordinals from the input dataset DataFrame.
    """

    rule_id: str
    severity: Severity
    category: EventCategory
    event_class: EventClass
    src_system: int | None
    src_component: int | None
    alignment_session_id: int | None
    alignment_clock: str
    start_clock_ns: int | None
    end_clock_ns: int | None
    first_ref_row_index: int | None
    last_ref_row_index: int | None
    sample_count: int
    comparison_qualified: bool
    gps_quality_qualified: bool
    evidence: dict[str, Any]
    thresholds: dict[str, Any]
    explanation: str

    def to_dict(self) -> dict[str, Any]:
        """Return a strictly JSON-serializable representation of the event."""
        return {
            "rule_id": self.rule_id,
            "severity": self.severity,
            "category": self.category,
            "event_class": self.event_class,
            "src_system": self.src_system,
            "src_component": self.src_component,
            "alignment_session_id": self.alignment_session_id,
            "alignment_clock": self.alignment_clock,
            "start_clock_ns": self.start_clock_ns,
            "end_clock_ns": self.end_clock_ns,
            "first_ref_row_index": self.first_ref_row_index,
            "last_ref_row_index": self.last_ref_row_index,
            "sample_count": self.sample_count,
            "comparison_qualified": self.comparison_qualified,
            "gps_quality_qualified": self.gps_quality_qualified,
            "evidence": dict(self.evidence),
            "thresholds": dict(self.thresholds),
            "explanation": self.explanation,
        }


@dataclass(frozen=True)
class AnomalyDetectionResult:
    """Read-only M3.4.1 anomaly detection output, summary, and provenance."""

    events: tuple[AnomalyEvent, ...]
    events_frame: pd.DataFrame
    schema_version: str
    alignment_clock: str
    is_degraded_clock: bool
    summary: dict[str, Any]
    provenance: dict[str, Any]
    limitations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return a strictly JSON-serializable representation of the full result."""
        return {
            "schema_version": self.schema_version,
            "alignment_clock": self.alignment_clock,
            "is_degraded_clock": self.is_degraded_clock,
            "events": [ev.to_dict() for ev in self.events],
            "summary": dict(self.summary),
            "provenance": dict(self.provenance),
            "limitations": list(self.limitations),
        }


def _opt_int(val: Any) -> int | None:
    return None if pd.isna(val) else int(val)


def _opt_float(val: Any) -> float | None:
    if pd.isna(val):
        return None
    fval = float(val)
    return fval if math.isfinite(fval) else None


def _opt_bool(val: Any) -> bool:
    if pd.isna(val):
        return False
    return bool(val)


def _build_events_frame(events: tuple[AnomalyEvent, ...]) -> pd.DataFrame:
    if not events:
        return pd.DataFrame(
            {
                "rule_id": pd.Series([], dtype="string"),
                "severity": pd.Series([], dtype="string"),
                "category": pd.Series([], dtype="string"),
                "event_class": pd.Series([], dtype="string"),
                "src_system": pd.Series([], dtype="UInt8"),
                "src_component": pd.Series([], dtype="UInt8"),
                "alignment_session_id": pd.Series([], dtype="Int64"),
                "alignment_clock": pd.Series([], dtype="string"),
                "start_clock_ns": pd.Series([], dtype="UInt64"),
                "end_clock_ns": pd.Series([], dtype="UInt64"),
                "first_ref_row_index": pd.Series([], dtype="Int64"),
                "last_ref_row_index": pd.Series([], dtype="Int64"),
                "sample_count": pd.Series([], dtype="Int64"),
                "comparison_qualified": pd.Series([], dtype="boolean"),
                "gps_quality_qualified": pd.Series([], dtype="boolean"),
                "explanation": pd.Series([], dtype="string"),
            }
        )

    return pd.DataFrame(
        {
            "rule_id": pd.Series([e.rule_id for e in events], dtype="string"),
            "severity": pd.Series([e.severity for e in events], dtype="string"),
            "category": pd.Series([e.category for e in events], dtype="string"),
            "event_class": pd.Series([e.event_class for e in events], dtype="string"),
            "src_system": pd.Series(
                [pd.NA if e.src_system is None else e.src_system for e in events],
                dtype="UInt8",
            ),
            "src_component": pd.Series(
                [pd.NA if e.src_component is None else e.src_component for e in events],
                dtype="UInt8",
            ),
            "alignment_session_id": pd.Series(
                [
                    pd.NA if e.alignment_session_id is None else e.alignment_session_id
                    for e in events
                ],
                dtype="Int64",
            ),
            "alignment_clock": pd.Series(
                [e.alignment_clock for e in events], dtype="string"
            ),
            "start_clock_ns": pd.Series(
                [
                    pd.NA if e.start_clock_ns is None else e.start_clock_ns
                    for e in events
                ],
                dtype="UInt64",
            ),
            "end_clock_ns": pd.Series(
                [pd.NA if e.end_clock_ns is None else e.end_clock_ns for e in events],
                dtype="UInt64",
            ),
            "first_ref_row_index": pd.Series(
                [
                    pd.NA if e.first_ref_row_index is None else e.first_ref_row_index
                    for e in events
                ],
                dtype="Int64",
            ),
            "last_ref_row_index": pd.Series(
                [
                    pd.NA if e.last_ref_row_index is None else e.last_ref_row_index
                    for e in events
                ],
                dtype="Int64",
            ),
            "sample_count": pd.Series(
                [e.sample_count for e in events], dtype="Int64"
            ),
            "comparison_qualified": pd.Series(
                [e.comparison_qualified for e in events], dtype="boolean"
            ),
            "gps_quality_qualified": pd.Series(
                [e.gps_quality_qualified for e in events], dtype="boolean"
            ),
            "explanation": pd.Series([e.explanation for e in events], dtype="string"),
        }
    )


def _has_excluded_ref_between(
    *,
    prev_ref_idx: int | None,
    curr_ref_idx: int | None,
    excluded_ref_indices: tuple[int, ...],
    excluded_ref_context: Mapping[int, tuple[int | None, int | None, int | None]],
    stream_key: tuple[int | None, int | None, int],
) -> bool:
    """Return True if an upstream-excluded reference row for this stream lies strictly between indices."""
    if (
        prev_ref_idx is None
        or curr_ref_idx is None
        or not excluded_ref_indices
        or curr_ref_idx <= prev_ref_idx + 1
    ):
        return False

    lo = bisect_right(excluded_ref_indices, prev_ref_idx)
    hi = bisect_right(excluded_ref_indices, curr_ref_idx - 1)
    if lo >= hi:
        return False

    if not excluded_ref_context:
        return True

    sys_id, comp_id, sess_id = stream_key
    for pos in range(lo, hi):
        ex_idx = excluded_ref_indices[pos]
        ctx = excluded_ref_context.get(ex_idx)
        if ctx is None:
            return True
        ex_sys, ex_comp, ex_sess = ctx
        # Exclusions attributed to a different MAVLink source never break this stream.
        if (ex_sys, ex_comp) != (None, None) and (ex_sys, ex_comp) != (
            sys_id,
            comp_id,
        ):
            continue
        # Exclusions attributed to a different host session never break this stream.
        if ex_sess is not None and ex_sess != sess_id:
            continue
        return True
    return False


def _split_contiguous_runs(
    rows: list[dict[str, Any]],
    *,
    max_gap_ns: int | None = None,
    excluded_ref_indices: tuple[int, ...] = (),
    excluded_ref_context: Mapping[int, tuple[int | None, int | None, int | None]] = (),
    stream_key: tuple[int | None, int | None, int] | None = None,
) -> list[list[dict[str, Any]]]:
    """Group consecutive stream rows into runs, splitting on host gaps or excluded reference rows."""
    if not rows:
        return []
    eff_ctx: Mapping[int, tuple[int | None, int | None, int | None]] = (
        excluded_ref_context if isinstance(excluded_ref_context, Mapping) else {}
    )
    runs: list[list[dict[str, Any]]] = [[rows[0]]]
    for row in rows[1:]:
        prev = runs[-1][-1]
        consecutive = row["stream_seq"] == prev["stream_seq"] + 1
        within_gap = True
        if consecutive and max_gap_ns is not None:
            dt_ns = row["clock_ns"] - prev["clock_ns"]
            within_gap = 0 <= dt_ns <= max_gap_ns
        excluded_between = False
        if consecutive and within_gap and excluded_ref_indices:
            eff_key = (
                stream_key
                if stream_key is not None
                else (row["src_system"], row["src_component"], row["session_id"])
            )
            excluded_between = _has_excluded_ref_between(
                prev_ref_idx=prev["ref_row_index"],
                curr_ref_idx=row["ref_row_index"],
                excluded_ref_indices=excluded_ref_indices,
                excluded_ref_context=eff_ctx,
                stream_key=eff_key,
            )
        if consecutive and within_gap and not excluded_between:
            runs[-1].append(row)
        else:
            runs.append([row])
    return runs


def _finalize_divergence_events(
    *,
    stream_rows: list[dict[str, Any]],
    alignment_clock: str,
    pos_threshold_m: float,
    cfg: AnomalyConfig,
    excluded_ref_indices: tuple[int, ...] = (),
    excluded_ref_context: Mapping[int, tuple[int | None, int | None, int | None]] | None = None,
    stream_key: tuple[int | None, int | None, int] | None = None,
) -> list[AnomalyEvent]:
    flagged = [
        r
        for r in stream_rows
        if r["comparison_qualified"]
        and r["horizontal_residual_m"] is not None
        and r["horizontal_residual_m"] > pos_threshold_m
    ]
    max_gap_ns = int(round(cfg.max_divergence_gap_s * 1_000_000_000))
    events: list[AnomalyEvent] = []
    for run in _split_contiguous_runs(
        flagged,
        max_gap_ns=max_gap_ns,
        excluded_ref_indices=excluded_ref_indices,
        excluded_ref_context=excluded_ref_context or {},
        stream_key=stream_key,
    ):
        count = len(run)
        start_ns = run[0]["clock_ns"]
        end_ns = run[-1]["clock_ns"]
        duration_s = (end_ns - start_ns) / 1_000_000_000.0
        residuals = [float(r["horizontal_residual_m"]) for r in run]
        gps_qual_count = sum(1 for r in run if r["gps_quality_qualified"])
        gps_unqual_count = count - gps_qual_count
        any_gps_qual = gps_qual_count > 0
        all_gps_qual = gps_qual_count == count

        if count == 1:
            rule_id = "NAV_POS_SINGLE_SAMPLE_DIVERGENCE"
            severity: Severity = "warning" if all_gps_qual else "info"
            kind_desc = "Single-sample"
        elif (
            count >= cfg.min_sustained_divergence_samples
            and duration_s >= cfg.min_sustained_divergence_duration_s
        ):
            rule_id = "NAV_POS_SUSTAINED_DIVERGENCE"
            severity = "high" if all_gps_qual else "warning"
            kind_desc = "Sustained"
        else:
            rule_id = "NAV_POS_TRANSIENT_DIVERGENCE"
            severity = "warning" if all_gps_qual else "info"
            kind_desc = "Transient multi-sample"

        events.append(
            AnomalyEvent(
                rule_id=rule_id,
                severity=severity,
                category="gps_fused_position_divergence",
                event_class="navigation_consistency",
                src_system=run[0]["src_system"],
                src_component=run[0]["src_component"],
                alignment_session_id=run[0]["session_id"],
                alignment_clock=alignment_clock,
                start_clock_ns=start_ns,
                end_clock_ns=end_ns,
                first_ref_row_index=run[0]["ref_row_index"],
                last_ref_row_index=run[-1]["ref_row_index"],
                sample_count=count,
                comparison_qualified=True,
                gps_quality_qualified=all_gps_qual,
                evidence={
                    "max_horizontal_residual_m": max(residuals),
                    "min_horizontal_residual_m": min(residuals),
                    "duration_s": duration_s,
                    "gps_quality_qualified_sample_count": gps_qual_count,
                    "gps_quality_unqualified_sample_count": gps_unqual_count,
                    "any_sample_gps_quality_qualified": any_gps_qual,
                    "all_samples_gps_quality_qualified": all_gps_qual,
                    "gps_quality_statuses": sorted(
                        {r["gps_quality_status"] for r in run}
                    ),
                },
                thresholds={
                    "horizontal_residual_threshold_m": pos_threshold_m,
                    "min_sustained_divergence_samples": cfg.min_sustained_divergence_samples,
                    "min_sustained_divergence_duration_s": cfg.min_sustained_divergence_duration_s,
                    "max_divergence_gap_s": cfg.max_divergence_gap_s,
                },
                explanation=(
                    f"{kind_desc} GPS vs GLOBAL_POSITION_INT horizontal residual divergence: "
                    f"{count} sample(s) exceeded {pos_threshold_m} m (peak {max(residuals):.2f} m)."
                ),
            )
        )
    return events


def _finalize_quality_events(
    *,
    stream_rows: list[dict[str, Any]],
    alignment_clock: str,
    up_thresh: dict[str, Any],
    cfg: AnomalyConfig,
) -> list[AnomalyEvent]:
    events: list[AnomalyEvent] = []
    min_sats = int(up_thresh["min_satellites"])
    max_hdop = float(up_thresh["max_hdop"])
    max_h_acc = float(up_thresh["max_h_acc_m"])

    # B1: Poor GPS quality on valid-fix rows
    poor_rows = [
        r
        for r in stream_rows
        if r["gps_fix_valid"] and r["gps_quality_status"] == "poor"
    ]
    for run in _split_contiguous_runs(poor_rows):
        sats = [r["satellites_visible"] for r in run if r["satellites_visible"] is not None]
        hdops = [r["gps_hdop"] for r in run if r["gps_hdop"] is not None]
        h_accs = [r["gps_h_acc_m"] for r in run if r["gps_h_acc_m"] is not None]
        violated: list[str] = []
        if any(s < min_sats for s in sats):
            violated.append("satellites_visible")
        if any(h > max_hdop for h in hdops):
            violated.append("gps_hdop")
        if any(a > max_h_acc for a in h_accs):
            violated.append("gps_h_acc_m")

        events.append(
            AnomalyEvent(
                rule_id="NAV_GPS_QUALITY_DEGRADED",
                severity="warning",
                category="gps_quality_degradation",
                event_class="data_quality",
                src_system=run[0]["src_system"],
                src_component=run[0]["src_component"],
                alignment_session_id=run[0]["session_id"],
                alignment_clock=alignment_clock,
                start_clock_ns=run[0]["clock_ns"],
                end_clock_ns=run[-1]["clock_ns"],
                first_ref_row_index=run[0]["ref_row_index"],
                last_ref_row_index=run[-1]["ref_row_index"],
                sample_count=len(run),
                comparison_qualified=all(r["comparison_qualified"] for r in run),
                gps_quality_qualified=False,
                evidence={
                    "violated_metrics": violated,
                    "min_satellites_observed": min(sats) if sats else None,
                    "max_hdop_observed": max(hdops) if hdops else None,
                    "max_h_acc_m_observed": max(h_accs) if h_accs else None,
                },
                thresholds={
                    "min_satellites": min_sats,
                    "max_hdop": max_hdop,
                    "max_h_acc_m": max_h_acc,
                },
                explanation=(
                    f"GPS signal quality degraded across {len(run)} valid-fix sample(s); "
                    f"violated metric(s): {', '.join(violated) if violated else 'quality_threshold'}."
                ),
            )
        )

    # B2 & B3: Separate partial_unverified_accuracy vs fully unverified quality
    if cfg.emit_unverified_quality_events:
        for status_val, rule_id, desc in (
            (
                "partial_unverified_accuracy",
                "NAV_GPS_QUALITY_PARTIAL_UNVERIFIED",
                "Satellite count met threshold while both HDOP and horizontal accuracy were missing",
            ),
            (
                "unverified",
                "NAV_GPS_QUALITY_UNVERIFIED",
                "All GPS signal-quality metrics (satellites, HDOP, horizontal accuracy) were missing",
            ),
        ):
            unver_rows = [
                r
                for r in stream_rows
                if r["gps_fix_valid"] and r["gps_quality_status"] == status_val
            ]
            for run in _split_contiguous_runs(unver_rows):
                events.append(
                    AnomalyEvent(
                        rule_id=rule_id,
                        severity="info",
                        category="gps_quality_degradation",
                        event_class="data_quality",
                        src_system=run[0]["src_system"],
                        src_component=run[0]["src_component"],
                        alignment_session_id=run[0]["session_id"],
                        alignment_clock=alignment_clock,
                        start_clock_ns=run[0]["clock_ns"],
                        end_clock_ns=run[-1]["clock_ns"],
                        first_ref_row_index=run[0]["ref_row_index"],
                        last_ref_row_index=run[-1]["ref_row_index"],
                        sample_count=len(run),
                        comparison_qualified=all(r["comparison_qualified"] for r in run),
                        gps_quality_qualified=all(r["gps_quality_qualified"] for r in run),
                        evidence={"gps_quality_status": status_val},
                        thresholds={
                            "require_quality_metric_for_qualification": bool(
                                up_thresh["require_quality_metric_for_qualification"]
                            )
                        },
                        explanation=f"{desc} across {len(run)} sample(s).",
                    )
                )

    return events


def _finalize_invalid_fix_and_data_events(
    *,
    stream_rows: list[dict[str, Any]],
    alignment_clock: str,
    up_thresh: Mapping[str, Any],
    cfg: AnomalyConfig,
) -> list[AnomalyEvent]:
    events: list[AnomalyEvent] = []
    min_usable_fix = int(up_thresh.get("min_usable_gps_fix_type", 3))

    # C1: Insufficient GPS fix (e.g., 2D fix when 3D+ is required for navigation)
    insuff_fix_rows = [
        r
        for r in stream_rows
        if not r["gps_fix_valid"]
        and r["gps_fix_type"] is not None
        and 2 <= r["gps_fix_type"] < min_usable_fix
    ]
    for run in _split_contiguous_runs(insuff_fix_rows):
        fix_types = sorted({r["gps_fix_type"] for r in run if r["gps_fix_type"] is not None})
        coord_avail = sum(1 for r in run if r["gps_coordinates_available"])
        events.append(
            AnomalyEvent(
                rule_id="NAV_GPS_INSUFFICIENT_FIX",
                severity="warning",
                category="invalid_gps_fix",
                event_class="data_quality",
                src_system=run[0]["src_system"],
                src_component=run[0]["src_component"],
                alignment_session_id=run[0]["session_id"],
                alignment_clock=alignment_clock,
                start_clock_ns=run[0]["clock_ns"],
                end_clock_ns=run[-1]["clock_ns"],
                first_ref_row_index=run[0]["ref_row_index"],
                last_ref_row_index=run[-1]["ref_row_index"],
                sample_count=len(run),
                comparison_qualified=False,
                gps_quality_qualified=False,
                evidence={
                    "observed_gps_fix_types": fix_types,
                    "gps_coordinates_available_count": coord_avail,
                },
                thresholds={"min_usable_gps_fix_type": min_usable_fix},
                explanation=(
                    f"Insufficient GPS fix across {len(run)} sample(s) (fix_type={fix_types} < "
                    f"{min_usable_fix}); numerically valid coordinates do not establish 3D navigation usability."
                ),
            )
        )

    # C2: Invalid/no GPS fix (NO_GPS=0, NO_FIX=1, missing fix_type, or gps_position_valid=False)
    bad_fix_rows = [
        r
        for r in stream_rows
        if not r["gps_fix_valid"]
        and not (r["gps_fix_type"] is not None and 2 <= r["gps_fix_type"] < min_usable_fix)
    ]
    for run in _split_contiguous_runs(bad_fix_rows):
        fix_types = sorted(
            {r["gps_fix_type"] for r in run if r["gps_fix_type"] is not None}
        )
        events.append(
            AnomalyEvent(
                rule_id="NAV_GPS_INVALID_FIX",
                severity="warning",
                category="invalid_gps_fix",
                event_class="data_quality",
                src_system=run[0]["src_system"],
                src_component=run[0]["src_component"],
                alignment_session_id=run[0]["session_id"],
                alignment_clock=alignment_clock,
                start_clock_ns=run[0]["clock_ns"],
                end_clock_ns=run[-1]["clock_ns"],
                first_ref_row_index=run[0]["ref_row_index"],
                last_ref_row_index=run[-1]["ref_row_index"],
                sample_count=len(run),
                comparison_qualified=False,
                gps_quality_qualified=False,
                evidence={"observed_gps_fix_types": fix_types},
                thresholds={"min_usable_gps_fix_type": min_usable_fix},
                explanation=(
                    f"GPS fix invalid across {len(run)} sample(s); position residual "
                    "and divergence rules were withheld."
                ),
            )
        )

    # D1: Invalid or missing coordinates on fix-valid & matched rows
    bad_coord_rows = [
        r
        for r in stream_rows
        if r["gps_fix_valid"] and r["gpos_matched"] and not r["coordinates_valid"]
    ]
    for run in _split_contiguous_runs(bad_coord_rows):
        reasons = sorted(
            {
                r["coordinate_exclusion_reason"]
                for r in run
                if r["coordinate_exclusion_reason"] is not None
            }
        )
        events.append(
            AnomalyEvent(
                rule_id="NAV_DATA_INVALID_COORDINATES",
                severity="warning",
                category="navigation_data_inconsistency",
                event_class="data_quality",
                src_system=run[0]["src_system"],
                src_component=run[0]["src_component"],
                alignment_session_id=run[0]["session_id"],
                alignment_clock=alignment_clock,
                start_clock_ns=run[0]["clock_ns"],
                end_clock_ns=run[-1]["clock_ns"],
                first_ref_row_index=run[0]["ref_row_index"],
                last_ref_row_index=run[-1]["ref_row_index"],
                sample_count=len(run),
                comparison_qualified=False,
                gps_quality_qualified=all(r["gps_quality_qualified"] for r in run),
                evidence={"coordinate_exclusion_reasons": reasons},
                thresholds={"wgs84_lat_range_deg": [-90.0, 90.0], "wgs84_lon_range_deg": [-180.0, 180.0]},
                explanation=(
                    f"Invalid or missing WGS-84 coordinates across {len(run)} matched "
                    f"GPS/GPOS sample(s): {', '.join(reasons) if reasons else 'invalid_coordinates'}."
                ),
            )
        )

    # D2: Unmatched GLOBAL_POSITION_INT on fix-valid GPS rows
    unmatched_rows = [
        r for r in stream_rows if r["gps_fix_valid"] and not r["gpos_matched"]
    ]
    for run in _split_contiguous_runs(unmatched_rows):
        events.append(
            AnomalyEvent(
                rule_id="NAV_DATA_UNMATCHED_FUSED_POSITION",
                severity="warning",
                category="navigation_data_inconsistency",
                event_class="data_quality",
                src_system=run[0]["src_system"],
                src_component=run[0]["src_component"],
                alignment_session_id=run[0]["session_id"],
                alignment_clock=alignment_clock,
                start_clock_ns=run[0]["clock_ns"],
                end_clock_ns=run[-1]["clock_ns"],
                first_ref_row_index=run[0]["ref_row_index"],
                last_ref_row_index=run[-1]["ref_row_index"],
                sample_count=len(run),
                comparison_qualified=False,
                gps_quality_qualified=all(r["gps_quality_qualified"] for r in run),
                evidence={"gpos_matched": False},
                thresholds={},
                explanation=(
                    f"No in-tolerance GLOBAL_POSITION_INT match available for {len(run)} "
                    "valid-fix GPS sample(s) within the same source/session."
                ),
            )
        )

    # D3: Stale-within-tolerance GLOBAL_POSITION_INT match
    if cfg.stale_match_age_ms is not None:
        stale_match_rows = [
            r
            for r in stream_rows
            if r["gpos_matched"]
            and r["gpos_age_ms"] is not None
            and r["gpos_age_ms"] > cfg.stale_match_age_ms
        ]
        for run in _split_contiguous_runs(stale_match_rows):
            ages = [float(r["gpos_age_ms"]) for r in run if r["gpos_age_ms"] is not None]
            events.append(
                AnomalyEvent(
                    rule_id="NAV_DATA_STALE_FUSED_POSITION_MATCH",
                    severity="info",
                    category="navigation_data_inconsistency",
                    event_class="data_quality",
                    src_system=run[0]["src_system"],
                    src_component=run[0]["src_component"],
                    alignment_session_id=run[0]["session_id"],
                    alignment_clock=alignment_clock,
                    start_clock_ns=run[0]["clock_ns"],
                    end_clock_ns=run[-1]["clock_ns"],
                    first_ref_row_index=run[0]["ref_row_index"],
                    last_ref_row_index=run[-1]["ref_row_index"],
                    sample_count=len(run),
                    comparison_qualified=all(r["comparison_qualified"] for r in run),
                    gps_quality_qualified=all(r["gps_quality_qualified"] for r in run),
                    evidence={
                        "max_gpos_age_ms": max(ages),
                        "min_gpos_age_ms": min(ages),
                    },
                    thresholds={"stale_match_age_ms": cfg.stale_match_age_ms},
                    explanation=(
                        f"Matched GLOBAL_POSITION_INT alignment age exceeded {cfg.stale_match_age_ms} ms "
                        f"across {len(run)} sample(s) (max {max(ages):.2f} ms)."
                    ),
                )
            )

    return events


def _finalize_rate_events(
    *,
    stream_rows: list[dict[str, Any]],
    alignment_clock: str,
    up_thresh: dict[str, Any],
    cfg: AnomalyConfig,
    excluded_ref_indices: tuple[int, ...] = (),
    excluded_ref_context: Mapping[int, tuple[int | None, int | None, int | None]] | None = None,
    stream_key: tuple[int | None, int | None, int] | None = None,
) -> list[AnomalyEvent]:
    flagged = [
        r
        for r in stream_rows
        if r["comparison_qualified"]
        and r["residual_rate_status"] == "ok"
        and r["host_residual_rate_mps"] is not None
        and abs(r["host_residual_rate_mps"]) > cfg.max_abs_host_residual_rate_mps
    ]
    events: list[AnomalyEvent] = []
    for run in _split_contiguous_runs(
        flagged,
        excluded_ref_indices=excluded_ref_indices,
        excluded_ref_context=excluded_ref_context or {},
        stream_key=stream_key,
    ):
        count = len(run)
        rates = [float(r["host_residual_rate_mps"]) for r in run]
        abs_rates = [abs(x) for x in rates]
        dts = [float(r["residual_dt_s"]) for r in run if r["residual_dt_s"] is not None]
        ages = [float(r["gpos_age_ms"]) for r in run if r["gpos_age_ms"] is not None]
        gps_qual_count = sum(1 for r in run if r["gps_quality_qualified"])
        gps_unqual_count = count - gps_qual_count
        any_gps_qual = gps_qual_count > 0
        all_gps_qual = gps_qual_count == count

        if count == 1:
            rule_id = "NAV_HOST_RESIDUAL_RATE_SINGLE_SPIKE"
            severity: Severity = "warning" if all_gps_qual else "info"
            kind_desc = "Single-sample host-receive residual-rate spike"
        elif count >= cfg.min_sustained_rate_samples:
            rule_id = "NAV_HOST_RESIDUAL_RATE_SUSTAINED"
            severity = "high" if all_gps_qual else "warning"
            kind_desc = "Sustained elevated host-receive residual rate"
        else:
            rule_id = "NAV_HOST_RESIDUAL_RATE_TRANSIENT"
            severity = "warning" if all_gps_qual else "info"
            kind_desc = "Transient multi-sample host-receive residual rate"

        events.append(
            AnomalyEvent(
                rule_id=rule_id,
                severity=severity,
                category="residual_rate_anomaly",
                event_class="navigation_consistency",
                src_system=run[0]["src_system"],
                src_component=run[0]["src_component"],
                alignment_session_id=run[0]["session_id"],
                alignment_clock=alignment_clock,
                start_clock_ns=run[0]["clock_ns"],
                end_clock_ns=run[-1]["clock_ns"],
                first_ref_row_index=run[0]["ref_row_index"],
                last_ref_row_index=run[-1]["ref_row_index"],
                sample_count=count,
                comparison_qualified=True,
                gps_quality_qualified=all_gps_qual,
                evidence={
                    "max_abs_host_residual_rate_mps": max(abs_rates),
                    "signed_rates_mps": rates,
                    "min_residual_dt_s": min(dts) if dts else None,
                    "max_residual_dt_s": max(dts) if dts else None,
                    "max_gpos_age_ms": max(ages) if ages else None,
                    "gps_quality_qualified_sample_count": gps_qual_count,
                    "gps_quality_unqualified_sample_count": gps_unqual_count,
                    "any_sample_gps_quality_qualified": any_gps_qual,
                    "all_samples_gps_quality_qualified": all_gps_qual,
                },
                thresholds={
                    "max_abs_host_residual_rate_mps": cfg.max_abs_host_residual_rate_mps,
                    "min_sustained_rate_samples": cfg.min_sustained_rate_samples,
                    "min_residual_rate_dt_ns": int(up_thresh["min_residual_rate_dt_ns"]),
                    "max_residual_rate_gap_ns": int(up_thresh["max_residual_rate_gap_ns"]),
                },
                explanation=(
                    f"{kind_desc}: {count} sample(s) exceeded {cfg.max_abs_host_residual_rate_mps} m/s "
                    f"(peak |rate| {max(abs_rates):.2f} m/s over host '{alignment_clock}' intervals; "
                    "reflects host-arrival timing and backward-match lag, not onboard error dynamics)."
                ),
            )
        )
    return events


def _finalize_gps_health_and_fusion_events(
    *,
    stream_rows: list[dict[str, Any]],
    alignment_clock: str,
    up_thresh: Mapping[str, Any],
    cfg: AnomalyConfig,
) -> list[AnomalyEvent]:
    """Emit explainable events for SYS_STATUS GPS health, EKF2 GNSS fusion, and missing/stale context."""
    events: list[AnomalyEvent] = []
    max_gap_ns = int(round(cfg.max_divergence_gap_s * 1_000_000_000))
    state_tol_ns = int(up_thresh.get("alignment_state_context_tolerance_ns", 2_000_000_000))
    state_max_age_ns = up_thresh.get("state_context_max_age_ns")

    # E1: Confirmed GPS sensor health failure from SYS_STATUS
    unhealthy_rows = [r for r in stream_rows if r["gps_health_status"] == "unhealthy"]
    for run in _split_contiguous_runs(unhealthy_rows, max_gap_ns=max_gap_ns):
        count = len(run)
        is_sustained = count >= cfg.min_sustained_health_fault_samples
        ages = [r["sys_status_age_ms"] for r in run if r["sys_status_age_ms"] is not None]
        details = sorted({r["gps_health_detail"] for r in run})
        events.append(
            AnomalyEvent(
                rule_id="NAV_GPS_SENSOR_UNHEALTHY",
                severity="high" if is_sustained else "warning",
                category="gps_sensor_unhealthy",
                event_class="data_quality",
                src_system=run[0]["src_system"],
                src_component=run[0]["src_component"],
                alignment_session_id=run[0]["session_id"],
                alignment_clock=alignment_clock,
                start_clock_ns=run[0]["clock_ns"],
                end_clock_ns=run[-1]["clock_ns"],
                first_ref_row_index=run[0]["ref_row_index"],
                last_ref_row_index=run[-1]["ref_row_index"],
                sample_count=count,
                comparison_qualified=all(r["comparison_qualified"] for r in run),
                gps_quality_qualified=all(r["gps_quality_qualified"] for r in run),
                evidence={
                    "health_failure_details": details,
                    "is_sustained": is_sustained,
                    "max_sys_status_age_ms": max(ages) if ages else None,
                },
                thresholds={
                    "min_sustained_health_fault_samples": cfg.min_sustained_health_fault_samples,
                    "alignment_state_context_tolerance_ns": state_tol_ns,
                },
                explanation=(
                    f"SYS_STATUS reported GPS sensor unhealthy/disabled across {count} sample(s) "
                    f"({', '.join(details)})."
                ),
            )
        )

    # E2: Confirmed GNSS fusion rejection/unavailability from ESTIMATOR_STATUS
    fusion_bad_rows = [
        r for r in stream_rows if r["gps_fusion_status"] == "rejected_or_unavailable"
    ]
    for run in _split_contiguous_runs(fusion_bad_rows, max_gap_ns=max_gap_ns):
        count = len(run)
        is_sustained = count >= cfg.min_sustained_health_fault_samples
        ages = [
            r["estimator_status_age_ms"] for r in run if r["estimator_status_age_ms"] is not None
        ]
        details = sorted({r["gps_fusion_detail"] for r in run})
        events.append(
            AnomalyEvent(
                rule_id="NAV_GNSS_FUSION_UNAVAILABLE",
                severity="high" if is_sustained else "warning",
                category="gnss_fusion_unavailable",
                event_class="navigation_consistency",
                src_system=run[0]["src_system"],
                src_component=run[0]["src_component"],
                alignment_session_id=run[0]["session_id"],
                alignment_clock=alignment_clock,
                start_clock_ns=run[0]["clock_ns"],
                end_clock_ns=run[-1]["clock_ns"],
                first_ref_row_index=run[0]["ref_row_index"],
                last_ref_row_index=run[-1]["ref_row_index"],
                sample_count=count,
                comparison_qualified=all(r["comparison_qualified"] for r in run),
                gps_quality_qualified=all(r["gps_quality_qualified"] for r in run),
                evidence={
                    "fusion_rejection_details": details,
                    "is_sustained": is_sustained,
                    "max_estimator_status_age_ms": max(ages) if ages else None,
                },
                thresholds={
                    "min_sustained_health_fault_samples": cfg.min_sustained_health_fault_samples,
                    "alignment_state_context_tolerance_ns": state_tol_ns,
                },
                explanation=(
                    f"ESTIMATOR_STATUS indicated GNSS global aiding unavailable or rejected across "
                    f"{count} sample(s) ({', '.join(details)}); reflects coupled EKF2 state, not spoofing proof."
                ),
            )
        )

    # E3 & E4: Stale vs unknown health/fusion context on fix-usable rows (never flagged as faults)
    if cfg.emit_unknown_health_or_fusion_events:
        stale_rows = [
            r
            for r in stream_rows
            if r["gps_fix_valid"]
            and (r["gps_health_status"] == "stale" or r["gps_fusion_status"] == "stale")
        ]
        for run in _split_contiguous_runs(stale_rows, max_gap_ns=max_gap_ns):
            events.append(
                AnomalyEvent(
                    rule_id="NAV_GPS_HEALTH_OR_FUSION_STALE",
                    severity="info",
                    category="navigation_data_inconsistency",
                    event_class="data_quality",
                    src_system=run[0]["src_system"],
                    src_component=run[0]["src_component"],
                    alignment_session_id=run[0]["session_id"],
                    alignment_clock=alignment_clock,
                    start_clock_ns=run[0]["clock_ns"],
                    end_clock_ns=run[-1]["clock_ns"],
                    first_ref_row_index=run[0]["ref_row_index"],
                    last_ref_row_index=run[-1]["ref_row_index"],
                    sample_count=len(run),
                    comparison_qualified=all(r["comparison_qualified"] for r in run),
                    gps_quality_qualified=all(r["gps_quality_qualified"] for r in run),
                    evidence={
                        "health_stale_count": sum(
                            1 for r in run if r["gps_health_status"] == "stale"
                        ),
                        "fusion_stale_count": sum(
                            1 for r in run if r["gps_fusion_status"] == "stale"
                        ),
                    },
                    thresholds={
                        "alignment_state_context_tolerance_ns": state_tol_ns,
                        "state_context_max_age_ns": state_max_age_ns,
                    },
                    explanation=(
                        f"SYS_STATUS or ESTIMATOR_STATUS aged beyond tolerance across {len(run)} "
                        "usable-fix sample(s); stale telemetry was treated as unknown rather than healthy/unhealthy."
                    ),
                )
            )

        unknown_rows = [
            r
            for r in stream_rows
            if r["gps_fix_valid"]
            and not (r["gps_health_status"] == "stale" or r["gps_fusion_status"] == "stale")
            and (r["gps_health_status"] == "unknown" or r["gps_fusion_status"] == "unknown")
        ]
        for run in _split_contiguous_runs(unknown_rows, max_gap_ns=max_gap_ns):
            h_unknown = sum(1 for r in run if r["gps_health_status"] == "unknown")
            f_unknown = sum(1 for r in run if r["gps_fusion_status"] == "unknown")
            h_reasons = sorted(
                {r["gps_health_detail"] for r in run if r["gps_health_status"] == "unknown"}
            )
            f_reasons = sorted(
                {r["gps_fusion_detail"] for r in run if r["gps_fusion_status"] == "unknown"}
            )
            events.append(
                AnomalyEvent(
                    rule_id="NAV_GPS_HEALTH_OR_FUSION_UNKNOWN",
                    severity="info",
                    category="gps_health_or_fusion_unknown",
                    event_class="data_quality",
                    src_system=run[0]["src_system"],
                    src_component=run[0]["src_component"],
                    alignment_session_id=run[0]["session_id"],
                    alignment_clock=alignment_clock,
                    start_clock_ns=run[0]["clock_ns"],
                    end_clock_ns=run[-1]["clock_ns"],
                    first_ref_row_index=run[0]["ref_row_index"],
                    last_ref_row_index=run[-1]["ref_row_index"],
                    sample_count=len(run),
                    comparison_qualified=all(r["comparison_qualified"] for r in run),
                    gps_quality_qualified=all(r["gps_quality_qualified"] for r in run),
                    evidence={
                        "health_unknown_count": h_unknown,
                        "fusion_unknown_count": f_unknown,
                        "health_unknown_reasons": h_reasons,
                        "fusion_unknown_reasons": f_reasons,
                    },
                    thresholds={},
                    explanation=(
                        f"SYS_STATUS or ESTIMATOR_STATUS context unavailable across {len(run)} "
                        "usable-fix sample(s); missing health telemetry is unknown and not a confirmed sensor fault."
                    ),
                )
            )

    return events


def _collect_aggregate_diagnostic_events(
    *,
    feature_result: NavigationFeatureResult,
    cfg: AnomalyConfig,
) -> list[AnomalyEvent]:
    """Emit aggregate diagnostic events for dataset-level alignment exclusions."""
    events: list[AnomalyEvent] = []
    align_diag = feature_result.alignment_result.diagnostics
    feat_summary = feature_result.summary
    clock = feature_result.alignment_clock

    excluded_gps = int(feat_summary["excluded_invalid_gps_rows_by_alignment"])
    if excluded_gps > 0:
        events.append(
            AnomalyEvent(
                rule_id="NAV_GPS_INVALID_FIX_EXCLUDED",
                severity="warning",
                category="invalid_gps_fix",
                event_class="data_quality",
                src_system=None,
                src_component=None,
                alignment_session_id=None,
                alignment_clock=clock,
                start_clock_ns=None,
                end_clock_ns=None,
                first_ref_row_index=None,
                last_ref_row_index=None,
                sample_count=excluded_gps,
                comparison_qualified=False,
                gps_quality_qualified=False,
                evidence={"excluded_invalid_gps_rows_by_alignment": excluded_gps},
                thresholds={
                    "require_valid_gps_fix": bool(
                        feature_result.provenance["thresholds"]["require_valid_gps_fix"]
                    )
                },
                explanation=(
                    f"{excluded_gps} GPS_RAW_INT row(s) had invalid GPS fixes and were "
                    "excluded prior to position consistency analysis (aggregate alignment diagnostic)."
                ),
            )
        )

    gpos_diag = align_diag["per_target"]["GLOBAL_POSITION_INT"]
    stale_excluded = int(gpos_diag["stale_excluded_count"])
    if stale_excluded > 0:
        events.append(
            AnomalyEvent(
                rule_id="NAV_DATA_STALE_EXCLUDED_MATCHES",
                severity="warning",
                category="navigation_data_inconsistency",
                event_class="data_quality",
                src_system=None,
                src_component=None,
                alignment_session_id=None,
                alignment_clock=clock,
                start_clock_ns=None,
                end_clock_ns=None,
                first_ref_row_index=None,
                last_ref_row_index=None,
                sample_count=stale_excluded,
                comparison_qualified=False,
                gps_quality_qualified=False,
                evidence={"stale_excluded_count": stale_excluded},
                thresholds={
                    "alignment_default_tolerance_ns": int(
                        feature_result.provenance["thresholds"]["alignment_default_tolerance_ns"]
                    )
                },
                explanation=(
                    f"{stale_excluded} candidate GPS-to-GLOBAL_POSITION_INT pairing(s) exceeded "
                    "the alignment tolerance window and were excluded as stale."
                ),
            )
        )

    missing_ts = int(align_diag["excluded_missing_timestamp_rows"])
    if missing_ts > 0:
        events.append(
            AnomalyEvent(
                rule_id="NAV_DATA_MISSING_TIMESTAMPS_EXCLUDED",
                severity="warning",
                category="navigation_data_inconsistency",
                event_class="data_quality",
                src_system=None,
                src_component=None,
                alignment_session_id=None,
                alignment_clock=clock,
                start_clock_ns=None,
                end_clock_ns=None,
                first_ref_row_index=None,
                last_ref_row_index=None,
                sample_count=missing_ts,
                comparison_qualified=False,
                gps_quality_qualified=False,
                evidence={"excluded_missing_timestamp_rows": missing_ts},
                thresholds={},
                explanation=(
                    f"{missing_ts} dataset row(s) lacked valid '{clock}' timestamps and were "
                    "excluded prior to alignment (aggregate diagnostic)."
                ),
            )
        )

    invalid_domain = int(align_diag["excluded_invalid_domain_rows"])
    if invalid_domain > 0:
        events.append(
            AnomalyEvent(
                rule_id="NAV_DATA_INVALID_CLOCK_DOMAIN_EXCLUDED",
                severity="warning",
                category="navigation_data_inconsistency",
                event_class="data_quality",
                src_system=None,
                src_component=None,
                alignment_session_id=None,
                alignment_clock=clock,
                start_clock_ns=None,
                end_clock_ns=None,
                first_ref_row_index=None,
                last_ref_row_index=None,
                sample_count=invalid_domain,
                comparison_qualified=False,
                gps_quality_qualified=False,
                evidence={"excluded_invalid_domain_rows": invalid_domain},
                thresholds={},
                explanation=(
                    f"{invalid_domain} microsecond-domain message row(s) had missing or invalid "
                    "time_usec_domain tags and were excluded prior to alignment."
                ),
            )
        )

    if feature_result.is_degraded_clock and cfg.emit_legacy_clock_warning:
        events.append(
            AnomalyEvent(
                rule_id="NAV_LEGACY_UTC_CLOCK_DEGRADED",
                severity="info",
                category="navigation_data_inconsistency",
                event_class="data_quality",
                src_system=None,
                src_component=None,
                alignment_session_id=None,
                alignment_clock=clock,
                start_clock_ns=None,
                end_clock_ns=None,
                first_ref_row_index=None,
                last_ref_row_index=None,
                sample_count=int(feat_summary["aligned_gps_rows"]),
                comparison_qualified=False,
                gps_quality_qualified=False,
                evidence={"alignment_clock": clock, "is_degraded_clock": True},
                thresholds={},
                explanation=(
                    "Alignment relied on opt-in degraded wall-clock fallback 'received_at_utc' "
                    "instead of monotonic 'received_mono_ns'."
                ),
            )
        )

    return events


def detect_navigation_anomalies(
    feature_result: NavigationFeatureResult,
    config: AnomalyConfig | None = None,
) -> AnomalyDetectionResult:
    """Detect rule-based navigation consistency and data-quality events from M3.3.3 features."""
    if not isinstance(feature_result, NavigationFeatureResult):
        raise TypeError(
            f"Expected NavigationFeatureResult, got {type(feature_result).__name__}"
        )

    cfg = config if config is not None else AnomalyConfig()
    up_thresh = feature_result.provenance["thresholds"]
    if cfg.horizontal_residual_threshold_m is not None:
        pos_threshold_m = float(cfg.horizontal_residual_threshold_m)
        pos_thresh_source = "anomaly_config_override"
    else:
        pos_threshold_m = float(up_thresh["residual_consistency_threshold_m"])
        pos_thresh_source = "inherited_from_navigation_features"

    ff = feature_result.features_frame
    rate_col = (
        "host_residual_rate_mps"
        if "host_residual_rate_mps" in ff.columns
        else "residual_rate_mps"
    )

    streams: dict[tuple[int | None, int | None, int], list[dict[str, Any]]] = {}
    comparison_qualified_count = 0
    gps_quality_qualified_count = 0
    fully_qualified_count = 0

    for pos in range(len(ff)):
        sys_id = _opt_int(ff["src_system"].iloc[pos])
        comp_id = _opt_int(ff["src_component"].iloc[pos])
        sess_id = int(ff["alignment_session_id"].iloc[pos])
        stream_key = (sys_id, comp_id, sess_id)

        gps_fix_col = "gps_fix_usable" if "gps_fix_usable" in ff.columns else "gps_fix_valid"
        gps_fix_valid = _opt_bool(ff[gps_fix_col].iloc[pos])
        gpos_matched = _opt_bool(ff["gpos_matched"].iloc[pos])
        coords_valid = _opt_bool(ff["coordinates_valid"].iloc[pos])
        gps_coords_avail = (
            _opt_bool(ff["gps_coordinates_available"].iloc[pos])
            if "gps_coordinates_available" in ff.columns
            else coords_valid
        )
        comparison_qualified = gps_fix_valid and gpos_matched and coords_valid
        gps_quality_qualified = _opt_bool(ff["gps_quality_qualified"].iloc[pos])

        if comparison_qualified:
            comparison_qualified_count += 1
        if gps_quality_qualified:
            gps_quality_qualified_count += 1
        if comparison_qualified and gps_quality_qualified:
            fully_qualified_count += 1

        bucket = streams.setdefault(stream_key, [])
        bucket.append(
            {
                "stream_seq": len(bucket),
                "src_system": sys_id,
                "src_component": comp_id,
                "session_id": sess_id,
                "clock_ns": int(ff["alignment_clock_ns"].iloc[pos]),
                "ref_row_index": _opt_int(ff["ref_row_index"].iloc[pos]),
                "gps_fix_valid": gps_fix_valid,
                "gps_fix_type": _opt_int(ff["gps_fix_type"].iloc[pos]),
                "gps_coordinates_available": gps_coords_avail,
                "gps_health_status": (
                    str(ff["gps_health_status"].iloc[pos])
                    if "gps_health_status" in ff.columns
                    and not pd.isna(ff["gps_health_status"].iloc[pos])
                    else "unknown"
                ),
                "gps_health_detail": (
                    str(ff["gps_health_detail"].iloc[pos])
                    if "gps_health_detail" in ff.columns
                    and not pd.isna(ff["gps_health_detail"].iloc[pos])
                    else "unavailable"
                ),
                "sys_status_age_ms": (
                    _opt_float(ff["sys_status_age_ms"].iloc[pos])
                    if "sys_status_age_ms" in ff.columns
                    else None
                ),
                "gps_fusion_status": (
                    str(ff["gps_fusion_status"].iloc[pos])
                    if "gps_fusion_status" in ff.columns
                    and not pd.isna(ff["gps_fusion_status"].iloc[pos])
                    else "unknown"
                ),
                "gps_fusion_detail": (
                    str(ff["gps_fusion_detail"].iloc[pos])
                    if "gps_fusion_detail" in ff.columns
                    and not pd.isna(ff["gps_fusion_detail"].iloc[pos])
                    else "unavailable"
                ),
                "estimator_status_age_ms": (
                    _opt_float(ff["estimator_status_age_ms"].iloc[pos])
                    if "estimator_status_age_ms" in ff.columns
                    else None
                ),
                "gpos_matched": gpos_matched,
                "gpos_age_ms": _opt_float(ff["gpos_age_ms"].iloc[pos]),
                "coordinates_valid": coords_valid,
                "coordinate_exclusion_reason": (
                    None
                    if pd.isna(ff["coordinate_exclusion_reason"].iloc[pos])
                    else str(ff["coordinate_exclusion_reason"].iloc[pos])
                ),
                "satellites_visible": _opt_int(ff["satellites_visible"].iloc[pos]),
                "gps_hdop": _opt_float(ff["gps_hdop"].iloc[pos]),
                "gps_h_acc_m": _opt_float(ff["gps_h_acc_m"].iloc[pos]),
                "horizontal_residual_m": _opt_float(ff["horizontal_residual_m"].iloc[pos]),
                "residual_dt_s": _opt_float(ff["residual_dt_s"].iloc[pos]),
                "host_residual_rate_mps": _opt_float(ff[rate_col].iloc[pos]),
                "residual_rate_status": str(ff["residual_rate_status"].iloc[pos]),
                "gps_quality_status": str(ff["gps_quality_status"].iloc[pos]),
                "gps_quality_qualified": gps_quality_qualified,
                "comparison_qualified": comparison_qualified,
            }
        )

    align_diag = feature_result.alignment_result.diagnostics
    raw_excluded_refs = align_diag.get("excluded_reference_row_indices", ())
    excluded_ref_indices = tuple(sorted(int(i) for i in raw_excluded_refs))
    raw_excluded_ctx = align_diag.get("excluded_reference_row_context", {})
    excluded_ref_context: dict[int, tuple[int | None, int | None, int | None]] = {
        int(k): tuple(v) for k, v in raw_excluded_ctx.items()  # type: ignore[misc]
    }

    raw_events: list[AnomalyEvent] = []
    for stream_key in sorted(
        streams.keys(),
        key=lambda k: (
            k[2],
            -1 if k[0] is None else k[0],
            -1 if k[1] is None else k[1],
        ),
    ):
        s_rows = streams[stream_key]
        raw_events.extend(
            _finalize_divergence_events(
                stream_rows=s_rows,
                alignment_clock=feature_result.alignment_clock,
                pos_threshold_m=pos_threshold_m,
                cfg=cfg,
                excluded_ref_indices=excluded_ref_indices,
                excluded_ref_context=excluded_ref_context,
                stream_key=stream_key,
            )
        )
        raw_events.extend(
            _finalize_quality_events(
                stream_rows=s_rows,
                alignment_clock=feature_result.alignment_clock,
                up_thresh=up_thresh,
                cfg=cfg,
            )
        )
        raw_events.extend(
            _finalize_invalid_fix_and_data_events(
                stream_rows=s_rows,
                alignment_clock=feature_result.alignment_clock,
                up_thresh=up_thresh,
                cfg=cfg,
            )
        )
        raw_events.extend(
            _finalize_gps_health_and_fusion_events(
                stream_rows=s_rows,
                alignment_clock=feature_result.alignment_clock,
                up_thresh=up_thresh,
                cfg=cfg,
            )
        )
        raw_events.extend(
            _finalize_rate_events(
                stream_rows=s_rows,
                alignment_clock=feature_result.alignment_clock,
                up_thresh=up_thresh,
                cfg=cfg,
                excluded_ref_indices=excluded_ref_indices,
                excluded_ref_context=excluded_ref_context,
                stream_key=stream_key,
            )
        )

    raw_events.extend(
        _collect_aggregate_diagnostic_events(feature_result=feature_result, cfg=cfg)
    )

    sorted_events = tuple(
        sorted(
            raw_events,
            key=lambda e: (
                -1 if e.alignment_session_id is None else e.alignment_session_id,
                -1 if e.src_system is None else e.src_system,
                -1 if e.src_component is None else e.src_component,
                -1 if e.start_clock_ns is None else e.start_clock_ns,
                -1 if e.first_ref_row_index is None else e.first_ref_row_index,
                _SEVERITY_ORDER[e.severity],
                e.rule_id,
            ),
        )
    )
    events_frame = _build_events_frame(sorted_events)

    by_rule: dict[str, int] = {}
    by_category: dict[str, int] = {}
    by_class: dict[str, int] = {}
    by_severity: dict[str, int] = {}
    for ev in sorted_events:
        by_rule[ev.rule_id] = by_rule.get(ev.rule_id, 0) + 1
        by_category[ev.category] = by_category.get(ev.category, 0) + 1
        by_class[ev.event_class] = by_class.get(ev.event_class, 0) + 1
        by_severity[ev.severity] = by_severity.get(ev.severity, 0) + 1

    limitations: list[str] = list(feature_result.limitations)
    limitations.append(
        "M3.4.1 anomaly thresholds are configurable initial engineering defaults for navigation consistency and data-quality triage, not validated operational detection limits."
    )
    limitations.append(
        "M3.4.1 rule outputs do not establish or detect real-world RF GPS spoofing."
    )

    summary: dict[str, Any] = {
        "aligned_gps_rows_evaluated": len(ff),
        "comparison_qualified_rows": comparison_qualified_count,
        "gps_quality_qualified_rows": gps_quality_qualified_count,
        "fully_qualified_comparison_rows": fully_qualified_count,
        "total_events": len(sorted_events),
        "navigation_consistency_event_count": by_class.get("navigation_consistency", 0),
        "data_quality_event_count": by_class.get("data_quality", 0),
        "warning_event_count": by_severity.get("warning", 0),
        "counts_by_rule_id": dict(sorted(by_rule.items())),
        "counts_by_category": dict(sorted(by_category.items())),
        "counts_by_event_class": dict(sorted(by_class.items())),
        "counts_by_severity": dict(sorted(by_severity.items())),
    }

    provenance: dict[str, Any] = {
        "schema_version": feature_result.schema_version,
        "alignment_clock": feature_result.alignment_clock,
        "is_degraded_clock": feature_result.is_degraded_clock,
        "threshold_status": "initial_engineering_defaults_not_field_validated",
        "effective_thresholds": {
            "horizontal_residual_threshold_m": {
                "value": pos_threshold_m,
                "source": pos_thresh_source,
            },
            "min_sustained_divergence_samples": {
                "value": cfg.min_sustained_divergence_samples,
                "source": "anomaly_config",
            },
            "min_sustained_divergence_duration_s": {
                "value": cfg.min_sustained_divergence_duration_s,
                "source": "anomaly_config",
            },
            "max_divergence_gap_s": {
                "value": cfg.max_divergence_gap_s,
                "source": "anomaly_config",
                "boundary": "inclusive_le",
            },
            "max_abs_host_residual_rate_mps": {
                "value": cfg.max_abs_host_residual_rate_mps,
                "source": "anomaly_config",
            },
            "min_sustained_rate_samples": {
                "value": cfg.min_sustained_rate_samples,
                "source": "anomaly_config",
            },
            "stale_match_age_ms": {
                "value": cfg.stale_match_age_ms,
                "source": "anomaly_config",
            },
            "min_satellites": {
                "value": int(up_thresh["min_satellites"]),
                "source": "inherited_from_navigation_features",
            },
            "max_hdop": {
                "value": float(up_thresh["max_hdop"]),
                "source": "inherited_from_navigation_features",
            },
            "max_h_acc_m": {
                "value": float(up_thresh["max_h_acc_m"]),
                "source": "inherited_from_navigation_features",
            },
            "min_residual_rate_dt_ns": {
                "value": int(up_thresh["min_residual_rate_dt_ns"]),
                "source": "inherited_from_navigation_features",
            },
            "max_residual_rate_gap_ns": {
                "value": int(up_thresh["max_residual_rate_gap_ns"]),
                "source": "inherited_from_navigation_features",
            },
        },
        "upstream_feature_provenance": copy.deepcopy(feature_result.provenance),
    }

    return AnomalyDetectionResult(
        events=sorted_events,
        events_frame=events_frame,
        schema_version=feature_result.schema_version,
        alignment_clock=feature_result.alignment_clock,
        is_degraded_clock=feature_result.is_degraded_clock,
        summary=summary,
        provenance=provenance,
        limitations=tuple(limitations),
    )


def analyze_navigation_anomalies(
    dataset: TelemetryDataset,
    *,
    feature_config: NavigationFeatureConfig | None = None,
    anomaly_config: AnomalyConfig | None = None,
) -> AnomalyDetectionResult:
    """Run M3.3.3 feature extraction followed by M3.4.1 rule-based anomaly detection."""
    if not isinstance(dataset, TelemetryDataset):
        raise TypeError(f"Expected TelemetryDataset, got {type(dataset).__name__}")
    features = extract_gps_consistency_features(dataset, config=feature_config)
    return detect_navigation_anomalies(features, config=anomaly_config)
