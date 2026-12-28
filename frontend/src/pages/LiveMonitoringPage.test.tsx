import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AppRoutes } from "../App";
import { ApiClientError } from "../api/client";
import * as datasetsApi from "../api/datasets";
import * as healthApi from "../api/health";
import * as liveApi from "../api/live";
import { NavguardProvider } from "../context/NavguardContext";
import { LiveMonitoringPage } from "./LiveMonitoringPage";

class FakeWebSocket {
  static instances: FakeWebSocket[] = [];
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;

  readonly url: string;
  readyState: number = FakeWebSocket.CONNECTING;
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  closeCalls: Array<{ code?: number; reason?: string }> = [];

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  emitOpen() {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.(new Event("open"));
  }

  emitEnvelope(envelope: liveApi.LiveWebSocketEnvelope) {
    this.onmessage?.(
      new MessageEvent("message", { data: JSON.stringify(envelope) }),
    );
  }

  emitClose(code = 1006, reason = "") {
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.({ code, reason } as CloseEvent);
  }

  close(code?: number, reason?: string) {
    this.closeCalls.push({ code, reason });
    this.readyState = FakeWebSocket.CLOSED;
  }
}

function makeStatus(
  overrides: Partial<liveApi.LiveServiceStatus> = {},
): liveApi.LiveServiceStatus {
  return {
    enabled: true,
    read_only: true,
    receiver_state: "running",
    connection_state: "CONNECTING",
    connection_str: "udpin:0.0.0.0:14540",
    source_mode: "px4_sitl",
    session_id: null,
    target_system: null,
    target_component: null,
    heartbeat_received: false,
    heartbeat_fresh: false,
    heartbeat_age_ms: null,
    last_message_utc: null,
    telemetry_age_ms: null,
    messages_received: 0,
    messages_ignored: 0,
    snapshots_published: 0,
    reboot_count: 0,
    reconnect_count: 0,
    active_subscribers: 1,
    ring_buffer_size: 0,
    ring_buffer_capacity: 3000,
    dropped_frames_total: 0,
    last_error: null,
    started_at_utc: "2026-12-09T10:30:00Z",
    last_heartbeat_utc: null,
    ...overrides,
  };
}

