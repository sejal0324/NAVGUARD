"""Comprehensive mocked tests for Phase L2 live REST API and WebSocket streaming."""

from __future__ import annotations

import errno
import queue
import threading
import time
from typing import Any

from fastapi.testclient import TestClient
from pymavlink.dialects.v20 import common as mavlink2
import pytest
from starlette.websockets import WebSocketDisconnect

from backend.config import BackendSettings
from backend.live.service import LiveTelemetryService
from backend.main import create_app


def _with_src(msg: Any, sys_id: int = 1, comp_id: int = 1) -> Any:
    msg._header.srcSystem = sys_id
    msg._header.srcComponent = comp_id
    return msg


def _px4_heartbeat(*, sys_id: int = 1, comp_id: int = 1, armed: bool = False) -> Any:
    base_mode = mavlink2.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED | (
        mavlink2.MAV_MODE_FLAG_SAFETY_ARMED if armed else 0
    )
    return _with_src(
        mavlink2.MAVLink_heartbeat_message(
            type=mavlink2.MAV_TYPE_QUADROTOR,
            autopilot=mavlink2.MAV_AUTOPILOT_PX4,
            base_mode=base_mode,
            custom_mode=(4 << 16) | (3 << 24),
            system_status=mavlink2.MAV_STATE_ACTIVE,
            mavlink_version=3,
        ),
        sys_id=sys_id,
        comp_id=comp_id,
    )


class _StrictReadOnlyMockConnection:
    """Mock MAVLink connection asserting strictly read-only behavior."""

    def __init__(self, initial_messages: list[Any] | None = None) -> None:
        self._queue: queue.Queue[Any] = queue.Queue()
        for msg in initial_messages or []:
            self._queue.put(msg)
        self.closed = False
        self.tx_attempts: list[str] = []

    def push(self, msg: Any) -> None:
        self._queue.put(msg)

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
            return (
                self._queue.get(block=True, timeout=timeout)
                if blocking
                else self._queue.get_nowait()
            )
        except queue.Empty:
            return None

    def close(self) -> None:
        self.closed = True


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


def _make_live_app(
    tmp_path,
    *,
    enabled: bool = True,
    connection_factory: Any = None,
    clock_ns: Any = None,
    **overrides: Any,
):
    settings_kwargs: dict[str, Any] = {
        "live_mavlink_enabled": enabled,
        "live_auto_start": False,
        "live_publish_hz": 25.0,
        "live_stale_warn_s": 0.25,
        "live_stale_disconnect_s": 0.6,
        "live_ring_buffer_size": 50,
        "live_max_history_limit": 20,
        "live_ws_client_queue_size": 4,
        "live_max_ws_clients": 3,
        "live_ws_heartbeat_interval_s": 0.08,
        "live_session_dir": tmp_path / "live_sessions",
    }
    settings_kwargs.update(overrides)
    settings = BackendSettings(**settings_kwargs)
    app = create_app(settings)
    if connection_factory is not None or clock_ns is not None:
        app.state.live_service = LiveTelemetryService(
            settings.to_live_config(),
            connection_factory=connection_factory,
            clock_ns=clock_ns or time.monotonic_ns,
        )
    return app


