"""NAVGUARD M3.7 Stage B — Controlled PX4 SITL fault-injection orchestration & analysis.

This module automates safe, disarmed-enforced PX4 SITL sensor fault-injection
experiments via MAVLink ``MAV_CMD_INJECT_FAILURE`` (420) paired with the
unmodified passive ``telemetry_collector.py`` CSV logger, and analyzes the
resulting telemetry using existing NAVGUARD loader, quality, navigation-feature,
anomaly-detection, and multi-sensor feature pipelines.

Strict safety and immutability guarantees:
- Refuses to modify or overwrite original datasets or M3.7 Stage A artifacts.
- Enforces disarmed-only execution by default (aborts and clears any active
  failure immediately if the vehicle arms unexpectedly).
- Explicitly forbids single-IMU ``off`` / ``stuck`` when ``require_disarmed=False``.
- Validates every ``(unit, type)`` pair against PX4 ``FailureTable::isSupported``.
- Verifies ``COMMAND_ACK``, ``STATUSTEXT``, and post-clear telemetry recovery
  before permitting a subsequent experiment to start.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import time
from typing import Any

import numpy as np
import pandas as pd

os.environ.setdefault("MAVLINK20", "1")
from pymavlink import mavutil

from .anomaly_detector import analyze_navigation_anomalies
from .loader import TelemetryDataset, load_telemetry_csv
from .multisensor_features import (
    MultiSensorFeatureConfig,
    decode_estimator_flags,
    extract_multisensor_features,
)
from .navigation_features import NavigationFeatureConfig, extract_gps_consistency_features
from .quality_analyzer import analyze_telemetry_quality

MAV = mavutil.mavlink

REPO_ROOT = Path(__file__).resolve().parent.parent
PX4_DEFAULT_REPO = Path.home() / "PX4-Autopilot"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "data" / "experiments" / "m3_7b"
DEFAULT_COLLECTOR_CONNECTION = "udpin:0.0.0.0:14540"
DEFAULT_GCS_CONNECTION = "udpout:127.0.0.1:18570"

GCS_SYSTEM_ID = 255
GCS_COMPONENT_ID = 190
MAV_CMD_INJECT_FAILURE = getattr(MAV, "MAV_CMD_INJECT_FAILURE", 420)
SAFETY_ARMED_FLAG = getattr(MAV, "MAV_MODE_FLAG_SAFETY_ARMED", 128)
MAV_RESULT_ACCEPTED = getattr(MAV, "MAV_RESULT_ACCEPTED", 0)

# MAV_SYS_STATUS_SENSOR bitmask values verified against pymavlink.mavutil.mavlink
SYS_STATUS_BITS: dict[str, int] = {
    "gyro_3d": getattr(MAV, "MAV_SYS_STATUS_SENSOR_3D_GYRO", 1),
    "accel_3d": getattr(MAV, "MAV_SYS_STATUS_SENSOR_3D_ACCEL", 2),
    "mag_3d": getattr(MAV, "MAV_SYS_STATUS_SENSOR_3D_MAG", 4),
    "abs_pressure": getattr(MAV, "MAV_SYS_STATUS_SENSOR_ABSOLUTE_PRESSURE", 8),
    "gps": getattr(MAV, "MAV_SYS_STATUS_SENSOR_GPS", 32),
    "z_alt_ctrl": getattr(MAV, "MAV_SYS_STATUS_SENSOR_Z_ALTITUDE_CONTROL", 8192),
    "xy_pos_ctrl": getattr(MAV, "MAV_SYS_STATUS_SENSOR_XY_POSITION_CONTROL", 16384),
    "prearm_check": getattr(MAV, "MAV_SYS_STATUS_PREARM_CHECK", 268435456),
}

ESTIMATOR_SOLUTION_BITS: dict[str, int] = {
    "attitude_good": getattr(MAV, "ESTIMATOR_ATTITUDE", 1),
    "vel_horiz_good": getattr(MAV, "ESTIMATOR_VELOCITY_HORIZ", 2),
    "vel_vert_good": getattr(MAV, "ESTIMATOR_VELOCITY_VERT", 4),
    "pos_horiz_rel_good": getattr(MAV, "ESTIMATOR_POS_HORIZ_REL", 8),
    "pos_horiz_abs_good": getattr(MAV, "ESTIMATOR_POS_HORIZ_ABS", 16),
    "pos_vert_abs_good": getattr(MAV, "ESTIMATOR_POS_VERT_ABS", 32),
    "pos_vert_agl_good": getattr(MAV, "ESTIMATOR_POS_VERT_AGL", 64),
    "const_pos_mode": getattr(MAV, "ESTIMATOR_CONST_POS_MODE", 128),
    "pred_pos_horiz_rel": getattr(MAV, "ESTIMATOR_PRED_POS_HORIZ_REL", 256),
    "pred_pos_horiz_abs": getattr(MAV, "ESTIMATOR_PRED_POS_HORIZ_ABS", 512),
    "gps_glitch": getattr(MAV, "ESTIMATOR_GPS_GLITCH", 1024),
    "accel_error": getattr(MAV, "ESTIMATOR_ACCEL_ERROR", 2048),
}

FAILURE_UNIT_CODES: dict[str, int] = {
    "gyro": getattr(MAV, "FAILURE_UNIT_SENSOR_GYRO", 0),
    "accel": getattr(MAV, "FAILURE_UNIT_SENSOR_ACCEL", 1),
    "mag": getattr(MAV, "FAILURE_UNIT_SENSOR_MAG", 2),
    "baro": getattr(MAV, "FAILURE_UNIT_SENSOR_BARO", 3),
    "gps": getattr(MAV, "FAILURE_UNIT_SENSOR_GPS", 4),
}

FAILURE_TYPE_CODES: dict[str, int] = {
    "ok": getattr(MAV, "FAILURE_TYPE_OK", 0),
    "off": getattr(MAV, "FAILURE_TYPE_OFF", 1),
    "stuck": getattr(MAV, "FAILURE_TYPE_STUCK", 2),
    "garbage": getattr(MAV, "FAILURE_TYPE_GARBAGE", 3),
    "wrong": getattr(MAV, "FAILURE_TYPE_WRONG", 4),
    "drift": 8,  # PX4 failure_injection.msg extension beyond older MAVLink common.xml
}

# Verified directly against PX4 FailureTable::isSupported() (commit 96e2f636)
SUPPORTED_PX4_FAILURE_PAIRS: dict[str, frozenset[str]] = {
    "gps": frozenset({"ok", "off", "stuck", "wrong"}),
    "accel": frozenset({"ok", "off", "stuck", "garbage", "wrong", "drift"}),
    "gyro": frozenset({"ok", "off", "stuck", "garbage", "wrong", "drift"}),
    "mag": frozenset({"ok", "off", "stuck"}),
    "baro": frozenset({"ok", "off", "stuck"}),
}

PROTECTED_BASELINE_PATHS: tuple[Path, ...] = (
    REPO_ROOT / "data" / "telemetry.csv",
    REPO_ROOT / "data" / "telemetry_v2.csv",
    REPO_ROOT / "data" / "telemetry_m2_1.csv",
    REPO_ROOT / "data" / "baseline_normal_run01_20261207.csv",
    REPO_ROOT / "data" / "baseline_normal_run01_20261207.meta.json",
    REPO_ROOT / "data" / "baseline_normal_run01_flight_20261207.csv",
    REPO_ROOT / "data" / "baseline_normal_run01_flight_20261207.meta.json",
    REPO_ROOT / "data" / "baseline_normal_run01_flight_20261207.preflight.meta.json",
)
PROTECTED_DIRS: tuple[Path, ...] = (
    REPO_ROOT / "data" / "experiments" / "m3_7",
)

INSPECTED_PX4_PARAMS: tuple[str, ...] = (
    "SYS_FAILURE_EN",
    "SYS_FAIL_GPS_WRG",
    "SYS_FAIL_GPS_JAM",
    "SYS_FAIL_A_BIAS",
    "SYS_FAIL_A_NOISE",
    "SYS_FAIL_A_DRIFT",
    "SYS_FAIL_G_BIAS",
    "SYS_FAIL_G_NOISE",
    "SYS_FAIL_G_DRIFT",
    "EKF2_GPS_CTRL",
    "EKF2_GPS_MODE",
    "EKF2_GPS_P_NOISE",
    "EKF2_GPS_V_NOISE",
    "EKF2_GPS_P_GATE",
    "EKF2_GPS_V_GATE",
    "EKF2_NOAID_TOUT",
    "EKF2_HGT_REF",
    "EKF2_IMU_CTRL",
    "EKF2_BARO_CTRL",
    "SIM_GZ_EN_IMU",
    "SIM_GZ_EN_GPS",
    "SIM_GPS_USED",
    "COM_ARM_WO_GPS",
    "COM_POS_FS_EPH",
    "COM_POS_LOW_ACT",
)


class SitlFaultExperimentError(RuntimeError):
    """Base error for Stage B SITL fault-injection orchestration and analysis."""


class SitlExperimentSafetyError(SitlFaultExperimentError):
    """Raised when a safety, arming, path, or recovery invariant is violated."""


@dataclass(frozen=True)
class SitlExperimentSpec:
    """Validated specification for a single isolated Stage B SITL fault experiment."""

    experiment_id: str
    fault_unit_name: str
    fault_type_name: str
    description: str
    expected_effect: str
    pre_duration_s: float = 12.0
    fault_duration_s: float = 18.0
    post_duration_s: float = 15.0
    require_disarmed: bool = True
    verification_only: bool = False
    instance: int = 0

    def __post_init__(self) -> None:
        if not self.experiment_id or "/" in self.experiment_id or "\\" in self.experiment_id:
            raise SitlExperimentSafetyError(
                f"Invalid experiment_id: {self.experiment_id!r}"
            )
        if self.fault_unit_name not in FAILURE_UNIT_CODES:
            raise SitlFaultExperimentError(
                f"Unsupported fault_unit_name: {self.fault_unit_name!r}"
            )
        if self.fault_type_name not in FAILURE_TYPE_CODES:
            raise SitlFaultExperimentError(
                f"Unsupported fault_type_name: {self.fault_type_name!r}"
            )
        supported_types = SUPPORTED_PX4_FAILURE_PAIRS.get(self.fault_unit_name, frozenset())
        if self.fault_type_name not in supported_types:
            raise SitlFaultExperimentError(
                f"PX4 FailureTable does not support ({self.fault_unit_name}, {self.fault_type_name})."
            )
        if self.fault_type_name == "ok":
            raise SitlFaultExperimentError("Experiment fault_type_name cannot be 'ok'.")
        if (
            not self.require_disarmed
            and self.fault_unit_name in ("accel", "gyro")
            and self.fault_type_name in ("off", "stuck")
        ):
            raise SitlExperimentSafetyError(
                "IMU 'off' and 'stuck' are forbidden when require_disarmed=False on single-IMU gz_x500."
            )
        if self.pre_duration_s <= 0 or self.fault_duration_s <= 0 or self.post_duration_s <= 0:
            raise SitlFaultExperimentError("Phase durations must be strictly positive.")
        if self.instance < 0 or self.instance > 16:
            raise SitlFaultExperimentError("Instance must be in [0, 16].")

    @property
    def unit_code(self) -> int:
        return FAILURE_UNIT_CODES[self.fault_unit_name]

    @property
    def type_code(self) -> int:
        return FAILURE_TYPE_CODES[self.fault_type_name]

    @property
    def command_interface(self) -> str:
        return (
            f"MAV_CMD_INJECT_FAILURE (cmd={MAV_CMD_INJECT_FAILURE}, "
            f"param1={self.unit_code} [{self.fault_unit_name}], "
            f"param2={self.type_code} [{self.fault_type_name}], "
            f"param3={self.instance})"
        )


def build_disarmed_m37b_specs() -> list[SitlExperimentSpec]:
    """Return the approved M3.7 Stage B disarmed ground experiment specifications."""
    return [
        SitlExperimentSpec(
            experiment_id="sitl_gps_loss",
            fault_unit_name="gps",
            fault_type_name="off",
            description="Disarmed ground GPS loss (sensor_gnss suppressed in GZBridge).",
            expected_effect=(
                "GPS_RAW_INT transitions to 1 Hz NO_GPS (fix_type=0, zero coords, "
                "UINT16_MAX/NaN quality & vel, sat=255->NaN); EKF2 drops GNSS fusion "
                "and updates ESTIMATOR_STATUS/SYS_STATUS GPS health until cleared."
            ),
            pre_duration_s=12.0,
            fault_duration_s=18.0,
            post_duration_s=15.0,
            require_disarmed=True,
            verification_only=False,
        ),
        SitlExperimentSpec(
            experiment_id="sitl_gps_wrong",
            fault_unit_name="gps",
            fault_type_name="wrong",
            description="Disarmed ground GPS wrong fix downgrade (SYS_FAIL_GPS_WRG=2 -> 2D fix).",
            expected_effect=(
                "GPS_RAW_INT keeps 30 Hz rate and real coordinates/velocity with "
                "gps_fix_type=2; EKF2 gnss_checks fails CHECK_FIX (< 3) and stops "
                "GNSS fusion while NAVGUARD gps_position_valid (>= 2) remains True."
            ),
            pre_duration_s=12.0,
            fault_duration_s=18.0,
            post_duration_s=15.0,
            require_disarmed=True,
            verification_only=False,
        ),
        SitlExperimentSpec(
            experiment_id="sitl_imu_accel_garbage",
            fault_unit_name="accel",
            fault_type_name="garbage",
            description="Disarmed ground accelerometer uniform noise injection (+/- SYS_FAIL_A_NOISE).",
            expected_effect=(
                "PX4Accelerometer adds uniform noise (+/-1.0 m/s^2 per axis) visible in "
                "HIGHRES_IMU accel magnitude & M3.6 vertical specific-force residual "
                "with full recovery upon FAILURE_TYPE_OK."
            ),
            pre_duration_s=12.0,
            fault_duration_s=18.0,
            post_duration_s=15.0,
            require_disarmed=True,
            verification_only=False,
        ),
        SitlExperimentSpec(
            experiment_id="sitl_imu_gyro_garbage",
            fault_unit_name="gyro",
            fault_type_name="garbage",
            description="Disarmed ground gyroscope uniform noise injection (+/- SYS_FAIL_G_NOISE).",
            expected_effect=(
                "PX4Gyroscope adds uniform angular-rate noise (+/-0.05 rad/s per axis) "
                "visible in HIGHRES_IMU gyro norm & M3.6 gyro-vs-attitude rate residual "
                "with full recovery upon FAILURE_TYPE_OK."
            ),
            pre_duration_s=12.0,
            fault_duration_s=18.0,
            post_duration_s=15.0,
            require_disarmed=True,
            verification_only=False,
        ),
        SitlExperimentSpec(
            experiment_id="sitl_gps_stuck_handshake",
            fault_unit_name="gps",
            fault_type_name="stuck",
            description=(
                "Disarmed GPS stuck command handshake, coordinate replay, and OK recovery "
                "verification only (NOT a stationary navigation-divergence test)."
            ),
            expected_effect=(
                "COMMAND_ACK accepted & STATUSTEXT injected/cleared logged; GPS_RAW_INT "
                "keeps 30 Hz with frozen raw coordinates (~cm noise stasis) and full "
                "recovery on OK."
            ),
            pre_duration_s=8.0,
            fault_duration_s=8.0,
            post_duration_s=8.0,
            require_disarmed=True,
            verification_only=True,
        ),
    ]


def compute_file_sha256(path: str | os.PathLike[str]) -> str:
    """Return lowercase hexadecimal SHA-256 digest of a file."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def snapshot_protected_hashes() -> dict[str, str]:
    """Compute SHA-256 digests of protected baseline datasets and Stage A outputs."""
    hashes: dict[str, str] = {}
    for p in PROTECTED_BASELINE_PATHS:
        if p.exists():
            hashes[str(p.relative_to(REPO_ROOT))] = compute_file_sha256(p)
    for d in PROTECTED_DIRS:
        if d.exists():
            for child in sorted(d.iterdir()):
                if child.is_file():
                    hashes[str(child.relative_to(REPO_ROOT))] = compute_file_sha256(child)
    return hashes


