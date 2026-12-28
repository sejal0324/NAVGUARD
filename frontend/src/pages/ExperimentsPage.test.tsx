import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as datasetsApi from "../api/datasets";
import * as evaluationApi from "../api/evaluation";
import * as healthApi from "../api/health";
import * as jobsApi from "../api/jobs";
import { AppRoutes } from "../App";
import { NavguardProvider } from "../context/NavguardContext";

const HEALTH_OK: healthApi.HealthResponse = {
  status: "ok",
  service: "NAVGUARD API",
  version: "0.1.0",
  phase: "phase_3b_evaluation_api",
  supported_schemas: [],
  detector_versions: {},
  capabilities: {
    live_mavlink_enabled: false,
    csv_upload_enabled: true,
    csv_quality_enabled: true,
    csv_analysis_enabled: true,
    background_jobs_enabled: true,
    jobs_persistent: false,
    job_worker_count: 2,
    job_max_queue_size: 16,
    evaluation_api_enabled: true,
    database_enabled: false,
    auth_enabled: false,
    max_upload_bytes: 262144000,
    core_modules_available: [],
  },
};

const EVAL_REGISTRY: evaluationApi.EvaluationDatasetRegistryResponse = {
  datasets: [
    {
      dataset_id: "run02_heldout_flight",
      scenario_id: "Run02_heldout",
      dataset_filename: "baseline_normal_run02_flight_20261207_final_retry.csv",
      metadata_filename: "baseline_normal_run02_flight_20261207_final_retry.meta.json",
      dataset_profile: "integrity_v2.1",
      split: "held_out",
      evaluation_group: "heldout_normal",
      dataset_role: "heldout_normal",
      label_kind: "normal_flight",
      flight_status: "airborne_flight",
      available_on_disk: true,
      eligible_for_evaluation: true,
      exclusion_reason: null,
      has_ground_truth: false,
      has_injection_metadata: true,
      ground_truth_event_count: 0,
      expected_sha256: "abc",
      actual_sha256: "abc",
      sha256_verified: true,
      notes: [],
    },
    {
      dataset_id: "stage_a_A",
      scenario_id: "StageA_A",
      dataset_filename: "m3_7_A_gps_constant_offset.csv",
      metadata_filename: "m3_7_A_gps_constant_offset.manifest.json",
      dataset_profile: "integrity_v2.1",
      split: "development",
      evaluation_group: "development_fault_benchmark",
      dataset_role: "development_fault",
      label_kind: "injected_fault",
      flight_status: "airborne_flight",
      available_on_disk: true,
      eligible_for_evaluation: true,
      exclusion_reason: null,
      has_ground_truth: true,
      has_injection_metadata: true,
      ground_truth_event_count: 1,
      expected_sha256: "def",
      actual_sha256: "def",
      sha256_verified: true,
      notes: [],
    },
    {
      dataset_id: "stage_b_gps_loss",
      scenario_id: "StageB_gps_loss",
      dataset_filename: "sitl_gps_loss.csv",
      metadata_filename: "sitl_gps_loss.meta.json",
      dataset_profile: "integrity_v2.1",
      split: "development",
      evaluation_group: "development_fault_benchmark",
      dataset_role: "development_fault",
      label_kind: "injected_fault",
      flight_status: "disarmed_ground",
      available_on_disk: true,
      eligible_for_evaluation: true,
      exclusion_reason: null,
      has_ground_truth: true,
      has_injection_metadata: true,
      ground_truth_event_count: 1,
      expected_sha256: "ghi",
      actual_sha256: "ghi",
      sha256_verified: true,
      notes: [],
    },
    {
      dataset_id: "m3_9_2_A1_run02_baro_bias",
      scenario_id: "m3_9_2_A1",
      dataset_filename: "m3_9_2_A1_run02_baro_bias.csv",
      metadata_filename: "m3_9_2_A1_run02_baro_bias.manifest.json",
      dataset_profile: "integrity_v2.1",
      split: "held_out",
      evaluation_group: "heldout_unseen_fault",
      dataset_role: "heldout_unseen_fault",
      label_kind: "injected_fault",
      flight_status: "airborne_flight",
      available_on_disk: true,
      eligible_for_evaluation: true,
      exclusion_reason: null,
      has_ground_truth: true,
      has_injection_metadata: true,
      ground_truth_event_count: 1,
      expected_sha256: "jkl",
      actual_sha256: "jkl",
      sha256_verified: true,
      notes: [],
    },
    {
      dataset_id: "archival_telemetry_v1",
      scenario_id: "Archival_v1",
      dataset_filename: "telemetry.csv",
      metadata_filename: null,
      dataset_profile: "legacy_v1",
      split: "development",
      evaluation_group: "excluded",
      dataset_role: "archival_rejected",
      label_kind: "archival",
      flight_status: "stationary_ground",
      available_on_disk: true,
      eligible_for_evaluation: false,
      exclusion_reason: "Legacy v1 static ground capture.",
      has_ground_truth: false,
      has_injection_metadata: false,
      ground_truth_event_count: 0,
      expected_sha256: null,
      actual_sha256: null,
      sha256_verified: null,
      notes: [],
    },
  ],
  total_count: 5,
  eligible_count: 4,
  excluded_count: 1,
  supported_detectors: ["both"],
  independent_validation_status: {
    m3_9_fully_validated: false,
    m3_9_offline_heldout_validated: true,
  },
};