def _wait_until(predicate, timeout_s: float = 2.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("Timed out waiting for condition")
        time.sleep(0.01)


def test_l2_live_disabled_behavior(tmp_path) -> None:
    app = _make_live_app(tmp_path, enabled=False)
    with TestClient(app) as client:
        st = client.get("/api/v1/live/status")
        assert st.status_code == 200
        body = st.json()
        assert body["enabled"] is False
        assert body["receiver_state"] == "stopped"
        assert body["connection_state"] == "DISABLED"
        assert "live_sessions" not in str(body)

        assert client.post("/api/v1/live/start").status_code == 501
        assert client.get("/api/v1/live/snapshot").status_code == 501
        assert client.get("/api/v1/live/history").status_code == 501

        stop_resp = client.post("/api/v1/live/stop")
        assert stop_resp.status_code == 200
        assert stop_resp.json()["connection_state"] == "DISABLED"

        with client.websocket_connect("/api/v1/live/stream") as ws:
            err_msg = ws.receive_json()
            assert err_msg["type"] == "error"
            assert err_msg["connection_state"] == "DISABLED"
            assert err_msg["error"]["code"] == "LIVE_MAVLINK_DISABLED"
            with pytest.raises(WebSocketDisconnect) as close_exc:
                ws.receive_json()
            assert close_exc.value.code == 1008


def test_l2_start_stop_idempotency_and_status_fields(tmp_path) -> None:
    conns: list[_StrictReadOnlyMockConnection] = []

    def _factory(_cs: str) -> _StrictReadOnlyMockConnection:
        c = _StrictReadOnlyMockConnection([_px4_heartbeat(sys_id=1, comp_id=1, armed=True)])
        conns.append(c)
        return c

    clock = _ManualClock()
    app = _make_live_app(tmp_path, connection_factory=_factory, clock_ns=clock)
    with TestClient(app) as client:
        st_before = client.get("/api/v1/live/status").json()
        assert st_before["enabled"] is True
        assert st_before["receiver_state"] == "stopped"
        assert st_before["connection_state"] == "DISCONNECTED"
        assert st_before["heartbeat_received"] is False

        start1 = client.post("/api/v1/live/start")
        assert start1.status_code == 200
        start2 = client.post("/api/v1/live/start")
        assert start2.status_code == 200
        assert len(conns) == 1

        _wait_until(lambda: client.get("/api/v1/live/status").json()["connection_state"] == "LIVE")
        st_live = client.get("/api/v1/live/status").json()
        assert st_live["receiver_state"] == "running"
        assert st_live["heartbeat_received"] is True
        assert st_live["heartbeat_fresh"] is True
        assert st_live["target_system"] == 1
        assert st_live["target_component"] == 1
        assert st_live["session_id"] is not None
        assert st_live["last_message_utc"] is not None
        assert st_live["telemetry_age_ms"] == pytest.approx(0.0)
        assert st_live["active_subscribers"] == 0
        assert "live_sessions" not in str(st_live)

        stop1 = client.post("/api/v1/live/stop")
        assert stop1.status_code == 200
        assert stop1.json()["receiver_state"] == "stopped"
        assert stop1.json()["connection_state"] == "DISCONNECTED"
        assert conns[0].closed is True
        assert conns[0].tx_attempts == []

        # Repeated stop is idempotent
        stop2 = client.post("/api/v1/live/stop")
        assert stop2.status_code == 200
        assert stop2.json()["receiver_state"] == "stopped"


def test_l2_port_conflict_returns_409_and_status_error(tmp_path) -> None:
    def _raise_eaddrinuse(_cs: str) -> Any:
        raise OSError(errno.EADDRINUSE, "Address already in use")

    app = _make_live_app(tmp_path, connection_factory=_raise_eaddrinuse)
    with TestClient(app) as client:
        resp = client.post("/api/v1/live/start")
        assert resp.status_code == 409
        err = resp.json()["error"]
        assert err["code"] == "LIVE_PORT_IN_USE"
        assert "14540" in err["message"]

        st = client.get("/api/v1/live/status").json()
        assert st["receiver_state"] == "error"
        assert st["connection_state"] == "ERROR"
        assert st["last_error"]["code"] == "LIVE_PORT_IN_USE"


def test_l2_snapshot_missing_fields_stay_null_and_full_serialization(tmp_path) -> None:
    mock_conn = _StrictReadOnlyMockConnection()
    app = _make_live_app(tmp_path, connection_factory=lambda _cs: mock_conn)

    with TestClient(app) as client:
        # Before start/snapshots -> 404
        assert client.get("/api/v1/live/snapshot").status_code == 404

        client.post("/api/v1/live/start")
        # Push only HEARTBEAT and GPS_RAW_INT with unavailable fields (no IMU/attitude/baro/est/sys)
        mock_conn.push(_px4_heartbeat())
        mock_conn.push(
            _with_src(
                mavlink2.MAVLink_gps_raw_int_message(
                    time_usec=100_000,
                    fix_type=3,
                    lat=473979714,
                    lon=85461641,
                    alt=488155,
                    eph=65535,
                    epv=65535,
                    vel=65535,
                    cog=65535,
                    satellites_visible=255,
                )
            )
        )
        _wait_until(
            lambda: (
                (r := client.get("/api/v1/live/snapshot")).status_code == 200
                and r.json()["gps"]["latitude_deg"] is not None
            )
        )

        snap = client.get("/api/v1/live/snapshot").json()
        assert snap["schema"] == "navguard.live.v1"
        assert snap["read_only"] is True
        assert snap["connection_state"] == "LIVE"
        assert snap["session_id"] is not None
        assert snap["gps"]["latitude_deg"] == pytest.approx(47.3979714)
        assert snap["gps"]["satellites_visible"] is None
        assert snap["gps"]["hdop"] is None
        assert snap["gps"]["fresh"] is True

        # Unobserved streams must remain null, never 0.0
        assert snap["global_position"]["latitude_deg"] is None
        assert snap["global_position"]["fresh"] is False
        assert snap["local_position"]["north_m"] is None
        assert snap["attitude"]["roll_rad"] is None
        assert snap["imu"]["accel_x_mps2"] is None
        assert snap["imu"]["mag_x_gauss"] is None
        assert snap["barometer"]["pressure_alt_m"] is None
        assert snap["estimator"]["vel_ratio"] is None
        assert snap["estimator"]["fresh"] is False
        assert snap["sys_status"]["battery_voltage_v"] is None
        assert snap["derived"]["horizontal_residual_m"] is None

        # Now push remaining streams including estimator NaN handling
        mock_conn.push(
            _with_src(
                mavlink2.MAVLink_global_position_int_message(
                    time_boot_ms=1000,
                    lat=473979714,
                    lon=85461641,
                    alt=488155,
                    relative_alt=10000,
                    vx=100,
                    vy=0,
                    vz=0,
                    hdg=9000,
                )
            )
        )
        mock_conn.push(
            _with_src(
                mavlink2.MAVLink_local_position_ned_message(
                    time_boot_ms=1000, x=1.0, y=2.0, z=-10.0, vx=1.0, vy=0.0, vz=0.0
                )
            )
        )
        mock_conn.push(
            _with_src(
                mavlink2.MAVLink_attitude_message(
                    time_boot_ms=1000,
                    roll=0.05,
                    pitch=-0.02,
                    yaw=1.57,
                    rollspeed=0.0,
                    pitchspeed=0.0,
                    yawspeed=0.0,
                )
            )
        )
        mock_conn.push(
            _with_src(
                mavlink2.MAVLink_highres_imu_message(
                    time_usec=120_000,
                    xacc=0.0,
                    yacc=0.0,
                    zacc=-9.81,
                    xgyro=0.0,
                    ygyro=0.0,
                    zgyro=0.0,
                    xmag=0.22,
                    ymag=0.0,
                    zmag=0.41,
                    abs_pressure=1013.2,
                    diff_pressure=0.0,
                    pressure_alt=488.0,
                    temperature=22.0,
                    fields_updated=0x1BFF,
                )
            )
        )
        mock_conn.push(
            _with_src(
                mavlink2.MAVLink_estimator_status_message(
                    time_usec=130_000,
                    flags=1 | 2 | 16,
                    vel_ratio=0.1,
                    pos_horiz_ratio=0.1,
                    pos_vert_ratio=0.1,
                    mag_ratio=0.1,
                    hagl_ratio=float("nan"),
                    tas_ratio=float("nan"),
                    pos_horiz_accuracy=0.5,
                    pos_vert_accuracy=0.8,
                )
            )
        )
        mock_conn.push(
            _with_src(
                mavlink2.MAVLink_sys_status_message(
                    onboard_control_sensors_present=1,
                    onboard_control_sensors_enabled=1,
                    onboard_control_sensors_health=1,
                    load=150,
                    voltage_battery=16000,
                    current_battery=-1,
                    battery_remaining=88,
                    drop_rate_comm=0,
                    errors_comm=0,
                    errors_count1=0,
                    errors_count2=0,
                    errors_count3=0,
                    errors_count4=0,
                )
            )
        )

        _wait_until(
            lambda: client.get("/api/v1/live/snapshot").json()["estimator"]["fresh"] is True
        )
        full = client.get("/api/v1/live/snapshot").json()
        assert full["attitude"]["roll_rad"] == pytest.approx(0.05)
        assert full["imu"]["mag_x_gauss"] == pytest.approx(0.22)
        assert full["barometer"]["pressure_alt_m"] == pytest.approx(488.0)
        assert full["estimator"]["hagl_ratio"] is None
        assert full["sys_status"]["battery_remaining_pct"] == 88
        assert full["derived"]["horizontal_residual_m"] == pytest.approx(0.0)
        assert mock_conn.tx_attempts == []


def test_l2_history_ordering_and_hard_limit(tmp_path) -> None:
    mock_conn = _StrictReadOnlyMockConnection([_px4_heartbeat()])
    app = _make_live_app(
        tmp_path,
        connection_factory=lambda _cs: mock_conn,
        live_publish_hz=50.0,
        live_ring_buffer_size=30,
        live_max_history_limit=10,
    )
    with TestClient(app) as client:
        client.post("/api/v1/live/start")
        _wait_until(lambda: client.get("/api/v1/live/status").json()["snapshots_published"] >= 15)

        bad_q = client.get("/api/v1/live/history?limit=0")
        assert bad_q.status_code == 422

        resp = client.get("/api/v1/live/history?limit=999999")
        assert resp.status_code == 200
        body = resp.json()
        assert body["limit_requested"] == 999999
        assert body["max_limit"] == 10
        assert body["limit_applied"] == 10
        assert body["returned_count"] == 10
        samples = body["samples"]
        assert len(samples) == 10

        seqs = [s["seq"] for s in samples]
        clocks = [s["published_mono_ns"] for s in samples]
        assert seqs == sorted(seqs)
        assert clocks == sorted(clocks)
        assert len(set(seqs)) == 10

        # Mutating returned payload does not mutate internal ring buffer
        samples[0]["connection_state"] = "TAMPERED"
        resp2 = client.get("/api/v1/live/history?limit=10").json()
        assert all(s["connection_state"] != "TAMPERED" for s in resp2["samples"])


def test_l2_websocket_initial_updates_multiclient_and_disconnect_cleanup(tmp_path) -> None:
    mock_conn = _StrictReadOnlyMockConnection([_px4_heartbeat()])
    app = _make_live_app(
        tmp_path,
        connection_factory=lambda _cs: mock_conn,
        live_publish_hz=25.0,
    )
    with TestClient(app) as client:
        client.post("/api/v1/live/start")
        _wait_until(lambda: client.get("/api/v1/live/status").json()["connection_state"] == "LIVE")

        with client.websocket_connect("/api/v1/live/stream") as ws1:
            msg1 = ws1.receive_json()
            assert msg1["type"] == "status"
            assert msg1["schema"] == "navguard.live.ws.v1"
            assert msg1["connection_state"] == "LIVE"

            with client.websocket_connect("/api/v1/live/stream") as ws2:
                msg2 = ws2.receive_json()
                assert msg2["type"] == "status"
                assert client.get("/api/v1/live/status").json()["active_subscribers"] == 2

                # Push telemetry update and verify both clients receive matching seq
                mock_conn.push(
                    _with_src(
                        mavlink2.MAVLink_attitude_message(
                            time_boot_ms=500,
                            roll=0.25,
                            pitch=0.0,
                            yaw=0.0,
                            rollspeed=0.0,
                            pitchspeed=0.0,
                            yawspeed=0.0,
                        )
                    )
                )

                def _next_att_snapshot(ws):
                    for _ in range(25):
                        env = ws.receive_json()
                        if (
                            env["type"] == "telemetry_snapshot"
                            and env["snapshot"]["attitude"]["roll_rad"] is not None
                        ):
                            return env
                    raise AssertionError("Did not receive attitude snapshot on WS")

                e1 = _next_att_snapshot(ws1)
                e2 = _next_att_snapshot(ws2)
                assert e1["snapshot"]["attitude"]["roll_rad"] == pytest.approx(0.25)
                assert e2["snapshot"]["attitude"]["roll_rad"] == pytest.approx(0.25)
                assert e1["session_id"] == e2["session_id"]

            _wait_until(lambda: client.get("/api/v1/live/status").json()["active_subscribers"] == 1)

        _wait_until(lambda: client.get("/api/v1/live/status").json()["active_subscribers"] == 0)
        assert mock_conn.tx_attempts == []


def test_l2_websocket_client_limit_enforcement(tmp_path) -> None:
    mock_conn = _StrictReadOnlyMockConnection([_px4_heartbeat()])
    app = _make_live_app(
        tmp_path,
        connection_factory=lambda _cs: mock_conn,
        live_max_ws_clients=2,
    )
    with TestClient(app) as client:
        with client.websocket_connect("/api/v1/live/stream") as ws1:
            assert ws1.receive_json()["type"] == "status"
            with client.websocket_connect("/api/v1/live/stream") as ws2:
                assert ws2.receive_json()["type"] == "status"
                with client.websocket_connect("/api/v1/live/stream") as ws3:
                    err_env = ws3.receive_json()
                    assert err_env["type"] == "error"
                    assert err_env["error"]["code"] == "LIVE_SUBSCRIBER_LIMIT_REACHED"
                    with pytest.raises(WebSocketDisconnect) as close_exc:
                        ws3.receive_json()
                    assert close_exc.value.code == 1013


def test_l2_websocket_slow_client_coalesces_without_blocking(tmp_path) -> None:
    mock_conn = _StrictReadOnlyMockConnection([_px4_heartbeat()])
    app = _make_live_app(
        tmp_path,
        connection_factory=lambda _cs: mock_conn,
        live_ws_client_queue_size=3,
        live_publish_hz=50.0,
    )
    with TestClient(app) as client:
        service: LiveTelemetryService = app.state.live_service
        with client.websocket_connect("/api/v1/live/stream") as ws:
            assert ws.receive_json()["type"] == "status"

            # Directly publish 12 frames while client hasn't drained yet
            for idx in range(12):
                snap = service._aggregator.build_snapshot(
                    "LIVE", now_mono_ns=1_000_000_000 + idx * 10_000_000
                )
                service.broadcaster.publish(snap)

            received_seqs: list[int] = []
            # Drain buffered messages
            for _ in range(5):
                env = ws.receive_json()
                if env["type"] == "telemetry_snapshot":
                    received_seqs.append(env["seq"])
                if len(received_seqs) == 3:
                    break

            assert received_seqs == [10, 11, 12]
            assert service.get_status().dropped_frames_total >= 9


def test_l2_websocket_stop_notification_restart_heartbeat_and_reboot(tmp_path) -> None:
    clock = _ManualClock()
    conns: list[_StrictReadOnlyMockConnection] = []

    def _factory(_cs: str) -> _StrictReadOnlyMockConnection:
        c = _StrictReadOnlyMockConnection()
        conns.append(c)
        return c

    app = _make_live_app(
        tmp_path,
        connection_factory=_factory,
        clock_ns=clock,
        live_publish_hz=50.0,
        live_stale_warn_s=0.2,
        live_stale_disconnect_s=0.5,
        live_ws_heartbeat_interval_s=0.05,
    )
    with TestClient(app) as client:
        with client.websocket_connect("/api/v1/live/stream") as ws:
            init = ws.receive_json()
            assert init["type"] == "status"
            assert init["connection_state"] == "DISCONNECTED"

            # Idle periodic heartbeat arrives when no telemetry flows
            hb = ws.receive_json()
            assert hb["type"] == "heartbeat"
            assert hb["connection_state"] == "DISCONNECTED"

            # Start receiver -> CONNECTING -> LIVE
            assert client.post("/api/v1/live/start").status_code == 200
            conns[0].push(_px4_heartbeat(sys_id=1, comp_id=1))
            conns[0].push(
                _with_src(
                    mavlink2.MAVLink_attitude_message(
                        time_boot_ms=20_000,
                        roll=0.1,
                        pitch=0.0,
                        yaw=0.0,
                        rollspeed=0.0,
                        pitchspeed=0.0,
                        yawspeed=0.0,
                    )
                )
            )

            seen_states: list[str] = []
            first_session: str | None = None
            for _ in range(30):
                env = ws.receive_json()
                if env["type"] == "connection_state":
                    seen_states.append(env["connection_state"])
                if (
                    env["type"] == "telemetry_snapshot"
                    and env["connection_state"] == "LIVE"
                    and env["snapshot"]["attitude"]["roll_rad"] is not None
                ):
                    first_session = env["session_id"]
                    break
            assert "LIVE" in seen_states
            assert first_session is not None

            # Simulate PX4 reboot (time_boot_ms drop) -> new session_id
            conns[0].push(
                _with_src(
                    mavlink2.MAVLink_attitude_message(
                        time_boot_ms=100,
                        roll=0.2,
                        pitch=0.0,
                        yaw=0.0,
                        rollspeed=0.0,
                        pitchspeed=0.0,
                        yawspeed=0.0,
                    )
                )
            )
            reboot_session: str | None = None
            for _ in range(30):
                env = ws.receive_json()
                if env["type"] == "telemetry_snapshot" and env["session_id"] != first_session:
                    reboot_session = env["session_id"]
                    break
            assert reboot_session is not None
            assert reboot_session != first_session

            # Stop receiver -> WebSocket receives receiver_stopped DISCONNECTED notification
            assert client.post("/api/v1/live/stop").status_code == 200
            stop_notice = None
            for _ in range(30):
                env = ws.receive_json()
                if (
                    env["type"] == "connection_state"
                    and env["connection_state"] == "DISCONNECTED"
                    and env.get("reason") == "receiver_stopped"
                ):
                    stop_notice = env
                    break
            assert stop_notice is not None

            # Restart receiver -> WebSocket seamlessly resumes telemetry updates
            assert client.post("/api/v1/live/start").status_code == 200
            conns[1].push(_px4_heartbeat(sys_id=1, comp_id=1))
            resumed = False
            for _ in range(30):
                env = ws.receive_json()
                if env["type"] == "telemetry_snapshot" and env["connection_state"] == "LIVE":
                    resumed = True
                    break
            assert resumed is True

            # Advance manual clock -> STALE -> DISCONNECTED -> LIVE reconnection over WS
            clock.advance_s(0.3)
            saw_stale = False
            for _ in range(30):
                env = ws.receive_json()
                if env["type"] == "connection_state" and env["connection_state"] == "STALE":
                    saw_stale = True
                    break
            assert saw_stale is True

            clock.advance_s(0.4)
            saw_disc = False
            for _ in range(30):
                env = ws.receive_json()
                if env["type"] == "connection_state" and env["connection_state"] == "DISCONNECTED":
                    saw_disc = True
                    break
            assert saw_disc is True

            conns[1].push(_px4_heartbeat(sys_id=1, comp_id=1))
            saw_reconnected = False
            for _ in range(30):
                env = ws.receive_json()
                if env["type"] == "telemetry_snapshot" and env["connection_state"] == "LIVE":
                    saw_reconnected = True
                    break
            assert saw_reconnected is True
            assert client.get("/api/v1/live/status").json()["reconnect_count"] >= 1
            assert all(c.tx_attempts == [] for c in conns)


def _wait_for_state(client: TestClient, expected_state: str, timeout_s: float = 2.0) -> dict[str, Any]:
    _wait_until(
        lambda: client.get("/api/v1/live/status").json()["connection_state"] == expected_state,
        timeout_s=timeout_s,
    )
    return client.get("/api/v1/live/status").json()


def test_l22_session_lifecycle_isolation_and_history_separation(tmp_path) -> None:
    """Verify L2.2 session identity rotation, stability during STALE/telemetry, WS notices, and history filtering."""
    clock = _ManualClock()
    conns: list[_StrictReadOnlyMockConnection] = []

    def _factory(_cs: str) -> _StrictReadOnlyMockConnection:
        c = _StrictReadOnlyMockConnection()
        conns.append(c)
        return c

    settings = BackendSettings(
        live_mavlink_enabled=True,
        live_auto_start=False,
        live_publish_hz=50.0,
        live_stale_warn_s=0.25,
        live_stale_disconnect_s=0.60,
        live_ring_buffer_size=100,
        live_max_history_limit=50,
        live_ws_heartbeat_interval_s=0.1,
        live_session_dir=tmp_path / "live_sessions",
    )
    app = create_app(settings)
    app.state.live_service = LiveTelemetryService(
        settings.to_live_config(),
        connection_factory=_factory,
        clock_ns=clock,
    )

    with TestClient(app) as client:
        # 1. Start without heartbeat -> CONNECTING has session_id=None and no acquired snapshot yet
        start_status = client.post("/api/v1/live/start").json()
        assert start_status["connection_state"] == "CONNECTING"
        assert start_status["session_id"] is None
        pre_snap = client.get("/api/v1/live/snapshot")
        assert pre_snap.status_code == 404 or pre_snap.json()["session_id"] is None

        # Initial PX4 heartbeat acquires session S1, and status & snapshot agree
        conns[0].push(_px4_heartbeat(sys_id=1, comp_id=1, armed=False))
        s1_status = _wait_for_state(client, "LIVE")
        s1 = s1_status["session_id"]
        assert s1 is not None
        _wait_until(lambda: client.get("/api/v1/live/snapshot").status_code == 200)
        assert client.get("/api/v1/live/snapshot").json()["session_id"] == s1

        # 8. Normal heartbeats & telemetry must NOT rotate session_id
        for i in range(4):
            clock.advance_s(0.02)
            conns[0].push(_px4_heartbeat(sys_id=1, comp_id=1, armed=True))
            conns[0].push(
                _with_src(
                    mavlink2.MAVLink_attitude_message(
                        time_boot_ms=10_000 + i * 20,
                        roll=0.05 * (i + 1),
                        pitch=0.01,
                        yaw=0.5,
                        rollspeed=0.0,
                        pitchspeed=0.0,
                        yawspeed=0.0,
                    )
                )
            )
            conns[0].push(
                _with_src(
                    mavlink2.MAVLink_gps_raw_int_message(
                        time_usec=10_000_000 + i * 20_000,
                        fix_type=3,
                        lat=473977420 + i * 10,
                        lon=85455940,
                        alt=488500,
                        eph=90,
                        epv=120,
                        vel=250,
                        cog=9000,
                        satellites_visible=11,
                    )
                )
            )
            time.sleep(0.025)
        _wait_until(
            lambda: client.get("/api/v1/live/snapshot").json()["gps"]["latitude_deg"] is not None
        )
        assert client.get("/api/v1/live/status").json()["session_id"] == s1
        snap_s1 = client.get("/api/v1/live/snapshot").json()
        assert snap_s1["session_id"] == s1
        assert snap_s1["gps"]["latitude_deg"] == pytest.approx(47.397742, abs=1e-4)

        with client.websocket_connect("/api/v1/live/stream") as ws:
            init_env = ws.receive_json()
            assert init_env["type"] == "status"
            assert init_env["session_id"] == s1
            init_snap = ws.receive_json()
            assert init_snap["type"] == "telemetry_snapshot"
            assert init_snap["session_id"] == s1

            # 2. Temporary STALE recovery without session rotation
            clock.advance_s(0.30)  # > 0.25s warn, < 0.60s disconnect
            _wait_for_state(client, "STALE")
            assert client.get("/api/v1/live/status").json()["session_id"] == s1
            _wait_until(
                lambda: client.get("/api/v1/live/snapshot").json()["connection_state"] == "STALE"
            )
            assert client.get("/api/v1/live/snapshot").json()["session_id"] == s1

            conns[0].push(_px4_heartbeat(sys_id=1, comp_id=1, armed=True))
            recovered = _wait_for_state(client, "LIVE")
            assert recovered["session_id"] == s1
            assert recovered["reconnect_count"] == 0

            # 3. Confirmed disconnect (> 0.60s) clears session_id & telemetry, then reconnect rotates to S2
            clock.advance_s(0.70)
            disc_status = _wait_for_state(client, "DISCONNECTED")
            assert disc_status["session_id"] is None
            _wait_until(
                lambda: (
                    client.get("/api/v1/live/snapshot").json()["connection_state"]
                    == "DISCONNECTED"
                )
            )
            disc_snap = client.get("/api/v1/live/snapshot").json()
            assert disc_snap["session_id"] is None
            assert disc_snap["gps"]["latitude_deg"] is None
            assert disc_snap["attitude"]["roll_rad"] is None

            # Confirm WS saw DISCONNECTED with session_id=None
            saw_ws_disc = False
            for _ in range(40):
                env = ws.receive_json()
                if env["type"] == "connection_state" and env["connection_state"] == "DISCONNECTED":
                    assert env["session_id"] is None
                    saw_ws_disc = True
                    break
            assert saw_ws_disc is True

            # Verify current_session_only=true returns [] while disconnected
            disc_cur_hist = client.get("/api/v1/live/history?current_session_only=true").json()
            assert disc_cur_hist["session_id"] is None
            assert disc_cur_hist["samples"] == []

            # Reacquire PX4 -> rotates to S2 != S1 and broadcasts new session_id on WS
            conns[0].push(_px4_heartbeat(sys_id=1, comp_id=1, armed=False))
            conns[0].push(
                _with_src(
                    mavlink2.MAVLink_attitude_message(
                        time_boot_ms=20_000,
                        roll=0.25,
                        pitch=0.0,
                        yaw=0.0,
                        rollspeed=0.0,
                        pitchspeed=0.0,
                        yawspeed=0.0,
                    )
                )
            )
            s2_status = _wait_for_state(client, "LIVE")
            s2 = s2_status["session_id"]
            assert s2 is not None
            assert s2 != s1
            assert s2_status["reconnect_count"] == 1
            _wait_until(lambda: client.get("/api/v1/live/snapshot").json()["session_id"] == s2)
            assert client.get("/api/v1/live/snapshot").json()["session_id"] == s2

            # 6. WS sees transition & snapshot tagged with S2
            saw_ws_s2 = False
            for _ in range(40):
                env = ws.receive_json()
                if env["connection_state"] == "LIVE" and env["session_id"] == s2:
                    saw_ws_s2 = True
                    break
            assert saw_ws_s2 is True

            # 5. In-flight PX4 reboot (time_boot_ms drop from 20_000 to 150) rotates S2 -> S3 with reason="px4_reboot"
            conns[0].push(
                _with_src(
                    mavlink2.MAVLink_attitude_message(
                        time_boot_ms=150,
                        roll=0.05,
                        pitch=0.0,
                        yaw=0.0,
                        rollspeed=0.0,
                        pitchspeed=0.0,
                        yawspeed=0.0,
                    )
                )
            )
            saw_reboot_notice = False
            s3: str | None = None
            for _ in range(40):
                env = ws.receive_json()
                if env["type"] == "connection_state" and env.get("reason") == "px4_reboot":
                    saw_reboot_notice = True
                    s3 = env["session_id"]
                    break
            assert saw_reboot_notice is True
            assert s3 is not None and s3 not in {s1, s2}
            s3_status = client.get("/api/v1/live/status").json()
            assert s3_status["session_id"] == s3
            assert s3_status["reboot_count"] >= 1
            _wait_until(lambda: client.get("/api/v1/live/snapshot").json()["session_id"] == s3)
            assert client.get("/api/v1/live/snapshot").json()["session_id"] == s3

        # 4. Explicit stop -> start clears session_id while stopped and acquires S4 != S3 on start + heartbeat
        stop_status = client.post("/api/v1/live/stop").json()
        assert stop_status["connection_state"] == "DISCONNECTED"
        assert stop_status["session_id"] is None
        stopped_snap = client.get("/api/v1/live/snapshot").json()
        assert stopped_snap["session_id"] is None
        assert stopped_snap["attitude"]["roll_rad"] is None

        # Connecting a fresh WS while DISCONNECTED must NOT replay old S3 telemetry_snapshot
        with client.websocket_connect("/api/v1/live/stream") as ws_stopped:
            init_stopped = ws_stopped.receive_json()
            assert init_stopped["type"] == "status"
            assert init_stopped["connection_state"] == "DISCONNECTED"
            assert init_stopped["session_id"] is None
            next_env = ws_stopped.receive_json()
            assert next_env["type"] != "telemetry_snapshot"

        restarted = client.post("/api/v1/live/start").json()
        assert restarted["connection_state"] == "CONNECTING"
        assert restarted["session_id"] is None
        assert client.get("/api/v1/live/snapshot").status_code == 404
        conns[1].push(_px4_heartbeat(sys_id=1, comp_id=1, armed=False))
        s4_status = _wait_for_state(client, "LIVE")
        s4 = s4_status["session_id"]
        assert s4 is not None and s4 not in {s1, s2, s3}
        _wait_until(lambda: client.get("/api/v1/live/snapshot").status_code == 200)
        assert client.get("/api/v1/live/snapshot").json()["session_id"] == s4

        # 7. History retains multiple sessions with monotonic seq/timestamps and supports session isolation filters
        all_hist = client.get("/api/v1/live/history?limit=50").json()
        assert all_hist["session_id"] == s4
        assert all_hist["session_filter"] is None
        assert s1 in all_hist["session_ids_in_buffer"]
        assert s4 in all_hist["session_ids_in_buffer"]
        seqs = [item["seq"] for item in all_hist["samples"]]
        monos = [item["published_mono_ns"] for item in all_hist["samples"]]
        assert seqs == sorted(seqs)
        assert monos == sorted(monos)

        s1_hist = client.get(f"/api/v1/live/history?session_id={s1}&limit=50").json()
        assert s1_hist["session_filter"] == s1
        assert len(s1_hist["samples"]) >= 1
        assert all(item["session_id"] == s1 for item in s1_hist["samples"])

        cur_hist = client.get("/api/v1/live/history?current_session_only=true&limit=50").json()
        assert cur_hist["session_filter"] == s4
        assert len(cur_hist["samples"]) >= 1
        assert all(item["session_id"] == s4 for item in cur_hist["samples"])
        assert all(c.tx_attempts == [] for c in conns)
