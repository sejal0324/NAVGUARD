"""NAVGUARD M3.5 standalone PX4 SITL normal-flight mission runner.

Safety-conscious MAVLink 2.0 Ground Control Station (GCS) mission runner for
PX4 SITL Gazebo Harmonic (X500). Kept strictly separate from
``telemetry_collector.py``: this tool manages mission upload, 1 Hz GCS
heartbeat maintenance, pre-arm health gates, non-blocking operator-confirmed
execution, high-rate telemetry draining, conservative failsafe abort and
verified recovery monitoring, and structured run metadata without modifying
PX4 safety parameters or baseline telemetry datasets.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import queue
import sys
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

# Force MAVLink 2.0 before importing pymavlink so MISSION_*_INT and extension
# fields use MAVLink 2.0 wire encoding cleanly.
os.environ["MAVLINK20"] = "1"

from pymavlink import mavutil

MAV = mavutil.mavlink

DEFAULT_GCS_CONNECTION = "udpout:127.0.0.1:18570"
DEFAULT_DATA_DIR = "data"
GCS_SYSTEM_ID = 255
GCS_COMPONENT_ID = 190
EARTH_RADIUS_M = 6_371_008.8

PX4_CUSTOM_MAIN_MODE_AUTO = 4
PX4_CUSTOM_SUB_MODE_AUTO_TAKEOFF = 2
PX4_CUSTOM_SUB_MODE_AUTO_LOITER = 3
PX4_CUSTOM_SUB_MODE_AUTO_MISSION = 4
PX4_CUSTOM_SUB_MODE_AUTO_RTL = 5
PX4_CUSTOM_SUB_MODE_AUTO_LAND = 6

PREARM_CHECK_BIT = getattr(MAV, "MAV_SYS_STATUS_PREARM_CHECK", 268_435_456)
SAFETY_ARMED_FLAG = getattr(MAV, "MAV_MODE_FLAG_SAFETY_ARMED", 128)
MAV_MODE_FLAG_CUSTOM_MODE_ENABLED = getattr(MAV, "MAV_MODE_FLAG_CUSTOM_MODE_ENABLED", 1)
MAV_RESULT_ACCEPTED = getattr(MAV, "MAV_RESULT_ACCEPTED", 0)
MAV_RESULT_IN_PROGRESS = getattr(MAV, "MAV_RESULT_IN_PROGRESS", 5)

MISSION_RESULT_NAMES: dict[int, str] = {
    0: "MAV_MISSION_ACCEPTED",
    1: "MAV_MISSION_ERROR",
    2: "MAV_MISSION_UNSUPPORTED_FRAME",
    3: "MAV_MISSION_UNSUPPORTED",
    4: "MAV_MISSION_NO_SPACE",
    5: "MAV_MISSION_INVALID",
    6: "MAV_MISSION_INVALID_PARAM1",
    7: "MAV_MISSION_INVALID_PARAM2",
    8: "MAV_MISSION_INVALID_PARAM3",
    9: "MAV_MISSION_INVALID_PARAM4",
    10: "MAV_MISSION_INVALID_PARAM5_X",
    11: "MAV_MISSION_INVALID_PARAM6_Y",
    12: "MAV_MISSION_INVALID_PARAM7",
    13: "MAV_MISSION_INVALID_SEQUENCE",
    14: "MAV_MISSION_DENIED",
    15: "MAV_MISSION_OPERATION_CANCELLED",
}


class MissionRunnerError(RuntimeError):
    """Base exception raised by the NAVGUARD mission runner."""


class PreflightCheckError(MissionRunnerError):
    """Raised when pre-arm, GPS, home, or estimator health checks fail."""


class MissionUploadError(MissionRunnerError):
    """Raised when MAVLink mission upload or acknowledgement fails."""


class FlightAbortError(MissionRunnerError):
    """Raised when an in-flight or arming failsafe/abort condition occurs."""


class CommandAckTimeoutError(FlightAbortError):
    """Raised when an expected COMMAND_ACK does not arrive before timeout."""


class MavlinkConnectionProtocol(Protocol):
    """Minimal subset of pymavlink connection interface used by the runner."""

    target_system: int
    target_component: int
    mav: Any

    def recv_match(self, type: Any = None, blocking: bool = False, timeout: float | None = None) -> Any: ...

    def close(self) -> None: ...


@dataclass(frozen=True)
class MissionProfileConfig:
    """Validated geometric and timing specification for an M3.5 normal flight."""

    altitude_agl_m: float = 15.0
    box_size_m: float = 30.0
    laps: int = 4
    waypoint_acceptance_radius_m: float = 2.0
    post_takeoff_hover_s: float = 10.0
    corner_hold_s: float = 2.0
    pre_land_hover_s: float = 15.0
    pre_arm_ground_settle_s: float = 15.0
    post_disarm_ground_settle_s: float = 10.0
    max_altitude_agl_m: float = 35.0
    max_box_size_m: float = 50.0

    def __post_init__(self) -> None:
        if not math.isfinite(self.altitude_agl_m) or not (3.0 <= self.altitude_agl_m <= self.max_altitude_agl_m):
            raise MissionRunnerError(
                f"altitude_agl_m must be in [3.0, {self.max_altitude_agl_m}] m."
            )
        if not math.isfinite(self.box_size_m) or not (5.0 <= self.box_size_m <= self.max_box_size_m):
            raise MissionRunnerError(
                f"box_size_m must be in [5.0, {self.max_box_size_m}] m."
            )
        if self.laps < 1 or self.laps > 10:
            raise MissionRunnerError("laps must be in [1, 10].")
        if not math.isfinite(self.waypoint_acceptance_radius_m) or self.waypoint_acceptance_radius_m <= 0.0:
            raise MissionRunnerError("waypoint_acceptance_radius_m must be > 0.")
        for name, val in (
            ("post_takeoff_hover_s", self.post_takeoff_hover_s),
            ("corner_hold_s", self.corner_hold_s),
            ("pre_land_hover_s", self.pre_land_hover_s),
            ("pre_arm_ground_settle_s", self.pre_arm_ground_settle_s),
            ("post_disarm_ground_settle_s", self.post_disarm_ground_settle_s),
        ):
            if not math.isfinite(val) or val < 0.0:
                raise MissionRunnerError(f"{name} must be finite and >= 0.")


@dataclass(frozen=True)
class SafetyConfig:
    """Preflight gate and in-flight failsafe thresholds (never alters PX4 params)."""

    connect_timeout_s: float = 15.0
    preflight_wait_s: float = 15.0
    min_gps_fix_type: int = 3
    min_satellites: int = 8
    max_hdop: float = 2.0
    max_h_acc_m: float = 3.0
    max_estimator_ratio: float = 0.5
    heartbeat_interval_s: float = 1.0
    telemetry_stale_warn_s: float = 2.5
    telemetry_stale_abort_s: float = 5.0
    command_ack_timeout_s: float = 5.0
    mission_upload_timeout_s: float = 15.0
    max_flight_duration_s: float = 420.0
    recovery_timeout_s: float = 120.0
    comms_loss_recovery_wait_s: float = 5.0
    state_confirm_wait_s: float = 2.5
    abort_action: str = "rtl"  # "rtl" or "land"

    def __post_init__(self) -> None:
        if self.abort_action not in ("rtl", "land"):
            raise MissionRunnerError("abort_action must be 'rtl' or 'land'.")
        if self.min_gps_fix_type < 3:
            raise MissionRunnerError("min_gps_fix_type must be >= 3 (3D fix).")
        if self.heartbeat_interval_s <= 0.0 or self.heartbeat_interval_s > 1.0:
            raise MissionRunnerError("heartbeat_interval_s must be in (0.0, 1.0].")
        if self.telemetry_stale_warn_s <= 0.0 or self.telemetry_stale_abort_s <= self.telemetry_stale_warn_s:
            raise MissionRunnerError(
                "telemetry_stale_abort_s must be > telemetry_stale_warn_s > 0."
            )
        if self.max_flight_duration_s <= 30.0:
            raise MissionRunnerError("max_flight_duration_s must be > 30 s.")
        if self.recovery_timeout_s <= 0.0 or self.comms_loss_recovery_wait_s < 0.0:
            raise MissionRunnerError("Invalid recovery timeout parameters.")


@dataclass(frozen=True)
class HomeReference:
    """Validated WGS-84 home coordinates obtained from PX4 HOME_POSITION."""

    latitude_deg: float
    longitude_deg: float
    altitude_msl_m: float

    def __post_init__(self) -> None:
        for val, lo, hi, label in (
            (self.latitude_deg, -90.0, 90.0, "latitude_deg"),
            (self.longitude_deg, -180.0, 180.0, "longitude_deg"),
        ):
            if not math.isfinite(val) or not (lo <= val <= hi):
                raise MissionRunnerError(f"Invalid home {label}: {val}")
        if not math.isfinite(self.altitude_msl_m):
            raise MissionRunnerError(f"Invalid home altitude_msl_m: {self.altitude_msl_m}")
        if self.latitude_deg == 0.0 and self.longitude_deg == 0.0:
            raise MissionRunnerError("Uninitialized (0.0, 0.0) home position rejected.")


@dataclass(frozen=True)
class MissionItemSpec:
    """MAVLink MISSION_ITEM_INT specification matching PX4 parameter masks."""

    seq: int
    command: int
    frame: int
    lat_int: int
    lon_int: int
    alt_rel_m: float
    param1: float
    param2: float
    param3: float
    param4: float
    description: str
    autocontinue: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "command": self.command,
            "frame": self.frame,
            "lat_deg": round(self.lat_int * 1e-7, 7),
            "lon_deg": round(self.lon_int * 1e-7, 7),
            "alt_rel_m": self.alt_rel_m,
            "param1": None if isinstance(self.param1, float) and math.isnan(self.param1) else self.param1,
            "param2": None if isinstance(self.param2, float) and math.isnan(self.param2) else self.param2,
            "description": self.description,
        }


@dataclass
class VehicleStateTracker:
    """Tracks live PX4 MAVLink telemetry freshness and navigation state."""

    target_system: int | None = None
    target_component: int | None = None
    last_any_msg_mono: float | None = None
    last_heartbeat_mono: float | None = None
    armed: bool | None = None
    base_mode: int | None = None
    custom_mode: int | None = None
    px4_main_mode: int | None = None
    px4_sub_mode: int | None = None
    system_status: int | None = None
    landed_state: int | None = None
    home: HomeReference | None = None
    gps_fix_type: int | None = None
    satellites_visible: int | None = None
    gps_hdop: float | None = None
    gps_h_acc_m: float | None = None
    rel_alt_m: float | None = None
    gpos_lat_deg: float | None = None
    gpos_lon_deg: float | None = None
    local_x_m: float | None = None
    local_y_m: float | None = None
    local_z_m: float | None = None
    local_speed_horiz_mps: float | None = None
    sys_sensors_health: int | None = None
    prearm_check_ok: bool | None = None
    est_vel_ratio: float | None = None
    est_pos_horiz_ratio: float | None = None
    est_pos_vert_ratio: float | None = None
    est_mag_ratio: float | None = None
    mission_current_seq: int | None = None
    mission_last_reached_seq: int | None = None
    statustexts: list[dict[str, Any]] | None = None

    def __post_init__(self) -> None:
        if self.statustexts is None:
            self.statustexts = []

    def update(self, msg: Any, now_mono: float) -> bool:
        """Consume one incoming pymavlink message if it belongs to the target autopilot."""
        if msg is None:
            return False
        mtype = msg.get_type()
        if mtype == "BAD_DATA":
            return False

        src_sys = _msg_src_system(msg)
        src_comp = _msg_src_component(msg)
        if self.target_system is not None and src_sys is not None and src_sys != self.target_system:
            return False

        if mtype == "HEARTBEAT":
            # Ignore GCS/non-PX4 heartbeats when monitoring target autopilot state.
            if getattr(msg, "autopilot", None) != MAV.MAV_AUTOPILOT_PX4:
                return False
            if self.target_system is None and src_sys is not None:
                self.target_system = int(src_sys)
                self.target_component = int(src_comp) if src_comp is not None else 1
            self.last_heartbeat_mono = now_mono
            self.last_any_msg_mono = now_mono
            bmode = int(msg.base_mode)
            cmode = int(msg.custom_mode)
            self.base_mode = bmode
            self.custom_mode = cmode
            self.armed = bool(bmode & SAFETY_ARMED_FLAG)
            self.px4_main_mode = (cmode >> 16) & 0xFF
            self.px4_sub_mode = (cmode >> 24) & 0xFF
            self.system_status = int(msg.system_status)
            return True

        self.last_any_msg_mono = now_mono

        if mtype == "EXTENDED_SYS_STATE":
            self.landed_state = int(msg.landed_state)
        elif mtype == "HOME_POSITION":
            lat = float(msg.latitude) * 1e-7
            lon = float(msg.longitude) * 1e-7
            alt_m = float(msg.altitude) * 1e-3
            if (
                math.isfinite(lat)
                and math.isfinite(lon)
                and math.isfinite(alt_m)
                and (lat != 0.0 or lon != 0.0)
            ):
                self.home = HomeReference(lat, lon, alt_m)
        elif mtype == "GPS_RAW_INT":
            self.gps_fix_type = int(msg.fix_type)
            sats = int(msg.satellites_visible)
            self.satellites_visible = None if sats == 255 else sats
            eph = int(msg.eph)
            self.gps_hdop = None if eph == 65535 else eph / 100.0
            h_acc = getattr(msg, "h_acc", None)
            self.gps_h_acc_m = (float(h_acc) / 1000.0) if h_acc is not None else None
        elif mtype == "GLOBAL_POSITION_INT":
            self.gpos_lat_deg = float(msg.lat) * 1e-7
            self.gpos_lon_deg = float(msg.lon) * 1e-7
            self.rel_alt_m = float(msg.relative_alt) * 1e-3
        elif mtype == "LOCAL_POSITION_NED":
            self.local_x_m = float(msg.x)
            self.local_y_m = float(msg.y)
            self.local_z_m = float(msg.z)
            self.local_speed_horiz_mps = math.hypot(float(msg.vx), float(msg.vy))
        elif mtype == "SYS_STATUS":
            health = int(msg.onboard_control_sensors_health)
            self.sys_sensors_health = health
            self.prearm_check_ok = bool(health & PREARM_CHECK_BIT)
        elif mtype == "ESTIMATOR_STATUS":
            self.est_vel_ratio = _finite_or_none(msg.vel_ratio)
            self.est_pos_horiz_ratio = _finite_or_none(msg.pos_horiz_ratio)
            self.est_pos_vert_ratio = _finite_or_none(msg.pos_vert_ratio)
            self.est_mag_ratio = _finite_or_none(msg.mag_ratio)
        elif mtype == "MISSION_CURRENT":
            self.mission_current_seq = int(msg.seq)
        elif mtype == "MISSION_ITEM_REACHED":
            self.mission_last_reached_seq = int(msg.seq)
        elif mtype == "STATUSTEXT":
            raw_text = msg.text
            if isinstance(raw_text, bytes):
                raw_text = raw_text.decode("utf-8", errors="replace")
            text = str(raw_text).rstrip("\x00 ").strip()
            if text:
                self.statustexts.append(
                    {
                        "utc": datetime.now(timezone.utc).isoformat(),
                        "severity": int(msg.severity),
                        "text": text,
                    }
                )
        return True


def _msg_src_system(msg: Any) -> int | None:
    if hasattr(msg, "get_srcSystem"):
        val = msg.get_srcSystem()
        return int(val) if val is not None else None
    return None


def _msg_src_component(msg: Any) -> int | None:
    if hasattr(msg, "get_srcComponent"):
        val = msg.get_srcComponent()
        return int(val) if val is not None else None
    return None


def _is_from_target_system(msg: Any, expected_sys_id: int | None) -> bool:
    if expected_sys_id is None:
        return True
    src_sys = _msg_src_system(msg)
    return src_sys is None or src_sys == expected_sys_id


def _is_expected_target_gcs(msg: Any) -> bool:
    target_sys = getattr(msg, "target_system", None)
    if target_sys is not None and int(target_sys) not in (0, GCS_SYSTEM_ID):
        return False
    return True


def _finite_or_none(val: Any) -> float | None:
    try:
        fval = float(val)
    except (TypeError, ValueError):
        return None
    return fval if math.isfinite(fval) else None


def offset_local_ned_to_wgs84(
    home: HomeReference, north_m: float, east_m: float
) -> tuple[float, float]:
    """Offset home WGS-84 coordinates by local North/East meters."""
    d_lat = (north_m / EARTH_RADIUS_M) * (180.0 / math.pi)
    cos_lat = math.cos(math.radians(home.latitude_deg))
    if abs(cos_lat) < 1e-6:
        raise MissionRunnerError("Home latitude is too close to pole for tangent offset.")
    d_lon = (east_m / (EARTH_RADIUS_M * cos_lat)) * (180.0 / math.pi)
    return home.latitude_deg + d_lat, home.longitude_deg + d_lon


def build_normal_box_mission(
    home: HomeReference, profile: MissionProfileConfig
) -> list[MissionItemSpec]:
    """Build MAV_FRAME_GLOBAL_RELATIVE_ALT_INT mission items verified for PX4.

    Per PX4 ``mavlink_command_params.hpp`` and ``FeasibilityChecker::checkTakeoff``:
    - Item 0 is ``MAV_CMD_NAV_TAKEOFF`` with unused params p1-p3 set to NaN.
    - Subsequent waypoints use ``MAV_CMD_NAV_WAYPOINT`` with ``p3 = NaN``
      and ``p4 = NaN`` (preserve multicopter heading cleanly).
    - Multiple laps are unrolled sequentially so ``MISSION_CURRENT.seq`` advances monotonically.
    - Final two items stabilize hover over home and perform ``MAV_CMD_NAV_LAND``.
    """
    home_lat_int = int(round(home.latitude_deg * 1e7))
    home_lon_int = int(round(home.longitude_deg * 1e7))
    alt = float(profile.altitude_agl_m)
    acc_r = float(profile.waypoint_acceptance_radius_m)

    items: list[MissionItemSpec] = []

    def _add_item(
        *,
        command: int,
        lat_int: int,
        lon_int: int,
        alt_rel_m: float,
        param1: float,
        param2: float,
        param3: float,
        param4: float,
        description: str,
    ) -> None:
        items.append(
            MissionItemSpec(
                seq=len(items),
                command=command,
                frame=MAV.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT,
                lat_int=lat_int,
                lon_int=lon_int,
                alt_rel_m=alt_rel_m,
                param1=param1,
                param2=param2,
                param3=param3,
                param4=param4,
                description=description,
            )
        )

    _add_item(
        command=MAV.MAV_CMD_NAV_TAKEOFF,
        lat_int=home_lat_int,
        lon_int=home_lon_int,
        alt_rel_m=alt,
        param1=math.nan,
        param2=math.nan,
        param3=math.nan,
        param4=math.nan,
        description=f"Takeoff at home to {alt:.1f} m AGL",
    )

    _add_item(
        command=MAV.MAV_CMD_NAV_WAYPOINT,
        lat_int=home_lat_int,
        lon_int=home_lon_int,
        alt_rel_m=alt,
        param1=float(profile.post_takeoff_hover_s),
        param2=acc_r,
        param3=math.nan,
        param4=math.nan,
        description=f"Post-takeoff hover ({profile.post_takeoff_hover_s:.0f} s)",
    )

    box_corners_ne = (
        ("North", profile.box_size_m, 0.0),
        ("North-East", profile.box_size_m, profile.box_size_m),
        ("East", 0.0, profile.box_size_m),
        ("Home-Corner", 0.0, 0.0),
    )
    for lap_idx in range(1, profile.laps + 1):
        for label, north_m, east_m in box_corners_ne:
            lat_deg, lon_deg = offset_local_ned_to_wgs84(home, north_m, east_m)
            _add_item(
                command=MAV.MAV_CMD_NAV_WAYPOINT,
                lat_int=int(round(lat_deg * 1e7)),
                lon_int=int(round(lon_deg * 1e7)),
                alt_rel_m=alt,
                param1=float(profile.corner_hold_s),
                param2=acc_r,
                param3=math.nan,
                param4=math.nan,
                description=f"Lap {lap_idx}/{profile.laps} corner {label} ({north_m:.0f}N, {east_m:.0f}E)",
            )

    _add_item(
        command=MAV.MAV_CMD_NAV_WAYPOINT,
        lat_int=home_lat_int,
        lon_int=home_lon_int,
        alt_rel_m=alt,
        param1=float(profile.pre_land_hover_s),
        param2=acc_r,
        param3=math.nan,
        param4=math.nan,
        description=f"Pre-land return hover at home ({profile.pre_land_hover_s:.0f} s)",
    )

    _add_item(
        command=MAV.MAV_CMD_NAV_LAND,
        lat_int=home_lat_int,
        lon_int=home_lon_int,
        alt_rel_m=0.0,
        param1=0.0,
        param2=0.0,
        param3=math.nan,
        param4=math.nan,
        description="Land vertically at home",
    )

    return items


class GcsHeartbeatTransmitter:
    """Rate-limited 1 Hz MAVLink GCS heartbeat sender."""

    def __init__(
        self,
        conn: MavlinkConnectionProtocol,
        interval_s: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._conn = conn
        self._interval_s = interval_s
        self._clock = clock
        self._last_sent_mono: float | None = None
        self.sent_count: int = 0

    def maybe_send(self, *, force: bool = False) -> bool:
        now = self._clock()
        if (
            not force
            and self._last_sent_mono is not None
            and (now - self._last_sent_mono) < self._interval_s
        ):
            return False
        self._conn.mav.heartbeat_send(
            MAV.MAV_TYPE_GCS,
            MAV.MAV_AUTOPILOT_INVALID,
            0,
            0,
            MAV.MAV_STATE_ACTIVE,
        )
        self._last_sent_mono = now
        self.sent_count += 1
        return True

    @property
    def last_sent_mono(self) -> float | None:
        return self._last_sent_mono


def _drain_nonblocking(
    conn: MavlinkConnectionProtocol,
    state: VehicleStateTracker,
    *,
    clock: Callable[[], float] = time.monotonic,
    max_batch: int = 500,
) -> list[Any]:
    """Drain queued MAVLink packets without blocking so high-rate streams stay fresh."""
    collected: list[Any] = []
    for _ in range(max_batch):
        # Omit timeout=0.0 so pymavlink's recv_match() does not short-circuit on time.time() jitter.
        msg = conn.recv_match(blocking=False)
        if msg is None:
            break
        now = clock()
        state.update(msg, now)
        collected.append(msg)
    return collected


def drain_and_pump_backlog(
    conn: MavlinkConnectionProtocol,
    state: VehicleStateTracker,
    gcs_tx: GcsHeartbeatTransmitter,
    *,
    clock: Callable[[], float] = time.monotonic,
    batch_size: int = 500,
    max_duration_s: float = 0.5,
    max_total_packets: int = 5000,
) -> tuple[list[Any], bool]:
    """Drain queued MAVLink packets repeatedly while servicing 1 Hz GCS heartbeats.

    Drains in batches up to ``batch_size`` so telemetry bursts cannot starve
    heartbeat transmission, stopping cleanly when the socket queue is emptied
    or when the bounded processing window (``max_duration_s`` /
    ``max_total_packets``) is reached. Returns ``(messages, queue_emptied)``.
    """
    drained: list[Any] = []
    start_mono = clock()
    while len(drained) < max_total_packets:
        gcs_tx.maybe_send()
        remaining = max_total_packets - len(drained)
        step_cap = min(batch_size, remaining)
        batch = _drain_nonblocking(conn, state, clock=clock, max_batch=step_cap)
        drained.extend(batch)
        gcs_tx.maybe_send()
        if len(batch) < step_cap:
            return drained, True
        if (clock() - start_mono) >= max_duration_s:
            return drained, False
    return drained, False


def _pump_connection(
    conn: MavlinkConnectionProtocol,
    state: VehicleStateTracker,
    gcs_tx: GcsHeartbeatTransmitter,
    *,
    clock: Callable[[], float] = time.monotonic,
    block_timeout_s: float = 0.2,
    max_batch: int = 500,
) -> tuple[list[Any], float]:
    """Maintain 1 Hz GCS heartbeat, drain queued packets, or wait briefly if idle."""
    gcs_tx.maybe_send()
    msgs = _drain_nonblocking(conn, state, clock=clock, max_batch=max_batch)
    if not msgs and block_timeout_s > 0.0:
        first = conn.recv_match(blocking=True, timeout=block_timeout_s)
        if first is not None:
            state.update(first, clock())
            msgs.append(first)
            msgs.extend(_drain_nonblocking(conn, state, clock=clock, max_batch=max_batch - 1))
    gcs_tx.maybe_send()
    return msgs, clock()


def evaluate_preflight_state(
    state: VehicleStateTracker,
    safety: SafetyConfig,
    now_mono: float,
    gcs_tx: GcsHeartbeatTransmitter,
) -> tuple[bool, dict[str, Any], list[str]]:
    """Evaluate all safety gates required prior to mission upload/arming."""
    failures: list[str] = []
    checks: dict[str, Any] = {}

    hb_fresh = (
        state.last_heartbeat_mono is not None
        and (now_mono - state.last_heartbeat_mono) <= safety.telemetry_stale_warn_s
    )
    checks["vehicle_connection_and_heartbeat"] = hb_fresh
    if not hb_fresh or state.target_system is None:
        failures.append("No fresh PX4 autopilot HEARTBEAT received.")

    gcs_fresh = (
        gcs_tx.last_sent_mono is not None
        and gcs_tx.sent_count >= 1
        and (now_mono - gcs_tx.last_sent_mono) <= safety.heartbeat_interval_s * 1.5
    )
    checks["gcs_heartbeat_transmitting"] = gcs_fresh
    if not gcs_fresh:
        failures.append("GCS 1 Hz heartbeat is not actively transmitting.")

    on_ground_disarmed = (
        state.armed is False
        and state.landed_state == MAV.MAV_LANDED_STATE_ON_GROUND
    )
    checks["disarmed_on_ground"] = on_ground_disarmed
    if not on_ground_disarmed:
        failures.append(
            f"Vehicle must be disarmed and on ground (armed={state.armed}, landed_state={state.landed_state})."
        )

    home_ok = state.home is not None
    checks["home_position_valid"] = home_ok
    if not home_ok:
        failures.append("HOME_POSITION has not been received or is uninitialized.")

    gps_fix_ok = state.gps_fix_type is not None and state.gps_fix_type >= safety.min_gps_fix_type
    sats_ok = state.satellites_visible is not None and state.satellites_visible >= safety.min_satellites
    hdop_ok = state.gps_hdop is not None and state.gps_hdop <= safety.max_hdop
    h_acc_ok = state.gps_h_acc_m is not None and state.gps_h_acc_m <= safety.max_h_acc_m
    gps_ok = gps_fix_ok and sats_ok and hdop_ok and h_acc_ok
    checks["gps_ready"] = gps_ok
    if not gps_ok:
        failures.append(
            f"GPS gate failed (fix={state.gps_fix_type}, sats={state.satellites_visible}, "
            f"hdop={state.gps_hdop}, h_acc_m={state.gps_h_acc_m})."
        )

    ratios = (
        state.est_vel_ratio,
        state.est_pos_horiz_ratio,
        state.est_pos_vert_ratio,
        state.est_mag_ratio,
    )
    est_present = all(r is not None for r in ratios)
    est_ok = est_present and all(r <= safety.max_estimator_ratio for r in ratios if r is not None)
    checks["estimator_healthy"] = est_ok
    if not est_ok:
        failures.append(
            f"ESTIMATOR_STATUS gate failed (vel={state.est_vel_ratio}, "
            f"horiz={state.est_pos_horiz_ratio}, vert={state.est_pos_vert_ratio}, mag={state.est_mag_ratio})."
        )

    prearm_ok = state.prearm_check_ok is True
    checks["px4_prearm_check"] = prearm_ok
    if not prearm_ok:
        failures.append(
            "PX4 SYS_STATUS MAV_SYS_STATUS_PREARM_CHECK bit is not healthy/ready."
        )

    return len(failures) == 0, checks, failures


def wait_for_preflight_ready(
    conn: MavlinkConnectionProtocol,
    state: VehicleStateTracker,
    gcs_tx: GcsHeartbeatTransmitter,
    safety: SafetyConfig,
    *,
    timeout_s: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Pump telemetry and 1 Hz GCS heartbeats until all preflight gates pass."""
    wait_window = safety.preflight_wait_s if timeout_s is None else timeout_s
    deadline = clock() + wait_window
    first_pass = True

    while True:
        msgs, now = _pump_connection(
            conn,
            state,
            gcs_tx,
            clock=clock,
            block_timeout_s=0.0 if first_pass else 0.2,
        )
        first_pass = False
        passed, checks, failures = evaluate_preflight_state(state, safety, now, gcs_tx)
        if passed:
            return checks
        if now >= deadline:
            raise PreflightCheckError("; ".join(failures))
        if not msgs:
            sleeper(0.05)


