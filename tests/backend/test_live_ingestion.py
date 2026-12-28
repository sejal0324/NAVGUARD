"""Comprehensive offline mocked tests for Phase L1 read-only live MAVLink ingestion."""

from __future__ import annotations

import asyncio
import errno
import math
import queue
import threading
import time
from typing import Any

from fastapi.testclient import TestClient
from pymavlink.dialects.v20 import common as mavlink2
import pytest

from backend.config import BackendSettings, load_settings_from_env
from backend.errors import BackendApiError
from backend.live.broadcaster import LiveTelemetryBroadcaster
from backend.live.config import LiveMavlinkConfig
from backend.live.normalizer import (
    ALLOWED_LIVE_MESSAGE_TYPES,
    LiveVehicleStateAggregator,
)
from backend.live.receiver import LivePortConflictError, MavlinkLiveReceiver
from backend.live.service import LiveTelemetryService
from backend.main import create_app


def _with_src(msg: Any, sys_id: int = 1, comp_id: int = 1) -> Any:
    msg._header.srcSystem = sys_id
    msg._header.srcComponent = comp_id
    return msg


def _px4_heartbeat(
    *,
    sys_id: int = 1,
    comp_id: int = 1,
    armed: bool = False,
    main_mode: int = 4,
    sub_mode: int = 3,
    autopilot: int = mavlink2.MAV_AUTOPILOT_PX4,
    veh_type: int = mavlink2.MAV_TYPE_QUADROTOR,
) -> Any:
    base_mode = mavlink2.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED | (
        mavlink2.MAV_MODE_FLAG_SAFETY_ARMED if armed else 0
    )
    custom_mode = (main_mode << 16) | (sub_mode << 24)
    return _with_src(
        mavlink2.MAVLink_heartbeat_message(
            type=veh_type,
            autopilot=autopilot,
            base_mode=base_mode,
            custom_mode=custom_mode,
            system_status=mavlink2.MAV_STATE_ACTIVE,
            mavlink_version=3,
        ),
        sys_id=sys_id,
        comp_id=comp_id,
    )


class _StrictReadOnlyMockConnection:
    """Mock MAVLink connection that raises AssertionError if any TX attribute is touched."""

    def __init__(self, initial_messages: list[Any] | None = None) -> None:
        self._queue: queue.Queue[Any] = queue.Queue()
        for msg in initial_messages or []:
            self._queue.put(msg)
        self.closed = False
        self.close_count = 0
        self.tx_attempts: list[str] = []

    def push(self, msg: Any) -> None:
        self._queue.put(msg)

    def push_error(self, err: BaseException) -> None:
        self._queue.put(err)

    @property
    def mav(self) -> Any:
        self.tx_attempts.append("mav")
        raise AssertionError("Read-only live receiver must never access conn.mav!")

    def __getattr__(self, name: str) -> Any:
        if "send" in name.lower() or "write" in name.lower() or "param" in name.lower():
            self.tx_attempts.append(name)
            raise AssertionError(f"Read-only live receiver must never call {name}!")
        raise AttributeError(name)

    def recv_match(
        self,
        type: Any = None,
        blocking: bool = False,
        timeout: float | None = None,
    ) -> Any:
        if type is not None and not isinstance(type, (list, set, str)):
            raise TypeError(
                f"pymavlink recv_match requires type to be list, set, or str, got {type.__class__.__name__}"
            )
        if self.closed:
            return None
        try:
            item = (
                self._queue.get(block=True, timeout=timeout)
                if blocking
                else self._queue.get_nowait()
            )
        except queue.Empty:
            return None

        if isinstance(item, BaseException):
            raise item
        return item

    def close(self) -> None:
        self.closed = True
        self.close_count += 1


class _ManualClock:
    def __init__(self, start_ns: int = 10_000_000_000) -> None:
        self._lock = threading.Lock()
        self._now_ns = start_ns

    def __call__(self) -> int:
        with self._lock:
            return self._now_ns

    def advance_s(self, seconds: float) -> int:
        with self._lock:
            self._now_ns += int(seconds * 1_000_000_000)
            return self._now_ns


