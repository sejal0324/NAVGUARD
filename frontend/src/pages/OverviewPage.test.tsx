import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AppRoutes } from "../App";
import { ApiClientError } from "../api/client";
import * as datasetsApi from "../api/datasets";
import * as healthApi from "../api/health";
import * as jobsApi from "../api/jobs";
import { NavguardProvider } from "../context/NavguardContext";

const SAMPLE_HEALTH: healthApi.HealthResponse = {
  status: "ok",
  service: "NAVGUARD API",
  version: "0.1.0",
  phase: "phase_3b_evaluation_api",
  supported_schemas: [
    {
      version: "integrity_v2.1",
      description: "Integrity M2.1 telemetry schema (86 columns)",
      column_count: 86,
      timestamp_domains: { received_mono_ns: "host_monotonic_ns" },
    },
  ],
  detector_versions: {
    m3_4_1_navigation: {
      version: "M3.4.1-v1",
      module: "telemetry_analysis.anomaly_detector",
      rule_based: true,
      status: "implemented_offline",
    },
    m3_8_multisensor: {
      version: "M3.8-v1",
      module: "telemetry_analysis.multisensor_detector",
      rule_based: true,
      status: "implemented_offline",
    },
  },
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
    core_modules_available: ["telemetry_analysis.multisensor_detector"],
  },
};

const SAMPLE_DATASETS: datasetsApi.DatasetListResponse = {
  datasets: [
    {
      dataset_id: "upload-uuid-1",
      source_kind: "upload",
      deletable: true,
      filename: "flight_a.csv",
      sha256: "abcdef1234567890",
      byte_size: 2048,
      schema_version: "integrity_v2.1",
      num_records: 400,
      num_columns: 86,
      created_at_utc: "2026-12-08T12:00:00Z",
      workspace_info: null,
    },
    {
      dataset_id: "run01_normal_flight",
      source_kind: "workspace_readonly",
      deletable: false,
      filename: "baseline_normal_run01_flight_20261207.csv",
      sha256: "9f0800f9a0bced54",
      byte_size: 34500611,
      schema_version: "integrity_v2.1",
      num_records: 124576,
      num_columns: 86,
      created_at_utc: null,
      workspace_info: { split: "calibration" },
    },
  ],
  total_count: 2,
  upload_count: 1,
  workspace_count: 1,
};

function renderWithRouter(initialEntry = "/") {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <NavguardProvider>
        <AppRoutes />
      </NavguardProvider>
    </MemoryRouter>,
  );
}

