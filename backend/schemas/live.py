"""Pydantic v2 schemas for read-only live PX4 SITL MAVLink telemetry and service status."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

LiveConnectionState = Literal[
    "DISABLED",
    "DISCONNECTED",
    "CONNECTING",
    "LIVE",
    "STALE",
    "ERROR",
]


class LiveSourceInfo(BaseModel):
    """MAVLink source identity locked from the PX4 autopilot heartbeat."""

    src_system: int | None = None
    src_component: int | None = None
    autopilot: int | None = None
    vehicle_type: int | None = None
    mavlink_version: int | None = None


class LiveFreshnessInfo(BaseModel):
    """Host and onboard timestamp domains with explicit per-stream ages."""

    last_msg_utc: str | None = None
    last_msg_mono_ns: int | None = None
    last_heartbeat_mono_ns: int | None = None
    onboard_time_usec: int | None = None
    onboard_time_usec_domain: Literal["boot_us", "unix_epoch_us"] | None = None
    onboard_time_boot_ms: int | None = None
    stream_ages_ms: dict[str, float | None] = Field(default_factory=dict)
    is_stale: bool = True


class LiveVehicleInfo(BaseModel):
    """Vehicle arming, PX4 mode, system status, and landed state."""

    armed: bool | None = None
    base_mode: int | None = None
    custom_mode: int | None = None
    px4_main_mode: int | None = None
    px4_sub_mode: int | None = None
    system_status: int | None = None
    landed_state: int | None = None


class LiveGpsInfo(BaseModel):
    """Raw GNSS telemetry from MAVLink GPS_RAW_INT without zero-imputation."""

    latitude_deg: float | None = None
    longitude_deg: float | None = None
    altitude_msl_m: float | None = None
    alt_ellipsoid_m: float | None = None
    fix_type: int | None = None
    position_valid: bool | None = None
    satellites_visible: int | None = None
    hdop: float | None = None
    vdop: float | None = None
    h_acc_m: float | None = None
    v_acc_m: float | None = None
    vel_acc_mps: float | None = None
    velocity_mps: float | None = None
    course_deg: float | None = None
    yaw_deg: float | None = None
    fresh: bool = False


class LiveGlobalPositionInfo(BaseModel):
    """Coupled EKF2 fused global position from GLOBAL_POSITION_INT."""

    latitude_deg: float | None = None
    longitude_deg: float | None = None
    altitude_msl_m: float | None = None
    relative_alt_m: float | None = None
    vx_mps: float | None = None
    vy_mps: float | None = None
    vz_mps: float | None = None
    heading_deg: float | None = None
    fresh: bool = False


class LiveLocalPositionInfo(BaseModel):
    """Coupled EKF2 local NED position and velocity from LOCAL_POSITION_NED."""

    north_m: float | None = None
    east_m: float | None = None
    down_m: float | None = None
    vx_mps: float | None = None
    vy_mps: float | None = None
    vz_mps: float | None = None
    fresh: bool = False


class LiveAttitudeInfo(BaseModel):
    """Coupled EKF2 Euler attitude and body rates from ATTITUDE."""

    roll_rad: float | None = None
    pitch_rad: float | None = None
    yaw_rad: float | None = None
    roll_speed_rad_s: float | None = None
    pitch_speed_rad_s: float | None = None
    yaw_speed_rad_s: float | None = None
    fresh: bool = False


class LiveImuInfo(BaseModel):
    """Raw IMU and magnetometer telemetry gated by HIGHRES_IMU.fields_updated."""

    accel_x_mps2: float | None = None
    accel_y_mps2: float | None = None
    accel_z_mps2: float | None = None
    gyro_x_rad_s: float | None = None
    gyro_y_rad_s: float | None = None
    gyro_z_rad_s: float | None = None
    mag_x_gauss: float | None = None
    mag_y_gauss: float | None = None
    mag_z_gauss: float | None = None
    fields_updated: int | None = None
    accel_gyro_fresh: bool = False
    mag_fresh: bool = False


class LiveBarometerInfo(BaseModel):
    """Barometric pressure and altitude fields gated by HIGHRES_IMU.fields_updated."""

    abs_pressure_hpa: float | None = None
    diff_pressure_hpa: float | None = None
    pressure_alt_m: float | None = None
    temperature_c: float | None = None
    baro_fresh: bool = False


class LiveEstimatorInfo(BaseModel):
    """Coupled PX4 EKF2 innovation ratios and status flags from ESTIMATOR_STATUS."""

    flags: int | None = None
    decoded_flags: dict[str, bool] = Field(default_factory=dict)
    vel_ratio: float | None = None
    pos_horiz_ratio: float | None = None
    pos_vert_ratio: float | None = None
    mag_ratio: float | None = None
    hagl_ratio: float | None = None
    tas_ratio: float | None = None
    pos_horiz_accuracy_m: float | None = None
    pos_vert_accuracy_m: float | None = None
    fresh: bool = False


class LiveSysStatusInfo(BaseModel):
    """Autopilot onboard sensor bitmasks and link/battery status from SYS_STATUS."""

    sensors_present: int | None = None
    sensors_enabled: int | None = None
    sensors_health: int | None = None
    sensors_present_extended: int | None = None
    sensors_enabled_extended: int | None = None
    sensors_health_extended: int | None = None
    cpu_load_pct: float | None = None
    battery_voltage_v: float | None = None
    battery_current_a: float | None = None
    battery_remaining_pct: int | None = None
    drop_rate_comm_pct: float | None = None
    errors_comm: int | None = None
    fresh: bool = False


class LiveDerivedInfo(BaseModel):
    """Derived real-time kinematic and GPS-vs-fused consistency metrics."""

    horizontal_residual_m: float | None = None
    gps_ground_speed_mps: float | None = None
    gpos_ground_speed_mps: float | None = None
    local_ground_speed_mps: float | None = None


class LiveTelemetrySnapshot(BaseModel):
    """Normalized read-only live telemetry snapshot published by LiveTelemetryBroadcaster."""

    model_config = ConfigDict(populate_by_name=True)

    schema_name: str = Field(default="navguard.live.v1", alias="schema")
    seq: int
    session_id: str | None = None
    connection_state: LiveConnectionState
    read_only: bool = True
    published_at_utc: str
    published_mono_ns: int
    source: LiveSourceInfo = Field(default_factory=LiveSourceInfo)
    freshness: LiveFreshnessInfo = Field(default_factory=LiveFreshnessInfo)
    vehicle: LiveVehicleInfo = Field(default_factory=LiveVehicleInfo)
    gps: LiveGpsInfo = Field(default_factory=LiveGpsInfo)
    global_position: LiveGlobalPositionInfo = Field(default_factory=LiveGlobalPositionInfo)
    local_position: LiveLocalPositionInfo = Field(default_factory=LiveLocalPositionInfo)
    attitude: LiveAttitudeInfo = Field(default_factory=LiveAttitudeInfo)
    imu: LiveImuInfo = Field(default_factory=LiveImuInfo)
    barometer: LiveBarometerInfo = Field(default_factory=LiveBarometerInfo)
    estimator: LiveEstimatorInfo = Field(default_factory=LiveEstimatorInfo)
    sys_status: LiveSysStatusInfo = Field(default_factory=LiveSysStatusInfo)
    derived: LiveDerivedInfo = Field(default_factory=LiveDerivedInfo)


class LiveErrorInfo(BaseModel):
    """Structured error descriptor for live MAVLink receiver failures."""

    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class LiveServiceStatus(BaseModel):
    """Operational status snapshot for the singleton LiveTelemetryService."""

    enabled: bool
    read_only: bool = True
    receiver_state: Literal["stopped", "running", "error"] = "stopped"
    connection_state: LiveConnectionState
    connection_str: str
    source_mode: str = "px4_sitl"
    session_id: str | None = None
    target_system: int | None = None
    target_component: int | None = None
    heartbeat_received: bool = False
    heartbeat_fresh: bool = False
    heartbeat_age_ms: float | None = None
    last_message_utc: str | None = None
    telemetry_age_ms: float | None = None
    messages_received: int = 0
    messages_ignored: int = 0
    snapshots_published: int = 0
    reboot_count: int = 0
    reconnect_count: int = 0
    active_subscribers: int = 0
    ring_buffer_size: int = 0
    ring_buffer_capacity: int = 0
    dropped_frames_total: int = 0
    last_error: LiveErrorInfo | None = None
    started_at_utc: str | None = None
    last_heartbeat_utc: str | None = None


class LiveHistoryResponse(BaseModel):
    """Bounded recent telemetry snapshot history response for GET /api/v1/live/history."""

    enabled: bool
    read_only: bool = True
    connection_state: LiveConnectionState
    session_id: str | None = None
    session_filter: str | None = None
    session_ids_in_buffer: list[str] = Field(default_factory=list)
    limit_requested: int
    limit_applied: int
    max_limit: int
    returned_count: int
    total_buffered: int
    samples: list[LiveTelemetrySnapshot] = Field(default_factory=list)


class LiveWebSocketEnvelope(BaseModel):
    """Structured JSON envelope sent over WS /api/v1/live/stream."""

    model_config = ConfigDict(populate_by_name=True)

    schema_name: str = Field(default="navguard.live.ws.v1", alias="schema")
    type: Literal["status", "telemetry_snapshot", "connection_state", "heartbeat", "error"]
    timestamp_utc: str
    session_id: str | None = None
    connection_state: LiveConnectionState
    read_only: bool = True
    seq: int | None = None
    previous_state: LiveConnectionState | None = None
    reason: str | None = None
    snapshot: LiveTelemetrySnapshot | None = None
    status: LiveServiceStatus | None = None
    error: LiveErrorInfo | None = None
