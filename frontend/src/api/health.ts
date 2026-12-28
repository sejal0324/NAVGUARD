import { apiRequest } from "./client";

export interface SchemaVersionInfo {
  version: string;
  description: string;
  column_count: number;
  timestamp_domains: Record<string, string>;
}

export interface DetectorVersionInfo {
  version: string;
  module: string;
  rule_based: boolean;
  status: string;
}

export interface BackendCapabilities {
  live_mavlink_enabled: boolean;
  csv_upload_enabled: boolean;
  csv_quality_enabled: boolean;
  csv_analysis_enabled: boolean;
  background_jobs_enabled: boolean;
  jobs_persistent: boolean;
  job_worker_count: number;
  job_max_queue_size: number;
  evaluation_api_enabled: boolean;
  database_enabled: boolean;
  auth_enabled: boolean;
  max_upload_bytes: number;
  core_modules_available: string[];
}

export interface HealthResponse {
  status: string;
  service: string;
  version: string;
  phase: string;
  supported_schemas: SchemaVersionInfo[];
  detector_versions: Record<string, DetectorVersionInfo>;
  capabilities: BackendCapabilities;
}

export function fetchHealth(signal?: AbortSignal): Promise<HealthResponse> {
  return apiRequest<HealthResponse>("/api/v1/health", { signal });
}
