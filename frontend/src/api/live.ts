/** Typed REST and WebSocket client for read-only NAVGUARD live PX4 telemetry (/api/v1/live). */

import { apiRequest, getApiBaseUrl } from "./client";

export type LiveConnectionState =
  | "DISABLED"
  | "DISCONNECTED"
  | "CONNECTING"
  | "LIVE"
  | "STALE"
  | "ERROR";

export type LiveReceiverState = "stopped" | "running" | "error";

export interface LiveSourceInfo {
  src_system: number | null;
  src_component: number | null;
  autopilot: number | null;
  vehicle_type: number | null;
  mavlink_version: number | null;
}

export interface LiveFreshnessInfo {
  last_msg_utc: string | null;
  last_msg_mono_ns: number | null;
  last_heartbeat_mono_ns: number | null;
  onboard_time_usec: number | null;
  onboard_time_usec_domain: "boot_us" | "unix_epoch_us" | null;
  onboard_time_boot_ms: number | null;
  stream_ages_ms: Record<string, number | null>;
  is_stale: boolean;
}

export interface LiveVehicleInfo {
  armed: boolean | null;
  base_mode: number | null;
  custom_mode: number | null;
  px4_main_mode: number | null;
  px4_sub_mode: number | null;
  system_status: number | null;
  landed_state: number | null;
}

export interface LiveGpsInfo {
  latitude_deg: number | null;
  longitude_deg: number | null;
  altitude_msl_m: number | null;
  alt_ellipsoid_m: number | null;
  fix_type: number | null;
  position_valid: boolean | null;
  satellites_visible: number | null;
  hdop: number | null;
  vdop: number | null;
  h_acc_m: number | null;
  v_acc_m: number | null;
  vel_acc_mps: number | null;
  velocity_mps: number | null;
  course_deg: number | null;
  yaw_deg: number | null;
  fresh: boolean;
}

export interface LiveGlobalPositionInfo {
  latitude_deg: number | null;
  longitude_deg: number | null;
  altitude_msl_m: number | null;
  relative_alt_m: number | null;
  vx_mps: number | null;
  vy_mps: number | null;
  vz_mps: number | null;
  heading_deg: number | null;
  fresh: boolean;
}

export interface LiveLocalPositionInfo {
  north_m: number | null;
  east_m: number | null;
  down_m: number | null;
  vx_mps: number | null;
  vy_mps: number | null;
  vz_mps: number | null;
  fresh: boolean;
}

export interface LiveAttitudeInfo {
  roll_rad: number | null;
  pitch_rad: number | null;
  yaw_rad: number | null;
  roll_speed_rad_s: number | null;
  pitch_speed_rad_s: number | null;
  yaw_speed_rad_s: number | null;
  fresh: boolean;
}

export interface LiveImuInfo {
  accel_x_mps2: number | null;
  accel_y_mps2: number | null;
  accel_z_mps2: number | null;
  gyro_x_rad_s: number | null;
  gyro_y_rad_s: number | null;
  gyro_z_rad_s: number | null;
  mag_x_gauss: number | null;
  mag_y_gauss: number | null;
  mag_z_gauss: number | null;
  fields_updated: number | null;
  accel_gyro_fresh: boolean;
  mag_fresh: boolean;
}

export interface LiveBarometerInfo {
  abs_pressure_hpa: number | null;
  diff_pressure_hpa: number | null;
  pressure_alt_m: number | null;
  temperature_c: number | null;
  baro_fresh: boolean;
}

export interface LiveEstimatorInfo {
  flags: number | null;
  decoded_flags: Record<string, boolean>;
  vel_ratio: number | null;
  pos_horiz_ratio: number | null;
  pos_vert_ratio: number | null;
  mag_ratio: number | null;
  hagl_ratio: number | null;
  tas_ratio: number | null;
  pos_horiz_accuracy_m: number | null;
  pos_vert_accuracy_m: number | null;
  fresh: boolean;
}

export interface LiveSysStatusInfo {
  sensors_present: number | null;
  sensors_enabled: number | null;
  sensors_health: number | null;
  sensors_present_extended: number | null;
  sensors_enabled_extended: number | null;
  sensors_health_extended: number | null;
  cpu_load_pct: number | null;
  battery_voltage_v: number | null;
  battery_current_a: number | null;
  battery_remaining_pct: number | null;
  drop_rate_comm_pct: number | null;
  errors_comm: number | null;
  fresh: boolean;
}

export interface LiveDerivedInfo {
  horizontal_residual_m: number | null;
  gps_ground_speed_mps: number | null;
  gpos_ground_speed_mps: number | null;
  local_ground_speed_mps: number | null;
}

