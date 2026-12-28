import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as datasetsApi from "../api/datasets";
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

const DATASETS: datasetsApi.DatasetListResponse = {
  datasets: [
    {
      dataset_id: "stage_b_gps_wrong",
      source_kind: "workspace_readonly",
      deletable: false,
      filename: "sitl_gps_wrong.csv",
      sha256: "d2aa374d8290",
      byte_size: 80000,
      schema_version: "integrity_v2.1",
      num_records: 12216,
      num_columns: 86,
      created_at_utc: null,
      workspace_info: { split: "development" },
    },
    {
      dataset_id: "run01_normal_flight",
      source_kind: "workspace_readonly",
      deletable: false,
      filename: "baseline_normal_run01.csv",
      sha256: "9f0800f9a0bc",
      byte_size: 34000000,
      schema_version: "integrity_v2.1",
      num_records: 124576,
      num_columns: 86,
      created_at_utc: null,
      workspace_info: { split: "calibration" },
    },
  ],
  total_count: 2,
  upload_count: 0,
  workspace_count: 2,
};

function renderReportsRoute() {
  return render(
    <MemoryRouter initialEntries={["/reports"]}>
      <NavguardProvider>
        <AppRoutes />
      </NavguardProvider>
    </MemoryRouter>,
  );
}

