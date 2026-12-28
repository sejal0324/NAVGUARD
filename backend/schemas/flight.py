"""Pydantic v2 response schemas for historical flight summary, sessions, and replay telemetry."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from backend.schemas.datasets import DatasetSourceKind

ReplayStatus = Literal["full", "partial", "unavailable"]


class CoordinateConvention(BaseModel):
    """Explicit documented transform from PX4 local NED telemetry to Three.js Y-up scene."""

    source_frame: str = "PX4_LOCAL_NED"
    target_scene_frame: str = "THREE_JS_Y_UP_RIGHT_HANDED"
    position_mapping: dict[str, str] = Field(
        default_factory=lambda: {
            "scene_x_m": "east_m (position_y_m)",
            "scene_y_m": "-down_m (-position_z_m, altitude upward)",
            "scene_z_m": "-north_m (-position_x_m, north points along -Z)",
        }
    )
    attitude_mapping: dict[str, str] = Field(
        default_factory=lambda: {
            "euler_order": "YXZ",
            "x_pitch_rad": "pitch_rad (+nose up around +X East)",
            "y_yaw_rad": "-yaw_rad (clockwise NED yaw mapped to right-handed +Y Up)",
            "z_roll_rad": "-roll_rad (+right-wing down around North -Z)",
            "body_axes": "nose=-Z_local, right=+X_local, up=+Y_local",
        }
    )


class FlightTimeRange(BaseModel):
    """Recorded host-clock span for replay telemetry."""

    start_time_ns: int | None = None
    end_time_ns: int | None = None
    duration_s: float | None = None
    start_utc: str | None = None
    end_utc: str | None = None


class FlightSummaryMetrics(BaseModel):
    """Flight kinematics metrics derived strictly from valid recorded samples."""

    max_altitude_m: float | None = None
    min_altitude_m: float | None = None
    max_speed_mps: float | None = None
    trajectory_length_m: float | None = None


class FlightSummaryResponse(BaseModel):
    """Response model for GET /api/v1/datasets/{dataset_id}/flight/summary."""

    dataset_id: str
    source_kind: DatasetSourceKind
    filename: str
    sha256: str
    schema_version: str
    replay_label: str = "HISTORICAL TELEMETRY REPLAY"
    live_mavlink_enabled: bool = False
    replay_available: bool
    replay_status: ReplayStatus
    position_available: bool
    orientation_available: bool
    global_position_available: bool
    gps_available: bool
    horizontal_residual_available: bool
    alignment_clock: str | None = None
    is_degraded_clock: bool = False
    reference_stream: str | None = None
    supported_coordinate_frames: list[str] = Field(default_factory=list)
    coordinate_convention: CoordinateConvention = Field(default_factory=CoordinateConvention)
    available_streams: list[str] = Field(default_factory=list)
    unavailable_fields: list[str] = Field(default_factory=list)
    total_records: int
    aligned_sample_count: int
    session_count: int
    time_range: FlightTimeRange = Field(default_factory=FlightTimeRange)
    summary_metrics: FlightSummaryMetrics = Field(default_factory=FlightSummaryMetrics)
    limitations: list[str] = Field(default_factory=list)


class FlightSessionInfo(BaseModel):
    """Per-session boundaries and stream availability for deterministic segmented replay."""

    session_id: int
    src_system: int | None = None
    src_component: int | None = None
    start_time_ns: int
    end_time_ns: int
    duration_s: float
    start_utc: str | None = None
    end_utc: str | None = None
    sample_count: int
    position_sample_count: int
    orientation_sample_count: int
    position_available: bool
    orientation_available: bool
    trajectory_length_m: float | None = None
    max_altitude_m: float | None = None
    max_speed_mps: float | None = None
    boundary_reason: str


class FlightSessionsResponse(BaseModel):
    """Response model for GET /api/v1/datasets/{dataset_id}/flight/sessions."""

    dataset_id: str
    schema_version: str
    alignment_clock: str | None = None
    is_degraded_clock: bool = False
    session_gap_threshold_ns: int
    session_count: int
    sessions: list[FlightSessionInfo] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


class FlightTelemetrySample(BaseModel):
    """Single timestamp-aligned recorded sample without fabricated missing values."""

    sample_index: int
    session_id: int
    timestamp_ns: int
    relative_time_s: float
    received_at_utc: str | None = None
    src_system: int | None = None
    src_component: int | None = None
    north_m: float | None = None
    east_m: float | None = None
    down_m: float | None = None
    altitude_m: float | None = None
    roll_rad: float | None = None
    pitch_rad: float | None = None
    yaw_rad: float | None = None
    latitude_deg: float | None = None
    longitude_deg: float | None = None
    ground_speed_mps: float | None = None
    vertical_speed_mps: float | None = None
    gps_fix_type: int | None = None
    satellites_visible: int | None = None
    horizontal_residual_m: float | None = None


class FlightTelemetryResponse(BaseModel):
    """Bounded paginated response for GET /api/v1/datasets/{dataset_id}/flight/telemetry."""

    dataset_id: str
    schema_version: str
    alignment_clock: str | None = None
    is_degraded_clock: bool = False
    session_id: int | None = None
    session_count: int
    total_session_samples: int
    filtered_sample_count: int
    offset: int
    limit: int
    returned_count: int
    has_more: bool
    next_offset: int | None = None
    selected_fields: list[str] = Field(default_factory=list)
    unavailable_fields: list[str] = Field(default_factory=list)
    samples: list[FlightTelemetrySample] = Field(default_factory=list)
