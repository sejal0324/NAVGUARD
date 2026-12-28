"""Configuration settings for the NAVGUARD FastAPI backend."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import tempfile

from backend.live.config import (
    DEFAULT_LIVE_CONNECTION,
    DEFAULT_LIVE_MAX_HISTORY_LIMIT,
    DEFAULT_LIVE_MAX_WS_CLIENTS,
    DEFAULT_LIVE_PUBLISH_HZ,
    DEFAULT_LIVE_RING_BUFFER_SIZE,
    DEFAULT_LIVE_STALE_DISCONNECT_S,
    DEFAULT_LIVE_STALE_WARN_S,
    DEFAULT_LIVE_WS_CLIENT_QUEUE_SIZE,
    DEFAULT_LIVE_WS_HEARTBEAT_INTERVAL_S,
    DEFAULT_LIVE_WS_SEND_TIMEOUT_S,
    LiveMavlinkConfig,
    default_live_session_dir,
)

DEFAULT_CORS_ORIGINS: tuple[str, ...] = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
)
DEFAULT_API_PREFIX = "/api/v1"
DEFAULT_MAX_UPLOAD_BYTES = 250 * 1024 * 1024  # 250 MiB
DEFAULT_UPLOAD_CHUNK_BYTES = 1024 * 1024  # 1 MiB
DEFAULT_REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_JOB_WORKERS = 2
DEFAULT_JOB_MAX_QUEUE_SIZE = 16
DEFAULT_JOB_MAX_RETAINED_RECORDS = 200
DEFAULT_JOB_MAX_RETAINED_RESULTS = 50


def _default_upload_dir() -> Path:
    return Path(tempfile.gettempdir()) / "navguard_backend_uploads"


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return default


def _parse_cors_origins_env(raw: str | None) -> tuple[str, ...]:
    if raw is None or not raw.strip():
        return DEFAULT_CORS_ORIGINS
    origins = tuple(item.strip() for item in raw.split(",") if item.strip())
    return origins if origins else DEFAULT_CORS_ORIGINS


def _parse_positive_int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        parsed = int(raw.strip())
    except ValueError:
        return default
    return parsed if parsed > 0 else default


def _parse_positive_float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        parsed = float(raw.strip())
    except ValueError:
        return default
    return parsed if parsed > 0.0 else default


@dataclass(frozen=True)
class BackendSettings:
    """Immutable configuration for the NAVGUARD FastAPI application."""

    app_name: str = "NAVGUARD API"
    app_version: str = "0.1.0"
    api_prefix: str = DEFAULT_API_PREFIX
    cors_origins: tuple[str, ...] = DEFAULT_CORS_ORIGINS
    cors_allow_credentials: bool = False
    live_mavlink_enabled: bool = False
    live_auto_start: bool = False
    live_connection_str: str = DEFAULT_LIVE_CONNECTION
    live_publish_hz: float = DEFAULT_LIVE_PUBLISH_HZ
    live_stale_warn_s: float = DEFAULT_LIVE_STALE_WARN_S
    live_stale_disconnect_s: float = DEFAULT_LIVE_STALE_DISCONNECT_S
    live_ring_buffer_size: int = DEFAULT_LIVE_RING_BUFFER_SIZE
    live_ws_client_queue_size: int = DEFAULT_LIVE_WS_CLIENT_QUEUE_SIZE
    live_max_ws_clients: int = DEFAULT_LIVE_MAX_WS_CLIENTS
    live_max_history_limit: int = DEFAULT_LIVE_MAX_HISTORY_LIMIT
    live_ws_heartbeat_interval_s: float = DEFAULT_LIVE_WS_HEARTBEAT_INTERVAL_S
    live_ws_send_timeout_s: float = DEFAULT_LIVE_WS_SEND_TIMEOUT_S
    live_session_dir: Path = default_live_session_dir()
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES
    upload_chunk_bytes: int = DEFAULT_UPLOAD_CHUNK_BYTES
    repo_root: Path = DEFAULT_REPO_ROOT
    upload_dir: Path = _default_upload_dir()
    include_workspace_datasets: bool = True
    dataset_cache_max_entries: int = 8
    job_worker_count: int = DEFAULT_JOB_WORKERS
    job_max_queue_size: int = DEFAULT_JOB_MAX_QUEUE_SIZE
    job_max_retained_records: int = DEFAULT_JOB_MAX_RETAINED_RECORDS
    job_max_retained_results: int = DEFAULT_JOB_MAX_RETAINED_RESULTS
    debug: bool = False

    def __post_init__(self) -> None:
        if not self.api_prefix.startswith("/") or len(self.api_prefix) < 2:
            raise ValueError("api_prefix must start with '/' and be non-empty.")
        if self.max_upload_bytes <= 0:
            raise ValueError("max_upload_bytes must be > 0.")
        if self.upload_chunk_bytes <= 0:
            raise ValueError("upload_chunk_bytes must be > 0.")
        if self.dataset_cache_max_entries < 0:
            raise ValueError("dataset_cache_max_entries must be >= 0.")
        if self.job_worker_count < 1:
            raise ValueError("job_worker_count must be >= 1.")
        if self.job_max_queue_size < 1:
            raise ValueError("job_max_queue_size must be >= 1.")
        if self.job_max_retained_records < 1:
            raise ValueError("job_max_retained_records must be >= 1.")
        if self.job_max_retained_results < 1:
            raise ValueError("job_max_retained_results must be >= 1.")

        resolved_repo = Path(self.repo_root).resolve()
        resolved_upload = Path(self.upload_dir).resolve()
        resolved_data = (resolved_repo / "data").resolve()
        if resolved_upload == resolved_data or resolved_upload.is_relative_to(resolved_data):
            raise ValueError(
                "upload_dir must be isolated outside the repository data/ directory."
            )
        object.__setattr__(self, "repo_root", resolved_repo)
        object.__setattr__(self, "upload_dir", resolved_upload)

        validated_live = self.to_live_config()
        object.__setattr__(self, "live_connection_str", validated_live.connection_str)
        object.__setattr__(self, "live_session_dir", validated_live.session_dir)

    def to_live_config(self) -> LiveMavlinkConfig:
        """Build a validated read-only LiveMavlinkConfig from application settings."""
        return LiveMavlinkConfig(
            enabled=self.live_mavlink_enabled,
            auto_start=self.live_auto_start,
            connection_str=self.live_connection_str,
            publish_hz=self.live_publish_hz,
            stale_warn_s=self.live_stale_warn_s,
            stale_disconnect_s=self.live_stale_disconnect_s,
            ring_buffer_size=self.live_ring_buffer_size,
            ws_client_queue_size=self.live_ws_client_queue_size,
            max_ws_clients=self.live_max_ws_clients,
            max_history_limit=self.live_max_history_limit,
            ws_heartbeat_interval_s=self.live_ws_heartbeat_interval_s,
            ws_send_timeout_s=self.live_ws_send_timeout_s,
            session_dir=self.live_session_dir,
            repo_root=self.repo_root,
        )


def load_settings_from_env() -> BackendSettings:
    """Build BackendSettings from environment variables with safe defaults."""
    repo_root_raw = os.getenv("NAVGUARD_REPO_ROOT")
    upload_dir_raw = os.getenv("NAVGUARD_UPLOAD_DIR")
    live_session_dir_raw = os.getenv("NAVGUARD_LIVE_SESSION_DIR")
    live_conn_raw = os.getenv("NAVGUARD_LIVE_CONNECTION")
    return BackendSettings(
        app_name=os.getenv("NAVGUARD_APP_NAME", "NAVGUARD API").strip() or "NAVGUARD API",
        app_version=os.getenv("NAVGUARD_APP_VERSION", "0.1.0").strip() or "0.1.0",
        cors_origins=_parse_cors_origins_env(os.getenv("NAVGUARD_CORS_ORIGINS")),
        cors_allow_credentials=_parse_bool_env("NAVGUARD_CORS_ALLOW_CREDENTIALS", False),
        live_mavlink_enabled=_parse_bool_env("NAVGUARD_LIVE_MAVLINK_ENABLED", False),
        live_auto_start=_parse_bool_env("NAVGUARD_LIVE_AUTO_START", False),
        live_connection_str=(
            live_conn_raw.strip()
            if live_conn_raw and live_conn_raw.strip()
            else DEFAULT_LIVE_CONNECTION
        ),
        live_publish_hz=_parse_positive_float_env(
            "NAVGUARD_LIVE_PUBLISH_HZ", DEFAULT_LIVE_PUBLISH_HZ
        ),
        live_stale_warn_s=_parse_positive_float_env(
            "NAVGUARD_LIVE_STALE_WARN_S", DEFAULT_LIVE_STALE_WARN_S
        ),
        live_stale_disconnect_s=_parse_positive_float_env(
            "NAVGUARD_LIVE_STALE_DISCONNECT_S", DEFAULT_LIVE_STALE_DISCONNECT_S
        ),
        live_ring_buffer_size=_parse_positive_int_env(
            "NAVGUARD_LIVE_RING_BUFFER_SIZE", DEFAULT_LIVE_RING_BUFFER_SIZE
        ),
        live_ws_client_queue_size=_parse_positive_int_env(
            "NAVGUARD_LIVE_WS_CLIENT_QUEUE_SIZE", DEFAULT_LIVE_WS_CLIENT_QUEUE_SIZE
        ),
        live_max_ws_clients=_parse_positive_int_env(
            "NAVGUARD_LIVE_MAX_WS_CLIENTS", DEFAULT_LIVE_MAX_WS_CLIENTS
        ),
        live_max_history_limit=_parse_positive_int_env(
            "NAVGUARD_LIVE_MAX_HISTORY_LIMIT", DEFAULT_LIVE_MAX_HISTORY_LIMIT
        ),
        live_ws_heartbeat_interval_s=_parse_positive_float_env(
            "NAVGUARD_LIVE_WS_HEARTBEAT_INTERVAL_S", DEFAULT_LIVE_WS_HEARTBEAT_INTERVAL_S
        ),
        live_ws_send_timeout_s=_parse_positive_float_env(
            "NAVGUARD_LIVE_WS_SEND_TIMEOUT_S", DEFAULT_LIVE_WS_SEND_TIMEOUT_S
        ),
        live_session_dir=(
            Path(live_session_dir_raw)
            if live_session_dir_raw
            else default_live_session_dir()
        ),
        max_upload_bytes=_parse_positive_int_env(
            "NAVGUARD_MAX_UPLOAD_BYTES", DEFAULT_MAX_UPLOAD_BYTES
        ),
        upload_chunk_bytes=_parse_positive_int_env(
            "NAVGUARD_UPLOAD_CHUNK_BYTES", DEFAULT_UPLOAD_CHUNK_BYTES
        ),
        repo_root=Path(repo_root_raw) if repo_root_raw else DEFAULT_REPO_ROOT,
        upload_dir=Path(upload_dir_raw) if upload_dir_raw else _default_upload_dir(),
        include_workspace_datasets=_parse_bool_env(
            "NAVGUARD_INCLUDE_WORKSPACE_DATASETS", True
        ),
        dataset_cache_max_entries=_parse_positive_int_env(
            "NAVGUARD_DATASET_CACHE_MAX_ENTRIES", 8
        ),
        job_worker_count=_parse_positive_int_env(
            "NAVGUARD_JOB_WORKERS", DEFAULT_JOB_WORKERS
        ),
        job_max_queue_size=_parse_positive_int_env(
            "NAVGUARD_JOB_MAX_QUEUE_SIZE", DEFAULT_JOB_MAX_QUEUE_SIZE
        ),
        job_max_retained_records=_parse_positive_int_env(
            "NAVGUARD_JOB_MAX_RETAINED", DEFAULT_JOB_MAX_RETAINED_RECORDS
        ),
        job_max_retained_results=_parse_positive_int_env(
            "NAVGUARD_JOB_MAX_RESULTS", DEFAULT_JOB_MAX_RETAINED_RESULTS
        ),
        debug=_parse_bool_env("NAVGUARD_DEBUG", False),
    )
