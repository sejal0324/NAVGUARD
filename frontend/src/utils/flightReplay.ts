import { FlightTelemetrySample } from "../api/flight";
import { nedToSceneEulerYxz, nedToScenePosition, Vec3Tuple } from "./flightCoordinates";

export const PLAYBACK_SPEEDS = [0.25, 0.5, 1, 2, 4] as const;
export type PlaybackSpeed = (typeof PLAYBACK_SPEEDS)[number];

/**
 * Maximum inter-sample gap (1.0 s) across which visual position smoothing is permitted.
 * Larger gaps or missing fields snap cleanly without fabricating intermediate motion.
 */
export const MAX_INTERPOLATION_GAP_NS = 1_000_000_000;

/**
 * Threshold (2.0 s) to treat an intra-session sample delta as a notable telemetry gap warning.
 */
export const NOTABLE_GAP_WARNING_NS = 2_000_000_000;

/**
 * Binary-search the greatest sample index i whose recorded timestamp_ns <= targetTimestampNs.
 * Returns 0 if targetTimestampNs <= samples[0].timestamp_ns, or -1 if samples is empty.
 */
export function findSampleIndexAtTimestampNs(
  samples: readonly FlightTelemetrySample[],
  targetTimestampNs: number,
): number {
  if (samples.length === 0) {
    return -1;
  }
  if (targetTimestampNs <= samples[0].timestamp_ns) {
    return 0;
  }
  const lastIdx = samples.length - 1;
  if (targetTimestampNs >= samples[lastIdx].timestamp_ns) {
    return lastIdx;
  }

  let lo = 0;
  let hi = lastIdx;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (samples[mid].timestamp_ns <= targetTimestampNs) {
      lo = mid;
    } else {
      hi = mid - 1;
    }
  }
  return lo;
}

export interface ReplayPoseResolution {
  sampleIndex: number;
  sample: FlightTelemetrySample;
  scenePosition: Vec3Tuple | null;
  sceneEulerYxz: Vec3Tuple | null;
  inGapRegion: boolean;
}

function lerpAngleShortest(a: number, b: number, alpha: number): number {
  let diff = b - a;
  while (diff > Math.PI) diff -= 2 * Math.PI;
  while (diff < -Math.PI) diff += 2 * Math.PI;
  return a + diff * alpha;
}

/**
 * Resolve deterministic drone 3D pose at playheadTimestampNs.
 * Never interpolates across missing values, session changes, or gaps > MAX_INTERPOLATION_GAP_NS.
 */
export function resolveReplayPoseAtTimestampNs(
  samples: readonly FlightTelemetrySample[],
  playheadTimestampNs: number,
): ReplayPoseResolution | null {
  const idx = findSampleIndexAtTimestampNs(samples, playheadTimestampNs);
  if (idx < 0) {
    return null;
  }
  const curr = samples[idx];
  const currPos = nedToScenePosition(curr.north_m, curr.east_m, curr.down_m);
  const currRot = nedToSceneEulerYxz(curr.roll_rad, curr.pitch_rad, curr.yaw_rad);

  if (idx >= samples.length - 1) {
    return {
      sampleIndex: idx,
      sample: curr,
      scenePosition: currPos,
      sceneEulerYxz: currRot,
      inGapRegion: false,
    };
  }

  const next = samples[idx + 1];
  const dtNs = next.timestamp_ns - curr.timestamp_ns;
  const sameSession = next.session_id === curr.session_id;
  const inGapRegion = !sameSession || dtNs < 0 || dtNs > NOTABLE_GAP_WARNING_NS;

  if (!sameSession || dtNs <= 0 || dtNs > MAX_INTERPOLATION_GAP_NS) {
    return {
      sampleIndex: idx,
      sample: curr,
      scenePosition: currPos,
      sceneEulerYxz: currRot,
      inGapRegion,
    };
  }

  const rawAlpha = (playheadTimestampNs - curr.timestamp_ns) / dtNs;
  const alpha = Math.max(0, Math.min(1, rawAlpha));

  const nextPos = nedToScenePosition(next.north_m, next.east_m, next.down_m);
  let blendedPos = currPos;
  if (currPos && nextPos) {
    blendedPos = [
      currPos[0] + (nextPos[0] - currPos[0]) * alpha,
      currPos[1] + (nextPos[1] - currPos[1]) * alpha,
      currPos[2] + (nextPos[2] - currPos[2]) * alpha,
    ];
  }

  let blendedRot = currRot;
  if (
    curr.roll_rad !== null &&
    curr.pitch_rad !== null &&
    curr.yaw_rad !== null &&
    next.roll_rad !== null &&
    next.pitch_rad !== null &&
    next.yaw_rad !== null
  ) {
    const r = lerpAngleShortest(curr.roll_rad, next.roll_rad, alpha);
    const p = lerpAngleShortest(curr.pitch_rad, next.pitch_rad, alpha);
    const y = lerpAngleShortest(curr.yaw_rad, next.yaw_rad, alpha);
    blendedRot = nedToSceneEulerYxz(r, p, y);
  }

  return {
    sampleIndex: idx,
    sample: curr,
    scenePosition: blendedPos,
    sceneEulerYxz: blendedRot,
    inGapRegion: false,
  };
}

