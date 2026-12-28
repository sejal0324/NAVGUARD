import { describe, expect, it } from "vitest";

import { LiveTelemetrySnapshot } from "../api/live";
import {
  appendBoundedChartPoint,
  decodeSysStatusSensors,
  formatLiveNumber,
  formatPx4Mode,
  seedChartBufferFromHistory,
} from "./liveTelemetry";

function makeSnapshot(
  seq: number,
  sessionId: string | null,
  state: LiveTelemetrySnapshot["connection_state"] = "LIVE",
  overrides: Partial<LiveTelemetrySnapshot> = {},
): LiveTelemetrySnapshot {
  return {
    schema: "navguard.live.v1",
    seq,
    session_id: sessionId,
    connection_state: state,
    read_only: true,
    published_at_utc: `2026-12-09T10:30:${String(seq % 60).padStart(2, "0")}.0Z`,
    published_mono_ns: 1_000_000_000 + seq * 100_000_000,
    source: {
      src_system: 1,
      src_component: 1,
      autopilot: 12,
      vehicle_type: 2,
      mavlink_version: 3,
    },
    freshness: {
      last_msg_utc: "2026-12-09T10:30:00Z",
      last_msg_mono_ns: 1_000_000_000,
      last_heartbeat_mono_ns: 1_000_000_000,
      onboard_time_usec: 1000,
      onboard_time_usec_domain: "boot_us",
      onboard_time_boot_ms: 1,
      stream_ages_ms: {},
      is_stale: state === "STALE",
    },
    vehicle: {
      armed: false,
      base_mode: 209,
      custom_mode: 196608,
      px4_main_mode: 4,
      px4_sub_mode: 3,
      system_status: 4,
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
      velocity_mps: 1.25,
      course_deg: 90.0,
      yaw_deg: null,
      fresh: true,
    },
    global_position: {
      latitude_deg: 47.397971,
      longitude_deg: 8.546163,
      altitude_msl_m: 488.5,
      relative_alt_m: 1.5 + seq * 0.1,
      vx_mps: 1.0,
      vy_mps: 0.0,
      vz_mps: 0.0,
      heading_deg: 90.0,
      fresh: true,
    },
    local_position: {
      north_m: 0.0,
      east_m: 0.0,
      down_m: -1.5,
      vx_mps: 1.0,
      vy_mps: 0.0,
      vz_mps: 0.0,
      fresh: true,
    },
    attitude: {
      roll_rad: 0.05,
      pitch_rad: -0.02,
      yaw_rad: 1.57,
      roll_speed_rad_s: 0.0,
      pitch_speed_rad_s: 0.0,
      yaw_speed_rad_s: 0.0,
      fresh: true,
    },
    imu: {
      accel_x_mps2: 0.1,
      accel_y_mps2: -0.1,
      accel_z_mps2: -9.81,
      gyro_x_rad_s: 0.001,
      gyro_y_rad_s: -0.002,
      gyro_z_rad_s: 0.003,
      mag_x_gauss: 0.21,
      mag_y_gauss: 0.01,
      mag_z_gauss: 0.42,
      fields_updated: 4095,
      accel_gyro_fresh: true,
      mag_fresh: true,
    },
    barometer: {
      abs_pressure_hpa: 955.2,
      diff_pressure_hpa: null,
      pressure_alt_m: 488.4,
      temperature_c: 24.5,
      baro_fresh: true,
    },
    estimator: {
      flags: 519,
      decoded_flags: { tilt_align: true, gps: true },
      vel_ratio: 0.02,
      pos_horiz_ratio: 0.01,
      pos_vert_ratio: 0.01,
      mag_ratio: 0.03,
      hagl_ratio: null,
      tas_ratio: null,
      pos_horiz_accuracy_m: 0.4,
      pos_vert_accuracy_m: 0.7,
      fresh: true,
    },
    sys_status: {
      sensors_present: 0x01 | 0x02 | 0x20,
      sensors_enabled: 0x01 | 0x02 | 0x20,
      sensors_health: 0x01 | 0x02,
      sensors_present_extended: null,
      sensors_enabled_extended: null,
      sensors_health_extended: null,
      cpu_load_pct: 25.4,
      battery_voltage_v: 16.1,
      battery_current_a: 2.3,
      battery_remaining_pct: 94,
      drop_rate_comm_pct: 0.0,
      errors_comm: 0,
      fresh: true,
    },
    derived: {
      horizontal_residual_m: 0.42,
      gps_ground_speed_mps: 1.25,
      gpos_ground_speed_mps: 1.0,
      local_ground_speed_mps: 1.0,
    },
    ...overrides,
  };
}

