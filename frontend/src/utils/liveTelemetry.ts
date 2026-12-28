/** Formatting, MAVLink enum decoders, and bounded chart-buffer utilities for Live Monitoring. */

import { LiveSysStatusInfo, LiveTelemetrySnapshot } from "../api/live";
import { radToDeg } from "./flightCoordinates";

export const MAX_LIVE_CHART_POINTS = 180;

export interface LiveChartPoint {
  seq: number;
  sessionId: string;
  publishedAtUtc: string;
  publishedMonoNs: number;
  timeLabel: string;
  relativeS: number;

  // Altitude traces (m)
  relativeAltM: number | null;
  localAltUpM: number | null;
  gpsAltMslM: number | null;
  baroPressureAltM: number | null;

  // Attitude (deg)
  rollDeg: number | null;
  pitchDeg: number | null;
  yawDeg: number | null;

  // IMU (m/s^2 & rad/s)
  accelXMps2: number | null;
  accelYMps2: number | null;
  accelZMps2: number | null;
  gyroXRads: number | null;
  gyroYRads: number | null;
  gyroZRads: number | null;

  // GPS & fused navigation
  gpsGroundSpeedMps: number | null;
  gposGroundSpeedMps: number | null;
  horizontalResidualM: number | null;
  satellitesVisible: number | null;
}

export interface SensorBitHealthRow {
  bit: number;
  label: string;
  present: boolean;
  enabled: boolean;
  healthy: boolean;
  status: "NOT_PRESENT" | "HEALTHY" | "UNHEALTHY" | "DISABLED";
}

function finiteOrNull(value: number | null | undefined): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export function formatUtcShortTime(utcIso: string | null | undefined): string {
  if (!utcIso) return "N/A";
  const match = utcIso.match(/T(\d{2}:\d{2}:\d{2}(?:\.\d)?)/);
  if (match) {
    return `${match[1]}Z`;
  }
  return utcIso;
}

export function formatLiveNumber(
  value: number | null | undefined,
  digits = 2,
  unit = "",
): string {
  const num = finiteOrNull(value);
  if (num === null) {
    return "N/A";
  }
  const rendered = num.toFixed(digits);
  return unit ? `${rendered} ${unit}` : rendered;
}

export function formatLiveInteger(
  value: number | null | undefined,
  unit = "",
): string {
  const num = finiteOrNull(value);
  if (num === null) {
    return "N/A";
  }
  const rendered = String(Math.round(num));
  return unit ? `${rendered} ${unit}` : rendered;
}

export function formatAngleDegRad(rad: number | null | undefined): string {
  const num = finiteOrNull(rad);
  if (num === null) {
    return "N/A";
  }
  const deg = radToDeg(num);
  return deg === null ? "N/A" : `${deg.toFixed(2)}° (${num.toFixed(3)} rad)`;
}

export function formatAgeMs(ageMs: number | null | undefined): string {
  const num = finiteOrNull(ageMs);
  if (num === null) {
    return "N/A";
  }
  if (num >= 1000) {
    return `${(num / 1000).toFixed(2)} s`;
  }
  return `${num.toFixed(0)} ms`;
}

export function formatGpsFixType(fixType: number | null | undefined): string {
  if (fixType === null || fixType === undefined || !Number.isFinite(fixType)) {
    return "N/A";
  }
  const labels: Record<number, string> = {
    0: "No GPS (0)",
    1: "No Fix (1)",
    2: "2D Fix (2)",
    3: "3D Fix (3)",
    4: "DGPS (4)",
    5: "RTK Float (5)",
    6: "RTK Fixed (6)",
  };
  return labels[fixType] ?? `Type ${fixType}`;
}

export function formatMavAutopilot(autopilot: number | null | undefined): string {
  if (autopilot === null || autopilot === undefined || !Number.isFinite(autopilot)) {
    return "N/A";
  }
  const map: Record<number, string> = {
    0: "Generic (0)",
    3: "ArduPilotMega (3)",
    12: "PX4 Autopilot (12)",
  };
  return map[autopilot] ?? `Autopilot (${autopilot})`;
}

