"""Read-only MAVLink 2.0 message normalization and live vehicle state aggregation."""

from __future__ import annotations

from datetime import datetime, timezone
import math
import os
import threading
import time
from typing import Any, Literal
import uuid

# Enforce MAVLink 2.0 before importing pymavlink/telemetry_collector so extension
# fields (GPS_RAW_INT.h_acc/v_acc/yaw, SYS_STATUS.*_extended) decode cleanly.
os.environ["MAVLINK20"] = "1"

from backend.live.config import LiveMavlinkConfig
from backend.schemas.live import (
    LiveAttitudeInfo,
    LiveBarometerInfo,
    LiveConnectionState,
    LiveDerivedInfo,
    LiveEstimatorInfo,
    LiveFreshnessInfo,
    LiveGlobalPositionInfo,
    LiveGpsInfo,
    LiveImuInfo,
    LiveLocalPositionInfo,
    LiveSourceInfo,
    LiveSysStatusInfo,
    LiveTelemetrySnapshot,
    LiveVehicleInfo,
)
from telemetry_analysis.multisensor_features import (
    IMU_ACCEL_GYRO_MASK,
    IMU_MAG_MASK,
    decode_estimator_flags,
)
from telemetry_analysis.navigation_features import (
    haversine_distance_m,
    validate_wgs84_coordinates,
)
from telemetry_collector import (
    MAV_AUTOPILOT_PX4,
    UINT8_MAX,
    UINT16_MAX,
    classify_time_usec,
    clean_value,
    convert,
    is_gps_position_valid,
)

ALLOWED_LIVE_MESSAGE_TYPES: tuple[str, ...] = (
    "HEARTBEAT",
    "SYS_STATUS",
    "GPS_RAW_INT",
    "GLOBAL_POSITION_INT",
    "ATTITUDE",
    "LOCAL_POSITION_NED",
    "HIGHRES_IMU",
    "ESTIMATOR_STATUS",
    "EXTENDED_SYS_STATE",
)
_ALLOWED_SET = frozenset(ALLOWED_LIVE_MESSAGE_TYPES)

_MAV_TYPE_GCS = 6
_SAFETY_ARMED_FLAG = 128

# HIGHRES_IMU.fields_updated bitmasks (MAVLink common.xml)
_IMU_ACCEL_MASK = 0x0007
_IMU_GYRO_MASK = 0x0038
_IMU_ABS_PRESSURE_BIT = 0x0200
_IMU_DIFF_PRESSURE_BIT = 0x0400
_IMU_PRESSURE_ALT_BIT = 0x0800
_IMU_TEMPERATURE_BIT = 0x1000
_IMU_BARO_ANY_MASK = (
    _IMU_ABS_PRESSURE_BIT
    | _IMU_DIFF_PRESSURE_BIT
    | _IMU_PRESSURE_ALT_BIT
    | _IMU_TEMPERATURE_BIT
)

_STREAM_KEYS: tuple[str, ...] = (
    "heartbeat",
    "gps",
    "gpos",
    "lpn",
    "attitude",
    "imu_accel_gyro",
    "imu_mag",
    "imu_baro",
    "estimator",
    "sys_status",
    "extended_sys_state",
)


def _new_session_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"live-{stamp}-{uuid.uuid4().hex[:8]}"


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


def _finite_float_or_none(value: Any) -> float | None:
    cleaned = clean_value(value)
    if cleaned is None:
        return None
    try:
        fval = float(cleaned)
    except (TypeError, ValueError):
        return None
    return fval if math.isfinite(fval) else None


def _int_or_none(value: Any, invalid_values: tuple[int, ...] = ()) -> int | None:
    cleaned = clean_value(value, invalid_values=invalid_values)
    if cleaned is None:
        return None
    try:
        return int(cleaned)
    except (TypeError, ValueError):
        return None


