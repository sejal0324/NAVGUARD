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
      dataset_id: "run01_normal_flight",
      scenario_id: "Run01_normal",
      dataset_filename: "baseline_normal_run01_flight_20261207.csv",
      metadata_filename: null,
      dataset_profile: "integrity_v2.1",
      split: "calibration",
      evaluation_group: "normal_baseline",
      dataset_role: "calibration_normal",
      label_kind: "normal_flight",
      flight_status: "airborne_flight",
      available_on_disk: true,
      eligible_for_evaluation: true,
      exclusion_reason: null,
      has_ground_truth: false,
      has_injection_metadata: false,
      ground_truth_event_count: 0,
      expected_sha256: "111",
      actual_sha256: "111",
      sha256_verified: true,
      notes: [],
    },
    {
      dataset_id: "run02_heldout_flight",
      scenario_id: "Run02_heldout",
      dataset_filename: "baseline_normal_run02_flight_20261207_final_retry.csv",
      metadata_filename: null,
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
      has_injection_metadata: false,
      ground_truth_event_count: 0,
      expected_sha256: "222",
      actual_sha256: "222",
      sha256_verified: true,
      notes: [],
    },
    {
      dataset_id: "stage_a_F",
      scenario_id: "StageA_F",
      dataset_filename: "m3_7_F_imu_accel_bias.csv",
      metadata_filename: "m3_7_F_imu_accel_bias.manifest.json",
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
      expected_sha256: "333",
      actual_sha256: "333",
      sha256_verified: true,
      notes: [],
    },
    {
      dataset_id: "stage_b_gps_loss",
      scenario_id: "StageB_gps_loss",
      dataset_filename: "sitl_gps_loss.csv",
      metadata_filename: null,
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
      expected_sha256: "444",
      actual_sha256: "444",
      sha256_verified: true,
      notes: [],
    },
    {
      dataset_id: "m3_9_2_A1_run02_baro_bias",
      scenario_id: "M3_9_2_A1",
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
      expected_sha256: "555",
      actual_sha256: "555",
      sha256_verified: true,
      notes: [],
    },
    {
      dataset_id: "stage_b_gps_stuck_handshake",
      scenario_id: "StageB_gps_stuck",
      dataset_filename: "sitl_gps_stuck_handshake.csv",
      metadata_filename: null,
      dataset_profile: "integrity_v2.1",
      split: "development",
      evaluation_group: "excluded",
      dataset_role: "excluded_control",
      label_kind: "stationary_control",
      flight_status: "disarmed_ground",
      available_on_disk: true,
      eligible_for_evaluation: false,
      exclusion_reason: "Negative control without sufficient kinematic displacement.",
      has_ground_truth: false,
      has_injection_metadata: false,
      ground_truth_event_count: 0,
      expected_sha256: "666",
      actual_sha256: "666",
      sha256_verified: true,
      notes: [],
    },
  ],
  total_count: 6,
  eligible_count: 5,
  excluded_count: 1,
  supported_detectors: ["both"],
  independent_validation_status: {
    m3_9_fully_validated: false,
    m3_9_offline_heldout_validated: true,
    held_out_closed_loop_fault_flights_available: 0,
  },
};

function renderEvaluationRoute() {
  return render(
    <MemoryRouter initialEntries={["/evaluation"]}>
      <NavguardProvider>
        <AppRoutes />
      </NavguardProvider>
    </MemoryRouter>,
  );
}

