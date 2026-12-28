"""Application-scoped singleton lifecycle service for read-only live PX4 SITL telemetry."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Callable

from fastapi import status

from backend.errors import BackendApiError
from backend.live.broadcaster import LiveSubscriber, LiveTelemetryBroadcaster
from backend.live.config import LiveMavlinkConfig
from backend.live.normalizer import LiveVehicleStateAggregator
from backend.live.receiver import (
    MavlinkLiveReceiver,
    LiveReceiverError,
    ReadOnlyMavlinkConnection,
)
from backend.schemas.live import (
    LiveConnectionState,
    LiveErrorInfo,
    LiveServiceStatus,
    LiveTelemetrySnapshot,
)

logger = logging.getLogger(__name__)


class LiveTelemetryService:
    """Manages the single read-only MAVLink receiver, normalizer, and broadcaster."""

    def __init__(
        self,
        config: LiveMavlinkConfig,
        *,
        connection_factory: Callable[[str], ReadOnlyMavlinkConnection] | None = None,
        clock_ns: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        self._config = config
        self._clock_ns = clock_ns
        self._lock = threading.RLock()
        self._shutdown_requested = False
        self._last_startup_error: LiveErrorInfo | None = None

        self._aggregator = LiveVehicleStateAggregator(config)
        self._broadcaster = LiveTelemetryBroadcaster(
            ring_buffer_size=config.ring_buffer_size,
            client_queue_size=config.ws_client_queue_size,
            max_clients=config.max_ws_clients,
        )
        self._receiver = MavlinkLiveReceiver(
            config,
            self._aggregator,
            self._broadcaster.publish,
            connection_factory=connection_factory,
            clock_ns=clock_ns,
        )

    @property
    def config(self) -> LiveMavlinkConfig:
        return self._config

    @property
    def broadcaster(self) -> LiveTelemetryBroadcaster:
        return self._broadcaster

    @property
    def is_running(self) -> bool:
        return self._receiver.is_running

    def startup(self) -> None:
        """Called during FastAPI lifespan startup; auto-starts only if explicitly opted in."""
        if not self._config.enabled or not self._config.auto_start:
            return
        try:
            self.start()
        except LiveReceiverError as err:
            with self._lock:
                self._last_startup_error = LiveErrorInfo(
                    code=err.code,
                    message=err.message,
                    details=err.details,
                )
            logger.warning(
                "Live MAVLink auto-start did not bind (%s): %s", err.code, err.message
            )

    def start(self, *, bind_timeout_s: float = 3.0) -> LiveServiceStatus:
        """Start the single read-only live receiver if enabled and not already active."""
        with self._lock:
            if not self._config.enabled:
                raise BackendApiError(
                    status_code=status.HTTP_501_NOT_IMPLEMENTED,
                    code="LIVE_MAVLINK_DISABLED",
                    message=(
                        "Live MAVLink monitoring is disabled in configuration "
                        "(set NAVGUARD_LIVE_MAVLINK_ENABLED=true to enable)."
                    ),
                    details={"live_mavlink_enabled": False},
                )
            if self._shutdown_requested:
                raise BackendApiError(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    code="LIVE_SERVICE_SHUTTING_DOWN",
                    message="Live telemetry service is shutting down.",
                )
            if self._receiver.is_running:
                return self.get_status()

            self._last_startup_error = None
            self._broadcaster.clear_latest()
            self._broadcaster.start()
            try:
                self._receiver.start(bind_timeout_s=bind_timeout_s)
            except LiveReceiverError as err:
                self._last_startup_error = LiveErrorInfo(
                    code=err.code,
                    message=err.message,
                    details=err.details,
                )
                raise

        return self.get_status()

    def stop(self, *, timeout: float = 5.0) -> LiveServiceStatus:
        """Stop the live receiver, close its UDP socket, and notify WebSocket subscribers."""
        with self._lock:
            was_running = self._receiver.is_running
            self._receiver.stop(timeout=timeout)
            self._aggregator.reset_for_disconnect()
            if self._config.enabled and (was_running or self._broadcaster.is_active):
                terminal_snap = self._aggregator.build_snapshot(
                    "DISCONNECTED",
                    now_mono_ns=self._clock_ns(),
                )
                self._broadcaster.stop_and_notify(terminal_snap)
            elif self._broadcaster.is_active:
                terminal_snap = self._aggregator.build_snapshot(
                    "DISABLED" if not self._config.enabled else "DISCONNECTED",
                    now_mono_ns=self._clock_ns(),
                )
                self._broadcaster.stop_and_notify(terminal_snap)
        return self.get_status()

    def shutdown(self, *, wait: bool = True, timeout: float = 5.0) -> None:
        """Cleanly shut down live telemetry resources during FastAPI app teardown."""
        with self._lock:
            self._shutdown_requested = True
        self._receiver.stop(timeout=timeout if wait else 0.1)
        self._broadcaster.close_all()

    def get_status(self) -> LiveServiceStatus:
        """Return current operational state, source lock, counts, and errors."""
        agg_stats = self._aggregator.stats
        bc_metrics = self._broadcaster.metrics()
        now_mono_ns = self._clock_ns()

        rx_state: LiveConnectionState
        if not self._config.enabled:
            rx_state = "DISABLED"
        else:
            rx_state = self._receiver.connection_state

        if self._receiver.is_running:
            receiver_state = "running"
        elif rx_state == "ERROR":
            receiver_state = "error"
        else:
            receiver_state = "stopped"

        last_hb_mono = self._aggregator.last_heartbeat_mono_ns
        hb_age_ms = (
            round(max(0, now_mono_ns - last_hb_mono) / 1_000_000.0, 3)
            if last_hb_mono is not None
            else None
        )
        hb_received = last_hb_mono is not None
        hb_fresh = (
            hb_age_ms is not None
            and hb_age_ms <= (self._config.stale_warn_s * 1000.0)
            and rx_state == "LIVE"
        )

        last_msg_mono = self._aggregator.last_msg_mono_ns
        telemetry_age_ms = (
            round(max(0, now_mono_ns - last_msg_mono) / 1_000_000.0, 3)
            if last_msg_mono is not None
            else None
        )

        err = self._receiver.last_error or self._last_startup_error

        return LiveServiceStatus(
            enabled=self._config.enabled,
            read_only=True,
            receiver_state=receiver_state,  # type: ignore[arg-type]
            connection_state=rx_state,
            connection_str=self._config.connection_str,
            source_mode=self._config.source_mode,
            session_id=self._aggregator.session_id,
            target_system=self._aggregator.target_system,
            target_component=self._aggregator.target_component,
            heartbeat_received=hb_received,
            heartbeat_fresh=hb_fresh,
            heartbeat_age_ms=hb_age_ms,
            last_message_utc=self._aggregator.last_msg_utc,
            telemetry_age_ms=telemetry_age_ms,
            messages_received=agg_stats["messages_received"],
            messages_ignored=agg_stats["messages_ignored"],
            snapshots_published=agg_stats["snapshots_published"],
            reboot_count=agg_stats["reboot_count"],
            reconnect_count=self._receiver.reconnect_count,
            active_subscribers=bc_metrics["active_subscribers"],
            ring_buffer_size=bc_metrics["ring_buffer_size"],
            ring_buffer_capacity=bc_metrics["ring_buffer_capacity"],
            dropped_frames_total=bc_metrics["dropped_frames_total"],
            last_error=err,
            started_at_utc=self._receiver.started_at_utc,
            last_heartbeat_utc=self._aggregator.last_heartbeat_utc,
        )

    def get_latest_snapshot(self) -> LiveTelemetrySnapshot | None:
        return self._broadcaster.get_latest()

    def get_history(
        self,
        limit: int = 200,
        *,
        session_id: str | None = None,
    ) -> list[LiveTelemetrySnapshot]:
        return self._broadcaster.get_history(limit=limit, session_id=session_id)

    def get_history_session_ids(self) -> list[str]:
        return self._broadcaster.get_session_ids()

    def subscribe(self, loop: asyncio.AbstractEventLoop | None = None) -> LiveSubscriber:
        return self._broadcaster.subscribe(loop=loop)

    def unsubscribe(self, subscriber_id: str) -> None:
        self._broadcaster.unsubscribe(subscriber_id)
