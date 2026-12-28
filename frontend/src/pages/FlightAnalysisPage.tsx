import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import {
  AlertCircle,
  ArrowLeft,
  Database,
  Layers,
  RefreshCw,
  ShieldAlert,
} from "lucide-react";

import {
  AnomalyAnalysisResponse,
  DiagnosticReportResponse,
  MultiSensorAnalysisResponse,
} from "../api/analysis";
import { ApiClientError } from "../api/client";
import {
  fetchFlightSessions,
  fetchFlightSummary,
  fetchFlightTelemetryPage,
  FlightSessionsResponse,
  FlightSummaryResponse,
  FlightTelemetrySample,
} from "../api/flight";
import { StatusBadge } from "../components/StatusBadge";
import {
  ChartAnomalyMarker,
  FlightChartsPanel,
} from "../components/flight/FlightChartsPanel";
import type { AnomalySceneMarker } from "../components/flight/FlightSceneCanvas";
import {
  formatDurationSeconds,
  ReplayControls,
} from "../components/flight/ReplayControls";
import { TelemetryReadoutPanel } from "../components/flight/TelemetryReadoutPanel";
import { useNavguard } from "../context/NavguardContext";
import {
  findOverlappingEventsAtTimestamp,
  formatNsRelative,
  matchEventToSessionReplayFrame,
  NormalizedDiagnosticEvent,
  normalizeM341Event,
  normalizeM38Diagnostic,
  normalizeM38Event,
  severityToTone,
} from "../utils/anomalyLinks";
import { nedToScenePosition } from "../utils/flightCoordinates";
import {
  advancePlaybackTimestamp,
  findSampleIndexAtTimestampNs,
  PlaybackSpeed,
  resolveReplayPoseAtTimestampNs,
} from "../utils/flightReplay";

const LazyFlightSceneCanvas = lazy(
  () => import("../components/flight/FlightSceneCanvas"),
);

function anomalyMarkerColor(severity: string): string {
  const s = severity.toUpperCase();
  if (s === "CRITICAL" || s === "HIGH") return "#f85149";
  if (s === "MEDIUM" || s === "LOW" || s === "WARNING") return "#e3b341";
  return "#74a9d8";
}

function formatError(err: unknown): string {
  if (err instanceof ApiClientError) {
    return `${err.code}: ${err.message}`;
  }
  return err instanceof Error ? err.message : "Failed to load flight replay data.";
}

function fmtMetric(val: number | null | undefined, digits = 2, suffix = ""): string {
  if (val === null || val === undefined || !Number.isFinite(val)) {
    return "N/A";
  }
  return `${val.toFixed(digits)}${suffix ? ` ${suffix}` : ""}`;
}

