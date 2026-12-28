import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  Download,
  FileText,
  PlayCircle,
  Printer,
  RefreshCw,
  RotateCcw,
} from "lucide-react";

import {
  DiagnosticReportResponse,
  UnifiedAnomalyEventModel,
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
  normalizeM38Diagnostic,
  normalizeM38Event,
  severityToTone,
} from "../utils/anomalyLinks";

export function ReportsPage() {
  const navigate = useNavigate();
  const {
    datasetList,
    datasetsLoading,
    datasetsError,
    refreshDatasets,
    selectedDatasetId,
    selectDataset,
    getCachedDatasetResult,
    recordCompletedJobResult,
    setFocusedReplayAnomaly,
  } = useNavguard();

  const [severityFilter, setSeverityFilter] = useState<string>("all");
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [expandedCardIds, setExpandedCardIds] = useState<Record<string, boolean>>({});
  const [showRawEventsTable, setShowRawEventsTable] = useState<boolean>(false);

  const handleReportComplete = useCallback(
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

  const reportJob = useAnalysisJob({ onCompleted: handleReportComplete });

  const cachedEntry = getCachedDatasetResult(selectedDatasetId, "diagnostics");
  const report =
    cachedEntry && cachedEntry.datasetId === selectedDatasetId
      ? (cachedEntry.result as unknown as DiagnosticReportResponse)
      : null;

  const selectedDatasetMeta = useMemo(
    () => datasetList?.datasets.find((d) => d.dataset_id === selectedDatasetId) ?? null,
    [datasetList, selectedDatasetId],
  );

  // Reset per-report UI controls when dataset or report changes
  useEffect(() => {
    setSeverityFilter("all");
    setSearchQuery("");
    setShowRawEventsTable(false);
    if (report && report.diagnostics.length > 0) {
      const initialExpanded: Record<string, boolean> = {};
      report.diagnostics.slice(0, 3).forEach((d) => {
        initialExpanded[d.diagnostic_id] = true;
      });
      setExpandedCardIds(initialExpanded);
    } else {
      setExpandedCardIds({});
    }
  }, [selectedDatasetId, cachedEntry?.jobId, report]);

  const triggerReportGeneration = () => {
    if (!selectedDatasetId || reportJob.state.isSubmitting || reportJob.state.isPolling) return;
    void reportJob.submitDatasetAnalysis(selectedDatasetId, "diagnostics", {});
  };

  const originNs = useMemo(() => {
    if (!report) return null;
    let minNs: number | null = null;
    for (const d of report.diagnostics) {
      if (typeof d.start_time === "number" && (minNs === null || d.start_time < minNs)) {
        minNs = d.start_time;
      }
    }
    for (const ev of report.events) {
      if (typeof ev.start_time === "number" && (minNs === null || ev.start_time < minNs)) {
        minNs = ev.start_time;
      }
    }
    return minNs;
  }, [report]);

  const eventsById = useMemo(() => {
    const map: Record<string, UnifiedAnomalyEventModel> = {};
    if (!report) return map;
    for (const ev of report.events) {
      map[ev.event_id] = ev;
    }
    return map;
  }, [report]);

  const normalizedEvents = useMemo<NormalizedDiagnosticEvent[]>(() => {
    if (!report) return [];
    const out: NormalizedDiagnosticEvent[] = [];
    for (const d of report.diagnostics) {
      out.push(normalizeM38Diagnostic(d, report.alignment_clock));
    }
    for (const ev of report.events) {
      out.push(normalizeM38Event(ev, report.alignment_clock));
    }
    return out;
  }, [report]);

  const filteredDiagnostics = useMemo(() => {
    if (!report) return [];
    const q = searchQuery.trim().toLowerCase();
    return report.diagnostics.filter((d) => {
      if (severityFilter !== "all" && d.severity !== severityFilter) return false;
      if (!q) return true;
      return (
        d.diagnostic_id.toLowerCase().includes(q) ||
        d.correlation_type.toLowerCase().includes(q) ||
        d.summary.toLowerCase().includes(q) ||
        d.event_codes.some((c) => c.toLowerCase().includes(q)) ||
        d.contributing_signals.some((s) => s.toLowerCase().includes(q))
      );
    });
  }, [report, severityFilter, searchQuery]);

  const toggleCardExpanded = (diagnosticId: string) => {
    setExpandedCardIds((prev) => ({
      ...prev,
      [diagnosticId]: !prev[diagnosticId],
    }));
  };

  const setAllCardsExpanded = (expanded: boolean) => {
    if (!report) return;
    const next: Record<string, boolean> = {};
    for (const d of report.diagnostics) {
      next[d.diagnostic_id] = expanded;
    }
    setExpandedCardIds(next);
  };

  const handleDownloadJson = () => {
    if (!report) return;
    const exportPayload = {
      exported_at_utc: new Date().toISOString(),
      job_id: cachedEntry?.jobId ?? null,
      completed_at_utc: cachedEntry?.completedAtUtc ?? null,
      report,
    };
    const blob = new Blob([JSON.stringify(exportPayload, null, 2)], {
      type: "application/json",
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${report.dataset_id}_diagnostic_report.json`;
    link.click();
    URL.revokeObjectURL(url);
  };

  const handlePrint = () => {
    setAllCardsExpanded(true);
    setTimeout(() => {
      window.print();
    }, 50);
  };

  const openDiagnosticInReplay = (diagIdx: number) => {
    if (!report || !selectedDatasetId) return;
    const diag = report.diagnostics[diagIdx];
    if (!diag) return;
    const normalized = normalizeM38Diagnostic(diag, report.alignment_clock);
    setFocusedReplayAnomaly({
      datasetId: selectedDatasetId,
      event: normalized,
      returnPath: "/reports",
    });
    const params = new URLSearchParams({ dataset: selectedDatasetId });
    if (normalized.sessionId !== null) params.set("session", String(normalized.sessionId));
    if (normalized.startTimeNs !== null) params.set("ts", String(normalized.startTimeNs));
    params.set("event", normalized.id);
    navigate(`/analysis?${params.toString()}`);
  };

  const jobBusy = reportJob.state.isSubmitting || reportJob.state.isPolling;

  const provenanceConfig =
    report?.provenance &&
    typeof report.provenance.config === "object" &&
    report.provenance.config !== null
      ? (report.provenance.config as Record<string, unknown>)
      : null;

  const sensorGroupSummary = useMemo(() => {
    if (!report) return null;
    const mfs = report.multisensor_feature_summary as Record<string, unknown> | undefined;
    const imuFeat =
      mfs && typeof mfs.imu_features === "object" && mfs.imu_features !== null
        ? (mfs.imu_features as Record<string, unknown>)
        : null;
    const navFeat =
      mfs && typeof mfs.nav_features === "object" && mfs.nav_features !== null
        ? (mfs.nav_features as Record<string, unknown>)
        : null;
    const missingCount = report.missing_message_streams.length;
    const estMatched =
      typeof navFeat?.est_matched_count === "number" ? navFeat.est_matched_count : null;
    const imuAligned =
      typeof imuFeat?.imu_rows_aligned === "number" ? imuFeat.imu_rows_aligned : null;

    return {
      physicalFamiliesChecked: [
        !report.missing_message_streams.includes("GPS_RAW_INT") ? "GPS" : null,
        imuAligned && imuAligned > 0 ? "Accel / Gyro / Mag / Baro (HIGHRES_IMU)" : null,
      ].filter(Boolean) as string[],
      estimatorStatus:
        report.missing_message_streams.includes("ESTIMATOR_STATUS")
          ? "UNAVAILABLE"
          : estMatched !== null && estMatched > 0
            ? `COUPLED EKF2 (${estMatched.toLocaleString()} matched rows — NOT independent)`
            : "NO MATCHED EKF2 ROWS",
      supportingTelemetry:
        report.missing_message_streams.includes("SYS_STATUS")
          ? "SYS_STATUS MISSING"
          : "SYS_STATUS & Alignment Quality Audited",
      missingCount,
    };
  }, [report]);

  return (
    <div className="space-y-4">
      {/* A. Report Generation Control Bar */}
      <section className="rounded border border-[#242d3a] bg-[#0f141b] p-4">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge tone="info">M3.8 DIAGNOSTIC REPORT VIEWER</StatusBadge>
              <StatusBadge tone="neutral">EXPLAINABLE DETERMINISTIC OUTPUT</StatusBadge>
              {report && (
                <StatusBadge tone={severityToTone(report.highest_severity)}>
                  HIGHEST SEVERITY: {report.highest_severity}
                </StatusBadge>
              )}
            </div>
            <h2 className="flex items-center gap-2 text-sm font-semibold text-[#e6edf3]">
              <FileText className="h-4 w-4 text-[#5b9bd5]" />
              Explainable UAV Navigation &amp; Multi-Sensor Diagnostic Report
            </h2>
            <p className="text-xs text-[#8b949e]">
              Generate and audit official M3.8 diagnostic narratives, multi-sensor evidence tables,
              alternative explanations, explicit limitations, and exportable JSON/print artifacts.
            </p>
          </div>

          <div className="flex flex-wrap items-end gap-2 print:hidden">
            <div className="min-w-[240px]">
              <label
                htmlFor="report-dataset-select"
                className="mb-1 block font-mono text-[10px] uppercase tracking-wider text-[#8b949e]"
              >
                Selected Dataset
              </label>
              <div className="flex items-center gap-1.5">
                <select
                  id="report-dataset-select"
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
                  aria-label="Refresh dataset registry"
                  className="rounded border border-[#242d3a] bg-[#0b0f14] p-1.5 text-[#8b949e] hover:text-[#e6edf3]"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${datasetsLoading ? "animate-spin" : ""}`} />
                </button>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                disabled={!selectedDatasetId || jobBusy}
                onClick={triggerReportGeneration}
                className="inline-flex items-center gap-1.5 whitespace-nowrap rounded border border-[#2f5b88] bg-[#162b40] px-3 py-1.5 font-mono text-xs font-medium text-[#e6edf3] hover:bg-[#1c3854] disabled:cursor-not-allowed disabled:opacity-45"
              >
                <FileText className="h-3.5 w-3.5 shrink-0" />
                Generate Diagnostic Report
              </button>

              {(reportJob.state.error || reportJob.state.statusResponse?.status === "cancelled") &&
                selectedDatasetId && (
                  <button
                    type="button"
                    disabled={jobBusy}
                    onClick={triggerReportGeneration}
                    className="inline-flex items-center gap-1 whitespace-nowrap rounded border border-[#5e4716] bg-[#272010] px-2.5 py-1.5 font-mono text-xs text-[#e3b341] hover:bg-[#352b16]"
                  >
                    <RotateCcw className="h-3.5 w-3.5 shrink-0" />
                    Retry
                  </button>
                )}

              {report && (
                <>
                  <button
                    type="button"
                    onClick={handleDownloadJson}
                    className="inline-flex items-center gap-1.5 whitespace-nowrap rounded border border-[#242d3a] bg-[#0b0f14] px-2.5 py-1.5 font-mono text-xs text-[#74a9d8] hover:border-[#5b9bd5]"
                  >
                    <Download className="h-3.5 w-3.5 shrink-0" />
                    Download JSON
                  </button>
                  <button
                    type="button"
                    onClick={handlePrint}
                    className="inline-flex items-center gap-1.5 whitespace-nowrap rounded border border-[#242d3a] bg-[#0b0f14] px-2.5 py-1.5 font-mono text-xs text-[#c9d1d9] hover:border-[#344154]"
                  >
                    <Printer className="h-3.5 w-3.5 shrink-0" />
                    Print Report
                  </button>
                </>
              )}
            </div>
          </div>
        </div>

        {datasetsError && (
          <div
            role="alert"
            className="mt-3 flex items-center justify-between gap-2 rounded border border-[#6e2c2a] bg-[#241314] p-2.5 font-mono text-xs text-[#ff7b72]"
          >
            <span>Failed to load dataset list: {datasetsError}</span>
            <button
              type="button"
              onClick={() => void refreshDatasets()}
              className="rounded border border-[#6e2c2a] bg-[#1a0d0e] px-2 py-0.5 text-[11px]"
            >
              Retry
            </button>
          </div>
        )}
      </section>

      <JobStatusBanner
        jobState={reportJob.state}
        onCancel={() => void reportJob.requestCancel()}
        title="Diagnostic Report Job"
      />

      {!selectedDatasetId && (
        <section className="rounded border border-dashed border-[#242d3a] bg-[#0f141b] p-8 text-center">
          <div className="font-mono text-xs font-semibold text-[#e6edf3]">
            NO DATASET SELECTED FOR DIAGNOSTIC REPORT
          </div>
          <p className="mt-1.5 text-xs text-[#8b949e]">
            Choose an uploaded or workspace dataset above and click{" "}
            <span className="font-mono text-[#c9d1d9]">Generate Diagnostic Report</span> to execute
            the M3.8 backend pipeline.
          </p>
        </section>
      )}

      {selectedDatasetId && !report && !jobBusy && (
        <section className="rounded border border-dashed border-[#242d3a] bg-[#0f141b] p-8 text-center">
          <div className="font-mono text-xs font-semibold text-[#e6edf3]">
            NO DIAGNOSTIC REPORT CACHED FOR {selectedDatasetId}
          </div>
          <p className="mt-1.5 text-xs text-[#8b949e]">
            Click <span className="font-mono text-[#c9d1d9]">Generate Diagnostic Report</span> to
            run M3.8 evaluation and populate correlated diagnostics, sensor evidence, and
            limitations for this dataset.
          </p>
        </section>
      )}

      {selectedDatasetId && report && (
        <>
          {/* B. Report Overview */}
          <section
            aria-label="Diagnostic report overview"
            className="rounded border border-[#242d3a] bg-[#0f141b] p-4 space-y-3"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#1c2430] pb-2.5">
              <div>
                <h3 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
                  B. Report Overview &amp; Provenance
                </h3>
                <p className="mt-0.5 font-mono text-[11px] text-[#8b949e]">
                  {report.report_type} · Overall status:{" "}
                  <span className="text-[#e6edf3]">{report.overall_status}</span>
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                {report.is_degraded_clock && (
                  <StatusBadge tone="warning">DEGRADED UTC CLOCK FALLBACK</StatusBadge>
                )}
                <StatusBadge tone={severityToTone(report.highest_severity)}>
                  SEVERITY: {report.highest_severity}
                </StatusBadge>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-2.5 font-mono text-[11px] sm:grid-cols-4">
              <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                <div className="text-[10px] uppercase text-[#8b949e]">Dataset &amp; Schema</div>
                <div className="mt-0.5 font-semibold text-[#e6edf3] truncate" title={report.dataset_id}>
                  {report.dataset_id}
                </div>
                <div className="text-[10px] text-[#74a9d8]">
                  {report.schema_version} · {selectedDatasetMeta?.filename ?? report.source_kind}
                </div>
              </div>

              <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                <div className="text-[10px] uppercase text-[#8b949e]">Detector &amp; Job ID</div>
                <div className="mt-0.5 font-semibold text-[#e6edf3]">
                  {report.detector_version} (Rule-Based)
                </div>
                <div className="text-[10px] text-[#8b949e] truncate" title={cachedEntry?.jobId}>
                  Job: {cachedEntry?.jobId ?? "N/A"}
                </div>
              </div>

              <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                <div className="text-[10px] uppercase text-[#8b949e]">
                  Analysis Timestamp &amp; Clock
                </div>
                <div className="mt-0.5 text-[#e6edf3] truncate" title={cachedEntry?.completedAtUtc ?? ""}>
                  {cachedEntry?.completedAtUtc ?? "Timestamp unavailable"}
                </div>
                <div className="text-[10px] text-[#8b949e]">
                  Clock: {report.alignment_clock} · SHA: {report.sha256.slice(0, 12)}
                </div>
              </div>

              <div className="min-w-0 rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                <div className="text-[10px] uppercase text-[#8b949e]">
                  Events / Diagnostics
                </div>
                <div className="mt-0.5 whitespace-nowrap text-xs sm:text-sm font-semibold text-[#e6edf3]">
                  {report.counts.events} event(s) / {report.counts.correlated_diagnostics} diag(s)
                </div>
                <div className="text-[10px] text-[#8b949e]">
                  Non-quality findings: {report.counts.non_quality_diagnostics}
                </div>
              </div>
            </div>

            {/* Distributions */}
            <div className="grid grid-cols-1 gap-2.5 text-xs md:grid-cols-3">
              <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                  Evidence Strength Distribution
                </div>
                <div className="mt-1.5 flex flex-wrap gap-1.5">
                  {Object.keys(report.counts.diagnostics_by_evidence_strength ?? {}).length > 0 ? (
                    Object.entries(report.counts.diagnostics_by_evidence_strength).map(
                      ([strength, count]) => (
                        <StatusBadge
                          key={strength}
                          tone={
                            strength === "STRONG"
                              ? "healthy"
                              : strength === "MODERATE"
                                ? "info"
                                : "warning"
                          }
                        >
                          {strength}: {count}
                        </StatusBadge>
                      ),
                    )
                  ) : (
                    <span className="font-mono text-[11px] text-[#6e7681]">
                      None recorded (0 diagnostics)
                    </span>
                  )}
                </div>
              </div>

              <div className="min-w-0 rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                  Correlation Type Breakdown
                </div>
                <div className="mt-1.5 flex flex-wrap gap-1.5">
                  {Object.keys(report.counts.diagnostics_by_correlation_type ?? {}).length > 0 ? (
                    Object.entries(report.counts.diagnostics_by_correlation_type).map(
                      ([ctype, count]) => (
                        <StatusBadge
                          key={ctype}
                          tone="neutral"
                          className="max-w-full whitespace-normal break-all"
                        >
                          {ctype}: {count}
                        </StatusBadge>
                      ),
                    )
                  ) : (
                    <span className="font-mono text-[11px] text-[#6e7681]">None recorded</span>
                  )}
                </div>
              </div>

              <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                  Events by Severity
                </div>
                <div className="mt-1.5 flex flex-wrap gap-1.5">
                  {Object.keys(report.counts.events_by_severity ?? {}).length > 0 ? (
                    Object.entries(report.counts.events_by_severity).map(([sev, count]) => (
                      <StatusBadge key={sev} tone={severityToTone(sev)}>
                        {sev}: {count}
                      </StatusBadge>
                    ))
                  ) : (
                    <span className="font-mono text-[11px] text-[#6e7681]">0 events emitted</span>
                  )}
                </div>
              </div>
            </div>

            {report.limitations.length > 0 && (
              <div className="rounded border border-[#5a4218] bg-[#211a0e] p-2.5 text-[11px] text-[#e3b341]">
                <div className="mb-1 flex items-center gap-1.5 font-mono text-[10px] font-semibold uppercase">
                  <AlertTriangle className="h-3.5 w-3.5" />
                  Report-Level Scientific Limitations
                </div>
                <ul className="list-disc space-y-0.5 pl-4">
                  {report.limitations.map((lim, idx) => (
                    <li key={idx}>{lim}</li>
                  ))}
                </ul>
              </div>
            )}
          </section>

          {/* D. Sensor Evidence Visualization */}
          <section
            aria-label="Sensor evidence visualization"
            className="rounded border border-[#242d3a] bg-[#0f141b] p-4 space-y-3"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#1c2430] pb-2">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
                D. Multi-Sensor Evidence Architecture &amp; Independence Boundaries
              </h3>
              <StatusBadge tone="warning">
                EKF2 NEVER COUNTED AS INDEPENDENT PHYSICAL SENSOR
              </StatusBadge>
            </div>

            {sensorGroupSummary && (
              <div className="grid grid-cols-1 gap-2.5 font-mono text-[11px] sm:grid-cols-2 xl:grid-cols-4">
                <div className="rounded border border-[#284b36] bg-[#101c15] p-2.5">
                  <div className="text-[10px] uppercase text-[#56d364]">
                    Independent Physical Sensors
                  </div>
                  <div className="mt-1 text-[#e6edf3]">
                    {sensorGroupSummary.physicalFamiliesChecked.length > 0
                      ? sensorGroupSummary.physicalFamiliesChecked.join(" · ")
                      : "NONE AVAILABLE"}
                  </div>
                </div>

                <div className="rounded border border-[#5a4218] bg-[#1f180c] p-2.5">
                  <div className="text-[10px] uppercase text-[#e3b341]">
                    Coupled EKF2 Estimator Outputs
                  </div>
                  <div className="mt-1 text-[#e6edf3]">{sensorGroupSummary.estimatorStatus}</div>
                </div>

                <div className="rounded border border-[#29435f] bg-[#101c29] p-2.5">
                  <div className="text-[10px] uppercase text-[#74a9d8]">Supporting Telemetry</div>
                  <div className="mt-1 text-[#e6edf3]">{sensorGroupSummary.supportingTelemetry}</div>
                </div>

                <div className="rounded border border-[#242d3a] bg-[#0b0f14] p-2.5">
                  <div className="text-[10px] uppercase text-[#8b949e]">Unavailable Streams</div>
                  <div className="mt-1 text-[#e3b341]">
                    {sensorGroupSummary.missingCount > 0
                      ? report.missing_message_streams.join(", ")
                      : "None absent in CSV"}
                  </div>
                </div>
              </div>
            )}

            <EvidenceMatrix
              events={normalizedEvents}
              sensorAvailability={report.sensor_availability}
              multisensorFeatureSummary={report.multisensor_feature_summary ?? null}
              provenanceConfig={provenanceConfig}
              m38Evaluated={true}
              missingMessageStreams={report.missing_message_streams}
            />
          </section>

          {/* C. Correlated Diagnostic Report Cards */}
          <section
            aria-label="Correlated diagnostic cards"
            className="rounded border border-[#242d3a] bg-[#0f141b] p-4 space-y-3"
          >
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#1c2430] pb-2.5">
              <div>
                <h3 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
                  C. Correlated Diagnostic Findings ({filteredDiagnostics.length} /{" "}
                  {report.diagnostics.length})
                </h3>
                <p className="mt-0.5 text-xs text-[#8b949e]">
                  Every diagnostic preserves causal boundaries, sensor independence counts, missing
                  evidence, alternatives, and explicit non-conclusions.
                </p>
              </div>

              {report.diagnostics.length > 0 && (
                <div className="flex flex-wrap items-center gap-2 print:hidden">
                  <input
                    type="search"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder="Filter ID, code, signal..."
                    aria-label="Filter diagnostics"
                    className="rounded border border-[#242d3a] bg-[#0b0f14] px-2.5 py-1 font-mono text-[11px] text-[#e6edf3] placeholder-[#6e7681] focus:border-[#5b9bd5] focus:outline-none"
                  />
                  <select
                    aria-label="Filter severity"
                    value={severityFilter}
                    onChange={(e) => setSeverityFilter(e.target.value)}
                    className="rounded border border-[#242d3a] bg-[#0b0f14] px-2 py-1 font-mono text-[11px] text-[#e6edf3]"
                  >
                    <option value="all">All Severities</option>
                    <option value="CRITICAL">CRITICAL</option>
                    <option value="HIGH">HIGH</option>
                    <option value="MEDIUM">MEDIUM</option>
                    <option value="LOW">LOW</option>
                    <option value="INFO">INFO</option>
                  </select>
                  <button
                    type="button"
                    onClick={() => setAllCardsExpanded(true)}
                    className="rounded border border-[#242d3a] bg-[#0b0f14] px-2 py-1 font-mono text-[10px] text-[#c9d1d9] hover:border-[#344154]"
                  >
                    Expand All
                  </button>
                  <button
                    type="button"
                    onClick={() => setAllCardsExpanded(false)}
                    className="rounded border border-[#242d3a] bg-[#0b0f14] px-2 py-1 font-mono text-[10px] text-[#8b949e] hover:text-[#e6edf3]"
                  >
                    Collapse All
                  </button>
                </div>
              )}
            </div>

            {report.diagnostics.length === 0 ? (
              <div className="space-y-2 rounded border border-dashed border-[#242d3a] bg-[#0b0f14] p-5 font-mono text-xs text-[#c9d1d9]">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-semibold text-[#e6edf3]">
                    {report.missing_message_streams.length > 0
                      ? "NO CORRELATED DIAGNOSTICS — MISSING TELEMETRY STREAMS"
                      : "COMPLETED — ZERO CORRELATED DIAGNOSTICS GENERATED"}
                  </span>
                  <StatusBadge tone="neutral">0 DIAGNOSTICS</StatusBadge>
                </div>
                <p className="text-[11px] text-[#8b949e]">
                  M3.8 report for <span className="text-[#e6edf3]">{report.dataset_id}</span>{" "}
                  completed with <span className="text-[#e6edf3]">{report.overall_status}</span>{" "}
                  status and 0 correlated diagnostic findings.
                </p>
                <p className="text-[11px] text-[#e3b341]">
                  Zero triggered diagnostics do NOT prove flight safety or absence of RF spoofing,
                  sub-threshold drift, or faults in unavailable telemetry streams.
                </p>
              </div>
            ) : filteredDiagnostics.length === 0 ? (
              <div className="rounded border border-dashed border-[#242d3a] bg-[#0b0f14] p-5 text-center font-mono text-xs text-[#8b949e]">
                No diagnostic cards match the active search/severity filters.
              </div>
            ) : (
              <div className="space-y-3">
                {report.diagnostics.map((diag, origIndex) => {
                  if (!filteredDiagnostics.includes(diag)) return null;
                  const isExpanded = Boolean(expandedCardIds[diag.diagnostic_id]);
                  const linkedEvents = diag.event_ids
                    .map((eid) => eventsById[eid])
                    .filter((ev): ev is UnifiedAnomalyEventModel => Boolean(ev));

                  return (
                    <article
                      key={diag.diagnostic_id}
                      aria-label={`Diagnostic card ${diag.diagnostic_id}`}
                      className="rounded border border-[#242d3a] bg-[#0b0f14] p-4 space-y-3 text-xs"
                    >
                      {/* 1, 2, 3, 4, 5: ID, classification, severity, evidence strength, timestamps, duration */}
                      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-[#1c2430] pb-3">
                        <div className="space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-mono text-sm font-semibold text-[#e6edf3]">
                              {diag.diagnostic_id} · {diag.correlation_type}
                            </span>
                            <StatusBadge tone={severityToTone(diag.severity)}>
                              {diag.severity}
                            </StatusBadge>
                            <StatusBadge tone="info">
                              EVIDENCE: {diag.evidence_strength}
                            </StatusBadge>
                          </div>
                          <div className="font-mono text-[11px] text-[#8b949e]">
                            Codes: {diag.event_codes.join(", ") || "None"} · Session{" "}
                            {diag.session_id ?? "N/A"} (sys={diag.source_system ?? "?"}, comp=
                            {diag.source_component ?? "?"})
                          </div>
                          <div className="font-mono text-[11px] text-[#74a9d8]">
                            Start: {formatNsRelative(diag.start_time, originNs)} · End:{" "}
                            {formatNsRelative(diag.end_time, originNs)} · Duration:{" "}
                            {diag.duration !== null ? `${diag.duration.toFixed(2)} s` : "N/A"}
                          </div>
                        </div>

                        <div className="flex flex-wrap items-center gap-2 print:hidden">
                          <button
                            type="button"
                            onClick={() => openDiagnosticInReplay(origIndex)}
                            className="inline-flex items-center gap-1 rounded border border-[#2f5b88] bg-[#162b40] px-2.5 py-1 font-mono text-[11px] text-[#e6edf3] hover:bg-[#1c3854]"
                          >
                            <PlayCircle className="h-3.5 w-3.5" />
                            Inspect in 3D Replay
                          </button>
                          <button
                            type="button"
                            onClick={() => toggleCardExpanded(diag.diagnostic_id)}
                            aria-expanded={isExpanded}
                            className="inline-flex items-center gap-1 rounded border border-[#242d3a] bg-[#0f141b] px-2.5 py-1 font-mono text-[11px] text-[#c9d1d9] hover:border-[#344154]"
                          >
                            {isExpanded ? (
                              <ChevronDown className="h-3.5 w-3.5" />
                            ) : (
                              <ChevronRight className="h-3.5 w-3.5" />
                            )}
                            {isExpanded ? "Hide Evidence Details" : "Show Evidence Details"}
                          </button>
                        </div>
                      </div>

                      {/* 6. What happened + 8. Why flagged */}
                      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                        <div>
                          <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                            6. What Happened
                          </div>
                          <p className="mt-1 text-[#e6edf3]">{diag.summary}</p>
                        </div>
                        <div>
                          <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                            8. Why Flagged
                          </div>
                          <p className="mt-1 text-[#c9d1d9]">{diag.why_classified}</p>
                        </div>
                      </div>

                      {/* 7. What was observed & 9/10. Supporting vs Unavailable Sensors */}
                      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                        <div className="rounded border border-[#1c2430] bg-[#0f141b] p-2.5">
                          <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                            7. What Was Observed
                          </div>
                          <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[11px] text-[#c9d1d9]">
                            {diag.what_was_observed.map((item, idx) => (
                              <li key={idx}>{item}</li>
                            ))}
                          </ul>
                        </div>

                        <div className="rounded border border-[#1c2430] bg-[#0f141b] p-2.5">
                          <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                            9. Supporting Sensors / Signals
                          </div>
                          <div className="mt-1.5 flex flex-wrap gap-1">
                            {diag.contributing_signals.map((sig) => (
                              <StatusBadge
                                key={sig}
                                tone={sig === "estimator" ? "warning" : "info"}
                              >
                                {sig}
                              </StatusBadge>
                            ))}
                          </div>
                          <div className="mt-2 font-mono text-[11px] text-[#c9d1d9]">
                            Independent physical sensors:{" "}
                            <span className="font-semibold text-[#e6edf3]">
                              {diag.independent_physical_sensor_count}
                            </span>
                          </div>
                          {diag.includes_estimator_evidence && (
                            <div className="mt-1 font-mono text-[10px] text-[#e3b341]">
                              Includes coupled EKF2 estimator state (NOT a second physical sensor).
                            </div>
                          )}
                        </div>

                        <div className="rounded border border-[#1c2430] bg-[#0f141b] p-2.5">
                          <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                            10. Unavailable / Missing Sensors
                          </div>
                          <ul className="mt-1.5 list-disc space-y-0.5 pl-4 text-[11px] text-[#e3b341]">
                            {diag.missing_telemetry.length > 0 ? (
                              diag.missing_telemetry.map((m, idx) => <li key={idx}>{m}</li>)
                            ) : report.missing_message_streams.length > 0 ? (
                              report.missing_message_streams.map((ms) => (
                                <li key={ms}>Stream missing: {ms}</li>
                              ))
                            ) : (
                              <li className="text-[#8b949e]">No missing sensor streams reported.</li>
                            )}
                          </ul>
                        </div>
                      </div>

                      {/* 11, 12, 13: Collapsible Detailed Alternatives, Non-Conclusions, Limits & Linked Events */}
                      {isExpanded && (
                        <div className="space-y-3 border-t border-[#1c2430] pt-3">
                          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                            <div>
                              <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                                11. Alternative Explanations
                              </div>
                              <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[11px] text-[#c9d1d9]">
                                {diag.alternative_explanations.length > 0 ? (
                                  diag.alternative_explanations.map((alt, i) => (
                                    <li key={i}>{alt}</li>
                                  ))
                                ) : (
                                  <li className="text-[#8b949e]">None listed.</li>
                                )}
                              </ul>
                            </div>

                            <div>
                              <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                                12. What Cannot Be Concluded
                              </div>
                              <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[11px] text-[#ff7b72]">
                                {diag.cannot_conclude.length > 0 ? (
                                  diag.cannot_conclude.map((c, i) => <li key={i}>{c}</li>)
                                ) : (
                                  <li className="text-[#8b949e]">None listed.</li>
                                )}
                              </ul>
                            </div>

                            <div>
                              <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                                13. Explicit Limitations
                              </div>
                              <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[11px] text-[#8b949e]">
                                {diag.limitations.length > 0 ? (
                                  diag.limitations.map((lim, i) => <li key={i}>{lim}</li>)
                                ) : (
                                  <li>See report-level limitations.</li>
                                )}
                              </ul>
                            </div>
                          </div>

                          {linkedEvents.length > 0 && (
                            <div>
                              <div className="mb-1.5 font-mono text-[10px] uppercase text-[#8b949e]">
                                Linked Underlying Events ({linkedEvents.length})
                              </div>
                              <div className="space-y-2">
                                {linkedEvents.map((ev) => (
                                  <div
                                    key={ev.event_id}
                                    className="rounded border border-[#1c2430] bg-[#0f141b] p-2.5"
                                  >
                                    <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[11px]">
                                      <span className="font-semibold text-[#e6edf3]">
                                        {ev.event_id} · {ev.event_code} ({ev.category})
                                      </span>
                                      <span className="text-[#8b949e]">
                                        Samples: {ev.sample_count} · Signals:{" "}
                                        {ev.contributing_signals.join(", ")}
                                      </span>
                                    </div>
                                    <p className="mt-1 text-[11px] text-[#c9d1d9]">
                                      {ev.explanation}
                                    </p>
                                    {Object.keys(ev.evidence).length > 0 && (
                                      <pre className="mt-1.5 max-h-32 overflow-auto rounded border border-[#1c2430] bg-[#0b0f14] p-2 font-mono text-[10px] text-[#c9d1d9]">
                                        {JSON.stringify(ev.evidence, null, 2)}
                                      </pre>
                                    )}
                                  </div>
                                ))}
                              </div>
                            </div>
                          )}
                        </div>
                      )}
                    </article>
                  );
                })}
              </div>
            )}

            {/* Collapsible Raw Unified Events Inventory for Large Reports */}
            {report.events.length > 0 && (
              <div className="border-t border-[#1c2430] pt-3">
                <button
                  type="button"
                  onClick={() => setShowRawEventsTable((v) => !v)}
                  className="inline-flex items-center gap-1.5 font-mono text-[11px] text-[#74a9d8] hover:text-[#e6edf3]"
                >
                  {showRawEventsTable ? (
                    <ChevronDown className="h-3.5 w-3.5" />
                  ) : (
                    <ChevronRight className="h-3.5 w-3.5" />
                  )}
                  Underlying Emitted M3.8 Events Table ({report.events.length})
                </button>

                {showRawEventsTable && (
                  <div className="mt-2 max-h-72 overflow-auto rounded border border-[#1c2430] bg-[#0b0f14]">
                    <table className="w-full border-collapse text-left font-mono text-[11px]">
                      <thead className="sticky top-0 bg-[#11161d]">
                        <tr className="border-b border-[#242d3a] text-[10px] uppercase text-[#8b949e]">
                          <th className="px-3 py-2">Event ID</th>
                          <th className="px-3 py-2">Code / Category</th>
                          <th className="px-3 py-2">Severity</th>
                          <th className="px-3 py-2">Start / Dur</th>
                          <th className="px-3 py-2">Signals</th>
                          <th className="px-3 py-2">Explanation</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[#1c2430]">
                        {report.events.map((ev) => (
                          <tr key={ev.event_id} className="align-top">
                            <td className="px-3 py-1.5 text-[#e6edf3]">{ev.event_id}</td>
                            <td className="px-3 py-1.5">
                              <div className="text-[#e6edf3]">{ev.event_code}</div>
                              <div className="text-[10px] text-[#8b949e]">{ev.category}</div>
                            </td>
                            <td className="px-3 py-1.5">
                              <StatusBadge tone={severityToTone(ev.severity)}>
                                {ev.severity}
                              </StatusBadge>
                            </td>
                            <td className="px-3 py-1.5 text-[#c9d1d9]">
                              {formatNsRelative(ev.start_time, originNs)}
                              {ev.duration !== null ? ` (${ev.duration.toFixed(2)}s)` : ""}
                            </td>
                            <td className="px-3 py-1.5 text-[#74a9d8]">
                              {ev.contributing_signals.join(", ")}
                            </td>
                            <td className="px-3 py-1.5 text-[#c9d1d9]">{ev.explanation}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
