import { apiRequest } from "./client";
import { DatasetSourceKind, NavigationSeriesRow } from "./datasets";

export type UnifiedSeverity = "INFO" | "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";
export type EvidenceStrength = "LIMITED" | "MODERATE" | "STRONG";
export type M341Severity = "info" | "warning" | "high";

export interface NumericSummaryStats {
  count?: number;
  min?: number | null;
  median?: number | null;
  mean?: number | null;
  p95?: number | null;
  max?: number | null;
}

export interface NavigationDetailedSeriesRow extends NavigationSeriesRow {
  alignment_session_id?: number | null;
  src_system?: number | null;
  src_component?: number | null;
  gpos_matched?: boolean | null;
  gpos_age_ms?: number | null;
  sys_status_matched?: boolean | null;
  sys_status_age_ms?: number | null;
  estimator_status_matched?: boolean | null;
  estimator_status_age_ms?: number | null;
  gps_latitude_deg?: number | null;
  gps_longitude_deg?: number | null;
  gpos_latitude_deg?: number | null;
  gpos_longitude_deg?: number | null;
  gps_coordinates_available?: boolean | null;
  gpos_coordinates_available?: boolean | null;
  coordinates_valid?: boolean | null;
  coordinate_exclusion_reason?: string | null;
  gps_fix_type?: number | null;
  gps_position_valid?: boolean | null;
  gps_fix_usable?: boolean | null;
  gps_fix_valid?: boolean | null;
  gps_health_known?: boolean | null;
  gps_health_status?: string | null;
  gps_health_detail?: string | null;
  gps_fusion_known?: boolean | null;
  gps_fusion_status?: string | null;
  gps_fusion_detail?: string | null;
  gps_hdop?: number | null;
  gps_h_acc_m?: number | null;
  altitude_residual_m?: number | null;
  residual_dt_s?: number | null;
  residual_rate_mps?: number | null;
  residual_rate_status?: string | null;
  gps_quality_status?: string | null;
  gps_quality_qualified?: boolean | null;
}

export interface NavigationAnalysisResponse {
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
  series_rows: NavigationDetailedSeriesRow[] | null;
}

export interface M341AnomalyEventModel {
  rule_id: string;
  severity: M341Severity;
  category: string;
  event_class: "navigation_consistency" | "data_quality";
  src_system: number | null;
  src_component: number | null;
  alignment_session_id: number | null;
  alignment_clock: string;
  start_clock_ns: number | null;
  end_clock_ns: number | null;
  first_ref_row_index: number | null;
  last_ref_row_index: number | null;
  sample_count: number;
  comparison_qualified: boolean;
  gps_quality_qualified: boolean;
  evidence: Record<string, unknown>;
  thresholds: Record<string, unknown>;
  explanation: string;
}

export interface AnomalyAnalysisResponse {
  dataset_id: string;
  source_kind: DatasetSourceKind;
  sha256: string;
  detector_version: string;
  rule_based_only: boolean;
  schema_version: string;
  alignment_clock: string;
  is_degraded_clock: boolean;
  events: M341AnomalyEventModel[];
  summary: Record<string, unknown>;
  navigation_feature_summary: Record<string, unknown>;
  provenance: Record<string, unknown>;
  limitations: string[];
}

export interface UnifiedAnomalyEventModel {
  event_id: string;
  event_code: string;
  category: string;
  severity: UnifiedSeverity;
  start_time: number | null;
  end_time: number | null;
  duration: number | null;
  sample_count: number;
  source_system: number | null;
  source_component: number | null;
  session_id: number | null;
  evidence: Record<string, unknown>;
  contributing_signals: string[];
  explanation: string;
  limitations: string[];
  related_event_ids: string[];
}

export interface CorrelatedDiagnosticModel {
  diagnostic_id: string;
  correlation_type:
    | "single_sensor_anomaly"
    | "multi_sensor_corroborated_anomaly"
    | "correlated_estimator_and_physical_sensor"
    | "navigation_inconsistency"
    | "telemetry_quality_issue"
    | "insufficient_evidence";
  severity: UnifiedSeverity;
  evidence_strength: EvidenceStrength;
  start_time: number | null;
  end_time: number | null;
  duration: number | null;
  source_system: number | null;
  source_component: number | null;
  session_id: number | null;
  event_ids: string[];
  event_codes: string[];
  contributing_signals: string[];
  independent_physical_sensor_count: number;
  includes_estimator_evidence: boolean;
  summary: string;
  what_was_observed: string[];
  why_classified: string;
  alternative_explanations: string[];
  missing_telemetry: string[];
  cannot_conclude: string[];
  limitations: string[];
}

export interface MultiSensorAnalysisResponse {
  dataset_id: string;
  source_kind: DatasetSourceKind;
  sha256: string;
  detector_version: string;
  rule_based_only: boolean;
  schema_version: string;
  alignment_clock: string;
  is_degraded_clock: boolean;
  events: UnifiedAnomalyEventModel[];
  correlated_diagnostics: CorrelatedDiagnosticModel[];
  summary: Record<string, unknown>;
  multisensor_feature_summary: Record<string, unknown>;
  sensor_availability: Record<string, unknown>;
  missing_message_streams: string[];
  provenance: Record<string, unknown>;
  limitations: string[];
}

export interface DiagnosticReportCounts {
  events: number;
  correlated_diagnostics: number;
  non_quality_diagnostics: number;
  events_by_severity: Record<string, number>;
  diagnostics_by_correlation_type: Record<string, number>;
  diagnostics_by_evidence_strength: Record<string, number>;
}

export interface DiagnosticReportResponse {
  dataset_id: string;
  source_kind: DatasetSourceKind;
  sha256: string;
  detector_version: string;
  rule_based_only: boolean;
  report_type: "NAVGUARD_M3_8_DIAGNOSTIC_REPORT";
  overall_status: string;
  highest_severity: UnifiedSeverity;
  schema_version: string;
  alignment_clock: string;
  is_degraded_clock: boolean;
  counts: DiagnosticReportCounts;
  diagnostics: CorrelatedDiagnosticModel[];
  events: UnifiedAnomalyEventModel[];
  telemetry_quality: Record<string, unknown> | null;
  multisensor_feature_summary?: Record<string, unknown> | null;
  sensor_availability: Record<string, unknown>;
  missing_message_streams: string[];
  provenance: Record<string, unknown>;
  limitations: string[];
}

export function fetchNavigationAnalysis(
  datasetId: string,
  options: {
    includeSeriesPreview?: boolean;
    seriesOffset?: number;
    seriesLimit?: number;
  } = {},
  signal?: AbortSignal,
): Promise<NavigationAnalysisResponse> {
  return apiRequest<NavigationAnalysisResponse>(
    `/api/v1/datasets/${encodeURIComponent(datasetId)}/navigation`,
    {
      method: "POST",
      body: {
        include_series_preview: options.includeSeriesPreview ?? true,
        series_offset: options.seriesOffset ?? 0,
        series_limit: options.seriesLimit ?? 2000,
      },
      timeoutMs: 90_000,
      signal,
    },
  );
}