def _make_config(**overrides: Any) -> LiveMavlinkConfig:
    defaults: dict[str, Any] = {
        "enabled": True,
        "auto_start": False,
        "connection_str": "udpin:0.0.0.0:14540",
        "publish_hz": 20.0,
        "stale_warn_s": 0.2,
        "stale_disconnect_s": 0.5,
        "recv_poll_timeout_s": 0.02,
        "reconnect_backoff_initial_s": 0.05,
        "reconnect_backoff_max_s": 0.2,
    }
    defaults.update(overrides)
    return LiveMavlinkConfig(**defaults)


def test_normalizer_converts_units_sentinels_and_derived_residual() -> None:
    cfg = _make_config()
    agg = LiveVehicleStateAggregator(cfg)
    t0 = 1_000_000_000

    accepted, reboot = agg.ingest(_px4_heartbeat(armed=True), received_mono_ns=t0)
    assert accepted is True
    assert reboot is False

    # GPS_RAW_INT with valid 3D fix + extension fields
    gps_msg = _with_src(
        mavlink2.MAVLink_gps_raw_int_message(
            time_usec=2_500_000,
            fix_type=3,
            lat=473979714,
            lon=85461641,
            alt=488155,
            eph=70,
            epv=110,
            vel=250,
            cog=12345,
            satellites_visible=10,
            alt_ellipsoid=535200,
            h_acc=900,
            v_acc=1780,
            vel_acc=400,
            hdg_acc=0,
            yaw=36000,
        )
    )
    assert agg.ingest(gps_msg, received_mono_ns=t0 + 10_000_000) == (True, False)

    # GLOBAL_POSITION_INT shifted slightly to verify non-zero haversine residual
    gpos_msg = _with_src(
        mavlink2.MAVLink_global_position_int_message(
            time_boot_ms=2500,
            lat=473981514,  # ~20 m North
            lon=85461641,
            alt=488200,
            relative_alt=15100,
            vx=300,
            vy=400,
            vz=-50,
            hdg=9050,
        )
    )
    assert agg.ingest(gpos_msg, received_mono_ns=t0 + 15_000_000) == (True, False)

    lpn_msg = _with_src(
        mavlink2.MAVLink_local_position_ned_message(
            time_boot_ms=2510,
            x=10.5,
            y=-4.25,
            z=-15.1,
            vx=3.0,
            vy=4.0,
            vz=-0.5,
        )
    )
    assert agg.ingest(lpn_msg, received_mono_ns=t0 + 20_000_000) == (True, False)

    att_msg = _with_src(
        mavlink2.MAVLink_attitude_message(
            time_boot_ms=2520,
            roll=0.1,
            pitch=-0.05,
            yaw=1.57,
            rollspeed=0.01,
            pitchspeed=-0.02,
            yawspeed=0.03,
        )
    )
    assert agg.ingest(att_msg, received_mono_ns=t0 + 25_000_000) == (True, False)

    est_msg = _with_src(
        mavlink2.MAVLink_estimator_status_message(
            time_usec=2_525_000,
            flags=1 | 2 | 16 | 512,
            vel_ratio=0.12,
            pos_horiz_ratio=0.08,
            pos_vert_ratio=0.05,
            mag_ratio=0.1,
            hagl_ratio=float("nan"),
            tas_ratio=float("nan"),
            pos_horiz_accuracy=0.42,
            pos_vert_accuracy=0.75,
        )
    )
    assert agg.ingest(est_msg, received_mono_ns=t0 + 30_000_000) == (True, False)

    sys_msg = _with_src(
        mavlink2.MAVLink_sys_status_message(
            onboard_control_sensors_present=0xFF,
            onboard_control_sensors_enabled=0x7F,
            onboard_control_sensors_health=0x7F,
            load=255,
            voltage_battery=16200,
            current_battery=-1,
            battery_remaining=-1,
            drop_rate_comm=125,
            errors_comm=2,
            errors_count1=0,
            errors_count2=0,
            errors_count3=0,
            errors_count4=0,
        )
    )
    assert agg.ingest(sys_msg, received_mono_ns=t0 + 35_000_000) == (True, False)

    ext_msg = _with_src(
        mavlink2.MAVLink_extended_sys_state_message(
            vtol_state=0,
            landed_state=mavlink2.MAV_LANDED_STATE_IN_AIR,
        )
    )
    assert agg.ingest(ext_msg, received_mono_ns=t0 + 40_000_000) == (True, False)

    snap = agg.build_snapshot("LIVE", now_mono_ns=t0 + 50_000_000)
    assert snap.read_only is True
    assert snap.source.src_system == 1
    assert snap.source.src_component == 1
    assert snap.source.autopilot == mavlink2.MAV_AUTOPILOT_PX4
    assert snap.vehicle.armed is True
    assert snap.vehicle.px4_main_mode == 4
    assert snap.vehicle.px4_sub_mode == 3
    assert snap.vehicle.landed_state == mavlink2.MAV_LANDED_STATE_IN_AIR

    assert snap.gps.latitude_deg == pytest.approx(47.3979714)
    assert snap.gps.longitude_deg == pytest.approx(8.5461641)
    assert snap.gps.altitude_msl_m == pytest.approx(488.155)
    assert snap.gps.h_acc_m == pytest.approx(0.9)
    assert snap.gps.hdop == pytest.approx(0.7)
    assert snap.gps.satellites_visible == 10
    assert snap.gps.position_valid is True
    assert snap.gps.yaw_deg == pytest.approx(360.0)

    assert snap.global_position.relative_alt_m == pytest.approx(15.1)
    assert snap.global_position.heading_deg == pytest.approx(90.5)
    assert snap.local_position.north_m == pytest.approx(10.5)
    assert snap.local_position.down_m == pytest.approx(-15.1)
    assert snap.attitude.roll_rad == pytest.approx(0.1)

    assert snap.estimator.decoded_flags["ESTIMATOR_POS_HORIZ_ABS"] is True
    assert snap.estimator.hagl_ratio is None
    assert snap.estimator.tas_ratio is None

    assert snap.sys_status.cpu_load_pct == pytest.approx(25.5)
    assert snap.sys_status.battery_voltage_v == pytest.approx(16.2)
    assert snap.sys_status.battery_current_a is None
    assert snap.sys_status.battery_remaining_pct is None
    assert snap.sys_status.drop_rate_comm_pct == pytest.approx(1.25)

    assert snap.derived.gpos_ground_speed_mps == pytest.approx(5.0)
    assert snap.derived.local_ground_speed_mps == pytest.approx(5.0)
    assert snap.derived.gps_ground_speed_mps == pytest.approx(2.5)
    assert snap.derived.horizontal_residual_m == pytest.approx(20.015, abs=0.2)
    assert snap.freshness.is_stale is False