describe("EvaluationPage workstation", () => {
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

  it("enforces role grouping, blocks invalid/ineligible selections, handles job failure+retry, and renders metrics, CIs, null P95, robustness & validation status", async () => {
    const submitSpy = vi
      .spyOn(evaluationApi, "submitEvaluationRun")
      .mockResolvedValueOnce({
        job_id: "eval-fail-1",
        dataset_id: null,
        analysis_type: "evaluation",
        status: "queued",
        created_at_utc: "2026-12-08T18:00:00Z",
        persistent: false,
        status_url: "/api/v1/jobs/eval-fail-1",
        result_url: "/api/v1/jobs/eval-fail-1/result",
      })
      .mockResolvedValueOnce({
        job_id: "eval-ok-2",
        dataset_id: null,
        analysis_type: "evaluation",
        status: "queued",
        created_at_utc: "2026-12-08T18:01:00Z",
        persistent: false,
        status_url: "/api/v1/jobs/eval-ok-2",
        result_url: "/api/v1/jobs/eval-ok-2/result",
      });

    vi.spyOn(jobsApi, "getJobStatus").mockImplementation(async (jobId) => {
      if (jobId === "eval-fail-1") {
        return {
          job_id: jobId,
          dataset_id: null,
          analysis_type: "evaluation",
          status: "failed",
          created_at_utc: "2026-12-08T18:00:00Z",
          started_at_utc: "2026-12-08T18:00:01Z",
          completed_at_utc: "2026-12-08T18:00:02Z",
          progress: { current_stage: "evaluating_scenarios", completed_stages: 1, total_stages: 3 },
          error: { code: "EVAL_ERROR", message: "Simulated worker failure.", details: {} },
          result_available: false,
          persistent: false,
        };
      }
      return {
        job_id: jobId,
        dataset_id: null,
        analysis_type: "evaluation",
        status: "completed",
        created_at_utc: "2026-12-08T18:01:00Z",
        started_at_utc: "2026-12-08T18:01:01Z",
        completed_at_utc: "2026-12-08T18:01:05Z",
        progress: { current_stage: "serializing_report", completed_stages: 3, total_stages: 3 },
        error: null,
        result_available: true,
        persistent: false,
      };
    });

    vi.spyOn(jobsApi, "getJobResult").mockResolvedValue({
      job_id: "eval-ok-2",
      dataset_id: null,
      analysis_type: "evaluation",
      status: "completed",
      created_at_utc: "2026-12-08T18:01:00Z",
      started_at_utc: "2026-12-08T18:01:01Z",
      completed_at_utc: "2026-12-08T18:01:05Z",
      result: {
        report_type: "NAVGUARD_M3_9_EVALUATION_REPORT",
        detector_selection: "both",
        selected_dataset_ids: ["run02_heldout_flight", "m3_9_2_A1_run02_baro_bias"],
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
          recall_ci_95: [0.0, 0.7935],
          scenario_detection_rate: 0.0,
          detection_rate_by_category: {},
          latency_stats_s: {
            count: 0,
            min: null,
            median: null,
            mean: null,
            p95: null,
            max: null,
            p95_note: "Undefined/NA: N=0 < min_p95_samples=20",
          },
          false_positive_metrics: {
            fp_per_normal_flight: 0.0,
            fp_per_normal_flight_hour: 0.0,
            normal_flight_fp_count: 0,
            total_normal_flight_hours: 0.25,
          },
          diagnostic_metrics: {
            explainability_completeness_pct: null,
            total_records_emitted: 0,
          },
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
          precision_ci_95: [0.2065, 1.0],
          recall_ci_95: [0.2065, 1.0],
          scenario_detection_rate: 1.0,
          detection_rate_by_category: {},
          latency_stats_s: {
            count: 1,
            min: 0.12,
            median: 0.12,
            mean: 0.12,
            p95: null,
            max: 0.12,
            p95_note: "Undefined/NA: N=1 < min_p95_samples=20",
          },
          false_positive_metrics: {
            fp_per_normal_flight: 0.0,
            fp_per_normal_flight_hour: 0.0,
            normal_flight_fp_count: 0,
            total_normal_flight_hours: 0.25,
          },
          diagnostic_metrics: {
            explainability_completeness_pct: 100.0,
            total_records_emitted: 1,
          },
        },
        comparison: {
          evaluation_population_identical: true,
          datasets_evaluated: 2,
          fault_scenarios_evaluated: 1,
          m3_4_1_missed_scenarios: ["m3_9_2_A1_run02_baro_bias"],
          m3_8_missed_scenarios: [],
          where_m38_adds_value: "Detects barometer bias missed by GPS-only M3.4.1.",
          where_m38_does_not_improve: "Pure GPS offset yields similar latency.",
        },
        per_dataset_results: [
          {
            dataset_id: "run02_heldout_flight",
            scenario_id: "Run02_heldout",
            split: "held_out",
            evaluation_group: "heldout_normal",
            label_kind: "normal_flight",
            flight_status: "airborne_flight",
            row_count: 12000,
            duration_hours: 0.25,
            gt_events: [],
            m3_8_status: "nominal",
            m3_8_highest_severity: "INFO",
            m3_8_records: [],
            m3_8_matches: [],
            m3_4_1_records: [],
            m3_4_1_matches: [],
          },
          {
            dataset_id: "m3_9_2_A1_run02_baro_bias",
            scenario_id: "M3_9_2_A1",
            split: "held_out",
            evaluation_group: "heldout_unseen_fault",
            label_kind: "injected_fault",
            flight_status: "airborne_flight",
            row_count: 12000,
            duration_hours: 0.25,
            gt_events: [{ gt_id: "GT-1" }],
            m3_8_status: "anomaly_detected",
            m3_8_highest_severity: "MEDIUM",
            m3_8_records: [{ record_id: "R1" }],
            m3_8_matches: [{ outcome: "TP", latency_s: 0.12 }],
            m3_4_1_records: [],
            m3_4_1_matches: [{ outcome: "FN", latency_s: null }],
          },
        ],
        robustness_results: {
          total_checks: 2,
          passed_checks: 1,
          all_passed: false,
          checks: [
            {
              check_id: "missing_streams",
              overall_status: "insufficient_evidence",
              event_codes: ["MS_QUAL_MISSING_REQUIRED_STREAMS"],
              passed: true,
            },
            {
              check_id: "stale_telemetry_gap",
              overall_status: "anomaly_detected",
              event_codes: ["MS_BARO_STEP_JUMP"],
              passed: false,
            },
          ],
        },
        independent_validation_status: {
          m3_9_fully_validated: false,
          m3_9_offline_heldout_validated: true,
          held_out_normal_flights_available: 2,
          held_out_unseen_fault_scenarios_available: 6,
          held_out_known_replication_scenarios_available: 8,
          held_out_closed_loop_fault_flights_available: 0,
          blocking_gaps: [
            "Closed-loop airborne SITL fault flights (Tier 3) have not yet been collected.",
          ],
        },
        statistical_limitations: ["Wilson intervals reflect finite sample sizes."],
        provenance: {},
      },
    });

    renderEvaluationRoute();

    await waitFor(() => {
      expect(
        screen.getByText("M3.9 Comparative Detector Evaluation Workstation"),
      ).toBeInTheDocument();
    });

    // Verify excluded dataset cannot be selected
    const excludedBtn = await screen.findByRole("button", {
      name: "Select evaluation dataset stage_b_gps_stuck_handshake",
    });
    expect(excludedBtn).toBeDisabled();
    expect(
      screen.getByText("Negative control without sufficient kinematic displacement."),
    ).toBeInTheDocument();

    // Unchecking include_calibration_dev drops non-held_out items and locks stage_a_F
    const inclCheckbox = screen.getByLabelText(/Include calibration & development datasets/i);
    await userEvent.click(inclCheckbox);
    expect(
      screen.getByRole("button", { name: "Select evaluation dataset stage_a_F" }),
    ).toBeDisabled();

    // Select Held-Out Only preset and run evaluation (hits first failure)
    await userEvent.click(screen.getByRole("button", { name: /Held-Out Only/i }));
    await userEvent.click(screen.getByRole("button", { name: /Run M3\.9 Evaluation Job/i }));

    await waitFor(() => {
      expect(screen.getByText(/EVAL_ERROR: Simulated worker failure\./i)).toBeInTheDocument();
    });
    expect(submitSpy).toHaveBeenCalledTimes(1);

    // Retry succeeds and populates dashboard
    await userEvent.click(screen.getByRole("button", { name: /Retry Last Run/i }));
    await waitFor(() => {
      expect(screen.getByText(/NAVGUARD_M3_9_EVALUATION_REPORT/i)).toBeInTheDocument();
    });

    // Null CI -> UNAVAILABLE, null P95 -> N/A + p95_note, Robustness pass+fail, Validation flags
    expect(screen.getAllByText("UNAVAILABLE").length).toBeGreaterThan(0);
    expect(screen.getByText(/Undefined\/NA: N=1 < min_p95_samples=20/i)).toBeInTheDocument();
    expect(screen.getByText("1 / 2 PASSED")).toBeInTheDocument();
    expect(screen.getByText("Missing Message Streams Handling")).toBeInTheDocument();
    expect(screen.getByText("Stale Telemetry Update Detection")).toBeInTheDocument();
    expect(screen.getByText(/Missed by M3\.4\.1 \(1\): m3_9_2_A1_run02_baro_bias/i)).toBeInTheDocument();
    expect(screen.getByText(/NAVGUARD does not currently detect RF \/ IQ-level GPS spoofing/i)).toBeInTheDocument();
  });
});
