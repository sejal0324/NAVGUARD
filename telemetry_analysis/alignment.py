"""Multi-rate telemetry alignment respecting M3.3.1 clock-domain invariants."""

from __future__ import annotations

import statistics
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Mapping

import numpy as np
import pandas as pd

from telemetry_analysis.applicability import (
    get_message_applicability,
    get_schema_applicability,
)
from telemetry_analysis.loader import TelemetryDataset

AlignmentClock = Literal["received_mono_ns", "received_at_utc"]

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=timezone.utc)
_STATE_CONTEXT_MESSAGES = frozenset({"HEARTBEAT", "SYS_STATUS", "ESTIMATOR_STATUS"})
_USEC_MESSAGE_TYPES = frozenset({"GPS_RAW_INT", "HIGHRES_IMU", "ESTIMATOR_STATUS"})
_BOOT_MS_MESSAGE_TYPES = frozenset(
    {"ATTITUDE", "GLOBAL_POSITION_INT", "LOCAL_POSITION_NED"}
)
_VALID_TIME_USEC_DOMAINS = frozenset({"boot_us", "unix_epoch_us"})


class AlignmentError(ValueError):
    """Raised when telemetry alignment violates clock-domain or config invariants."""


@dataclass(frozen=True)
class AlignmentConfig:
    """Configuration for read-only cross-message telemetry alignment.

    Tolerance bounds (`default_tolerance_ns`, `state_context_tolerance_ns`, and
    `per_message_tolerances_ns`) are inclusive: target samples with
    ``0 <= age_ns <= tolerance_ns`` match, while ``age_ns > tolerance_ns`` are
    excluded as stale. `session_gap_threshold_ns` is a strict upper bound: gaps
    with ``delta == session_gap_threshold_ns`` remain in the current session,
    whereas ``delta > session_gap_threshold_ns`` or clock inversions
    (``delta < 0``) start a new session.
    """

    allow_legacy_utc_fallback: bool = False
    default_tolerance_ns: int = 250_000_000  # 250 ms for dynamic nav signals
    state_context_tolerance_ns: int = 2_000_000_000  # 2.0 s for 1 Hz state streams
    session_gap_threshold_ns: int = 5_000_000_000  # 5.0 s gap marks a session break
    require_valid_gps_fix: bool = True
    per_message_tolerances_ns: Mapping[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.default_tolerance_ns < 0:
            raise AlignmentError("default_tolerance_ns must be >= 0.")
        if self.state_context_tolerance_ns < 0:
            raise AlignmentError("state_context_tolerance_ns must be >= 0.")
        if self.session_gap_threshold_ns <= 0:
            raise AlignmentError("session_gap_threshold_ns must be > 0.")
        for msg_type, tol in self.per_message_tolerances_ns.items():
            if tol < 0:
                raise AlignmentError(
                    f"Tolerance for '{msg_type}' must be >= 0, got {tol}."
                )


@dataclass(frozen=True)
class AlignmentResult:
    """Aligned read-only DataFrame and alignment provenance metadata."""

    aligned_frame: pd.DataFrame
    schema_version: str
    alignment_clock: AlignmentClock
    is_degraded_clock: bool
    source_groups: tuple[tuple[int | None, int | None], ...]
    session_count: int
    diagnostics: dict[str, Any]
    limitations: tuple[str, ...]


def validate_clock_compatibility(clock_a: str, clock_b: str) -> None:
    """Reject incompatible clock-domain or timestamp-source comparisons."""
    valid_host = {"received_mono_ns", "received_at_utc"}
    valid_usec_domains = {"boot_us", "unix_epoch_us"}
    valid_onboard = {"time_usec", "time_boot_ms"} | valid_usec_domains

    if clock_a == clock_b:
        if clock_a == "time_usec":
            raise AlignmentError(
                "Raw 'time_usec' cannot be compared directly without grouping by time_usec_domain."
            )
        return

    if (clock_a in valid_host and clock_b in valid_onboard) or (
        clock_b in valid_host and clock_a in valid_onboard
    ):
        raise AlignmentError(
            f"Cannot mix host clock '{clock_a}' with onboard clock '{clock_b}' without TIMESYNC calibration."
        )

    if {clock_a, clock_b} == {"time_usec", "time_boot_ms"} or (
        ("time_boot_ms" in {clock_a, clock_b})
        and bool(valid_usec_domains & {clock_a, clock_b})
    ):
        raise AlignmentError(
            f"Cannot silently mix '{clock_a}' and '{clock_b}' across onboard clock representations."
        )

    if {clock_a, clock_b} == valid_usec_domains:
        raise AlignmentError(
            "Cannot compare 'boot_us' and 'unix_epoch_us' timestamps directly."
        )

    raise AlignmentError(f"Unsupported or incompatible clock combination: '{clock_a}' vs '{clock_b}'.")


def resolve_target_tolerance_ns(
    message_type: str, config: AlignmentConfig
) -> int:
    """Return configured tolerance in nanoseconds for a target message type."""
    if message_type in config.per_message_tolerances_ns:
        return int(config.per_message_tolerances_ns[message_type])
    if message_type in _STATE_CONTEXT_MESSAGES:
        return int(config.state_context_tolerance_ns)
    return int(config.default_tolerance_ns)


def select_alignment_clock(
    dataset: TelemetryDataset,
    config: AlignmentConfig,
) -> tuple[AlignmentClock, bool]:
    """Select primary host alignment clock; reject legacy UTC fallback unless explicitly enabled."""
    if not isinstance(dataset, TelemetryDataset):
        raise TypeError(f"Expected TelemetryDataset, got {type(dataset).__name__}")

    df = dataset.dataframe
    has_mono = "received_mono_ns" in df.columns

    if has_mono:
        valid_mono = df["received_mono_ns"].dropna()
        has_valid_mono = bool((valid_mono >= 0).any())
        if len(df) == 0 or has_valid_mono:
            return ("received_mono_ns", False)
        if not config.allow_legacy_utc_fallback:
            raise AlignmentError(
                "Primary alignment clock 'received_mono_ns' has no valid timestamps "
                "(all missing or negative) and allow_legacy_utc_fallback is False."
            )
        return ("received_at_utc", True)

    if not config.allow_legacy_utc_fallback:
        raise AlignmentError(
            f"Schema '{dataset.schema_version}' lacks 'received_mono_ns'; "
            "set allow_legacy_utc_fallback=True to allow degraded 'received_at_utc' alignment."
        )
    return ("received_at_utc", True)


def _parse_utc_ns(raw_value: Any) -> int | None:
    if pd.isna(raw_value):
        return None
    text = str(raw_value).strip()
    if text == "":
        return None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    delta = dt.astimezone(timezone.utc) - _EPOCH_UTC
    usec = (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds
    return usec * 1_000


def _extract_host_clock_ns(df: pd.DataFrame, clock: AlignmentClock) -> list[int | None]:
    if clock == "received_mono_ns":
        if "received_mono_ns" not in df.columns:
            raise AlignmentError("Column 'received_mono_ns' is absent from DataFrame.")
        out: list[int | None] = []
        for val in df["received_mono_ns"]:
            if pd.isna(val):
                out.append(None)
            else:
                iv = int(val)
                out.append(iv if iv >= 0 else None)
        return out

    if clock == "received_at_utc":
        if "received_at_utc" not in df.columns:
            raise AlignmentError("Column 'received_at_utc' is absent from DataFrame.")
        return [_parse_utc_ns(val) for val in df["received_at_utc"]]

    raise AlignmentError(f"Unsupported alignment clock: '{clock}'")


def _segment_sessions_with_stats(
    timestamps_ns: list[int | None], gap_threshold_ns: int
) -> tuple[list[Any], int, int]:
    session_ids: list[Any] = []
    current_session = -1
    prev_ts: int | None = None
    inversions = 0
    gap_splits = 0

    for ts in timestamps_ns:
        if ts is None:
            session_ids.append(pd.NA)
            continue
        if prev_ts is None:
            current_session = 0
        else:
            delta = ts - prev_ts
            if delta < 0:
                current_session += 1
                inversions += 1
            elif delta > gap_threshold_ns:
                current_session += 1
                gap_splits += 1
        session_ids.append(current_session)
        prev_ts = ts

    return session_ids, inversions, gap_splits


def segment_host_sessions(
    df: pd.DataFrame,
    clock: AlignmentClock,
    gap_threshold_ns: int,
) -> pd.Series:
    """Return nullable Int64 session_id Series splitting on ``delta < 0`` or ``delta > gap_threshold_ns``."""
    if gap_threshold_ns <= 0:
        raise AlignmentError("gap_threshold_ns must be > 0.")
    timestamps_ns = _extract_host_clock_ns(df, clock)
    session_ids, _, _ = _segment_sessions_with_stats(timestamps_ns, gap_threshold_ns)
    return pd.Series(session_ids, index=df.index, dtype="Int64", name="session_id")


def _row_source_group(
    df: pd.DataFrame, pos: int, has_source: bool
) -> tuple[int | None, int | None]:
    if not has_source:
        return (None, None)
    raw_sys = df["src_system"].iloc[pos]
    raw_comp = df["src_component"].iloc[pos]
    sys_id = None if pd.isna(raw_sys) else int(raw_sys)
    comp_id = None if pd.isna(raw_comp) else int(raw_comp)
    return (sys_id, comp_id)


def get_first_target_host_ns_by_stream(
    dataset: TelemetryDataset,
    target_message_type: str,
    alignment_clock: AlignmentClock,
    gap_threshold_ns: int,
) -> dict[tuple[int | None, int | None, int], int]:
    """Return earliest valid target host timestamp per ``(src_system, src_component, session_id)``."""
    df = dataset.dataframe
    if "message_type" not in df.columns or len(df) == 0:
        return {}
    has_source = "src_system" in df.columns and "src_component" in df.columns
    host_ns_list = _extract_host_clock_ns(df, alignment_clock)
    session_list, _, _ = _segment_sessions_with_stats(host_ns_list, gap_threshold_ns)

    first_ts: dict[tuple[int | None, int | None, int], int] = {}
    for pos in range(len(df)):
        raw_msg = df["message_type"].iloc[pos]
        if pd.isna(raw_msg) or str(raw_msg) != target_message_type:
            continue
        sess = session_list[pos]
        ts = host_ns_list[pos]
        if pd.isna(sess) or ts is None:
            continue
        if (
            target_message_type in _USEC_MESSAGE_TYPES
            and not _has_valid_time_usec_domain(df, pos)
        ):
            continue
        src = _row_source_group(df, pos, has_source)
        key = (src[0], src[1], int(sess))
        if key not in first_ts or ts < first_ts[key]:
            first_ts[key] = ts
    return first_ts


def _is_valid_gps_row(df: pd.DataFrame, pos: int) -> bool:
    """Alignment-level gate: retain raw 2D+ fixes (>=2) so downstream can classify fix_type==2 explicitly."""
    if "gps_position_valid" in df.columns:
        val = df["gps_position_valid"].iloc[pos]
        return False if pd.isna(val) else bool(val)
    fix = df["gps_fix_type"].iloc[pos]
    return False if pd.isna(fix) else int(fix) >= 2


def _has_valid_time_usec_domain(df: pd.DataFrame, pos: int) -> bool:
    if "time_usec_domain" not in df.columns:
        return True
    raw_usec = df["time_usec"].iloc[pos]
    if pd.isna(raw_usec):
        return True
    dom = df["time_usec_domain"].iloc[pos]
    if pd.isna(dom):
        return False
    return str(dom) in _VALID_TIME_USEC_DOMAINS


def _collect_onboard_stream_diagnostics(
    df: pd.DataFrame, schema_version: str
) -> list[dict[str, Any]]:
    has_source = "src_system" in df.columns and "src_component" in df.columns
    has_domain = "time_usec_domain" in df.columns
    streams: dict[tuple[Any, ...], list[int]] = {}

    for pos in range(len(df)):
        raw_msg = df["message_type"].iloc[pos]
        if pd.isna(raw_msg):
            continue
        msg_type = str(raw_msg)
        src = _row_source_group(df, pos, has_source)

        if msg_type in _USEC_MESSAGE_TYPES and "time_usec" in df.columns:
            raw_t = df["time_usec"].iloc[pos]
            if pd.isna(raw_t):
                continue
            if has_domain:
                raw_dom = df["time_usec_domain"].iloc[pos]
                dom = "invalid_or_missing" if pd.isna(raw_dom) else str(raw_dom)
                if dom not in _VALID_TIME_USEC_DOMAINS:
                    dom = "invalid_or_missing"
            else:
                dom = "ambiguous_untagged"
            streams.setdefault((src[0], src[1], msg_type, "time_usec", dom), []).append(
                int(raw_t)
            )
        elif msg_type in _BOOT_MS_MESSAGE_TYPES and "time_boot_ms" in df.columns:
            raw_t = df["time_boot_ms"].iloc[pos]
            if pd.isna(raw_t):
                continue
            streams.setdefault(
                (src[0], src[1], msg_type, "time_boot_ms", "onboard_boot_ms"), []
            ).append(int(raw_t))

    summary: list[dict[str, Any]] = []
    for key in sorted(streams.keys(), key=lambda k: tuple("" if v is None else str(v) for v in k)):
        sys_id, comp_id, msg_type, clock_col, domain = key
        vals = streams[key]
        out_of_order = sum(1 for i in range(1, len(vals)) if vals[i] < vals[i - 1])
        summary.append(
            {
                "src_system": sys_id,
                "src_component": comp_id,
                "message_type": msg_type,
                "onboard_clock": clock_col,
                "clock_domain": domain,
                "count": len(vals),
                "out_of_order_count": out_of_order,
            }
        )
    return summary


def _empty_series_like(source_col: pd.Series, length: int) -> pd.Series:
    dtype = source_col.dtype
    if pd.api.types.is_bool_dtype(dtype) or str(dtype) == "boolean":
        return pd.Series([pd.NA] * length, dtype="boolean")
    if pd.api.types.is_integer_dtype(dtype):
        return pd.Series([pd.NA] * length, dtype=str(dtype))
    if pd.api.types.is_float_dtype(dtype):
        return pd.Series([np.nan] * length, dtype="float64")
    return pd.Series([pd.NA] * length, dtype=dtype)


def _extract_matched_series(
    df: pd.DataFrame, col: str, matched_positions: list[int | None]
) -> pd.Series:
    source_col = df[col]
    n = len(matched_positions)
    if not any(p is not None for p in matched_positions):
        return _empty_series_like(source_col, n)

    dtype = source_col.dtype
    if pd.api.types.is_float_dtype(dtype):
        vals = [
            np.nan if p is None else source_col.iloc[p] for p in matched_positions
        ]
        return pd.Series(vals, dtype="float64")
    if str(dtype) == "boolean":
        vals = [
            pd.NA if p is None else source_col.iloc[p] for p in matched_positions
        ]
        return pd.Series(vals, dtype="boolean")
    if pd.api.types.is_integer_dtype(dtype):
        vals = [
            pd.NA if p is None else source_col.iloc[p] for p in matched_positions
        ]
        return pd.Series(vals, dtype=str(dtype))

    vals = [pd.NA if p is None else source_col.iloc[p] for p in matched_positions]
    return pd.Series(vals, dtype=dtype)


def align_reference_stream(
    dataset: TelemetryDataset,
    reference_message_type: str,
    target_message_types: tuple[str, ...],
    config: AlignmentConfig | None = None,
) -> AlignmentResult:
    """Align target streams onto a reference stream using backward host as-of matching.

    Enforces inclusive tolerance bounds (``0 <= age_ns <= tolerance_ns``) and
    isolates matches within matching ``(src_system, src_component)`` groups and
    host sessions (splitting strictly when ``delta > session_gap_threshold_ns``
    or ``delta < 0``). Row identity fields (``ref_row_index``,
    ``<target>__row_index``, and ``excluded_reference_row_indices``) always use
    zero-based DataFrame positional ordinals (``0..len(df)-1``) so custom,
    duplicate, non-contiguous, or string index labels never affect continuity.
    """
    cfg = config if config is not None else AlignmentConfig()
    if not isinstance(dataset, TelemetryDataset):
        raise TypeError(f"Expected TelemetryDataset, got {type(dataset).__name__}")

    schema_version = dataset.schema_version
    applicability = get_schema_applicability(schema_version)

    if reference_message_type not in applicability:
        raise AlignmentError(
            f"Unsupported reference message type '{reference_message_type}' "
            f"for schema '{schema_version}'."
        )
    if len(set(target_message_types)) != len(target_message_types):
        raise AlignmentError("Duplicate entries in target_message_types are not allowed.")
    for target in target_message_types:
        if target not in applicability:
            raise AlignmentError(
                f"Unsupported target message type '{target}' for schema '{schema_version}'."
            )
        if target == reference_message_type:
            raise AlignmentError(
                f"Target message type '{target}' cannot equal reference_message_type."
            )

    clock, is_degraded_clock = select_alignment_clock(dataset, cfg)
    df = dataset.dataframe
    has_source = "src_system" in df.columns and "src_component" in df.columns

    host_ns_list = _extract_host_clock_ns(df, clock)
    session_list, inversions, gap_splits = _segment_sessions_with_stats(
        host_ns_list, cfg.session_gap_threshold_ns
    )

    excluded_missing_timestamp_rows = sum(1 for s in session_list if pd.isna(s))
    valid_host_ts = [ts for ts in host_ns_list if ts is not None]
    duplicate_host_timestamp_count = len(valid_host_ts) - len(set(valid_host_ts))
    valid_sessions = {int(s) for s in session_list if not pd.isna(s)}

    ref_positions: list[int] = []
    excluded_ref_indices: list[int] = []
    excluded_ref_context: dict[int, tuple[int | None, int | None, int | None]] = {}
    excluded_invalid_gps_rows = 0
    excluded_invalid_domain_rows = 0

    target_buckets: dict[str, dict[tuple[tuple[int | None, int | None], int], tuple[list[int], list[int]]]] = {
        t: {} for t in target_message_types
    }
    target_candidate_counts: dict[str, int] = {t: 0 for t in target_message_types}
    target_set = set(target_message_types)
    source_groups_set: set[tuple[int | None, int | None]] = set()

    for pos in range(len(df)):
        raw_msg = df["message_type"].iloc[pos]
        if pd.isna(raw_msg):
            continue
        msg_type = str(raw_msg)
        if msg_type != reference_message_type and msg_type not in target_set:
            continue

        sess = session_list[pos]
        ts = host_ns_list[pos]
        if pd.isna(sess) or ts is None:
            if msg_type == reference_message_type:
                excluded_ref_indices.append(pos)
                ex_src = _row_source_group(df, pos, has_source)
                excluded_ref_context[pos] = (ex_src[0], ex_src[1], None)
            continue

        if msg_type == "GPS_RAW_INT":
            if cfg.require_valid_gps_fix and not _is_valid_gps_row(df, pos):
                excluded_invalid_gps_rows += 1
                if msg_type == reference_message_type:
                    excluded_ref_indices.append(pos)
                    ex_src = _row_source_group(df, pos, has_source)
                    excluded_ref_context[pos] = (ex_src[0], ex_src[1], int(sess))
                continue

        if msg_type in _USEC_MESSAGE_TYPES and not _has_valid_time_usec_domain(df, pos):
            excluded_invalid_domain_rows += 1
            if msg_type == reference_message_type:
                excluded_ref_indices.append(pos)
                ex_src = _row_source_group(df, pos, has_source)
                excluded_ref_context[pos] = (ex_src[0], ex_src[1], int(sess))
            continue

        src_group = _row_source_group(df, pos, has_source)
        source_groups_set.add(src_group)
        sess_int = int(sess)

        if msg_type == reference_message_type:
            ref_positions.append(pos)
        else:
            target_candidate_counts[msg_type] += 1
            t_list, p_list = target_buckets[msg_type].setdefault(
                (src_group, sess_int), ([], [])
            )
            t_list.append(ts)
            p_list.append(pos)

    ref_total_rows = int((df["message_type"] == reference_message_type).sum())

    ref_app = get_message_applicability(schema_version, reference_message_type)
    assert ref_app is not None
    ref_fields = tuple(
        c
        for c in ref_app.applicable_fields
        if c not in {"received_at_utc", "received_mono_ns", "message_type", "src_system", "src_component"}
    )

    out_columns: dict[str, pd.Series] = {
        "alignment_session_id": pd.Series(
            [int(session_list[p]) for p in ref_positions], dtype="Int64"
        ),
        "alignment_clock_ns": pd.Series(
            [int(host_ns_list[p]) for p in ref_positions], dtype="UInt64"  # type: ignore[arg-type]
        ),
        "ref_row_index": pd.Series(ref_positions, dtype="Int64"),
        "ref_src_system": pd.Series(
            [
                pd.NA if _row_source_group(df, p, has_source)[0] is None else _row_source_group(df, p, has_source)[0]
                for p in ref_positions
            ],
            dtype="UInt8",
        ),
        "ref_src_component": pd.Series(
            [
                pd.NA if _row_source_group(df, p, has_source)[1] is None else _row_source_group(df, p, has_source)[1]
                for p in ref_positions
            ],
            dtype="UInt8",
        ),
    }

    for col in ref_fields:
        out_columns[f"ref_{col}"] = _extract_matched_series(df, col, ref_positions)

    tolerances_ns: dict[str, int] = {}
    per_target_diag: dict[str, dict[str, Any]] = {}

    for target in target_message_types:
        tol_ns = resolve_target_tolerance_ns(target, cfg)
        tolerances_ns[target] = tol_ns
        prefix = target.lower()

        matched_flags: list[bool] = []
        matched_positions: list[int | None] = []
        matched_ages_ns: list[Any] = []
        matched_ages_ms: list[float] = []
        valid_ages: list[int] = []
        stale_excluded = 0

        for ref_pos in ref_positions:
            ref_ts = host_ns_list[ref_pos]
            assert ref_ts is not None
            key = (
                _row_source_group(df, ref_pos, has_source),
                int(session_list[ref_pos]),
            )
            bucket = target_buckets[target].get(key)
            if bucket is None:
                matched_flags.append(False)
                matched_positions.append(None)
                matched_ages_ns.append(pd.NA)
                matched_ages_ms.append(np.nan)
                continue

            t_list, p_list = bucket
            idx = bisect_right(t_list, ref_ts) - 1
            if idx < 0:
                matched_flags.append(False)
                matched_positions.append(None)
                matched_ages_ns.append(pd.NA)
                matched_ages_ms.append(np.nan)
                continue

            age_ns = ref_ts - t_list[idx]
            if age_ns > tol_ns:
                stale_excluded += 1
                matched_flags.append(False)
                matched_positions.append(None)
                matched_ages_ns.append(pd.NA)
                matched_ages_ms.append(np.nan)
                continue

            matched_flags.append(True)
            matched_positions.append(p_list[idx])
            matched_ages_ns.append(age_ns)
            matched_ages_ms.append(age_ns / 1_000_000.0)
            valid_ages.append(age_ns)

        out_columns[f"{prefix}__matched"] = pd.Series(matched_flags, dtype="boolean")
        out_columns[f"{prefix}__row_index"] = pd.Series(
            [pd.NA if p is None else p for p in matched_positions],
            dtype="Int64",
        )
        out_columns[f"{prefix}__age_ns"] = pd.Series(matched_ages_ns, dtype="UInt64")
        out_columns[f"{prefix}__age_ms"] = pd.Series(matched_ages_ms, dtype="float64")

        t_app = get_message_applicability(schema_version, target)
        assert t_app is not None
        t_fields = tuple(
            c
            for c in t_app.applicable_fields
            if c not in {"received_at_utc", "received_mono_ns", "message_type", "src_system", "src_component"}
        )
        for col in t_fields:
            out_columns[f"{prefix}__{col}"] = _extract_matched_series(
                df, col, matched_positions
            )

        n_ref_aligned = len(ref_positions)
        n_matched = len(valid_ages)
        target_dup_ts = sum(
            len(t_list) - len(set(t_list))
            for t_list, _ in target_buckets[target].values()
        )
        per_target_diag[target] = {
            "candidate_rows": target_candidate_counts[target],
            "matched_count": n_matched,
            "unmatched_count": n_ref_aligned - n_matched,
            "stale_excluded_count": stale_excluded,
            "duplicate_host_timestamp_count": target_dup_ts,
            "match_rate_pct": (
                round((n_matched / n_ref_aligned) * 100.0, 4)
                if n_ref_aligned > 0
                else None
            ),
            "age_ns_stats": {
                "min": int(min(valid_ages)) if valid_ages else None,
                "median": float(statistics.median(valid_ages)) if valid_ages else None,
                "max": int(max(valid_ages)) if valid_ages else None,
            },
        }

    aligned_frame = pd.DataFrame(out_columns)
    sorted_sources = tuple(
        sorted(
            source_groups_set,
            key=lambda s: (-1 if s[0] is None else s[0], -1 if s[1] is None else s[1]),
        )
    )

    limitations: list[str] = [
        "No host-to-autopilot TIMESYNC calibration is available; cross-message alignment uses host receive clocks only."
    ]
    if is_degraded_clock:
        limitations.append(
            "Alignment used degraded wall-clock fallback 'received_at_utc' instead of 'received_mono_ns'."
        )
    if schema_version == "legacy_v1":
        limitations.append(
            "legacy_v1 lacks src_system and src_component; records are aligned as a single unverified source group."
        )
    if schema_version != "integrity_v2.1" and cfg.require_valid_gps_fix:
        limitations.append(
            f"{schema_version} lacks gps_position_valid; GPS_RAW_INT validity gating was derived from gps_fix_type >= 2."
        )
    if excluded_missing_timestamp_rows > 0:
        limitations.append(
            f"Excluded {excluded_missing_timestamp_rows} rows with missing or invalid alignment timestamps."
        )
    if excluded_invalid_domain_rows > 0:
        limitations.append(
            f"Excluded {excluded_invalid_domain_rows} rows with missing or invalid time_usec_domain."
        )

    diagnostics: dict[str, Any] = {
        "reference_message_type": reference_message_type,
        "target_message_types": list(target_message_types),
        "reference_rows_total": ref_total_rows,
        "reference_rows_aligned": len(ref_positions),
        "excluded_missing_timestamp_rows": excluded_missing_timestamp_rows,
        "excluded_invalid_gps_rows": excluded_invalid_gps_rows,
        "excluded_invalid_domain_rows": excluded_invalid_domain_rows,
        "excluded_reference_row_indices": tuple(sorted(set(excluded_ref_indices))),
        "excluded_reference_row_context": {
            idx: excluded_ref_context[idx] for idx in sorted(excluded_ref_context)
        },
        "duplicate_host_timestamp_count": duplicate_host_timestamp_count,
        "session_splits_by_inversion": inversions,
        "session_splits_by_gap": gap_splits,
        "tolerances_ns": tolerances_ns,
        "per_target": per_target_diag,
        "onboard_stream_groups": _collect_onboard_stream_diagnostics(df, schema_version),
    }

    return AlignmentResult(
        aligned_frame=aligned_frame,
        schema_version=schema_version,
        alignment_clock=clock,
        is_degraded_clock=is_degraded_clock,
        source_groups=sorted_sources,
        session_count=len(valid_sessions),
        diagnostics=diagnostics,
        limitations=tuple(limitations),
    )