def verify_protected_hashes(baseline_snapshot: dict[str, str]) -> dict[str, str]:
    """Verify every protected file still matches its pre-experiment SHA-256 digest."""
    current = snapshot_protected_hashes()
    if current != baseline_snapshot:
        changed = [k for k in set(current) | set(baseline_snapshot) if current.get(k) != baseline_snapshot.get(k)]
        raise SitlExperimentSafetyError(
            f"Protected dataset integrity check FAILED! Modified or missing files: {changed}"
        )
    return current


def validate_experiment_paths(
    csv_path: str | os.PathLike[str],
    meta_path: str | os.PathLike[str],
    *,
    overwrite: bool = False,
) -> tuple[Path, Path]:
    """Validate that target output paths are unique and never collide with protected assets."""
    resolved_csv = Path(csv_path).resolve()
    resolved_meta = Path(meta_path).resolve()

    for protected in PROTECTED_BASELINE_PATHS:
        if resolved_csv == protected.resolve() or resolved_meta == protected.resolve():
            raise SitlExperimentSafetyError(
                f"Refusing to write to protected file: {protected}"
            )
    for protected_dir in PROTECTED_DIRS:
        pdir = protected_dir.resolve()
        if resolved_csv.parent == pdir or resolved_meta.parent == pdir:
            raise SitlExperimentSafetyError(
                f"Refusing to write inside Stage A protected directory: {pdir}"
            )
    if resolved_csv == resolved_meta:
        raise SitlExperimentSafetyError("CSV path and metadata path must be distinct.")

    if not overwrite:
        if resolved_csv.exists():
            raise FileExistsError(f"Output CSV already exists: {resolved_csv}")
        if resolved_meta.exists():
            raise FileExistsError(f"Output metadata already exists: {resolved_meta}")

    resolved_csv.parent.mkdir(parents=True, exist_ok=True)
    resolved_meta.parent.mkdir(parents=True, exist_ok=True)
    return resolved_csv, resolved_meta


