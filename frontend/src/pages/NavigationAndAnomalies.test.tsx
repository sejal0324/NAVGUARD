import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as datasetsApi from "../api/datasets";
import * as flightApi from "../api/flight";
import * as healthApi from "../api/health";
import * as jobsApi from "../api/jobs";
import { AppRoutes } from "../App";
import { NavguardProvider } from "../context/NavguardContext";

// Stub WebGL canvas while keeping FlightSceneCanvas UI & Suspense lazy routing real
vi.mock("@react-three/fiber", () => ({
  Canvas: () => <div data-testid="mock-r3f-canvas" />,
  useFrame: () => {},
  useThree: () => ({
    camera: { position: { set: vi.fn(), add: vi.fn() } },
  }),
}));

vi.mock("@react-three/drei", () => ({
  Grid: () => null,
  Html: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  OrbitControls: () => null,
}));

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

const DATASETS_LIST: datasetsApi.DatasetListResponse = {
  datasets: [
    {
      dataset_id: "stage_a_A",
      source_kind: "workspace_readonly",
      deletable: false,
      filename: "m3_7_A_gps_constant_offset.csv",
      sha256: "486eeb8195",
      byte_size: 102400,
      schema_version: "integrity_v2.1",
      num_records: 1200,
      num_columns: 86,
      created_at_utc: null,
      workspace_info: { split: "development" },
    },
    {
      dataset_id: "no_gps_ds",
      source_kind: "upload",
      deletable: true,
      filename: "no_gps.csv",
      sha256: "999aaa",
      byte_size: 1024,
      schema_version: "integrity_v2.1",
      num_records: 50,
      num_columns: 86,
      created_at_utc: "2026-12-08T10:00:00Z",
      workspace_info: null,
    },
  ],
  total_count: 2,
  upload_count: 1,
  workspace_count: 1,
};

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <NavguardProvider>
        <AppRoutes />
      </NavguardProvider>
    </MemoryRouter>,
  );
}