def is_px4_vehicle_heartbeat(msg: Any) -> bool:
    """Return True if HEARTBEAT originates from a PX4 autopilot (not GCS/peripherals)."""
    if msg is None or msg.get_type() != "HEARTBEAT":
        return False
    autopilot = getattr(msg, "autopilot", None)
    veh_type = getattr(msg, "type", None)
    if autopilot != MAV_AUTOPILOT_PX4:
        return False
    if veh_type == _MAV_TYPE_GCS:
        return False
    return True


class LiveVehicleStateAggregator:
    """Thread-safe stateful normalizer collapsing multi-rate MAVLink packets into snapshots."""

    def __init__(self, config: LiveMavlinkConfig) -> None:
        self._config = config
        self._lock = threading.RLock()
        self._seq = 0
        self._reboot_count = 0
        self._session_id: str | None = None
        self._messages_received = 0
        self._messages_ignored = 0
        self._clear_vehicle_state_locked()

    def _clear_vehicle_state_locked(self) -> None:
        self._source = LiveSourceInfo()
        self._target_system: int | None = None
        self._target_component: int | None = None

        self._last_msg_utc: str | None = None
        self._last_msg_mono_ns: int | None = None
        self._last_heartbeat_mono_ns: int | None = None
        self._last_heartbeat_utc: str | None = None
        self._onboard_time_usec: int | None = None
        self._onboard_time_usec_domain: Literal["boot_us", "unix_epoch_us"] | None = None
        self._onboard_time_boot_ms: int | None = None
        self._last_boot_us: int | None = None
        self._stream_last_mono_ns: dict[str, int] = {}

        self._vehicle = LiveVehicleInfo()
        self._gps = LiveGpsInfo()
        self._gpos = LiveGlobalPositionInfo()
        self._lpn = LiveLocalPositionInfo()
        self._attitude = LiveAttitudeInfo()
        self._imu = LiveImuInfo()
        self._baro = LiveBarometerInfo()
        self._estimator = LiveEstimatorInfo()
        self._sys_status = LiveSysStatusInfo()

    def prepare_for_connect(self) -> None:
        """Reset vehicle state before awaiting PX4 heartbeat acquisition (no active session yet)."""
        with self._lock:
            self._clear_vehicle_state_locked()
            self._session_id = None

    def start_new_session(self) -> str:
        """Reset aggregated telemetry and explicitly allocate a new live session ID."""
        with self._lock:
            self._clear_vehicle_state_locked()
            self._session_id = _new_session_id()
            return self._session_id

    def reset_for_disconnect(self) -> None:
        """Clear target vehicle lock, stale telemetry, and active session ID after link loss."""
        with self._lock:
            self._clear_vehicle_state_locked()
            self._session_id = None

    def _trigger_reboot_locked(self) -> None:
        self._reboot_count += 1
        preserved_sys = self._target_system
        preserved_comp = self._target_component
        preserved_source = self._source.model_copy()
        self._clear_vehicle_state_locked()
        self._target_system = preserved_sys
        self._target_component = preserved_comp
        self._source = preserved_source
        self._session_id = _new_session_id()

    @property
    def target_system(self) -> int | None:
        with self._lock:
            return self._target_system

    @property
    def target_component(self) -> int | None:
        with self._lock:
            return self._target_component

    @property
    def session_id(self) -> str | None:
        with self._lock:
            return self._session_id

    @property
    def last_heartbeat_mono_ns(self) -> int | None:
        with self._lock:
            return self._last_heartbeat_mono_ns

    @property
    def last_heartbeat_utc(self) -> str | None:
        with self._lock:
            return self._last_heartbeat_utc

    @property
    def last_msg_mono_ns(self) -> int | None:
        with self._lock:
            return self._last_msg_mono_ns

    @property
    def last_msg_utc(self) -> str | None:
        with self._lock:
            return self._last_msg_utc

    @property
    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "messages_received": self._messages_received,
                "messages_ignored": self._messages_ignored,
                "reboot_count": self._reboot_count,
                "snapshots_published": self._seq,
            }

    def ingest(
        self,
        msg: Any,
        *,
        received_mono_ns: int | None = None,
        received_at_utc: str | None = None,
    ) -> tuple[bool, bool]:
        """Validate, normalize, and fold one MAVLink message into vehicle state.

        Returns ``(accepted, reboot_detected)``.
        """
        if msg is None:
            return False, False
        msg_type = msg.get_type() if hasattr(msg, "get_type") else None
        if not msg_type or msg_type == "BAD_DATA" or msg_type not in _ALLOWED_SET:
            with self._lock:
                self._messages_ignored += 1
            return False, False

        mono_ns = received_mono_ns if received_mono_ns is not None else time.monotonic_ns()
        utc_iso = (
            received_at_utc
            if received_at_utc is not None
            else datetime.now(timezone.utc).isoformat()
        )
        src_sys = _msg_src_system(msg)
        src_comp = _msg_src_component(msg)

        with self._lock:
            if msg_type == "HEARTBEAT":
                if not is_px4_vehicle_heartbeat(msg):
                    self._messages_ignored += 1
                    return False, False
                if self._target_system is not None and src_sys != self._target_system:
                    self._messages_ignored += 1
                    return False, False
                if (
                    self._target_component is not None
                    and src_comp is not None
                    and src_comp != self._target_component
                ):
                    self._messages_ignored += 1
                    return False, False
                if self._target_system is None:
                    self._target_system = src_sys
                    self._target_component = src_comp if src_comp is not None else 1
                if self._session_id is None:
                    self._session_id = _new_session_id()
            else:
                if self._target_system is None:
                    self._messages_ignored += 1
                    return False, False
                if src_sys != self._target_system:
                    self._messages_ignored += 1
                    return False, False
                if (
                    self._target_component is not None
                    and src_comp is not None
                    and src_comp != self._target_component
                ):
                    self._messages_ignored += 1
                    return False, False

            reboot_detected = self._detect_reboot_locked(msg, msg_type)
            if reboot_detected:
                self._trigger_reboot_locked()

            self._messages_received += 1
            self._last_msg_mono_ns = mono_ns
            self._last_msg_utc = utc_iso

            if msg_type == "HEARTBEAT":
                self._ingest_heartbeat_locked(msg, mono_ns, utc_iso, src_sys, src_comp)
            elif msg_type == "EXTENDED_SYS_STATE":
                self._ingest_extended_sys_state_locked(msg, mono_ns)
            elif msg_type == "GPS_RAW_INT":
                self._ingest_gps_raw_int_locked(msg, mono_ns)
            elif msg_type == "GLOBAL_POSITION_INT":
                self._ingest_global_position_int_locked(msg, mono_ns)
            elif msg_type == "LOCAL_POSITION_NED":
                self._ingest_local_position_ned_locked(msg, mono_ns)
            elif msg_type == "ATTITUDE":
                self._ingest_attitude_locked(msg, mono_ns)
            elif msg_type == "HIGHRES_IMU":
                self._ingest_highres_imu_locked(msg, mono_ns)
            elif msg_type == "ESTIMATOR_STATUS":
                self._ingest_estimator_status_locked(msg, mono_ns)
            elif msg_type == "SYS_STATUS":
                self._ingest_sys_status_locked(msg, mono_ns)

            return True, reboot_detected

    def _detect_reboot_locked(self, msg: Any, msg_type: str) -> bool:
        if msg_type in ("ATTITUDE", "GLOBAL_POSITION_INT", "LOCAL_POSITION_NED"):
            boot_ms = _int_or_none(getattr(msg, "time_boot_ms", None))
            if (
                boot_ms is not None
                and self._onboard_time_boot_ms is not None
                and boot_ms + self._config.clock_reboot_drop_ms < self._onboard_time_boot_ms
            ):
                return True
        elif msg_type in ("HIGHRES_IMU", "ESTIMATOR_STATUS"):
            usec, domain = classify_time_usec(getattr(msg, "time_usec", None))
            if (
                usec is not None
                and domain == "boot_us"
                and self._last_boot_us is not None
                and usec + (self._config.clock_reboot_drop_ms * 1000) < self._last_boot_us
            ):
                return True
        return False

    def _ingest_heartbeat_locked(
        self,
        msg: Any,
        mono_ns: int,
        utc_iso: str,
        src_sys: int | None,
        src_comp: int | None,
    ) -> None:
        self._last_heartbeat_mono_ns = mono_ns
        self._last_heartbeat_utc = utc_iso
        self._stream_last_mono_ns["heartbeat"] = mono_ns

        base_mode = _int_or_none(getattr(msg, "base_mode", None))
        custom_mode = _int_or_none(getattr(msg, "custom_mode", None))
        autopilot = _int_or_none(getattr(msg, "autopilot", None))
        is_px4 = autopilot == MAV_AUTOPILOT_PX4

        self._source = LiveSourceInfo(
            src_system=src_sys,
            src_component=src_comp,
            autopilot=autopilot,
            vehicle_type=_int_or_none(getattr(msg, "type", None)),
            mavlink_version=_int_or_none(getattr(msg, "mavlink_version", None)),
        )
        self._vehicle = LiveVehicleInfo(
            armed=(bool(base_mode & _SAFETY_ARMED_FLAG) if base_mode is not None else None),
            base_mode=base_mode,
            custom_mode=custom_mode,
            px4_main_mode=(
                (custom_mode >> 16) & 0xFF if is_px4 and custom_mode is not None else None
            ),
            px4_sub_mode=(
                (custom_mode >> 24) & 0xFF if is_px4 and custom_mode is not None else None
            ),
            system_status=_int_or_none(getattr(msg, "system_status", None)),
            landed_state=self._vehicle.landed_state,
        )

    def _ingest_extended_sys_state_locked(self, msg: Any, mono_ns: int) -> None:
        self._stream_last_mono_ns["extended_sys_state"] = mono_ns
        self._vehicle = self._vehicle.model_copy(
            update={"landed_state": _int_or_none(getattr(msg, "landed_state", None))}
        )

    def _ingest_gps_raw_int_locked(self, msg: Any, mono_ns: int) -> None:
        self._stream_last_mono_ns["gps"] = mono_ns
        time_usec, domain = classify_time_usec(getattr(msg, "time_usec", None))
        if time_usec is not None:
            self._onboard_time_usec = time_usec
            self._onboard_time_usec_domain = domain  # type: ignore[assignment]

        fix_type = _int_or_none(getattr(msg, "fix_type", None))
        self._gps = LiveGpsInfo(
            latitude_deg=convert(getattr(msg, "lat", None), 1e7),
            longitude_deg=convert(getattr(msg, "lon", None), 1e7),
            altitude_msl_m=convert(getattr(msg, "alt", None), 1000.0),
            alt_ellipsoid_m=convert(getattr(msg, "alt_ellipsoid", None), 1000.0),
            fix_type=fix_type,
            position_valid=is_gps_position_valid(fix_type) if fix_type is not None else None,
            satellites_visible=_int_or_none(
                getattr(msg, "satellites_visible", None), invalid_values=(UINT8_MAX,)
            ),
            hdop=convert(getattr(msg, "eph", None), 100.0, invalid_values=(UINT16_MAX,)),
            vdop=convert(getattr(msg, "epv", None), 100.0, invalid_values=(UINT16_MAX,)),
            h_acc_m=convert(getattr(msg, "h_acc", None), 1000.0),
            v_acc_m=convert(getattr(msg, "v_acc", None), 1000.0),
            vel_acc_mps=convert(getattr(msg, "vel_acc", None), 1000.0),
            velocity_mps=convert(
                getattr(msg, "vel", None), 100.0, invalid_values=(UINT16_MAX,)
            ),
            course_deg=convert(
                getattr(msg, "cog", None), 100.0, invalid_values=(UINT16_MAX,)
            ),
            yaw_deg=convert(
                getattr(msg, "yaw", None), 100.0, invalid_values=(0, UINT16_MAX)
            ),
            fresh=True,
        )

    def _ingest_global_position_int_locked(self, msg: Any, mono_ns: int) -> None:
        self._stream_last_mono_ns["gpos"] = mono_ns
        boot_ms = _int_or_none(getattr(msg, "time_boot_ms", None))
        if boot_ms is not None:
            self._onboard_time_boot_ms = boot_ms

        self._gpos = LiveGlobalPositionInfo(
            latitude_deg=convert(getattr(msg, "lat", None), 1e7),
            longitude_deg=convert(getattr(msg, "lon", None), 1e7),
            altitude_msl_m=convert(getattr(msg, "alt", None), 1000.0),
            relative_alt_m=convert(getattr(msg, "relative_alt", None), 1000.0),
            vx_mps=convert(getattr(msg, "vx", None), 100.0),
            vy_mps=convert(getattr(msg, "vy", None), 100.0),
            vz_mps=convert(getattr(msg, "vz", None), 100.0),
            heading_deg=convert(
                getattr(msg, "hdg", None), 100.0, invalid_values=(UINT16_MAX,)
            ),
            fresh=True,
        )

    def _ingest_local_position_ned_locked(self, msg: Any, mono_ns: int) -> None:
        self._stream_last_mono_ns["lpn"] = mono_ns
        boot_ms = _int_or_none(getattr(msg, "time_boot_ms", None))
        if boot_ms is not None:
            self._onboard_time_boot_ms = boot_ms

        self._lpn = LiveLocalPositionInfo(
            north_m=_finite_float_or_none(getattr(msg, "x", None)),
            east_m=_finite_float_or_none(getattr(msg, "y", None)),
            down_m=_finite_float_or_none(getattr(msg, "z", None)),
            vx_mps=_finite_float_or_none(getattr(msg, "vx", None)),
            vy_mps=_finite_float_or_none(getattr(msg, "vy", None)),
            vz_mps=_finite_float_or_none(getattr(msg, "vz", None)),
            fresh=True,
        )

    def _ingest_attitude_locked(self, msg: Any, mono_ns: int) -> None:
        self._stream_last_mono_ns["attitude"] = mono_ns
        boot_ms = _int_or_none(getattr(msg, "time_boot_ms", None))
        if boot_ms is not None:
            self._onboard_time_boot_ms = boot_ms

        self._attitude = LiveAttitudeInfo(
            roll_rad=_finite_float_or_none(getattr(msg, "roll", None)),
            pitch_rad=_finite_float_or_none(getattr(msg, "pitch", None)),
            yaw_rad=_finite_float_or_none(getattr(msg, "yaw", None)),
            roll_speed_rad_s=_finite_float_or_none(getattr(msg, "rollspeed", None)),
            pitch_speed_rad_s=_finite_float_or_none(getattr(msg, "pitchspeed", None)),
            yaw_speed_rad_s=_finite_float_or_none(getattr(msg, "yawspeed", None)),
            fresh=True,
        )

    def _ingest_highres_imu_locked(self, msg: Any, mono_ns: int) -> None:
        time_usec, domain = classify_time_usec(getattr(msg, "time_usec", None))
        if time_usec is not None:
            self._onboard_time_usec = time_usec
            self._onboard_time_usec_domain = domain  # type: ignore[assignment]
            if domain == "boot_us":
                self._last_boot_us = time_usec

        fields_updated = _int_or_none(getattr(msg, "fields_updated", None))
        if fields_updated is None:
            # Never fabricate freshness when fields_updated bitmask is absent.
            self._imu = self._imu.model_copy(
                update={"fields_updated": None, "accel_gyro_fresh": False, "mag_fresh": False}
            )
            self._baro = self._baro.model_copy(update={"baro_fresh": False})
            return

        imu_updates: dict[str, Any] = {"fields_updated": fields_updated}
        if (fields_updated & IMU_ACCEL_GYRO_MASK) == IMU_ACCEL_GYRO_MASK or (
            fields_updated & (_IMU_ACCEL_MASK | _IMU_GYRO_MASK)
        ):
            self._stream_last_mono_ns["imu_accel_gyro"] = mono_ns
            if fields_updated & 0x0001:
                imu_updates["accel_x_mps2"] = _finite_float_or_none(getattr(msg, "xacc", None))
            if fields_updated & 0x0002:
                imu_updates["accel_y_mps2"] = _finite_float_or_none(getattr(msg, "yacc", None))
            if fields_updated & 0x0004:
                imu_updates["accel_z_mps2"] = _finite_float_or_none(getattr(msg, "zacc", None))
            if fields_updated & 0x0008:
                imu_updates["gyro_x_rad_s"] = _finite_float_or_none(getattr(msg, "xgyro", None))
            if fields_updated & 0x0010:
                imu_updates["gyro_y_rad_s"] = _finite_float_or_none(getattr(msg, "ygyro", None))
            if fields_updated & 0x0020:
                imu_updates["gyro_z_rad_s"] = _finite_float_or_none(getattr(msg, "zgyro", None))

        if fields_updated & IMU_MAG_MASK:
            self._stream_last_mono_ns["imu_mag"] = mono_ns
            if fields_updated & 0x0040:
                imu_updates["mag_x_gauss"] = _finite_float_or_none(getattr(msg, "xmag", None))
            if fields_updated & 0x0080:
                imu_updates["mag_y_gauss"] = _finite_float_or_none(getattr(msg, "ymag", None))
            if fields_updated & 0x0100:
                imu_updates["mag_z_gauss"] = _finite_float_or_none(getattr(msg, "zmag", None))

        self._imu = self._imu.model_copy(update=imu_updates)

        if fields_updated & _IMU_BARO_ANY_MASK:
            self._stream_last_mono_ns["imu_baro"] = mono_ns
            baro_updates: dict[str, Any] = {}
            if fields_updated & _IMU_ABS_PRESSURE_BIT:
                baro_updates["abs_pressure_hpa"] = _finite_float_or_none(
                    getattr(msg, "abs_pressure", None)
                )
            if fields_updated & _IMU_DIFF_PRESSURE_BIT:
                baro_updates["diff_pressure_hpa"] = _finite_float_or_none(
                    getattr(msg, "diff_pressure", None)
                )
            if fields_updated & _IMU_PRESSURE_ALT_BIT:
                baro_updates["pressure_alt_m"] = _finite_float_or_none(
                    getattr(msg, "pressure_alt", None)
                )
            if fields_updated & _IMU_TEMPERATURE_BIT:
                baro_updates["temperature_c"] = _finite_float_or_none(
                    getattr(msg, "temperature", None)
                )
            self._baro = self._baro.model_copy(update=baro_updates)

    def _ingest_estimator_status_locked(self, msg: Any, mono_ns: int) -> None:
        self._stream_last_mono_ns["estimator"] = mono_ns
        time_usec, domain = classify_time_usec(getattr(msg, "time_usec", None))
        if time_usec is not None:
            self._onboard_time_usec = time_usec
            self._onboard_time_usec_domain = domain  # type: ignore[assignment]
            if domain == "boot_us":
                self._last_boot_us = time_usec

        flags_int = _int_or_none(getattr(msg, "flags", None))
        self._estimator = LiveEstimatorInfo(
            flags=flags_int,
            decoded_flags=decode_estimator_flags(flags_int) if flags_int is not None else {},
            vel_ratio=_finite_float_or_none(getattr(msg, "vel_ratio", None)),
            pos_horiz_ratio=_finite_float_or_none(getattr(msg, "pos_horiz_ratio", None)),
            pos_vert_ratio=_finite_float_or_none(getattr(msg, "pos_vert_ratio", None)),
            mag_ratio=_finite_float_or_none(getattr(msg, "mag_ratio", None)),
            hagl_ratio=_finite_float_or_none(getattr(msg, "hagl_ratio", None)),
            tas_ratio=_finite_float_or_none(getattr(msg, "tas_ratio", None)),
            pos_horiz_accuracy_m=_finite_float_or_none(
                getattr(msg, "pos_horiz_accuracy", None)
            ),
            pos_vert_accuracy_m=_finite_float_or_none(
                getattr(msg, "pos_vert_accuracy", None)
            ),
            fresh=True,
        )

    def _ingest_sys_status_locked(self, msg: Any, mono_ns: int) -> None:
        self._stream_last_mono_ns["sys_status"] = mono_ns
        self._sys_status = LiveSysStatusInfo(
            sensors_present=_int_or_none(
                getattr(msg, "onboard_control_sensors_present", None)
            ),
            sensors_enabled=_int_or_none(
                getattr(msg, "onboard_control_sensors_enabled", None)
            ),
            sensors_health=_int_or_none(
                getattr(msg, "onboard_control_sensors_health", None)
            ),
            sensors_present_extended=_int_or_none(
                getattr(msg, "onboard_control_sensors_present_extended", None)
            ),
            sensors_enabled_extended=_int_or_none(
                getattr(msg, "onboard_control_sensors_enabled_extended", None)
            ),
            sensors_health_extended=_int_or_none(
                getattr(msg, "onboard_control_sensors_health_extended", None)
            ),
            cpu_load_pct=convert(getattr(msg, "load", None), 10.0),
            battery_voltage_v=convert(
                getattr(msg, "voltage_battery", None), 1000.0, invalid_values=(UINT16_MAX,)
            ),
            battery_current_a=convert(
                getattr(msg, "current_battery", None), 100.0, invalid_values=(-1,)
            ),
            battery_remaining_pct=_int_or_none(
                getattr(msg, "battery_remaining", None), invalid_values=(-1,)
            ),
            drop_rate_comm_pct=convert(getattr(msg, "drop_rate_comm", None), 100.0),
            errors_comm=_int_or_none(getattr(msg, "errors_comm", None)),
            fresh=True,
        )

    def build_snapshot(
        self,
        connection_state: LiveConnectionState,
        *,
        now_mono_ns: int | None = None,
        published_at_utc: str | None = None,
    ) -> LiveTelemetrySnapshot:
        """Build an immutable normalized snapshot with exact stream ages and freshness flags."""
        mono_ns = now_mono_ns if now_mono_ns is not None else time.monotonic_ns()
        utc_iso = (
            published_at_utc
            if published_at_utc is not None
            else datetime.now(timezone.utc).isoformat()
        )
        stale_warn_ns = int(self._config.stale_warn_s * 1_000_000_000)

        with self._lock:
            self._seq += 1
            ages_ms: dict[str, float | None] = {}
            fresh_map: dict[str, bool] = {}

            for key in _STREAM_KEYS:
                last_ns = self._stream_last_mono_ns.get(key)
                if last_ns is None:
                    ages_ms[key] = None
                    fresh_map[key] = False
                else:
                    age_ns = max(0, mono_ns - last_ns)
                    ages_ms[key] = round(age_ns / 1_000_000.0, 3)
                    fresh_map[key] = age_ns <= stale_warn_ns

            hb_fresh = fresh_map["heartbeat"]
            is_stale = (connection_state != "LIVE") or (not hb_fresh)

            gps_info = self._gps.model_copy(update={"fresh": fresh_map["gps"]})
            gpos_info = self._gpos.model_copy(update={"fresh": fresh_map["gpos"]})
            lpn_info = self._lpn.model_copy(update={"fresh": fresh_map["lpn"]})
            att_info = self._attitude.model_copy(update={"fresh": fresh_map["attitude"]})
            imu_info = self._imu.model_copy(
                update={
                    "accel_gyro_fresh": fresh_map["imu_accel_gyro"],
                    "mag_fresh": fresh_map["imu_mag"],
                }
            )
            baro_info = self._baro.model_copy(update={"baro_fresh": fresh_map["imu_baro"]})
            est_info = self._estimator.model_copy(update={"fresh": fresh_map["estimator"]})
            sys_info = self._sys_status.model_copy(update={"fresh": fresh_map["sys_status"]})

            derived = self._compute_derived_locked(
                gps_info=gps_info,
                gpos_info=gpos_info,
                lpn_info=lpn_info,
            )

            return LiveTelemetrySnapshot(
                seq=self._seq,
                session_id=self._session_id,
                connection_state=connection_state,
                read_only=True,
                published_at_utc=utc_iso,
                published_mono_ns=mono_ns,
                source=self._source.model_copy(),
                freshness=LiveFreshnessInfo(
                    last_msg_utc=self._last_msg_utc,
                    last_msg_mono_ns=self._last_msg_mono_ns,
                    last_heartbeat_mono_ns=self._last_heartbeat_mono_ns,
                    onboard_time_usec=self._onboard_time_usec,
                    onboard_time_usec_domain=self._onboard_time_usec_domain,
                    onboard_time_boot_ms=self._onboard_time_boot_ms,
                    stream_ages_ms=ages_ms,
                    is_stale=is_stale,
                ),
                vehicle=self._vehicle.model_copy(),
                gps=gps_info,
                global_position=gpos_info,
                local_position=lpn_info,
                attitude=att_info,
                imu=imu_info,
                barometer=baro_info,
                estimator=est_info,
                sys_status=sys_info,
                derived=derived,
            )

    def _compute_derived_locked(
        self,
        *,
        gps_info: LiveGpsInfo,
        gpos_info: LiveGlobalPositionInfo,
        lpn_info: LiveLocalPositionInfo,
    ) -> LiveDerivedInfo:
        gps_speed = gps_info.velocity_mps if gps_info.fresh else None
        gpos_speed = (
            math.hypot(gpos_info.vx_mps, gpos_info.vy_mps)
            if (gpos_info.fresh and gpos_info.vx_mps is not None and gpos_info.vy_mps is not None)
            else None
        )
        local_speed = (
            math.hypot(lpn_info.vx_mps, lpn_info.vy_mps)
            if (lpn_info.fresh and lpn_info.vx_mps is not None and lpn_info.vy_mps is not None)
            else None
        )

        horizontal_residual_m: float | None = None
        gps_mono = self._stream_last_mono_ns.get("gps")
        gpos_mono = self._stream_last_mono_ns.get("gpos")
        if (
            gps_info.fresh
            and gpos_info.fresh
            and gps_mono is not None
            and gpos_mono is not None
            and abs(gps_mono - gpos_mono) <= self._config.gps_gpos_max_skew_ns
            and gps_info.fix_type is not None
            and gps_info.fix_type >= 3
        ):
            ok_gps, _ = validate_wgs84_coordinates(
                gps_info.latitude_deg, gps_info.longitude_deg, reject_zero_origin=True
            )
            ok_gpos, _ = validate_wgs84_coordinates(
                gpos_info.latitude_deg, gpos_info.longitude_deg, reject_zero_origin=True
            )
            if ok_gps and ok_gpos:
                horizontal_residual_m = round(
                    haversine_distance_m(
                        float(gps_info.latitude_deg),  # type: ignore[arg-type]
                        float(gps_info.longitude_deg),  # type: ignore[arg-type]
                        float(gpos_info.latitude_deg),  # type: ignore[arg-type]
                        float(gpos_info.longitude_deg),  # type: ignore[arg-type]
                    ),
                    4,
                )

        return LiveDerivedInfo(
            horizontal_residual_m=horizontal_residual_m,
            gps_ground_speed_mps=round(gps_speed, 4) if gps_speed is not None else None,
            gpos_ground_speed_mps=round(gpos_speed, 4) if gpos_speed is not None else None,
            local_ground_speed_mps=round(local_speed, 4) if local_speed is not None else None,
        )