def _spawn_prompt_reader(
    prompt: str,
    callback: Callable[[str], bool] | None = None,
) -> queue.Queue[tuple[str, Any]]:
    """Run blocking prompt/callback on a daemon thread so heartbeats never stall."""
    result_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)

    def _worker() -> None:
        try:
            if callback is not None:
                ans = callback(prompt)
            else:
                ans = input(prompt)
            result_queue.put(("ok", ans))
        except EOFError:
            result_queue.put(("ok", False))
        except Exception as err:
            result_queue.put(("err", err))

    threading.Thread(
        target=_worker, name="navguard-prompt-reader", daemon=True
    ).start()
    return result_queue


def await_operator_confirmation(
    conn: MavlinkConnectionProtocol,
    state: VehicleStateTracker,
    gcs_tx: GcsHeartbeatTransmitter,
    prompt: str,
    *,
    confirm_callback: Callable[[str], bool] | None = None,
    poll_interval_s: float = 0.1,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
) -> bool:
    """Wait for operator confirmation while continuously sending 1 Hz GCS heartbeats."""
    wrapped_cb = (
        confirm_callback
        if confirm_callback is not None
        else (lambda p: input(p).strip() == "ARM")
    )
    result_queue = _spawn_prompt_reader(prompt, callback=wrapped_cb)

    while True:
        _pump_connection(conn, state, gcs_tx, clock=clock, block_timeout_s=poll_interval_s)
        try:
            kind, payload = result_queue.get_nowait()
        except queue.Empty:
            sleeper(0.01)
            continue
        if kind == "err":
            raise payload
        drain_and_pump_backlog(conn, state, gcs_tx, clock=clock)
        return bool(payload)


