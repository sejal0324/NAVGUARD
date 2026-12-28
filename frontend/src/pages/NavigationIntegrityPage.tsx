import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  Activity,
  AlertCircle,
  Compass,
  Info,
  PlayCircle,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import {
  AnomalyAnalysisResponse,
  DiagnosticReportResponse,
  fetchNavigationAnalysis,
  MultiSensorAnalysisResponse,
  NavigationAnalysisResponse,
  NavigationDetailedSeriesRow,
} from "../api/analysis";
import { JobResultResponse } from "../api/jobs";
import { JobStatusBanner } from "../components/diagnostics/JobStatusBanner";
import { StatusBadge } from "../components/StatusBadge";
import { useNavguard } from "../context/NavguardContext";
import { useAnalysisJob } from "../hooks/useAnalysisJob";
import {
  formatNsRelative,
  NormalizedDiagnosticEvent,
  normalizeM341Event,
  normalizeM38Diagnostic,
  severityToTone,
} from "../utils/anomalyLinks";

const TOOLTIP_STYLE = {
  backgroundColor: "#0b0f14",
  borderColor: "#242d3a",
  borderRadius: "4px",
  fontSize: "11px",
  fontFamily: "monospace",
  color: "#e6edf3",
};

function asRec(val: unknown): Record<string, unknown> | null {
  return val && typeof val === "object" && !Array.isArray(val)
    ? (val as Record<string, unknown>)
    : null;
}

function asNum(val: unknown): number | null {
  return typeof val === "number" && Number.isFinite(val) ? val : null;
}

function fmtVal(val: unknown, digits = 3, unit = ""): string {
  const num = asNum(val);
  if (num === null) return "N/A";
  return `${num.toFixed(digits)}${unit ? ` ${unit}` : ""}`;
}

function fmtInt(val: unknown): string {
  const num = asNum(val);
  return num === null ? "N/A" : Math.round(num).toLocaleString();
}

interface NavChartPoint {
  rowIdx: number;
  relativeTimeS: number;
  sessionId: number | null;
  horizontalResidualM: number | null;
  residualRateMps: number | null;
  hdop: number | null;
  hAccM: number | null;
  gpsFixType: number | null;
  satellites: number | null;
  consistencyIndicator: string | null;
  gpsQualityStatus: string | null;
}

function buildNavChartSeries(
  rows: readonly NavigationDetailedSeriesRow[] | null | undefined,
  maxPoints = 900,
): { points: NavChartPoint[]; originNs: number | null } {
  if (!rows || rows.length === 0) {
    return { points: [], originNs: null };
  }
  const firstClock = rows.find((r) => typeof r.alignment_clock_ns === "number")?.alignment_clock_ns ?? null;
  const step = Math.max(1, Math.ceil(rows.length / maxPoints));
  const out: NavChartPoint[] = [];

  for (let i = 0; i < rows.length; i += step) {
    const r = rows[i];
    const tsNs = typeof r.alignment_clock_ns === "number" ? r.alignment_clock_ns : null;
    const relS =
      tsNs !== null && firstClock !== null ? Number(((tsNs - firstClock) / 1e9).toFixed(3)) : i;

    const qualityGoodOrPresent = r.gps_quality_status ?? null;
    out.push({
      rowIdx: r.ref_row_index ?? i,
      relativeTimeS: relS,
      sessionId: r.alignment_session_id ?? null,
      horizontalResidualM: asNum(r.horizontal_residual_m),
      residualRateMps: asNum(r.host_residual_rate_mps),
      hdop: asNum(r.gps_hdop),
      hAccM: asNum(r.gps_h_acc_m),
      gpsFixType: asNum(r.gps_fix_type),
      satellites: asNum(r.satellites_visible),
      consistencyIndicator: r.consistency_indicator ?? null,
      gpsQualityStatus: qualityGoodOrPresent,
    });
  }
  return { points: out, originNs: firstClock };
}

