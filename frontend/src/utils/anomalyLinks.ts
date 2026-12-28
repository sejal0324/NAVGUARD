import {
  CorrelatedDiagnosticModel,
  M341AnomalyEventModel,
  UnifiedAnomalyEventModel,
} from "../api/analysis";
import { FlightTelemetrySample } from "../api/flight";
import { StatusTone } from "../components/StatusBadge";

export type CanonicalSeverity = "INFO" | "LOW" | "MEDIUM" | "HIGH" | "CRITICAL" | "WARNING";

export interface NormalizedDiagnosticEvent {
  id: string;
  sourceDetector: "M3.4.1" | "M3.8" | "M3.8_DIAGNOSTIC";
  code: string;
  category: string;
  rawSeverity: string;
  displaySeverity: CanonicalSeverity;
  evidenceStrength: "LIMITED" | "MODERATE" | "STRONG" | null;
  correlationType: string | null;
  sessionId: number | null;
  srcSystem: number | null;
  srcComponent: number | null;
  alignmentClock: string | null;
  startTimeNs: number | null;
  endTimeNs: number | null;
  durationS: number | null;
  sampleCount: number | null;
  contributingSignals: string[];
  independentPhysicalSensorCount: number | null;
  includesEstimatorEvidence: boolean | null;
  summary: string;
  explanation: string;
  whatWasObserved: string[];
  whyClassified: string | null;
  alternativeExplanations: string[];
  missingEvidence: string[];
  cannotConclude: string[];
  limitations: string[];
  evidence: Record<string, unknown>;
  thresholds: Record<string, unknown>;
  relatedEventIds: string[];
}

export interface AnomalyReplayFocusTarget {
  datasetId: string;
  event: NormalizedDiagnosticEvent;
  returnPath: string;
}

export const DEFAULT_REPLAY_MATCH_TOLERANCE_NS = 2_000_000_000; // 2.0 s

export function severityToTone(severity: string): StatusTone {
  const s = severity.toUpperCase();
  if (s === "CRITICAL" || s === "HIGH") return "critical";
  if (s === "MEDIUM" || s === "LOW" || s === "WARNING") return "warning";
  return "info";
}

export function normalizeDisplaySeverity(severity: string): CanonicalSeverity {
  const upper = severity.toUpperCase();
  if (
    upper === "INFO" ||
    upper === "LOW" ||
    upper === "MEDIUM" ||
    upper === "HIGH" ||
    upper === "CRITICAL" ||
    upper === "WARNING"
  ) {
    return upper;
  }
  return "INFO";
}

export function normalizeM341Event(
  ev: M341AnomalyEventModel,
  index: number,
  alignmentClock: string,
): NormalizedDiagnosticEvent {
  const dur =
    ev.start_clock_ns !== null && ev.end_clock_ns !== null
      ? Math.max(0, (ev.end_clock_ns - ev.start_clock_ns) / 1e9)
      : null;

  return {
    id: `M341-${index + 1}-${ev.rule_id}`,
    sourceDetector: "M3.4.1",
    code: ev.rule_id,
    category: ev.category,
    rawSeverity: ev.severity,
    displaySeverity: ev.severity === "warning" ? "WARNING" : normalizeDisplaySeverity(ev.severity),
    evidenceStrength: null,
    correlationType: ev.event_class,
    sessionId: ev.alignment_session_id,
    srcSystem: ev.src_system,
    srcComponent: ev.src_component,
    alignmentClock: ev.alignment_clock || alignmentClock,
    startTimeNs: ev.start_clock_ns,
    endTimeNs: ev.end_clock_ns,
    durationS: dur,
    sampleCount: ev.sample_count,
    contributingSignals:
      ev.event_class === "navigation_consistency" ? ["gps", "estimator"] : ["telemetry_quality"],
    independentPhysicalSensorCount: null,
    includesEstimatorEvidence: ev.event_class === "navigation_consistency",
    summary: ev.explanation,
    explanation: ev.explanation,
    whatWasObserved: [ev.explanation],
    whyClassified: `Triggered deterministic M3.4.1 rule '${ev.rule_id}' (${ev.sample_count} sample(s)).`,
    alternativeExplanations: [],
    missingEvidence:
      !ev.gps_quality_qualified
        ? ["GPS quality metrics were unqualified or incomplete for affected samples."]
        : [],
    cannotConclude: [
      "M3.4.1 evaluates GPS-vs-fused consistency and fix/health context alone; run M3.8 diagnostics for physical multi-sensor corroboration.",
    ],
    limitations: [
      "GLOBAL_POSITION_INT is a coupled PX4 EKF2 output rather than independent ground truth.",
    ],
    evidence: ev.evidence,
    thresholds: ev.thresholds,
    relatedEventIds: [],
  };
}

