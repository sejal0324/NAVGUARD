import { StrictMode } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as datasetsApi from "../api/datasets";
import * as flightApi from "../api/flight";
import * as healthApi from "../api/health";
import { AppRoutes } from "../App";
import { NavguardProvider } from "../context/NavguardContext";

// Lightweight WebGL/R3F stub for jsdom unit tests while keeping FlightSceneCanvas HUD/UI real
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

const DATASETS_OK: datasetsApi.DatasetListResponse = {
  datasets: [
    {
      dataset_id: "run02_heldout_flight",
      source_kind: "workspace_readonly",
      deletable: false,
      filename: "baseline_normal_run02_flight_20261207_final_retry.csv",
      sha256: "c08aac310e",
      byte_size: 1024000,
      schema_version: "integrity_v2.1",
      num_records: 93356,
      num_columns: 86,
      created_at_utc: null,
      workspace_info: { split: "held_out" },
    },
    {
      dataset_id: "partial_ds",
      source_kind: "upload",
      deletable: true,
      filename: "partial.csv",
      sha256: "abc123",
      byte_size: 2048,
      schema_version: "integrity_v2.1",
      num_records: 10,
      num_columns: 86,
      created_at_utc: "2026-12-08T10:00:00Z",
      workspace_info: null,
    },
  ],
  total_count: 2,
  upload_count: 1,
  workspace_count: 1,
};

function makeSummary(
  datasetId: string,
  overrides: Partial<flightApi.FlightSummaryResponse> = {},
): flightApi.FlightSummaryResponse {
  return {
    dataset_id: datasetId,
    source_kind: "workspace_readonly",
    filename: "flight.csv",
    sha256: "c08aac310e",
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
    available_streams: ["LOCAL_POSITION_NED", "ATTITUDE", "GPS_RAW_INT"],
    unavailable_fields: [],
    total_records: 100,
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
      max_altitude_m: 12.5,
      min_altitude_m: 0.2,
      max_speed_mps: 4.5,
      trajectory_length_m: 38.0,
    },
    limitations: ["HISTORICAL TELEMETRY REPLAY: Offline post-flight telemetry playback."],
    ...overrides,
  };
}

const MULTI_SESSIONS: flightApi.FlightSessionsResponse = {
  dataset_id: "run02_heldout_flight",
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
      trajectory_length_m: 15.0,
      max_altitude_m: 12.5,
      max_speed_mps: 4.5,
      boundary_reason: "initial_session",
    },
    {
      session_id: 1,
      src_system: 1,
      src_component: 1,
      start_time_ns: 9_000_000_000,
      end_time_ns: 9_500_000_000,
      duration_s: 0.5,
      start_utc: null,
      end_utc: null,
      sample_count: 1,
      position_sample_count: 1,
      orientation_sample_count: 0,
      position_available: true,
      orientation_available: false,
      trajectory_length_m: null,
      max_altitude_m: 6.0,
      max_speed_mps: 1.2,
      boundary_reason: "host_gap_exceeded",
    },
  ],
  limitations: [],
};

const SESSION_0_SAMPLES: flightApi.FlightTelemetrySample[] = [
  {
    sample_index: 0,
    session_id: 0,
    timestamp_ns: 1_000_000_000,
    relative_time_s: 0.0,
    received_at_utc: "2026-12-08T10:00:01+00:00",
    src_system: 1,
    src_component: 1,
    north_m: 0.0,
    east_m: 0.0,
    down_m: -1.5,
    altitude_m: 1.5,
    roll_rad: 0.1,
    pitch_rad: 0.05,
    yaw_rad: 1.0,
    latitude_deg: 47.397971,
    longitude_deg: 8.546163,
    ground_speed_mps: 3.25,
    vertical_speed_mps: 0.4,
    gps_fix_type: 3,
    satellites_visible: 14,
    horizontal_residual_m: 0.62,
  },
  {
    sample_index: 1,
    session_id: 0,
    timestamp_ns: 2_000_000_000,
    relative_time_s: 1.0,
    received_at_utc: "2026-12-08T10:00:02+00:00",
    src_system: 1,
    src_component: 1,
    north_m: 12.0,
    east_m: 9.0,
    down_m: -12.5,
    altitude_m: 12.5,
    roll_rad: -0.15,
    pitch_rad: 0.08,
    yaw_rad: 1.5,
    latitude_deg: 47.3981,
    longitude_deg: 8.5463,
    ground_speed_mps: 4.5,
    vertical_speed_mps: 1.1,
    gps_fix_type: 3,
    satellites_visible: 13,
    horizontal_residual_m: 0.78,
  },
];