def _run_cmd_stdout(cmd: list[str], cwd: Path | None = None) -> str | None:
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        out = proc.stdout.strip()
        return out if proc.returncode == 0 and out else None
    except Exception:
        return None


def _decode_mav_param(msg: Any) -> int | float:
    p_type = int(getattr(msg, "param_type", 9))
    raw_val = float(msg.param_value)
    if p_type in (1, 2, 3, 4, 5, 6):
        fmt_map = {1: "B", 2: "b", 3: "H", 4: "h", 5: "I", 6: "i"}
        fmt = fmt_map[p_type]
        packed = struct.pack("<f", raw_val)
        return int(struct.unpack("<" + fmt, packed[: struct.calcsize("<" + fmt)])[0])
    return raw_val


def _read_px4_params(
    conn: Any,
    target_system: int,
    target_component: int,
    param_names: tuple[str, ...],
) -> dict[str, int | float | None]:
    results: dict[str, int | float | None] = {}
    for name in param_names:
        conn.mav.param_request_read_send(
            target_system,
            target_component,
            name.encode("utf-8"),
            -1,
        )
        deadline = time.monotonic() + 0.6
        found = None
        while time.monotonic() < deadline:
            msg = conn.recv_match(type="PARAM_VALUE", blocking=True, timeout=0.1)
            if msg is not None and str(getattr(msg, "param_id", "")).rstrip("\x00") == name:
                found = _decode_mav_param(msg)
                break
        results[name] = found
    return results


def collect_environment_provenance(
    conn: Any | None = None,
    target_system: int = 1,
    target_component: int = 1,
) -> dict[str, Any]:
    """Inspect PX4 repo commit, Gazebo version, vehicle model, and live parameters."""
    px4_commit = _run_cmd_stdout(["git", "rev-parse", "HEAD"], cwd=PX4_DEFAULT_REPO)
    px4_short = _run_cmd_stdout(["git", "describe", "--tags", "--always"], cwd=PX4_DEFAULT_REPO)
    gz_version_raw = _run_cmd_stdout(["gz", "sim", "--version"])
    gz_version = gz_version_raw.splitlines()[0] if gz_version_raw else None
    params = (
        _read_px4_params(conn, target_system, target_component, INSPECTED_PX4_PARAMS)
        if conn is not None
        else {}
    )
    return {
        "px4_repo_path": str(PX4_DEFAULT_REPO),
        "px4_commit": px4_commit,
        "px4_version_short": px4_short,
        "gazebo_version": gz_version,
        "vehicle_model": "gz_x500",
        "startup_command": "make px4_sitl gz_x500",
        "collector_connection": DEFAULT_COLLECTOR_CONNECTION,
        "gcs_connection": DEFAULT_GCS_CONNECTION,
        "parameters": params,
    }


def _send_gcs_heartbeat(conn: Any) -> None:
    conn.mav.heartbeat_send(
        MAV.MAV_TYPE_GCS,
        MAV.MAV_AUTOPILOT_INVALID,
        0,
        0,
        0,
    )


