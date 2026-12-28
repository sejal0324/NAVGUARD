import { apiRequest } from "./client";
import { JobSubmitResponse } from "./jobs";

export interface EvaluationDatasetItem {
  dataset_id: string;
  scenario_id: string;
  dataset_filename: string;
  metadata_filename: string | null;
  dataset_profile: string;
  split: "calibration" | "development" | "held_out";
  evaluation_group: string;
  dataset_role: string;
  label_kind: string;
  flight_status: string;
  available_on_disk: boolean;
  eligible_for_evaluation: boolean;
  exclusion_reason: string | null;
  has_ground_truth: boolean;
  has_injection_metadata: boolean;
  ground_truth_event_count: number;
  expected_sha256: string | null;
  actual_sha256: string | null;
  sha256_verified: boolean | null;
  notes: string[];
}

export interface EvaluationDatasetRegistryResponse {
  datasets: EvaluationDatasetItem[];
  total_count: number;
  eligible_count: number;
  excluded_count: number;
  supported_detectors: string[];
  independent_validation_status: Record<string, unknown>;
}

export interface EvaluationConfigPayload {
  onset_tolerance_ns?: number;
  end_tolerance_ns?: number;
  min_overlap_ns?: number;
  require_category_match?: boolean;
  require_source_session_match?: boolean;
  verify_dataset_sha256?: boolean;
  confidence_level?: number;
  min_p95_samples?: number;
  detector_version?: string;
}

export interface EvaluationRunRequest {
  dataset_ids?: string[] | null;
  detector?: string;
  include_calibration_dev?: boolean;
  run_robustness?: boolean;
  eval_config?: EvaluationConfigPayload;
}

export interface DetectorLatencyStats {
  count?: number;
  min: number | null;
  median: number | null;
  mean?: number | null;
  p95: number | null;
  max: number | null;
  p95_note?: string | null;
  negative_latency_count?: number;
}

export interface DetectorFalsePositiveMetrics {
  fp_per_normal_flight: number | null;
  fp_per_normal_flight_hour: number | null;
  normal_flights_evaluated?: number;
  normal_flight_fp_count?: number;
  fp_on_normal_flights?: number | null;
  total_normal_flight_hours?: number | null;
  normal_flight_false_alarm_rate?: number | null;
  total_fp_across_all_datasets?: number;
}

export interface DetectorDiagnosticMetrics {
  explainability_completeness_pct: number | null;
  total_records_emitted?: number;
  duplicate_event_suppression_count?: number;
  severity_distribution?: Record<string, number>;
  evidence_strength_distribution?: Record<string, number>;
  correlation_type_distribution?: Record<string, number>;
  non_quality_diagnostics_count?: number;
  explainable_diagnostics_count?: number;
}

export interface RobustnessCheckResult {
  check_id: string;
  overall_status: string;
  event_codes?: string[];
  physical_faults_claimed?: number;
  session_ids_detected?: number[];
  diagnostic_sessions?: number[];
  passed: boolean;
}

export interface RobustnessSuiteResults {
  skipped?: boolean;
  total_checks?: number;
  passed_checks?: number;
  all_passed?: boolean;
  checks?: RobustnessCheckResult[];
}

export interface EvaluationDetectorMetrics {
  detector_name: string;
  detector_version: string;
  datasets_evaluated: number;
  normal_flights_evaluated: number;
  fault_scenarios_evaluated: number;
  total_gt_events: number;
  tp: number;
  fp: number;
  fn: number;
  duplicate_suppressed_count: number;
  precision: number | null;
  recall: number | null;
  f1: number | null;
  precision_ci_95: [number, number] | null;
  recall_ci_95: [number, number] | null;
  scenario_detection_rate: number | null;
  detection_rate_by_category: Record<string, Record<string, unknown>>;
  latency_stats_s: DetectorLatencyStats;
  false_positive_metrics: DetectorFalsePositiveMetrics;
  diagnostic_metrics: DetectorDiagnosticMetrics;
}

export interface PerDatasetEvaluationResult {
  dataset_id: string;
  scenario_id: string;
  split: string;
  evaluation_group: string;
  dataset_role?: string;
  label_kind: string;
  flight_status: string;
  row_count: number;
  duration_hours: number;
  gt_events: Array<Record<string, unknown>>;
  m3_8_status: string;
  m3_8_highest_severity: string;
  m3_8_records: Array<Record<string, unknown>>;
  m3_8_matches: Array<Record<string, unknown>>;
  m3_4_1_records: Array<Record<string, unknown>>;
  m3_4_1_matches: Array<Record<string, unknown>>;
}

export interface EvaluationReportPayload {
  report_type: string;
  detector_selection: string;
  selected_dataset_ids: string[] | null;
  registry: EvaluationDatasetItem[];
  m3_8_metrics: EvaluationDetectorMetrics;
  m3_4_1_metrics: EvaluationDetectorMetrics;
  comparison: {
    evaluation_population_identical?: boolean;
    datasets_evaluated?: number;
    fault_scenarios_evaluated?: number;
    m3_4_1_detected_episodes?: number;
    m3_8_detected_episodes?: number;
    m3_4_1_missed_scenarios?: string[];
    m3_8_missed_scenarios?: string[];
    m3_4_1_tp?: number;
    m3_4_1_fp?: number;
    m3_4_1_fn?: number;
    m3_4_1_precision?: number | null;
    m3_4_1_recall?: number | null;
    m3_4_1_f1?: number | null;
    m3_8_tp?: number;
    m3_8_fp?: number;
    m3_8_fn?: number;
    m3_8_precision?: number | null;
    m3_8_recall?: number | null;
    m3_8_f1?: number | null;
    category_breakdown?: Record<
      string,
      {
        m3_8: EvaluationDetectorMetrics;
        m3_4_1: EvaluationDetectorMetrics;
      }
    >;
    where_m38_adds_value?: string;
    where_m38_does_not_improve?: string;
  };
  per_dataset_results: PerDatasetEvaluationResult[];
  robustness_results: RobustnessSuiteResults;
  independent_validation_status: {
    m3_9_fully_validated?: boolean;
    m3_9_offline_heldout_validated?: boolean;
    held_out_normal_flights_available?: number;
    held_out_fault_scenarios_available?: number;
    held_out_unseen_fault_scenarios_available?: number;
    held_out_known_replication_scenarios_available?: number;
    held_out_closed_loop_fault_flights_available?: number;
    calibration_normal_flights?: number;
    development_fault_scenarios?: number;
    blocking_gaps?: string[];
  };
  statistical_limitations: string[];
  provenance: Record<string, unknown>;
}

export function listEvaluationDatasets(
  eligibleOnly = false,
  signal?: AbortSignal,
): Promise<EvaluationDatasetRegistryResponse> {
  const qs = eligibleOnly ? "?eligible_only=true" : "";
  return apiRequest<EvaluationDatasetRegistryResponse>(
    `/api/v1/evaluation/datasets${qs}`,
    { timeoutMs: 60_000, signal },
  );
}

export function submitEvaluationRun(
  payload: EvaluationRunRequest = {},
  signal?: AbortSignal,
): Promise<JobSubmitResponse> {
  return apiRequest<JobSubmitResponse>("/api/v1/evaluation/run", {
    method: "POST",
    body: payload,
    timeoutMs: 60_000,
    signal,
  });
}