function makeSnapshot(
  seq: number,
  sessionId: string | null,
  state: liveApi.LiveConnectionState = "LIVE",
  overrides: Partial<liveApi.LiveTelemetrySnapshot> = {},
): liveApi.LiveTelemetrySnapshot {
  return {
    schema: "navguard.live.v1",
    seq,
    session_id: sessionId,
    connection_state: state,
    read_only: true,
    published_at_utc: `2026-12-09T10:30:${String(seq % 60).padStart(2, "0")}.0Z`,
    published_mono_ns: 1_000_000_000 + seq * 100_000_000,
    source: {
      src_system: sessionId ? 1 : null,
      src_component: sessionId ? 1 : null,
      autopilot: sessionId ? 12 : null,
      vehicle_type: sessionId ? 2 : null,
      mavlink_version: sessionId ? 3 : null,
    },
    freshness: {
      last_msg_utc: "2026-12-09T10:30:10Z",
      last_msg_mono_ns: 1_000_000_000,
      last_heartbeat_mono_ns: 1_000_000_000,
      onboard_time_usec: 5_000_000,
      onboard_time_usec_domain: "boot_us",
      onboard_time_boot_ms: 5000,
      stream_ages_ms: { GPS_RAW_INT: 12, ATTITUDE: 8 },
      is_stale: state === "STALE",
    },
    vehicle: {
      armed: false,
      base_mode: 209,
      custom_mode: 196608,
      px4_main_mode: 4,
      px4_sub_mode: 3,
      system_status: 3,
      landed_state: 1,
    },
    gps: {
      latitude_deg: 47.397971,
      longitude_deg: 8.546163,
      altitude_msl_m: 488.5,
      alt_ellipsoid_m: null,
      fix_type: 3,
      position_valid: true,
      satellites_visible: 12,
      hdop: 0.9,
      vdop: 1.2,
      h_acc_m: 0.5,
      v_acc_m: 0.8,
      vel_acc_mps: null,
      velocity_mps: 0.2,
      course_deg: 90.0,
      yaw_deg: null,
      fresh: true,
    },
    global_position: {
      latitude_deg: 47.397971,
      longitude_deg: 8.546163,
      altitude_msl_m: 488.5,
      relative_alt_m: 0.45,
      vx_mps: 0.1,
      vy_mps: 0.0,
      vz_mps: 0.0,
      heading_deg: 90.0,
      fresh: true,
    },
    local_position: {
      north_m: 0.1,
      east_m: -0.2,
      down_m: -0.45,
      vx_mps: 0.1,
      vy_mps: 0.0,
      vz_mps: 0.0,
      fresh: true,
    },
    attitude: {
      roll_rad: 0.017453,
      pitch_rad: 0.0,
      yaw_rad: 1.570796,
      roll_speed_rad_s: 0.0,
      pitch_speed_rad_s: 0.0,
      yaw_speed_rad_s: 0.0,
      fresh: true,
    },
    imu: {
      accel_x_mps2: 0.02,
      accel_y_mps2: -0.03,
      accel_z_mps2: -9.81,
      gyro_x_rad_s: 0.001,
      gyro_y_rad_s: -0.001,
      gyro_z_rad_s: 0.0,
      mag_x_gauss: 0.21,
      mag_y_gauss: 0.02,
      mag_z_gauss: 0.43,
      fields_updated: 4095,
      accel_gyro_fresh: true,
      mag_fresh: true,
    },
    barometer: {
      abs_pressure_hpa: 955.3,
      diff_pressure_hpa: null,
      pressure_alt_m: 488.2,
      temperature_c: 25.0,
      baro_fresh: true,
    },
    estimator: {
      flags: 519,
      decoded_flags: { tilt_align: true, gps: true },
      vel_ratio: 0.02,
      pos_horiz_ratio: 0.01,
      pos_vert_ratio: 0.01,
      mag_ratio: 0.04,
      hagl_ratio: null,
      tas_ratio: null,
      pos_horiz_accuracy_m: 0.3,
      pos_vert_accuracy_m: 0.6,
      fresh: true,
    },
    sys_status: {
      sensors_present: 0x01 | 0x02 | 0x20,
      sensors_enabled: 0x01 | 0x02 | 0x20,
      sensors_health: 0x01 | 0x02 | 0x20,
      sensors_present_extended: null,
      sensors_enabled_extended: null,
      sensors_health_extended: null,
      cpu_load_pct: 21.5,
      battery_voltage_v: 16.2,
      battery_current_a: 1.8,
      battery_remaining_pct: 95,
      drop_rate_comm_pct: 0.0,
      errors_comm: 0,
      fresh: true,
    },
    derived: {
      horizontal_residual_m: 0.25,
      gps_ground_speed_mps: 0.2,
      gpos_ground_speed_mps: 0.1,
      local_ground_speed_mps: 0.1,
    },
    ...overrides,
  };
}

function emptyHistoryResponse(
  overrides: Partial<liveApi.LiveHistoryResponse> = {},
): liveApi.LiveHistoryResponse {
  return {
    enabled: true,
    read_only: true,
    connection_state: "CONNECTING",
    session_id: null,
    session_filter: null,
    session_ids_in_buffer: [],
    limit_requested: 180,
    limit_applied: 180,
    max_limit: 500,
    returned_count: 0,
    total_buffered: 0,
    samples: [],
    ...overrides,
  };
}