def _is_matching_mission_ack(msg: Any, expected_sys_id: int) -> bool:
    if msg.get_type() != "MISSION_ACK":
        return False
    if not _is_from_target_system(msg, expected_sys_id):
        return False
    mtype = getattr(msg, "mission_type", MAV.MAV_MISSION_TYPE_MISSION)
    if mtype != MAV.MAV_MISSION_TYPE_MISSION:
        return False
    return _is_expected_target_gcs(msg)


def _is_matching_mission_request(msg: Any, expected_sys_id: int) -> bool:
    if msg.get_type() not in ("MISSION_REQUEST_INT", "MISSION_REQUEST"):
        return False
    if not _is_from_target_system(msg, expected_sys_id):
        return False
    mtype = getattr(msg, "mission_type", MAV.MAV_MISSION_TYPE_MISSION)
    if mtype != MAV.MAV_MISSION_TYPE_MISSION:
        return False
    return _is_expected_target_gcs(msg)


def upload_mission_int(
    conn: MavlinkConnectionProtocol,
    state: VehicleStateTracker,
    gcs_tx: GcsHeartbeatTransmitter,
    items: list[MissionItemSpec],
    safety: SafetyConfig,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Upload mission via MAVLink 2 MISSION_ITEM_INT handshake with stale-ACK protection."""
    if state.target_system is None or state.target_component is None:
        raise MissionUploadError("Target PX4 system/component unknown.")
    if not items:
        raise MissionUploadError("Cannot upload empty mission.")

    sys_id = state.target_system
    comp_id = state.target_component

    # Flush any buffered stale MISSION_ACK / MISSION_REQUEST packets prior to clear.
    drain_and_pump_backlog(conn, state, gcs_tx, clock=clock)

    # 1. Clear previous mission cleanly.
    conn.mav.mission_clear_all_send(sys_id, comp_id, MAV.MAV_MISSION_TYPE_MISSION)
    clear_deadline = clock() + safety.command_ack_timeout_s
    while True:
        msgs, now = _pump_connection(conn, state, gcs_tx, clock=clock, block_timeout_s=0.2)
        cleared = False
        for msg in msgs:
            if _is_matching_mission_ack(msg, sys_id):
                ack_type = int(msg.type)
                if ack_type != 0:
                    name = MISSION_RESULT_NAMES.get(ack_type, str(ack_type))
                    raise MissionUploadError(f"MISSION_CLEAR_ALL rejected: {name}")
                cleared = True
                break
        if cleared:
            break
        if now >= clear_deadline:
            raise MissionUploadError("Timed out waiting for MISSION_CLEAR_ALL ACK.")

    # Flush again before initiating upload count handshake.
    drain_and_pump_backlog(conn, state, gcs_tx, clock=clock)

    # 2. Send mission count and fulfill MISSION_REQUEST_INT sequence.
    conn.mav.mission_count_send(sys_id, comp_id, len(items), MAV.MAV_MISSION_TYPE_MISSION)
    upload_deadline = clock() + safety.mission_upload_timeout_s
    sent_seqs: set[int] = set()

    while True:
        msgs, now = _pump_connection(conn, state, gcs_tx, clock=clock, block_timeout_s=0.2)
        for msg in msgs:
            if _is_matching_mission_request(msg, sys_id):
                req_seq = int(msg.seq)
                if not (0 <= req_seq < len(items)):
                    raise MissionUploadError(
                        f"PX4 requested out-of-range mission seq={req_seq} (len={len(items)})."
                    )
                item = items[req_seq]
                conn.mav.mission_item_int_send(
                    sys_id,
                    comp_id,
                    item.seq,
                    item.frame,
                    item.command,
                    1 if item.seq == 0 else 0,
                    item.autocontinue,
                    item.param1,
                    item.param2,
                    item.param3,
                    item.param4,
                    item.lat_int,
                    item.lon_int,
                    item.alt_rel_m,
                    MAV.MAV_MISSION_TYPE_MISSION,
                )
                sent_seqs.add(req_seq)
            elif _is_matching_mission_ack(msg, sys_id):
                ack_type = int(msg.type)
                if ack_type != 0:
                    name = MISSION_RESULT_NAMES.get(ack_type, str(ack_type))
                    raise MissionUploadError(f"Mission upload rejected by PX4: {name}")
                if len(sent_seqs) != len(items):
                    raise MissionUploadError(
                        f"PX4 sent MISSION_ACK before all items uploaded ({len(sent_seqs)}/{len(items)})."
                    )
                return
        if now >= upload_deadline:
            raise MissionUploadError(
                f"Mission upload timed out ({len(sent_seqs)}/{len(items)} items sent)."
            )


def send_command_and_wait_ack(
    conn: MavlinkConnectionProtocol,
    state: VehicleStateTracker,
    gcs_tx: GcsHeartbeatTransmitter,
    command_id: int,
    params: tuple[float, float, float, float, float, float, float],
    timeout_s: float,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Drain stale ACKs, send COMMAND_LONG once, and await matching COMMAND_ACK."""
    if state.target_system is None or state.target_component is None:
        raise MissionRunnerError("Cannot send command without target PX4 system/component.")

    drain_and_pump_backlog(conn, state, gcs_tx, clock=clock)

    conn.mav.command_long_send(
        state.target_system,
        state.target_component,
        command_id,
        0,
        *params,
    )
    deadline = clock() + timeout_s
    while True:
        gcs_tx.maybe_send()
        msg = conn.recv_match(blocking=False)
        if msg is None:
            msg = conn.recv_match(blocking=True, timeout=0.2)
        now = clock()
        if msg is not None:
            state.update(msg, now)
            if (
                msg.get_type() == "COMMAND_ACK"
                and _is_from_target_system(msg, state.target_system)
                and _is_expected_target_gcs(msg)
                and int(msg.command) == int(command_id)
            ):
                res = int(msg.result)
                if res == MAV_RESULT_IN_PROGRESS:
                    continue
                return res
            continue
        if now >= deadline:
            raise CommandAckTimeoutError(
                f"Timed out after {timeout_s:.1f}s waiting for COMMAND_ACK (cmd={command_id})."
            )


def revert_to_safe_loiter(
    conn: MavlinkConnectionProtocol,
    state: VehicleStateTracker,
    gcs_tx: GcsHeartbeatTransmitter,
    safety: SafetyConfig,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[bool, str]:
    """Safely switch a disarmed vehicle out of AUTO.MISSION into AUTO.LOITER and verify."""
    try:
        ack = send_command_and_wait_ack(
            conn,
            state,
            gcs_tx,
            MAV.MAV_CMD_DO_SET_MODE,
            (
                float(MAV_MODE_FLAG_CUSTOM_MODE_ENABLED),
                float(PX4_CUSTOM_MAIN_MODE_AUTO),
                float(PX4_CUSTOM_SUB_MODE_AUTO_LOITER),
                0.0,
                0.0,
                0.0,
                0.0,
            ),
            timeout_s=min(3.0, safety.command_ack_timeout_s),
            clock=clock,
        )
    except Exception as err:
        return False, f"Failed to send AUTO.LOITER revert command ({err})."

    if ack != MAV_RESULT_ACCEPTED:
        return False, f"PX4 rejected AUTO.LOITER revert command (result={ack})."

    confirm_deadline = clock() + safety.state_confirm_wait_s
    while True:
        _pump_connection(conn, state, gcs_tx, clock=clock, block_timeout_s=0.2)
        drain_and_pump_backlog(conn, state, gcs_tx, clock=clock)
        if state.armed is True:
            return (
                False,
                f"Vehicle became armed during AUTO.LOITER revert (armed=True, "
                f"main={state.px4_main_mode}, sub={state.px4_sub_mode}).",
            )
        if (
            state.armed is False
            and state.px4_main_mode == PX4_CUSTOM_MAIN_MODE_AUTO
            and state.px4_sub_mode == PX4_CUSTOM_SUB_MODE_AUTO_LOITER
        ):
            return True, "Confirmed disarmed and reverted mode to AUTO.LOITER."
        if clock() >= confirm_deadline:
            return (
                False,
                f"Mode revert ACK accepted but resulting HEARTBEAT unconfirmed "
                f"(armed={state.armed}, main={state.px4_main_mode}, sub={state.px4_sub_mode}).",
            )


def trigger_conservative_abort(
    conn: MavlinkConnectionProtocol,
    state: VehicleStateTracker,
    gcs_tx: GcsHeartbeatTransmitter,
    safety: SafetyConfig,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Issue a single conservative recovery command (RTL or LAND); fallback RTL->LAND if denied."""
    primary_cmd = (
        MAV.MAV_CMD_NAV_RETURN_TO_LAUNCH
        if safety.abort_action == "rtl"
        else MAV.MAV_CMD_NAV_LAND
    )
    fallback_cmd = MAV.MAV_CMD_NAV_LAND if primary_cmd != MAV.MAV_CMD_NAV_LAND else None
    last_err = "denied"

    for cmd_id, label in ((primary_cmd, safety.abort_action.upper()), (fallback_cmd, "LAND")):
        if cmd_id is None:
            continue
        try:
            ack = send_command_and_wait_ack(
                conn,
                state,
                gcs_tx,
                cmd_id,
                (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
                timeout_s=min(3.0, safety.command_ack_timeout_s),
                clock=clock,
            )
            if ack == MAV_RESULT_ACCEPTED:
                return f"Triggered recovery command: {label} (ACK=ACCEPTED)."
            last_err = f"ACK result={ack}"
        except Exception as err:
            last_err = str(err)
            continue
    return f"Best-effort recovery attempted without confirmed ACK ({last_err})."


def _wait_for_recovery_intervention_or_disarm(
    conn: MavlinkConnectionProtocol,
    state: VehicleStateTracker,
    gcs_tx: GcsHeartbeatTransmitter,
    safety: SafetyConfig,
    notes: list[str],
    *,
    intervention_callback: Callable[[str], bool] | None,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
    progress_callback: Callable[[str], None] | None = None,
) -> tuple[str, bool]:
    """Keep 1 Hz GCS heartbeats alive past recovery timeout while telemetry is live.

    Returns ``("disarmed", True)``, ``("comms_lost", False)``, ``("continue", False)``
    (extend recovery wait), or ``("released", False)`` (operator took over).
    """
    alert = (
        f"ALERT: Recovery monitoring reached {safety.recovery_timeout_s:.1f} s while vehicle telemetry "
        f"remains live (armed={state.armed}, landed_state={state.landed_state}). "
        "Continuing 1 Hz GCS heartbeats and monitoring; refusing silent exit while vehicle may be airborne.\n"
        "Type 'RELEASE' ONLY after manual takeover/safe verification (anything else extends recovery monitoring): "
    )
    if progress_callback is not None:
        progress_callback(alert.splitlines()[0])

    wrapped_cb = (
        intervention_callback
        if intervention_callback is not None
        else (lambda p: input(p).strip().upper() == "RELEASE")
    )
    result_queue = _spawn_prompt_reader(alert, callback=wrapped_cb)

    while True:
        _msgs, now = _pump_connection(conn, state, gcs_tx, clock=clock, block_timeout_s=0.1)
        if (
            state.armed is False
            and state.landed_state == MAV.MAV_LANDED_STATE_ON_GROUND
            and state.last_heartbeat_mono is not None
            and (now - state.last_heartbeat_mono) <= safety.telemetry_stale_warn_s
        ):
            notes.append("Verified vehicle landed on ground and disarmed during extended recovery wait.")
            return "disarmed", True

        if state.last_heartbeat_mono is not None and (now - state.last_heartbeat_mono) > safety.telemetry_stale_abort_s:
            notes.append(
                f"Telemetry lost during extended recovery wait (heartbeat stale "
                f"{now - state.last_heartbeat_mono:.1f} s); landing/disarm not telemetry-verified."
            )
            return "comms_lost", False

        try:
            kind, payload = result_queue.get_nowait()
        except queue.Empty:
            sleeper(0.01)
            continue
        if kind == "err":
            notes.append(f"Operator intervention prompt error ({payload}); extending recovery monitoring.")
            return "continue", False
        if bool(payload):
            notes.append(
                "Operator explicitly acknowledged recovery timeout and released connection "
                "while vehicle telemetry remained live; landing/disarm not verified."
            )
            return "released", False
        notes.append("Operator requested continued recovery monitoring.")
        return "continue", False


def monitor_recovery_until_disarm(
    conn: MavlinkConnectionProtocol,
    state: VehicleStateTracker,
    gcs_tx: GcsHeartbeatTransmitter,
    safety: SafetyConfig,
    *,
    issue_recovery_command: bool = True,
    comms_already_lost: bool = False,
    require_intervention_on_timeout: bool = False,
    intervention_callback: Callable[[str], bool] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
    progress_callback: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Maintain 1 Hz GCS heartbeats and monitor vehicle recovery until landed and disarmed.

    For communication-loss aborts, tries a short recovery listen window conservatively
    without ever falsely claiming telemetry-verified touchdown if link remains dead.
    If ``require_intervention_on_timeout`` is True and telemetry remains alive past
    ``recovery_timeout_s``, refuses silent exit and requires explicit operator intervention
    or confirmed landed+disarmed state.
    """
    notes: list[str] = []
    if issue_recovery_command:
        notes.append(trigger_conservative_abort(conn, state, gcs_tx, safety, clock=clock))

    start_mono = clock()
    timeout_limit = (
        safety.comms_loss_recovery_wait_s if comms_already_lost else safety.recovery_timeout_s
    )
    deadline = start_mono + timeout_limit

    while True:
        _msgs, now = _pump_connection(conn, state, gcs_tx, clock=clock, block_timeout_s=0.2)
        if (
            state.armed is False
            and state.landed_state == MAV.MAV_LANDED_STATE_ON_GROUND
            and state.last_heartbeat_mono is not None
            and (now - state.last_heartbeat_mono) <= safety.telemetry_stale_warn_s
        ):
            notes.append("Verified vehicle landed on ground and disarmed via live telemetry.")
            return True, " ".join(notes)

        if comms_already_lost:
            if (
                state.last_heartbeat_mono is not None
                and (now - state.last_heartbeat_mono) <= safety.telemetry_stale_warn_s
            ):
                comms_already_lost = False
                deadline = max(deadline, start_mono + safety.recovery_timeout_s)
                if progress_callback is not None:
                    progress_callback("[RECOVERY] Autopilot telemetry restored; monitoring descent to disarm.")
            elif now >= deadline:
                notes.append(
                    "Telemetry unavailable during communication-loss abort; "
                    "landing/disarm not telemetry-verified (PX4 onboard RTL/LAND failsafe expected)."
                )
                return False, " ".join(notes)
            continue

        if state.last_heartbeat_mono is not None:
            hb_age = now - state.last_heartbeat_mono
            if hb_age > safety.telemetry_stale_abort_s:
                notes.append(
                    f"Telemetry lost during recovery (heartbeat stale {hb_age:.1f} s); "
                    "landing/disarm not telemetry-verified."
                )
                return False, " ".join(notes)

        if now >= deadline:
            if require_intervention_on_timeout or intervention_callback is not None:
                outcome, verified = _wait_for_recovery_intervention_or_disarm(
                    conn,
                    state,
                    gcs_tx,
                    safety,
                    notes,
                    intervention_callback=intervention_callback,
                    clock=clock,
                    sleeper=sleeper,
                    progress_callback=progress_callback,
                )
                if outcome == "continue":
                    deadline = clock() + safety.recovery_timeout_s
                    continue
                return verified, " ".join(notes)
            notes.append(
                f"Recovery monitoring timed out after {safety.recovery_timeout_s:.1f} s; "
                f"vehicle state unconfirmed (armed={state.armed}, landed_state={state.landed_state})."
            )
            return False, " ".join(notes)


def monitor_mission_until_disarm(
    conn: MavlinkConnectionProtocol,
    state: VehicleStateTracker,
    gcs_tx: GcsHeartbeatTransmitter,
    profile: MissionProfileConfig,
    safety: SafetyConfig,
    total_items: int,
    *,
    require_intervention_on_timeout: bool = False,
    intervention_callback: Callable[[str], bool] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
    progress_callback: Callable[[str], None] | None = None,
) -> tuple[str, str | None, str | None, bool]:
    """Monitor flight until nominal completion or conservative abort + recovery."""
    start_mono = clock()
    seen_armed = bool(state.armed)
    seen_in_air = bool(
        state.landed_state
        in (
            MAV.MAV_LANDED_STATE_IN_AIR,
            MAV.MAV_LANDED_STATE_TAKEOFF,
            MAV.MAV_LANDED_STATE_LANDING,
        )
    )
    stale_warned = False
    last_reported_seq: int | None = None

    while True:
        msgs, now = _pump_connection(conn, state, gcs_tx, clock=clock, block_timeout_s=0.2)
        if msgs:
            stale_warned = False
            for m in msgs:
                if not _is_from_target_system(m, state.target_system):
                    continue
                mtype = m.get_type()
                if mtype == "HEARTBEAT" and getattr(m, "autopilot", None) == MAV.MAV_AUTOPILOT_PX4:
                    if int(m.base_mode) & SAFETY_ARMED_FLAG:
                        seen_armed = True
                elif mtype == "EXTENDED_SYS_STATE" and int(m.landed_state) in (
                    MAV.MAV_LANDED_STATE_IN_AIR,
                    MAV.MAV_LANDED_STATE_TAKEOFF,
                    MAV.MAV_LANDED_STATE_LANDING,
                ):
                    seen_in_air = True

        if state.armed is True:
            seen_armed = True

        if state.landed_state in (
            MAV.MAV_LANDED_STATE_IN_AIR,
            MAV.MAV_LANDED_STATE_TAKEOFF,
            MAV.MAV_LANDED_STATE_LANDING,
        ):
            seen_in_air = True

        # Fail fast if vehicle disarmed on the ground without ever lifting off.
        if (
            seen_armed
            and not seen_in_air
            and state.armed is False
            and state.landed_state == MAV.MAV_LANDED_STATE_ON_GROUND
        ):
            return (
                "ABORTED_DID_NOT_TAKEOFF",
                "Vehicle disarmed on ground without taking off; not retrying automatically.",
                "Confirmed disarmed on ground without liftoff.",
                True,
            )

        if (
            progress_callback is not None
            and state.mission_current_seq is not None
            and state.mission_current_seq != last_reported_seq
        ):
            last_reported_seq = state.mission_current_seq
            alt_str = f"{state.rel_alt_m:.1f}m" if state.rel_alt_m is not None else "n/a"
            progress_callback(
                f"Mission seq {last_reported_seq}/{total_items - 1} | rel_alt={alt_str} | "
                f"main={state.px4_main_mode} sub={state.px4_sub_mode}"
            )

        # Clean nominal completion: tolerant to a dropped MISSION_ITEM_REACHED packet
        # provided MISSION_CURRENT already advanced to final landing item (or reached >= N-2).
        if (
            seen_in_air
            and state.armed is False
            and state.landed_state == MAV.MAV_LANDED_STATE_ON_GROUND
        ):
            reached_end = (
                state.mission_last_reached_seq is not None
                and state.mission_last_reached_seq >= (total_items - 2)
            )
            current_at_land = (
                state.mission_current_seq is not None
                and state.mission_current_seq >= (total_items - 1)
            )
            if reached_end or current_at_land:
                return "COMPLETED_NOMINAL", None, "Verified landing and disarm on ground.", True
            return (
                "ABORTED_EARLY_DISARM",
                f"Vehicle landed and disarmed early (last_reached={state.mission_last_reached_seq}, "
                f"current={state.mission_current_seq}, total={total_items}).",
                "Confirmed early landing and disarm on ground.",
                True,
            )

        # Telemetry staleness check -> conservative comms-loss abort & honest recovery check.
        if state.last_heartbeat_mono is not None:
            hb_age = now - state.last_heartbeat_mono
            if hb_age > safety.telemetry_stale_abort_s:
                verified, rec_note = monitor_recovery_until_disarm(
                    conn,
                    state,
                    gcs_tx,
                    safety,
                    issue_recovery_command=True,
                    comms_already_lost=True,
                    clock=clock,
                    progress_callback=progress_callback,
                )
                return (
                    "ABORTED_COMMS_LOSS",
                    f"Autopilot heartbeat stale for {hb_age:.1f} s (> {safety.telemetry_stale_abort_s:.1f} s).",
                    rec_note,
                    verified,
                )
            if hb_age > safety.telemetry_stale_warn_s and not stale_warned:
                stale_warned = True
                if progress_callback is not None:
                    progress_callback(f"WARNING: Telemetry heartbeat delayed ({hb_age:.1f} s).")

        # Envelope guard: unexpected altitude excursion above safety cap.
        if state.rel_alt_m is not None and state.rel_alt_m > profile.max_altitude_agl_m:
            verified, rec_note = monitor_recovery_until_disarm(
                conn,
                state,
                gcs_tx,
                safety,
                issue_recovery_command=True,
                comms_already_lost=False,
                require_intervention_on_timeout=require_intervention_on_timeout,
                intervention_callback=intervention_callback,
                clock=clock,
                sleeper=sleeper,
                progress_callback=progress_callback,
            )
            return (
                "ABORTED_ALTITUDE_LIMIT",
                f"Relative altitude {state.rel_alt_m:.1f} m exceeded safety cap {profile.max_altitude_agl_m:.1f} m.",
                rec_note,
                verified,
            )

        # Unexpected vehicle mode transition while airborne -> remain connected for recovery!
        if (
            seen_in_air
            and state.armed is True
            and state.px4_main_mode is not None
            and (
                state.px4_main_mode != PX4_CUSTOM_MAIN_MODE_AUTO
                or state.px4_sub_mode
                not in (
                    PX4_CUSTOM_SUB_MODE_AUTO_MISSION,
                    PX4_CUSTOM_SUB_MODE_AUTO_TAKEOFF,
                    PX4_CUSTOM_SUB_MODE_AUTO_LAND,
                    PX4_CUSTOM_SUB_MODE_AUTO_LOITER,
                )
            )
        ):
            reason = (
                f"Unexpected flight mode transition while airborne "
                f"(main={state.px4_main_mode}, sub={state.px4_sub_mode})."
            )
            in_rtl = (
                state.px4_main_mode == PX4_CUSTOM_MAIN_MODE_AUTO
                and state.px4_sub_mode == PX4_CUSTOM_SUB_MODE_AUTO_RTL
            )
            verified, rec_note = monitor_recovery_until_disarm(
                conn,
                state,
                gcs_tx,
                safety,
                issue_recovery_command=not in_rtl,
                comms_already_lost=False,
                require_intervention_on_timeout=require_intervention_on_timeout,
                intervention_callback=intervention_callback,
                clock=clock,
                sleeper=sleeper,
                progress_callback=progress_callback,
            )
            return (
                "ABORTED_VEHICLE_FAILSAFE" if in_rtl else "ABORTED_UNEXPECTED_MODE",
                reason,
                (("PX4 already executing AUTO_RTL. " + rec_note) if in_rtl else rec_note),
                verified,
            )

        # Total mission timeout guard.
        if (now - start_mono) > safety.max_flight_duration_s:
            verified, rec_note = monitor_recovery_until_disarm(
                conn,
                state,
                gcs_tx,
                safety,
                issue_recovery_command=True,
                comms_already_lost=False,
                require_intervention_on_timeout=require_intervention_on_timeout,
                intervention_callback=intervention_callback,
                clock=clock,
                sleeper=sleeper,
                progress_callback=progress_callback,
            )
            return (
                "ABORTED_TIMEOUT",
                f"Flight exceeded max_flight_duration_s={safety.max_flight_duration_s:.1f} s.",
                rec_note,
                verified,
            )


def _hold_ground_settle(
    conn: MavlinkConnectionProtocol,
    state: VehicleStateTracker,
    gcs_tx: GcsHeartbeatTransmitter,
    seconds: float,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Wait while maintaining 1 Hz GCS heartbeat and draining incoming telemetry."""
    if seconds <= 0.0:
        return
    deadline = clock() + seconds
    while True:
        _msgs, now = _pump_connection(conn, state, gcs_tx, clock=clock, block_timeout_s=0.2)
        if now >= deadline:
            return


def _confirm_actual_vehicle_state(
    conn: MavlinkConnectionProtocol,
    state: VehicleStateTracker,
    gcs_tx: GcsHeartbeatTransmitter,
    safety: SafetyConfig,
    *,
    min_heartbeat_mono: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Require a strictly new autopilot HEARTBEAT confirming live armed/landed state."""
    cutoff_hb = min_heartbeat_mono if min_heartbeat_mono is not None else state.last_heartbeat_mono
    deadline = clock() + safety.state_confirm_wait_s
    while True:
        _msgs, now = _pump_connection(conn, state, gcs_tx, clock=clock, block_timeout_s=0.2)
        fresh_hb = state.last_heartbeat_mono is not None and (
            cutoff_hb is None or state.last_heartbeat_mono > cutoff_hb
        )
        if fresh_hb and state.armed is not None and state.landed_state is not None:
            return True
        if now >= deadline:
            return False


def _handle_arm_failure_or_uncertainty(
    conn: MavlinkConnectionProtocol,
    state: VehicleStateTracker,
    gcs_tx: GcsHeartbeatTransmitter,
    profile: MissionProfileConfig,
    safety: SafetyConfig,
    total_items: int,
    initial_reason: str,
    *,
    min_heartbeat_mono: float | None = None,
    abort_status_override: str | None = None,
    require_intervention_on_timeout: bool = False,
    intervention_callback: Callable[[str], bool] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
    progress_callback: Callable[[str], None] | None = None,
) -> tuple[str, str, str, bool]:
    """Inspect vehicle state after ARM reject/timeout/interrupt and recover safely.

    If an AUTO.LOITER revert is attempted and either fails confirmation or observes
    the vehicle arming/airborne/uncertain, control immediately hands over to
    ``monitor_recovery_until_disarm`` rather than closing the GCS connection.
    """
    state_fresh = _confirm_actual_vehicle_state(
        conn,
        state,
        gcs_tx,
        safety,
        min_heartbeat_mono=min_heartbeat_mono,
        clock=clock,
    )

    revert_note: str | None = None
    if state_fresh and state.armed is False and state.landed_state == MAV.MAV_LANDED_STATE_ON_GROUND:
        reverted, revert_note = revert_to_safe_loiter(
            conn, state, gcs_tx, safety, clock=clock
        )
        drain_and_pump_backlog(conn, state, gcs_tx, clock=clock)
        now_after_revert = clock()
        hb_fresh = (
            state.last_heartbeat_mono is not None
            and (now_after_revert - state.last_heartbeat_mono) <= safety.telemetry_stale_warn_s
        )
        if (
            reverted
            and hb_fresh
            and state.armed is False
            and state.landed_state == MAV.MAV_LANDED_STATE_ON_GROUND
        ):
            status = abort_status_override or "ABORTED_ARM_FAILED_DISARMED_SAFE"
            return status, initial_reason, revert_note, True

        # Re-check freshness using post-revert telemetry before deciding recovery path.
        state_fresh = hb_fresh and state.armed is not None and state.landed_state is not None

    # Vehicle actually armed, may be airborne, or LOITER revert left armed/uncertain state -> recover!
    if state.armed is True or (
        state.landed_state is not None and state.landed_state != MAV.MAV_LANDED_STATE_ON_GROUND
    ):
        verified, rec_note = monitor_recovery_until_disarm(
            conn,
            state,
            gcs_tx,
            safety,
            issue_recovery_command=True,
            comms_already_lost=False,
            require_intervention_on_timeout=require_intervention_on_timeout,
            intervention_callback=intervention_callback,
            clock=clock,
            sleeper=sleeper,
            progress_callback=progress_callback,
        )
        prefix = f"{revert_note} " if revert_note else ""
        return (
            abort_status_override or "ABORTED_AFTER_ARM_ANOMALY",
            f"{initial_reason} Vehicle observed armed/airborne; commanded conservative recovery.",
            f"{prefix}{rec_note}",
            verified,
        )

    # Telemetry unavailable or state uncertain (never assume safely disarmed when uncertain or revert failed).
    verified, rec_note = monitor_recovery_until_disarm(
        conn,
        state,
        gcs_tx,
        safety,
        issue_recovery_command=True,
        comms_already_lost=not state_fresh,
        require_intervention_on_timeout=require_intervention_on_timeout,
        intervention_callback=intervention_callback,
        clock=clock,
        sleeper=sleeper,
        progress_callback=progress_callback,
    )
    prefix = f"{revert_note} " if revert_note else ""
    return (
        abort_status_override or "ABORTED_ARM_STATE_UNCERTAIN",
        f"{initial_reason} Vehicle arm state unconfirmed.",
        f"{prefix}{rec_note}",
        verified,
    )


def write_metadata_safely(meta_path: str, payload: dict[str, Any]) -> str:
    """Write run metadata JSON without ever overwriting an existing file."""
    abs_path = os.path.abspath(meta_path)
    if os.path.exists(abs_path):
        raise MissionRunnerError(
            f"Refusing to overwrite existing metadata file: {meta_path}"
        )
    parent = os.path.dirname(abs_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(abs_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, allow_nan=False)
        fh.write("\n")
    return abs_path


def run_mission_workflow(
    *,
    run_id: str,
    mode: str,
    connection_str: str = DEFAULT_GCS_CONNECTION,
    collector_output_path: str | None = None,
    meta_output_path: str | None = None,
    profile: MissionProfileConfig = MissionProfileConfig(),
    safety: SafetyConfig = SafetyConfig(),
    dry_run_home: HomeReference | None = None,
    connection_factory: Callable[[str], MavlinkConnectionProtocol] | None = None,
    confirm_callback: Callable[[str], bool] | None = None,
    recovery_intervention_callback: Callable[[str], bool] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
    log_fn: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Execute dry-run, preflight-only, or operator-confirmed Run workflow."""
    if mode not in ("dry-run", "preflight-only", "execute"):
        raise MissionRunnerError(f"Unsupported mode: {mode!r}")

    resolved_collector_csv = collector_output_path or f"{DEFAULT_DATA_DIR}/{run_id}.csv"
    resolved_meta_path = meta_output_path or f"{DEFAULT_DATA_DIR}/{run_id}.meta.json"
    should_write_meta = meta_output_path is not None or mode == "execute"
    if should_write_meta and os.path.exists(os.path.abspath(resolved_meta_path)):
        raise MissionRunnerError(
            f"Refusing to overwrite existing metadata file: {resolved_meta_path}"
        )

    metadata: dict[str, Any] = {
        "run_id": run_id,
        "mode": mode,
        "status": "INITIALIZED",
        "condition": "normal_nominal",
        "simulator": "PX4 SITL + Gazebo Harmonic",
        "airframe": "gz_x500",
        "schema_version": "integrity_v2.1",
        "connection": connection_str,
        "planned_collector_csv": resolved_collector_csv,
        "planned_profile": asdict(profile),
        "safety_config": asdict(safety),
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "completed_utc": None,
        "preflight_checks": None,
        "home_position": None,
        "mission_item_count": None,
        "mission_items": None,
        "abort_reason": None,
        "recovery_note": None,
        "recovery_verified": None,
        "px4_statustexts": [],
    }

    if mode == "dry-run":
        ref_home = dry_run_home or HomeReference(
            latitude_deg=47.39797106,
            longitude_deg=8.54616374,
            altitude_msl_m=488.0,
        )
        items = build_normal_box_mission(ref_home, profile)
        metadata.update(
            {
                "status": "DRY_RUN",
                "home_position": asdict(ref_home),
                "mission_item_count": len(items),
                "mission_items": [it.to_dict() for it in items],
                "completed_utc": datetime.now(timezone.utc).isoformat(),
            }
        )
        log_fn(f"[DRY-RUN] Built {len(items)} PX4 mission items safely offline.")
        if should_write_meta:
            metadata["metadata_file_written"] = write_metadata_safely(
                resolved_meta_path, metadata
            )
        return metadata

    factory = connection_factory or (
        lambda s: mavutil.mavlink_connection(
            s, source_system=GCS_SYSTEM_ID, source_component=GCS_COMPONENT_ID
        )
    )
    conn = factory(connection_str)
    state = VehicleStateTracker()
    gcs_tx = GcsHeartbeatTransmitter(conn, interval_s=safety.heartbeat_interval_s, clock=clock)
    meta_written = False

    def _finalize_metadata_once() -> None:
        nonlocal meta_written
        metadata["completed_utc"] = metadata["completed_utc"] or datetime.now(timezone.utc).isoformat()
        metadata["px4_statustexts"] = list(state.statustexts or [])
        if should_write_meta and not meta_written:
            metadata["metadata_file_written"] = write_metadata_safely(
                resolved_meta_path, metadata
            )
            meta_written = True

    try:
        # 1. Connect and verify initial autopilot heartbeat.
        gcs_tx.maybe_send(force=True)
        conn_deadline = clock() + safety.connect_timeout_s
        while state.target_system is None:
            _msgs, now = _pump_connection(conn, state, gcs_tx, clock=clock, block_timeout_s=0.2)
            if state.target_system is None and now >= conn_deadline:
                raise PreflightCheckError(
                    f"No PX4 HEARTBEAT received within {safety.connect_timeout_s:.1f} s on {connection_str}."
                )

        # 2. Run strict preflight gates (home, GPS+HDOP+h_acc, estimator, prearm, disarmed on ground).
        checks = wait_for_preflight_ready(
            conn, state, gcs_tx, safety, clock=clock, sleeper=sleeper
        )
        assert state.home is not None
        items = build_normal_box_mission(state.home, profile)
        metadata["preflight_checks"] = checks
        metadata["home_position"] = asdict(state.home)
        metadata["mission_item_count"] = len(items)
        metadata["mission_items"] = [it.to_dict() for it in items]

        if mode == "preflight-only":
            metadata["status"] = "PREFLIGHT_OK"
            _finalize_metadata_once()
            log_fn(
                f"[PREFLIGHT-ONLY] All gates passed for sysid={state.target_system}; "
                "no mission uploaded or armed."
            )
            return metadata

        # 3. Upload mission & verify MAV_MISSION_ACCEPTED.
        upload_mission_int(conn, state, gcs_tx, items, safety, clock=clock)
        log_fn(
            f"[EXECUTE] Uploaded {len(items)} waypoints "
            f"({profile.laps} laps x {profile.box_size_m:.0f} m square at {profile.altitude_agl_m:.1f} m AGL)."
        )

        # 4. Pre-arm ground settle (with collector running in parallel).
        try:
            if profile.pre_arm_ground_settle_s > 0.0:
                log_fn(
                    f"[EXECUTE] Holding {profile.pre_arm_ground_settle_s:.0f} s pre-arm settle..."
                )
                _hold_ground_settle(
                    conn, state, gcs_tx, profile.pre_arm_ground_settle_s, clock=clock
                )

            # 5. Pre-prompt gate check.
            passed, pre_confirm_checks, pre_failures = evaluate_preflight_state(
                state, safety, clock(), gcs_tx
            )
            if not passed:
                raise PreflightCheckError(
                    f"Pre-arm gate failed before confirmation prompt: {'; '.join(pre_failures)}"
                )

            # 6. Non-blocking operator confirmation keeping 1 Hz GCS heartbeat & drain active.
            prompt = (
                f"Ready to switch sysid={state.target_system} to AUTO:MISSION and ARM for {run_id}.\n"
                "Ensure telemetry_collector.py is recording on port 14540.\n"
                "Type 'ARM' to execute flight (anything else aborts safely on ground): "
            )
            confirmed = await_operator_confirmation(
                conn,
                state,
                gcs_tx,
                prompt,
                confirm_callback=confirm_callback,
                clock=clock,
                sleeper=sleeper,
            )
        except KeyboardInterrupt:
            metadata["status"] = "ABORTED_BY_OPERATOR_BEFORE_ARM"
            metadata["abort_reason"] = "Operator interrupted runner prior to arming."
            metadata["recovery_verified"] = True
            _finalize_metadata_once()
            return metadata

        if not confirmed:
            metadata["status"] = "ABORTED_BY_OPERATOR_BEFORE_ARM"
            metadata["abort_reason"] = "Operator declined confirmation prompt prior to arming."
            metadata["recovery_verified"] = True
            _finalize_metadata_once()
            log_fn("[ABORT] Operator cancelled prior to arming; vehicle remains disarmed.")
            return metadata

        # 7. Drain high-rate backlog & REVALIDATE all preflight gates right before COMMAND_LONG!
        _, queue_emptied = drain_and_pump_backlog(conn, state, gcs_tx, clock=clock)
        if not queue_emptied:
            raise PreflightCheckError(
                "Sustained telemetry backlog prevented draining to latest vehicle state before arming."
            )
        passed, post_confirm_checks, post_failures = evaluate_preflight_state(
            state, safety, clock(), gcs_tx
        )
        if not passed:
            raise PreflightCheckError(
                f"Preflight revalidation failed after confirmation: {'; '.join(post_failures)}"
            )
        metadata["preflight_checks"] = post_confirm_checks

        # 8. Switch to AUTO:MISSION (no arm), then issue single ARM attempt (never retry).
        require_intervention = (
            confirm_callback is None or recovery_intervention_callback is not None
        )
        mission_mode_set = False
        arm_attempt_mono: float | None = None
        try:
            mode_ack = send_command_and_wait_ack(
                conn,
                state,
                gcs_tx,
                MAV.MAV_CMD_MISSION_START,
                (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
                timeout_s=safety.command_ack_timeout_s,
                clock=clock,
            )
            if mode_ack != MAV_RESULT_ACCEPTED:
                raise FlightAbortError(
                    f"PX4 rejected MAV_CMD_MISSION_START with result={mode_ack}; not arming."
                )
            mission_mode_set = True
            drain_and_pump_backlog(conn, state, gcs_tx, clock=clock)
            arm_attempt_mono = clock()

            arm_ack = send_command_and_wait_ack(
                conn,
                state,
                gcs_tx,
                MAV.MAV_CMD_COMPONENT_ARM_DISARM,
                (1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
                timeout_s=safety.command_ack_timeout_s,
                clock=clock,
            )
            if arm_ack != MAV_RESULT_ACCEPTED:
                raise FlightAbortError(
                    f"PX4 rejected arming (result={arm_ack}); refusing automatic retry."
                )
        except (FlightAbortError, MissionRunnerError) as cmd_err:
            if not mission_mode_set:
                reverted, rev_note = revert_to_safe_loiter(
                    conn, state, gcs_tx, safety, clock=clock
                )
                if not reverted and (
                    state.armed is True
                    or (
                        state.landed_state is not None
                        and state.landed_state != MAV.MAV_LANDED_STATE_ON_GROUND
                    )
                ):
                    st, ab_reason, rec_note, rec_ver = _handle_arm_failure_or_uncertainty(
                        conn,
                        state,
                        gcs_tx,
                        profile,
                        safety,
                        len(items),
                        str(cmd_err),
                        require_intervention_on_timeout=require_intervention,
                        intervention_callback=recovery_intervention_callback,
                        clock=clock,
                        sleeper=sleeper,
                        progress_callback=log_fn,
                    )
                    metadata["status"] = st
                    metadata["abort_reason"] = ab_reason
                    metadata["recovery_note"] = rec_note
                    metadata["recovery_verified"] = rec_ver
                    raise FlightAbortError(f"{ab_reason} | {rec_note}") from cmd_err
                metadata["status"] = "ABORTED_MISSION_START_FAILED"
                metadata["abort_reason"] = str(cmd_err)
                metadata["recovery_note"] = rev_note
                metadata["recovery_verified"] = reverted
                raise FlightAbortError(str(cmd_err)) from cmd_err

            st, ab_reason, rec_note, rec_ver = _handle_arm_failure_or_uncertainty(
                conn,
                state,
                gcs_tx,
                profile,
                safety,
                len(items),
                str(cmd_err),
                min_heartbeat_mono=arm_attempt_mono,
                require_intervention_on_timeout=require_intervention,
                intervention_callback=recovery_intervention_callback,
                clock=clock,
                sleeper=sleeper,
                progress_callback=log_fn,
            )
            metadata["status"] = st
            metadata["abort_reason"] = ab_reason
            metadata["recovery_note"] = rec_note
            metadata["recovery_verified"] = rec_ver
            raise FlightAbortError(f"{ab_reason} | {rec_note}") from cmd_err
        except KeyboardInterrupt:
            if not mission_mode_set:
                reverted, rev_note = revert_to_safe_loiter(
                    conn, state, gcs_tx, safety, clock=clock
                )
                if not reverted and (
                    state.armed is True
                    or (
                        state.landed_state is not None
                        and state.landed_state != MAV.MAV_LANDED_STATE_ON_GROUND
                    )
                ):
                    st, ab_reason, rec_note, rec_ver = _handle_arm_failure_or_uncertainty(
                        conn,
                        state,
                        gcs_tx,
                        profile,
                        safety,
                        len(items),
                        "Operator pressed Ctrl+C during MISSION_START.",
                        abort_status_override="ABORTED_KEYBOARD_INTERRUPT",
                        require_intervention_on_timeout=require_intervention,
                        intervention_callback=recovery_intervention_callback,
                        clock=clock,
                        sleeper=sleeper,
                        progress_callback=log_fn,
                    )
                    metadata["status"] = st
                    metadata["abort_reason"] = ab_reason
                    metadata["recovery_note"] = rec_note
                    metadata["recovery_verified"] = rec_ver
                    _finalize_metadata_once()
                    return metadata
                metadata["status"] = "ABORTED_KEYBOARD_INTERRUPT_BEFORE_ARM"
                metadata["abort_reason"] = "Operator pressed Ctrl+C during MISSION_START."
                metadata["recovery_note"] = rev_note
                metadata["recovery_verified"] = reverted
                _finalize_metadata_once()
                return metadata
            st, ab_reason, rec_note, rec_ver = _handle_arm_failure_or_uncertainty(
                conn,
                state,
                gcs_tx,
                profile,
                safety,
                len(items),
                "Operator pressed Ctrl+C during ARM handshake.",
                min_heartbeat_mono=arm_attempt_mono,
                abort_status_override="ABORTED_KEYBOARD_INTERRUPT",
                require_intervention_on_timeout=require_intervention,
                intervention_callback=recovery_intervention_callback,
                clock=clock,
                sleeper=sleeper,
                progress_callback=log_fn,
            )
            metadata["status"] = st
            metadata["abort_reason"] = ab_reason
            metadata["recovery_note"] = rec_note
            metadata["recovery_verified"] = rec_ver
            _finalize_metadata_once()
            return metadata

        # 9. Monitor live mission until landing + disarm, or abort + monitored recovery.
        try:
            status, abort_reason, recovery_note, recovery_verified = monitor_mission_until_disarm(
                conn,
                state,
                gcs_tx,
                profile,
                safety,
                len(items),
                require_intervention_on_timeout=require_intervention,
                intervention_callback=recovery_intervention_callback,
                clock=clock,
                sleeper=sleeper,
                progress_callback=log_fn,
            )
        except KeyboardInterrupt:
            recovery_verified, recovery_note = monitor_recovery_until_disarm(
                conn,
                state,
                gcs_tx,
                safety,
                issue_recovery_command=True,
                comms_already_lost=False,
                require_intervention_on_timeout=require_intervention,
                intervention_callback=recovery_intervention_callback,
                clock=clock,
                sleeper=sleeper,
                progress_callback=log_fn,
            )
            status = "ABORTED_KEYBOARD_INTERRUPT"
            abort_reason = "Operator interrupted runner during flight."

        # 10. Post-disarm stationary settle when cleanly disarmed.
        if status == "COMPLETED_NOMINAL" and profile.post_disarm_ground_settle_s > 0.0:
            log_fn(
                f"[EXECUTE] Disarm confirmed; holding {profile.post_disarm_ground_settle_s:.0f} s post-disarm settle..."
            )
            try:
                _hold_ground_settle(
                    conn, state, gcs_tx, profile.post_disarm_ground_settle_s, clock=clock
                )
            except KeyboardInterrupt:
                log_fn("[INFO] Post-disarm ground settle interrupted after clean disarm.")

        metadata["status"] = status
        metadata["abort_reason"] = abort_reason
        metadata["recovery_note"] = recovery_note
        metadata["recovery_verified"] = recovery_verified
        _finalize_metadata_once()
        return metadata

    except PreflightCheckError as err:
        if metadata["status"] == "INITIALIZED":
            metadata["status"] = "PREFLIGHT_FAILED"
        metadata["abort_reason"] = metadata["abort_reason"] or str(err)
        _finalize_metadata_once()
        raise
    except (MissionUploadError, FlightAbortError) as err:
        if metadata["status"] == "INITIALIZED":
            metadata["status"] = "ABORTED_ERROR"
        metadata["abort_reason"] = metadata["abort_reason"] or str(err)
        _finalize_metadata_once()
        raise
    finally:
        try:
            conn.close()
        except Exception:
            pass


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="NAVGUARD M3.5 standalone PX4 SITL normal-flight mission runner."
    )
    parser.add_argument(
        "--run-id",
        required=True,
        help="Unique run identifier (e.g., baseline_normal_run01_20261207).",
    )
    parser.add_argument(
        "--mode",
        choices=("dry-run", "preflight-only", "execute"),
        default="preflight-only",
        help="Execution mode: offline dry-run, live preflight-only, or full supervised flight (default: preflight-only).",
    )
    parser.add_argument(
        "--connection",
        default=DEFAULT_GCS_CONNECTION,
        help=f"pymavlink PX4 GCS UDP string (default: {DEFAULT_GCS_CONNECTION}).",
    )
    parser.add_argument(
        "--collector-csv",
        default=None,
        help="Expected telemetry_collector.py CSV path recorded in metadata (default: data/<run_id>.csv).",
    )
    parser.add_argument(
        "--meta-output",
        default=None,
        help="Metadata JSON output path (default: data/<run_id>.meta.json; never overwrites).",
    )
    parser.add_argument("--altitude-agl-m", type=float, default=15.0)
    parser.add_argument("--box-size-m", type=float, default=30.0)
    parser.add_argument("--laps", type=int, default=4)
    parser.add_argument("--corner-hold-s", type=float, default=2.0)
    parser.add_argument("--post-takeoff-hover-s", type=float, default=10.0)
    parser.add_argument("--pre-land-hover-s", type=float, default=15.0)
    parser.add_argument("--pre-arm-settle-s", type=float, default=15.0)
    parser.add_argument("--post-disarm-settle-s", type=float, default=10.0)
    parser.add_argument("--abort-action", choices=("rtl", "land"), default="rtl")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        profile = MissionProfileConfig(
            altitude_agl_m=args.altitude_agl_m,
            box_size_m=args.box_size_m,
            laps=args.laps,
            corner_hold_s=args.corner_hold_s,
            post_takeoff_hover_s=args.post_takeoff_hover_s,
            pre_land_hover_s=args.pre_land_hover_s,
            pre_arm_ground_settle_s=args.pre_arm_settle_s,
            post_disarm_ground_settle_s=args.post_disarm_settle_s,
        )
        safety = SafetyConfig(abort_action=args.abort_action)
        result = run_mission_workflow(
            run_id=args.run_id,
            mode=args.mode,
            connection_str=args.connection,
            collector_output_path=args.collector_csv,
            meta_output_path=args.meta_output,
            profile=profile,
            safety=safety,
        )
        print(
            json.dumps(
                {
                    "run_id": result["run_id"],
                    "status": result["status"],
                    "mission_item_count": result["mission_item_count"],
                },
                indent=2,
            )
        )
        return 0 if result["status"] in ("DRY_RUN", "PREFLIGHT_OK", "COMPLETED_NOMINAL") else 2
    except MissionRunnerError as err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