def test_normalizer_sentinels_and_no_gps_residual_suppression() -> None:
    agg = LiveVehicleStateAggregator(_make_config())
    t0 = 5_000_000_000
    agg.ingest(_px4_heartbeat(armed=False), received_mono_ns=t0)

    # Sentinels: time_usec=0 (valid boot_us), fix_type=1, UINT8_MAX, UINT16_MAX
    gps_no_fix = _with_src(
        mavlink2.MAVLink_gps_raw_int_message(
            time_usec=0,
            fix_type=1,
            lat=0,
            lon=0,
            alt=0,
            eph=65535,
            epv=65535,
            vel=65535,
            cog=65535,
            satellites_visible=255,
            yaw=0,
        )
    )
    agg.ingest(gps_no_fix, received_mono_ns=t0 + 10_000_000)

    gpos_msg = _with_src(
        mavlink2.MAVLink_global_position_int_message(
            time_boot_ms=100,
            lat=473979714,
            lon=85461641,
            alt=488000,
            relative_alt=0,
            vx=0,
            vy=0,
            vz=0,
            hdg=65535,
        )
    )
    agg.ingest(gpos_msg, received_mono_ns=t0 + 15_000_000)

    snap = agg.build_snapshot("LIVE", now_mono_ns=t0 + 20_000_000)
    assert snap.freshness.onboard_time_usec == 0
    assert snap.freshness.onboard_time_usec_domain == "boot_us"
    assert snap.gps.position_valid is False
    assert snap.gps.satellites_visible is None
    assert snap.gps.hdop is None
    assert snap.gps.vdop is None
    assert snap.gps.velocity_mps is None
    assert snap.gps.course_deg is None
    assert snap.gps.yaw_deg is None
    assert snap.global_position.heading_deg is None
    assert snap.derived.horizontal_residual_m is None

    # UNIX epoch clock domain (>= 1e15 us)
    epoch_us = 1_796_570_000_000_000
    gps_epoch = _with_src(
        mavlink2.MAVLink_gps_raw_int_message(
            time_usec=epoch_us,
            fix_type=3,
            lat=473979714,
            lon=85461641,
            alt=488000,
            eph=70,
            epv=110,
            vel=0,
            cog=0,
            satellites_visible=10,
        )
    )
    agg.ingest(gps_epoch, received_mono_ns=t0 + 30_000_000)
    snap2 = agg.build_snapshot("LIVE", now_mono_ns=t0 + 35_000_000)
    assert snap2.freshness.onboard_time_usec == epoch_us
    assert snap2.freshness.onboard_time_usec_domain == "unix_epoch_us"


