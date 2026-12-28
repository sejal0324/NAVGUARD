import { apiRequest } from "./client";
import { DatasetSourceKind } from "./datasets";

export type ReplayStatus = "full" | "partial" | "unavailable";

export interface CoordinateConvention {
  source_frame: string;
  target_scene_frame: string;
  position_mapping: Record<string, string>;
  attitude_mapping: Record<string, string>;
}

export interface FlightTimeRange {
  start_time_ns: number | null;
  end_time_ns: number | null;
  duration_s: number | null;
  start_utc: string | null;
  end_utc: string | null;
}

export interface FlightSummaryMetrics {
  max_altitude_m: number | null;
  min_altitude_m: number | null;
  max_speed_mps: number | null;
  trajectory_length_m: number | null;
}

export interface FlightSummaryResponse {
  dataset_id: string;
  source_kind: DatasetSourceKind;
  filename: string;
  sha256: string;
  schema_version: string;
  replay_label: string;
  live_mavlink_enabled: boolean;
  replay_available: boolean;
  replay_status: ReplayStatus;
  position_available: boolean;
  orientation_available: boolean;
  global_position_available: boolean;
  gps_available: boolean;
  horizontal_residual_available: boolean;
  alignment_clock: string | null;
  is_degraded_clock: boolean;
  reference_stream: string | null;
  supported_coordinate_frames: string[];
  coordinate_convention: CoordinateConvention;
  available_streams: string[];
  unavailable_fields: string[];
  total_records: number;
  aligned_sample_count: number;
  session_count: number;
  time_range: FlightTimeRange;
  summary_metrics: FlightSummaryMetrics;
  limitations: string[];
}

export interface FlightSessionInfo {
  session_id: number;
  src_system: number | null;
  src_component: number | null;
  start_time_ns: number;
  end_time_ns: number;
  duration_s: number;
  start_utc: string | null;
  end_utc: string | null;
  sample_count: number;
  position_sample_count: number;
  orientation_sample_count: number;
  position_available: boolean;
  orientation_available: boolean;
  trajectory_length_m: number | null;
  max_altitude_m: number | null;
  max_speed_mps: number | null;
  boundary_reason: string;
}

export interface FlightSessionsResponse {
  dataset_id: string;
  schema_version: string;
  alignment_clock: string | null;
  is_degraded_clock: boolean;
  session_gap_threshold_ns: number;
  session_count: number;
  sessions: FlightSessionInfo[];
  limitations: string[];
}

export interface FlightTelemetrySample {
  sample_index: number;
  session_id: number;
  timestamp_ns: number;
  relative_time_s: number;
  received_at_utc: string | null;
  src_system: number | null;
  src_component: number | null;
  north_m: number | null;
  east_m: number | null;
  down_m: number | null;
  altitude_m: number | null;
  roll_rad: number | null;
  pitch_rad: number | null;
  yaw_rad: number | null;
  latitude_deg: number | null;
  longitude_deg: number | null;
  ground_speed_mps: number | null;
  vertical_speed_mps: number | null;
  gps_fix_type: number | null;
  satellites_visible: number | null;
  horizontal_residual_m: number | null;
}

export interface FlightTelemetryResponse {
  dataset_id: string;
  schema_version: string;
  alignment_clock: string | null;
  is_degraded_clock: boolean;
  session_id: number | null;
  session_count: number;
  total_session_samples: number;
  filtered_sample_count: number;
  offset: number;
  limit: number;
  returned_count: number;
  has_more: boolean;
  next_offset: number | null;
  selected_fields: string[];
  unavailable_fields: string[];
  samples: FlightTelemetrySample[];
}

export function fetchFlightSummary(
  datasetId: string,
  signal?: AbortSignal,
): Promise<FlightSummaryResponse> {
  return apiRequest<FlightSummaryResponse>(
    `/api/v1/datasets/${encodeURIComponent(datasetId)}/flight/summary`,
    { signal },
  );
}

export function fetchFlightSessions(
  datasetId: string,
  signal?: AbortSignal,
): Promise<FlightSessionsResponse> {
  return apiRequest<FlightSessionsResponse>(
    `/api/v1/datasets/${encodeURIComponent(datasetId)}/flight/sessions`,
    { signal },
  );
}

export interface FlightTelemetryQuery {
  sessionId?: number;
  offset?: number;
  limit?: number;
  startTimeNs?: number;
  endTimeNs?: number;
  fields?: string[];
}

export function fetchFlightTelemetryPage(
  datasetId: string,
  query: FlightTelemetryQuery = {},
  signal?: AbortSignal,
): Promise<FlightTelemetryResponse> {
  const params = new URLSearchParams();
  if (query.sessionId !== undefined) {
    params.set("session_id", String(query.sessionId));
  }
  if (query.offset !== undefined) {
    params.set("offset", String(query.offset));
  }
  if (query.limit !== undefined) {
    params.set("limit", String(query.limit));
  }
  if (query.startTimeNs !== undefined) {
    params.set("start_time_ns", String(query.startTimeNs));
  }
  if (query.endTimeNs !== undefined) {
    params.set("end_time_ns", String(query.endTimeNs));
  }
  if (query.fields && query.fields.length > 0) {
    params.set("fields", query.fields.join(","));
  }
  const qs = params.toString() ? `?${params.toString()}` : "";
  return apiRequest<FlightTelemetryResponse>(
    `/api/v1/datasets/${encodeURIComponent(datasetId)}/flight/telemetry${qs}`,
    { signal },
  );
}

export async function loadSessionTelemetry(
  datasetId: string,
  sessionId: number,
  options: {
    pageSize?: number;
    maxPages?: number;
    signal?: AbortSignal;
    onProgress?: (loaded: number, total: number) => void;
  } = {},
): Promise<FlightTelemetrySample[]> {
  const pageSize = Math.min(Math.max(options.pageSize ?? 4000, 1), 5000);
  const maxPages = options.maxPages ?? 100;
  const collected: FlightTelemetrySample[] = [];
  let offset = 0;

  for (let page = 0; page < maxPages; page += 1) {
    const resp = await fetchFlightTelemetryPage(
      datasetId,
      { sessionId, offset, limit: pageSize },
      options.signal,
    );
    collected.push(...resp.samples);
    options.onProgress?.(collected.length, resp.filtered_sample_count);
    if (!resp.has_more || resp.next_offset === null || resp.returned_count === 0) {
      break;
    }
    offset = resp.next_offset;
  }
  return collected;
}
