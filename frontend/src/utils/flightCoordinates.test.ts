import { describe, expect, it } from "vitest";

import {
  computeSceneBounds,
  nedToSceneEulerYxz,
  nedToScenePosition,
  radToDeg,
} from "./flightCoordinates";

describe("flightCoordinates", () => {
  it("maps PX4 local NED (N, E, D) to right-handed Three.js Y-up (E, -D, -N)", () => {
    expect(nedToScenePosition(15, 25, -10)).toEqual([25, 10, -15]);
    // Higher negative Down increases scene Y upward
    const low = nedToScenePosition(0, 0, -2)!;
    const high = nedToScenePosition(0, 0, -12)!;
    expect(high[1]).toBeGreaterThan(low[1]);
  });

  it("never fills missing or non-finite NED components with zero", () => {
    expect(nedToScenePosition(null, 1, -2)).toBeNull();
    expect(nedToScenePosition(1, undefined, -2)).toBeNull();
    expect(nedToScenePosition(1, 2, Number.NaN)).toBeNull();
    expect(nedToScenePosition(1, Number.POSITIVE_INFINITY, -2)).toBeNull();
  });

  it("maps PX4 NED attitude (roll, pitch, yaw) to intrinsic YXZ Euler and preserves missing nulls", () => {
    expect(nedToSceneEulerYxz(0.1, -0.2, Math.PI / 2)).toEqual([
      -0.2,
      -Math.PI / 2,
      -0.1,
    ]);
    expect(nedToSceneEulerYxz(0.1, null, 0.5)).toBeNull();
    expect(nedToSceneEulerYxz(0.1, 0.2, Number.NaN)).toBeNull();
  });

  it("converts radians to degrees safely and computes scene bounds", () => {
    expect(radToDeg(Math.PI)).toBeCloseTo(180);
    expect(radToDeg(null)).toBeNull();

    const bounds = computeSceneBounds([
      [0, 0, 0],
      [10, 8, -20],
    ]);
    expect(bounds.center).toEqual([5, 4, -10]);
    expect(bounds.minY).toBe(0);
    expect(bounds.maxY).toBe(8);
    expect(bounds.radius).toBeGreaterThan(8);
  });
});