export function normalizeM38Event(
  ev: UnifiedAnomalyEventModel,
  alignmentClock: string,
): NormalizedDiagnosticEvent {
  const thresholds =
    ev.evidence && typeof ev.evidence.thresholds === "object" && ev.evidence.thresholds !== null
      ? (ev.evidence.thresholds as Record<string, unknown>)
      : {};

  return {
    id: ev.event_id,
    sourceDetector: "M3.8",
    code: ev.event_code,
    category: ev.category,
    rawSeverity: ev.severity,
    displaySeverity: normalizeDisplaySeverity(ev.severity),
    evidenceStrength: null,
    correlationType: ev.category,
    sessionId: ev.session_id,
    srcSystem: ev.source_system,
    srcComponent: ev.source_component,
    alignmentClock,
    startTimeNs: ev.start_time,
    endTimeNs: ev.end_time,
    durationS: ev.duration,
    sampleCount: ev.sample_count,
    contributingSignals: ev.contributing_signals,
    independentPhysicalSensorCount: null,
    includesEstimatorEvidence: ev.contributing_signals.includes("estimator"),
    summary: ev.explanation,
    explanation: ev.explanation,
    whatWasObserved: [ev.explanation],
    whyClassified: null,
    alternativeExplanations: [],
    missingEvidence: [],
    cannotConclude: [],
    limitations: ev.limitations,
    evidence: ev.evidence,
    thresholds,
    relatedEventIds: ev.related_event_ids,
  };
}

export function normalizeM38Diagnostic(
  diag: CorrelatedDiagnosticModel,
  alignmentClock: string,
): NormalizedDiagnosticEvent {
  return {
    id: diag.diagnostic_id,
    sourceDetector: "M3.8_DIAGNOSTIC",
    code: diag.event_codes.join(" + ") || diag.correlation_type,
    category: diag.correlation_type,
    rawSeverity: diag.severity,
    displaySeverity: normalizeDisplaySeverity(diag.severity),
    evidenceStrength: diag.evidence_strength,
    correlationType: diag.correlation_type,
    sessionId: diag.session_id,
    srcSystem: diag.source_system,
    srcComponent: diag.source_component,
    alignmentClock,
    startTimeNs: diag.start_time,
    endTimeNs: diag.end_time,
    durationS: diag.duration,
    sampleCount: null,
    contributingSignals: diag.contributing_signals,
    independentPhysicalSensorCount: diag.independent_physical_sensor_count,
    includesEstimatorEvidence: diag.includes_estimator_evidence,
    summary: diag.summary,
    explanation: diag.why_classified,
    whatWasObserved: diag.what_was_observed,
    whyClassified: diag.why_classified,
    alternativeExplanations: diag.alternative_explanations,
    missingEvidence: diag.missing_telemetry,
    cannotConclude: diag.cannot_conclude,
    limitations: diag.limitations,
    evidence: {},
    thresholds: {},
    relatedEventIds: diag.event_ids,
  };
}

export interface ReplayTimestampMatchResult {
  matched: boolean;
  sampleIndex: number | null;
  sample: FlightTelemetrySample | null;
  deltaNs: number | null;
  reason: string | null;
}