describe("liveTelemetry utilities", () => {
  it("enforces bounded chart buffer and clears points on session rotation", () => {
    let buffer = [] as ReturnType<typeof appendBoundedChartPoint>;
    for (let i = 1; i <= 10; i += 1) {
      buffer = appendBoundedChartPoint(buffer, makeSnapshot(i, "S1", "LIVE"), 4);
    }
    expect(buffer).toHaveLength(4);
    expect(buffer.map((p) => p.seq)).toEqual([7, 8, 9, 10]);

    // Deduplicate identical seq
    buffer = appendBoundedChartPoint(buffer, makeSnapshot(10, "S1", "LIVE"), 4);
    expect(buffer).toHaveLength(4);

    // Ignore STALE or DISCONNECTED snapshots without polluting buffer
    buffer = appendBoundedChartPoint(buffer, makeSnapshot(11, "S1", "STALE"), 4);
    expect(buffer).toHaveLength(4);

    // Session rotation resets buffer to new session only
    buffer = appendBoundedChartPoint(buffer, makeSnapshot(12, "S2", "LIVE"), 4);
    expect(buffer).toHaveLength(1);
    expect(buffer[0].sessionId).toBe("S2");
    expect(buffer[0].seq).toBe(12);
  });

  it("seeds bounded chart history strictly for active session", () => {
    const samples = [
      makeSnapshot(1, "S1", "LIVE"),
      makeSnapshot(2, "S1", "DISCONNECTED"),
      makeSnapshot(3, "S2", "LIVE"),
      makeSnapshot(4, "S2", "LIVE"),
      makeSnapshot(5, "S2", "LIVE"),
    ];
    const seeded = seedChartBufferFromHistory(samples, "S2", 2);
    expect(seeded.map((p) => p.seq)).toEqual([4, 5]);
    expect(seeded.every((p) => p.sessionId === "S2")).toBe(true);
    expect(seedChartBufferFromHistory(samples, null, 2)).toEqual([]);
  });

  it("preserves null telemetry as N/A and decodes PX4 mode and sensor health bitmasks", () => {
    expect(formatLiveNumber(null, 2, "m")).toBe("N/A");
    expect(formatLiveNumber(undefined, 2, "m")).toBe("N/A");
    expect(formatLiveNumber(Number.NaN, 2, "m")).toBe("N/A");
    expect(formatLiveNumber(0, 2, "m")).toBe("0.00 m");

    expect(formatPx4Mode(4, 3)).toBe("AUTO.LOITER");
    expect(formatPx4Mode(null, null)).toBe("N/A");

    const rows = decodeSysStatusSensors({
      sensors_present: 0x01 | 0x02 | 0x20,
      sensors_enabled: 0x01 | 0x20,
      sensors_health: 0x01,
      sensors_present_extended: null,
      sensors_enabled_extended: null,
      sensors_health_extended: null,
      cpu_load_pct: null,
      battery_voltage_v: null,
      battery_current_a: null,
      battery_remaining_pct: null,
      drop_rate_comm_pct: null,
      errors_comm: null,
      fresh: true,
    });
    const byLabel = Object.fromEntries(rows.map((r) => [r.label, r.status]));
    expect(byLabel["3D Gyro"]).toBe("HEALTHY");
    expect(byLabel["3D Accel"]).toBe("DISABLED");
    expect(byLabel["GPS Receiver"]).toBe("UNHEALTHY");
    expect(byLabel["3D Mag"]).toBe("NOT_PRESENT");
  });
});