export function formatMavType(vehicleType: number | null | undefined): string {
  if (vehicleType === null || vehicleType === undefined || !Number.isFinite(vehicleType)) {
    return "N/A";
  }
  const map: Record<number, string> = {
    0: "Generic (0)",
    1: "Fixed Wing (1)",
    2: "Quadrotor (2)",
    13: "Hexarotor (13)",
    14: "Octorotor (14)",
    22: "VTOL Tailsitter (22)",
  };
  return map[vehicleType] ?? `MAV_TYPE (${vehicleType})`;
}

export function formatPx4Mode(
  mainMode: number | null | undefined,
  subMode: number | null | undefined,
): string {
  if (mainMode === null || mainMode === undefined || !Number.isFinite(mainMode)) {
    return "N/A";
  }
  const mainMap: Record<number, string> = {
    1: "MANUAL",
    2: "ALTCTL",
    3: "POSCTL",
    4: "AUTO",
    5: "ACRO",
    6: "OFFBOARD",
    7: "STABILIZED",
    8: "RATTITUDE",
  };
  const autoSubMap: Record<number, string> = {
    1: "READY",
    2: "TAKEOFF",
    3: "LOITER",
    4: "MISSION",
    5: "RTL",
    6: "LAND",
    8: "FOLLOW",
    9: "PRECLAND",
  };
  const mainLabel = mainMap[mainMode] ?? `MAIN_${mainMode}`;
  if (mainMode === 4 && subMode !== null && subMode !== undefined) {
    return `${mainLabel}.${autoSubMap[subMode] ?? `SUB_${subMode}`}`;
  }
  if (subMode !== null && subMode !== undefined && subMode !== 0) {
    return `${mainLabel} (sub ${subMode})`;
  }
  return mainLabel;
}

export function formatLandedState(landedState: number | null | undefined): string {
  if (landedState === null || landedState === undefined || !Number.isFinite(landedState)) {
    return "N/A";
  }
  const map: Record<number, string> = {
    0: "Undefined (0)",
    1: "On Ground (1)",
    2: "In Air (2)",
    3: "Takeoff (3)",
    4: "Landing (4)",
  };
  return map[landedState] ?? `State (${landedState})`;
}

const KEY_SYS_STATUS_SENSORS: ReadonlyArray<{ bit: number; label: string }> = [
  { bit: 0x01, label: "3D Gyro" },
  { bit: 0x02, label: "3D Accel" },
  { bit: 0x04, label: "3D Mag" },
  { bit: 0x08, label: "Barometer (Abs Press)" },
  { bit: 0x20, label: "GPS Receiver" },
  { bit: 0x2000, label: "Attitude Stabilization" },
  { bit: 0x4000, label: "Yaw Position" },
  { bit: 0x8000, label: "Z / Altitude Control" },
  { bit: 0x10000, label: "XY Position Control" },
  { bit: 0x20000, label: "Motor Outputs" },
  { bit: 0x200000, label: "AHRS / Estimator" },
  { bit: 0x1000000, label: "Geofence" },
  { bit: 0x10000000, label: "Pre-Arm Check" },
];

export function decodeSysStatusSensors(
  sysStatus: LiveSysStatusInfo | null | undefined,
): SensorBitHealthRow[] {
  if (
    !sysStatus ||
    sysStatus.sensors_present === null ||
    sysStatus.sensors_enabled === null ||
    sysStatus.sensors_health === null
  ) {
    return [];
  }
  const presentMask = sysStatus.sensors_present;
  const enabledMask = sysStatus.sensors_enabled;
  const healthMask = sysStatus.sensors_health;

  return KEY_SYS_STATUS_SENSORS.map(({ bit, label }) => {
    const present = (presentMask & bit) !== 0;
    const enabled = (enabledMask & bit) !== 0;
    const healthy = (healthMask & bit) !== 0;
    let status: SensorBitHealthRow["status"] = "NOT_PRESENT";
    if (present) {
      if (!enabled) {
        status = "DISABLED";
      } else {
        status = healthy ? "HEALTHY" : "UNHEALTHY";
      }
    }
    return { bit, label, present, enabled, healthy, status };
  });
}