export function FlightAnalysisPage() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const {
    datasetList,
    datasetsLoading,
    datasetsError,
    refreshDatasets,
    selectedDatasetId,
    selectDataset,
    getCachedDatasetResult,
    focusedReplayAnomaly,
    setFocusedReplayAnomaly,
  } = useNavguard();

  const [summary, setSummary] = useState<FlightSummaryResponse | null>(null);
  const [sessionsResp, setSessionsResp] = useState<FlightSessionsResponse | null>(null);
  const [selectedSessionId, setSelectedSessionId] = useState<number | null>(null);
  const [samples, setSamples] = useState<FlightTelemetrySample[]>([]);

  const [metaLoading, setMetaLoading] = useState(false);
  const [telemetryLoading, setTelemetryLoading] = useState(false);
  const [loadProgress, setLoadProgress] = useState<{ loaded: number; total: number } | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [isPlaying, setIsPlaying] = useState(false);
  const [speed, setSpeed] = useState<PlaybackSpeed>(1);
  const [currentIndex, setCurrentIndex] = useState(0);
  const [reachedBoundary, setReachedBoundary] = useState(false);

  const [showAnomalyOverlay, setShowAnomalyOverlay] = useState(true);
  const [selectedAnomalyId, setSelectedAnomalyId] = useState<string | null>(
    focusedReplayAnomaly?.event.id ?? searchParams.get("event"),
  );
  const [anomalyMatchNotice, setAnomalyMatchNotice] = useState<string | null>(null);
  const pendingSeekAppliedRef = useRef<string | null>(null);

  const playheadNsRef = useRef<number>(0);

  // Respect URL ?dataset=... or focusedReplayAnomaly dataset selection on mount/navigation
  const requestedDatasetParam = searchParams.get("dataset");
  const requestedSessionParam = searchParams.get("session");
  const requestedTsParam = searchParams.get("ts");
  const requestedEventParam = searchParams.get("event");

  useEffect(() => {
    const targetDs = focusedReplayAnomaly?.datasetId ?? requestedDatasetParam;
    if (targetDs && targetDs !== selectedDatasetId) {
      selectDataset(targetDs);
    }
  }, [focusedReplayAnomaly, requestedDatasetParam, selectedDatasetId, selectDataset]);

  useEffect(() => {
    const nextEventId = focusedReplayAnomaly?.event.id ?? requestedEventParam;
    if (nextEventId) {
      setSelectedAnomalyId(nextEventId);
    }
    pendingSeekAppliedRef.current = null;
    setAnomalyMatchNotice(null);
  }, [focusedReplayAnomaly, requestedDatasetParam, requestedSessionParam, requestedTsParam, requestedEventParam]);

  const loadMetadataForDataset = useCallback(async (datasetId: string, signal: AbortSignal) => {
    setMetaLoading(true);
    setErrorMsg(null);
    setAnomalyMatchNotice(null);
    setSummary(null);
    setSessionsResp(null);
    setSelectedSessionId(null);
    setSamples([]);
    setIsPlaying(false);
    setCurrentIndex(0);
    setReachedBoundary(false);
    playheadNsRef.current = 0;

    try {
      const [sum, sess] = await Promise.all([
        fetchFlightSummary(datasetId, signal),
        fetchFlightSessions(datasetId, signal),
      ]);
      if (signal.aborted) return;
      setSummary(sum);
      setSessionsResp(sess);

      const targetSessionFromFocus =
        focusedReplayAnomaly?.datasetId === datasetId
          ? focusedReplayAnomaly.event.sessionId
          : requestedSessionParam !== null && requestedSessionParam !== ""
            ? Number(requestedSessionParam)
            : null;

      if (targetSessionFromFocus !== null && Number.isFinite(targetSessionFromFocus)) {
        const hasTargetSession = sess.sessions.some(
          (s) => s.session_id === targetSessionFromFocus,
        );
        if (hasTargetSession) {
          setSelectedSessionId(targetSessionFromFocus);
        } else {
          // Strict session isolation: never jump silently into a different session!
          setSelectedSessionId(null);
          setAnomalyMatchNotice(
            `Target Session ${targetSessionFromFocus} for selected anomaly does not exist in flight replay telemetry (cross-session seeking blocked).`,
          );
        }
      } else if (sess.sessions.length > 0) {
        setSelectedSessionId(sess.sessions[0].session_id);
      }
    } catch (err) {
      if (signal.aborted) return;
      setErrorMsg(formatError(err));
    } finally {
      if (!signal.aborted) {
        setMetaLoading(false);
      }
    }
  }, [focusedReplayAnomaly, requestedSessionParam]);

  // Load summary + sessions whenever selectedDatasetId changes
  useEffect(() => {
    if (!selectedDatasetId) {
      setSummary(null);
      setSessionsResp(null);
      setSelectedSessionId(null);
      setSamples([]);
      setIsPlaying(false);
      setErrorMsg(null);
      return;
    }

    const controller = new AbortController();
    void loadMetadataForDataset(selectedDatasetId, controller.signal);
    return () => {
      controller.abort();
    };
  }, [selectedDatasetId, loadMetadataForDataset]);

  // Load selected session telemetry (paginated) whenever selectedDatasetId or selectedSessionId changes
  useEffect(() => {
    if (!selectedDatasetId || selectedSessionId === null) {
      setSamples([]);
      setIsPlaying(false);
      setCurrentIndex(0);
      setReachedBoundary(false);
      playheadNsRef.current = 0;
      return;
    }
    if (summary && !summary.replay_available) {
      setSamples([]);
      return;
    }

    const controller = new AbortController();
    setTelemetryLoading(true);
    setLoadProgress(null);
    setIsPlaying(false);
    setReachedBoundary(false);
    setErrorMsg(null);

    (async () => {
      const collected: FlightTelemetrySample[] = [];
      let offset = 0;
      const pageSize = 4000;
      for (let page = 0; page < 100; page += 1) {
        const resp = await fetchFlightTelemetryPage(
          selectedDatasetId,
          { sessionId: selectedSessionId, offset, limit: pageSize },
          controller.signal,
        );
        if (controller.signal.aborted) return;
        collected.push(...resp.samples);
        setLoadProgress({ loaded: collected.length, total: resp.filtered_sample_count });
        if (!resp.has_more || resp.next_offset === null || resp.returned_count === 0) {
          break;
        }
        offset = resp.next_offset;
      }
      if (controller.signal.aborted) return;
      setSamples(collected);
      setCurrentIndex(0);
      playheadNsRef.current = collected.length > 0 ? collected[0].timestamp_ns : 0;
    })()
      .catch((err) => {
        if (controller.signal.aborted) return;
        setSamples([]);
        setErrorMsg(formatError(err));
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setTelemetryLoading(false);
          setLoadProgress(null);
        }
      });

    return () => {
      controller.abort();
    };
  }, [selectedDatasetId, selectedSessionId, summary]);

  // Deterministic timestamp-based playback loop; 3D canvas reads playheadNsRef directly in useFrame
  useEffect(() => {
    if (!isPlaying || samples.length < 2) {
      return;
    }

    const startNs = samples[0].timestamp_ns;
    const endNs = samples[samples.length - 1].timestamp_ns;
    let rafId = 0;
    let lastWallMs = performance.now();
    let lastUiSyncMs = lastWallMs;

    const tick = (nowMs: number) => {
      const wallDeltaMs = nowMs - lastWallMs;
      lastWallMs = nowMs;

      const step = advancePlaybackTimestamp(
        playheadNsRef.current,
        startNs,
        endNs,
        wallDeltaMs,
        speed,
      );
      playheadNsRef.current = step.nextTimestampNs;

      if (step.reachedEnd) {
        setCurrentIndex(samples.length - 1);
        setIsPlaying(false);
        setReachedBoundary(true);
        return;
      }

      if (nowMs - lastUiSyncMs >= 75) {
        lastUiSyncMs = nowMs;
        const idx = findSampleIndexAtTimestampNs(samples, step.nextTimestampNs);
        if (idx >= 0) {
          setCurrentIndex((prev) => (prev === idx ? prev : idx));
        }
      }

      rafId = requestAnimationFrame(tick);
    };

    rafId = requestAnimationFrame(tick);
    return () => {
      cancelAnimationFrame(rafId);
    };
  }, [isPlaying, samples, speed]);

  const currentSample =
    samples.length > 0 && currentIndex >= 0 && currentIndex < samples.length
      ? samples[currentIndex]
      : null;

  const activePose = useMemo(
    () =>
      samples.length > 0
        ? resolveReplayPoseAtTimestampNs(samples, playheadNsRef.current)
        : null,
    [samples, currentIndex],
  );

  const selectedSession = useMemo(
    () =>
      sessionsResp?.sessions.find((s) => s.session_id === selectedSessionId) ?? null,
    [sessionsResp, selectedSessionId],
  );

  // Collect optional normalized anomalies from cached detector runs for selectedDatasetId
  const cachedAnom = getCachedDatasetResult(
    selectedDatasetId,
    "anomalies",
  )?.result as unknown as AnomalyAnalysisResponse | null;
  const cachedM38 = (getCachedDatasetResult(selectedDatasetId, "diagnostics")?.result ??
    getCachedDatasetResult(selectedDatasetId, "multisensor")?.result) as unknown as
    | DiagnosticReportResponse
    | MultiSensorAnalysisResponse
    | null;

  const availableAnomalies = useMemo<NormalizedDiagnosticEvent[]>(() => {
    const map = new Map<string, NormalizedDiagnosticEvent>();
    if (cachedM38) {
      const clock = cachedM38.alignment_clock;
      const diagList =
        "diagnostics" in cachedM38 ? cachedM38.diagnostics : cachedM38.correlated_diagnostics ?? [];
      for (const d of diagList) {
        const norm = normalizeM38Diagnostic(d, clock);
        map.set(norm.id, norm);
      }
      for (const ev of cachedM38.events ?? []) {
        const norm = normalizeM38Event(ev, clock);
        map.set(norm.id, norm);
      }
    }
    if (cachedAnom) {
      cachedAnom.events.forEach((ev, idx) => {
        const norm = normalizeM341Event(ev, idx, cachedAnom.alignment_clock);
        map.set(norm.id, norm);
      });
    }
    if (
      focusedReplayAnomaly &&
      focusedReplayAnomaly.datasetId === selectedDatasetId &&
      !map.has(focusedReplayAnomaly.event.id)
    ) {
      map.set(focusedReplayAnomaly.event.id, focusedReplayAnomaly.event);
    }
    return Array.from(map.values()).sort(
      (a, b) => (a.startTimeNs ?? Number.MAX_SAFE_INTEGER) - (b.startTimeNs ?? Number.MAX_SAFE_INTEGER),
    );
  }, [cachedAnom, cachedM38, focusedReplayAnomaly, selectedDatasetId]);

  const sessionAnomalies = useMemo(
    () =>
      availableAnomalies.filter(
        (ev) => ev.sessionId === null || selectedSessionId === null || ev.sessionId === selectedSessionId,
      ),
    [availableAnomalies, selectedSessionId],
  );

  const selectedAnomalyEvent = useMemo(() => {
    if (
      focusedReplayAnomaly &&
      focusedReplayAnomaly.datasetId === selectedDatasetId &&
      selectedAnomalyId === focusedReplayAnomaly.event.id
    ) {
      return focusedReplayAnomaly.event;
    }
    return (
      sessionAnomalies.find((ev) => ev.id === selectedAnomalyId) ??
      availableAnomalies.find((ev) => ev.id === selectedAnomalyId) ??
      null
    );
  }, [availableAnomalies, focusedReplayAnomaly, selectedAnomalyId, selectedDatasetId, sessionAnomalies]);

  const seekToAnomalyEvent = useCallback(
    (ev: NormalizedDiagnosticEvent) => {
      setIsPlaying(false);
      setSelectedAnomalyId(ev.id);
      const match = matchEventToSessionReplayFrame(ev, samples, selectedSessionId);
      if (match.matched && match.sample && match.sampleIndex !== null) {
        playheadNsRef.current = match.sample.timestamp_ns;
        setCurrentIndex(match.sampleIndex);
        setReachedBoundary(match.sampleIndex >= samples.length - 1);
        setAnomalyMatchNotice(null);
      } else {
        setAnomalyMatchNotice(
          match.reason ?? "Unable to match event timestamp inside the loaded flight session.",
        );
      }
    },
    [samples, selectedSessionId],
  );

  // Auto-seek once session samples finish loading for an incoming Anomaly-to-Replay focus target
  useEffect(() => {
    if (samples.length === 0 || selectedSessionId === null) return;
    const focusKey = `${selectedDatasetId}:${selectedSessionId}:${
      focusedReplayAnomaly?.event.id ?? requestedEventParam ?? requestedTsParam ?? ""
    }`;
    if (pendingSeekAppliedRef.current === focusKey) return;

    const targetEvent: NormalizedDiagnosticEvent | null =
      focusedReplayAnomaly && focusedReplayAnomaly.datasetId === selectedDatasetId
        ? focusedReplayAnomaly.event
        : requestedTsParam !== null && requestedTsParam !== ""
          ? {
              id: requestedEventParam ?? "LINKED-EVENT",
              sourceDetector: "M3.8",
              code: requestedEventParam ?? "LINKED-EVENT",
              category: "linked_anomaly",
              rawSeverity: "INFO",
              displaySeverity: "INFO",
              evidenceStrength: null,
              correlationType: null,
              sessionId:
                requestedSessionParam !== null && requestedSessionParam !== ""
                  ? Number(requestedSessionParam)
                  : selectedSessionId,
              srcSystem: null,
              srcComponent: null,
              alignmentClock: summary?.alignment_clock ?? null,
              startTimeNs: Number(requestedTsParam),
              endTimeNs: null,
              durationS: null,
              sampleCount: null,
              contributingSignals: [],
              independentPhysicalSensorCount: null,
              includesEstimatorEvidence: null,
              summary: "Linked anomaly timestamp",
              explanation: "Navigated from anomaly diagnostics timestamp link.",
              whatWasObserved: [],
              whyClassified: null,
              alternativeExplanations: [],
              missingEvidence: [],
              cannotConclude: [],
              limitations: [],
              evidence: {},
              thresholds: {},
              relatedEventIds: [],
            }
          : null;

    if (!targetEvent) return;
    pendingSeekAppliedRef.current = focusKey;
    seekToAnomalyEvent(targetEvent);
  }, [
    focusedReplayAnomaly,
    requestedEventParam,
    requestedSessionParam,
    requestedTsParam,
    samples,
    seekToAnomalyEvent,
    selectedDatasetId,
    selectedSessionId,
    summary?.alignment_clock,
  ]);

  // Precompute 3D markers & Chart markers strictly for matching frames in this session
  const sceneAnomalyMarkers = useMemo<AnomalySceneMarker[]>(() => {
    if (!showAnomalyOverlay || samples.length === 0 || selectedSessionId === null) {
      return [];
    }
    const markers: AnomalySceneMarker[] = [];
    for (const ev of sessionAnomalies) {
      const m = matchEventToSessionReplayFrame(ev, samples, selectedSessionId);
      if (m.matched && m.sample) {
        const pt = nedToScenePosition(m.sample.north_m, m.sample.east_m, m.sample.down_m);
        if (pt) {
          markers.push({
            event: ev,
            scenePosition: pt,
            color: anomalyMarkerColor(ev.displaySeverity),
          });
        }
      }
    }
    return markers;
  }, [samples, selectedSessionId, sessionAnomalies, showAnomalyOverlay]);

  const chartAnomalyMarkers = useMemo<ChartAnomalyMarker[]>(() => {
    if (!showAnomalyOverlay || samples.length === 0 || selectedSessionId === null) {
      return [];
    }
    const markers: ChartAnomalyMarker[] = [];
    for (const ev of sessionAnomalies) {
      const m = matchEventToSessionReplayFrame(ev, samples, selectedSessionId);
      if (m.matched && m.sample) {
        markers.push({
          id: ev.id,
          code: ev.code,
          relTimeS: m.sample.relative_time_s,
          color: anomalyMarkerColor(ev.displaySeverity),
        });
      }
    }
    return markers;
  }, [samples, selectedSessionId, sessionAnomalies, showAnomalyOverlay]);

  const overlappingCurrentAnomalies = useMemo(
    () =>
      findOverlappingEventsAtTimestamp(
        sessionAnomalies,
        selectedSessionId,
        currentSample?.timestamp_ns ?? null,
      ),
    [currentSample?.timestamp_ns, selectedSessionId, sessionAnomalies],
  );

  const handleTogglePlay = useCallback(() => {
    if (samples.length === 0) return;
    if (isPlaying) {
      setIsPlaying(false);
      return;
    }
    const endNs = samples[samples.length - 1].timestamp_ns;
    if (playheadNsRef.current >= endNs) {
      playheadNsRef.current = samples[0].timestamp_ns;
      setCurrentIndex(0);
    }
    setReachedBoundary(false);
    setIsPlaying(true);
  }, [isPlaying, samples]);

  const handleStopReset = useCallback(() => {
    setIsPlaying(false);
    setReachedBoundary(false);
    if (samples.length > 0) {
      playheadNsRef.current = samples[0].timestamp_ns;
      setCurrentIndex(0);
    } else {
      playheadNsRef.current = 0;
      setCurrentIndex(0);
    }
  }, [samples]);

  const handleStepBack = useCallback(() => {
    if (samples.length === 0) return;
    setIsPlaying(false);
    setReachedBoundary(false);
    const nextIdx = Math.max(0, currentIndex - 1);
    playheadNsRef.current = samples[nextIdx].timestamp_ns;
    setCurrentIndex(nextIdx);
  }, [currentIndex, samples]);

  const handleStepForward = useCallback(() => {
    if (samples.length === 0) return;
    setIsPlaying(false);
    const nextIdx = Math.min(samples.length - 1, currentIndex + 1);
    playheadNsRef.current = samples[nextIdx].timestamp_ns;
    setCurrentIndex(nextIdx);
    setReachedBoundary(nextIdx >= samples.length - 1);
  }, [currentIndex, samples]);

  const handleSeekRelativeTime = useCallback(
    (relativeTimeS: number) => {
      if (samples.length === 0) return;
      const startNs = samples[0].timestamp_ns;
      const endNs = samples[samples.length - 1].timestamp_ns;
      const targetNs = Math.max(
        startNs,
        Math.min(endNs, startNs + relativeTimeS * 1_000_000_000),
      );
      playheadNsRef.current = targetNs;
      const idx = findSampleIndexAtTimestampNs(samples, targetNs);
      setCurrentIndex(Math.max(0, idx));
      setReachedBoundary(targetNs >= endNs);
    },
    [samples],
  );

  const replayTone = !summary
    ? "neutral"
    : summary.replay_status === "full"
      ? "healthy"
      : summary.replay_status === "partial"
        ? "warning"
        : "critical";

  const replayStatusLabel = !summary
    ? "NO SUMMARY"
    : summary.replay_status === "full"
      ? "FULL 3D REPLAY"
      : summary.replay_status === "partial"
        ? "PARTIAL REPLAY"
        : "REPLAY UNAVAILABLE";

  const sessionDurS =
    selectedSession?.duration_s ?? summary?.time_range.duration_s ?? null;

  return (
    <div className="space-y-4">
      {/* Top Workstation Header Bar */}
      <section className="rounded border border-[#242d3a] bg-[#0f141b] p-4">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge tone="neutral">HISTORICAL TELEMETRY REPLAY</StatusBadge>
              {summary && <StatusBadge tone={replayTone}>{replayStatusLabel}</StatusBadge>}
              {summary?.is_degraded_clock && (
                <StatusBadge tone="warning">DEGRADED UTC CLOCK</StatusBadge>
              )}
            </div>
            <h2 className="text-sm font-semibold text-[#e6edf3]">
              3D Flight Analysis &amp; Recorded Telemetry Replay
            </h2>
            <p className="text-xs text-[#8b949e]">
              Deterministic offline playback using PX4 LOCAL_POSITION_NED and ATTITUDE
              logs. Live MAVLink streaming is disabled.
            </p>
          </div>

          {/* Dataset and Session Selectors */}
          <div className="flex flex-wrap items-end gap-3">
            <div className="min-w-[260px]">
              <label
                htmlFor="flight-dataset-select"
                className="mb-1 flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-wider text-[#8b949e]"
              >
                <Database className="h-3 w-3" /> Selected Dataset
              </label>
              <div className="flex items-center gap-1.5">
                <select
                  id="flight-dataset-select"
                  value={selectedDatasetId ?? ""}
                  onChange={(e) => selectDataset(e.target.value || null)}
                  disabled={datasetsLoading}
                  className="w-full rounded border border-[#242d3a] bg-[#0b0f14] px-2.5 py-1.5 font-mono text-xs text-[#e6edf3] focus:border-[#5b9bd5] focus:outline-none"
                >
                  <option value="">-- Select recorded dataset --</option>
                  {(datasetList?.datasets ?? []).map((ds) => (
                    <option key={ds.dataset_id} value={ds.dataset_id}>
                      {ds.dataset_id} [{ds.source_kind === "upload" ? "UPLOAD" : "WORKSPACE RO"}]
                      {ds.schema_version ? ` · ${ds.schema_version}` : ""}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  onClick={() => void refreshDatasets()}
                  aria-label="Refresh datasets"
                  title="Refresh dataset list"
                  className="rounded border border-[#242d3a] bg-[#0b0f14] p-1.5 text-[#8b949e] hover:border-[#344154] hover:text-[#e6edf3]"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${datasetsLoading ? "animate-spin" : ""}`} />
                </button>
              </div>
            </div>

            {sessionsResp && sessionsResp.sessions.length > 0 && (
              <div className="min-w-[240px]">
                <label
                  htmlFor="flight-session-select"
                  className="mb-1 flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-wider text-[#8b949e]"
                >
                  <Layers className="h-3 w-3" /> Flight Session ({sessionsResp.session_count})
                </label>
                <select
                  id="flight-session-select"
                  value={selectedSessionId ?? ""}
                  onChange={(e) => {
                    const nextVal = e.target.value === "" ? null : Number(e.target.value);
                    setIsPlaying(false);
                    setSelectedSessionId(nextVal);
                  }}
                  className="w-full rounded border border-[#242d3a] bg-[#0b0f14] px-2.5 py-1.5 font-mono text-xs text-[#e6edf3] focus:border-[#5b9bd5] focus:outline-none"
                >
                  {sessionsResp.sessions.map((sess) => (
                    <option key={sess.session_id} value={sess.session_id}>
                      Session {sess.session_id} · {sess.duration_s.toFixed(1)}s ·{" "}
                      {sess.sample_count} frames ({sess.boundary_reason})
                    </option>
                  ))}
                </select>
              </div>
            )}
          </div>
        </div>

        {/* Summary KPI Strip */}
        {summary && (
          <div className="mt-4 grid grid-cols-2 gap-2.5 border-t border-[#1c2430] pt-3 sm:grid-cols-4 xl:grid-cols-8">
            <div className="rounded border border-[#1c2430] bg-[#0b0f14] px-2.5 py-1.5">
              <div className="font-mono text-[10px] uppercase text-[#8b949e]">Profile</div>
              <div className="truncate font-mono text-xs text-[#e6edf3]">
                {summary.schema_version}
              </div>
            </div>
            <div className="rounded border border-[#1c2430] bg-[#0b0f14] px-2.5 py-1.5">
              <div className="font-mono text-[10px] uppercase text-[#8b949e]">Duration</div>
              <div className="font-mono text-xs tabular-nums text-[#e6edf3]">
                {sessionDurS !== null ? `${sessionDurS.toFixed(2)} s` : "N/A"}
              </div>
            </div>
            <div className="rounded border border-[#1c2430] bg-[#0b0f14] px-2.5 py-1.5">
              <div className="font-mono text-[10px] uppercase text-[#8b949e]">CSV / Frames</div>
              <div className="font-mono text-xs tabular-nums text-[#e6edf3]">
                {summary.total_records.toLocaleString()} /{" "}
                {(selectedSession?.sample_count ?? summary.aligned_sample_count).toLocaleString()}
              </div>
            </div>
            <div className="rounded border border-[#1c2430] bg-[#0b0f14] px-2.5 py-1.5">
              <div className="font-mono text-[10px] uppercase text-[#8b949e]">Max Altitude</div>
              <div className="font-mono text-xs tabular-nums text-[#e6edf3]">
                {fmtMetric(
                  selectedSession?.max_altitude_m ?? summary.summary_metrics.max_altitude_m,
                  2,
                  "m",
                )}
              </div>
            </div>
            <div className="rounded border border-[#1c2430] bg-[#0b0f14] px-2.5 py-1.5">
              <div className="font-mono text-[10px] uppercase text-[#8b949e]">Max Speed</div>
              <div className="font-mono text-xs tabular-nums text-[#e6edf3]">
                {fmtMetric(
                  selectedSession?.max_speed_mps ?? summary.summary_metrics.max_speed_mps,
                  2,
                  "m/s",
                )}
              </div>
            </div>
            <div className="rounded border border-[#1c2430] bg-[#0b0f14] px-2.5 py-1.5">
              <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                Trajectory Len
              </div>
              <div className="font-mono text-xs tabular-nums text-[#e6edf3]">
                {fmtMetric(
                  selectedSession?.trajectory_length_m ??
                    summary.summary_metrics.trajectory_length_m,
                  2,
                  "m",
                )}
              </div>
            </div>
            <div className="rounded border border-[#1c2430] bg-[#0b0f14] px-2.5 py-1.5">
              <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                Replay Clock
              </div>
              <div className="font-mono text-xs tabular-nums text-[#74a9d8]">
                {currentSample
                  ? `${formatDurationSeconds(currentSample.relative_time_s)}`
                  : "N/A"}
              </div>
            </div>
            <div className="rounded border border-[#1c2430] bg-[#0b0f14] px-2.5 py-1.5">
              <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                Streams
              </div>
              <div
                className="truncate font-mono text-[11px] text-[#c9d1d9]"
                title={summary.available_streams.join(", ")}
              >
                {summary.available_streams.length > 0
                  ? summary.available_streams.join(", ")
                  : "None"}
              </div>
            </div>
          </div>
        )}
      </section>

      {/* Error / Loading Status */}
      {(datasetsError || errorMsg) && (
        <div
          role="alert"
          className="flex items-start gap-2.5 rounded border border-[#6e2c2a] bg-[#241314] p-3 text-xs text-[#ff7b72]"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
          <div>{errorMsg ?? datasetsError}</div>
        </div>
      )}

      {(metaLoading || telemetryLoading) && (
        <div className="rounded border border-[#242d3a] bg-[#0f141b] px-3 py-2 font-mono text-xs text-[#74a9d8]">
          {metaLoading
            ? "Inspecting recorded dataset telemetry availability and sessions..."
            : loadProgress
              ? `Loading aligned flight frames: ${loadProgress.loaded.toLocaleString()} / ${loadProgress.total.toLocaleString()}...`
              : "Loading bounded flight telemetry session..."}
        </div>
      )}

      {!selectedDatasetId && !metaLoading && (
        <div className="rounded border border-[#242d3a] bg-[#0f141b] p-8 text-center">
          <div className="font-mono text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
            Select a Dataset to Load Historical 3D Flight Replay
          </div>
          <p className="mt-1.5 text-xs text-[#8b949e]">
            Choose any registered workspace flight (e.g.{" "}
            <span className="font-mono text-[#c9d1d9]">run02_heldout_flight</span>,{" "}
            <span className="font-mono text-[#c9d1d9]">run03_heldout_flight</span>) or an
            uploaded CSV dataset from the selector above.
          </p>
        </div>
      )}

      {/* Main 3D Viewport + Right Telemetry Panel */}
      {selectedDatasetId && (
        <>
          {/* Anomaly-to-Replay Link & Diagnostic Overlay Bar */}
          {(focusedReplayAnomaly || sessionAnomalies.length > 0 || anomalyMatchNotice) && (
            <section
              aria-label="Diagnostic replay overlay controls"
              className="rounded border border-[#242d3a] bg-[#0f141b] p-3 text-xs"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={() => {
                      const backTo = focusedReplayAnomaly?.returnPath ?? "/anomalies";
                      setFocusedReplayAnomaly(null);
                      navigate(backTo);
                    }}
                    className="inline-flex items-center gap-1 rounded border border-[#242d3a] bg-[#0b0f14] px-2.5 py-1 font-mono text-[11px] text-[#c9d1d9] hover:border-[#5b9bd5]"
                  >
                    <ArrowLeft className="h-3.5 w-3.5" />
                    Back to {focusedReplayAnomaly?.returnPath === "/navigation" ? "Navigation" : "Anomalies"}
                  </button>

                  {sessionAnomalies.length > 0 && (
                    <label className="flex items-center gap-1.5 font-mono text-[11px] text-[#c9d1d9]">
                      <input
                        type="checkbox"
                        checked={showAnomalyOverlay}
                        onChange={(e) => setShowAnomalyOverlay(e.target.checked)}
                        className="accent-[#5b9bd5]"
                      />
                      3D Trajectory Anomaly Overlay ({sessionAnomalies.length})
                    </label>
                  )}
                </div>

                {overlappingCurrentAnomalies.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10px]">
                    <span className="text-[#8b949e]">
                      Events at {formatDurationSeconds(currentSample?.relative_time_s)}:
                    </span>
                    {overlappingCurrentAnomalies.map((ev) => (
                      <button
                        key={`overlap-${ev.id}`}
                        type="button"
                        onClick={() => seekToAnomalyEvent(ev)}
                        className={`rounded border px-1.5 py-0.5 ${
                          selectedAnomalyEvent?.id === ev.id
                            ? "border-[#5b9bd5] bg-[#16283d] text-[#e6edf3]"
                            : "border-[#242d3a] bg-[#0b0f14] text-[#c9d1d9]"
                        }`}
                      >
                        {ev.id} ({ev.rawSeverity})
                      </button>
                    ))}
                  </div>
                )}
              </div>

              {anomalyMatchNotice && (
                <div
                  role="status"
                  className="mt-2 rounded border border-[#5a4218] bg-[#2a2110] px-2.5 py-1.5 font-mono text-[11px] text-[#e3b341]"
                >
                  {anomalyMatchNotice}
                </div>
              )}

              {selectedAnomalyEvent && (
                <div className="mt-2 rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <ShieldAlert className="h-3.5 w-3.5 text-[#e3b341]" />
                      <span className="font-mono font-semibold text-[#e6edf3]">
                        {selectedAnomalyEvent.id} · {selectedAnomalyEvent.code}
                      </span>
                      <StatusBadge tone={severityToTone(selectedAnomalyEvent.displaySeverity)}>
                        {selectedAnomalyEvent.rawSeverity}
                      </StatusBadge>
                      {selectedAnomalyEvent.evidenceStrength && (
                        <StatusBadge tone="neutral">
                          {selectedAnomalyEvent.evidenceStrength}
                        </StatusBadge>
                      )}
                    </div>
                    <span className="font-mono text-[10px] text-[#8b949e]">
                      Session {selectedAnomalyEvent.sessionId ?? "N/A"} ·{" "}
                      {formatNsRelative(
                        selectedAnomalyEvent.startTimeNs,
                        samples[0]?.timestamp_ns ?? null,
                      )}
                    </span>
                  </div>
                  <p className="mt-1 text-xs text-[#c9d1d9]">{selectedAnomalyEvent.summary}</p>
                </div>
              )}
            </section>
          )}

          <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
            <div className="space-y-3 xl:col-span-8 2xl:col-span-9">
              <Suspense
                fallback={
                  <div className="flex h-[470px] items-center justify-center rounded border border-[#242d3a] bg-[#090d13] font-mono text-xs text-[#74a9d8]">
                    Loading 3D Three.js Flight Viewport...
                  </div>
                }
              >
                <LazyFlightSceneCanvas
                  samples={samples}
                  playheadNsRef={playheadNsRef}
                  currentSample={currentSample}
                  isPlaying={isPlaying}
                  positionAvailable={summary?.position_available ?? false}
                  orientationAvailable={summary?.orientation_available ?? false}
                  replayAvailable={summary?.replay_available ?? false}
                  anomalyMarkers={sceneAnomalyMarkers}
                  selectedAnomalyId={selectedAnomalyEvent?.id ?? null}
                  onSelectAnomaly={seekToAnomalyEvent}
                />
              </Suspense>

              <ReplayControls
                samples={samples}
                currentIndex={currentIndex}
                isPlaying={isPlaying}
                speed={speed}
                reachedBoundary={reachedBoundary}
                inGapRegion={activePose?.inGapRegion ?? false}
                onTogglePlay={handleTogglePlay}
                onStopReset={handleStopReset}
                onStepBack={handleStepBack}
                onStepForward={handleStepForward}
                onSpeedChange={setSpeed}
                onSeekRelativeTime={handleSeekRelativeTime}
              />
            </div>

            <div className="xl:col-span-4 2xl:col-span-3">
              <TelemetryReadoutPanel sample={currentSample} summary={summary} />
            </div>
          </div>
        </>
      )}

      {/* Bottom Synchronized Charts */}
      {selectedDatasetId && samples.length > 0 && (
        <FlightChartsPanel
          samples={samples}
          currentRelativeTimeS={currentSample?.relative_time_s ?? 0}
          onSeekRelativeTime={handleSeekRelativeTime}
          anomalyMarkers={chartAnomalyMarkers}
        />
      )}

      {/* Limitations & Coordinate Convention Notes */}
      {summary && (
        <section className="rounded border border-[#242d3a] bg-[#0f141b] p-3.5 text-xs">
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div>
              <h3 className="font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
                Coordinate Convention ({summary.coordinate_convention.source_frame} -&gt;{" "}
                {summary.coordinate_convention.target_scene_frame})
              </h3>
              <ul className="mt-1.5 space-y-0.5 font-mono text-[11px] text-[#c9d1d9]">
                {Object.entries(summary.coordinate_convention.position_mapping).map(([k, v]) => (
                  <li key={k}>
                    {k}: {v}
                  </li>
                ))}
                <li>
                  euler_order: {summary.coordinate_convention.attitude_mapping.euler_order} (
                  {summary.coordinate_convention.attitude_mapping.x_pitch_rad},{" "}
                  {summary.coordinate_convention.attitude_mapping.y_yaw_rad},{" "}
                  {summary.coordinate_convention.attitude_mapping.z_roll_rad})
                </li>
              </ul>
            </div>
            <div>
              <h3 className="font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
                Replay Provenance &amp; Limitations
              </h3>
              <ul className="mt-1.5 list-disc space-y-0.5 pl-4 text-[11px] text-[#8b949e]">
                {summary.limitations.map((lim, i) => (
                  <li key={i}>{lim}</li>
                ))}
              </ul>
            </div>
          </div>
        </section>
      )}
    </div>
  );
}