export interface LiveTelemetrySnapshot {
  schema: string;
  seq: number;
  session_id: string | null;
  connection_state: LiveConnectionState;
  read_only: boolean;
  published_at_utc: string;
  published_mono_ns: number;
  source: LiveSourceInfo;
  freshness: LiveFreshnessInfo;
  vehicle: LiveVehicleInfo;
  gps: LiveGpsInfo;
  global_position: LiveGlobalPositionInfo;
  local_position: LiveLocalPositionInfo;
  attitude: LiveAttitudeInfo;
  imu: LiveImuInfo;
  barometer: LiveBarometerInfo;
  estimator: LiveEstimatorInfo;
  sys_status: LiveSysStatusInfo;
  derived: LiveDerivedInfo;
}

export interface LiveErrorInfo {
  code: string;
  message: string;
  details: Record<string, unknown>;
}

export interface LiveServiceStatus {
  enabled: boolean;
  read_only: boolean;
  receiver_state: LiveReceiverState;
  connection_state: LiveConnectionState;
  connection_str: string;
  source_mode: string;
  session_id: string | null;
  target_system: number | null;
  target_component: number | null;
  heartbeat_received: boolean;
  heartbeat_fresh: boolean;
  heartbeat_age_ms: number | null;
  last_message_utc: string | null;
  telemetry_age_ms: number | null;
  messages_received: number;
  messages_ignored: number;
  snapshots_published: number;
  reboot_count: number;
  reconnect_count: number;
  active_subscribers: number;
  ring_buffer_size: number;
  ring_buffer_capacity: number;
  dropped_frames_total: number;
  last_error: LiveErrorInfo | null;
  started_at_utc: string | null;
  last_heartbeat_utc: string | null;
}

export interface LiveHistoryResponse {
  enabled: boolean;
  read_only: boolean;
  connection_state: LiveConnectionState;
  session_id: string | null;
  session_filter: string | null;
  session_ids_in_buffer: string[];
  limit_requested: number;
  limit_applied: number;
  max_limit: number;
  returned_count: number;
  total_buffered: number;
  samples: LiveTelemetrySnapshot[];
}

export type LiveWebSocketMessageType =
  | "status"
  | "telemetry_snapshot"
  | "connection_state"
  | "heartbeat"
  | "error";

export interface LiveWebSocketEnvelope {
  schema: string;
  type: LiveWebSocketMessageType;
  timestamp_utc: string;
  session_id: string | null;
  connection_state: LiveConnectionState;
  read_only: boolean;
  previous_state?: LiveConnectionState | null;
  reason?: string | null;
  seq?: number | null;
  status?: LiveServiceStatus | null;
  snapshot?: LiveTelemetrySnapshot | null;
  error?: LiveErrorInfo | null;
}

export function fetchLiveStatus(signal?: AbortSignal): Promise<LiveServiceStatus> {
  return apiRequest<LiveServiceStatus>("/api/v1/live/status", { signal });
}

export function startLiveMonitoring(signal?: AbortSignal): Promise<LiveServiceStatus> {
  return apiRequest<LiveServiceStatus>("/api/v1/live/start", {
    method: "POST",
    signal,
  });
}

export function stopLiveMonitoring(signal?: AbortSignal): Promise<LiveServiceStatus> {
  return apiRequest<LiveServiceStatus>("/api/v1/live/stop", {
    method: "POST",
    signal,
  });
}

export function fetchLiveSnapshot(signal?: AbortSignal): Promise<LiveTelemetrySnapshot> {
  return apiRequest<LiveTelemetrySnapshot>("/api/v1/live/snapshot", { signal });
}

export function fetchLiveHistory(options?: {
  limit?: number;
  sessionId?: string;
  currentSessionOnly?: boolean;
  signal?: AbortSignal;
}): Promise<LiveHistoryResponse> {
  const params = new URLSearchParams();
  if (options?.limit !== undefined) {
    params.set("limit", String(options.limit));
  }
  if (options?.sessionId) {
    params.set("session_id", options.sessionId);
  }
  if (options?.currentSessionOnly) {
    params.set("current_session_only", "true");
  }
  const query = params.toString();
  const path = query ? `/api/v1/live/history?${query}` : "/api/v1/live/history";
  return apiRequest<LiveHistoryResponse>(path, { signal: options?.signal });
}

export function getLiveWebSocketUrl(): string {
  const apiBase = getApiBaseUrl();
  const wsBase = apiBase.startsWith("https://")
    ? `wss://${apiBase.slice("https://".length)}`
    : apiBase.startsWith("http://")
      ? `ws://${apiBase.slice("http://".length)}`
      : apiBase;
  return `${wsBase.replace(/\/+$/, "")}/api/v1/live/stream`;
}