def test_source_filtering_rejects_gcs_and_foreign_systems() -> None:
    agg = LiveVehicleStateAggregator(_make_config())
    t0 = 1_000_000_000

    # Messages before PX4 vehicle heartbeat must be ignored
    att_early = _with_src(
        mavlink2.MAVLink_attitude_message(
            time_boot_ms=10, roll=0.1, pitch=0.1, yaw=0.1, rollspeed=0, pitchspeed=0, yawspeed=0
        ),
        sys_id=1,
        comp_id=1,
    )
    assert agg.ingest(att_early, received_mono_ns=t0) == (False, False)

    # GCS heartbeat (MAV_AUTOPILOT_INVALID) must be ignored
    gcs_hb = _px4_heartbeat(
        sys_id=255,
        comp_id=190,
        autopilot=mavlink2.MAV_AUTOPILOT_INVALID,
        veh_type=mavlink2.MAV_TYPE_GCS,
    )
    assert agg.ingest(gcs_hb, received_mono_ns=t0 + 1_000_000) == (False, False)
    assert agg.target_system is None

    # Lock onto PX4 vehicle sys_id=1, comp_id=1
    assert agg.ingest(_px4_heartbeat(sys_id=1, comp_id=1), received_mono_ns=t0 + 2_000_000) == (
        True,
        False,
    )
    assert agg.target_system == 1
    assert agg.target_component == 1

    # Foreign vehicle sys_id=2 or peripheral comp_id=100 must be ignored
    assert agg.ingest(_px4_heartbeat(sys_id=2, comp_id=1), received_mono_ns=t0 + 3_000_000) == (
        False,
        False,
    )
    att_other_comp = _with_src(
        mavlink2.MAVLink_attitude_message(
            time_boot_ms=20, roll=0.5, pitch=0.5, yaw=0.5, rollspeed=0, pitchspeed=0, yawspeed=0
        ),
        sys_id=1,
        comp_id=100,
    )
    assert agg.ingest(att_other_comp, received_mono_ns=t0 + 4_000_000) == (False, False)

    # BAD_DATA or disallowed message types ignored
    bad_msg = type("BadMsg", (), {"get_type": lambda self: "BAD_DATA"})()
    assert agg.ingest(bad_msg, received_mono_ns=t0 + 5_000_000) == (False, False)
    assert agg.stats["messages_ignored"] == 5