describe("Navigation Integrity, Anomaly Diagnostics & Anomaly-to-Replay integration", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(healthApi, "fetchHealth").mockResolvedValue(HEALTH_OK);
    vi.spyOn(datasetsApi, "listDatasets").mockResolvedValue(DATASETS_LIST);
    vi.spyOn(datasetsApi, "getDatasetDetail").mockResolvedValue({
      dataset_id: "stage_a_A",
      source_kind: "workspace_readonly",
      deletable: false,
      filename: "m3_7_A_gps_constant_offset.csv",
      sha256: "486eeb8195",
      byte_size: 102400,
      schema_version: "integrity_v2.1",
      schema_description: "Integrity M2.1",
      column_validation_status: "VALID",
      num_records: 1200,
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

  it("submits lazy /navigation job, renders residual metrics/charts, and handles missing GPS data honestly", async () => {
    const submitSpy = vi.spyOn(jobsApi, "submitAnalysisJob").mockImplementation(async (req) => ({
      job_id: `nav-${req.dataset_id}`,
      dataset_id: req.dataset_id,
      analysis_type: "navigation",
      status: "queued",
      created_at_utc: "2026-12-08T14:00:00Z",
      persistent: false,
      status_url: `/api/v1/jobs/nav-${req.dataset_id}`,
      result_url: `/api/v1/jobs/nav-${req.dataset_id}/result`,
    }));

    vi.spyOn(jobsApi, "getJobStatus").mockImplementation(async (jobId) => ({
      job_id: jobId,
      dataset_id: jobId.replace("nav-", ""),
      analysis_type: "navigation",
      status: "completed",
      created_at_utc: "2026-12-08T14:00:00Z",
      started_at_utc: "2026-12-08T14:00:01Z",
      completed_at_utc: "2026-12-08T14:00:02Z",
      progress: { current_stage: "completed", completed_stages: 2, total_stages: 2 },
      error: null,
      result_available: true,
      persistent: false,
    }));

    vi.spyOn(jobsApi, "getJobResult").mockImplementation(async (jobId) => {
      const dsId = jobId.replace("nav-", "");
      const hasGps = dsId === "stage_a_A";
      return {
        job_id: jobId,
        dataset_id: dsId,
        analysis_type: "navigation",
        status: "completed",
        created_at_utc: "2026-12-08T14:00:00Z",
        started_at_utc: "2026-12-08T14:00:01Z",
        completed_at_utc: "2026-12-08T14:00:02Z",
        result: hasGps
          ? {
              dataset_id: "stage_a_A",
              source_kind: "workspace_readonly",
              sha256: "486eeb8195",
              rule_based_only: true,
              schema_version: "integrity_v2.1",
              alignment_clock: "received_mono_ns",
              is_degraded_clock: false,
              session_count: 1,
              source_groups: [[1, 1]],
              alignment_diagnostics: {
                excluded_missing_timestamp_rows: 0,
                duplicate_host_timestamp_count: 0,
                per_target: {
                  GLOBAL_POSITION_INT: { matched_count: 20, stale_excluded_count: 1 },
                },
              },
              summary: {
                gps_rows_total_in_dataset: 20,
                aligned_gps_rows: 20,
                gps_fix_usable_rows: 19,
                invalid_gps_fix_rows_in_aligned: 1,
                insufficient_gps_fix_rows_in_aligned: 0,
                unmatched_gpos_rows: 0,
                excluded_invalid_coordinate_pairs: 0,
                valid_horizontal_residual_count: 19,
                horizontal_residual_m_stats: {
                  min: 0.12,
                  median: 0.45,
                  p95: 25.1,
                  max: 25.22,
                },
                host_residual_rate_mps_stats: { max: 697.22 },
                consistency_indicator_counts: { consistent: 15, divergent: 4 },
                gps_health_status_counts: { healthy: 20 },
                gps_fusion_status_counts: { active: 20 },
              },
              provenance: { config: { residual_consistency_threshold_m: 15.0 } },
              limitations: [],
              series_total_rows: 2,
              series_rows: [
                {
                  alignment_session_id: 0,
                  alignment_clock_ns: 1_000_000_000,
                  ref_row_index: 0,
                  horizontal_residual_m: 0.45,
                  host_residual_rate_mps: 0.1,
                  gps_hdop: 0.9,
                  gps_h_acc_m: 0.8,
                  gps_fix_type: 3,
                  satellites_visible: 12,
                  consistency_indicator: "consistent",
                  gps_quality_status: "adequate",
                },
                {
                  alignment_session_id: 0,
                  alignment_clock_ns: 2_000_000_000,
                  ref_row_index: 1,
                  horizontal_residual_m: 25.22,
                  host_residual_rate_mps: 24.77,
                  gps_hdop: 1.0,
                  gps_h_acc_m: 0.9,
                  gps_fix_type: 3,
                  satellites_visible: 12,
                  consistency_indicator: "divergent",
                  gps_quality_status: "adequate",
                },
              ],
            }
          : {
              dataset_id: "no_gps_ds",
              source_kind: "upload",
              sha256: "999aaa",
              rule_based_only: true,
              schema_version: "integrity_v2.1",
              alignment_clock: "received_mono_ns",
              is_degraded_clock: false,
              session_count: 1,
              source_groups: [],
              alignment_diagnostics: { per_target: {} },
              summary: {
                gps_rows_total_in_dataset: 0,
                aligned_gps_rows: 0,
                valid_horizontal_residual_count: 0,
                horizontal_residual_m_stats: { median: null, p95: null, max: null },
              },
              provenance: {},
              limitations: ["GPS_RAW_INT stream absent."],
              series_total_rows: 0,
              series_rows: [],
            },
      };
    });

    renderAt("/navigation");

    const select = await screen.findByLabelText(/Selected Dataset/i);
    await screen.findByRole("option", { name: /stage_a_A/i });
    await userEvent.selectOptions(select, "stage_a_A");

    await userEvent.click(screen.getByRole("button", { name: /Run Navigation Analysis/i }));

    await waitFor(() => {
      expect(screen.getByText("0.450 m")).toBeInTheDocument();
      expect(screen.getByText("25.220 m")).toBeInTheDocument();
      expect(screen.getByText("1. Horizontal Residual vs Time")).toBeInTheDocument();
      expect(screen.getByText(/Divergent: 4/i)).toBeInTheDocument();
      expect(screen.getByText("Omitted by M3.3 stats")).toBeInTheDocument();
      expect(screen.getByText(/Job nav-stage_a_A/i)).toBeInTheDocument();
    });
    expect(submitSpy).toHaveBeenCalledTimes(1);

    // Switch to missing GPS dataset -> shows explicit empty chart notice and N/A metrics
    await userEvent.selectOptions(select, "no_gps_ds");
    await userEvent.click(screen.getByRole("button", { name: /Run Navigation Analysis/i }));

    await waitFor(() => {
      expect(screen.getByText(/No aligned GPS series rows returned/i)).toBeInTheDocument();
    });
  });

  it("runs M3.8 diagnostics with duplicate prevention, renders matrix & detail, and jumps cleanly to 3D replay", async () => {
    let resolveSubmit!: (v: jobsApi.JobSubmitResponse) => void;
    const submitSpy = vi.spyOn(jobsApi, "submitAnalysisJob").mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveSubmit = resolve;
        }),
    );

    vi.spyOn(jobsApi, "getJobStatus").mockResolvedValue({
      job_id: "diag-job-1",
      dataset_id: "stage_a_A",
      analysis_type: "diagnostics",
      status: "completed",
      created_at_utc: "2026-12-08T14:05:00Z",
      started_at_utc: "2026-12-08T14:05:01Z",
      completed_at_utc: "2026-12-08T14:05:02Z",
      progress: { current_stage: "completed", completed_stages: 7, total_stages: 7 },
      error: null,
      result_available: true,
      persistent: false,
    });

    vi.spyOn(jobsApi, "getJobResult").mockResolvedValue({
      job_id: "diag-job-1",
      dataset_id: "stage_a_A",
      analysis_type: "diagnostics",
      status: "completed",
      created_at_utc: "2026-12-08T14:05:00Z",
      started_at_utc: "2026-12-08T14:05:01Z",
      completed_at_utc: "2026-12-08T14:05:02Z",
      result: {
        dataset_id: "stage_a_A",
        source_kind: "workspace_readonly",
        sha256: "486eeb8195",
        detector_version: "M3.8-v1",
        rule_based_only: true,
        report_type: "NAVGUARD_M3_8_DIAGNOSTIC_REPORT",
        overall_status: "anomaly_detected",
        highest_severity: "HIGH",
        schema_version: "integrity_v2.1",
        alignment_clock: "received_mono_ns",
        is_degraded_clock: false,
        counts: {
          events: 1,
          correlated_diagnostics: 1,
          non_quality_diagnostics: 1,
          events_by_severity: { HIGH: 1 },
          diagnostics_by_correlation_type: { navigation_inconsistency: 1 },
          diagnostics_by_evidence_strength: { MODERATE: 1 },
        },
        diagnostics: [
          {
            diagnostic_id: "DIAG-0001",
            correlation_type: "navigation_inconsistency",
            severity: "HIGH",
            evidence_strength: "MODERATE",
            start_time: 1_500_000_000,
            end_time: 2_500_000_000,
            duration: 1.0,
            source_system: 1,
            source_component: 1,
            session_id: 1,
            event_ids: ["EVT-0001"],
            event_codes: ["NAV_POS_SUSTAINED_DIVERGENCE"],
            contributing_signals: ["gps", "estimator"],
            independent_physical_sensor_count: 1,
            includes_estimator_evidence: true,
            summary: "GPS-vs-fused navigation inconsistency without second physical sensor.",
            what_was_observed: ["Horizontal residual peak 25.22 m"],
            why_classified: "GPS deviated from EKF2 global position.",
            alternative_explanations: ["Simulated GPS offset or local EKF2 datum lag"],
            missing_telemetry: [],
            cannot_conclude: ["Does not prove RF GPS spoofing"],
            limitations: ["EKF2 is coupled."],
          },
        ],
        events: [
          {
            event_id: "EVT-0001",
            event_code: "NAV_POS_SUSTAINED_DIVERGENCE",
            category: "navigation_inconsistency",
            severity: "HIGH",
            start_time: 1_500_000_000,
            end_time: 2_500_000_000,
            duration: 1.0,
            sample_count: 625,
            source_system: 1,
            source_component: 1,
            session_id: 1,
            evidence: { max_horizontal_residual_m: 25.22 },
            contributing_signals: ["gps", "estimator"],
            explanation: "Residual exceeded 15.0 m.",
            limitations: [],
            related_event_ids: [],
          },
        ],
        telemetry_quality: null,
        sensor_availability: {
          HIGHRES_IMU: {
            record_count: 100,
            fields: {
              accel_x_mps2: { availability_pct: 100.0 },
              gyro_x_rad_s: { availability_pct: 100.0 },
              mag_x_gauss: { availability_pct: 100.0 },
              pressure_alt_m: { availability_pct: 100.0 },
            },
          },
          ESTIMATOR_STATUS: {
            record_count: 10,
            fields: { est_flags: { availability_pct: 100.0 } },
          },
          SYS_STATUS: {
            record_count: 10,
            fields: { sys_sensors_health: { availability_pct: 100.0 } },
          },
        },
        missing_message_streams: [],
        provenance: {},
        limitations: [],
      },
    });

    vi.spyOn(flightApi, "fetchFlightSummary").mockResolvedValue({
      dataset_id: "stage_a_A",
      source_kind: "workspace_readonly",
      filename: "m3_7_A_gps_constant_offset.csv",
      sha256: "486eeb8195",
      schema_version: "integrity_v2.1",
      replay_label: "HISTORICAL TELEMETRY REPLAY",
      live_mavlink_enabled: false,
      replay_available: true,
      replay_status: "full",
      position_available: true,
      orientation_available: true,
      global_position_available: true,
      gps_available: true,
      horizontal_residual_available: true,
      alignment_clock: "received_mono_ns",
      is_degraded_clock: false,
      reference_stream: "LOCAL_POSITION_NED",
      supported_coordinate_frames: ["LOCAL_NED", "WGS84"],
      coordinate_convention: {
        source_frame: "PX4_LOCAL_NED",
        target_scene_frame: "THREE_JS_Y_UP_RIGHT_HANDED",
        position_mapping: { scene_x_m: "east_m" },
        attitude_mapping: {
          euler_order: "YXZ",
          x_pitch_rad: "pitch_rad",
          y_yaw_rad: "-yaw_rad",
          z_roll_rad: "-roll_rad",
        },
      },
      available_streams: ["LOCAL_POSITION_NED", "ATTITUDE"],
      unavailable_fields: [],
      total_records: 1200,
      aligned_sample_count: 2,
      session_count: 2,
      time_range: {
        start_time_ns: 1_000_000_000,
        end_time_ns: 2_000_000_000,
        duration_s: 1.0,
        start_utc: null,
        end_utc: null,
      },
      summary_metrics: {
        max_altitude_m: 10,
        min_altitude_m: 1,
        max_speed_mps: 3,
        trajectory_length_m: 12,
      },
      limitations: [],
    });

    vi.spyOn(flightApi, "fetchFlightSessions").mockResolvedValue({
      dataset_id: "stage_a_A",
      schema_version: "integrity_v2.1",
      alignment_clock: "received_mono_ns",
      is_degraded_clock: false,
      session_gap_threshold_ns: 5_000_000_000,
      session_count: 2,
      sessions: [
        {
          session_id: 0,
          src_system: 1,
          src_component: 1,
          start_time_ns: 100_000_000,
          end_time_ns: 200_000_000,
          duration_s: 0.1,
          start_utc: null,
          end_utc: null,
          sample_count: 1,
          position_sample_count: 1,
          orientation_sample_count: 1,
          position_available: true,
          orientation_available: true,
          trajectory_length_m: null,
          max_altitude_m: 1,
          max_speed_mps: 0,
          boundary_reason: "initial_session",
        },
        {
          session_id: 1,
          src_system: 1,
          src_component: 1,
          start_time_ns: 1_000_000_000,
          end_time_ns: 2_000_000_000,
          duration_s: 1.0,
          start_utc: null,
          end_utc: null,
          sample_count: 2,
          position_sample_count: 2,
          orientation_sample_count: 2,
          position_available: true,
          orientation_available: true,
          trajectory_length_m: 5,
          max_altitude_m: 10,
          max_speed_mps: 3,
          boundary_reason: "clock_inversion",
        },
      ],
      limitations: [],
    });

    const telSpy = vi.spyOn(flightApi, "fetchFlightTelemetryPage").mockResolvedValue({
      dataset_id: "stage_a_A",
      schema_version: "integrity_v2.1",
      alignment_clock: "received_mono_ns",
      is_degraded_clock: false,
      session_id: 1,
      session_count: 2,
      total_session_samples: 2,
      filtered_sample_count: 2,
      offset: 0,
      limit: 4000,
      returned_count: 2,
      has_more: false,
      next_offset: null,
      selected_fields: [],
      unavailable_fields: [],
      samples: [
        {
          sample_index: 0,
          session_id: 1,
          timestamp_ns: 1_000_000_000,
          relative_time_s: 0,
          received_at_utc: null,
          src_system: 1,
          src_component: 1,
          north_m: 0,
          east_m: 0,
          down_m: -1,
          altitude_m: 1,
          roll_rad: 0,
          pitch_rad: 0,
          yaw_rad: 0,
          latitude_deg: 47.39,
          longitude_deg: 8.54,
          ground_speed_mps: 0,
          vertical_speed_mps: 0,
          gps_fix_type: 3,
          satellites_visible: 12,
          horizontal_residual_m: 0.2,
        },
        {
          sample_index: 1,
          session_id: 1,
          timestamp_ns: 1_510_000_000,
          relative_time_s: 0.51,
          received_at_utc: null,
          src_system: 1,
          src_component: 1,
          north_m: 20,
          east_m: 10,
          down_m: -10,
          altitude_m: 10,
          roll_rad: 0.1,
          pitch_rad: 0.05,
          yaw_rad: 1.0,
          latitude_deg: 47.398,
          longitude_deg: 8.546,
          ground_speed_mps: 3.0,
          vertical_speed_mps: 0.5,
          gps_fix_type: 3,
          satellites_visible: 12,
          horizontal_residual_m: 25.22,
        },
      ],
    });

    renderAt("/anomalies");

    const select = await screen.findByLabelText(/Selected Dataset/i);
    await screen.findByRole("option", { name: /stage_a_A/i });
    await userEvent.selectOptions(select, "stage_a_A");

    const diagBtn = screen.getByRole("button", { name: /Generate Diagnostic Report/i });
    // Rapid double click triggers only 1 submission due to submission lock
    await userEvent.click(diagBtn);
    await userEvent.click(diagBtn);
    expect(submitSpy).toHaveBeenCalledTimes(1);

    resolveSubmit({
      job_id: "diag-job-1",
      dataset_id: "stage_a_A",
      analysis_type: "diagnostics",
      status: "queued",
      created_at_utc: "2026-12-08T14:05:00Z",
      persistent: false,
      status_url: "/api/v1/jobs/diag-job-1",
      result_url: "/api/v1/jobs/diag-job-1/result",
    });

    // Verify Evidence Matrix + Explainable Detail + EKF2 non-independence caveat
    await waitFor(() => {
      expect(screen.getByText(/Multi-Sensor Evidence Matrix/i)).toBeInTheDocument();
      expect(screen.getByText(/COUPLED EKF2 \(NON-INDEPENDENT\)/i)).toBeInTheDocument();
      expect(screen.getByText("EVIDENCE: MODERATE")).toBeInTheDocument();
      expect(screen.getByText(/Does not prove RF GPS spoofing/i)).toBeInTheDocument();
    });

    // Click "Inspect Moment in 3D Replay" -> jumps to /analysis, loads Session 1, seeks to Frame 2 / 2
    await userEvent.click(screen.getByRole("button", { name: /Inspect Moment in 3D Replay/i }));

    await waitFor(() => {
      expect(screen.getByText("Frame 2 / 2")).toBeInTheDocument();
      expect(screen.getByText("20.000 m")).toBeInTheDocument();
      expect(screen.getAllByText(/HISTORICAL TELEMETRY REPLAY/i).length).toBeGreaterThan(0);
    });
    expect(telSpy).toHaveBeenCalledWith(
      "stage_a_A",
      expect.objectContaining({ sessionId: 1 }),
      expect.any(AbortSignal),
    );
  });

  it("displays an explicit explanation when an incoming anomaly timestamp cannot be matched inside the replay session", async () => {
    vi.spyOn(flightApi, "fetchFlightSummary").mockResolvedValue({
      dataset_id: "stage_a_A",
      source_kind: "workspace_readonly",
      filename: "m3_7_A_gps_constant_offset.csv",
      sha256: "486eeb8195",
      schema_version: "integrity_v2.1",
      replay_label: "HISTORICAL TELEMETRY REPLAY",
      live_mavlink_enabled: false,
      replay_available: true,
      replay_status: "full",
      position_available: true,
      orientation_available: true,
      global_position_available: true,
      gps_available: true,
      horizontal_residual_available: true,
      alignment_clock: "received_mono_ns",
      is_degraded_clock: false,
      reference_stream: "LOCAL_POSITION_NED",
      supported_coordinate_frames: ["LOCAL_NED"],
      coordinate_convention: {
        source_frame: "PX4_LOCAL_NED",
        target_scene_frame: "THREE_JS_Y_UP_RIGHT_HANDED",
        position_mapping: { scene_x_m: "east_m" },
        attitude_mapping: {
          euler_order: "YXZ",
          x_pitch_rad: "pitch_rad",
          y_yaw_rad: "-yaw_rad",
          z_roll_rad: "-roll_rad",
        },
      },
      available_streams: ["LOCAL_POSITION_NED", "ATTITUDE"],
      unavailable_fields: [],
      total_records: 100,
      aligned_sample_count: 1,
      session_count: 1,
      time_range: {
        start_time_ns: 1_000_000_000,
        end_time_ns: 1_100_000_000,
        duration_s: 0.1,
        start_utc: null,
        end_utc: null,
      },
      summary_metrics: {
        max_altitude_m: 2,
        min_altitude_m: 2,
        max_speed_mps: 1,
        trajectory_length_m: null,
      },
      limitations: [],
    });
    vi.spyOn(flightApi, "fetchFlightSessions").mockResolvedValue({
      dataset_id: "stage_a_A",
      schema_version: "integrity_v2.1",
      alignment_clock: "received_mono_ns",
      is_degraded_clock: false,
      session_gap_threshold_ns: 5_000_000_000,
      session_count: 1,
      sessions: [
        {
          session_id: 0,
          src_system: 1,
          src_component: 1,
          start_time_ns: 1_000_000_000,
          end_time_ns: 1_100_000_000,
          duration_s: 0.1,
          start_utc: null,
          end_utc: null,
          sample_count: 1,
          position_sample_count: 1,
          orientation_sample_count: 1,
          position_available: true,
          orientation_available: true,
          trajectory_length_m: null,
          max_altitude_m: 2,
          max_speed_mps: 1,
          boundary_reason: "initial_session",
        },
      ],
      limitations: [],
    });
    vi.spyOn(flightApi, "fetchFlightTelemetryPage").mockResolvedValue({
      dataset_id: "stage_a_A",
      schema_version: "integrity_v2.1",
      alignment_clock: "received_mono_ns",
      is_degraded_clock: false,
      session_id: 0,
      session_count: 1,
      total_session_samples: 1,
      filtered_sample_count: 1,
      offset: 0,
      limit: 4000,
      returned_count: 1,
      has_more: false,
      next_offset: null,
      selected_fields: [],
      unavailable_fields: [],
      samples: [
        {
          sample_index: 0,
          session_id: 0,
          timestamp_ns: 1_000_000_000,
          relative_time_s: 0,
          received_at_utc: null,
          src_system: 1,
          src_component: 1,
          north_m: 0,
          east_m: 0,
          down_m: -2,
          altitude_m: 2,
          roll_rad: 0,
          pitch_rad: 0,
          yaw_rad: 0,
          latitude_deg: null,
          longitude_deg: null,
          ground_speed_mps: 1,
          vertical_speed_mps: 0,
          gps_fix_type: null,
          satellites_visible: null,
          horizontal_residual_m: null,
        },
      ],
    });

    renderAt("/analysis?dataset=stage_a_A&session=0&ts=95000000000&event=EVT-OUT-OF-RANGE");

    await waitFor(() => {
      expect(screen.getByText(/exceeds 2\.0s tolerance/i)).toBeInTheDocument();
    });
  });

  it("renders real freshness stats, NOT AVAILABLE tooltips, strict STALE/UNAVAILABLE statuses, M3.4.1 vs M3.8 provenance, and contextual zero-event state", async () => {
    vi.spyOn(jobsApi, "submitAnalysisJob").mockImplementation(async (req) => ({
      job_id: `job-${req.analysis_type}-${req.dataset_id}`,
      dataset_id: req.dataset_id,
      analysis_type: req.analysis_type,
      status: "queued",
      created_at_utc: "2026-12-08T15:00:00Z",
      persistent: false,
      status_url: `/api/v1/jobs/job-${req.analysis_type}`,
      result_url: `/api/v1/jobs/job-${req.analysis_type}/result`,
    }));

    vi.spyOn(jobsApi, "getJobStatus").mockImplementation(async (jobId) => ({
      job_id: jobId,
      dataset_id: jobId.includes("no_gps_ds") ? "no_gps_ds" : "stage_a_A",
      analysis_type: jobId.includes("anomalies") ? "anomalies" : "diagnostics",
      status: "completed",
      created_at_utc: "2026-12-08T15:00:00Z",
      started_at_utc: "2026-12-08T15:00:01Z",
      completed_at_utc: "2026-12-08T15:00:02Z",
      progress: { current_stage: "completed", completed_stages: 7, total_stages: 7 },
      error: null,
      result_available: true,
      persistent: false,
    }));

    vi.spyOn(jobsApi, "getJobResult").mockImplementation(async (jobId) => {
      if (jobId.includes("anomalies")) {
        return {
          job_id: jobId,
          dataset_id: "stage_a_A",
          analysis_type: "anomalies",
          status: "completed",
          created_at_utc: "2026-12-08T15:00:00Z",
          started_at_utc: "2026-12-08T15:00:01Z",
          completed_at_utc: "2026-12-08T15:00:02Z",
          result: {
            dataset_id: "stage_a_A",
            source_kind: "workspace_readonly",
            sha256: "486eeb8195",
            detector_version: "M3.4.1-v1",
            rule_based_only: true,
            schema_version: "integrity_v2.1",
            alignment_clock: "received_mono_ns",
            is_degraded_clock: false,
            events: [],
            summary: {},
            navigation_feature_summary: {},
            provenance: { config: { residual_consistency_threshold_m: 15.0 } },
            limitations: ["M3.4.1 check complete."],
          },
        };
      }

      return {
        job_id: jobId,
        dataset_id: "stage_a_A",
        analysis_type: "diagnostics",
        status: "completed",
        created_at_utc: "2026-12-08T15:00:00Z",
        started_at_utc: "2026-12-08T15:00:01Z",
        completed_at_utc: "2026-12-08T15:00:02Z",
        result: {
          dataset_id: "stage_a_A",
          source_kind: "workspace_readonly",
          sha256: "486eeb8195",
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
          multisensor_feature_summary: {
            imu_features: {
              imu_rows_aligned: 200,
              freshness_counts: { accel_gyro_fresh: 200, mag_fresh: 100, baro_fresh: 100 },
              status_distributions: {
                accel_norm_status: { VALID: 200 },
                ned_specific_force_vert_residual_status: { VALID: 200 },
                gyro_norm_status: { VALID: 200 },
                gyro_vs_att_rate_vector_diff_status: { VALID: 200 },
                mag_norm_status: { STALE: 200 },
                mag_heading_vs_yaw_diff_status: { NOT_APPLICABLE: 200 },
                baro_vs_gpos_alt_step_diff_status: { VALID: 100 },
                baro_vs_gpos_session_alt_diff_status: { VALID: 100 },
              },
              numeric_stats: {
                att_age_ms: { count: 200, min: 3.5, median: 8.1, p95: 10.2, max: 17.8 },
                gpos_age_ms: { count: 100, min: 10.0, median: 22.4, p95: 45.0, max: 60.0 },
                accel_norm_mps2: { min: 9.6, max: 10.1 },
              },
            },
            nav_features: {
              nav_rows_aligned: 100,
              status_distributions: {
                gps_quality_feature_status: { VALID: 100 },
                gps_vs_gpos_speed_diff_status: { VALID: 100 },
                gps_vs_gpos_alt_diff_status: { VALID: 100 },
                est_innovation_status: { VALID: 100 },
                est_flags_status: { VALID: 100 },
                sys_health_status: { VALID: 100 },
              },
              numeric_stats: {
                est_age_ms: { count: 100, min: 15.0, median: 45.2, p95: 90.0, max: 110.0 },
              },
            },
          },
          sensor_availability: {
            HIGHRES_IMU: {
              record_count: 200,
              fields: {
                accel_x_mps2: { availability_pct: 100.0 },
                accel_y_mps2: { availability_pct: 100.0 },
                accel_z_mps2: { availability_pct: 100.0 },
                gyro_x_rad_s: { availability_pct: 100.0 },
                gyro_y_rad_s: { availability_pct: 100.0 },
                gyro_z_rad_s: { availability_pct: 100.0 },
                mag_x_gauss: { availability_pct: 100.0 },
                mag_y_gauss: { availability_pct: 100.0 },
                mag_z_gauss: { availability_pct: 100.0 },
                pressure_alt_m: { availability_pct: 100.0 },
                abs_pressure_hpa: { availability_pct: 100.0 },
              },
            },
            ESTIMATOR_STATUS: {
              record_count: 50,
              fields: {
                est_flags: { availability_pct: 100.0 },
                est_vel_ratio: { availability_pct: 100.0 },
                est_pos_horiz_ratio: { availability_pct: 100.0 },
                est_pos_vert_ratio: { availability_pct: 100.0 },
                est_mag_ratio: { availability_pct: 100.0 },
              },
            },
            SYS_STATUS: {
              record_count: 50,
              fields: {
                sys_sensors_health: { availability_pct: 100.0 },
                sys_drop_rate_comm_pct: { availability_pct: 100.0 },
              },
            },
          },
          missing_message_streams: [],
          provenance: { config: { accel_vert_residual_sustained_mps2: 1.2 } },
          limitations: ["Zero triggered events do not establish RF spoofing absence."],
        },
      };
    });

    renderAt("/anomalies");

    const select = await screen.findByLabelText(/Selected Dataset/i);
    await screen.findByRole("option", { name: /stage_a_A/i });
    await userEvent.selectOptions(select, "stage_a_A");

    // Not executed yet state
    expect(screen.getByText("ANALYSIS NOT EXECUTED YET")).toBeInTheDocument();

    // Run M3.4.1 first -> sensors without M3.8 features must report NOT EVALUATED, never NOMINAL
    await userEvent.click(screen.getByRole("button", { name: /Run M3\.4\.1 Detector/i }));
    await waitFor(() => {
      expect(screen.getAllByText("NOT EVALUATED").length).toBeGreaterThan(0);
    });
    expect(screen.getByText(/M3\.4\.1 \(M3\.4\.1-v1\): 0 event\(s\)/i)).toBeInTheDocument();

    // Run M3.8 Diagnostic Report -> populates provenance, contextual zero-event state, real freshness, STALE magnetometer, NOT AVAILABLE SYS_STATUS freshness
    await userEvent.click(screen.getByRole("button", { name: /Generate Diagnostic Report/i }));
    await waitFor(() => {
      expect(screen.getByText("COMPLETED — ZERO EVENTS MATCHED THRESHOLDS")).toBeInTheDocument();
      expect(screen.getByText(/do NOT prove flight safety/i)).toBeInTheDocument();
      expect(screen.getByText(/M3\.8 Diagnostic Report \(M3\.8-v1\)/i)).toBeInTheDocument();
      expect(screen.getAllByText("8.1 ms med / 17.8 ms max").length).toBeGreaterThan(0);
      expect(screen.getByText("STALE")).toBeInTheDocument();
      expect(screen.getByText("NOT AVAILABLE")).toBeInTheDocument();
      expect(screen.getAllByText("NOMINAL").length).toBeGreaterThan(0);
    });
  });
});