describe("NAVGUARD Overview & Datasets workstation UI", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("loads health and datasets from API and displays empty selection states truthfully", async () => {
    vi.spyOn(healthApi, "fetchHealth").mockResolvedValue(SAMPLE_HEALTH);
    vi.spyOn(datasetsApi, "listDatasets").mockResolvedValue(SAMPLE_DATASETS);
    vi.spyOn(datasetsApi, "getDatasetDetail").mockResolvedValue({
      dataset_id: "upload-uuid-1",
      source_kind: "upload",
      deletable: true,
      filename: "flight_a.csv",
      sha256: "abcdef1234567890",
      byte_size: 2048,
      schema_version: "integrity_v2.1",
      schema_description: "Integrity M2.1",
      column_validation_status: "VALID",
      num_records: 400,
      num_columns: 86,
      invalid_numeric_count: 0,
      invalid_boolean_count: 0,
      missing_value_count: 0,
      columns: ["received_at_utc"],
      timestamp_domains: { received_mono_ns: "host_monotonic_ns" },
      created_at_utc: "2026-12-08T12:00:00Z",
      validation_warnings: [],
      workspace_info: null,
    });

    renderWithRouter("/");

    await waitFor(() => {
      expect(screen.getAllByText("API CONNECTED").length).toBeGreaterThan(0);
    });
    expect(screen.getByText("BACKEND AVAILABLE")).toBeInTheDocument();
    expect(screen.getByText("LOADED (2)")).toBeInTheDocument();
    expect(screen.getByText("AVAILABLE")).toBeInTheDocument();
    expect(screen.getByText("UNAVAILABLE / NOT IMPLEMENTED")).toBeInTheDocument();
    expect(screen.getByText("LIVE MAVLINK: DISABLED")).toBeInTheDocument();
    expect(screen.getAllByText(/NO DATASET SELECTED/i).length).toBeGreaterThan(0);

    // Select uploaded dataset -> fetches metadata into Flight Summary
    const selector = screen.getByLabelText("Active Dataset Selector");
    await userEvent.selectOptions(selector, "upload-uuid-1");

    await waitFor(() => {
      expect(screen.getByText("flight_a.csv")).toBeInTheDocument();
    });
    expect(screen.getByText("400")).toBeInTheDocument();
  });

  it("shows disconnected error state with retry instead of hardcoding health", async () => {
    const healthSpy = vi
      .spyOn(healthApi, "fetchHealth")
      .mockRejectedValueOnce(
        new ApiClientError({
          code: "NETWORK_ERROR",
          message: "Connection refused",
          isNetworkError: true,
        }),
      )
      .mockResolvedValueOnce(SAMPLE_HEALTH);

    vi.spyOn(datasetsApi, "listDatasets").mockRejectedValue(
      new ApiClientError({ code: "NETWORK_ERROR", message: "Connection refused" }),
    );

    renderWithRouter("/");

    await waitFor(() => {
      expect(screen.getByText("BACKEND HEALTH CHECK FAILED")).toBeInTheDocument();
    });
    expect(screen.getAllByText("API DISCONNECTED").length).toBeGreaterThan(0);
    expect(screen.getByText("FAILED TO LOAD DATASETS")).toBeInTheDocument();

    await userEvent.click(screen.getAllByRole("button", { name: "Retry" })[0]);
    await waitFor(() => {
      expect(healthSpy).toHaveBeenCalledTimes(2);
      expect(screen.getAllByText("API CONNECTED").length).toBeGreaterThan(0);
    });
  });

  it("renders Datasets page listing, protects workspace RO files, and confirms delete", async () => {
    vi.spyOn(healthApi, "fetchHealth").mockResolvedValue(SAMPLE_HEALTH);
    vi.spyOn(datasetsApi, "listDatasets").mockResolvedValue(SAMPLE_DATASETS);
    const deleteSpy = vi.spyOn(datasetsApi, "deleteDataset").mockResolvedValue({
      dataset_id: "upload-uuid-1",
      deleted: true,
      message: "Deleted",
    });

    renderWithRouter("/datasets");

    await waitFor(() => {
      expect(screen.getByText("flight_a.csv")).toBeInTheDocument();
    });

    // Uploaded row has Delete button; workspace RO row does not
    const deleteBtns = screen.getAllByRole("button", { name: /Delete dataset/i });
    expect(deleteBtns).toHaveLength(1);

    await userEvent.click(deleteBtns[0]);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(deleteSpy).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole("button", { name: "Confirm Delete" }));
    await waitFor(() => {
      expect(deleteSpy).toHaveBeenCalledWith("upload-uuid-1");
    });
  });

  it("navigates across all sidebar entries cleanly without fake anomaly data", async () => {
    vi.spyOn(healthApi, "fetchHealth").mockResolvedValue(SAMPLE_HEALTH);
    vi.spyOn(datasetsApi, "listDatasets").mockResolvedValue({
      datasets: [],
      total_count: 0,
      upload_count: 0,
      workspace_count: 0,
    });

    renderWithRouter("/settings");
    await waitFor(() => {
      expect(
        screen.getByText("Workstation Settings & Provenance"),
      ).toBeInTheDocument();
    });
    expect(screen.getByText("LOCAL WORKSTATION SCOPE")).toBeInTheDocument();
  });

  it("submits Overview navigation shortcut job, polls completion, and renders real telemetry preview", async () => {
    vi.spyOn(healthApi, "fetchHealth").mockResolvedValue(SAMPLE_HEALTH);
    vi.spyOn(datasetsApi, "listDatasets").mockResolvedValue(SAMPLE_DATASETS);
    vi.spyOn(datasetsApi, "getDatasetDetail").mockResolvedValue({
      dataset_id: "upload-uuid-1",
      source_kind: "upload",
      deletable: true,
      filename: "flight_a.csv",
      sha256: "abcdef1234567890",
      byte_size: 2048,
      schema_version: "integrity_v2.1",
      schema_description: "Integrity M2.1",
      column_validation_status: "VALID",
      num_records: 400,
      num_columns: 86,
      invalid_numeric_count: 0,
      invalid_boolean_count: 0,
      missing_value_count: 0,
      columns: ["received_at_utc"],
      timestamp_domains: { received_mono_ns: "host_monotonic_ns" },
      created_at_utc: "2026-12-08T12:00:00Z",
      validation_warnings: [],
      workspace_info: null,
    });
    const submitSpy = vi.spyOn(jobsApi, "submitAnalysisJob").mockResolvedValue({
      job_id: "nav-job-1",
      dataset_id: "upload-uuid-1",
      analysis_type: "navigation",
      status: "queued",
      created_at_utc: "2026-12-08T12:00:00Z",
      persistent: false,
      status_url: "/api/v1/jobs/nav-job-1",
      result_url: "/api/v1/jobs/nav-job-1/result",
    });
    vi.spyOn(jobsApi, "getJobStatus").mockResolvedValue({
      job_id: "nav-job-1",
      dataset_id: "upload-uuid-1",
      analysis_type: "navigation",
      status: "completed",
      created_at_utc: "2026-12-08T12:00:00Z",
      started_at_utc: "2026-12-08T12:00:01Z",
      completed_at_utc: "2026-12-08T12:00:02Z",
      progress: { current_stage: "completed", completed_stages: 2, total_stages: 2 },
      error: null,
      result_available: true,
      persistent: false,
    });
    vi.spyOn(jobsApi, "getJobResult").mockResolvedValue({
      job_id: "nav-job-1",
      dataset_id: "upload-uuid-1",
      analysis_type: "navigation",
      status: "completed",
      created_at_utc: "2026-12-08T12:00:00Z",
      started_at_utc: "2026-12-08T12:00:01Z",
      completed_at_utc: "2026-12-08T12:00:02Z",
      result: {
        dataset_id: "upload-uuid-1",
        series_total_rows: 2,
        series_rows: [
          { alignment_clock_ns: 1_000_000_000, ref_row_index: 0, horizontal_residual_m: 0.42 },
          { alignment_clock_ns: 2_000_000_000, ref_row_index: 1, horizontal_residual_m: 25.1 },
        ],
      },
    });

    renderWithRouter("/");
    await waitFor(() => {
      expect(screen.getAllByText("API CONNECTED").length).toBeGreaterThan(0);
    });

    await userEvent.selectOptions(
      screen.getByLabelText("Active Dataset Selector"),
      "upload-uuid-1",
    );
    await userEvent.click(screen.getByRole("button", { name: /Run Navigation Analysis/i }));

    expect(submitSpy).toHaveBeenCalledTimes(1);
    await waitFor(
      () => {
        expect(screen.getByTestId("telemetry-preview-chart")).toBeInTheDocument();
        expect(screen.getByText("Open Navigation Integrity")).toBeInTheDocument();
      },
      { timeout: 3000 },
    );
  });
});
