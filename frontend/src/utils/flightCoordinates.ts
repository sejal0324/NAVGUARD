import { FlightTelemetrySample } from "../api/flight";

export type Vec3Tuple = [number, number, number];

/**
 * Transform PX4 local NED coordinates (meters) into Three.js Y-up right-handed scene space:
 * - sceneX = +eastM  (East)
 * - sceneY = -downM  (Altitude upward)
 * - sceneZ = -northM (North along -Z)
 *
 * Returns null if any required component is missing or non-finite.
 */
export function nedToScenePosition(
  northM: number | null | undefined,
  eastM: number | null | undefined,
  downM: number | null | undefined,
): Vec3Tuple | null {
  if (
    northM === null ||
    northM === undefined ||
    eastM === null ||
    eastM === undefined ||
    downM === null ||
    downM === undefined
  ) {
    return null;
  }
  if (!Number.isFinite(northM) || !Number.isFinite(eastM) || !Number.isFinite(downM)) {
    return null;
  }
  const cleanZero = (v: number) => (v === 0 ? 0 : v);
  return [cleanZero(eastM), cleanZero(-downM), cleanZero(-northM)];
}

/**
 * Transform PX4 NED Tait-Bryan angles (roll, pitch, yaw in radians) into
 * Three.js intrinsic 'YXZ' Euler angles [x=pitchRad, y=-yawRad, z=-rollRad]
 * for a model whose forward nose faces -Z_local, right side +X_local, and up +Y_local.
 *
 * Returns null if any orientation angle is missing or non-finite.
 */
export function nedToSceneEulerYxz(
  rollRad: number | null | undefined,
  pitchRad: number | null | undefined,
  yawRad: number | null | undefined,
): Vec3Tuple | null {
  if (
    rollRad === null ||
    rollRad === undefined ||
    pitchRad === null ||
    pitchRad === undefined ||
    yawRad === null ||
    yawRad === undefined
  ) {
    return null;
  }
  if (!Number.isFinite(rollRad) || !Number.isFinite(pitchRad) || !Number.isFinite(yawRad)) {
    return null;
  }
  const cleanZero = (v: number) => (v === 0 ? 0 : v);
  return [cleanZero(pitchRad), cleanZero(-yawRad), cleanZero(-rollRad)];
}

export function sampleToScenePosition(
  sample: Pick<FlightTelemetrySample, "north_m" | "east_m" | "down_m">,
): Vec3Tuple | null {
  return nedToScenePosition(sample.north_m, sample.east_m, sample.down_m);
}

export function sampleToSceneEulerYxz(
  sample: Pick<FlightTelemetrySample, "roll_rad" | "pitch_rad" | "yaw_rad">,
): Vec3Tuple | null {
  return nedToSceneEulerYxz(sample.roll_rad, sample.pitch_rad, sample.yaw_rad);
}

export function radToDeg(rad: number | null | undefined): number | null {
  if (rad === null || rad === undefined || !Number.isFinite(rad)) {
    return null;
  }
  return (rad * 180) / Math.PI;
}

export interface SceneBounds {
  center: Vec3Tuple;
  radius: number;
  minY: number;
  maxY: number;
}

export function computeSceneBounds(points: readonly Vec3Tuple[]): SceneBounds {
  if (points.length === 0) {
    return { center: [0, 2, 0], radius: 15, minY: 0, maxY: 5 };
  }
  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  let minZ = Infinity;
  let maxZ = -Infinity;
  for (const [x, y, z] of points) {
    if (x < minX) minX = x;
    if (x > maxX) maxX = x;
    if (y < minY) minY = y;
    if (y > maxY) maxY = y;
    if (z < minZ) minZ = z;
    if (z > maxZ) maxZ = z;
  }
  const cx = (minX + maxX) / 2;
  const cy = (minY + maxY) / 2;
  const cz = (minZ + maxZ) / 2;
  const dx = maxX - minX;
  const dy = maxY - minY;
  const dz = maxZ - minZ;
  const radius = Math.max(8, Math.hypot(dx, dy, dz) / 2);
  return { center: [cx, cy, cz], radius, minY, maxY };
}