def test_imu_fields_updated_gates_mag_and_baro_freshness() -> None:
    agg = LiveVehicleStateAggregator(_make_config(stale_warn_s=0.1, stale_disconnect_s=0.5))
    t0 = 1_000_000_000
    agg.ingest(_px4_heartbeat(), received_mono_ns=t0)

    # 1. Tick with accel+gyro only (0x003F); cached mag/baro values must NOT be ingested
    imu_ag_only = _with_src(
        mavlink2.MAVLink_highres_imu_message(
            time_usec=100_000,
            xacc=0.1,
            yacc=-0.2,
            zacc=-9.81,
            xgyro=0.01,
            ygyro=-0.01,
            zgyro=0.02,
            xmag=99.0,
            ymag=99.0,
            zmag=99.0,
            abs_pressure=999.0,
            diff_pressure=0.0,
            pressure_alt=999.0,
            temperature=42.0,
            fields_updated=0x003F,
        )
    )
    agg.ingest(imu_ag_only, received_mono_ns=t0 + 10_000_000)
    snap1 = agg.build_snapshot("LIVE", now_mono_ns=t0 + 20_000_000)
    assert snap1.imu.accel_z_mps2 == pytest.approx(-9.81)
    assert snap1.imu.accel_gyro_fresh is True
    assert snap1.imu.mag_x_gauss is None
    assert snap1.imu.mag_fresh is False
    assert snap1.barometer.pressure_alt_m is None
    assert snap1.barometer.baro_fresh is False

    # 2. Tick updating mag + baro (0x01C0 | 0x0A00 | 0x1000 | 0x003F = 0x1BFF)
    imu_all = _with_src(
        mavlink2.MAVLink_highres_imu_message(
            time_usec=120_000,
            xacc=0.2,
            yacc=-0.1,
            zacc=-9.80,
            xgyro=0.0,
            ygyro=0.0,
            zgyro=0.0,
            xmag=0.21,
            ymag=-0.05,
            zmag=0.41,
            abs_pressure=1013.25,
            diff_pressure=0.0,
            pressure_alt=488.5,
            temperature=25.0,
            fields_updated=0x1BFF,
        )
    )
    agg.ingest(imu_all, received_mono_ns=t0 + 30_000_000)
    snap2 = agg.build_snapshot("LIVE", now_mono_ns=t0 + 40_000_000)
    assert snap2.imu.mag_x_gauss == pytest.approx(0.21)
    assert snap2.imu.mag_fresh is True
    assert snap2.barometer.pressure_alt_m == pytest.approx(488.5)
    assert snap2.barometer.baro_fresh is True

    # 3. Subsequent accel-only ticks keep mag/baro age advancing until stale (> 0.1 s)
    agg.ingest(imu_ag_only, received_mono_ns=t0 + 200_000_000)
    snap3 = agg.build_snapshot("LIVE", now_mono_ns=t0 + 200_000_000)
    assert snap3.imu.accel_gyro_fresh is True
    assert snap3.imu.mag_fresh is False
    assert snap3.barometer.baro_fresh is False
    assert snap3.imu.mag_x_gauss == pytest.approx(0.21)


def test_receiver_lifecycle_stale_disconnect_reconnect_and_readonly() -> None:
    clock = _ManualClock()
    mock_conn = _StrictReadOnlyMockConnection()
    cfg = _make_config(publish_hz=50.0, stale_warn_s=0.2, stale_disconnect_s=0.5)
    agg = LiveVehicleStateAggregator(cfg)
    published = []

    rx = MavlinkLiveReceiver(
        cfg,
        agg,
        published.append,
        connection_factory=lambda _cs: mock_conn,
        clock_ns=clock,
    )

    assert rx.connection_state == "DISCONNECTED"
    assert agg.session_id is None
    rx.start()
    assert rx.is_running is True
    assert rx.connection_state == "CONNECTING"
    assert agg.session_id is None

    # Send PX4 heartbeat -> LIVE (initial acquisition creates session_id)
    mock_conn.push(_px4_heartbeat(sys_id=1, comp_id=1, armed=False))
    deadline = time.monotonic() + 2.0
    while rx.connection_state != "LIVE" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert rx.connection_state == "LIVE"
    first_session = agg.session_id
    assert first_session is not None

    # Advance manual clock beyond stale_warn_s (0.2s) -> STALE (session_id preserved)
    clock.advance_s(0.3)
    deadline = time.monotonic() + 2.0
    while rx.connection_state != "STALE" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert rx.connection_state == "STALE"
    assert agg.session_id == first_session

    # Advance manual clock beyond stale_disconnect_s (0.5s) -> DISCONNECTED (clears session_id)
    clock.advance_s(0.3)
    deadline = time.monotonic() + 2.0
    while rx.connection_state != "DISCONNECTED" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert rx.connection_state == "DISCONNECTED"
    assert agg.target_system is None
    assert agg.session_id is None

    # PX4 SITL comes back -> LIVE with new session_id and reconnect_count increments
    mock_conn.push(_px4_heartbeat(sys_id=1, comp_id=1, armed=True))
    deadline = time.monotonic() + 2.0
    while rx.connection_state != "LIVE" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert rx.connection_state == "LIVE"
    assert rx.reconnect_count >= 1
    assert agg.session_id is not None
    assert agg.session_id != first_session

    rx.stop(timeout=2.0)
    assert rx.is_running is False
    assert rx.connection_state == "DISCONNECTED"
    assert mock_conn.closed is True
    assert mock_conn.tx_attempts == []


