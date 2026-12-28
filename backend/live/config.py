"""Configuration for the isolated read-only PX4 SITL MAVLink live ingestion layer."""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import tempfile
from typing import Literal

DEFAULT_LIVE_CONNECTION = "udpin:0.0.0.0:14540"
DEFAULT_LIVE_SOURCE_MODE: Literal["px4_sitl"] = "px4_sitl"
DEFAULT_LIVE_PUBLISH_HZ = 10.0
DEFAULT_LIVE_STALE_WARN_S = 2.0
DEFAULT_LIVE_STALE_DISCONNECT_S = 5.0
DEFAULT_LIVE_RING_BUFFER_SIZE = 3000
DEFAULT_LIVE_WS_CLIENT_QUEUE_SIZE = 32
DEFAULT_LIVE_MAX_WS_CLIENTS = 16
DEFAULT_LIVE_MAX_DRAIN_BATCH = 500
DEFAULT_LIVE_RECV_POLL_TIMEOUT_S = 0.05
DEFAULT_LIVE_RECONNECT_INITIAL_S = 0.5
DEFAULT_LIVE_RECONNECT_MAX_S = 5.0
DEFAULT_LIVE_CLOCK_REBOOT_DROP_MS = 1000
DEFAULT_LIVE_GPS_GPOS_MAX_SKEW_NS = 250_000_000
DEFAULT_LIVE_MAX_HISTORY_LIMIT = 500
DEFAULT_LIVE_WS_HEARTBEAT_INTERVAL_S = 1.0
DEFAULT_LIVE_WS_SEND_TIMEOUT_S = 2.0

_ALLOWED_CONNECTION_PREFIXES: tuple[str, ...] = ("udpin:", "udp:", "tcp:", "tcpin:")


def default_live_session_dir() -> Path:
    """Return an isolated temporary directory outside the repository data/ folder."""
    return Path(tempfile.gettempdir()) / "navguard_live_sessions"


@dataclass(frozen=True)
class LiveMavlinkConfig:
    """Validated configuration for read-only live PX4 SITL MAVLink ingestion."""

    enabled: bool = False
    auto_start: bool = False
    connection_str: str = DEFAULT_LIVE_CONNECTION
    source_mode: Literal["px4_sitl"] = DEFAULT_LIVE_SOURCE_MODE
    read_only: Literal[True] = True
    publish_hz: float = DEFAULT_LIVE_PUBLISH_HZ
    stale_warn_s: float = DEFAULT_LIVE_STALE_WARN_S
    stale_disconnect_s: float = DEFAULT_LIVE_STALE_DISCONNECT_S
    ring_buffer_size: int = DEFAULT_LIVE_RING_BUFFER_SIZE
    ws_client_queue_size: int = DEFAULT_LIVE_WS_CLIENT_QUEUE_SIZE
    max_ws_clients: int = DEFAULT_LIVE_MAX_WS_CLIENTS
    max_drain_batch: int = DEFAULT_LIVE_MAX_DRAIN_BATCH
    recv_poll_timeout_s: float = DEFAULT_LIVE_RECV_POLL_TIMEOUT_S
    reconnect_backoff_initial_s: float = DEFAULT_LIVE_RECONNECT_INITIAL_S
    reconnect_backoff_max_s: float = DEFAULT_LIVE_RECONNECT_MAX_S
    clock_reboot_drop_ms: int = DEFAULT_LIVE_CLOCK_REBOOT_DROP_MS
    gps_gpos_max_skew_ns: int = DEFAULT_LIVE_GPS_GPOS_MAX_SKEW_NS
    max_history_limit: int = DEFAULT_LIVE_MAX_HISTORY_LIMIT
    ws_heartbeat_interval_s: float = DEFAULT_LIVE_WS_HEARTBEAT_INTERVAL_S
    ws_send_timeout_s: float = DEFAULT_LIVE_WS_SEND_TIMEOUT_S
    session_dir: Path = default_live_session_dir()
    repo_root: Path | None = None

    def __post_init__(self) -> None:
        if self.read_only is not True:
            raise ValueError("LiveMavlinkConfig.read_only must always be True.")
        if self.source_mode != "px4_sitl":
            raise ValueError("Initial live source_mode must be 'px4_sitl'.")

        conn = self.connection_str.strip()
        if not conn or any(ch.isspace() for ch in conn):
            raise ValueError("connection_str must be a non-empty MAVLink endpoint without spaces.")
        if not conn.startswith(_ALLOWED_CONNECTION_PREFIXES):
            raise ValueError(
                "Read-only live connection_str must use passive/read endpoint scheme "
                f"{_ALLOWED_CONNECTION_PREFIXES}, got '{conn}'."
            )
        object.__setattr__(self, "connection_str", conn)

        if not math.isfinite(self.publish_hz) or not (0.5 <= self.publish_hz <= 50.0):
            raise ValueError("publish_hz must be finite and in [0.5, 50.0].")
        if not math.isfinite(self.stale_warn_s) or self.stale_warn_s <= 0.0:
            raise ValueError("stale_warn_s must be finite and > 0.")
        if (
            not math.isfinite(self.stale_disconnect_s)
            or self.stale_disconnect_s <= self.stale_warn_s
        ):
            raise ValueError("stale_disconnect_s must be finite and > stale_warn_s.")
        if self.ring_buffer_size < 1:
            raise ValueError("ring_buffer_size must be >= 1.")
        if self.ws_client_queue_size < 1:
            raise ValueError("ws_client_queue_size must be >= 1.")
        if self.max_ws_clients < 1:
            raise ValueError("max_ws_clients must be >= 1.")
        if self.max_drain_batch < 1:
            raise ValueError("max_drain_batch must be >= 1.")
        if not math.isfinite(self.recv_poll_timeout_s) or self.recv_poll_timeout_s <= 0.0:
            raise ValueError("recv_poll_timeout_s must be finite and > 0.")
        if (
            not math.isfinite(self.reconnect_backoff_initial_s)
            or self.reconnect_backoff_initial_s <= 0.0
        ):
            raise ValueError("reconnect_backoff_initial_s must be finite and > 0.")
        if (
            not math.isfinite(self.reconnect_backoff_max_s)
            or self.reconnect_backoff_max_s < self.reconnect_backoff_initial_s
        ):
            raise ValueError(
                "reconnect_backoff_max_s must be finite and >= reconnect_backoff_initial_s."
            )
        if self.clock_reboot_drop_ms < 0:
            raise ValueError("clock_reboot_drop_ms must be >= 0.")
        if self.gps_gpos_max_skew_ns <= 0:
            raise ValueError("gps_gpos_max_skew_ns must be > 0.")
        if self.max_history_limit < 1:
            raise ValueError("max_history_limit must be >= 1.")
        if not math.isfinite(self.ws_heartbeat_interval_s) or self.ws_heartbeat_interval_s <= 0.0:
            raise ValueError("ws_heartbeat_interval_s must be finite and > 0.")
        if not math.isfinite(self.ws_send_timeout_s) or self.ws_send_timeout_s <= 0.0:
            raise ValueError("ws_send_timeout_s must be finite and > 0.")

        resolved_session_dir = Path(self.session_dir).resolve()
        if self.repo_root is not None:
            resolved_data = (Path(self.repo_root).resolve() / "data").resolve()
            if (
                resolved_session_dir == resolved_data
                or resolved_session_dir.is_relative_to(resolved_data)
            ):
                raise ValueError(
                    "live session_dir must be isolated outside the repository data/ directory."
                )
        object.__setattr__(self, "session_dir", resolved_session_dir)