/**
 * Match a diagnostic event timestamp strictly against recorded samples of the same session.
 * Never seeks into another session or fabricates matches beyond maxToleranceNs.
 */
export function matchEventToSessionReplayFrame(
  event: Pick<NormalizedDiagnosticEvent, "sessionId" | "startTimeNs" | "endTimeNs" | "code">,
  sessionSamples: readonly FlightTelemetrySample[],
  loadedSessionId: number | null,
  maxToleranceNs = DEFAULT_REPLAY_MATCH_TOLERANCE_NS,
): ReplayTimestampMatchResult {
  if (sessionSamples.length === 0 || loadedSessionId === null) {
    return {
      matched: false,
      sampleIndex: null,
      sample: null,
      deltaNs: null,
      reason: "No recorded telemetry frames are loaded for the target flight session.",
    };
  }

  if (event.sessionId !== null && event.sessionId !== loadedSessionId) {
    return {
      matched: false,
      sampleIndex: null,
      sample: null,
      deltaNs: null,
      reason: `Event '${event.code}' belongs to Session ${event.sessionId}, but Session ${loadedSessionId} is currently loaded (cross-session seeking blocked).`,
    };
  }

  const targetNs = event.startTimeNs ?? event.endTimeNs;
  if (targetNs === null || !Number.isFinite(targetNs)) {
    return {
      matched: false,
      sampleIndex: null,
      sample: null,
      deltaNs: null,
      reason: `Event '${event.code}' is an aggregate dataset diagnostic without a point timestamp.`,
    };
  }

  // Binary search closest sample inside sessionSamples strictly belonging to loadedSessionId
  let bestIdx = -1;
  let bestDelta = Infinity;
  for (let i = 0; i < sessionSamples.length; i += 1) {
    const s = sessionSamples[i];
    if (event.sessionId !== null && s.session_id !== event.sessionId) {
      continue;
    }
    const delta = Math.abs(s.timestamp_ns - targetNs);
    if (delta < bestDelta) {
      bestDelta = delta;
      bestIdx = i;
    }
  }

  if (bestIdx < 0) {
    return {
      matched: false,
      sampleIndex: null,
      sample: null,
      deltaNs: null,
      reason: `No replay frames matched Session ${event.sessionId ?? loadedSessionId}.`,
    };
  }

  if (bestDelta > maxToleranceNs) {
    return {
      matched: false,
      sampleIndex: null,
      sample: null,
      deltaNs: bestDelta,
      reason: `Closest frame in Session ${loadedSessionId} is ${(bestDelta / 1e9).toFixed(2)}s away from event timestamp (exceeds ${(maxToleranceNs / 1e9).toFixed(1)}s tolerance).`,
    };
  }

  return {
    matched: true,
    sampleIndex: bestIdx,
    sample: sessionSamples[bestIdx],
    deltaNs: bestDelta,
    reason: null,
  };
}

export function findOverlappingEventsAtTimestamp(
  events: readonly NormalizedDiagnosticEvent[],
  sessionId: number | null,
  timestampNs: number | null,
  toleranceNs = 500_000_000,
): NormalizedDiagnosticEvent[] {
  if (timestampNs === null) return [];
  return events.filter((ev) => {
    if (sessionId !== null && ev.sessionId !== null && ev.sessionId !== sessionId) {
      return false;
    }
    if (ev.startTimeNs === null) return false;
    const endNs = ev.endTimeNs ?? ev.startTimeNs;
    return (
      timestampNs >= ev.startTimeNs - toleranceNs && timestampNs <= endNs + toleranceNs
    );
  });
}

export function formatNsRelative(
  timestampNs: number | null,
  originNs: number | null,
): string {
  if (timestampNs === null || !Number.isFinite(timestampNs)) {
    return "N/A (Aggregate)";
  }
  if (originNs !== null && Number.isFinite(originNs)) {
    const relS = (timestampNs - originNs) / 1e9;
    return `${relS >= 0 ? "+" : ""}${relS.toFixed(3)}s (${timestampNs} ns)`;
  }
  return `${timestampNs} ns`;
}