def test_receiver_detects_px4_reboot_and_starts_new_session() -> None:
    clock = _ManualClock()
    mock_conn = _StrictReadOnlyMockConnection(
        [
            _px4_heartbeat(sys_id=1, comp_id=1, armed=True),
            _with_src(
                mavlink2.MAVLink_attitude_message(
                    time_boot_ms=45_000,
                    roll=0.1,
                    pitch=0.2,
                    yaw=0.3,
                    rollspeed=0.0,
                    pitchspeed=0.0,
                    yawspeed=0.0,
                )
            ),
        ]
    )
    cfg = _make_config(publish_hz=50.0, clock_reboot_drop_ms=1000)
    agg = LiveVehicleStateAggregator(cfg)
    snapshots = []
    rx = MavlinkLiveReceiver(
        cfg,
        agg,
        snapshots.append,
        connection_factory=lambda _cs: mock_conn,
        clock_ns=clock,
    )

    rx.start()
    try:
        deadline = time.monotonic() + 2.0
        while not any(s.attitude.roll_rad is not None for s in snapshots) and time.monotonic() < deadline:
            time.sleep(0.01)
        first_session = agg.session_id
        assert first_session is not None

        # Simulate PX4 reboot: time_boot_ms drops from 45000 -> 200
        mock_conn.push(
            _with_src(
                mavlink2.MAVLink_attitude_message(
                    time_boot_ms=200,
                    roll=0.0,
                    pitch=0.0,
                    yaw=0.0,
                    rollspeed=0.0,
                    pitchspeed=0.0,
                    yawspeed=0.0,
                )
            )
        )
        deadline = time.monotonic() + 2.0
        while agg.stats["reboot_count"] < 1 and time.monotonic() < deadline:
            time.sleep(0.01)

        assert agg.stats["reboot_count"] == 1
        assert agg.session_id is not None
        assert agg.session_id != first_session
    finally:
        rx.stop(timeout=2.0)


def test_port_conflict_raises_actionable_error_and_marks_error_state() -> None:
    def _raise_in_use(_cs: str) -> Any:
        raise OSError(errno.EADDRINUSE, "Address already in use")

    cfg = _make_config()
    service = LiveTelemetryService(cfg, connection_factory=_raise_in_use)

    with pytest.raises(LivePortConflictError) as exc_info:
        service.start()

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "LIVE_PORT_IN_USE"
    assert "14540" in exc_info.value.message
    assert "telemetry_collector.py" in exc_info.value.message

    st = service.get_status()
    assert st.connection_state == "ERROR"
    assert st.last_error is not None
    assert st.last_error.code == "LIVE_PORT_IN_USE"


def test_single_receiver_ownership_prevents_duplicate_connections() -> None:
    created_conns: list[_StrictReadOnlyMockConnection] = []

    def _factory(_cs: str) -> _StrictReadOnlyMockConnection:
        c = _StrictReadOnlyMockConnection([_px4_heartbeat()])
        created_conns.append(c)
        return c

    service = LiveTelemetryService(_make_config(), connection_factory=_factory)
    try:
        service.start()
        deadline = time.monotonic() + 2.0
        while service.get_status().connection_state != "LIVE" and time.monotonic() < deadline:
            time.sleep(0.01)
        st1 = service.get_status()
        st2 = service.start()
        assert len(created_conns) == 1
        assert st1.session_id is not None
        assert st1.session_id == st2.session_id
        assert service.is_running is True

        # Direct double-start on MavlinkLiveReceiver is explicitly rejected
        with pytest.raises(BackendApiError, match="already running"):
            service._receiver.start()
    finally:
        service.shutdown(wait=True, timeout=2.0)


