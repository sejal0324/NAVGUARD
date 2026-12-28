import { describe, expect, it } from "vitest";

import { FlightTelemetrySample } from "../api/flight";
import {
  findOverlappingEventsAtTimestamp,
  matchEventToSessionReplayFrame,
  normalizeM341Event,
  normalizeM38Diagnostic,
  normalizeM38Event,
} from "./anomalyLinks";

function sampleAt(
  index: number,
  sessionId: number,
  timestampNs: number,
): FlightTelemetrySample {
  return {
    sample_index: index,
    session_id: sessionId,
    timestamp_ns: timestampNs,
    relative_time_s: (timestampNs - 1_000_000_000) / 1e9,
    received_at_utc: null,
    src_system: 1,
    src_component: 1,
    north_m: index * 1.5,
    east_m: index * 2.0,
    down_m: -5.0,
    altitude_m: 5.0,
    roll_rad: 0.05,
    pitch_rad: -0.02,
    yaw_rad: 0.4,
    latitude_deg: 47.3979,
    longitude_deg: 8.5461,
    ground_speed_mps: 2.5,
    vertical_speed_mps: 0.0,
    gps_fix_type: 3,
    satellites_visible: 12,
    horizontal_residual_m: 0.3,
  };
}

describe("anomalyLinks", () => {
  it("normalizes M3.4.1 events, M3.8 events, and M3.8 diagnostics accurately", () => {
    const m341 = normalizeM341Event(
      {
        rule_id: "NAV_POS_SUSTAINED_DIVERGENCE",
        severity: "high",
        category: "gps_fused_position_divergence",
        event_class: "navigation_consistency",
        src_system: 1,
        src_component: 1,
        alignment_session_id: 0,
        alignment_clock: "received_mono_ns",
        start_clock_ns: 2_000_000_000,
        end_clock_ns: 4_000_000_000,
        first_ref_row_index: 10,
        last_ref_row_index: 40,
        sample_count: 30,
        comparison_qualified: true,
        gps_quality_qualified: true,
        evidence: { max_horizontal_residual_m: 25.1 },
        thresholds: { horizontal_residual_threshold_m: 15.0 },
        explanation: "Divergence exceeded 15.0 m.",
      },
      0,
      "received_mono_ns",
    );
    expect(m341.displaySeverity).toBe("HIGH");
    expect(m341.sessionId).toBe(0);
    expect(m341.durationS).toBeCloseTo(2.0);

    const m38Ev = normalizeM38Event(
      {
        event_id: "EVT-0001",
        event_code: "MS_BARO_ALT_STEP",
        category: "barometer_anomaly",
        severity: "MEDIUM",
        start_time: 3_000_000_000,
        end_time: 5_000_000_000,
        duration: 2.0,
        sample_count: 15,
        source_system: 1,
        source_component: 1,
        session_id: 1,
        evidence: {},
        contributing_signals: ["barometer"],
        explanation: "Barometric altitude shifted.",
        limitations: ["Barometer is sensitive to ambient pressure shifts."],
        related_event_ids: [],
      },
      "received_mono_ns",
    );
    expect(m38Ev.id).toBe("EVT-0001");
    expect(m38Ev.includesEstimatorEvidence).toBe(false);

    const diag = normalizeM38Diagnostic(
      {
        diagnostic_id: "DIAG-0001",
        correlation_type: "navigation_inconsistency",
        severity: "HIGH",
        evidence_strength: "MODERATE",
        start_time: 2_000_000_000,
        end_time: 4_000_000_000,
        duration: 2.0,
        source_system: 1,
        source_component: 1,
        session_id: 0,
        event_ids: ["EVT-0001"],
        event_codes: ["NAV_POS_SUSTAINED_DIVERGENCE"],
        contributing_signals: ["gps", "estimator"],
        independent_physical_sensor_count: 1,
        includes_estimator_evidence: true,
        summary: "GPS vs fused inconsistency",
        what_was_observed: ["Residual 25.1 m"],
        why_classified: "Physical GPS disagreed with fused EKF2.",
        alternative_explanations: ["Multipath or datum offset"],
        missing_telemetry: [],
        cannot_conclude: ["Cannot prove RF spoofing"],
        limitations: [],
      },
      "received_mono_ns",
    );
    expect(diag.evidenceStrength).toBe("MODERATE");
    expect(diag.independentPhysicalSensorCount).toBe(1);
    expect(diag.includesEstimatorEvidence).toBe(true);
  });

  it("enforces strict session isolation and tolerance when matching anomaly timestamps", () => {
    const samples = [
      sampleAt(0, 0, 1_000_000_000),
      sampleAt(1, 0, 1_500_000_000),
      sampleAt(2, 0, 2_000_000_000),
    ];

    // Valid match inside session 0
    const ok = matchEventToSessionReplayFrame(
      { sessionId: 0, startTimeNs: 1_550_000_000, endTimeNs: 1_800_000_000, code: "EVT-1" },
      samples,
      0,
    );
    expect(ok.matched).toBe(true);
    expect(ok.sampleIndex).toBe(1);

    // Cross-session seek blocked even if timestamp happens to be numerically close
    const wrongSession = matchEventToSessionReplayFrame(
      { sessionId: 1, startTimeNs: 1_550_000_000, endTimeNs: 1_800_000_000, code: "EVT-2" },
      samples,
      0,
    );
    expect(wrongSession.matched).toBe(false);
    expect(wrongSession.reason).toMatch(/cross-session seeking blocked/i);

    // Aggregate event without timestamp explains cleanly instead of picking arbitrary frame
    const agg = matchEventToSessionReplayFrame(
      { sessionId: 0, startTimeNs: null, endTimeNs: null, code: "EVT-AGG" },
      samples,
      0,
    );
    expect(agg.matched).toBe(false);
    expect(agg.reason).toMatch(/without a point timestamp/i);

    // Timestamp outside 2.0s tolerance is rejected cleanly
    const tooFar = matchEventToSessionReplayFrame(
      { sessionId: 0, startTimeNs: 8_000_000_000, endTimeNs: null, code: "EVT-FAR" },
      samples,
      0,
    );
    expect(tooFar.matched).toBe(false);
    expect(tooFar.reason).toMatch(/exceeds 2\.0s tolerance/i);
  });

  it("identifies multiple overlapping events at the same timestamp within session", () => {
    const e1 = normalizeM38Event(
      {
        event_id: "EVT-A",
        event_code: "MS_BARO_BIAS",
        category: "barometer_anomaly",
        severity: "MEDIUM",
        start_time: 1_900_000_000,
        end_time: 2_300_000_000,
        duration: 0.4,
        sample_count: 10,
        source_system: 1,
        source_component: 1,
        session_id: 0,
        evidence: {},
        contributing_signals: ["barometer"],
        explanation: "Baro",
        limitations: [],
        related_event_ids: ["EVT-B"],
      },
      "received_mono_ns",
    );
    const e2 = normalizeM38Event(
      {
        event_id: "EVT-B",
        event_code: "NAV_POS_DIVERGE",
        category: "navigation_inconsistency",
        severity: "HIGH",
        start_time: 1_950_000_000,
        end_time: 2_500_000_000,
        duration: 0.55,
        sample_count: 12,
        source_system: 1,
        source_component: 1,
        session_id: 0,
        evidence: {},
        contributing_signals: ["gps"],
        explanation: "Nav",
        limitations: [],
        related_event_ids: ["EVT-A"],
      },
      "received_mono_ns",
    );
    const eOtherSession = { ...e2, id: "EVT-OTHER", sessionId: 2 };

    const hits = findOverlappingEventsAtTimestamp([e1, e2, eOtherSession], 0, 2_000_000_000);
    expect(hits.map((h) => h.id)).toEqual(["EVT-A", "EVT-B"]);
  });
});
