import { apiRequest } from "./client";

export type DatasetSourceKind = "upload" | "workspace_readonly";

export interface DatasetSummary {
  dataset_id: string;
  source_kind: DatasetSourceKind;
  deletable: boolean;
  filename: string;
  sha256: string | null;
  byte_size: number | null;
  schema_version: string | null;
  num_records: number | null;
  num_columns: number | null;
  created_at_utc: string | null;
  workspace_info: Record<string, unknown> | null;
}

export interface DatasetListResponse {
  datasets: DatasetSummary[];
  total_count: number;
  upload_count: number;
  workspace_count: number;
}

export interface DatasetUploadResponse {
  dataset_id: string;
  source_kind: "upload";
  deletable: boolean;
  filename: string;
  sha256: string;
  byte_size: number;
  schema_version: string;
  schema_description: string;
  column_validation_status: string;
  num_records: number;
  num_columns: number;
  invalid_numeric_count: number;
  invalid_boolean_count: number;
  missing_value_count: number;
  timestamp_domains: Record<string, string>;
  created_at_utc: string;
  validation_warnings: string[];
}

export interface DatasetDetailResponse {
  dataset_id: string;
  source_kind: DatasetSourceKind;
  deletable: boolean;
  filename: string;
  sha256: string;
  byte_size: number;
  schema_version: string;
  schema_description: string;
  column_validation_status: string;
  num_records: number;
  num_columns: number;
  invalid_numeric_count: number;
  invalid_boolean_count: number;
  missing_value_count: number;
  columns: string[];
  timestamp_domains: Record<string, string>;
  created_at_utc: string | null;
  validation_warnings: string[];
  workspace_info: Record<string, unknown> | null;
}

export interface DatasetDeleteResponse {
  dataset_id: string;
  deleted: boolean;
  message: string;
}

export interface QualityDatasetSummary {
  schema_version: string;
  schema_description: string;
  total_records: number;
  total_columns: number;
  is_empty_dataset: boolean;
  empty_records: number;
  missing_cells_total: number;
  supported_message_types_observed: string[];
  unknown_message_types_observed: string[];
}

export interface QualityAnalysisResponse {
  dataset_id: string;
  source_kind: DatasetSourceKind;
  sha256: string;
  schema_version: string;
  dataset_summary: QualityDatasetSummary;
  message_distribution: Record<string, unknown>;
  field_completeness: Record<string, unknown>;
  timestamp_quality: Record<string, unknown>;
  gps_quality: Record<string, unknown>;
  sensor_availability: Record<string, unknown>;
  duplicate_analysis: Record<string, unknown>;
  numeric_validity: Record<string, unknown>;
  limitations: string[];
}

export interface NavigationSeriesRow {
  alignment_clock_ns?: number | null;
  ref_row_index?: number | null;
  horizontal_residual_m?: number | null;
  host_residual_rate_mps?: number | null;
  consistency_indicator?: string | null;
  satellites_visible?: number | null;
}

export interface NavigationAnalysisResultPayload {
  dataset_id: string;
  source_kind: DatasetSourceKind;
  sha256: string;
  rule_based_only: boolean;
  schema_version: string;
  alignment_clock: string;
  is_degraded_clock: boolean;
  session_count: number;
  source_groups: Array<Array<number | null>>;
  alignment_diagnostics: Record<string, unknown>;
  summary: Record<string, unknown>;
  provenance: Record<string, unknown>;
  limitations: string[];
  series_total_rows: number;
  series_rows: NavigationSeriesRow[] | null;
}

export function listDatasets(signal?: AbortSignal): Promise<DatasetListResponse> {
  return apiRequest<DatasetListResponse>("/api/v1/datasets", { signal });
}

export function getDatasetDetail(
  datasetId: string,
  signal?: AbortSignal,
): Promise<DatasetDetailResponse> {
  return apiRequest<DatasetDetailResponse>(
    `/api/v1/datasets/${encodeURIComponent(datasetId)}`,
    { signal },
  );
}

export function uploadDataset(
  file: File,
  signal?: AbortSignal,
): Promise<DatasetUploadResponse> {
  const form = new FormData();
  form.append("file", file);
  return apiRequest<DatasetUploadResponse>("/api/v1/datasets/upload", {
    method: "POST",
    body: form,
    timeoutMs: 120_000,
    signal,
  });
}

export function deleteDataset(
  datasetId: string,
  signal?: AbortSignal,
): Promise<DatasetDeleteResponse> {
  return apiRequest<DatasetDeleteResponse>(
    `/api/v1/datasets/${encodeURIComponent(datasetId)}`,
    { method: "DELETE", signal },
  );
}

export function runDatasetQuality(
  datasetId: string,
  signal?: AbortSignal,
): Promise<QualityAnalysisResponse> {
  return apiRequest<QualityAnalysisResponse>(
    `/api/v1/datasets/${encodeURIComponent(datasetId)}/quality`,
    { method: "POST", timeoutMs: 60_000, signal },
  );
}