describe("LiveMonitoringPage & WebSocket Lifecycle", () => {
  afterEach(() => {
    FakeWebSocket.instances = [];
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("handles initial WS status without claiming LIVE, renders telemetry, preserves nulls, and handles STALE & DISCONNECTED", async () => {
    vi.spyOn(liveApi, "fetchLiveStatus").mockResolvedValue(
      makeStatus({ connection_state: "CONNECTING", session_id: null }),
    );
    vi.spyOn(liveApi, "fetchLiveHistory").mockResolvedValue(emptyHistoryResponse());

    render(
      <LiveMonitoringPage
        maxChartPoints={3}
        webSocketFactory={(url) => new FakeWebSocket(url) as unknown as WebSocket}
      />,
    );

    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const ws = FakeWebSocket.instances[0];

    act(() => {
      ws.emitOpen();
      ws.emitEnvelope({
        schema: "navguard.live.ws.v1",
        type: "status",
        timestamp_utc: "2026-12-09T10:30:01Z",
        session_id: null,
        connection_state: "CONNECTING",
        read_only: true,
        status: makeStatus({ connection_state: "CONNECTING", session_id: null }),
      });
    });

    // WS open does NOT falsely mark MAVLink connection LIVE
    expect(screen.getByTestId("live-ws-status")).toHaveTextContent("WS: OPEN");
    expect(screen.getByTestId("live-connection-state")).toHaveTextContent("CONNECTING");
    expect(screen.getByTestId("live-session-id")).toHaveTextContent("NONE");

    // Push partial telemetry with missing IMU/GPS satellites -> stays N/A, never 0
    const partialSnap = makeSnapshot(1, "live-S1", "LIVE", {
      gps: {
        latitude_deg: 47.397971,
        longitude_deg: 8.546163,
        altitude_msl_m: 488.5,
        alt_ellipsoid_m: null,
        fix_type: 3,
        position_valid: true,
        satellites_visible: null,
        hdop: null,
        vdop: null,
        h_acc_m: null,
        v_acc_m: null,
        vel_acc_mps: null,
        velocity_mps: null,
        course_deg: null,
        yaw_deg: null,
        fresh: true,
      },
      imu: {
        accel_x_mps2: null,
        accel_y_mps2: null,
        accel_z_mps2: null,
        gyro_x_rad_s: null,
        gyro_y_rad_s: null,
        gyro_z_rad_s: null,
        mag_x_gauss: null,
        mag_y_gauss: null,
        mag_z_gauss: null,
        fields_updated: null,
        accel_gyro_fresh: false,
        mag_fresh: false,
      },
    });

    act(() => {
      ws.emitEnvelope({
        schema: "navguard.live.ws.v1",
        type: "connection_state",
        timestamp_utc: "2026-12-09T10:30:02Z",
        session_id: "live-S1",
        previous_state: "CONNECTING",
        connection_state: "LIVE",
        read_only: true,
      });
      ws.emitEnvelope({
        schema: "navguard.live.ws.v1",
        type: "telemetry_snapshot",
        timestamp_utc: "2026-12-09T10:30:02Z",
        session_id: "live-S1",
        connection_state: "LIVE",
        read_only: true,
        seq: 1,
        snapshot: partialSnap,
      });
    });

    expect(screen.getByTestId("live-connection-state")).toHaveTextContent("LIVE");
    expect(screen.getByTestId("live-session-id")).toHaveTextContent("live-S1");
    expect(screen.getByText("HB received: YES")).toBeInTheDocument();
    expect(screen.getByTestId("live-ages")).toHaveTextContent("HB 100 ms · Tel 100 ms");
    expect(screen.getByTestId("live-gps-lat")).toHaveTextContent("47.3979710 °");
    expect(screen.getByTestId("live-gps-sats")).toHaveTextContent("N/A");
    expect(screen.getByTestId("live-imu-az")).toHaveTextContent("N/A");
    expect(screen.getByTestId("live-armed-state")).toHaveTextContent("DISARMED · AUTO.LOITER");

    // Push 3 more snapshots with maxChartPoints=3 -> bounded buffer stays capped at 3
    act(() => {
      for (let seq = 2; seq <= 4; seq += 1) {
        ws.emitEnvelope({
          schema: "navguard.live.ws.v1",
          type: "telemetry_snapshot",
          timestamp_utc: `2026-12-09T10:30:0${seq}Z`,
          session_id: "live-S1",
          connection_state: "LIVE",
          read_only: true,
          seq,
          snapshot: makeSnapshot(seq, "live-S1", "LIVE"),
        });
      }
    });
    expect(screen.getByTestId("live-chart-buffer-meta")).toHaveTextContent("Buffer: 3 / 3 samples");
    expect(screen.getByTestId("live-imu-az")).toHaveTextContent("-9.810 m/s²");

    // Enter STALE -> amber warning banner appears while preserving last session ID & frame
    act(() => {
      ws.emitEnvelope({
        schema: "navguard.live.ws.v1",
        type: "connection_state",
        timestamp_utc: "2026-12-09T10:30:08Z",
        session_id: "live-S1",
        previous_state: "LIVE",
        connection_state: "STALE",
        read_only: true,
      });
    });
    expect(screen.getByTestId("live-connection-state")).toHaveTextContent("STALE");
    expect(screen.getByTestId("live-stale-banner")).toBeInTheDocument();
    expect(screen.getByTestId("live-session-id")).toHaveTextContent("live-S1");

    // Enter DISCONNECTED -> clears telemetry values & chart buffer cleanly
    act(() => {
      ws.emitEnvelope({
        schema: "navguard.live.ws.v1",
        type: "connection_state",
        timestamp_utc: "2026-12-09T10:30:12Z",
        session_id: null,
        previous_state: "STALE",
        connection_state: "DISCONNECTED",
        read_only: true,
      });
    });
    expect(screen.getByTestId("live-connection-state")).toHaveTextContent("DISCONNECTED");
    expect(screen.getByTestId("live-session-id")).toHaveTextContent("NONE");
    expect(screen.getByTestId("live-disconnected-banner")).toBeInTheDocument();
    expect(screen.getByTestId("live-gps-lat")).toHaveTextContent("N/A");
    expect(screen.getByTestId("live-imu-az")).toHaveTextContent("N/A");
    expect(screen.getByTestId("live-chart-buffer-meta")).toHaveTextContent("Buffer: 0 / 3 samples");

    // Reconnect as S2 -> rotates visibly, clears old buffer, and shows new telemetry
    act(() => {
      ws.emitEnvelope({
        schema: "navguard.live.ws.v1",
        type: "connection_state",
        timestamp_utc: "2026-12-09T10:30:20Z",
        session_id: "live-S2",
        previous_state: "DISCONNECTED",
        connection_state: "LIVE",
        read_only: true,
      });
      ws.emitEnvelope({
        schema: "navguard.live.ws.v1",
        type: "telemetry_snapshot",
        timestamp_utc: "2026-12-09T10:30:20Z",
        session_id: "live-S2",
        connection_state: "LIVE",
        read_only: true,
        seq: 10,
        snapshot: makeSnapshot(10, "live-S2", "LIVE"),
      });
    });
    expect(screen.getByTestId("live-session-id")).toHaveTextContent("live-S2");
    expect(screen.getByTestId("live-session-rotated-banner")).toHaveTextContent("live-S1");
    expect(screen.getByTestId("live-session-rotated-banner")).toHaveTextContent("live-S2");
    expect(screen.getByTestId("live-chart-buffer-meta")).toHaveTextContent("Buffer: 1 / 3 samples");
  });

  it("handles start/stop controls, port conflict errors, and unmount WebSocket cleanup", async () => {
    vi.spyOn(liveApi, "fetchLiveStatus").mockResolvedValue(
      makeStatus({ receiver_state: "stopped", connection_state: "DISCONNECTED", session_id: null }),
    );
    const startSpy = vi
      .spyOn(liveApi, "startLiveMonitoring")
      .mockRejectedValueOnce(
        new ApiClientError({
          status: 409,
          code: "LIVE_PORT_IN_USE",
          message: "UDP port 14540 is already in use.",
        }),
      )
      .mockResolvedValueOnce(
        makeStatus({ receiver_state: "running", connection_state: "CONNECTING", session_id: null }),
      );
    const stopSpy = vi
      .spyOn(liveApi, "stopLiveMonitoring")
      .mockResolvedValue(
        makeStatus({ receiver_state: "stopped", connection_state: "DISCONNECTED", session_id: null }),
      );

    const { unmount } = render(
      <LiveMonitoringPage
        webSocketFactory={(url) => new FakeWebSocket(url) as unknown as WebSocket}
      />,
    );

    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1));
    const ws = FakeWebSocket.instances[0];
    act(() => ws.emitOpen());

    const startBtn = screen.getByTestId("live-start-button");
    const stopBtn = screen.getByTestId("live-stop-button");
    expect(stopBtn).toBeDisabled();

    // First click hits 409 conflict -> shows error banner
    await userEvent.click(startBtn);
    expect(startSpy).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("live-error-banner")).toHaveTextContent("LIVE_PORT_IN_USE");

    // Second click succeeds -> Stop button enables and WebSocket is not duplicated
    await userEvent.click(startBtn);
    expect(startSpy).toHaveBeenCalledTimes(2);
    expect(FakeWebSocket.instances).toHaveLength(1);
    await waitFor(() => expect(stopBtn).toBeEnabled());

    await userEvent.click(stopBtn);
    expect(stopSpy).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("live-connection-state")).toHaveTextContent("DISCONNECTED");

    // Unmount closes socket cleanly with code 1000
    unmount();
    expect(ws.closeCalls).toHaveLength(1);
    expect(ws.closeCalls[0].code).toBe(1000);
  });

  it("reconnects WebSocket with exponential backoff without duplicate sockets and cleans up on unmount", async () => {
    vi.useFakeTimers();
    vi.spyOn(liveApi, "fetchLiveStatus").mockResolvedValue(
      makeStatus({ receiver_state: "running", connection_state: "CONNECTING" }),
    );

    const { unmount } = render(
      <LiveMonitoringPage
        webSocketFactory={(url) => new FakeWebSocket(url) as unknown as WebSocket}
      />,
    );

    // Flush mount status promise
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(FakeWebSocket.instances).toHaveLength(1);

    const ws1 = FakeWebSocket.instances[0];
    act(() => ws1.emitOpen());
    act(() => ws1.emitClose(1006, "Abnormal closure"));

    expect(screen.getByTestId("live-ws-status")).toHaveTextContent("WS: RETRY #1");

    // Advance 500ms -> single reconnect attempt
    await act(async () => {
      vi.advanceTimersByTime(500);
    });
    expect(FakeWebSocket.instances).toHaveLength(2);

    const ws2 = FakeWebSocket.instances[1];
    act(() => ws2.emitClose(1006, "Still down"));
    expect(screen.getByTestId("live-ws-status")).toHaveTextContent("WS: RETRY #2");

    // 500ms is not enough for 2nd backoff (1000ms)
    await act(async () => {
      vi.advanceTimersByTime(500);
    });
    expect(FakeWebSocket.instances).toHaveLength(2);

    await act(async () => {
      vi.advanceTimersByTime(500);
    });
    expect(FakeWebSocket.instances).toHaveLength(3);

    // Unmounting clears timer and closes cleanly without extra sockets
    unmount();
    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });
    expect(FakeWebSocket.instances).toHaveLength(3);
  });

  it("integrates Live Monitoring as a separate route in AppRoutes without altering Historical Analysis", async () => {
    vi.spyOn(healthApi, "fetchHealth").mockResolvedValue({
      status: "ok",
      service: "NAVGUARD API",
      version: "0.1.0",
      phase: "phase_l3",
      supported_schemas: [],
      detector_versions: {},
      capabilities: {
        live_mavlink_enabled: true,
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
    });
    vi.spyOn(datasetsApi, "listDatasets").mockResolvedValue({
      datasets: [],
      total_count: 0,
      upload_count: 0,
      workspace_count: 0,
    });
    vi.spyOn(liveApi, "fetchLiveStatus").mockResolvedValue(
      makeStatus({ enabled: true, receiver_state: "stopped", connection_state: "DISCONNECTED" }),
    );
    vi.stubGlobal("WebSocket", FakeWebSocket);

    render(
      <MemoryRouter initialEntries={["/live"]}>
        <NavguardProvider>
          <AppRoutes />
        </NavguardProvider>
      </MemoryRouter>,
    );

    await waitFor(() =>
      expect(screen.getByText("LIVE MONITORING / READ-ONLY PX4")).toBeInTheDocument(),
    );
    expect(screen.getByText("LIVE MAVLINK: ENABLED")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Live Monitoring" })).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByText("PX4 SITL Live Telemetry Monitor")).toBeInTheDocument(),
    );
  });
});
