import { describe, expect, it } from "vitest";

import { FlightTelemetrySample } from "../api/flight";
import {
  advancePlaybackTimestamp,
  buildContiguousTrajectorySegments,
  findSampleIndexAtTimestampNs,
  resolveReplayPoseAtTimestampNs,
} from "./flightReplay";

function makeSample(
  idx: number,
  timestampNs: number,
  overrides: Partial<FlightTelemetrySample> = {},
): FlightTelemetrySample {
  return {
    sample_index: idx,
    session_id: 0,
    timestamp_ns: timestampNs,
    relative_time_s: (timestampNs - 1_000_000_000) / 1e9,
    received_at_utc: null,
    src_system: 1,
    src_component: 1,
    north_m: idx * 2,
    east_m: idx * 3,
    down_m: -5,
    altitude_m: 5,
    roll_rad: 0.1,
    pitch_rad: 0.05,
    yaw_rad: 0.5,
    latitude_deg: 47.3977,
    longitude_deg: 8.5455,
    ground_speed_mps: 3.0,
    vertical_speed_mps: 0.0,
    gps_fix_type: 3,
    satellites_visible: 10,
    horizontal_residual_m: 0.4,
    ...overrides,
  };
}

describe("flightReplay", () => {
  it("handles irregular telemetry intervals deterministically via recorded timestamp lookup", () => {
    const samples = [
      makeSample(0, 1_000_000_000),
      makeSample(1, 1_040_000_000), // 40ms
      makeSample(2, 1_290_000_000), // 250ms irregular interval
      makeSample(3, 1_320_000_000), // 30ms
    ];
    expect(findSampleIndexAtTimestampNs(samples, 900_000_000)).toBe(0);
    expect(findSampleIndexAtTimestampNs(samples, 1_040_000_000)).toBe(1);
    expect(findSampleIndexAtTimestampNs(samples, 1_200_000_000)).toBe(1);
    expect(findSampleIndexAtTimestampNs(samples, 1_310_000_000)).toBe(2);
    expect(findSampleIndexAtTimestampNs(samples, 5_000_000_000)).toBe(3);
  });

  it("advances playback by speed factor and stops cleanly at session boundary", () => {
    const step2x = advancePlaybackTimestamp(
      1_000_000_000,
      1_000_000_000,
      2_000_000_000,
      100,
      2,
    );
    expect(step2x.reachedEnd).toBe(false);
    expect(step2x.nextTimestampNs).toBe(1_200_000_000);

    const stopEnd = advancePlaybackTimestamp(
      1_900_000_000,
      1_000_000_000,
      2_000_000_000,
      100,
      4,
    );
    expect(stopEnd.reachedEnd).toBe(true);
    expect(stopEnd.nextTimestampNs).toBe(2_000_000_000);
  });

  it("never interpolates across large gaps, missing orientation, or session discontinuities", () => {
    const gapped = [
      makeSample(0, 1_000_000_000, { north_m: 0, east_m: 0, down_m: -5 }),
      makeSample(1, 4_500_000_000, { north_m: 100, east_m: 100, down_m: -20 }), // 3.5s gap > threshold
    ];
    const mid = resolveReplayPoseAtTimestampNs(gapped, 2_500_000_000)!;
    expect(mid.inGapRegion).toBe(true);
    // Snaps strictly to sample 0 without interpolating to 100m
    expect(mid.scenePosition).toEqual([0, 5, 0]);

    const segments = buildContiguousTrajectorySegments([
      makeSample(0, 1_000_000_000, { north_m: 0, east_m: 0, down_m: -2 }),
      makeSample(1, 1_100_000_000, { north_m: 1, east_m: 1, down_m: -2 }),
      makeSample(2, 4_500_000_000, { north_m: 20, east_m: 20, down_m: -5 }),
      makeSample(3, 4_600_000_000, { north_m: null, east_m: null, down_m: null }),
    ]);
    expect(segments).toHaveLength(2);
    expect(segments[0]).toHaveLength(2);
    expect(segments[1]).toHaveLength(1);
  });
});
