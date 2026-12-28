"""Service adapters and alignment helpers for historical 3D flight replay."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
import math
from typing import Any

import anyio
from fastapi import status
import pandas as pd

from backend.errors import BackendApiError
from backend.schemas.datasets import DatasetSourceKind
from backend.schemas.flight import (
    CoordinateConvention,
    FlightSessionInfo,
    FlightSessionsResponse,
    FlightSummaryMetrics,
    FlightSummaryResponse,
    FlightTelemetryResponse,
    FlightTelemetrySample,
    FlightTimeRange,
    ReplayStatus,
)
from backend.storage import DatasetStorage
from telemetry_analysis.alignment import (
    AlignmentConfig,
    AlignmentError,
    _extract_host_clock_ns,
    _has_valid_time_usec_domain,
    _segment_sessions_with_stats,
    resolve_target_tolerance_ns,
    select_alignment_clock,
)
from telemetry_analysis.loader import TelemetryDataset
from telemetry_analysis.navigation_features import (
    haversine_distance_m,
    validate_wgs84_coordinates,
)

MAX_FLIGHT_TELEMETRY_LIMIT = 5000
DEFAULT_FLIGHT_TELEMETRY_LIMIT = 2000

SELECTABLE_TELEMETRY_FIELDS: tuple[str, ...] = (
    "north_m",
    "east_m",
    "down_m",
    "altitude_m",
    "roll_rad",
    "pitch_rad",
    "yaw_rad",
    "latitude_deg",
    "longitude_deg",
    "ground_speed_mps",
    "vertical_speed_mps",
    "gps_fix_type",
    "satellites_visible",
    "horizontal_residual_m",
)
_SELECTABLE_FIELD_SET = frozenset(SELECTABLE_TELEMETRY_FIELDS)
_SATELLITES_UNKNOWN_SENTINEL = 255


def ned_to_scene_position(
    north_m: float | None,
    east_m: float | None,
    down_m: float | None,
) -> tuple[float, float, float] | None:
    """Transform PX4 local NED (m) into right-handed Three.js Y-up coordinates (m).

    Mapping:
    - scene_x = +east_m
    - scene_y = -down_m  (altitude increases upward)
    - scene_z = -north_m (North faces -Z)
    """
    if north_m is None or east_m is None or down_m is None:
        return None
    if not (math.isfinite(north_m) and math.isfinite(east_m) and math.isfinite(down_m)):
        return None
    return (float(east_m), float(-down_m), float(-north_m))


def ned_to_scene_euler_yxz(
    roll_rad: float | None,
    pitch_rad: float | None,
    yaw_rad: float | None,
) -> tuple[float, float, float] | None:
    """Transform PX4 NED Euler (roll, pitch, yaw) to Three.js intrinsic YXZ Euler angles.

    For a right-handed aircraft model with nose=-Z_local, right=+X_local, up=+Y_local:
    Euler(x=pitch_rad, y=-yaw_rad, z=-roll_rad, order='YXZ') reproduces
    M * Rz(yaw) * Ry(pitch) * Rx(roll) * M^T identically.
    """
    if roll_rad is None or pitch_rad is None or yaw_rad is None:
        return None
    if not (math.isfinite(roll_rad) and math.isfinite(pitch_rad) and math.isfinite(yaw_rad)):
        return None
    return (float(pitch_rad), float(-yaw_rad), float(-roll_rad))


def _finite_float(val: Any) -> float | None:
    if val is None or pd.isna(val):
        return None
    if isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _optional_int(val: Any) -> int | None:
    if val is None or pd.isna(val) or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _col_list(df: pd.DataFrame, col_name: str) -> list[Any] | None:
    if col_name not in df.columns:
        return None
    return df[col_name].tolist()


@dataclass(frozen=True)
class PreparedFlightReplay:
    """Cached timestamp-aligned flight replay bundle for one immutable (dataset_id, sha256)."""

    dataset_id: str
    source_kind: DatasetSourceKind
    filename: str
    sha256: str
    schema_version: str
    total_records: int
    available_streams: tuple[str, ...]
    alignment_clock: str | None
    is_degraded_clock: bool
    session_gap_threshold_ns: int
    reference_stream: str | None
    replay_available: bool
    replay_status: ReplayStatus
    position_available: bool
    orientation_available: bool
    global_position_available: bool
    gps_available: bool
    horizontal_residual_available: bool
    unavailable_fields: tuple[str, ...]
    sessions: tuple[FlightSessionInfo, ...]
    samples_by_session: dict[int, tuple[FlightTelemetrySample, ...]]
    time_range: FlightTimeRange
    summary_metrics: FlightSummaryMetrics
    limitations: tuple[str, ...]


def _compute_session_trajectory_length_m(samples: list[FlightTelemetrySample]) -> float | None:
    """Sum 3D Euclidean distances only across consecutive valid local NED samples."""
    total = 0.0
    segment_count = 0
    prev: tuple[float, float, float] | None = None
    for s in samples:
        if s.north_m is not None and s.east_m is not None and s.down_m is not None:
            curr = (s.north_m, s.east_m, s.down_m)
            if prev is not None:
                dn = curr[0] - prev[0]
                de = curr[1] - prev[1]
                dd = curr[2] - prev[2]
                total += math.sqrt(dn * dn + de * de + dd * dd)
                segment_count += 1
            prev = curr
        else:
            prev = None
    return round(total, 4) if segment_count > 0 else None


def _build_prepared_replay(
    dataset_id: str,
    source_kind: DatasetSourceKind,
    filename: str,
    sha256_hex: str,
    dataset: TelemetryDataset,
) -> PreparedFlightReplay:
    df = dataset.dataframe
    schema_version = dataset.schema_version
    total_records = int(len(df))
    limitations: list[str] = [
        "HISTORICAL TELEMETRY REPLAY: Offline post-flight telemetry playback (live MAVLink is disabled).",
        "Samples use recorded host-clock alignment without synthetic interpolation across gaps or sessions.",
    ]

    if total_records == 0 or "message_type" not in df.columns:
        return PreparedFlightReplay(
            dataset_id=dataset_id,
            source_kind=source_kind,
            filename=filename,
            sha256=sha256_hex,
            schema_version=schema_version,
            total_records=total_records,
            available_streams=(),
            alignment_clock=None,
            is_degraded_clock=False,
            session_gap_threshold_ns=AlignmentConfig().session_gap_threshold_ns,
            reference_stream=None,
            replay_available=False,
            replay_status="unavailable",
            position_available=False,
            orientation_available=False,
            global_position_available=False,
            gps_available=False,
            horizontal_residual_available=False,
            unavailable_fields=SELECTABLE_TELEMETRY_FIELDS,
            sessions=(),
            samples_by_session={},
            time_range=FlightTimeRange(),
            summary_metrics=FlightSummaryMetrics(),
            limitations=tuple(limitations + ["Dataset contains 0 telemetry records."]),
        )

    msg_col = df["message_type"].tolist()
    observed_streams = tuple(
        sorted({str(m) for m in msg_col if not pd.isna(m) and str(m).strip() != ""})
    )

    cfg = AlignmentConfig(allow_legacy_utc_fallback=False, require_valid_gps_fix=False)
    try:
        clock, is_degraded_clock = select_alignment_clock(dataset, cfg)
    except AlignmentError:
        cfg = AlignmentConfig(allow_legacy_utc_fallback=True, require_valid_gps_fix=False)
        try:
            clock, is_degraded_clock = select_alignment_clock(dataset, cfg)
            limitations.append(
                "Alignment used degraded wall-clock fallback 'received_at_utc' instead of 'received_mono_ns'."
            )
        except AlignmentError as exc:
            return PreparedFlightReplay(
                dataset_id=dataset_id,
                source_kind=source_kind,
                filename=filename,
                sha256=sha256_hex,
                schema_version=schema_version,
                total_records=total_records,
                available_streams=observed_streams,
                alignment_clock=None,
                is_degraded_clock=False,
                session_gap_threshold_ns=cfg.session_gap_threshold_ns,
                reference_stream=None,
                replay_available=False,
                replay_status="unavailable",
                position_available=False,
                orientation_available=False,
                global_position_available="GLOBAL_POSITION_INT" in observed_streams,
                gps_available="GPS_RAW_INT" in observed_streams,
                horizontal_residual_available=False,
                unavailable_fields=SELECTABLE_TELEMETRY_FIELDS,
                sessions=(),
                samples_by_session={},
                time_range=FlightTimeRange(),
                summary_metrics=FlightSummaryMetrics(),
                limitations=tuple(limitations + [str(exc)]),
            )

    host_ns_list = _extract_host_clock_ns(df, clock)
    session_list, _, _ = _segment_sessions_with_stats(host_ns_list, cfg.session_gap_threshold_ns)

    # Track why each session > 0 started cleanly from raw host timestamps
    session_boundary_reasons: dict[int, str] = {}
    prev_valid_ts: int | None = None
    for idx, ts_val in enumerate(host_ns_list):
        sess_val = session_list[idx]
        if pd.isna(sess_val) or ts_val is None:
            continue
        sess_int = int(sess_val)
        if sess_int not in session_boundary_reasons:
            if prev_valid_ts is None:
                session_boundary_reasons[sess_int] = "initial_session"
            elif ts_val < prev_valid_ts:
                session_boundary_reasons[sess_int] = "clock_inversion"
            else:
                session_boundary_reasons[sess_int] = "host_gap_exceeded"
        prev_valid_ts = ts_val

    has_local_pos = any(
        (not pd.isna(msg_col[i]))
        and str(msg_col[i]) == "LOCAL_POSITION_NED"
        and not pd.isna(session_list[i])
        and host_ns_list[i] is not None
        for i in range(total_records)
    )
    has_attitude = any(
        (not pd.isna(msg_col[i]))
        and str(msg_col[i]) == "ATTITUDE"
        and not pd.isna(session_list[i])
        and host_ns_list[i] is not None
        for i in range(total_records)
    )

    if has_local_pos:
        reference_stream = "LOCAL_POSITION_NED"
    elif has_attitude:
        reference_stream = "ATTITUDE"
        limitations.append(
            "LOCAL_POSITION_NED stream unavailable; 3D trajectory replay cannot be reconstructed from local positions."
        )
    else:
        return PreparedFlightReplay(
            dataset_id=dataset_id,
            source_kind=source_kind,
            filename=filename,
            sha256=sha256_hex,
            schema_version=schema_version,
            total_records=total_records,
            available_streams=observed_streams,
            alignment_clock=clock,
            is_degraded_clock=is_degraded_clock,
            session_gap_threshold_ns=cfg.session_gap_threshold_ns,
            reference_stream=None,
            replay_available=False,
            replay_status="unavailable",
            position_available=False,
            orientation_available=False,
            global_position_available="GLOBAL_POSITION_INT" in observed_streams,
            gps_available="GPS_RAW_INT" in observed_streams,
            horizontal_residual_available=False,
            unavailable_fields=SELECTABLE_TELEMETRY_FIELDS,
            sessions=(),
            samples_by_session={},
            time_range=FlightTimeRange(),
            summary_metrics=FlightSummaryMetrics(),
            limitations=tuple(
                limitations + ["Dataset has no timestamped LOCAL_POSITION_NED or ATTITUDE records for 3D replay."]
            ),
        )

    # Pre-extract needed columns once into Python lists (avoids slow per-row Pandas .iloc)
    utc_col = _col_list(df, "received_at_utc")
    sys_col = _col_list(df, "src_system")
    comp_col = _col_list(df, "src_component")
    has_source = sys_col is not None and comp_col is not None

    pos_x_col = _col_list(df, "position_x_m")
    pos_y_col = _col_list(df, "position_y_m")
    pos_z_col = _col_list(df, "position_z_m")

    roll_col = _col_list(df, "roll_rad")
    pitch_col = _col_list(df, "pitch_rad")
    yaw_col = _col_list(df, "yaw_rad")

    is_legacy = schema_version == "legacy_v1"
    if is_legacy:
        gpos_lat_col = _col_list(df, "latitude_deg")
        gpos_lon_col = _col_list(df, "longitude_deg")
        gpos_vx_col = _col_list(df, "velocity_x_mps")
        gpos_vy_col = _col_list(df, "velocity_y_mps")
        gpos_vz_col = _col_list(df, "velocity_z_mps")
        local_vx_col = gpos_vx_col
        local_vy_col = gpos_vy_col
        local_vz_col = gpos_vz_col
        gps_lat_col = gpos_lat_col
        gps_lon_col = gpos_lon_col
    else:
        gpos_lat_col = _col_list(df, "gpos_latitude_deg")
        gpos_lon_col = _col_list(df, "gpos_longitude_deg")
        gpos_vx_col = _col_list(df, "gpos_velocity_x_mps")
        gpos_vy_col = _col_list(df, "gpos_velocity_y_mps")
        gpos_vz_col = _col_list(df, "gpos_velocity_z_mps")
        local_vx_col = _col_list(df, "local_velocity_x_mps")
        local_vy_col = _col_list(df, "local_velocity_y_mps")
        local_vz_col = _col_list(df, "local_velocity_z_mps")
        gps_lat_col = _col_list(df, "gps_latitude_deg")
        gps_lon_col = _col_list(df, "gps_longitude_deg")

    gps_fix_col = _col_list(df, "gps_fix_type")
    gps_valid_col = _col_list(df, "gps_position_valid")
    sats_col = _col_list(df, "satellites_visible")
    has_usec_domain = "time_usec_domain" in df.columns

    target_streams = tuple(
        s for s in ("ATTITUDE", "GLOBAL_POSITION_INT", "GPS_RAW_INT") if s != reference_stream
    )
    target_set = set(target_streams)
    target_buckets: dict[str, dict[tuple[tuple[int | None, int | None], int], tuple[list[int], list[int]]]] = {
        t: {} for t in target_streams
    }
    tolerances_ns = {t: resolve_target_tolerance_ns(t, cfg) for t in target_streams}
    ref_positions: list[int] = []

    for pos in range(total_records):
        raw_msg = msg_col[pos]
        if pd.isna(raw_msg):
            continue
        msg_type = str(raw_msg)
        if msg_type != reference_stream and msg_type not in target_set:
            continue

        sess = session_list[pos]
        ts = host_ns_list[pos]
        if pd.isna(sess) or ts is None:
            continue

        if msg_type == "GPS_RAW_INT" and has_usec_domain and not _has_valid_time_usec_domain(df, pos):
            continue

        src_group = (
            (_optional_int(sys_col[pos]), _optional_int(comp_col[pos]))
            if has_source
            else (None, None)
        )
        sess_int = int(sess)

        if msg_type == reference_stream:
            ref_positions.append(pos)
        else:
            t_list, p_list = target_buckets[msg_type].setdefault(
                (src_group, sess_int), ([], [])
            )
            t_list.append(ts)
            p_list.append(pos)

    if not ref_positions:
        return PreparedFlightReplay(
            dataset_id=dataset_id,
            source_kind=source_kind,
            filename=filename,
            sha256=sha256_hex,
            schema_version=schema_version,
            total_records=total_records,
            available_streams=observed_streams,
            alignment_clock=clock,
            is_degraded_clock=is_degraded_clock,
            session_gap_threshold_ns=cfg.session_gap_threshold_ns,
            reference_stream=reference_stream,
            replay_available=False,
            replay_status="unavailable",
            position_available=False,
            orientation_available=False,
            global_position_available="GLOBAL_POSITION_INT" in observed_streams,
            gps_available="GPS_RAW_INT" in observed_streams,
            horizontal_residual_available=False,
            unavailable_fields=SELECTABLE_TELEMETRY_FIELDS,
            sessions=(),
            samples_by_session={},
            time_range=FlightTimeRange(),
            summary_metrics=FlightSummaryMetrics(),
            limitations=tuple(
                limitations + ["No aligned reference telemetry frames remain after timestamp validation."]
            ),
        )

    def _match_target(
        target: str, src_group: tuple[int | None, int | None], sess_id: int, ref_ts: int
    ) -> int | None:
        if target not in target_buckets:
            return None
        bucket = target_buckets[target].get((src_group, sess_id))
        if bucket is None:
            return None
        t_list, p_list = bucket
        idx = bisect_right(t_list, ref_ts) - 1
        if idx < 0:
            return None
        age_ns = ref_ts - t_list[idx]
        if age_ns > tolerances_ns[target]:
            return None
        return p_list[idx]

    raw_samples_by_session: dict[int, list[FlightTelemetrySample]] = {}
    session_start_ns: dict[int, int] = {}

    for pos in ref_positions:
        sess_id = int(session_list[pos])
        ts_ns = int(host_ns_list[pos])
        if sess_id not in session_start_ns:
            session_start_ns[sess_id] = ts_ns
        raw_samples_by_session.setdefault(sess_id, [])

    sample_idx_counter: dict[int, int] = {sid: 0 for sid in raw_samples_by_session}

    for pos in ref_positions:
        sess_id = int(session_list[pos])
        ts_ns = int(host_ns_list[pos])
        rel_s = round((ts_ns - session_start_ns[sess_id]) / 1_000_000_000.0, 6)
        src_group = (
            (_optional_int(sys_col[pos]), _optional_int(comp_col[pos]))
            if has_source
            else (None, None)
        )

        raw_utc = utc_col[pos] if utc_col is not None else None
        utc_str = None if raw_utc is None or pd.isna(raw_utc) else str(raw_utc)

        # Position (strictly from LOCAL_POSITION_NED when reference_stream is LOCAL_POSITION_NED)
        if reference_stream == "LOCAL_POSITION_NED":
            north_m = _finite_float(pos_x_col[pos]) if pos_x_col is not None else None
            east_m = _finite_float(pos_y_col[pos]) if pos_y_col is not None else None
            down_m = _finite_float(pos_z_col[pos]) if pos_z_col is not None else None
            altitude_m = -down_m if down_m is not None else None
        else:
            north_m = None
            east_m = None
            down_m = None
            altitude_m = None

        # Attitude (from reference ATTITUDE or matched ATTITUDE row)
        att_pos = pos if reference_stream == "ATTITUDE" else _match_target("ATTITUDE", src_group, sess_id, ts_ns)
        if att_pos is not None:
            roll_rad = _finite_float(roll_col[att_pos]) if roll_col is not None else None
            pitch_rad = _finite_float(pitch_col[att_pos]) if pitch_col is not None else None
            yaw_rad = _finite_float(yaw_col[att_pos]) if yaw_col is not None else None
        else:
            roll_rad = None
            pitch_rad = None
            yaw_rad = None

        # Fused global position (GLOBAL_POSITION_INT)
        gpos_pos = _match_target("GLOBAL_POSITION_INT", src_group, sess_id, ts_ns)
        gpos_lat: float | None = None
        gpos_lon: float | None = None
        if gpos_pos is not None and gpos_lat_col is not None and gpos_lon_col is not None:
            cand_lat = gpos_lat_col[gpos_pos]
            cand_lon = gpos_lon_col[gpos_pos]
            ok_gpos, _ = validate_wgs84_coordinates(cand_lat, cand_lon, reject_zero_origin=True)
            if ok_gpos:
                gpos_lat = float(cand_lat)
                gpos_lon = float(cand_lon)

        # Velocity -> ground speed & climb rate (local velocity preferred, then GLOBAL_POSITION_INT)
        vx: float | None = None
        vy: float | None = None
        vz: float | None = None
        if reference_stream == "LOCAL_POSITION_NED":
            vx = _finite_float(local_vx_col[pos]) if local_vx_col is not None else None
            vy = _finite_float(local_vy_col[pos]) if local_vy_col is not None else None
            vz = _finite_float(local_vz_col[pos]) if local_vz_col is not None else None
        if (vx is None or vy is None) and gpos_pos is not None:
            gvx = _finite_float(gpos_vx_col[gpos_pos]) if gpos_vx_col is not None else None
            gvy = _finite_float(gpos_vy_col[gpos_pos]) if gpos_vy_col is not None else None
            if gvx is not None and gvy is not None:
                vx, vy = gvx, gvy
        if vz is None and gpos_pos is not None and gpos_vz_col is not None:
            vz = _finite_float(gpos_vz_col[gpos_pos])

        ground_speed_mps = math.hypot(vx, vy) if (vx is not None and vy is not None) else None
        vertical_speed_mps = -vz if vz is not None else None

        # Raw GPS telemetry (GPS_RAW_INT) & GPS vs fused residual
        gps_pos = _match_target("GPS_RAW_INT", src_group, sess_id, ts_ns)
        gps_fix_type: int | None = None
        satellites_visible: int | None = None
        horizontal_residual_m: float | None = None

        if gps_pos is not None:
            gps_fix_type = _optional_int(gps_fix_col[gps_pos]) if gps_fix_col is not None else None
            raw_sat = _optional_int(sats_col[gps_pos]) if sats_col is not None else None
            if raw_sat is not None and raw_sat != _SATELLITES_UNKNOWN_SENTINEL:
                satellites_visible = raw_sat

            if gps_valid_col is not None:
                raw_valid = gps_valid_col[gps_pos]
                gps_fix_valid = False if pd.isna(raw_valid) else bool(raw_valid)
            else:
                gps_fix_valid = gps_fix_type is not None and gps_fix_type >= 2

            if gps_fix_valid and gpos_lat is not None and gpos_lon is not None and gps_lat_col is not None and gps_lon_col is not None:
                raw_glat = gps_lat_col[gps_pos]
                raw_glon = gps_lon_col[gps_pos]
                ok_gps, _ = validate_wgs84_coordinates(raw_glat, raw_glon, reject_zero_origin=True)
                if ok_gps:
                    horizontal_residual_m = round(
                        haversine_distance_m(float(raw_glat), float(raw_glon), gpos_lat, gpos_lon),
                        4,
                    )

        idx_in_sess = sample_idx_counter[sess_id]
        sample_idx_counter[sess_id] = idx_in_sess + 1

        raw_samples_by_session[sess_id].append(
            FlightTelemetrySample(
                sample_index=idx_in_sess,
                session_id=sess_id,
                timestamp_ns=ts_ns,
                relative_time_s=rel_s,
                received_at_utc=utc_str,
                src_system=src_group[0],
                src_component=src_group[1],
                north_m=north_m,
                east_m=east_m,
                down_m=down_m,
                altitude_m=altitude_m,
                roll_rad=roll_rad,
                pitch_rad=pitch_rad,
                yaw_rad=yaw_rad,
                latitude_deg=gpos_lat,
                longitude_deg=gpos_lon,
                ground_speed_mps=ground_speed_mps,
                vertical_speed_mps=vertical_speed_mps,
                gps_fix_type=gps_fix_type,
                satellites_visible=satellites_visible,
                horizontal_residual_m=horizontal_residual_m,
            )
        )

    sessions_out: list[FlightSessionInfo] = []
    samples_by_session_frozen: dict[int, tuple[FlightTelemetrySample, ...]] = {}
    all_samples_flat: list[FlightTelemetrySample] = []

    for sess_id in sorted(raw_samples_by_session.keys()):
        sess_samples = raw_samples_by_session[sess_id]
        samples_by_session_frozen[sess_id] = tuple(sess_samples)
        all_samples_flat.extend(sess_samples)

        start_ns = sess_samples[0].timestamp_ns
        end_ns = sess_samples[-1].timestamp_ns
        dur_s = round((end_ns - start_ns) / 1_000_000_000.0, 4)

        pos_cnt = sum(
            1
            for s in sess_samples
            if s.north_m is not None and s.east_m is not None and s.down_m is not None
        )
        ori_cnt = sum(
            1
            for s in sess_samples
            if s.roll_rad is not None and s.pitch_rad is not None and s.yaw_rad is not None
        )
        sess_alts = [s.altitude_m for s in sess_samples if s.altitude_m is not None]
        sess_spds = [s.ground_speed_mps for s in sess_samples if s.ground_speed_mps is not None]
        sess_traj = _compute_session_trajectory_length_m(sess_samples)

        sessions_out.append(
            FlightSessionInfo(
                session_id=sess_id,
                src_system=sess_samples[0].src_system,
                src_component=sess_samples[0].src_component,
                start_time_ns=start_ns,
                end_time_ns=end_ns,
                duration_s=dur_s,
                start_utc=sess_samples[0].received_at_utc,
                end_utc=sess_samples[-1].received_at_utc,
                sample_count=len(sess_samples),
                position_sample_count=pos_cnt,
                orientation_sample_count=ori_cnt,
                position_available=pos_cnt > 0,
                orientation_available=ori_cnt > 0,
                trajectory_length_m=sess_traj,
                max_altitude_m=round(max(sess_alts), 4) if sess_alts else None,
                max_speed_mps=round(max(sess_spds), 4) if sess_spds else None,
                boundary_reason=session_boundary_reasons.get(sess_id, "session_segment"),
            )
        )

    pos_avail = any(s.position_available for s in sessions_out)
    ori_avail = any(s.orientation_available for s in sessions_out)
    gpos_avail = any(
        s.latitude_deg is not None and s.longitude_deg is not None for s in all_samples_flat
    )
    gps_avail = any(s.gps_fix_type is not None for s in all_samples_flat)
    res_avail = any(s.horizontal_residual_m is not None for s in all_samples_flat)

    if pos_avail and ori_avail:
        replay_status: ReplayStatus = "full"
    elif pos_avail or ori_avail:
        replay_status = "partial"
    else:
        replay_status = "unavailable"

    if not ori_avail and replay_status != "unavailable":
        limitations.append(
            "ATTITUDE telemetry unavailable or unmatched; drone orientation cannot be rendered."
        )
    if not gpos_avail:
        limitations.append(
            "Valid fused WGS-84 coordinates (GLOBAL_POSITION_INT) unavailable in replay frames."
        )
    if not gps_avail:
        limitations.append("GPS_RAW_INT fix telemetry unavailable in replay frames.")
    if not res_avail:
        limitations.append(
            "GPS vs fused horizontal residual unavailable (requires both valid GPS fix and valid fused position)."
        )
    if len(sessions_out) > 1:
        limitations.append(
            f"Detected {len(sessions_out)} separate host-clock sessions; trajectories do not interpolate across session boundaries."
        )

    unavailable_fields: list[str] = []
    field_checks: tuple[tuple[str, bool], ...] = (
        ("north_m", any(s.north_m is not None for s in all_samples_flat)),
        ("east_m", any(s.east_m is not None for s in all_samples_flat)),
        ("down_m", any(s.down_m is not None for s in all_samples_flat)),
        ("altitude_m", any(s.altitude_m is not None for s in all_samples_flat)),
        ("roll_rad", any(s.roll_rad is not None for s in all_samples_flat)),
        ("pitch_rad", any(s.pitch_rad is not None for s in all_samples_flat)),
        ("yaw_rad", any(s.yaw_rad is not None for s in all_samples_flat)),
        ("latitude_deg", gpos_avail),
        ("longitude_deg", gpos_avail),
        ("ground_speed_mps", any(s.ground_speed_mps is not None for s in all_samples_flat)),
        ("vertical_speed_mps", any(s.vertical_speed_mps is not None for s in all_samples_flat)),
        ("gps_fix_type", gps_avail),
        ("satellites_visible", any(s.satellites_visible is not None for s in all_samples_flat)),
        ("horizontal_residual_m", res_avail),
    )
    for fname, present in field_checks:
        if not present:
            unavailable_fields.append(fname)

    all_alts = [s.altitude_m for s in all_samples_flat if s.altitude_m is not None]
    all_spds = [s.ground_speed_mps for s in all_samples_flat if s.ground_speed_mps is not None]
    valid_session_lengths = [s.trajectory_length_m for s in sessions_out if s.trajectory_length_m is not None]
    total_traj_len = (
        round(sum(valid_session_lengths), 4)
        if valid_session_lengths and len(sessions_out) == 1
        else (round(sum(valid_session_lengths), 4) if valid_session_lengths else None)
    )

    overall_start_ns = all_samples_flat[0].timestamp_ns
    overall_end_ns = all_samples_flat[-1].timestamp_ns
    overall_duration_s = round(sum(s.duration_s for s in sessions_out), 4)

    return PreparedFlightReplay(
        dataset_id=dataset_id,
        source_kind=source_kind,
        filename=filename,
        sha256=sha256_hex,
        schema_version=schema_version,
        total_records=total_records,
        available_streams=observed_streams,
        alignment_clock=clock,
        is_degraded_clock=is_degraded_clock,
        session_gap_threshold_ns=cfg.session_gap_threshold_ns,
        reference_stream=reference_stream,
        replay_available=replay_status != "unavailable",
        replay_status=replay_status,
        position_available=pos_avail,
        orientation_available=ori_avail,
        global_position_available=gpos_avail,
        gps_available=gps_avail,
        horizontal_residual_available=res_avail,
        unavailable_fields=tuple(unavailable_fields),
        sessions=tuple(sessions_out),
        samples_by_session=samples_by_session_frozen,
        time_range=FlightTimeRange(
            start_time_ns=overall_start_ns,
            end_time_ns=overall_end_ns,
            duration_s=overall_duration_s,
            start_utc=all_samples_flat[0].received_at_utc,
            end_utc=all_samples_flat[-1].received_at_utc,
        ),
        summary_metrics=FlightSummaryMetrics(
            max_altitude_m=round(max(all_alts), 4) if all_alts else None,
            min_altitude_m=round(min(all_alts), 4) if all_alts else None,
            max_speed_mps=round(max(all_spds), 4) if all_spds else None,
            trajectory_length_m=total_traj_len,
        ),
        limitations=tuple(limitations),
    )


def _get_or_build_replay(storage: DatasetStorage, dataset_id: str) -> PreparedFlightReplay:
    record = storage.get_record(dataset_id)
    sha256_hex = storage.resolve_sha256(record)
    cached = storage.get_cached_flight_replay(record.dataset_id, sha256_hex)
    if cached is not None:
        return cached
    dataset, resolved_sha = storage.load_dataset(record)
    prepared = _build_prepared_replay(
        record.dataset_id,
        record.source_kind,
        record.filename,
        resolved_sha,
        dataset,
    )
    storage.put_cached_flight_replay(record.dataset_id, resolved_sha, prepared)
    return prepared


def _build_flight_summary_sync(storage: DatasetStorage, dataset_id: str) -> FlightSummaryResponse:
    p = _get_or_build_replay(storage, dataset_id)
    frames: list[str] = []
    if p.position_available:
        frames.append("LOCAL_NED")
    if p.global_position_available or p.gps_available:
        frames.append("WGS84")
    return FlightSummaryResponse(
        dataset_id=p.dataset_id,
        source_kind=p.source_kind,
        filename=p.filename,
        sha256=p.sha256,
        schema_version=p.schema_version,
        replay_available=p.replay_available,
        replay_status=p.replay_status,
        position_available=p.position_available,
        orientation_available=p.orientation_available,
        global_position_available=p.global_position_available,
        gps_available=p.gps_available,
        horizontal_residual_available=p.horizontal_residual_available,
        alignment_clock=p.alignment_clock,
        is_degraded_clock=p.is_degraded_clock,
        reference_stream=p.reference_stream,
        supported_coordinate_frames=frames,
        coordinate_convention=CoordinateConvention(),
        available_streams=list(p.available_streams),
        unavailable_fields=list(p.unavailable_fields),
        total_records=p.total_records,
        aligned_sample_count=sum(s.sample_count for s in p.sessions),
        session_count=len(p.sessions),
        time_range=p.time_range,
        summary_metrics=p.summary_metrics,
        limitations=list(p.limitations),
    )


def _build_flight_sessions_sync(storage: DatasetStorage, dataset_id: str) -> FlightSessionsResponse:
    p = _get_or_build_replay(storage, dataset_id)
    return FlightSessionsResponse(
        dataset_id=p.dataset_id,
        schema_version=p.schema_version,
        alignment_clock=p.alignment_clock,
        is_degraded_clock=p.is_degraded_clock,
        session_gap_threshold_ns=p.session_gap_threshold_ns,
        session_count=len(p.sessions),
        sessions=list(p.sessions),
        limitations=list(p.limitations),
    )


def _parse_fields_param(fields_param: str | None) -> tuple[str, ...]:
    if fields_param is None or not fields_param.strip():
        return SELECTABLE_TELEMETRY_FIELDS
    requested = [part.strip() for part in fields_param.split(",") if part.strip()]
    if not requested:
        return SELECTABLE_TELEMETRY_FIELDS
    invalid = [name for name in requested if name not in _SELECTABLE_FIELD_SET]
    if invalid:
        raise BackendApiError(
            status_code=getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422),
            code="INVALID_TELEMETRY_FIELDS",
            message=f"Unsupported telemetry field selection: {', '.join(invalid)}.",
            details={
                "invalid_fields": invalid,
                "allowed_fields": list(SELECTABLE_TELEMETRY_FIELDS),
            },
        )
    seen: set[str] = set()
    ordered: list[str] = []
    for name in requested:
        if name not in seen:
            seen.add(name)
            ordered.append(name)
    return tuple(ordered)


def _build_flight_telemetry_sync(
    storage: DatasetStorage,
    dataset_id: str,
    *,
    session_id: int | None,
    offset: int,
    limit: int,
    start_time_ns: int | None,
    end_time_ns: int | None,
    fields: str | None,
) -> FlightTelemetryResponse:
    http_422 = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)
    selected_fields = _parse_fields_param(fields)

    if start_time_ns is not None and end_time_ns is not None and end_time_ns < start_time_ns:
        raise BackendApiError(
            status_code=http_422,
            code="INVALID_TIME_RANGE",
            message="end_time_ns must be greater than or equal to start_time_ns.",
            details={"start_time_ns": start_time_ns, "end_time_ns": end_time_ns},
        )

    p = _get_or_build_replay(storage, dataset_id)
    if not p.sessions:
        return FlightTelemetryResponse(
            dataset_id=p.dataset_id,
            schema_version=p.schema_version,
            alignment_clock=p.alignment_clock,
            is_degraded_clock=p.is_degraded_clock,
            session_id=None,
            session_count=0,
            total_session_samples=0,
            filtered_sample_count=0,
            offset=offset,
            limit=limit,
            returned_count=0,
            has_more=False,
            next_offset=None,
            selected_fields=list(selected_fields),
            unavailable_fields=list(p.unavailable_fields),
            samples=[],
        )

    target_session_id = session_id if session_id is not None else p.sessions[0].session_id
    if target_session_id not in p.samples_by_session:
        raise BackendApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="SESSION_NOT_FOUND",
            message=f"Session '{target_session_id}' was not found in dataset '{p.dataset_id}'.",
            details={
                "dataset_id": p.dataset_id,
                "session_id": target_session_id,
                "available_session_ids": [s.session_id for s in p.sessions],
            },
        )

    all_session_samples = p.samples_by_session[target_session_id]
    if start_time_ns is not None or end_time_ns is not None:
        filtered = [
            s
            for s in all_session_samples
            if (start_time_ns is None or s.timestamp_ns >= start_time_ns)
            and (end_time_ns is None or s.timestamp_ns <= end_time_ns)
        ]
    else:
        filtered = list(all_session_samples)

    filtered_count = len(filtered)
    sliced = filtered[offset : offset + limit]
    if selected_fields != SELECTABLE_TELEMETRY_FIELDS:
        omitted = _SELECTABLE_FIELD_SET - set(selected_fields)
        clear_payload = {field_name: None for field_name in omitted}
        sliced = [sample.model_copy(update=clear_payload) for sample in sliced]

    returned_count = len(sliced)
    has_more = (offset + returned_count) < filtered_count
    next_offset = (offset + returned_count) if has_more else None

    return FlightTelemetryResponse(
        dataset_id=p.dataset_id,
        schema_version=p.schema_version,
        alignment_clock=p.alignment_clock,
        is_degraded_clock=p.is_degraded_clock,
        session_id=target_session_id,
        session_count=len(p.sessions),
        total_session_samples=len(all_session_samples),
        filtered_sample_count=filtered_count,
        offset=offset,
        limit=limit,
        returned_count=returned_count,
        has_more=has_more,
        next_offset=next_offset,
        selected_fields=list(selected_fields),
        unavailable_fields=list(p.unavailable_fields),
        samples=sliced,
    )


async def get_flight_summary(
    storage: DatasetStorage, dataset_id: str
) -> FlightSummaryResponse:
    """Compute or retrieve cached historical flight replay capability and summary."""
    return await anyio.to_thread.run_sync(_build_flight_summary_sync, storage, dataset_id)


async def get_flight_sessions(
    storage: DatasetStorage, dataset_id: str
) -> FlightSessionsResponse:
    """Return segmented host-clock sessions for a dataset."""
    return await anyio.to_thread.run_sync(_build_flight_sessions_sync, storage, dataset_id)


async def get_flight_telemetry(
    storage: DatasetStorage,
    dataset_id: str,
    *,
    session_id: int | None = None,
    offset: int = 0,
    limit: int = DEFAULT_FLIGHT_TELEMETRY_LIMIT,
    start_time_ns: int | None = None,
    end_time_ns: int | None = None,
    fields: str | None = None,
) -> FlightTelemetryResponse:
    """Return a bounded, session-isolated slice of timestamp-aligned replay telemetry."""
    return await anyio.to_thread.run_sync(
        lambda: _build_flight_telemetry_sync(
            storage,
            dataset_id,
            session_id=session_id,
            offset=offset,
            limit=limit,
            start_time_ns=start_time_ns,
            end_time_ns=end_time_ns,
            fields=fields,
        )
    )
