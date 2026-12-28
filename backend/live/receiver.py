"""Read-only threaded MAVLink UDP receiver for PX4 SITL live telemetry."""

from __future__ import annotations

from datetime import datetime, timezone
import errno
import os
import threading
import time
from typing import Any, Callable, Protocol

# Enforce MAVLink 2.0 before importing pymavlink so extension fields decode cleanly.
os.environ["MAVLINK20"] = "1"

from fastapi import status
from pymavlink import mavutil

from backend.errors import BackendApiError
from backend.live.config import LiveMavlinkConfig
from backend.live.normalizer import (
    ALLOWED_LIVE_MESSAGE_TYPES,
    LiveVehicleStateAggregator,
)
from backend.schemas.live import (
    LiveConnectionState,
    LiveErrorInfo,
    LiveTelemetrySnapshot,
)

# pymavlink's recv_match() only treats list, set, or str as message-type filters;
# passing a tuple wraps it as [tuple] and silently drops every message.
_ALLOWED_LIVE_MESSAGE_LIST: list[str] = list(ALLOWED_LIVE_MESSAGE_TYPES)


class ReadOnlyMavlinkConnection(Protocol):
    """Minimal read-only connection protocol (never exposes TX methods)."""

    def recv_match(
        self,
        type: Any = None,
        blocking: bool = False,
        timeout: float | None = None,
    ) -> Any: ...

    def close(self) -> None: ...


class LiveReceiverError(BackendApiError):
    """Base error raised by the read-only live MAVLink receiver."""


class LivePortConflictError(LiveReceiverError):
    """Raised when the configured MAVLink UDP port (e.g. 14540) is already bound."""

    def __init__(self, connection_str: str, detail: str) -> None:
        super().__init__(
            status_code=status.HTTP_409_CONFLICT,
            code="LIVE_PORT_IN_USE",
            message=(
                f"Cannot bind live MAVLink receiver on '{connection_str}': UDP port is already in use. "
                "Stop telemetry_collector.py or any other process listening on port 14540 and retry."
            ),
            details={"connection_str": connection_str, "os_error": detail},
        )


class LiveConnectionError(LiveReceiverError):
    """Raised when opening the read-only MAVLink connection fails."""

    def __init__(self, connection_str: str, detail: str) -> None:
        super().__init__(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="LIVE_CONNECTION_FAILED",
            message=f"Failed to open read-only MAVLink endpoint '{connection_str}': {detail}",
            details={"connection_str": connection_str, "error": detail},
        )


def _is_port_conflict(err: BaseException) -> bool:
    if isinstance(err, OSError) and err.errno == errno.EADDRINUSE:
        return True
    msg = str(err).lower()
    return "address already in use" in msg or "eaddrinuse" in msg


def _default_connection_factory(connection_str: str) -> ReadOnlyMavlinkConnection:
    return mavutil.mavlink_connection(connection_str)


def _safe_close_connection(conn: ReadOnlyMavlinkConnection | None) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except Exception:
        pass