def _drain_gcs_messages(
    conn: Any,
    target_system: int,
    state: dict[str, Any],
    statustext_log: list[dict[str, Any]],
    *,
    require_disarmed: bool,
) -> None:
    """Drain queued GCS MAVLink messages and enforce armed safety invariant."""
    while True:
        msg = conn.recv_match(blocking=False)
        if msg is None:
            break
        mtype = msg.get_type()
        if mtype == "BAD_DATA":
            continue
        if msg.get_srcSystem() != target_system:
            continue
        now_utc = datetime.now(timezone.utc).isoformat()
        now_mono = time.monotonic_ns()
        if mtype == "HEARTBEAT" and msg.get_srcComponent() == 1:
            armed = bool(int(msg.base_mode) & SAFETY_ARMED_FLAG)
            state["latest_heartbeat"] = {
                "utc": now_utc,
                "mono_ns": now_mono,
                "base_mode": int(msg.base_mode),
                "custom_mode": int(msg.custom_mode),
                "system_status": int(msg.system_status),
                "armed": armed,
            }
            if armed:
                state["ever_armed"] = True
                if require_disarmed:
                    raise SitlExperimentSafetyError(
                        "Safety abort: vehicle reported ARMED during disarmed-only experiment!"
                    )
        elif mtype == "STATUSTEXT":
            text = str(getattr(msg, "text", "")).rstrip("\x00")
            statustext_log.append({
                "utc": now_utc,
                "mono_ns": now_mono,
                "severity": int(getattr(msg, "severity", -1)),
                "text": text,
            })
        elif mtype == "GPS_RAW_INT":
            state["latest_gps"] = {
                "utc": now_utc,
                "mono_ns": now_mono,
                "fix_type": int(msg.fix_type),
                "satellites_visible": int(msg.satellites_visible),
                "eph": int(msg.eph),
                "lat": int(msg.lat),
                "lon": int(msg.lon),
            }
        elif mtype == "ESTIMATOR_STATUS":
            state["latest_estimator"] = {
                "utc": now_utc,
                "mono_ns": now_mono,
                "flags": int(msg.flags),
                "vel_ratio": float(msg.vel_ratio),
                "pos_horiz_ratio": float(msg.pos_horiz_ratio),
                "pos_vert_ratio": float(msg.pos_vert_ratio),
                "mag_ratio": float(msg.mag_ratio),
                "pos_horiz_accuracy": float(msg.pos_horiz_accuracy),
            }
        elif mtype == "SYS_STATUS":
            state["latest_sys_status"] = {
                "utc": now_utc,
                "mono_ns": now_mono,
                "health": int(msg.onboard_control_sensors_health),
                "present": int(msg.onboard_control_sensors_present),
                "enabled": int(msg.onboard_control_sensors_enabled),
            }
        elif mtype == "HIGHRES_IMU":
            state["latest_imu"] = {
                "utc": now_utc,
                "mono_ns": now_mono,
                "fields_updated": int(msg.fields_updated),
            }


def _pump_for_duration(
    conn: Any,
    target_system: int,
    duration_s: float,
    state: dict[str, Any],
    statustext_log: list[dict[str, Any]],
    *,
    require_disarmed: bool,
) -> None:
    deadline = time.monotonic() + duration_s
    last_hb = 0.0
    while time.monotonic() < deadline:
        now = time.monotonic()
        if now - last_hb >= 1.0:
            _send_gcs_heartbeat(conn)
            last_hb = now
        _drain_gcs_messages(
            conn,
            target_system,
            state,
            statustext_log,
            require_disarmed=require_disarmed,
        )
        time.sleep(0.02)