export interface AdvancePlaybackResult {
  nextTimestampNs: number;
  reachedEnd: boolean;
}

/**
 * Advance recorded-timestamp playhead deterministically for a wall-clock frame delta.
 * Stops cleanly at endTimestampNs instead of looping or overshooting.
 */
export function advancePlaybackTimestamp(
  currentTimestampNs: number,
  startTimestampNs: number,
  endTimestampNs: number,
  wallDeltaMs: number,
  speed: PlaybackSpeed,
): AdvancePlaybackResult {
  if (endTimestampNs <= startTimestampNs) {
    return { nextTimestampNs: startTimestampNs, reachedEnd: true };
  }
  const safeWallMs = Math.max(0, Math.min(wallDeltaMs, 250));
  const advanceNs = safeWallMs * 1_000_000 * speed;
  const candidate = currentTimestampNs + advanceNs;
  if (candidate >= endTimestampNs) {
    return { nextTimestampNs: endTimestampNs, reachedEnd: true };
  }
  if (candidate <= startTimestampNs) {
    return { nextTimestampNs: startTimestampNs, reachedEnd: false };
  }
  return { nextTimestampNs: candidate, reachedEnd: false };
}

/**
 * Split a session's valid 3D trajectory into contiguous polylines, breaking wherever
 * local NED coordinates are unavailable or inter-sample gaps exceed MAX_INTERPOLATION_GAP_NS.
 */
export function buildContiguousTrajectorySegments(
  samples: readonly FlightTelemetrySample[],
): Vec3Tuple[][] {
  const segments: Vec3Tuple[][] = [];
  let current: Vec3Tuple[] = [];
  let prevSample: FlightTelemetrySample | null = null;

  for (const s of samples) {
    const pt = nedToScenePosition(s.north_m, s.east_m, s.down_m);
    const gapBreak =
      prevSample !== null &&
      (s.session_id !== prevSample.session_id ||
        s.timestamp_ns < prevSample.timestamp_ns ||
        s.timestamp_ns - prevSample.timestamp_ns > NOTABLE_GAP_WARNING_NS);

    if (pt === null || gapBreak) {
      if (current.length > 0) {
        segments.push(current);
        current = [];
      }
    }

    if (pt !== null) {
      current.push(pt);
    }
    prevSample = s;
  }

  if (current.length > 0) {
    segments.push(current);
  }
  return segments;
}

export interface ChartDecimationPoint {
  sampleIndex: number;
  relativeTimeS: number;
  altitudeM: number | null;
  groundSpeedMps: number | null;
  rollDeg: number | null;
  pitchDeg: number | null;
  horizontalResidualM: number | null;
}

export function decimateSamplesForCharts(
  samples: readonly FlightTelemetrySample[],
  maxPoints = 900,
): ChartDecimationPoint[] {
  if (samples.length === 0) return [];
  const step = Math.max(1, Math.ceil(samples.length / maxPoints));
  const out: ChartDecimationPoint[] = [];
  for (let i = 0; i < samples.length; i += step) {
    const s = samples[i];
    out.push({
      sampleIndex: s.sample_index,
      relativeTimeS: Number(s.relative_time_s.toFixed(3)),
      altitudeM: s.altitude_m,
      groundSpeedMps: s.ground_speed_mps,
      rollDeg: s.roll_rad !== null ? Number(((s.roll_rad * 180) / Math.PI).toFixed(3)) : null,
      pitchDeg: s.pitch_rad !== null ? Number(((s.pitch_rad * 180) / Math.PI).toFixed(3)) : null,
      horizontalResidualM: s.horizontal_residual_m,
    });
  }
  const last = samples[samples.length - 1];
  if (out[out.length - 1]?.sampleIndex !== last.sample_index) {
    out.push({
      sampleIndex: last.sample_index,
      relativeTimeS: Number(last.relative_time_s.toFixed(3)),
      altitudeM: last.altitude_m,
      groundSpeedMps: last.ground_speed_mps,
      rollDeg: last.roll_rad !== null ? Number(((last.roll_rad * 180) / Math.PI).toFixed(3)) : null,
      pitchDeg: last.pitch_rad !== null ? Number(((last.pitch_rad * 180) / Math.PI).toFixed(3)) : null,
      horizontalResidualM: last.horizontal_residual_m,
    });
  }
  return out;
}