class MavlinkLiveReceiver:
    """Single-threaded, strictly read-only MAVLink receiver with stale/disconnect/reboot handling."""

    def __init__(
        self,
        config: LiveMavlinkConfig,
        aggregator: LiveVehicleStateAggregator,
        on_snapshot: Callable[[LiveTelemetrySnapshot], None],
        *,
        connection_factory: Callable[[str], ReadOnlyMavlinkConnection] | None = None,
        clock_ns: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        self._config = config
        self._aggregator = aggregator
        self._on_snapshot = on_snapshot
        self._connection_factory = connection_factory or _default_connection_factory
        self._clock_ns = clock_ns

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._active_conn: ReadOnlyMavlinkConnection | None = None

        self._state: LiveConnectionState = "DISCONNECTED"
        self._last_error: LiveErrorInfo | None = None
        self._started_at_utc: str | None = None
        self._reconnect_count = 0

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    @property
    def connection_state(self) -> LiveConnectionState:
        with self._lock:
            return self._state

    @property
    def last_error(self) -> LiveErrorInfo | None:
        with self._lock:
            return self._last_error

    @property
    def started_at_utc(self) -> str | None:
        with self._lock:
            return self._started_at_utc

    @property
    def reconnect_count(self) -> int:
        with self._lock:
            return self._reconnect_count

    def start(self, *, bind_timeout_s: float = 3.0) -> None:
        """Start the dedicated receiver thread and wait for initial endpoint bind."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise LiveReceiverError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="LIVE_RECEIVER_ALREADY_RUNNING",
                    message="Live MAVLink receiver is already running.",
                )

            self._stop_event.clear()
            self._last_error = None
            self._state = "CONNECTING"
            self._started_at_utc = datetime.now(timezone.utc).isoformat()
            self._aggregator.prepare_for_connect()

            bind_ready = threading.Event()
            bind_exc_box: list[LiveReceiverError] = []

            thread = threading.Thread(
                target=self._run_loop,
                args=(bind_ready, bind_exc_box),
                name="navguard-live-mavlink-rx",
                daemon=True,
            )
            self._thread = thread
            thread.start()

        if not bind_ready.wait(timeout=bind_timeout_s):
            self.stop(timeout=2.0)
            raise LiveConnectionError(
                self._config.connection_str,
                "Timed out waiting for MAVLink endpoint initialization.",
            )

        if bind_exc_box:
            self.stop(timeout=2.0)
            raise bind_exc_box[0]

    def stop(self, *, timeout: float = 5.0) -> None:
        """Signal the receiver thread to stop, close the MAVLink socket, and join cleanly."""
        self._stop_event.set()
        with self._lock:
            conn = self._active_conn
            thread = self._thread

        # Close socket proactively so any blocked recv_match unblocks promptly.
        _safe_close_connection(conn)

        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)

        with self._lock:
            self._active_conn = None
            if not (self._thread is not None and self._thread.is_alive()):
                self._thread = None
            if self._state != "ERROR":
                self._state = "DISCONNECTED"

    def _set_state(
        self,
        new_state: LiveConnectionState,
        error: LiveErrorInfo | None = None,
    ) -> LiveConnectionState:
        with self._lock:
            prev = self._state
            self._state = new_state
            self._last_error = error
            return prev

    def _open_connection(self) -> ReadOnlyMavlinkConnection:
        try:
            conn = self._connection_factory(self._config.connection_str)
        except Exception as err:
            if _is_port_conflict(err):
                raise LivePortConflictError(self._config.connection_str, str(err)) from err
            raise LiveConnectionError(self._config.connection_str, str(err)) from err
        with self._lock:
            self._active_conn = conn
        return conn

    def _publish_snapshot(self, state: LiveConnectionState, now_mono_ns: int) -> None:
        snap = self._aggregator.build_snapshot(state, now_mono_ns=now_mono_ns)
        self._on_snapshot(snap)

    def _drain_messages(
        self,
        conn: ReadOnlyMavlinkConnection,
        *,
        poll_timeout_s: float,
    ) -> list[Any]:
        msgs: list[Any] = []
        max_batch = self._config.max_drain_batch

        for _ in range(max_batch):
            msg = conn.recv_match(type=_ALLOWED_LIVE_MESSAGE_LIST, blocking=False)
            if msg is None:
                break
            msgs.append(msg)

        if not msgs and not self._stop_event.is_set() and poll_timeout_s > 0.0:
            first = conn.recv_match(
                type=_ALLOWED_LIVE_MESSAGE_LIST,
                blocking=True,
                timeout=poll_timeout_s,
            )
            if first is not None:
                msgs.append(first)
                for _ in range(max_batch - 1):
                    nxt = conn.recv_match(type=_ALLOWED_LIVE_MESSAGE_LIST, blocking=False)
                    if nxt is None:
                        break
                    msgs.append(nxt)

        return msgs

    def _run_loop(
        self,
        bind_ready: threading.Event,
        bind_exc_box: list[LiveReceiverError],
    ) -> None:
        conn: ReadOnlyMavlinkConnection | None = None
        try:
            conn = self._open_connection()
        except LiveReceiverError as err:
            self._set_state(
                "ERROR",
                LiveErrorInfo(code=err.code, message=err.message, details=err.details),
            )
            bind_exc_box.append(err)
            bind_ready.set()
            return

        self._set_state("CONNECTING", None)
        bind_ready.set()

        publish_interval_ns = int((1.0 / self._config.publish_hz) * 1_000_000_000)
        stale_warn_ns = int(self._config.stale_warn_s * 1_000_000_000)
        stale_disconnect_ns = int(self._config.stale_disconnect_s * 1_000_000_000)
        poll_timeout_s = min(self._config.recv_poll_timeout_s, 1.0 / self._config.publish_hz)
        backoff_s = self._config.reconnect_backoff_initial_s

        last_publish_ns = 0
        was_vehicle_disconnected = False

        try:
            while not self._stop_event.is_set():
                if conn is None:
                    try:
                        conn = self._open_connection()
                        self._set_state("CONNECTING", None)
                        backoff_s = self._config.reconnect_backoff_initial_s
                    except LivePortConflictError as err:
                        self._set_state(
                            "ERROR",
                            LiveErrorInfo(
                                code=err.code, message=err.message, details=err.details
                            ),
                        )
                        self._publish_snapshot("ERROR", self._clock_ns())
                        break
                    except LiveReceiverError as err:
                        self._set_state(
                            "DISCONNECTED",
                            LiveErrorInfo(
                                code=err.code, message=err.message, details=err.details
                            ),
                        )
                        self._publish_snapshot("DISCONNECTED", self._clock_ns())
                        if self._stop_event.wait(backoff_s):
                            break
                        backoff_s = min(
                            backoff_s * 2.0, self._config.reconnect_backoff_max_s
                        )
                        continue

                try:
                    msgs = self._drain_messages(conn, poll_timeout_s=poll_timeout_s)
                except Exception as err:
                    if self._stop_event.is_set():
                        break
                    _safe_close_connection(conn)
                    conn = None
                    with self._lock:
                        self._active_conn = None
                        self._reconnect_count += 1
                    self._aggregator.reset_for_disconnect()
                    self._set_state(
                        "DISCONNECTED",
                        LiveErrorInfo(
                            code="LIVE_SOCKET_DISCONNECTED",
                            message=f"MAVLink read failed: {err}",
                            details={"connection_str": self._config.connection_str},
                        ),
                    )
                    self._publish_snapshot("DISCONNECTED", self._clock_ns())
                    if self._stop_event.wait(backoff_s):
                        break
                    backoff_s = min(backoff_s * 2.0, self._config.reconnect_backoff_max_s)
                    continue

                now_mono_ns = self._clock_ns()
                force_publish = False

                for msg in msgs:
                    if self._stop_event.is_set():
                        break
                    accepted, reboot_detected = self._aggregator.ingest(
                        msg, received_mono_ns=now_mono_ns
                    )
                    if reboot_detected:
                        force_publish = True
                    if accepted and msg.get_type() == "HEARTBEAT":
                        with self._lock:
                            if was_vehicle_disconnected:
                                self._reconnect_count += 1
                                was_vehicle_disconnected = False
                            prev_state = self._state
                            self._state = "LIVE"
                            self._last_error = None
                        if prev_state != "LIVE":
                            force_publish = True

                # Evaluate heartbeat freshness and disconnect transitions.
                last_hb_ns = self._aggregator.last_heartbeat_mono_ns
                curr_state = self.connection_state
                if last_hb_ns is not None and curr_state in ("LIVE", "STALE"):
                    hb_age_ns = max(0, now_mono_ns - last_hb_ns)
                    if hb_age_ns > stale_disconnect_ns:
                        self._aggregator.reset_for_disconnect()
                        self._set_state("DISCONNECTED", None)
                        was_vehicle_disconnected = True
                        force_publish = True
                    elif hb_age_ns > stale_warn_ns and curr_state != "STALE":
                        self._set_state("STALE", None)
                        force_publish = True

                curr_state = self.connection_state
                if force_publish or (now_mono_ns - last_publish_ns) >= publish_interval_ns:
                    self._publish_snapshot(curr_state, now_mono_ns)
                    last_publish_ns = now_mono_ns
        finally:
            with self._lock:
                active = self._active_conn
                self._active_conn = None
            _safe_close_connection(active or conn)
            with self._lock:
                if self._state != "ERROR":
                    self._state = "DISCONNECTED"