export function NavigationIntegrityPage() {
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

  const [seriesOffset, setSeriesOffset] = useState(0);
  const [windowedNav, setWindowedNav] = useState<NavigationAnalysisResponse | null>(null);
  const [windowLoading, setWindowLoading] = useState(false);
  const [windowError, setWindowError] = useState<string | null>(null);
  const [selectedConditionId, setSelectedConditionId] = useState<string | null>(null);

  // Reset local window when changing dataset
  useEffect(() => {
    setSeriesOffset(0);
    setWindowedNav(null);
    setWindowError(null);
    setSelectedConditionId(null);
  }, [selectedDatasetId]);

  const handleNavJobCompleted = useCallback(
    (res: JobResultResponse) => {
      recordCompletedJobResult({
        jobId: res.job_id,
        jobType: res.analysis_type,
        datasetId: res.dataset_id,
        completedAtUtc: res.completed_at_utc,
        result: res.result,
      });
      if (res.analysis_type === "navigation") {
        setWindowedNav(null);
      }
    },
    [recordCompletedJobResult],
  );

  const navJob = useAnalysisJob({ onCompleted: handleNavJobCompleted });
  const anomJob = useAnalysisJob({ onCompleted: handleNavJobCompleted });

  const navCacheEntry = getCachedDatasetResult(selectedDatasetId, "navigation");
  const anomCacheEntry = getCachedDatasetResult(selectedDatasetId, "anomalies");
  const cachedNav = navCacheEntry?.result as unknown as NavigationAnalysisResponse | null;
  const cachedAnom = anomCacheEntry?.result as unknown as AnomalyAnalysisResponse | null;
  const cachedDiag = (getCachedDatasetResult(selectedDatasetId, "diagnostics")?.result ??
    getCachedDatasetResult(selectedDatasetId, "multisensor")?.result) as unknown as
    | DiagnosticReportResponse
    | MultiSensorAnalysisResponse
    | null;

  const navData = windowedNav ?? cachedNav;

  const runNavJob = () => {
    if (!selectedDatasetId) return;
    setSeriesOffset(0);
    setWindowError(null);
    void navJob.submitDatasetAnalysis(selectedDatasetId, "navigation", {
      include_series_preview: true,
      series_offset: 0,
      series_limit: 2000,
    });
  };

  const runAnomEvidenceJob = () => {
    if (!selectedDatasetId) return;
    void anomJob.submitDatasetAnalysis(selectedDatasetId, "anomalies", {});
  };

  const loadSeriesWindow = async (nextOffset: number) => {
    if (!selectedDatasetId) return;
    setWindowLoading(true);
    setWindowError(null);
    try {
      const resp = await fetchNavigationAnalysis(selectedDatasetId, {
        includeSeriesPreview: true,
        seriesOffset: Math.max(0, nextOffset),
        seriesLimit: 2000,
      });
      setSeriesOffset(Math.max(0, nextOffset));
      setWindowedNav(resp);
    } catch (err) {
      setWindowError(err instanceof Error ? err.message : "Failed to load telemetry window.");
    } finally {
      setWindowLoading(false);
    }
  };

  const summary = asRec(navData?.summary) ?? {};
  const alignDiag = asRec(navData?.alignment_diagnostics) ?? {};
  const perTarget = asRec(alignDiag.per_target) ?? {};
  const gposDiag = asRec(perTarget.GLOBAL_POSITION_INT) ?? {};
  const residStats = asRec(summary.horizontal_residual_m_stats);
  const rateStats = asRec(
    summary.host_residual_rate_mps_stats ?? summary.residual_rate_mps_stats,
  );
  const consistencyCounts = asRec(summary.consistency_indicator_counts) ?? {};
  const gpsHealthCounts = asRec(summary.gps_health_status_counts) ?? {};
  const gpsFusionCounts = asRec(summary.gps_fusion_status_counts) ?? {};
  const coordBreakdown = asRec(summary.coordinate_exclusion_breakdown) ?? {};

  // Extract configured threshold from provenance if present
  const navCfg = asRec(asRec(navData?.provenance)?.config);
  const residualThresholdM = asNum(navCfg?.residual_consistency_threshold_m);
  const maxHdopThreshold = asNum(navCfg?.max_hdop);
  const maxHAccThreshold = asNum(navCfg?.max_h_acc_m);

  const staleCountTotal = useMemo(() => {
    let total = 0;
    let found = false;
    for (const val of Object.values(perTarget)) {
      const rec = asRec(val);
      if (rec && typeof rec.stale_excluded_count === "number") {
        total += rec.stale_excluded_count;
        found = true;
      }
    }
    return found ? total : null;
  }, [perTarget]);

  const { points: chartPoints, originNs } = useMemo(
    () => buildNavChartSeries(navData?.series_rows, 900),
    [navData?.series_rows],
  );

  // Compute sample breakdown flags explicitly for series window + summary
  const sampleClassSummary = useMemo(() => {
    const rows = navData?.series_rows ?? [];
    let consistent = 0;
    let divergent = 0;
    let lowQualityGps = 0;
    let invalidFix = 0;
    let unmatchedFused = 0;
    let staleGpos = 0;
    let invalidCoords = 0;

    for (const r of rows) {
      if (r.consistency_indicator === "consistent") consistent += 1;
      else if (r.consistency_indicator === "divergent") divergent += 1;
      if (r.gps_quality_status === "poor") lowQualityGps += 1;
      if (r.gps_fix_usable === false || r.gps_fix_valid === false) invalidFix += 1;
      if (r.gpos_matched === false) unmatchedFused += 1;
      if (r.gps_health_status === "stale" || r.gps_fusion_status === "stale") staleGpos += 1;
      if (r.coordinates_valid === false) invalidCoords += 1;
    }

    return {
      windowCount: rows.length,
      consistent,
      divergent,
      lowQualityGps,
      invalidFix,
      unmatchedFused,
      staleGpos,
      invalidCoords,
    };
  }, [navData?.series_rows]);

  // Normalize detected navigation conditions from M3.4.1 + M3.8 (if available)
  const navigationConditions = useMemo<NormalizedDiagnosticEvent[]>(() => {
    const m341 = (cachedAnom?.events ?? []).map((ev, i) =>
      normalizeM341Event(ev, i, cachedAnom?.alignment_clock ?? "received_mono_ns"),
    );
    const m38Diags = (
      cachedDiag && "diagnostics" in cachedDiag
        ? cachedDiag.diagnostics
        : cachedDiag?.correlated_diagnostics ?? []
    )
      .filter(
        (d) =>
          d.correlation_type === "navigation_inconsistency" ||
          d.contributing_signals.includes("gps") ||
          d.contributing_signals.includes("estimator"),
      )
      .map((d) =>
        normalizeM38Diagnostic(d, cachedDiag?.alignment_clock ?? "received_mono_ns"),
      );

    return [...m341, ...m38Diags];
  }, [cachedAnom, cachedDiag]);

  const activeCondition =
    navigationConditions.find((c) => c.id === selectedConditionId) ??
    navigationConditions[0] ??
    null;

  const inspectInReplay = (ev: NormalizedDiagnosticEvent) => {
    if (!selectedDatasetId) return;
    setFocusedReplayAnomaly({
      datasetId: selectedDatasetId,
      event: ev,
      returnPath: "/navigation",
    });
    const params = new URLSearchParams({ dataset: selectedDatasetId });
    if (ev.sessionId !== null) params.set("session", String(ev.sessionId));
    if (ev.startTimeNs !== null) params.set("ts", String(ev.startTimeNs));
    params.set("event", ev.id);
    navigate(`/analysis?${params.toString()}`);
  };

  return (
    <div className="space-y-4">
      {/* Header & Controls */}
      <section className="rounded border border-[#242d3a] bg-[#0f141b] p-4">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge tone="info">M3.3 / M3.4.1 NAVIGATION INTEGRITY</StatusBadge>
              <StatusBadge tone="neutral">RULE-BASED DETERMINISTIC ANALYSIS</StatusBadge>
              {navData?.is_degraded_clock && (
                <StatusBadge tone="warning">DEGRADED UTC CLOCK FALLBACK</StatusBadge>
              )}
            </div>
            <h2 className="flex items-center gap-2 text-sm font-semibold text-[#e6edf3]">
              <Compass className="h-4 w-4 text-[#5b9bd5]" />
              GPS vs Fused Global Position Consistency
            </h2>
            <p className="text-xs text-[#8b949e]">
              Inspect horizontal position residuals, GPS fix/quality qualification, alignment
              freshness, and detected navigation consistency evidence.
            </p>
          </div>

          <div className="flex flex-wrap items-end gap-2.5">
            <div className="min-w-[250px]">
              <label
                htmlFor="nav-dataset-select"
                className="mb-1 block font-mono text-[10px] uppercase tracking-wider text-[#8b949e]"
              >
                Selected Dataset
              </label>
              <div className="flex items-center gap-1.5">
                <select
                  id="nav-dataset-select"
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
                  aria-label="Refresh dataset list"
                  className="rounded border border-[#242d3a] bg-[#0b0f14] p-1.5 text-[#8b949e] hover:text-[#e6edf3]"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${datasetsLoading ? "animate-spin" : ""}`} />
                </button>
              </div>
            </div>

            <button
              type="button"
              disabled={!selectedDatasetId || navJob.state.isSubmitting || navJob.state.isPolling}
              onClick={runNavJob}
              className="inline-flex items-center gap-1.5 rounded border border-[#2f5b88] bg-[#162b40] px-3 py-1.5 font-mono text-xs font-medium text-[#e6edf3] hover:bg-[#1c3854] disabled:cursor-not-allowed disabled:opacity-45"
            >
              <Activity className="h-3.5 w-3.5" />
              Run Navigation Analysis
            </button>

            <button
              type="button"
              disabled={!selectedDatasetId || anomJob.state.isSubmitting || anomJob.state.isPolling}
              onClick={runAnomEvidenceJob}
              className="inline-flex items-center gap-1.5 rounded border border-[#242d3a] bg-[#0d1117] px-3 py-1.5 font-mono text-xs text-[#c9d1d9] hover:border-[#344154] hover:bg-[#161c25] disabled:cursor-not-allowed disabled:opacity-45"
            >
              <ShieldCheck className="h-3.5 w-3.5" />
              Run M3.4.1 Rules
            </button>
          </div>
        </div>

        {/* Scientific Integrity Notice */}
        <div className="mt-3 rounded border border-[#29435f] bg-[#111c28] px-3 py-2 font-mono text-[11px] text-[#74a9d8]">
          NOTE: A low GPS-vs-fused horizontal residual indicates agreement between GPS_RAW_INT and
          GLOBAL_POSITION_INT. Because PX4 EKF2 fuses GPS into GLOBAL_POSITION_INT, low residual
          does NOT prove GPS is trustworthy or free of RF spoofing/bias.
        </div>
      </section>

      <JobStatusBanner
        jobState={navJob.state}
        onCancel={() => void navJob.requestCancel()}
        title="Navigation Analysis Job"
      />
      <JobStatusBanner
        jobState={anomJob.state}
        onCancel={() => void anomJob.requestCancel()}
        title="M3.4.1 Anomaly Rules Job"
      />

      {windowError && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded border border-[#6e2c2a] bg-[#241314] p-3 text-xs text-[#ff7b72]"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
          <span>{windowError}</span>
        </div>
      )}

      {!selectedDatasetId && (
        <div className="rounded border border-[#242d3a] bg-[#0f141b] p-8 text-center text-xs text-[#8b949e]">
          Select a dataset above and click <span className="font-mono text-[#e6edf3]">Run Navigation Analysis</span>{" "}
          to inspect GPS-vs-fused navigation residuals, fix quality, and alignment timing.
        </div>
      )}

      {selectedDatasetId && !navData && !navJob.state.isPolling && !navJob.state.isSubmitting && (
        <div className="rounded border border-[#242d3a] bg-[#0f141b] p-6 text-center text-xs text-[#8b949e]">
          No cached M3.3 navigation analysis result for{" "}
          <span className="font-mono text-[#e6edf3]">{selectedDatasetId}</span>. Click{" "}
          <span className="font-mono text-[#e6edf3]">Run Navigation Analysis</span> to compute metrics
          and synchronized plots.
        </div>
      )}

      {/* A. Navigation Overview Metrics */}
      {navData && (
        <>
          <section
            aria-label="Navigation overview metrics"
            className="rounded border border-[#242d3a] bg-[#0f141b] p-4"
          >
            {(() => {
              const gpsAlignedCnt = asNum(summary.aligned_gps_rows) ?? 0;
              const validResCnt = asNum(summary.valid_horizontal_residual_count) ?? 0;
              const divergentCnt = asNum(consistencyCounts.divergent) ?? 0;
              const unhealthyCnt = asNum(gpsHealthCounts.unhealthy) ?? 0;
              const rejectedFusionCnt = asNum(gpsFusionCounts.rejected_or_unavailable) ?? 0;
              const poorQualityCnt =
                asNum(consistencyCounts.consistent_low_gps_quality) ?? 0;

              let navIntegrityStatus:
                | "NOMINAL"
                | "WARNING"
                | "DEGRADED"
                | "STALE"
                | "UNAVAILABLE"
                | "NOT EVALUATED" = "NOT EVALUATED";
              if (gpsAlignedCnt === 0) {
                navIntegrityStatus = "UNAVAILABLE";
              } else if (divergentCnt > 0 || unhealthyCnt > 0) {
                navIntegrityStatus = "DEGRADED";
              } else if (validResCnt === 0 && (staleCountTotal ?? 0) > 0) {
                navIntegrityStatus = "STALE";
              } else if (
                rejectedFusionCnt > 0 ||
                poorQualityCnt > 0 ||
                (staleCountTotal ?? 0) > 0
              ) {
                navIntegrityStatus = "WARNING";
              } else if (validResCnt > 0) {
                navIntegrityStatus = "NOMINAL";
              }

              const navStatusTone =
                navIntegrityStatus === "NOMINAL"
                  ? "healthy"
                  : navIntegrityStatus === "DEGRADED"
                    ? "critical"
                    : navIntegrityStatus === "WARNING" || navIntegrityStatus === "STALE"
                      ? "warning"
                      : "neutral";

              const residMeanVal = asNum(residStats?.mean);
              const meanTooltip =
                residMeanVal === null
                  ? "N/A — M3.3 navigation summary (navigation_features.py) computes count, min, median, p95, and max for horizontal residuals and omits arithmetic mean."
                  : "Arithmetic mean horizontal residual computed by backend.";

              return (
                <>
                  <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
                        A. Navigation Integrity Overview
                      </h3>
                      <StatusBadge tone={navStatusTone}>{navIntegrityStatus}</StatusBadge>
                    </div>
                    <span className="font-mono text-[11px] text-[#8b949e]">
                      Clock: {navData.alignment_clock} · Sessions: {navData.session_count} · Schema:{" "}
                      {navData.schema_version}
                    </span>
                  </div>

                  {/* Diagnostic Provenance & Threshold Strip */}
                  <div className="mb-3 grid grid-cols-1 gap-2 rounded border border-[#1c2430] bg-[#0b0f14] px-3 py-2 font-mono text-[10px] text-[#8b949e] sm:grid-cols-2 xl:grid-cols-4">
                    <div className="min-w-0 break-words">
                      <span className="text-[#6e7681]">DATASET / SHA-256:</span>{" "}
                      <span className="text-[#c9d1d9]">
                        {navData.dataset_id} ({navData.sha256.slice(0, 10)})
                      </span>
                    </div>
                    <div className="min-w-0 break-words">
                      <span className="text-[#6e7681]">SOURCE / JOB:</span>{" "}
                      <span className="text-[#c9d1d9]">
                        {windowedNav
                          ? `M3.3 Direct Window (offset ${seriesOffset})${
                              navCacheEntry ? ` · Job ${navCacheEntry.jobId}` : ""
                            }`
                          : navCacheEntry
                            ? `Job ${navCacheEntry.jobId}`
                            : "M3.3 Cached"}
                        {navCacheEntry?.completedAtUtc
                          ? ` (${navCacheEntry.completedAtUtc})`
                          : ""}
                      </span>
                    </div>
                    <div>
                      <span className="text-[#6e7681]">THRESHOLDS:</span>{" "}
                      <span className="text-[#c9d1d9]">
                        residual &gt;{" "}
                        {residualThresholdM !== null ? `${residualThresholdM} m` : "default"} ·
                        HDOP &lt;= {maxHdopThreshold ?? "default"} · h_acc &lt;={" "}
                        {maxHAccThreshold !== null ? `${maxHAccThreshold} m` : "default"}
                      </span>
                    </div>
                    <div>
                      <span className="text-[#6e7681]">EVALUATED MODULES:</span>{" "}
                      <span className="text-[#c9d1d9]">
                        M3.3{cachedAnom ? " + M3.4.1" : ""}
                        {cachedDiag ? " + M3.8" : ""}
                      </span>
                    </div>
                  </div>

                  <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 xl:grid-cols-6">
                    <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                      <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                        Residual Min / Median
                      </div>
                      <div className="mt-0.5 font-mono text-sm font-semibold tabular-nums text-[#e6edf3]">
                        {fmtVal(residStats?.median, 3, "m")}
                      </div>
                      <div className="font-mono text-[10px] text-[#6e7681]">
                        min: {fmtVal(residStats?.min, 3, "m")}
                      </div>
                    </div>
                    <div
                      className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5"
                      title={meanTooltip}
                    >
                      <div className="flex items-center gap-1 font-mono text-[10px] uppercase text-[#8b949e]">
                        <span>Residual Mean</span>
                        <Info className="h-3 w-3 opacity-75" />
                      </div>
                      <div className="mt-0.5 font-mono text-sm font-semibold tabular-nums text-[#e6edf3]">
                        {fmtVal(residStats?.mean, 3, "m")}
                      </div>
                      {residMeanVal === null && (
                        <div className="font-mono text-[10px] text-[#6e7681]">
                          Omitted by M3.3 stats
                        </div>
                      )}
                    </div>
                    <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                      <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                        Residual P95
                      </div>
                      <div className="mt-0.5 font-mono text-sm font-semibold tabular-nums text-[#e6edf3]">
                        {fmtVal(residStats?.p95, 3, "m")}
                      </div>
                    </div>
                    <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                      <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                        Residual Max
                      </div>
                      <div className="mt-0.5 font-mono text-sm font-semibold tabular-nums text-[#e3b341]">
                        {fmtVal(residStats?.max, 3, "m")}
                      </div>
                    </div>
                    <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                      <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                        Residual Rate Max
                      </div>
                      <div className="mt-0.5 font-mono text-sm font-semibold tabular-nums text-[#e6edf3]">
                        {fmtVal(rateStats?.max, 2, "m/s")}
                      </div>
                      <div className="font-mono text-[10px] text-[#6e7681]">
                        p95: {fmtVal(rateStats?.p95, 2, "m/s")}
                      </div>
                    </div>
                    <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                      <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                        Valid Residual Rows
                      </div>
                      <div className="mt-0.5 font-mono text-sm font-semibold tabular-nums text-[#e6edf3]">
                        {fmtInt(summary.valid_horizontal_residual_count)}
                      </div>
                    </div>
                  </div>
                </>
              );
            })()}

            <div className="mt-2.5 grid grid-cols-2 gap-2.5 sm:grid-cols-4 xl:grid-cols-6">
              <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                  GPS Rows / Aligned
                </div>
                <div className="mt-0.5 font-mono text-xs tabular-nums text-[#e6edf3]">
                  {fmtInt(summary.gps_rows_total_in_dataset)} / {fmtInt(summary.aligned_gps_rows)}
                </div>
              </div>
              <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                  GPS Fix Usable Rows
                </div>
                <div className="mt-0.5 font-mono text-xs tabular-nums text-[#56d364]">
                  {fmtInt(summary.gps_fix_usable_rows)}
                </div>
              </div>
              <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                  Matched / Unmatched
                </div>
                <div className="mt-0.5 font-mono text-xs tabular-nums text-[#e6edf3]">
                  {fmtInt(gposDiag.matched_count)} / {fmtInt(summary.unmatched_gpos_rows)}
                </div>
              </div>
              <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                  Stale Excluded
                </div>
                <div className="mt-0.5 font-mono text-xs tabular-nums text-[#e3b341]">
                  {staleCountTotal !== null ? staleCountTotal.toLocaleString() : "N/A"}
                </div>
              </div>
              <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                  Invalid Coordinates
                </div>
                <div className="mt-0.5 font-mono text-xs tabular-nums text-[#ff7b72]">
                  {fmtInt(summary.excluded_invalid_coordinate_pairs)}
                </div>
              </div>
              <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-2.5">
                <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                  Bad Clock / Dup TS
                </div>
                <div className="mt-0.5 font-mono text-xs tabular-nums text-[#c9d1d9]">
                  {fmtInt(alignDiag.excluded_missing_timestamp_rows)} /{" "}
                  {fmtInt(alignDiag.duplicate_host_timestamp_count)}
                </div>
              </div>
            </div>

            {/* Status breakdowns */}
            <div className="mt-3 grid grid-cols-1 gap-3 border-t border-[#1c2430] pt-3 text-xs md:grid-cols-3">
              <div>
                <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                  Consistency Indicators
                </div>
                <div className="mt-1 flex flex-wrap gap-1.5">
                  {Object.keys(consistencyCounts).length > 0 ? (
                    Object.entries(consistencyCounts).map(([k, v]) => (
                      <StatusBadge
                        key={k}
                        tone={k === "divergent" ? "critical" : k === "consistent" ? "healthy" : "neutral"}
                      >
                        {k}: {String(v)}
                      </StatusBadge>
                    ))
                  ) : (
                    <span className="font-mono text-[#6e7681]">N/A</span>
                  )}
                </div>
              </div>
              <div>
                <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                  SYS_STATUS GPS Health &amp; Fusion
                </div>
                <div className="mt-1 flex flex-wrap gap-1.5">
                  {Object.entries(gpsHealthCounts).map(([k, v]) => (
                    <StatusBadge key={`h-${k}`} tone={k === "unhealthy" ? "critical" : "neutral"}>
                      health:{k}={String(v)}
                    </StatusBadge>
                  ))}
                  {Object.entries(gpsFusionCounts).map(([k, v]) => (
                    <StatusBadge
                      key={`f-${k}`}
                      tone={k === "rejected_or_unavailable" ? "warning" : "neutral"}
                    >
                      fusion:{k}={String(v)}
                    </StatusBadge>
                  ))}
                </div>
              </div>
              <div>
                <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                  Coordinate Exclusions &amp; Invalid Fixes
                </div>
                <div className="mt-1 font-mono text-[11px] text-[#8b949e]">
                  Invalid fix: {fmtInt(summary.invalid_gps_fix_rows_in_aligned)} · Insufficient:{" "}
                  {fmtInt(summary.insufficient_gps_fix_rows_in_aligned)}
                  {Object.keys(coordBreakdown).length > 0
                    ? ` · Breakdown: ${Object.entries(coordBreakdown)
                        .map(([k, v]) => `${k}=${v}`)
                        .join(", ")}`
                    : ""}
                </div>
              </div>
            </div>
          </section>

          {/* B. GPS vs Fused Visualization */}
          <section
            aria-label="GPS versus fused position charts"
            className="rounded border border-[#242d3a] bg-[#0f141b] p-4"
          >
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
                  B. Synchronized GPS vs Fused-Position Series
                </h3>
                <p className="mt-0.5 font-mono text-[11px] text-[#8b949e]">
                  Window rows {seriesOffset.toLocaleString()}..
                  {Math.min(
                    navData.series_total_rows,
                    seriesOffset + (navData.series_rows?.length ?? 0),
                  ).toLocaleString()}{" "}
                  of {navData.series_total_rows.toLocaleString()} total aligned GPS samples
                  (non-interpolated across gaps).
                </p>
              </div>
              {navData.series_total_rows > 2000 && (
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    disabled={windowLoading || seriesOffset <= 0}
                    onClick={() => void loadSeriesWindow(seriesOffset - 2000)}
                    className="rounded border border-[#242d3a] bg-[#0d1117] px-2.5 py-1 font-mono text-[11px] text-[#c9d1d9] disabled:opacity-40"
                  >
                    Prev 2000
                  </button>
                  <button
                    type="button"
                    disabled={
                      windowLoading || seriesOffset + 2000 >= navData.series_total_rows
                    }
                    onClick={() => void loadSeriesWindow(seriesOffset + 2000)}
                    className="rounded border border-[#242d3a] bg-[#0d1117] px-2.5 py-1 font-mono text-[11px] text-[#c9d1d9] disabled:opacity-40"
                  >
                    Next 2000
                  </button>
                </div>
              )}
            </div>

            {/* Active Window Sample Classification Breakdown */}
            {navData.series_rows && navData.series_rows.length > 0 && (
              <div className="mb-3 flex flex-wrap items-center gap-2 font-mono text-[11px]">
                <StatusBadge tone="healthy">
                  Consistent: {sampleClassSummary.consistent}
                </StatusBadge>
                <StatusBadge tone={sampleClassSummary.divergent > 0 ? "critical" : "neutral"}>
                  Divergent: {sampleClassSummary.divergent}
                </StatusBadge>
                <StatusBadge tone={sampleClassSummary.lowQualityGps > 0 ? "warning" : "neutral"}>
                  Low-Quality GPS: {sampleClassSummary.lowQualityGps}
                </StatusBadge>
                <StatusBadge tone={sampleClassSummary.invalidFix > 0 ? "warning" : "neutral"}>
                  Invalid Fix: {sampleClassSummary.invalidFix}
                </StatusBadge>
                <StatusBadge
                  tone={sampleClassSummary.unmatchedFused > 0 ? "warning" : "neutral"}
                >
                  Unmatched Fused: {sampleClassSummary.unmatchedFused}
                </StatusBadge>
                <StatusBadge tone={sampleClassSummary.staleGpos > 0 ? "warning" : "neutral"}>
                  Stale Context: {sampleClassSummary.staleGpos}
                </StatusBadge>
                <StatusBadge
                  tone={sampleClassSummary.invalidCoords > 0 ? "critical" : "neutral"}
                >
                  Invalid Coords: {sampleClassSummary.invalidCoords}
                </StatusBadge>
              </div>
            )}

            {chartPoints.length === 0 ? (
              <div className="rounded border border-dashed border-[#242d3a] bg-[#0b0f14] p-6 text-center font-mono text-xs text-[#8b949e]">
                No aligned GPS series rows returned for this dataset. Check GPS availability or run
                Navigation Analysis with series preview enabled.
              </div>
            ) : (
              <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                {/* 1. Horizontal Residual */}
                <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-3">
                  <div className="mb-1.5 flex items-center justify-between">
                    <span className="text-xs font-semibold text-[#e6edf3]">
                      1. Horizontal Residual vs Time
                    </span>
                    <span className="font-mono text-[10px] text-[#8b949e]">
                      meters {residualThresholdM !== null ? `(thresh ${residualThresholdM} m)` : ""}
                    </span>
                  </div>
                  <div className="h-48 w-full">
                    <ResponsiveContainer width="100%" height={192}>
                      <LineChart data={chartPoints} syncId="nav-integrity-sync">
                        <CartesianGrid stroke="#1c2430" strokeDasharray="3 3" />
                        <XAxis
                          dataKey="relativeTimeS"
                          tick={{ fill: "#8b949e", fontSize: 10 }}
                          tickFormatter={(v: number) => `${v}s`}
                        />
                        <YAxis tick={{ fill: "#8b949e", fontSize: 10 }} width={44} />
                        <Tooltip contentStyle={TOOLTIP_STYLE} />
                        {residualThresholdM !== null && (
                          <ReferenceLine
                            y={residualThresholdM}
                            stroke="#f85149"
                            strokeDasharray="4 4"
                            label={{ value: `${residualThresholdM}m`, fill: "#f85149", fontSize: 10 }}
                          />
                        )}
                        <Line
                          type="monotone"
                          dataKey="horizontalResidualM"
                          name="Horiz Residual (m)"
                          stroke="#5b9bd5"
                          dot={false}
                          strokeWidth={1.6}
                          isAnimationActive={false}
                          connectNulls={false}
                        />
                      </LineChart>
                    </ResponsiveContainer>
                  </div>
                </div>

                {/* 2. GPS Quality (HDOP / h_acc) */}
                <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-3">
                  <div className="mb-1.5 flex items-center justify-between">
                    <span className="text-xs font-semibold text-[#e6edf3]">
                      2. GPS Uncertainty (HDOP &amp; h_acc)
                    </span>
                    <span className="font-mono text-[10px] text-[#8b949e]">HDOP / meters</span>
                  </div>
                  <div className="h-48 w-full">
                    <ResponsiveContainer width="100%" height={192}>
                      <LineChart data={chartPoints} syncId="nav-integrity-sync">
                        <CartesianGrid stroke="#1c2430" strokeDasharray="3 3" />
                        <XAxis
                          dataKey="relativeTimeS"
                          tick={{ fill: "#8b949e", fontSize: 10 }}
                          tickFormatter={(v: number) => `${v}s`}
                        />
                        <YAxis tick={{ fill: "#8b949e", fontSize: 10 }} width={44} />
                        <Tooltip contentStyle={TOOLTIP_STYLE} />
                        <Legend wrapperStyle={{ fontSize: "10px", fontFamily: "monospace" }} />
                        {maxHdopThreshold !== null && (
                          <ReferenceLine
                            y={maxHdopThreshold}
                            stroke="#e3b341"
                            strokeDasharray="4 4"
                          />
                        )}
                        {maxHAccThreshold !== null && (
                          <ReferenceLine
                            y={maxHAccThreshold}
                            stroke="#f85149"
                            strokeDasharray="4 4"
                          />
                        )}
                        <Line
                          type="monotone"
                          dataKey="hdop"
                          name="HDOP"
                          stroke="#d29922"
                          dot={false}
                          strokeWidth={1.5}
                          isAnimationActive={false}
                          connectNulls={false}
                        />
                        <Line
                          type="monotone"
                          dataKey="hAccM"
                          name="h_acc (m)"
                          stroke="#74a9d8"
                          dot={false}
                          strokeWidth={1.5}
                          isAnimationActive={false}
                          connectNulls={false}
                        />
                      </LineChart>
                    </ResponsiveContainer>
                  </div>
                </div>

                {/* 3. GPS Fix Type & Satellites */}
                <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-3">
                  <div className="mb-1.5 flex items-center justify-between">
                    <span className="text-xs font-semibold text-[#e6edf3]">
                      3. GPS Fix Type &amp; Satellites Visible
                    </span>
                    <span className="font-mono text-[10px] text-[#8b949e]">discrete fix / count</span>
                  </div>
                  <div className="h-48 w-full">
                    <ResponsiveContainer width="100%" height={192}>
                      <LineChart data={chartPoints} syncId="nav-integrity-sync">
                        <CartesianGrid stroke="#1c2430" strokeDasharray="3 3" />
                        <XAxis
                          dataKey="relativeTimeS"
                          tick={{ fill: "#8b949e", fontSize: 10 }}
                          tickFormatter={(v: number) => `${v}s`}
                        />
                        <YAxis tick={{ fill: "#8b949e", fontSize: 10 }} width={44} />
                        <Tooltip contentStyle={TOOLTIP_STYLE} />
                        <Legend wrapperStyle={{ fontSize: "10px", fontFamily: "monospace" }} />
                        <Line
                          type="stepAfter"
                          dataKey="gpsFixType"
                          name="Fix Type"
                          stroke="#56d364"
                          dot={false}
                          strokeWidth={1.5}
                          isAnimationActive={false}
                          connectNulls={false}
                        />
                        <Line
                          type="stepAfter"
                          dataKey="satellites"
                          name="Satellites"
                          stroke="#5b9bd5"
                          dot={false}
                          strokeWidth={1.5}
                          isAnimationActive={false}
                          connectNulls={false}
                        />
                      </LineChart>
                    </ResponsiveContainer>
                  </div>
                </div>

                {/* 4. Host Residual-Rate Behaviour */}
                <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-3">
                  <div className="mb-1.5 flex items-center justify-between">
                    <span className="text-xs font-semibold text-[#e6edf3]">
                      4. Host Residual-Rate Behaviour
                    </span>
                    <span className="font-mono text-[10px] text-[#8b949e]">m/s (host clock)</span>
                  </div>
                  <div className="h-48 w-full">
                    <ResponsiveContainer width="100%" height={192}>
                      <LineChart data={chartPoints} syncId="nav-integrity-sync">
                        <CartesianGrid stroke="#1c2430" strokeDasharray="3 3" />
                        <XAxis
                          dataKey="relativeTimeS"
                          tick={{ fill: "#8b949e", fontSize: 10 }}
                          tickFormatter={(v: number) => `${v}s`}
                        />
                        <YAxis tick={{ fill: "#8b949e", fontSize: 10 }} width={44} />
                        <Tooltip contentStyle={TOOLTIP_STYLE} />
                        <Line
                          type="monotone"
                          dataKey="residualRateMps"
                          name="Host Residual Rate (m/s)"
                          stroke="#e3b341"
                          dot={false}
                          strokeWidth={1.5}
                          isAnimationActive={false}
                          connectNulls={false}
                        />
                      </LineChart>
                    </ResponsiveContainer>
                  </div>
                </div>
              </div>
            )}
          </section>
        </>
      )}

      {/* C. Navigation Evidence Panel */}
      <section
        aria-label="Navigation evidence panel"
        className="rounded border border-[#242d3a] bg-[#0f141b] p-4"
      >
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
              C. Navigation Condition Evidence Panel
            </h3>
            <p className="mt-0.5 text-xs text-[#8b949e]">
              Detected M3.4.1 navigation events and M3.8 GPS/estimator diagnostics with exact
              thresholds, alternatives, missing evidence, and limits.
            </p>
          </div>
          {navigationConditions.length > 0 && (
            <span className="font-mono text-[11px] text-[#c9d1d9]">
              {navigationConditions.length} detected condition(s)
            </span>
          )}
        </div>

        {navigationConditions.length === 0 ? (
          <div className="rounded border border-dashed border-[#242d3a] bg-[#0b0f14] p-5 text-center font-mono text-xs text-[#8b949e]">
            {cachedAnom || cachedDiag
              ? "No navigation consistency or GPS condition events were triggered for this dataset."
              : "Click 'Run M3.4.1 Rules' above (or run M3.8 Diagnostics on /anomalies) to populate condition evidence."}
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
            <div className="space-y-2 lg:col-span-5">
              {navigationConditions.map((cond) => {
                const selected = activeCondition?.id === cond.id;
                return (
                  <button
                    key={cond.id}
                    type="button"
                    onClick={() => setSelectedConditionId(cond.id)}
                    className={`w-full rounded border p-2.5 text-left transition-colors ${
                      selected
                        ? "border-[#5b9bd5] bg-[#142232]"
                        : "border-[#242d3a] bg-[#0b0f14] hover:border-[#344154]"
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-1.5">
                      <span className="font-mono text-xs font-semibold text-[#e6edf3]">
                        {cond.id} · {cond.code}
                      </span>
                      <StatusBadge tone={severityToTone(cond.displaySeverity)}>
                        {cond.rawSeverity}
                      </StatusBadge>
                    </div>
                    <div className="mt-1 font-mono text-[11px] text-[#8b949e]">
                      {cond.category} · Session {cond.sessionId ?? "N/A"} · Samples:{" "}
                      {cond.sampleCount ?? "Aggregate"}
                    </div>
                    <p className="mt-1 line-clamp-2 text-xs text-[#c9d1d9]">{cond.explanation}</p>
                  </button>
                );
              })}
            </div>

            {activeCondition && (
              <div className="space-y-3 rounded border border-[#242d3a] bg-[#0b0f14] p-3.5 text-xs lg:col-span-7">
                <div className="flex flex-wrap items-start justify-between gap-2 border-b border-[#1c2430] pb-2.5">
                  <div>
                    <div className="font-mono text-xs font-semibold text-[#e6edf3]">
                      {activeCondition.id} — {activeCondition.code}
                    </div>
                    <div className="mt-0.5 font-mono text-[11px] text-[#8b949e]">
                      Category: {activeCondition.category} · Detector: {activeCondition.sourceDetector} ·
                      Source ({activeCondition.srcSystem ?? "?"}, {activeCondition.srcComponent ?? "?"}) ·
                      Session {activeCondition.sessionId ?? "N/A"}
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <StatusBadge tone={severityToTone(activeCondition.displaySeverity)}>
                      {activeCondition.rawSeverity}
                    </StatusBadge>
                    <button
                      type="button"
                      onClick={() => inspectInReplay(activeCondition)}
                      className="inline-flex items-center gap-1 rounded border border-[#2f5b88] bg-[#162b40] px-2.5 py-1 font-mono text-[11px] text-[#e6edf3] hover:bg-[#1c3854]"
                    >
                      <PlayCircle className="h-3.5 w-3.5" />
                      Inspect in 3D Replay
                    </button>
                  </div>
                </div>

                <div className="grid grid-cols-1 gap-2 font-mono text-[11px] sm:grid-cols-2">
                  <div>
                    <span className="text-[#8b949e]">Start Timestamp:</span>{" "}
                    <span className="text-[#e6edf3]">
                      {formatNsRelative(activeCondition.startTimeNs, originNs)}
                    </span>
                  </div>
                  <div>
                    <span className="text-[#8b949e]">End Timestamp:</span>{" "}
                    <span className="text-[#e6edf3]">
                      {formatNsRelative(activeCondition.endTimeNs, originNs)}
                    </span>
                  </div>
                  <div>
                    <span className="text-[#8b949e]">Supporting Samples:</span>{" "}
                    <span className="text-[#e6edf3]">
                      {activeCondition.sampleCount ?? "See correlated events"}
                    </span>
                  </div>
                  <div>
                    <span className="text-[#8b949e]">Clock:</span>{" "}
                    <span className="text-[#e6edf3]">
                      {activeCondition.alignmentClock ?? "N/A"}
                    </span>
                  </div>
                </div>

                <div>
                  <div className="font-mono text-[10px] uppercase text-[#8b949e]">Explanation</div>
                  <p className="mt-1 text-[#e6edf3]">{activeCondition.explanation}</p>
                </div>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div>
                    <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                      Observed Values
                    </div>
                    <pre className="mt-1 max-h-32 overflow-auto rounded border border-[#1c2430] bg-[#0f141b] p-2 font-mono text-[10px] text-[#c9d1d9]">
                      {Object.keys(activeCondition.evidence).length > 0
                        ? JSON.stringify(activeCondition.evidence, null, 2)
                        : activeCondition.whatWasObserved.join("\n") || "N/A"}
                    </pre>
                  </div>
                  <div>
                    <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                      Configured Thresholds
                    </div>
                    <pre className="mt-1 max-h-32 overflow-auto rounded border border-[#1c2430] bg-[#0f141b] p-2 font-mono text-[10px] text-[#c9d1d9]">
                      {Object.keys(activeCondition.thresholds).length > 0
                        ? JSON.stringify(activeCondition.thresholds, null, 2)
                        : "N/A"}
                    </pre>
                  </div>
                </div>

                <div className="grid grid-cols-1 gap-3 border-t border-[#1c2430] pt-2.5 sm:grid-cols-3">
                  <div>
                    <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                      Alternative Explanations
                    </div>
                    <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[11px] text-[#c9d1d9]">
                      {activeCondition.alternativeExplanations.length > 0 ? (
                        activeCondition.alternativeExplanations.map((alt, i) => (
                          <li key={i}>{alt}</li>
                        ))
                      ) : (
                        <li className="text-[#8b949e]">
                          None returned by single-stream rule; run M3.8 Diagnostics for multi-sensor
                          alternatives.
                        </li>
                      )}
                    </ul>
                  </div>
                  <div>
                    <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                      Missing Evidence
                    </div>
                    <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[11px] text-[#e3b341]">
                      {activeCondition.missingEvidence.length > 0 ? (
                        activeCondition.missingEvidence.map((m, i) => <li key={i}>{m}</li>)
                      ) : (
                        <li className="text-[#8b949e]">No missing telemetry flagged.</li>
                      )}
                    </ul>
                  </div>
                  <div>
                    <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                      Cannot Conclude
                    </div>
                    <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[11px] text-[#c9d1d9]">
                      {activeCondition.cannotConclude.map((c, i) => (
                        <li key={i}>{c}</li>
                      ))}
                    </ul>
                  </div>
                </div>
              </div>
            )}
          </div>
        )}
      </section>
    </div>
  );
}