describe("FlightAnalysisPage & StrictMode request deduplication", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("coalesces concurrent initial dataset/health fetches under React StrictMode", async () => {
    const healthSpy = vi.spyOn(healthApi, "fetchHealth").mockResolvedValue(HEALTH_OK);
    const listSpy = vi.spyOn(datasetsApi, "listDatasets").mockResolvedValue(DATASETS_OK);

    render(
      <StrictMode>
        <MemoryRouter initialEntries={["/analysis"]}>
          <NavguardProvider>
            <AppRoutes />
          </NavguardProvider>
        </MemoryRouter>
      </StrictMode>,
    );

    await waitFor(() => {
      expect(screen.getByLabelText(/Selected Dataset/i)).toBeInTheDocument();
    });

    expect(healthSpy).toHaveBeenCalledTimes(1);
    expect(listSpy).toHaveBeenCalledTimes(1);
  });

  it("loads dataset summary, telemetry, steps frames, switches sessions, and surfaces N/A for missing orientation", async () => {
    vi.spyOn(healthApi, "fetchHealth").mockResolvedValue(HEALTH_OK);
    vi.spyOn(datasetsApi, "listDatasets").mockResolvedValue(DATASETS_OK);
    vi.spyOn(datasetsApi, "getDatasetDetail").mockResolvedValue({
      dataset_id: "run02_heldout_flight",
      source_kind: "workspace_readonly",
      deletable: false,
      filename: "baseline_normal_run02_flight_20261207_final_retry.csv",
      sha256: "c08aac310e",
      byte_size: 1024000,
      schema_version: "integrity_v2.1",
      schema_description: "Integrity M2.1",
      column_validation_status: "VALID",
      num_records: 93356,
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

    vi.spyOn(flightApi, "fetchFlightSummary").mockImplementation(async (datasetId) =>
      datasetId === "partial_ds"
        ? makeSummary("partial_ds", {
            replay_status: "partial",
            orientation_available: false,
            horizontal_residual_available: false,
            unavailable_fields: ["roll_rad", "pitch_rad", "yaw_rad", "horizontal_residual_m"],
            session_count: 1,
          })
        : makeSummary(datasetId),
    );
    vi.spyOn(flightApi, "fetchFlightSessions").mockResolvedValue(MULTI_SESSIONS);

    const telSpy = vi
      .spyOn(flightApi, "fetchFlightTelemetryPage")
      .mockImplementation(async (datasetId, query) => {
        if (datasetId === "partial_ds") {
          return {
            dataset_id: "partial_ds",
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
            unavailable_fields: ["roll_rad", "pitch_rad", "yaw_rad", "horizontal_residual_m"],
            samples: [
              {
                ...SESSION_0_SAMPLES[0],
                roll_rad: null,
                pitch_rad: null,
                yaw_rad: null,
                latitude_deg: null,
                longitude_deg: null,
                horizontal_residual_m: null,
              },
            ],
          };
        }

        const sid = query?.sessionId ?? 0;
        const samples =
          sid === 1
            ? [
                {
                  ...SESSION_0_SAMPLES[1],
                  session_id: 1,
                  sample_index: 0,
                  relative_time_s: 0.0,
                  north_m: 88.0,
                  east_m: 44.0,
                  down_m: -6.0,
                  altitude_m: 6.0,
                },
              ]
            : SESSION_0_SAMPLES;
        return {
          dataset_id: datasetId,
          schema_version: "integrity_v2.1",
          alignment_clock: "received_mono_ns",
          is_degraded_clock: false,
          session_id: sid,
          session_count: 2,
          total_session_samples: samples.length,
          filtered_sample_count: samples.length,
          offset: 0,
          limit: 4000,
          returned_count: samples.length,
          has_more: false,
          next_offset: null,
          selected_fields: [],
          unavailable_fields: [],
          samples,
        };
      });

    render(
      <MemoryRouter initialEntries={["/analysis"]}>
        <NavguardProvider>
          <AppRoutes />
        </NavguardProvider>
      </MemoryRouter>,
    );

    const selectEl = await screen.findByLabelText(/Selected Dataset/i);
    await screen.findByRole("option", { name: /run02_heldout_flight/i });
    await userEvent.selectOptions(selectEl, "run02_heldout_flight");

    await waitFor(() => {
      expect(screen.getByText("FULL 3D REPLAY")).toBeInTheDocument();
      expect(screen.getByText("Frame 1 / 2")).toBeInTheDocument();
    });
    expect(screen.getAllByText(/HISTORICAL TELEMETRY REPLAY/i).length).toBeGreaterThan(0);
    expect(screen.getByText("47.397971 °")).toBeInTheDocument();
    expect(screen.getByText("3D Fix (3)")).toBeInTheDocument();

    // Frame step forward advances to frame 2 and stops cleanly at end boundary
    await userEvent.click(screen.getByRole("button", { name: "Step forward one frame" }));
    expect(screen.getByText("Frame 2 / 2")).toBeInTheDocument();
    expect(
      screen.getByText("PLAYBACK STOPPED AT SESSION END BOUNDARY"),
    ).toBeInTheDocument();
    expect(screen.getByText("12.000 m")).toBeInTheDocument();

    // Speed & camera mode buttons respond cleanly
    await userEvent.click(screen.getByRole("button", { name: "2x" }));
    await userEvent.click(screen.getByRole("button", { name: "Top" }));
    await userEvent.click(screen.getByRole("button", { name: "Reset Camera" }));

    // Session selector switches cleanly to Session 1
    const sessSelect = screen.getByLabelText(/Flight Session/i);
    await userEvent.selectOptions(sessSelect, "1");
    await waitFor(() => {
      expect(telSpy).toHaveBeenCalledWith(
        "run02_heldout_flight",
        expect.objectContaining({ sessionId: 1 }),
        expect.any(AbortSignal),
      );
      expect(screen.getByText("88.000 m")).toBeInTheDocument();
    });

    // Switching to partial_ds renders ATTITUDE UNAVAILABLE and N/A values without inventing zeros
    await userEvent.selectOptions(selectEl, "partial_ds");
    await waitFor(() => {
      expect(screen.getByText("PARTIAL REPLAY")).toBeInTheDocument();
      expect(
        screen.getByText(/ATTITUDE UNAVAILABLE — NEUTRAL RENDER/i),
      ).toBeInTheDocument();
      expect(
        screen.getByText(/Horizontal residual unavailable:/i),
      ).toBeInTheDocument();
    });
    expect(screen.getAllByText("N/A").length).toBeGreaterThan(0);
  });
});