describe("ReportsPage M3.8 Diagnostic Report Viewer", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(healthApi, "fetchHealth").mockResolvedValue(HEALTH_OK);
    vi.spyOn(datasetsApi, "listDatasets").mockResolvedValue(DATASETS);
    vi.spyOn(datasetsApi, "getDatasetDetail").mockResolvedValue({
      dataset_id: "stage_b_gps_wrong",
      source_kind: "workspace_readonly",
      deletable: false,
      filename: "sitl_gps_wrong.csv",
      sha256: "d2aa374d8290",
      byte_size: 80000,
      schema_version: "integrity_v2.1",
      schema_description: "Integrity M2.1",
      column_validation_status: "VALID",
      num_records: 12216,
      num_columns: 86,
      invalid_numeric_count: 0,
      invalid_boolean_count: 0,
      missing_value_count: 0,
      columns: [],
      timestamp_domains: {},
      created_at_utc: null,
      validation_warnings: [],
      workspace_info: null,
    });
  });

  it("generates reports per dataset, renders multiple diagnostic cards, collapses/expands details, honors missing sensor semantics, and supports JSON export", async () => {
    vi.spyOn(jobsApi, "submitAnalysisJob").mockImplementation(async (req) => ({
      job_id: `rep-${req.dataset_id}`,
      dataset_id: req.dataset_id,
      analysis_type: "diagnostics",
      status: "queued",
      created_at_utc: "2026-12-08T18:10:00Z",
      persistent: false,
      status_url: `/api/v1/jobs/rep-${req.dataset_id}`,
      result_url: `/api/v1/jobs/rep-${req.dataset_id}/result`,
    }));

    vi.spyOn(jobsApi, "getJobStatus").mockImplementation(async (jobId) => ({
      job_id: jobId,
      dataset_id: jobId.replace("rep-", ""),
      analysis_type: "diagnostics",
      status: "completed",
      created_at_utc: "2026-12-08T18:10:00Z",
      started_at_utc: "2026-12-08T18:10:01Z",
      completed_at_utc: "2026-12-08T18:10:03Z",
      progress: { current_stage: "building_diagnostic_report", completed_stages: 7, total_stages: 7 },
      error: null,
      result_available: true,
      persistent: false,
    }));

    vi.spyOn(jobsApi, "getJobResult").mockImplementation(async (jobId) => {
      const dsId = jobId.replace("rep-", "");
      if (dsId === "run01_normal_flight") {
        return {
          job_id: jobId,
          dataset_id: dsId,
          analysis_type: "diagnostics",
          status: "completed",
          created_at_utc: "2026-12-08T18:10:00Z",
          started_at_utc: "2026-12-08T18:10:01Z",
          completed_at_utc: "2026-12-08T18:10:03Z",
          result: {
            dataset_id: dsId,
            source_kind: "workspace_readonly",
            sha256: "9f0800f9a0bc",
            detector_version: "M3.8-v1",
            rule_based_only: true,
            report_type: "NAVGUARD_M3_8_DIAGNOSTIC_REPORT",
            overall_status: "nominal",
            highest_severity: "INFO",
            schema_version: "integrity_v2.1",
            alignment_clock: "received_mono_ns",
            is_degraded_clock: false,
            counts: {
              events: 0,
              correlated_diagnostics: 0,
              non_quality_diagnostics: 0,
              events_by_severity: {},
              diagnostics_by_correlation_type: {},
              diagnostics_by_evidence_strength: {},
            },
            diagnostics: [],
            events: [],
            telemetry_quality: null,
            multisensor_feature_summary: null,
            sensor_availability: {},
            missing_message_streams: ["ESTIMATOR_STATUS"],
            provenance: {},
            limitations: ["Zero findings do not prove absence of spoofing."],
          },
        };
      }

      const manyDiags = Array.from({ length: 4 }, (_, idx) => ({
        diagnostic_id: `DIAG-000${idx + 1}`,
        correlation_type: idx === 0 ? "correlated_estimator_and_physical_sensor" : "single_sensor_anomaly",
        severity: idx === 0 ? "HIGH" : "MEDIUM",
        evidence_strength: idx === 0 ? "STRONG" : "MODERATE",
        start_time: 1_000_000_000 + idx * 500_000_000,
        end_time: 1_400_000_000 + idx * 500_000_000,
        duration: 0.4,
        source_system: 1,
        source_component: 1,
        session_id: 0,
        event_ids: [`EVT-000${idx + 1}`],
        event_codes: [idx === 0 ? "NAV_GPS_FIX_INVALID" : "MS_BARO_DRIFT"],
        contributing_signals: idx === 0 ? ["gps", "estimator"] : ["barometer"],
        independent_physical_sensor_count: 1,
        includes_estimator_evidence: idx === 0,
        summary: `Diagnostic summary ${idx + 1}`,
        what_was_observed: [`Observed pattern ${idx + 1}`],
        why_classified: `Deterministic threshold rule triggered ${idx + 1}.`,
        alternative_explanations: [`Alternative cause ${idx + 1}`],
        missing_telemetry: idx === 0 ? ["gps_yaw_deg unavailable"] : [],
        cannot_conclude: [`Cannot prove RF spoofing (${idx + 1}).`],
        limitations: [`Single-modality or coupled EKF2 limit (${idx + 1}).`],
      }));

      const manyEvents = Array.from({ length: 4 }, (_, idx) => ({
        event_id: `EVT-000${idx + 1}`,
        event_code: idx === 0 ? "NAV_GPS_FIX_INVALID" : "MS_BARO_DRIFT",
        category: idx === 0 ? "invalid_gps_fix" : "barometer_anomaly",
        severity: idx === 0 ? "HIGH" : "MEDIUM",
        start_time: 1_000_000_000 + idx * 500_000_000,
        end_time: 1_400_000_000 + idx * 500_000_000,
        duration: 0.4,
        sample_count: 12,
        source_system: 1,
        source_component: 1,
        session_id: 0,
        evidence: { sample_peak: idx + 1.5 },
        contributing_signals: idx === 0 ? ["gps", "estimator"] : ["barometer"],
        explanation: `Raw event explanation ${idx + 1}`,
        limitations: [],
        related_event_ids: [],
      }));

      return {
        job_id: jobId,
        dataset_id: dsId,
        analysis_type: "diagnostics",
        status: "completed",
        created_at_utc: "2026-12-08T18:10:00Z",
        started_at_utc: "2026-12-08T18:10:01Z",
        completed_at_utc: "2026-12-08T18:10:03Z",
        result: {
          dataset_id: dsId,
          source_kind: "workspace_readonly",
          sha256: "d2aa374d8290",
          detector_version: "M3.8-v1",
          rule_based_only: true,
          report_type: "NAVGUARD_M3_8_DIAGNOSTIC_REPORT",
          overall_status: "anomaly_detected",
          highest_severity: "HIGH",
          schema_version: "integrity_v2.1",
          alignment_clock: "received_mono_ns",
          is_degraded_clock: false,
          counts: {
            events: 4,
            correlated_diagnostics: 4,
            non_quality_diagnostics: 4,
            events_by_severity: { HIGH: 1, MEDIUM: 3 },
            diagnostics_by_correlation_type: {
              correlated_estimator_and_physical_sensor: 1,
              single_sensor_anomaly: 3,
            },
            diagnostics_by_evidence_strength: { STRONG: 1, MODERATE: 3 },
          },
          diagnostics: manyDiags,
          events: manyEvents,
          telemetry_quality: null,
          multisensor_feature_summary: {
            imu_features: {
              imu_rows_aligned: 200,
              status_distributions: {
                accel_norm_status: { VALID: 200 },
                gyro_norm_status: { VALID: 200 },
                mag_norm_status: { VALID: 200 },
                baro_vs_gpos_alt_step_diff_status: { VALID: 200 },
              },
              numeric_stats: {
                att_age_ms: { count: 200, min: 4, median: 8.0, p95: 10, max: 14 },
              },
            },
            nav_features: {
              nav_rows_aligned: 100,
              est_matched_count: 100,
              status_distributions: {
                gps_quality_feature_status: { VALID: 100 },
                est_innovation_status: { VALID: 100 },
                sys_health_status: { VALID: 100 },
              },
              numeric_stats: {
                est_age_ms: { count: 100, min: 15, median: 400.0, p95: 800, max: 900 },
              },
            },
          },
          sensor_availability: {
            HIGHRES_IMU: {
              record_count: 200,
              fields: {
                accel_x_mps2: { availability_pct: 100.0 },
                gyro_x_rad_s: { availability_pct: 100.0 },
                mag_x_gauss: { availability_pct: 100.0 },
                pressure_alt_m: { availability_pct: 100.0 },
              },
            },
            ESTIMATOR_STATUS: { record_count: 100, fields: { est_flags: { availability_pct: 100.0 } } },
            SYS_STATUS: { record_count: 100, fields: { sys_sensors_health: { availability_pct: 100.0 } } },
          },
          missing_message_streams: [],
          provenance: { config: { baro_alt_step_diff_threshold_m: 3.0 } },
          limitations: ["EKF2 estimator state is coupled and NOT an independent sensor."],
        },
      };
    });

    const createUrlSpy = vi.fn(() => "blob:mock-report-url");
    const revokeUrlSpy = vi.fn();
    vi.stubGlobal("URL", {
      ...URL,
      createObjectURL: createUrlSpy,
      revokeObjectURL: revokeUrlSpy,
    });
    const printSpy = vi.spyOn(window, "print").mockImplementation(() => {});

    renderReportsRoute();
    expect(await screen.findByText("NO DATASET SELECTED FOR DIAGNOSTIC REPORT")).toBeInTheDocument();

    const select = screen.getByLabelText("Selected Dataset");
    await userEvent.selectOptions(select, "stage_b_gps_wrong");
    expect(screen.getByText(/NO DIAGNOSTIC REPORT CACHED FOR stage_b_gps_wrong/i)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /Generate Diagnostic Report/i }));

    await waitFor(() => {
      expect(screen.getByText("STRONG: 1")).toBeInTheDocument();
      expect(screen.getByText("4 event(s) / 4 diag(s)")).toBeInTheDocument();
      expect(screen.getByText("Diagnostic summary 1")).toBeInTheDocument();
      // 4th card starts collapsed by default on large reports; expanding shows its detail
      expect(screen.queryByText("Alternative cause 4")).not.toBeInTheDocument();
    });

    await userEvent.click(screen.getByRole("button", { name: "Expand All" }));
    expect(screen.getByText("Alternative cause 4")).toBeInTheDocument();

    // JSON export & print
    await userEvent.click(screen.getByRole("button", { name: /Download JSON/i }));
    expect(createUrlSpy).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole("button", { name: /Print Report/i }));
    await waitFor(() => expect(printSpy).toHaveBeenCalledTimes(1));

    // Switch to normal dataset with missing ESTIMATOR_STATUS -> shows zero diagnostics contextual state + UNAVAILABLE estimator
    await userEvent.selectOptions(select, "run01_normal_flight");
    await userEvent.click(screen.getByRole("button", { name: /Generate Diagnostic Report/i }));

    await waitFor(() => {
      expect(screen.getByText("NO CORRELATED DIAGNOSTICS — MISSING TELEMETRY STREAMS")).toBeInTheDocument();
      expect(screen.getByText(/Zero triggered diagnostics do NOT prove flight safety/i)).toBeInTheDocument();
    });
  });
});