def test_bounded_broadcaster_and_slow_client_coalescing() -> None:
    agg = LiveVehicleStateAggregator(_make_config())
    broadcaster = LiveTelemetryBroadcaster(
        ring_buffer_size=5,
        client_queue_size=3,
        max_clients=2,
    )

    async def _run() -> None:
        loop = asyncio.get_running_loop()
        sub_fast = broadcaster.subscribe(loop=loop)
        sub_slow = broadcaster.subscribe(loop=loop)

        with pytest.raises(BackendApiError) as lim_exc:
            broadcaster.subscribe(loop=loop)
        assert lim_exc.value.status_code == 429
        assert lim_exc.value.code == "LIVE_SUBSCRIBER_LIMIT_REACHED"

        for i in range(10):
            snap = agg.build_snapshot("LIVE", now_mono_ns=1_000_000_000 + i * 1_000_000)
            broadcaster.publish(snap)

        # Let call_soon_threadsafe callbacks flush
        await asyncio.sleep(0)

        history = broadcaster.get_history(limit=20)
        assert len(history) == 5
        assert [s.seq for s in history] == [6, 7, 8, 9, 10]

        # Slow subscriber queue remained bounded at 3 and coalesced to latest frames [8, 9, 10]
        assert sub_slow.queue.qsize() == 3
        slow_seqs = [sub_slow.queue.get_nowait().seq for _ in range(3)]
        assert slow_seqs == [8, 9, 10]
        assert sub_slow.total_dropped == 7
        assert broadcaster.metrics()["dropped_frames_total"] >= 7

        broadcaster.unsubscribe(sub_fast.subscriber_id)
        broadcaster.unsubscribe(sub_slow.subscriber_id)

    asyncio.run(_run())


def test_fastapi_lifespan_startup_and_shutdown_integration(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Default app keeps live MAVLink disabled and preserves Phase 0 behavior
    monkeypatch.delenv("NAVGUARD_LIVE_MAVLINK_ENABLED", raising=False)
    monkeypatch.delenv("NAVGUARD_LIVE_AUTO_START", raising=False)
    default_settings = load_settings_from_env()
    assert default_settings.live_mavlink_enabled is False

    app_default = create_app(default_settings)
    with TestClient(app_default) as client:
        assert app_default.state.live_service.get_status().connection_state == "DISABLED"
        assert client.get("/api/v1/health").json()["capabilities"]["live_mavlink_enabled"] is False
        assert client.get("/api/v1/live/status").json()["connection_state"] == "DISABLED"
        assert client.post("/api/v1/live/start").status_code == 501

    # 2. Opt-in live app initializes LiveTelemetryService and cleanly shuts down resources
    opt_in_settings = BackendSettings(
        live_mavlink_enabled=True,
        live_auto_start=True,
        live_session_dir=tmp_path / "live_sessions",
    )
    app_live = create_app(opt_in_settings)
    mock_conn = _StrictReadOnlyMockConnection([_px4_heartbeat()])
    app_live.state.live_service = LiveTelemetryService(
        opt_in_settings.to_live_config(),
        connection_factory=lambda _cs: mock_conn,
    )

    with TestClient(app_live) as client:
        assert app_live.state.live_service.is_running is True
        deadline = time.monotonic() + 2.0
        while (
            app_live.state.live_service.get_status().connection_state != "LIVE"
            and time.monotonic() < deadline
        ):
            time.sleep(0.01)
        assert app_live.state.live_service.get_status().connection_state == "LIVE"
        assert client.get("/api/v1/health").json()["capabilities"]["live_mavlink_enabled"] is True

    # Lifespan exit must have deterministically stopped thread and closed socket
    assert app_live.state.live_service.is_running is False
    assert mock_conn.closed is True
    assert mock_conn.tx_attempts == []
    assert set(ALLOWED_LIVE_MESSAGE_TYPES) >= {"HEARTBEAT", "GPS_RAW_INT", "HIGHRES_IMU"}