export function snapshotToChartPoint(
  snapshot: LiveTelemetrySnapshot,
  originMonoNs: number,
): LiveChartPoint | null {
  if (!snapshot.session_id) {
    return null;
  }
  const relativeS = Math.max(0, (snapshot.published_mono_ns - originMonoNs) / 1_000_000_000);
  const localAltUpM =
    finiteOrNull(snapshot.local_position.down_m) !== null
      ? -(snapshot.local_position.down_m as number)
      : null;

  return {
    seq: snapshot.seq,
    sessionId: snapshot.session_id,
    publishedAtUtc: snapshot.published_at_utc,
    publishedMonoNs: snapshot.published_mono_ns,
    timeLabel: formatUtcShortTime(snapshot.published_at_utc),
    relativeS,
    relativeAltM: finiteOrNull(snapshot.global_position.relative_alt_m),
    localAltUpM,
    gpsAltMslM: finiteOrNull(snapshot.gps.altitude_msl_m),
    baroPressureAltM: finiteOrNull(snapshot.barometer.pressure_alt_m),
    rollDeg: radToDeg(snapshot.attitude.roll_rad),
    pitchDeg: radToDeg(snapshot.attitude.pitch_rad),
    yawDeg: radToDeg(snapshot.attitude.yaw_rad),
    accelXMps2: finiteOrNull(snapshot.imu.accel_x_mps2),
    accelYMps2: finiteOrNull(snapshot.imu.accel_y_mps2),
    accelZMps2: finiteOrNull(snapshot.imu.accel_z_mps2),
    gyroXRads: finiteOrNull(snapshot.imu.gyro_x_rad_s),
    gyroYRads: finiteOrNull(snapshot.imu.gyro_y_rad_s),
    gyroZRads: finiteOrNull(snapshot.imu.gyro_z_rad_s),
    gpsGroundSpeedMps:
      finiteOrNull(snapshot.derived.gps_ground_speed_mps) ??
      finiteOrNull(snapshot.gps.velocity_mps),
    gposGroundSpeedMps: finiteOrNull(snapshot.derived.gpos_ground_speed_mps),
    horizontalResidualM: finiteOrNull(snapshot.derived.horizontal_residual_m),
    satellitesVisible: finiteOrNull(snapshot.gps.satellites_visible),
  };
}

export function appendBoundedChartPoint(
  currentBuffer: readonly LiveChartPoint[],
  snapshot: LiveTelemetrySnapshot,
  maxPoints = MAX_LIVE_CHART_POINTS,
): LiveChartPoint[] {
  if (snapshot.connection_state !== "LIVE" || !snapshot.session_id) {
    return currentBuffer as LiveChartPoint[];
  }

  const sameSession =
    currentBuffer.length > 0 && currentBuffer[0].sessionId === snapshot.session_id;
  const baseBuffer = sameSession ? currentBuffer : [];
  if (baseBuffer.some((p) => p.seq === snapshot.seq)) {
    return baseBuffer as LiveChartPoint[];
  }

  const originMonoNs =
    baseBuffer.length > 0 ? baseBuffer[0].publishedMonoNs : snapshot.published_mono_ns;
  const point = snapshotToChartPoint(snapshot, originMonoNs);
  if (!point) {
    return baseBuffer as LiveChartPoint[];
  }

  const next = [...baseBuffer, point];
  if (next.length > maxPoints) {
    return next.slice(next.length - maxPoints);
  }
  return next;
}

export function seedChartBufferFromHistory(
  samples: readonly LiveTelemetrySnapshot[],
  activeSessionId: string | null,
  maxPoints = MAX_LIVE_CHART_POINTS,
): LiveChartPoint[] {
  if (!activeSessionId || samples.length === 0) {
    return [];
  }
  let buffer: LiveChartPoint[] = [];
  for (const sample of samples) {
    if (sample.session_id === activeSessionId && sample.connection_state === "LIVE") {
      buffer = appendBoundedChartPoint(buffer, sample, maxPoints);
    }
  }
  return buffer;
}