def send_failure_injection_command(
    conn: Any,
    target_system: int,
    target_component: int,
    unit_code: int,
    type_code: int,
    *,
    instance: int = 0,
    timeout_s: float = 3.0,
    statustext_log: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Send ``MAV_CMD_INJECT_FAILURE`` and wait for matching ``COMMAND_ACK``."""
    if statustext_log is None:
        statustext_log = []
    # Drain stale ACKs before sending
    while True:
        stale = conn.recv_match(type="COMMAND_ACK", blocking=False)
        if stale is None:
            break

    cmd_utc = datetime.now(timezone.utc).isoformat()
    cmd_mono_ns = time.monotonic_ns()
    conn.mav.command_long_send(
        target_system,
        target_component,
        MAV_CMD_INJECT_FAILURE,
        0,
        float(unit_code),
        float(type_code),
        float(instance),
        0.0,
        0.0,
        0.0,
        0.0,
    )

    deadline = time.monotonic() + timeout_s
    ack_payload: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        msg = conn.recv_match(blocking=True, timeout=0.1)
        if msg is None:
            continue
        mtype = msg.get_type()
        if mtype == "STATUSTEXT":
            statustext_log.append({
                "utc": datetime.now(timezone.utc).isoformat(),
                "mono_ns": time.monotonic_ns(),
                "severity": int(getattr(msg, "severity", -1)),
                "text": str(getattr(msg, "text", "")).rstrip("\x00"),
            })
        elif mtype == "COMMAND_ACK" and int(msg.command) == MAV_CMD_INJECT_FAILURE:
            ack_payload = {
                "command": int(msg.command),
                "result": int(msg.result),
                "result_param2": int(getattr(msg, "result_param2", 0)),
                "ack_utc": datetime.now(timezone.utc).isoformat(),
                "ack_mono_ns": time.monotonic_ns(),
            }
            if int(msg.result) != MAV_RESULT_ACCEPTED:
                raise SitlFaultExperimentError(
                    f"MAV_CMD_INJECT_FAILURE({unit_code}, {type_code}) rejected with result={msg.result}"
                )
            break

    if ack_payload is None:
        raise SitlFaultExperimentError(
            f"Timed out waiting for COMMAND_ACK to MAV_CMD_INJECT_FAILURE({unit_code}, {type_code})"
        )

    return {
        "sent_utc": cmd_utc,
        "sent_mono_ns": cmd_mono_ns,
        "unit_code": unit_code,
        "type_code": type_code,
        "instance": instance,
        **ack_payload,
    }


def _check_nominal_state(state: dict[str, Any], *, require_disarmed: bool) -> list[str]:
    """Return list of unmet nominal-sensor checks from live MAVLink state."""
    issues: list[str] = []
    hb = state.get("latest_heartbeat")
    if hb is None:
        issues.append("missing_heartbeat")
    elif require_disarmed and hb.get("armed", True):
        issues.append("vehicle_armed")

    gps = state.get("latest_gps")
    if gps is None:
        issues.append("missing_gps")
    else:
        if gps["fix_type"] < 3:
            issues.append(f"gps_fix_type={gps['fix_type']}")
        if gps["satellites_visible"] < 8 or gps["satellites_visible"] == 255:
            issues.append(f"satellites_visible={gps['satellites_visible']}")

    sys_st = state.get("latest_sys_status")
    if sys_st is None:
        issues.append("missing_sys_status")
    else:
        p = sys_st["present"]
        h = sys_st["health"]
        if not (p & SYS_STATUS_BITS["gps"]):
            issues.append("sys_status_gps_not_present")
        if not (h & SYS_STATUS_BITS["gps"]):
            issues.append("sys_status_gps_unhealthy")
        if not (h & SYS_STATUS_BITS["xy_pos_ctrl"]):
            issues.append("sys_status_xy_pos_ctrl_unhealthy")
        if not (h & SYS_STATUS_BITS["accel_3d"]):
            issues.append("sys_status_accel_unhealthy")
        if not (h & SYS_STATUS_BITS["gyro_3d"]):
            issues.append("sys_status_gyro_unhealthy")
        if not (h & SYS_STATUS_BITS["prearm_check"]):
            issues.append("sys_status_prearm_failed")

    est = state.get("latest_estimator")
    if est is None:
        issues.append("missing_estimator_status")
    else:
        if not (est["flags"] & ESTIMATOR_SOLUTION_BITS["pos_horiz_abs_good"]):
            issues.append("est_pos_horiz_abs_not_good")
        if not (est["flags"] & ESTIMATOR_SOLUTION_BITS["vel_horiz_good"]):
            issues.append("est_vel_horiz_not_good")
        if not (est["flags"] & ESTIMATOR_SOLUTION_BITS["pred_pos_horiz_abs"]):
            issues.append("est_pred_pos_horiz_abs_false")
        for ratio_key in ("vel_ratio", "pos_horiz_ratio", "pos_vert_ratio", "mag_ratio"):
            val = est[ratio_key]
            if not math.isfinite(val) or val > 0.5:
                issues.append(f"est_{ratio_key}={val}")

    return issues


def run_disarmed_sitl_experiment(
    spec: SitlExperimentSpec,
    output_dir: str | os.PathLike[str] = DEFAULT_OUTPUT_DIR,
    *,
    overwrite: bool = False,
    collector_connection: str = DEFAULT_COLLECTOR_CONNECTION,
    gcs_connection: str = DEFAULT_GCS_CONNECTION,
) -> dict[str, Any]:
    """Run one controlled disarmed Stage B experiment and verify full recovery."""
    if not spec.require_disarmed:
        raise SitlExperimentSafetyError(
            "run_disarmed_sitl_experiment requires spec.require_disarmed=True."
        )

    out_dir = Path(output_dir)
    csv_path, meta_path = validate_experiment_paths(
        out_dir / f"{spec.experiment_id}.csv",
        out_dir / f"{spec.experiment_id}.meta.json",
        overwrite=overwrite,
    )
    if overwrite:
        for stale in (csv_path, meta_path):
            if stale.exists():
                stale.unlink()

    protected_before = snapshot_protected_hashes()

    # Check if an existing collector is holding port 14540
    collector_cmd = [
        sys.executable,
        str(REPO_ROOT / "telemetry_collector.py"),
        "--connection",
        collector_connection,
        "--output",
        str(csv_path),
    ]
    collector_proc = subprocess.Popen(
        collector_cmd,
        cwd=str(REPO_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    gcs_conn = mavutil.mavlink_connection(
        gcs_connection,
        source_system=GCS_SYSTEM_ID,
        source_component=GCS_COMPONENT_ID,
    )

    fault_active = False
    state: dict[str, Any] = {"ever_armed": False}
    statustext_log: list[dict[str, Any]] = []
    started_utc = datetime.now(timezone.utc).isoformat()
    started_mono_ns = time.monotonic_ns()
    inject_ack: dict[str, Any] | None = None
    clear_ack: dict[str, Any] | None = None
    env_info: dict[str, Any] = {}
    recovery_issues: list[str] = []
    recovery_verified = False

    try:
        # Verify collector didn't die immediately
        time.sleep(0.8)
        if collector_proc.poll() is not None:
            out = collector_proc.stdout.read() if collector_proc.stdout else ""
            raise SitlFaultExperimentError(
                f"telemetry_collector.py exited prematurely ({collector_proc.returncode}): {out}"
            )

        _send_gcs_heartbeat(gcs_conn)
        hb_deadline = time.monotonic() + 10.0
        vehicle_hb = None
        while time.monotonic() < hb_deadline:
            msg = gcs_conn.recv_match(type="HEARTBEAT", blocking=True, timeout=0.5)
            if msg is not None and msg.get_srcComponent() == 1:
                vehicle_hb = msg
                break
        if vehicle_hb is None:
            raise SitlFaultExperimentError("No PX4 vehicle HEARTBEAT on GCS connection.")

        target_system = int(vehicle_hb.get_srcSystem())
        target_component = int(vehicle_hb.get_srcComponent())
        if int(vehicle_hb.base_mode) & SAFETY_ARMED_FLAG:
            raise SitlExperimentSafetyError("Vehicle is already ARMED before experiment start!")

        env_info = collect_environment_provenance(gcs_conn, target_system, target_component)
        if env_info.get("parameters", {}).get("SYS_FAILURE_EN") != 1:
            raise SitlFaultExperimentError("PX4 SYS_FAILURE_EN is not enabled (!= 1).")

        # Phase 1: pre-fault nominal recording
        _pump_for_duration(
            gcs_conn,
            target_system,
            spec.pre_duration_s,
            state,
            statustext_log,
            require_disarmed=True,
        )
        preflight_issues = _check_nominal_state(state, require_disarmed=True)
        if preflight_issues:
            raise SitlExperimentSafetyError(
                f"Pre-fault nominal state check failed for {spec.experiment_id}: {preflight_issues}"
            )

        # Phase 2: inject single fault
        inject_ack = send_failure_injection_command(
            gcs_conn,
            target_system,
            target_component,
            spec.unit_code,
            spec.type_code,
            instance=spec.instance,
            statustext_log=statustext_log,
        )
        fault_active = True

        _pump_for_duration(
            gcs_conn,
            target_system,
            spec.fault_duration_s,
            state,
            statustext_log,
            require_disarmed=True,
        )

        # Phase 3: clear fault with FAILURE_TYPE_OK (0) and collect recovery telemetry
        clear_ack = send_failure_injection_command(
            gcs_conn,
            target_system,
            target_component,
            spec.unit_code,
            FAILURE_TYPE_CODES["ok"],
            instance=spec.instance,
            statustext_log=statustext_log,
        )
        fault_active = False

        _pump_for_duration(
            gcs_conn,
            target_system,
            spec.post_duration_s,
            state,
            statustext_log,
            require_disarmed=True,
        )

        recovery_issues = _check_nominal_state(state, require_disarmed=True)
        recovery_verified = len(recovery_issues) == 0

    finally:
        if fault_active:
            try:
                send_failure_injection_command(
                    gcs_conn,
                    1,
                    1,
                    spec.unit_code,
                    FAILURE_TYPE_CODES["ok"],
                    instance=spec.instance,
                    timeout_s=2.0,
                    statustext_log=statustext_log,
                )
            except Exception:
                pass
        try:
            gcs_conn.close()
        except Exception:
            pass

        if collector_proc.poll() is None:
            collector_proc.send_signal(signal.SIGINT)
            try:
                collector_proc.wait(timeout=10.0)
            except subprocess.TimeoutExpired:
                collector_proc.terminate()
                collector_proc.wait(timeout=5.0)
        if collector_proc.stdout:
            collector_stdout = collector_proc.stdout.read()
        else:
            collector_stdout = ""

    completed_utc = datetime.now(timezone.utc).isoformat()
    completed_mono_ns = time.monotonic_ns()

    if not csv_path.exists() or csv_path.stat().st_size == 0:
        raise SitlFaultExperimentError(
            f"Collector failed to produce CSV at {csv_path}. Output:\n{collector_stdout}"
        )

    csv_sha256 = compute_file_sha256(csv_path)
    protected_after = verify_protected_hashes(protected_before)

    metadata: dict[str, Any] = {
        "experiment_id": spec.experiment_id,
        "milestone": "M3.7_Stage_B",
        "execution_mode": "disarmed_ground_only",
        "verification_only": spec.verification_only,
        "require_disarmed": spec.require_disarmed,
        "vehicle_ever_armed": bool(state.get("ever_armed", False)),
        "fault_unit": spec.fault_unit_name,
        "fault_unit_code": spec.unit_code,
        "fault_type": spec.fault_type_name,
        "fault_type_code": spec.type_code,
        "fault_instance": spec.instance,
        "description": spec.description,
        "injection_interface": spec.command_interface,
        "clear_interface": (
            f"MAV_CMD_INJECT_FAILURE (cmd={MAV_CMD_INJECT_FAILURE}, "
            f"param1={spec.unit_code} [{spec.fault_unit_name}], "
            f"param2={FAILURE_TYPE_CODES['ok']} [ok], param3={spec.instance})"
        ),
        "expected_effect": spec.expected_effect,
        "environment": env_info,
        "dataset_path": str(csv_path.relative_to(REPO_ROOT)),
        "dataset_sha256": csv_sha256,
        "metadata_path": str(meta_path.relative_to(REPO_ROOT)),
        "started_utc": started_utc,
        "started_mono_ns": started_mono_ns,
        "completed_utc": completed_utc,
        "completed_mono_ns": completed_mono_ns,
        "phase_durations_s": {
            "pre_fault": spec.pre_duration_s,
            "fault_active": spec.fault_duration_s,
            "post_recovery": spec.post_duration_s,
        },
        "fault_activated_utc": inject_ack["sent_utc"] if inject_ack else None,
        "fault_activated_mono_ns": inject_ack["sent_mono_ns"] if inject_ack else None,
        "fault_cleared_utc": clear_ack["sent_utc"] if clear_ack else None,
        "fault_cleared_mono_ns": clear_ack["sent_mono_ns"] if clear_ack else None,
        "inject_command_ack": inject_ack,
        "clear_command_ack": clear_ack,
        "statustext_events": statustext_log,
        "recovery_outcome": {
            "recovery_verified": recovery_verified,
            "remaining_issues": recovery_issues,
        },
        "protected_hashes_verified": protected_after,
    }

    analysis = analyze_stage_b_experiment(csv_path, metadata)
    metadata["analysis_summary"] = analysis["summary"]
    metadata["mavlink_streams_collected"] = analysis["mavlink_streams_collected"]
    metadata["source_ids"] = analysis["source_ids"]
    metadata["actual_observed_effect"] = analysis["actual_observed_effect"]
    metadata["missing_or_unavailable_telemetry"] = analysis["missing_or_unavailable_telemetry"]

    with meta_path.open("w", encoding="utf-8") as handle:
        json.dump(metadata, handle, indent=2, allow_nan=False)
        handle.write("\n")

    if not recovery_verified:
        raise SitlExperimentSafetyError(
            f"Recovery verification failed after {spec.experiment_id}: {recovery_issues}"
        )

    return metadata


def _num_stats(series: pd.Series) -> dict[str, Any]:
    vals = pd.to_numeric(series, errors="coerce").dropna().to_numpy(dtype=float)
    vals = vals[np.isfinite(vals)]
    if len(vals) == 0:
        return {"count": 0, "min": None, "median": None, "mean": None, "p95": None, "max": None}
    return {
        "count": int(len(vals)),
        "min": round(float(np.min(vals)), 6),
        "median": round(float(np.median(vals)), 6),
        "mean": round(float(np.mean(vals)), 6),
        "p95": round(float(np.percentile(vals, 95)), 6),
        "max": round(float(np.max(vals)), 6),
    }


def _int_value_counts(series: pd.Series) -> dict[str, int]:
    cleaned = series.dropna()
    if len(cleaned) == 0:
        return {}
    counts: dict[str, int] = {}
    for val, cnt in cleaned.value_counts(dropna=True).items():
        key = str(int(val)) if isinstance(val, (int, float, np.integer, np.floating)) and not isinstance(val, bool) else str(val)
        counts[key] = int(cnt)
    return dict(sorted(counts.items()))


def _decode_sys_status_health_counts(series: pd.Series) -> dict[str, dict[str, int]]:
    vals = pd.to_numeric(series, errors="coerce").dropna().astype(int).tolist()
    if not vals:
        return {}
    out: dict[str, dict[str, int]] = {}
    for name, bit in SYS_STATUS_BITS.items():
        healthy = sum(1 for v in vals if (v & bit) != 0)
        unhealthy = len(vals) - healthy
        out[name] = {"healthy": healthy, "unhealthy": unhealthy}
    return out


def _decode_estimator_bit_counts(series: pd.Series) -> dict[str, dict[str, int]]:
    vals = pd.to_numeric(series, errors="coerce").dropna().astype(int).tolist()
    if not vals:
        return {}
    out: dict[str, dict[str, int]] = {}
    for name, bit in ESTIMATOR_SOLUTION_BITS.items():
        true_count = sum(1 for v in vals if (v & bit) != 0)
        out[name] = {"true": true_count, "false": len(vals) - true_count}
    return out


def _phase_mask(
    mono_series: pd.Series,
    activated_mono_ns: int | None,
    cleared_mono_ns: int | None,
) -> dict[str, pd.Series]:
    mono = pd.to_numeric(mono_series, errors="coerce")
    if activated_mono_ns is None or cleared_mono_ns is None:
        return {"all": pd.Series(True, index=mono_series.index)}
    return {
        "pre_fault": mono < activated_mono_ns,
        "fault_active": (mono >= activated_mono_ns) & (mono < cleared_mono_ns),
        "post_recovery": mono >= cleared_mono_ns,
    }


def _describe_gps_phase(df_phase: pd.DataFrame, nav_phase: pd.DataFrame, phase_s: float) -> dict[str, Any]:
    gps_rows = df_phase[df_phase["message_type"] == "GPS_RAW_INT"]
    pos_valid_counts = (
        {str(bool(k)): int(v) for k, v in gps_rows["gps_position_valid"].dropna().value_counts().items()}
        if "gps_position_valid" in gps_rows
        else {}
    )
    lat_span_m = None
    lon_span_m = None
    lat_vals = pd.to_numeric(gps_rows["gps_latitude_deg"], errors="coerce").dropna().to_numpy(dtype=float)
    lon_vals = pd.to_numeric(gps_rows["gps_longitude_deg"], errors="coerce").dropna().to_numpy(dtype=float)
    if len(lat_vals) > 0 and len(lon_vals) > 0:
        mean_lat = float(np.mean(lat_vals))
        lat_span_m = round(float((np.max(lat_vals) - np.min(lat_vals)) * 111_194.9), 5)
        lon_span_m = round(
            float((np.max(lon_vals) - np.min(lon_vals)) * 111_194.9 * max(0.01, math.cos(math.radians(mean_lat)))),
            5,
        )
    return {
        "gps_row_count": int(len(gps_rows)),
        "gps_rate_hz": round(len(gps_rows) / phase_s, 2) if phase_s > 0 else None,
        "fix_type_counts": _int_value_counts(gps_rows["gps_fix_type"]),
        "gps_position_valid_counts": pos_valid_counts,
        "satellites_visible": _num_stats(gps_rows["satellites_visible"]),
        "gps_hdop": _num_stats(gps_rows["gps_hdop"]),
        "gps_h_acc_m": _num_stats(gps_rows["gps_h_acc_m"]),
        "gps_velocity_mps": _num_stats(gps_rows["gps_velocity_mps"]),
        "lat_span_m": lat_span_m,
        "lon_span_m": lon_span_m,
        "m33_nav_aligned_rows": int(len(nav_phase)),
        "m33_horizontal_residual_m": (
            _num_stats(nav_phase["horizontal_residual_m"])
            if len(nav_phase) > 0 and "horizontal_residual_m" in nav_phase.columns
            else _num_stats(pd.Series(dtype=float))
        ),
        "m33_consistency_indicators": (
            _int_value_counts(nav_phase["consistency_indicator"])
            if len(nav_phase) > 0 and "consistency_indicator" in nav_phase.columns
            else {}
        ),
    }


def _describe_imu_phase(df_phase: pd.DataFrame, imu_feat_phase: pd.DataFrame, phase_s: float) -> dict[str, Any]:
    imu_rows = df_phase[df_phase["message_type"] == "HIGHRES_IMU"]
    out: dict[str, Any] = {
        "imu_row_count": int(len(imu_rows)),
        "imu_rate_hz": round(len(imu_rows) / phase_s, 2) if phase_s > 0 else None,
        "imu_fields_updated_counts": _int_value_counts(imu_rows["imu_fields_updated"]),
        "m36_imu_aligned_rows": int(len(imu_feat_phase)),
    }
    for col in (
        "accel_norm_mps2",
        "gyro_norm_rad_s",
        "ned_specific_force_vert_residual_mps2",
        "gyro_vs_att_rate_vector_diff_rad_s",
    ):
        if col in imu_feat_phase.columns:
            status_col = col.replace("_mps2", "").replace("_rad_s", "") + "_status"
            out[col] = _num_stats(imu_feat_phase[col])
            if status_col in imu_feat_phase.columns:
                out[status_col] = _int_value_counts(imu_feat_phase[status_col])
    return out


def _describe_estimator_phase(df_phase: pd.DataFrame) -> dict[str, Any]:
    est_rows = df_phase[df_phase["message_type"] == "ESTIMATOR_STATUS"]
    lpos_rows = df_phase[df_phase["message_type"] == "LOCAL_POSITION_NED"]
    gpos_rows = df_phase[df_phase["message_type"] == "GLOBAL_POSITION_INT"]
    return {
        "est_row_count": int(len(est_rows)),
        "est_vel_ratio": _num_stats(est_rows["est_vel_ratio"]),
        "est_pos_horiz_ratio": _num_stats(est_rows["est_pos_horiz_ratio"]),
        "est_pos_vert_ratio": _num_stats(est_rows["est_pos_vert_ratio"]),
        "est_mag_ratio": _num_stats(est_rows["est_mag_ratio"]),
        "est_pos_horiz_accuracy_m": _num_stats(est_rows["est_pos_horiz_accuracy_m"]),
        "est_pos_vert_accuracy_m": _num_stats(est_rows["est_pos_vert_accuracy_m"]),
        "est_flags_value_counts": _int_value_counts(est_rows["est_flags"]),
        "est_flag_bit_counts": _decode_estimator_bit_counts(est_rows["est_flags"]),
        "local_pos_z_m": _num_stats(lpos_rows["position_z_m"]),
        "gpos_rel_alt_m": _num_stats(gpos_rows["gpos_relative_altitude_m"]),
    }


def _describe_system_phase(df_phase: pd.DataFrame) -> dict[str, Any]:
    hb_rows = df_phase[df_phase["message_type"] == "HEARTBEAT"]
    sys_rows = df_phase[df_phase["message_type"] == "SYS_STATUS"]
    base_modes = pd.to_numeric(hb_rows["hb_base_mode"], errors="coerce").dropna().astype(int).tolist()
    armed_rows = sum(1 for m in base_modes if (m & SAFETY_ARMED_FLAG) != 0)
    return {
        "heartbeat_count": int(len(hb_rows)),
        "armed_heartbeat_count": int(armed_rows),
        "px4_main_mode_counts": _int_value_counts(hb_rows["hb_px4_main_mode"]),
        "px4_sub_mode_counts": _int_value_counts(hb_rows["hb_px4_sub_mode"]),
        "hb_system_status_counts": _int_value_counts(hb_rows["hb_system_status"]),
        "sys_status_present_bits": _decode_sys_status_health_counts(sys_rows["sys_sensors_present"]),
        "sys_status_enabled_bits": _decode_sys_status_health_counts(sys_rows["sys_sensors_enabled"]),
        "sys_status_health_bits": _decode_sys_status_health_counts(sys_rows["sys_sensors_health"]),
    }


def _build_observed_summary_text(
    spec_meta: dict[str, Any],
    phases: dict[str, dict[str, Any]],
) -> str:
    if "fault_active" not in phases or "pre_fault" not in phases:
        return "Full-session analysis recorded without phase boundary metadata."
    pre = phases["pre_fault"]
    flt = phases["fault_active"]
    post = phases.get("post_recovery", {})
    unit = spec_meta.get("fault_unit")
    ftype = spec_meta.get("fault_type")

    if unit == "gps" and ftype == "off":
        return (
            f"GPS_RAW_INT dropped from {pre['gps']['gps_rate_hz']} Hz (fix_type={pre['gps']['fix_type_counts']}) "
            f"to {flt['gps']['gps_rate_hz']} Hz (fix_type={flt['gps']['fix_type_counts']}); "
            f"SYS_STATUS GPS health shifted from {pre['system']['sys_status_health_bits'].get('gps')} "
            f"to {flt['system']['sys_status_health_bits'].get('gps')}; "
            f"post-recovery restored {post.get('gps', {}).get('gps_rate_hz')} Hz "
            f"(fix_type={post.get('gps', {}).get('fix_type_counts')})."
        )
    if unit == "gps" and ftype == "wrong":
        return (
            f"GPS_RAW_INT maintained {flt['gps']['gps_rate_hz']} Hz with fix_type shifted "
            f"{pre['gps']['fix_type_counts']} -> {flt['gps']['fix_type_counts']}, "
            f"gps_position_valid={flt['gps']['gps_position_valid_counts']}, "
            f"M3.3.3 residual median={flt['gps']['m33_horizontal_residual_m']['median']} m; "
            f"post-recovery fix_type={post.get('gps', {}).get('fix_type_counts')}."
        )
    if unit == "gps" and ftype == "stuck":
        return (
            f"Handshake/recovery verification on stationary vehicle: GPS_RAW_INT maintained "
            f"{flt['gps']['gps_rate_hz']} Hz with fix_type={flt['gps']['fix_type_counts']}, "
            f"coord spans ({flt['gps']['lat_span_m']} m N, {flt['gps']['lon_span_m']} m E); "
            f"post-recovery span ({post.get('gps', {}).get('lat_span_m')} m N, "
            f"{post.get('gps', {}).get('lon_span_m')} m E)."
        )
    if unit in ("accel", "gyro"):
        return (
            f"M3.6 accel_norm median {pre['imu']['accel_norm_mps2']['median']} -> "
            f"{flt['imu']['accel_norm_mps2']['median']} m/s^2, "
            f"vert_resid std/p95 {pre['imu']['ned_specific_force_vert_residual_mps2']['p95']} -> "
            f"{flt['imu']['ned_specific_force_vert_residual_mps2']['p95']} m/s^2; "
            f"gyro_norm median {pre['imu']['gyro_norm_rad_s']['median']} -> "
            f"{flt['imu']['gyro_norm_rad_s']['median']} rad/s, "
            f"gyro_vs_att_diff p95 {pre['imu']['gyro_vs_att_rate_vector_diff_rad_s']['p95']} -> "
            f"{flt['imu']['gyro_vs_att_rate_vector_diff_rad_s']['p95']} rad/s."
        )
    return "Observed telemetry summarized per phase."


def analyze_stage_b_experiment(
    csv_path: str | os.PathLike[str],
    metadata: dict[str, Any],
) -> dict[str, Any]:
    """Analyze a Stage B SITL CSV using existing NAVGUARD loader, quality, M3.3.3, M3.4.1, and M3.6 modules."""
    dataset: TelemetryDataset = load_telemetry_csv(csv_path)
    quality = analyze_telemetry_quality(dataset)
    nav_res = extract_gps_consistency_features(dataset, config=NavigationFeatureConfig())
    anom_res = analyze_navigation_anomalies(dataset)
    m36_res = extract_multisensor_features(dataset, config=MultiSensorFeatureConfig())

    df = dataset.dataframe
    activated_ns = metadata.get("fault_activated_mono_ns")
    cleared_ns = metadata.get("fault_cleared_mono_ns")

    df_masks = _phase_mask(df["received_mono_ns"], activated_ns, cleared_ns)
    nav_df = nav_res.features_frame
    nav_masks = (
        _phase_mask(nav_df["alignment_clock_ns"], activated_ns, cleared_ns)
        if len(nav_df) > 0 and "alignment_clock_ns" in nav_df.columns
        else {k: pd.Series(dtype=bool) for k in df_masks}
    )
    imu_df = m36_res.imu_features_frame
    imu_masks = (
        _phase_mask(imu_df["alignment_clock_ns"], activated_ns, cleared_ns)
        if len(imu_df) > 0 and "alignment_clock_ns" in imu_df.columns
        else {k: pd.Series(dtype=bool) for k in df_masks}
    )
    m36_nav_df = m36_res.nav_features_frame
    m36_nav_masks = (
        _phase_mask(m36_nav_df["alignment_clock_ns"], activated_ns, cleared_ns)
        if len(m36_nav_df) > 0 and "alignment_clock_ns" in m36_nav_df.columns
        else {k: pd.Series(dtype=bool) for k in df_masks}
    )

    phases_summary: dict[str, dict[str, Any]] = {}
    for phase_name, mask in df_masks.items():
        df_phase = df[mask]
        mono_vals = pd.to_numeric(df_phase["received_mono_ns"], errors="coerce").dropna()
        phase_s = (
            float(mono_vals.iloc[-1] - mono_vals.iloc[0]) / 1e9
            if len(mono_vals) >= 2
            else 0.0
        )
        nav_phase = nav_df[nav_masks[phase_name]] if len(nav_df) > 0 else nav_df
        imu_phase = imu_df[imu_masks[phase_name]] if len(imu_df) > 0 else imu_df
        m36_nav_phase = m36_nav_df[m36_nav_masks[phase_name]] if len(m36_nav_df) > 0 else m36_nav_df
        gps_desc = _describe_gps_phase(df_phase, nav_phase, phase_s)
        gps_desc["m36_nav_aligned_rows"] = int(len(m36_nav_phase))
        if len(m36_nav_phase) > 0 and "gps_vs_gpos_speed_diff_mps" in m36_nav_phase.columns:
            gps_desc["m36_gps_vs_gpos_speed_diff_mps"] = _num_stats(m36_nav_phase["gps_vs_gpos_speed_diff_mps"])
        est_desc = _describe_estimator_phase(df_phase)
        if len(m36_nav_phase) > 0 and "est_max_innovation_ratio" in m36_nav_phase.columns:
            est_desc["m36_est_max_innovation_ratio"] = _num_stats(m36_nav_phase["est_max_innovation_ratio"])
            est_desc["m36_est_innovation_status"] = _int_value_counts(m36_nav_phase["est_innovation_status"])
        phases_summary[phase_name] = {
            "row_count": int(len(df_phase)),
            "duration_s": round(phase_s, 3),
            "gps": gps_desc,
            "imu": _describe_imu_phase(df_phase, imu_phase, phase_s),
            "estimator": est_desc,
            "system": _describe_system_phase(df_phase),
        }

    msg_counts = {
        str(k): int(v)
        for k, v in df["message_type"].value_counts(dropna=False).items()
    }
    sys_vals = sorted(
        int(x) for x in pd.to_numeric(df["src_system"], errors="coerce").dropna().unique()
    )
    comp_vals = sorted(
        int(x) for x in pd.to_numeric(df["src_component"], errors="coerce").dropna().unique()
    )

    limitations = list(quality.get("limitations", []))
    limitations.append(
        "telemetry_collector.py logs 8 core MAVLink streams only; STATUSTEXT and GNSS_INTEGRITY "
        "events are recorded separately in companion GCS metadata JSON."
    )

    missing_or_unavailable = {
        "collector_missing_expected_fields": {
            msg_type: {
                col: info["missing_count"]
                for col, info in cols.items()
                if isinstance(info, dict) and info.get("missing_count", 0) > 0
            }
            for msg_type, cols in quality.get("expected_field_completeness", {}).items()
            if any(
                isinstance(info, dict) and info.get("missing_count", 0) > 0
                for info in cols.values()
            )
        },
        "quality_limitations": limitations,
    }

    mono_all = pd.to_numeric(df["received_mono_ns"], errors="coerce").dropna()
    total_duration_s = (
        float(mono_all.iloc[-1] - mono_all.iloc[0]) / 1e9
        if len(mono_all) >= 2
        else 0.0
    )

    summary = {
        "record_count": int(len(dataset.dataframe)),
        "schema_version": dataset.schema_version,
        "duration_s": round(total_duration_s, 3),
        "quality_warnings_count": int(len(quality.get("warnings", []))),
        "m33_nav_summary": nav_res.summary,
        "m34_anomaly_summary": anom_res.summary,
        "m34_event_count": int(len(anom_res.events)),
        "m36_multisensor_summary": m36_res.summary,
        "phases": phases_summary,
    }

    return {
        "summary": summary,
        "mavlink_streams_collected": dict(sorted(msg_counts.items())),
        "source_ids": {"src_system": sys_vals, "src_component": comp_vals},
        "actual_observed_effect": _build_observed_summary_text(metadata, phases_summary),
        "missing_or_unavailable_telemetry": missing_or_unavailable,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="NAVGUARD M3.7 Stage B disarmed SITL fault-injection runner & analyzer."
    )
    parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT_DIR),
        help=f"Output directory for Stage B CSV and metadata files (default: {DEFAULT_OUTPUT_DIR})",
    )
    parser.add_argument(
        "--experiment-id",
        default=None,
        help="Optional single disarmed experiment_id to run (default: run all 5 approved disarmed runs).",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing Stage B CSV/metadata files under output-dir.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    specs = build_disarmed_m37b_specs()
    if args.experiment_id is not None:
        specs = [s for s in specs if s.experiment_id == args.experiment_id]
        if not specs:
            raise SitlFaultExperimentError(
                f"Unknown disarmed experiment_id: {args.experiment_id!r}"
            )

    results: list[dict[str, Any]] = []
    for spec in specs:
        print(f"=== Running Stage B disarmed experiment: {spec.experiment_id} ===")
        meta = run_disarmed_sitl_experiment(
            spec,
            output_dir=args.output_dir,
            overwrite=args.overwrite,
        )
        print(
            f"Completed {spec.experiment_id}: rows={meta['analysis_summary']['record_count']}, "
            f"recovery_verified={meta['recovery_outcome']['recovery_verified']}"
        )
        results.append(meta)

    print(json.dumps(
        {
            "executed": [r["experiment_id"] for r in results],
            "all_recoveries_verified": all(r["recovery_outcome"]["recovery_verified"] for r in results),
        },
        indent=2,
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
