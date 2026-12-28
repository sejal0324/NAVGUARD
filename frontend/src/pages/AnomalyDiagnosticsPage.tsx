import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  AlertTriangle,
  Cpu,
  FileText,
  Info,
  PlayCircle,
  RefreshCw,
  ShieldAlert,
} from "lucide-react";

import {
  AnomalyAnalysisResponse,
  DiagnosticReportResponse,
  MultiSensorAnalysisResponse,
} from "../api/analysis";
import { JobResultResponse } from "../api/jobs";
import { EvidenceMatrix } from "../components/diagnostics/EvidenceMatrix";
import { JobStatusBanner } from "../components/diagnostics/JobStatusBanner";
import { StatusBadge } from "../components/StatusBadge";
import { useNavguard } from "../context/NavguardContext";
import { useAnalysisJob } from "../hooks/useAnalysisJob";
import {
  formatNsRelative,
  NormalizedDiagnosticEvent,
  normalizeM341Event,
  normalizeM38Diagnostic,
  normalizeM38Event,
  severityToTone,
} from "../utils/anomalyLinks";

type TimelineFilter = "all" | "diagnostics" | "m38_events" | "m341";

export function AnomalyDiagnosticsPage() {
  const navigate = useNavigate();
  const {
    datasetList,
    datasetsLoading,
    refreshDatasets,
    selectedDatasetId,
    selectDataset,
    getCachedDatasetResult,
    recordCompletedJobResult,
    setFocusedReplayAnomaly,
  } = useNavguard();

  const [filterMode, setFilterMode] = useState<TimelineFilter>("all");
  const [selectedEventId, setSelectedEventId] = useState<string | null>(null);

  useEffect(() => {
    setSelectedEventId(null);
  }, [selectedDatasetId]);

  const handleJobCompleted = useCallback(
    (res: JobResultResponse) => {
      recordCompletedJobResult({
        jobId: res.job_id,
        jobType: res.analysis_type,
        datasetId: res.dataset_id,
        completedAtUtc: res.completed_at_utc,
        result: res.result,
      });
    },
    [recordCompletedJobResult],
  );

  const detectorJob = useAnalysisJob({ onCompleted: handleJobCompleted });

  const anomEntry = getCachedDatasetResult(selectedDatasetId, "anomalies");
  const multisensorEntry = getCachedDatasetResult(selectedDatasetId, "multisensor");
  const diagEntry = getCachedDatasetResult(selectedDatasetId, "diagnostics");

  const cachedAnom = anomEntry?.result as unknown as AnomalyAnalysisResponse | null;
  const cachedMultisensor =
    multisensorEntry?.result as unknown as MultiSensorAnalysisResponse | null;
  const cachedDiag = diagEntry?.result as unknown as DiagnosticReportResponse | null;

  const activeM38 = cachedDiag ?? cachedMultisensor;
  const activeM38Entry = cachedDiag ? diagEntry : multisensorEntry;
  const selectedDatasetMeta = useMemo(
    () => datasetList?.datasets.find((d) => d.dataset_id === selectedDatasetId) ?? null,
    [datasetList, selectedDatasetId],
  );

  const triggerDetector = (analysisType: "anomalies" | "multisensor" | "diagnostics") => {
    if (!selectedDatasetId) return;
    void detectorJob.submitDatasetAnalysis(selectedDatasetId, analysisType, {});
  };

  // Chronological unified event & correlated-diagnostic timeline
  const timelineEvents = useMemo<NormalizedDiagnosticEvent[]>(() => {
    const out: NormalizedDiagnosticEvent[] = [];

    if (activeM38) {
      const clock = activeM38.alignment_clock;
      const diagList =
        "diagnostics" in activeM38
          ? activeM38.diagnostics
          : activeM38.correlated_diagnostics ?? [];
      for (const diag of diagList) {
        out.push(normalizeM38Diagnostic(diag, clock));
      }
      for (const ev of activeM38.events ?? []) {
        out.push(normalizeM38Event(ev, clock));
      }
    }

    if (cachedAnom) {
      const clock = cachedAnom.alignment_clock;
      (cachedAnom.events ?? []).forEach((ev, idx) => {
        out.push(normalizeM341Event(ev, idx, clock));
      });
    }

    return out.sort((a, b) => {
      const ta = a.startTimeNs ?? Number.MAX_SAFE_INTEGER;
      const tb = b.startTimeNs ?? Number.MAX_SAFE_INTEGER;
      if (ta !== tb) return ta - tb;
      return a.id.localeCompare(b.id);
    });
  }, [activeM38, cachedAnom]);

  const filteredEvents = useMemo(() => {
    if (filterMode === "diagnostics") {
      return timelineEvents.filter((e) => e.sourceDetector === "M3.8_DIAGNOSTIC");
    }
    if (filterMode === "m38_events") {
      return timelineEvents.filter((e) => e.sourceDetector === "M3.8");
    }
    if (filterMode === "m341") {
      return timelineEvents.filter((e) => e.sourceDetector === "M3.4.1");
    }
    return timelineEvents;
  }, [filterMode, timelineEvents]);

  const originNs = useMemo(() => {
    let minNs: number | null = null;
    for (const ev of timelineEvents) {
      if (ev.startTimeNs !== null) {
        if (minNs === null || ev.startTimeNs < minNs) {
          minNs = ev.startTimeNs;
        }
      }
    }
    return minNs;
  }, [timelineEvents]);

  const selectedEvent =
    filteredEvents.find((e) => e.id === selectedEventId) ??
    timelineEvents.find((e) => e.id === selectedEventId) ??
    filteredEvents[0] ??
    null;

  const inspectInReplay = (ev: NormalizedDiagnosticEvent) => {
    if (!selectedDatasetId) return;
    setFocusedReplayAnomaly({
      datasetId: selectedDatasetId,
      event: ev,
      returnPath: "/anomalies",
    });
    const params = new URLSearchParams({ dataset: selectedDatasetId });
    if (ev.sessionId !== null) params.set("session", String(ev.sessionId));
    if (ev.startTimeNs !== null) params.set("ts", String(ev.startTimeNs));
    params.set("event", ev.id);
    navigate(`/analysis?${params.toString()}`);
  };

  const jobBusy = detectorJob.state.isSubmitting || detectorJob.state.isPolling;
  const highestSev =
    cachedDiag?.highest_severity ??
    (cachedMultisensor?.summary?.highest_severity as string | undefined) ??
    null;

  return (
    <div className="space-y-4">
      {/* A. Detector Selection & Dataset Selector */}
      <section className="rounded border border-[#242d3a] bg-[#0f141b] p-4">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge tone="info">M3.4.1 &amp; M3.8 DIAGNOSTICS</StatusBadge>
              <StatusBadge tone="neutral">EXPLAINABLE RULE-BASED ENGINE</StatusBadge>
              {highestSev && (
                <StatusBadge tone={severityToTone(highestSev)}>
                  HIGHEST SEVERITY: {highestSev}
                </StatusBadge>
              )}
            </div>
            <h2 className="flex items-center gap-2 text-sm font-semibold text-[#e6edf3]">
              <ShieldAlert className="h-4 w-4 text-[#e3b341]" />
              Multi-Sensor Anomaly Diagnostics &amp; Evidence Inspector
            </h2>
            <p className="text-xs text-[#8b949e]">
              Execute M3.4.1 navigation consistency rules, M3.8 cross-sensor detectors, or full
              explainable diagnostic reports via background jobs, then jump directly to 3D replay.
            </p>
          </div>

          <div className="flex flex-wrap items-end gap-2">
            <div className="min-w-[240px]">
              <label
                htmlFor="anom-dataset-select"
                className="mb-1 block font-mono text-[10px] uppercase tracking-wider text-[#8b949e]"
              >
                Selected Dataset
              </label>
              <div className="flex items-center gap-1.5">
                <select
                  id="anom-dataset-select"
                  value={selectedDatasetId ?? ""}
                  onChange={(e) => selectDataset(e.target.value || null)}
                  disabled={datasetsLoading}
                  className="w-full rounded border border-[#242d3a] bg-[#0b0f14] px-2.5 py-1.5 font-mono text-xs text-[#e6edf3] focus:border-[#5b9bd5] focus:outline-none"
                >
                  <option value="">-- Select dataset --</option>
                  {(datasetList?.datasets ?? []).map((ds) => (
                    <option key={ds.dataset_id} value={ds.dataset_id}>
                      {ds.dataset_id} [{ds.source_kind === "upload" ? "UPLOAD" : "WORKSPACE RO"}]
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  onClick={() => void refreshDatasets()}
                  aria-label="Refresh datasets"
                  className="rounded border border-[#242d3a] bg-[#0b0f14] p-1.5 text-[#8b949e] hover:text-[#e6edf3]"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${datasetsLoading ? "animate-spin" : ""}`} />
                </button>
              </div>
            </div>

            <button
              type="button"
              disabled={!selectedDatasetId || jobBusy}
              onClick={() => triggerDetector("anomalies")}
              className="inline-flex items-center gap-1.5 rounded border border-[#242d3a] bg-[#0d1117] px-2.5 py-1.5 font-mono text-xs text-[#c9d1d9] hover:border-[#344154] hover:bg-[#161c25] disabled:cursor-not-allowed disabled:opacity-45"
            >
              <AlertTriangle className="h-3.5 w-3.5" />
              Run M3.4.1 Detector
            </button>

            <button
              type="button"
              disabled={!selectedDatasetId || jobBusy}
              onClick={() => triggerDetector("multisensor")}
              className="inline-flex items-center gap-1.5 rounded border border-[#242d3a] bg-[#0d1117] px-2.5 py-1.5 font-mono text-xs text-[#c9d1d9] hover:border-[#344154] hover:bg-[#161c25] disabled:cursor-not-allowed disabled:opacity-45"
            >
              <Cpu className="h-3.5 w-3.5" />
              Run M3.8 Multi-Sensor
            </button>

            <button
              type="button"
              disabled={!selectedDatasetId || jobBusy}
              onClick={() => triggerDetector("diagnostics")}
              className="inline-flex items-center gap-1.5 rounded border border-[#2f5b88] bg-[#162b40] px-3 py-1.5 font-mono text-xs font-medium text-[#e6edf3] hover:bg-[#1c3854] disabled:cursor-not-allowed disabled:opacity-45"
            >
              <FileText className="h-3.5 w-3.5" />
              Generate Diagnostic Report
            </button>
          </div>
        </div>
      </section>

      <JobStatusBanner
        jobState={detectorJob.state}
        onCancel={() => void detectorJob.requestCancel()}
        title="Detector Job Execution"
      />

      {/* Diagnostic Provenance & Detector Lineage */}
      {selectedDatasetId && (activeM38 || cachedAnom) && (
        <section
          aria-label="Diagnostic provenance"
          className="rounded border border-[#242d3a] bg-[#0f141b] p-3.5 text-xs"
        >
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <h3 className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
              <Info className="h-3.5 w-3.5 text-[#5b9bd5]" />
              Diagnostic Provenance &amp; Detector Separation
            </h3>
            <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10px]">
              {cachedAnom && (
                <StatusBadge tone="info">
                  M3.4.1 ({cachedAnom.detector_version}): {cachedAnom.events.length} event(s)
                </StatusBadge>
              )}
              {activeM38 && (
                <StatusBadge tone={cachedDiag ? "healthy" : "info"}>
                  {cachedDiag ? "M3.8 Diagnostic Report" : "M3.8 Multi-Sensor"} (
                  {activeM38.detector_version}): {activeM38.events.length} event(s)
                  {cachedDiag ? ` / ${cachedDiag.diagnostics.length} diag(s)` : ""}
                </StatusBadge>
              )}
            </div>
          </div>

          <div className="grid grid-cols-1 gap-2 rounded border border-[#1c2430] bg-[#0b0f14] p-2.5 font-mono text-[11px] sm:grid-cols-2 lg:grid-cols-4">
            <div>
              <span className="text-[#8b949e]">Dataset &amp; Schema:</span>{" "}
              <span className="text-[#e6edf3]">{selectedDatasetId}</span>{" "}
              <span className="text-[#74a9d8]">
                [
                {activeM38?.schema_version ??
                  cachedAnom?.schema_version ??
                  selectedDatasetMeta?.schema_version ??
                  "unknown"}
                ]
              </span>
            </div>
            <div>
              <span className="text-[#8b949e]">Result Source / Job:</span>{" "}
              <span className="text-[#e6edf3]">
                {activeM38Entry
                  ? `${activeM38Entry.jobType} · ${activeM38Entry.jobId}`
                  : anomEntry
                    ? `${anomEntry.jobType} · ${anomEntry.jobId}`
                    : "In-session cache"}
              </span>
            </div>
            <div>
              <span className="text-[#8b949e]">Analysis Status / Timestamp:</span>{" "}
              <span className="text-[#e6edf3]">
                {cachedDiag?.overall_status ??
                  (typeof cachedMultisensor?.summary?.overall_status === "string"
                    ? cachedMultisensor.summary.overall_status
                    : cachedAnom
                      ? "m341_completed"
                      : "completed")}{" "}
                ·{" "}
                {activeM38Entry?.completedAtUtc ??
                  anomEntry?.completedAtUtc ??
                  "Timestamp unavailable"}
              </span>
            </div>
            <div>
              <span className="text-[#8b949e]">Clock &amp; Source SHA-256:</span>{" "}
              <span className="text-[#e6edf3]">
                {activeM38?.alignment_clock ?? cachedAnom?.alignment_clock ?? "N/A"} ·{" "}
                {(activeM38?.sha256 ?? cachedAnom?.sha256 ?? selectedDatasetMeta?.sha256 ?? "").slice(
                  0,
                  10,
                ) || "N/A"}
              </span>
            </div>
          </div>

          {(() => {
            const m38ProvCfg =
              activeM38?.provenance &&
              typeof activeM38.provenance.config === "object" &&
              activeM38.provenance.config !== null
                ? (activeM38.provenance.config as Record<string, unknown>)
                : null;
            const m341ProvCfg =
              cachedAnom?.provenance &&
              typeof cachedAnom.provenance.config === "object" &&
              cachedAnom.provenance.config !== null
                ? (cachedAnom.provenance.config as Record<string, unknown>)
                : null;
            const combinedLimitations = Array.from(
              new Set([
                ...(activeM38?.limitations ?? []),
                ...(cachedAnom?.limitations ?? []),
              ]),
            );
            return (
              <div className="mt-2 grid grid-cols-1 gap-2 text-[11px] lg:grid-cols-2">
                <div className="min-w-0 break-words rounded border border-[#1c2430] bg-[#0b0f14] px-2.5 py-2 font-mono text-[10px] text-[#8b949e]">
                  <span className="text-[#c9d1d9]">Configured Detector Thresholds:</span>{" "}
                  {m38ProvCfg
                    ? Object.entries(m38ProvCfg)
                        .map(([k, v]) => `${k}=${JSON.stringify(v)}`)
                        .join(" · ")
                    : m341ProvCfg
                      ? Object.entries(m341ProvCfg)
                          .map(([k, v]) => `${k}=${JSON.stringify(v)}`)
                          .join(" · ")
                      : "Backend default deterministic configuration"}
                </div>
                <div className="min-w-0 break-words rounded border border-[#1c2430] bg-[#0b0f14] px-2.5 py-2 font-mono text-[10px] text-[#8b949e]">
                  <span className="text-[#c9d1d9]">Recorded Limitations / Missing Streams:</span>{" "}
                  {activeM38 && activeM38.missing_message_streams.length > 0
                    ? `Missing streams: ${activeM38.missing_message_streams.join(", ")}. `
                    : ""}
                  {combinedLimitations[0] ?? "No additional limitations returned."}
                </div>
              </div>
            );
          })()}
        </section>
      )}

      {!selectedDatasetId && (
        <div className="rounded border border-[#242d3a] bg-[#0f141b] p-8 text-center text-xs text-[#8b949e]">
          Select a dataset above and launch an M3.4.1, M3.8, or Diagnostic Report job.
        </div>
      )}

      {/* B + D: Chronological Event Timeline & Explainable Detail */}
      {selectedDatasetId && (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
          {/* Timeline */}
          <section
            aria-label="Chronological anomaly event timeline"
            className="rounded border border-[#242d3a] bg-[#0f141b] p-3.5 lg:col-span-5"
          >
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
                Chronological Event Timeline ({filteredEvents.length})
              </h3>
              <div className="flex flex-wrap gap-1">
                {(
                  [
                    { id: "all", label: "All" },
                    { id: "diagnostics", label: "M3.8 Diag" },
                    { id: "m38_events", label: "M3.8 Events" },
                    { id: "m341", label: "M3.4.1" },
                  ] as const
                ).map((tab) => (
                  <button
                    key={tab.id}
                    type="button"
                    onClick={() => setFilterMode(tab.id)}
                    className={`rounded border px-2 py-0.5 font-mono text-[10px] ${
                      filterMode === tab.id
                        ? "border-[#5b9bd5] bg-[#16283d] text-[#e6edf3]"
                        : "border-[#242d3a] bg-[#0b0f14] text-[#8b949e]"
                    }`}
                  >
                    {tab.label}
                  </button>
                ))}
              </div>
            </div>

            {!activeM38 && !cachedAnom ? (
              <div className="space-y-2 rounded border border-dashed border-[#242d3a] bg-[#0b0f14] p-5 text-left font-mono text-xs text-[#8b949e]">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-[#e6edf3]">
                    ANALYSIS NOT EXECUTED YET
                  </span>
                  <StatusBadge tone={jobBusy ? "info" : "neutral"}>
                    {detectorJob.state.statusResponse?.status?.toUpperCase() ?? "NOT RUN"}
                  </StatusBadge>
                </div>
                <p>
                  No M3.4.1 or M3.8 detector results are cached for{" "}
                  <span className="text-[#e6edf3]">{selectedDatasetId}</span>. Launch one of the
                  detectors above to populate events, provenance, and the evidence matrix.
                </p>
              </div>
            ) : filteredEvents.length === 0 ? (
              (() => {
                const hasMissingStreams = Boolean(
                  activeM38 && activeM38.missing_message_streams.length > 0,
                );
                const otherEventsExist = timelineEvents.length > 0;
                const overall = cachedDiag?.overall_status ??
                  (typeof cachedMultisensor?.summary?.overall_status === "string"
                    ? cachedMultisensor.summary.overall_status
                    : null);
                const isInsufficient =
                  hasMissingStreams || overall === "insufficient_evidence";
                return (
                  <div className="space-y-2 rounded border border-dashed border-[#242d3a] bg-[#0b0f14] p-4 text-left font-mono text-xs text-[#c9d1d9]">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-semibold text-[#e6edf3]">
                        {otherEventsExist
                          ? `NO ITEMS IN FILTER VIEW (${filterMode.toUpperCase()})`
                          : isInsufficient
                            ? "INSUFFICIENT TELEMETRY / NO EVENTS TRIGGERED"
                            : "COMPLETED — ZERO EVENTS MATCHED THRESHOLDS"}
                      </span>
                      <StatusBadge tone={isInsufficient ? "warning" : "neutral"}>
                        {isInsufficient ? "INCOMPLETE EVIDENCE" : "0 MATCHED EVENTS"}
                      </StatusBadge>
                    </div>
                    {otherEventsExist ? (
                      <div className="space-y-1.5 text-[11px] text-[#8b949e]">
                        <p>
                          Filter <span className="text-[#e6edf3]">{filterMode}</span> matched 0
                          items, while {timelineEvents.length} item(s) exist in other detector
                          views for <span className="text-[#e6edf3]">{selectedDatasetId}</span>.
                        </p>
                        <button
                          type="button"
                          onClick={() => setFilterMode("all")}
                          className="rounded border border-[#2d4f73] bg-[#132234] px-2 py-0.5 text-[10px] text-[#74a9d8] hover:bg-[#192d45]"
                        >
                          Show All ({timelineEvents.length}) Events
                        </button>
                      </div>
                    ) : (
                      <div className="space-y-1.5 text-[11px] text-[#8b949e]">
                        <p>
                          Dataset <span className="text-[#e6edf3]">{selectedDatasetId}</span>{" "}
                          completed under{" "}
                          <span className="text-[#e6edf3]">
                            {[
                              cachedAnom ? `M3.4.1 (${cachedAnom.detector_version})` : null,
                              activeM38
                                ? `${cachedDiag ? "M3.8 Diagnostics" : "M3.8 Multi-Sensor"} (${activeM38.detector_version})`
                                : null,
                            ]
                              .filter(Boolean)
                              .join(" + ")}
                          </span>{" "}
                          with job status <span className="text-[#56d364]">COMPLETED</span> and 0
                          events exceeding configured rule thresholds.
                        </p>
                        {hasMissingStreams && (
                          <p className="text-[#e3b341]">
                            Missing MAVLink streams:{" "}
                            {activeM38!.missing_message_streams.join(", ")}.
                          </p>
                        )}
                        <p className="text-[#e3b341]">
                          Zero detected events mean no configured threshold rules fired — they do NOT
                          prove flight safety, sensor integrity, or absence of sub-threshold faults
                          or undetectable spoofing.
                        </p>
                      </div>
                    )}
                  </div>
                );
              })()
            ) : (
              <div className="max-h-[540px] space-y-2 overflow-y-auto pr-1">
                {filteredEvents.map((ev) => {
                  const isSelected = selectedEvent?.id === ev.id;
                  return (
                    <div
                      key={`${ev.sourceDetector}-${ev.id}`}
                      className={`rounded border p-2.5 transition-colors ${
                        isSelected
                          ? "border-[#5b9bd5] bg-[#132232]"
                          : "border-[#242d3a] bg-[#0b0f14] hover:border-[#344154]"
                      }`}
                    >
                      <button
                        type="button"
                        onClick={() => setSelectedEventId(ev.id)}
                        className="w-full text-left"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-1.5">
                          <span className="font-mono text-xs font-semibold text-[#e6edf3]">
                            {ev.id} · {ev.code}
                          </span>
                          <div className="flex items-center gap-1">
                            {ev.evidenceStrength && (
                              <StatusBadge tone="neutral">{ev.evidenceStrength}</StatusBadge>
                            )}
                            <StatusBadge tone={severityToTone(ev.displaySeverity)}>
                              {ev.rawSeverity}
                            </StatusBadge>
                          </div>
                        </div>

                        <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 font-mono text-[10px] text-[#8b949e]">
                          <span>Detector: {ev.sourceDetector}</span>
                          <span>Cat: {ev.category}</span>
                          <span>
                            Sess: {ev.sessionId ?? "N/A"} ({ev.srcSystem ?? "?"},
                            {ev.srcComponent ?? "?"})
                          </span>
                        </div>

                        <div className="mt-1 font-mono text-[10px] text-[#74a9d8]">
                          Signals:{" "}
                          {ev.contributingSignals.length > 0
                            ? ev.contributingSignals.join(", ")
                            : "N/A"}
                        </div>

                        <div className="mt-1 font-mono text-[10px] tabular-nums text-[#8b949e]">
                          Start: {formatNsRelative(ev.startTimeNs, originNs)}
                          {ev.durationS !== null ? ` · Dur: ${ev.durationS.toFixed(2)}s` : ""}
                        </div>
                      </button>

                      <div className="mt-2 flex items-center justify-end">
                        <button
                          type="button"
                          onClick={() => inspectInReplay(ev)}
                          className="inline-flex items-center gap-1 rounded border border-[#2f5b88] bg-[#162b40] px-2 py-0.5 font-mono text-[10px] text-[#e6edf3] hover:bg-[#1c3854]"
                        >
                          <PlayCircle className="h-3 w-3" />
                          Inspect in 3D Replay
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </section>

          {/* D. Explainable Diagnostic Detail */}
          <section
            aria-label="Explainable diagnostic detail"
            className="rounded border border-[#242d3a] bg-[#0f141b] p-4 lg:col-span-7"
          >
            {!selectedEvent ? (
              <div className="flex h-full min-h-[260px] items-center justify-center font-mono text-xs text-[#8b949e]">
                Select an anomaly or diagnostic event from the timeline to inspect full
                explainability details.
              </div>
            ) : (
              <div className="space-y-3.5 text-xs">
                <div className="flex flex-wrap items-start justify-between gap-2 border-b border-[#1c2430] pb-3">
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-sm font-semibold text-[#e6edf3]">
                        {selectedEvent.id} — {selectedEvent.code}
                      </span>
                      <StatusBadge tone={severityToTone(selectedEvent.displaySeverity)}>
                        {selectedEvent.rawSeverity}
                      </StatusBadge>
                      {selectedEvent.evidenceStrength && (
                        <StatusBadge tone="info">
                          EVIDENCE: {selectedEvent.evidenceStrength}
                        </StatusBadge>
                      )}
                    </div>
                    <div className="mt-1 font-mono text-[11px] text-[#8b949e]">
                      Source: {selectedEvent.sourceDetector} · Category: {selectedEvent.category} ·
                      Session {selectedEvent.sessionId ?? "N/A"} (sys={selectedEvent.srcSystem ?? "?"},
                      comp={selectedEvent.srcComponent ?? "?"})
                    </div>
                  </div>

                  <button
                    type="button"
                    onClick={() => inspectInReplay(selectedEvent)}
                    className="inline-flex items-center gap-1.5 rounded border border-[#2f5b88] bg-[#162b40] px-3 py-1.5 font-mono text-xs font-medium text-[#e6edf3] hover:bg-[#1c3854]"
                  >
                    <PlayCircle className="h-3.5 w-3.5" />
                    Inspect Moment in 3D Replay
                  </button>
                </div>

                <div className="grid grid-cols-1 gap-2 rounded border border-[#1c2430] bg-[#0b0f14] p-2.5 font-mono text-[11px] sm:grid-cols-2">
                  <div>
                    <span className="text-[#8b949e]">Start:</span>{" "}
                    <span className="text-[#e6edf3]">
                      {formatNsRelative(selectedEvent.startTimeNs, originNs)}
                    </span>
                  </div>
                  <div>
                    <span className="text-[#8b949e]">End:</span>{" "}
                    <span className="text-[#e6edf3]">
                      {formatNsRelative(selectedEvent.endTimeNs, originNs)}
                    </span>
                  </div>
                </div>

                {/* 1. What happened */}
                <div>
                  <h4 className="font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
                    1. What Happened
                  </h4>
                  <p className="mt-1 text-[#e6edf3]">{selectedEvent.summary}</p>
                </div>

                {/* 2. What was observed */}
                <div>
                  <h4 className="font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
                    2. What Was Observed
                  </h4>
                  <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[#c9d1d9]">
                    {selectedEvent.whatWasObserved.map((item, idx) => (
                      <li key={idx}>{item}</li>
                    ))}
                  </ul>
                  {Object.keys(selectedEvent.evidence).length > 0 && (
                    <pre className="mt-1.5 max-h-36 overflow-auto rounded border border-[#1c2430] bg-[#0b0f14] p-2 font-mono text-[10px] text-[#c9d1d9]">
                      {JSON.stringify(selectedEvent.evidence, null, 2)}
                    </pre>
                  )}
                </div>

                {/* 3. Why flagged */}
                <div>
                  <h4 className="font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
                    3. Why Flagged
                  </h4>
                  <p className="mt-1 text-[#c9d1d9]">
                    {selectedEvent.whyClassified ?? selectedEvent.explanation}
                  </p>
                </div>

                {/* 4 & 5. Supporting vs Unavailable Sensors */}
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                    <h4 className="font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
                      4. Supporting Sensors / Signals
                    </h4>
                    <div className="mt-1.5 flex flex-wrap gap-1.5">
                      {selectedEvent.contributingSignals.map((sig) => (
                        <StatusBadge
                          key={sig}
                          tone={sig === "estimator" ? "warning" : "info"}
                        >
                          {sig}
                        </StatusBadge>
                      ))}
                    </div>
                    {selectedEvent.independentPhysicalSensorCount !== null && (
                      <div className="mt-2 font-mono text-[11px] text-[#c9d1d9]">
                        Independent physical sensor families:{" "}
                        <span className="text-[#e6edf3]">
                          {selectedEvent.independentPhysicalSensorCount}
                        </span>
                      </div>
                    )}
                    {selectedEvent.includesEstimatorEvidence && (
                      <div className="mt-1 font-mono text-[10px] text-[#e3b341]">
                        Includes coupled EKF2 estimator state (does NOT count as a second
                        independent physical sensor).
                      </div>
                    )}
                  </div>

                  <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                    <h4 className="font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
                      5. Unavailable / Missing Sensors
                    </h4>
                    <ul className="mt-1.5 list-disc space-y-0.5 pl-4 text-[11px] text-[#e3b341]">
                      {selectedEvent.missingEvidence.length > 0 ? (
                        selectedEvent.missingEvidence.map((m, idx) => <li key={idx}>{m}</li>)
                      ) : activeM38 && activeM38.missing_message_streams.length > 0 ? (
                        activeM38.missing_message_streams.map((ms) => (
                          <li key={ms}>Stream missing: {ms}</li>
                        ))
                      ) : (
                        <li className="text-[#8b949e]">No missing sensor streams reported.</li>
                      )}
                    </ul>
                  </div>
                </div>

                {/* 6 & 7. Alternative Explanations & What Cannot Be Concluded */}
                <div className="grid grid-cols-1 gap-3 border-t border-[#1c2430] pt-3 sm:grid-cols-2">
                  <div>
                    <h4 className="font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
                      6. Alternative Explanations
                    </h4>
                    <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[11px] text-[#c9d1d9]">
                      {selectedEvent.alternativeExplanations.length > 0 ? (
                        selectedEvent.alternativeExplanations.map((alt, i) => (
                          <li key={i}>{alt}</li>
                        ))
                      ) : (
                        <li className="text-[#8b949e]">
                          Not enumerated on this low-level event; inspect parent M3.8 Diagnostic
                          narrative if correlated.
                        </li>
                      )}
                    </ul>
                  </div>
                  <div>
                    <h4 className="font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
                      7. What Cannot Be Concluded
                    </h4>
                    <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[11px] text-[#ff7b72]">
                      {(selectedEvent.cannotConclude.length > 0
                        ? selectedEvent.cannotConclude
                        : selectedEvent.limitations
                      ).map((lim, i) => (
                        <li key={i}>{lim}</li>
                      ))}
                    </ul>
                  </div>
                </div>
              </div>
            )}
          </section>
        </div>
      )}

      {/* C. Multi-Sensor Evidence Matrix */}
      {selectedDatasetId && (activeM38 || cachedAnom) && (
        <EvidenceMatrix
          events={timelineEvents}
          sensorAvailability={activeM38?.sensor_availability ?? null}
          multisensorFeatureSummary={activeM38?.multisensor_feature_summary ?? null}
          provenanceConfig={
            activeM38?.provenance &&
            typeof activeM38.provenance.config === "object" &&
            activeM38.provenance.config !== null
              ? (activeM38.provenance.config as Record<string, unknown>)
              : null
          }
          m38Evaluated={Boolean(activeM38)}
          missingMessageStreams={activeM38?.missing_message_streams ?? []}
          onSelectEvent={(ev) => setSelectedEventId(ev.id)}
        />
      )}
    </div>
  );
}