describe("ExperimentsPage & M3.4.1 vs M3.8 detector comparison", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(healthApi, "fetchHealth").mockResolvedValue(HEALTH_OK);
    vi.spyOn(datasetsApi, "listDatasets").mockResolvedValue({
      datasets: [],
      total_count: 0,
      upload_count: 0,
      workspace_count: 0,
    });
    vi.spyOn(evaluationApi, "listEvaluationDatasets").mockResolvedValue(EVAL_REGISTRY);
  });

  it("renders experiment evidence distinctions, validation gaps, and M3.4.1 vs M3.8 comparison report", async () => {
    vi.spyOn(evaluationApi, "submitEvaluationRun").mockResolvedValue({
      job_id: "eval-job-1",
      dataset_id: null,
      analysis_type: "evaluation",
      status: "queued",
      created_at_utc: "2026-12-08T14:20:00Z",
      persistent: false,
      status_url: "/api/v1/jobs/eval-job-1",
      result_url: "/api/v1/jobs/eval-job-1/result",
    });

    vi.spyOn(jobsApi, "getJobStatus").mockResolvedValue({
      job_id: "eval-job-1",
      dataset_id: null,
      analysis_type: "evaluation",
      status: "completed",
      created_at_utc: "2026-12-08T14:20:00Z",
      started_at_utc: "2026-12-08T14:20:01Z",
      completed_at_utc: "2026-12-08T14:20:03Z",
      progress: { current_stage: "completed", completed_stages: 3, total_stages: 3 },
      error: null,
      result_available: true,
      persistent: false,
    });

    vi.spyOn(jobsApi, "getJobResult").mockResolvedValue({
      job_id: "eval-job-1",
      dataset_id: null,
      analysis_type: "evaluation",
      status: "completed",
      created_at_utc: "2026-12-08T14:20:00Z",
      started_at_utc: "2026-12-08T14:20:01Z",
      completed_at_utc: "2026-12-08T14:20:03Z",
      result: {
        report_type: "NAVGUARD_M3_9_EVALUATION_REPORT",
        detector_selection: "both",
        selected_dataset_ids: ["stage_b_gps_loss", "run02_heldout_flight"],
        registry: EVAL_REGISTRY.datasets,
        m3_4_1_metrics: {
          detector_name: "M3.4.1",
          detector_version: "M3.4.1-v1",
          datasets_evaluated: 2,
          normal_flights_evaluated: 1,
          fault_scenarios_evaluated: 1,
          total_gt_events: 1,
          tp: 0,
          fp: 0,
          fn: 1,
          duplicate_suppressed_count: 0,
          precision: null,
          recall: 0.0,
          f1: null,
          precision_ci_95: null,
          recall_ci_95: [0.0, 0.793],
          scenario_detection_rate: 0.0,
          detection_rate_by_category: {},
          latency_stats_s: { min: null, median: null, p95: null, max: null },
          false_positive_metrics: {
            fp_per_normal_flight: 0.0,
            fp_per_normal_flight_hour: 0.0,
          },
          diagnostic_metrics: { explainability_completeness_pct: null },
        },
        m3_8_metrics: {
          detector_name: "M3.8",
          detector_version: "M3.8-v1",
          datasets_evaluated: 2,
          normal_flights_evaluated: 1,
          fault_scenarios_evaluated: 1,
          total_gt_events: 1,
          tp: 1,
          fp: 0,
          fn: 0,
          duplicate_suppressed_count: 0,
          precision: 1.0,
          recall: 1.0,
          f1: 1.0,
          precision_ci_95: [0.207, 1.0],
          recall_ci_95: [0.207, 1.0],
          scenario_detection_rate: 1.0,
          detection_rate_by_category: {},
          latency_stats_s: { min: 0.12, median: 0.12, p95: null, max: 0.12 },
          false_positive_metrics: {
            fp_per_normal_flight: 0.0,
            fp_per_normal_flight_hour: 0.0,
          },
          diagnostic_metrics: { explainability_completeness_pct: 100.0 },
        },
        comparison: {
          evaluation_population_identical: true,
          datasets_evaluated: 2,
          fault_scenarios_evaluated: 1,
          m3_4_1_missed_scenarios: ["StageB_gps_loss"],
          m3_8_missed_scenarios: [],
          where_m38_adds_value: "Detects disarmed SITL GPS loss.",
        },
        per_dataset_results: [
          {
            dataset_id: "stage_b_gps_loss",
            scenario_id: "StageB_gps_loss",
            split: "development",
            evaluation_group: "development_fault_benchmark",
            label_kind: "injected_fault",
            flight_status: "disarmed_ground",
            row_count: 500,
            duration_hours: 0.01,
            gt_events: [],
            m3_8_status: "anomaly_detected",
            m3_8_highest_severity: "HIGH",
            m3_8_records: [{}],
            m3_8_matches: [{ outcome: "TP" }],
            m3_4_1_records: [],
            m3_4_1_matches: [{ outcome: "FN" }],
          },
        ],
        robustness_results: { skipped: true },
        independent_validation_status: {
          m3_9_fully_validated: false,
          m3_9_offline_heldout_validated: true,
        },
        statistical_limitations: [
          "Small sample size: Wilson 95% CIs remain wide.",
        ],
        provenance: {},
      },
    });

    render(
      <MemoryRouter initialEntries={["/experiments"]}>
        <NavguardProvider>
          <AppRoutes />
        </NavguardProvider>
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByText("A. NORMAL FLIGHT OBSERVATION")).toBeInTheDocument();
      expect(screen.getByText("B. OFFLINE INJECTED FAULT")).toBeInTheDocument();
      expect(screen.getByText("C. DISARMED SITL EXPERIMENT")).toBeInTheDocument();
      expect(screen.getByText("D. HELD-OUT OFFLINE VALIDATION")).toBeInTheDocument();
      expect(screen.getByText("EXCLUDED / ARCHIVAL")).toBeInTheDocument();
    });

    expect(
      screen.getAllByText(/CLOSED-LOOP ARMED SITL FAULT FLIGHTS NOT YET AVAILABLE/i)
        .length,
    ).toBeGreaterThan(0);
    expect(screen.getByText("M3.9 FULLY VALIDATED: NO")).toBeInTheDocument();
    expect(screen.getByText(/Legacy v1 static ground capture/i)).toBeInTheDocument();

    // Execute comparison job
    await userEvent.click(screen.getByRole("button", { name: /Run Comparison Job/i }));

    await waitFor(() => {
      expect(
        screen.getByText("M3.4.1 vs M3.8 Head-to-Head Detector Comparison"),
      ).toBeInTheDocument();
      expect(screen.getByText("1.000")).toBeInTheDocument(); // M3.8 F1
      expect(screen.getAllByText("100.0%").length).toBeGreaterThanOrEqual(2); // Detection rate & explainability %
      expect(screen.getByText(/Missed by M3\.4\.1 \(1\): StageB_gps_loss/i)).toBeInTheDocument();
    });
    // M3.4.1 undefined F1 / precision remains N/A cleanly
    expect(screen.getAllByText("N/A").length).toBeGreaterThan(0);
  });
});
