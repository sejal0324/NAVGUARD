import {
  AlertCircle,
  ArrowRight,
  Compass,
  FileText,
  FlaskConical,
  Loader2,
  Play,
  RefreshCw,
  ShieldAlert,
  Square,
} from "lucide-react";
import { Link } from "react-router-dom";

import { AnalysisType, JobType } from "../api/jobs";
import { StatusBadge, StatusTone } from "../components/StatusBadge";
import { TelemetryPreviewCard } from "../components/TelemetryPreviewCard";
import { useNavguard } from "../context/NavguardContext";
import { useAnalysisJob } from "../hooks/useAnalysisJob";

const JOB_TARGET_ROUTE: Record<JobType, { to: string; label: string }> = {
  navigation: { to: "/navigation", label: "Open Navigation Integrity" },
  anomalies: { to: "/anomalies", label: "Open Anomaly Diagnostics" },
  multisensor: { to: "/analysis", label: "Open Flight Analysis" },
  diagnostics: { to: "/reports", label: "Open Reports" },
  evaluation: { to: "/evaluation", label: "Open Evaluation" },
};

function jobStatusTone(status: string): StatusTone {
  switch (status) {
    case "completed":
      return "healthy";
    case "running":
    case "queued":
      return "info";
    case "cancelled":
      return "warning";
    case "failed":
      return "critical";
    default:
      return "neutral";
  }
}

export function OverviewPage() {
  const {
    health,
    healthStatus,
    healthError,
    refreshHealth,
    datasetList,
    datasetsLoading,
    datasetsError,
    refreshDatasets,
    selectedDatasetId,
    selectDataset,
    selectedDatasetDetail,
    detailLoading,
    detailError,
    refreshSelectedDetail,
    selectedDatasetQuality,
    qualityLoading,
    qualityError,
    runSelectedDatasetQuality,
    recordCompletedJobResult,
    selectedNavigationPreview,
  } = useNavguard();

  const { state: jobState, submitDatasetAnalysis, submitEvaluation, requestCancel } =
    useAnalysisJob({
      onCompleted: (resultResp) => {
        recordCompletedJobResult({
          jobId: resultResp.job_id,
          jobType: resultResp.analysis_type,
          datasetId: resultResp.dataset_id,
          completedAtUtc: resultResp.completed_at_utc,
          result: resultResp.result,
        });
      },
    });

  const jobBusy = jobState.isSubmitting || jobState.isPolling;

  const handleRunAnalysis = (type: AnalysisType) => {
    if (!selectedDatasetId || jobBusy) return;
    const config =
      type === "navigation"
        ? { include_series_preview: true, series_limit: 200 }
        : {};
    void submitDatasetAnalysis(selectedDatasetId, type, config);
  };

  const handleRunEvaluation = () => {
    if (jobBusy) return;
    void submitEvaluation({
      detector: "both",
      include_calibration_dev: true,
      run_robustness: true,
    });
  };

  const selectedSummary = datasetList?.datasets.find(
    (d) => d.dataset_id === selectedDatasetId,
  );
  const profilesObserved = Array.from(
    new Set(
      (datasetList?.datasets ?? [])
        .map((d) => d.schema_version)
        .filter((v): v is string => Boolean(v)),
    ),
  );

  const observedStreams =
    selectedDatasetQuality?.dataset_summary.supported_message_types_observed ?? [];

  const durationSecondsFromNav =
    selectedNavigationPreview &&
    typeof selectedNavigationPreview.alignment_diagnostics === "object"
      ? (() => {
          const rows = selectedNavigationPreview.series_rows ?? [];
          const clocks = rows
            .map((r) => r.alignment_clock_ns)
            .filter((v): v is number => typeof v === "number");
          if (clocks.length >= 2) {
            return (Math.max(...clocks) - Math.min(...clocks)) / 1e9;
          }
          return null;
        })()
      : null;

  return (
    <div className="space-y-4">
      {/* Scope & Research Boundary Banner */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-[#242d3a] bg-[#0f141b] px-4 py-2.5 text-xs text-[#8b949e]">
        <div>
          <span className="font-mono font-semibold text-[#c9d1d9]">
            WORKSTATION SCOPE:
          </span>{" "}
          Historical CSV diagnostics, offline fault-injection evaluation, and PX4 SITL
          captures. Live MAVLink telemetry is not implemented. Consistency anomalies do
          not by themselves prove RF GPS spoofing.
        </div>
        <StatusBadge tone="neutral">NO LIVE TELEMETRY</StatusBadge>
      </div>

      {/* Top Grid: A. System Status & B. Dataset Overview */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        {/* A. System Status */}
        <section
          aria-label="System Status"
          className="rounded border border-[#242d3a] bg-[#0f141b] p-4"
        >
          <div className="mb-3 flex items-center justify-between border-b border-[#242d3a] pb-2.5">
            <h2 className="text-sm font-semibold text-[#e6edf3]">
              A. System Status
            </h2>
            <button
              type="button"
              onClick={() => void refreshHealth()}
              className="inline-flex items-center gap-1.5 rounded border border-[#2c3544] bg-[#161c25] px-2.5 py-1 text-xs text-[#c9d1d9] hover:border-[#4c82af] hover:text-white"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Refresh
            </button>
          </div>

          {healthStatus === "checking" && !health ? (
            <div className="space-y-2" data-testid="health-loading">
              <div className="h-5 w-40 animate-pulse rounded bg-[#1b222c]" />
              <div className="h-16 animate-pulse rounded bg-[#161c25]" />
            </div>
          ) : healthStatus === "disconnected" ? (
            <div
              role="alert"
              className="rounded border border-[#6e2426] bg-[#2a1315] p-3 text-xs text-[#ff7b72]"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono font-semibold">
                  BACKEND HEALTH CHECK FAILED
                </span>
                <button
                  type="button"
                  onClick={() => void refreshHealth()}
                  className="rounded border border-[#6e2426] bg-[#1a0d0e] px-2 py-0.5 font-mono text-[11px] hover:bg-[#3a1a1d]"
                >
                  Retry
                </button>
              </div>
              <p className="mt-1 font-mono text-[11px] text-[#f0a8a3]">
                {healthError ?? "Could not reach /api/v1/health."}
              </p>
              <div className="mt-2 grid grid-cols-2 gap-2 border-t border-[#6e2426]/60 pt-2 font-mono text-[10px]">
                <span>API Connection: DISCONNECTED</span>
                <span>Backend Service: UNAVAILABLE</span>
                <span>
                  Dataset Registry:{" "}
                  {datasetsError
                    ? "ERROR"
                    : datasetList
                      ? `LOADED (${datasetList.total_count})`
                      : datasetsLoading
                        ? "LOADING..."
                        : "UNAVAILABLE"}
                </span>
                <span>Live MAVLink: UNAVAILABLE / NOT IMPLEMENTED</span>
              </div>
            </div>
          ) : health ? (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center gap-2">
                <StatusBadge tone="healthy">API CONNECTED</StatusBadge>
                <StatusBadge tone="healthy">BACKEND AVAILABLE</StatusBadge>
                <span className="font-mono text-xs text-[#c9d1d9]">
                  {health.service} v{health.version}
                </span>
                <span className="font-mono text-xs text-[#74a9d8]">
                  [{health.phase}]
                </span>
              </div>

              <div className="grid grid-cols-2 gap-2 text-xs sm:grid-cols-3">
                <div className="rounded border border-[#242d3a] bg-[#0d1117] p-2">
                  <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                    Dataset Registry
                  </div>
                  <div className="mt-1">
                    {datasetsError ? (
                      <StatusBadge tone="critical">LOAD FAILED</StatusBadge>
                    ) : datasetList ? (
                      <StatusBadge tone="healthy">
                        LOADED ({datasetList.total_count})
                      </StatusBadge>
                    ) : datasetsLoading ? (
                      <StatusBadge tone="info">LOADING...</StatusBadge>
                    ) : (
                      <StatusBadge tone="neutral">PENDING</StatusBadge>
                    )}
                  </div>
                </div>

                <div className="rounded border border-[#242d3a] bg-[#0d1117] p-2">
                  <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                    Historical Analysis
                  </div>
                  <div className="mt-1">
                    <StatusBadge
                      tone={health.capabilities.csv_analysis_enabled ? "healthy" : "neutral"}
                    >
                      {health.capabilities.csv_analysis_enabled ? "AVAILABLE" : "DISABLED"}
                    </StatusBadge>
                  </div>
                </div>

                <div className="rounded border border-[#242d3a] bg-[#0d1117] p-2">
                  <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                    CSV Upload
                  </div>
                  <div className="mt-1">
                    <StatusBadge
                      tone={health.capabilities.csv_upload_enabled ? "healthy" : "neutral"}
                    >
                      {health.capabilities.csv_upload_enabled ? "ENABLED" : "DISABLED"}
                    </StatusBadge>
                  </div>
                </div>

                <div className="rounded border border-[#242d3a] bg-[#0d1117] p-2">
                  <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                    Evaluation M3.9
                  </div>
                  <div className="mt-1">
                    <StatusBadge
                      tone={
                        health.capabilities.evaluation_api_enabled ? "healthy" : "neutral"
                      }
                    >
                      {health.capabilities.evaluation_api_enabled
                        ? "ENABLED"
                        : "DISABLED"}
                    </StatusBadge>
                  </div>
                </div>

                <div className="rounded border border-[#242d3a] bg-[#0d1117] p-2">
                  <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                    Background Jobs
                  </div>
                  <div className="mt-1 font-mono text-xs text-[#c9d1d9]">
                    {health.capabilities.background_jobs_enabled
                      ? `${health.capabilities.job_worker_count} workers / cap ${health.capabilities.job_max_queue_size}`
                      : "DISABLED"}
                  </div>
                </div>

                <div className="rounded border border-[#242d3a] bg-[#0d1117] p-2">
                  <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                    Live MAVLink Stream
                  </div>
                  <div className="mt-1">
                    <StatusBadge tone="neutral">
                      {health.capabilities.live_mavlink_enabled
                        ? "ENABLED"
                        : "UNAVAILABLE / NOT IMPLEMENTED"}
                    </StatusBadge>
                  </div>
                </div>
              </div>

              <div className="flex flex-wrap gap-3 border-t border-[#242d3a] pt-2 font-mono text-[11px] text-[#8b949e]">
                <span>
                  Schemas:{" "}
                  {health.supported_schemas.map((s) => s.version).join(", ")}
                </span>
                <span>
                  Detectors:{" "}
                  {Object.values(health.detector_versions)
                    .map((d) => d.version)
                    .join(", ")}
                </span>
              </div>
            </div>
          ) : null}
        </section>

        {/* B. Dataset Overview */}
        <section
          aria-label="Dataset Overview"
          className="rounded border border-[#242d3a] bg-[#0f141b] p-4"
        >
          <div className="mb-3 flex items-center justify-between border-b border-[#242d3a] pb-2.5">
            <h2 className="text-sm font-semibold text-[#e6edf3]">
              B. Dataset Overview
            </h2>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => void refreshDatasets()}
                className="inline-flex items-center gap-1.5 rounded border border-[#2c3544] bg-[#161c25] px-2.5 py-1 text-xs text-[#c9d1d9] hover:border-[#4c82af] hover:text-white"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                Reload
              </button>
              <Link
                to="/datasets"
                className="inline-flex items-center gap-1 rounded border border-[#2d4f73] bg-[#132234] px-2.5 py-1 text-xs text-[#74a9d8] hover:bg-[#192d45]"
              >
                Manage
                <ArrowRight className="h-3 w-3" />
              </Link>
            </div>
          </div>

          {datasetsLoading && !datasetList ? (
            <div className="space-y-2" data-testid="datasets-loading">
              <div className="h-12 animate-pulse rounded bg-[#161c25]" />
              <div className="h-9 animate-pulse rounded bg-[#161c25]" />
            </div>
          ) : datasetsError ? (
            <div
              role="alert"
              className="rounded border border-[#6e2426] bg-[#2a1315] p-3 text-xs text-[#ff7b72]"
            >
              <div className="flex items-center justify-between">
                <span className="font-mono font-semibold">
                  FAILED TO LOAD DATASETS
                </span>
                <button
                  type="button"
                  onClick={() => void refreshDatasets()}
                  className="rounded border border-[#6e2426] bg-[#1a0d0e] px-2 py-0.5 font-mono text-[11px]"
                >
                  Retry
                </button>
              </div>
              <p className="mt-1 font-mono text-[11px]">{datasetsError}</p>
            </div>
          ) : datasetList ? (
            <div className="space-y-3">
              <div className="grid grid-cols-3 gap-2">
                <div className="rounded border border-[#242d3a] bg-[#0d1117] p-2.5">
                  <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                    Total Datasets
                  </div>
                  <div className="mt-1 font-mono text-lg font-semibold text-[#e6edf3]">
                    {datasetList.total_count}
                  </div>
                </div>
                <div className="rounded border border-[#242d3a] bg-[#0d1117] p-2.5">
                  <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                    Uploaded
                  </div>
                  <div className="mt-1 font-mono text-lg font-semibold text-[#74a9d8]">
                    {datasetList.upload_count}
                  </div>
                </div>
                <div className="rounded border border-[#242d3a] bg-[#0d1117] p-2.5">
                  <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                    Workspace (RO)
                  </div>
                  <div className="mt-1 font-mono text-lg font-semibold text-[#c9d1d9]">
                    {datasetList.workspace_count}
                  </div>
                </div>
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="overview-dataset-selector"
                  className="block font-mono text-[11px] uppercase tracking-wider text-[#8b949e]"
                >
                  Active Dataset Selector
                </label>
                <div className="flex gap-2">
                  <select
                    id="overview-dataset-selector"
                    value={selectedDatasetId ?? ""}
                    onChange={(e) =>
                      selectDataset(e.target.value ? e.target.value : null)
                    }
                    className="w-full rounded border border-[#2c3544] bg-[#0d1117] px-2.5 py-1.5 font-mono text-xs text-[#e6edf3] focus:border-[#5b9bd5] focus:outline-none"
                  >
                    <option value="">-- Select a registered dataset --</option>
                    {datasetList.datasets.map((ds) => (
                      <option key={ds.dataset_id} value={ds.dataset_id}>
                        {ds.dataset_id} ({ds.source_kind === "upload" ? "upload" : "workspace"})
                        {ds.schema_version ? ` [${ds.schema_version}]` : ""}
                      </option>
                    ))}
                  </select>
                  {selectedDatasetId && (
                    <button
                      type="button"
                      onClick={() => selectDataset(null)}
                      className="rounded border border-[#2c3544] bg-[#161c25] px-2.5 py-1 text-xs text-[#8b949e] hover:text-[#e6edf3]"
                    >
                      Clear
                    </button>
                  )}
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[#242d3a] pt-2 text-xs">
                <span className="font-mono text-[11px] text-[#8b949e]">
                  Profiles:{" "}
                  {profilesObserved.length > 0
                    ? profilesObserved.join(", ")
                    : "None"}
                </span>
                <span className="font-mono text-[11px] text-[#8b949e]">
                  Quality:{" "}
                  {selectedDatasetQuality ? (
                    <span className="text-[#56d364]">
                      AUDITED ({selectedDatasetQuality.limitations.length} notes)
                    </span>
                  ) : selectedDatasetId ? (
                    <span>Not run yet</span>
                  ) : (
                    <span>N/A</span>
                  )}
                </span>
              </div>
            </div>
          ) : null}
        </section>
      </div>

      {/* Middle Grid: C. Flight Summary & D. Analysis Shortcuts */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        {/* C. Flight Summary */}
        <section
          aria-label="Flight Summary"
          className="rounded border border-[#242d3a] bg-[#0f141b] p-4 xl:col-span-5"
        >
          <div className="mb-3 flex items-center justify-between border-b border-[#242d3a] pb-2.5">
            <h2 className="text-sm font-semibold text-[#e6edf3]">
              C. Flight Summary
            </h2>
            {selectedDatasetId && (
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => void refreshSelectedDetail()}
                  disabled={detailLoading}
                  className="rounded border border-[#2c3544] bg-[#161c25] px-2 py-1 font-mono text-[11px] text-[#c9d1d9] hover:border-[#4c82af] disabled:opacity-50"
                >
                  {detailLoading ? "Loading..." : "Reload Meta"}
                </button>
                <button
                  type="button"
                  onClick={() => void runSelectedDatasetQuality()}
                  disabled={qualityLoading}
                  className="rounded border border-[#2d4f73] bg-[#132234] px-2 py-1 font-mono text-[11px] text-[#74a9d8] hover:bg-[#192d45] disabled:opacity-50"
                >
                  {qualityLoading ? "Auditing..." : "Run Quality Check"}
                </button>
              </div>
            )}
          </div>

          {!selectedDatasetId ? (
            <div className="rounded border border-dashed border-[#2c3544] bg-[#0d1117] px-4 py-8 text-center">
              <p className="font-mono text-xs text-[#8b949e]">
                NO DATASET SELECTED — Choose an uploaded or workspace dataset to inspect
                verified schema, record count, streams, and SHA-256 provenance.
              </p>
            </div>
          ) : detailError ? (
            <div
              role="alert"
              className="rounded border border-[#6e2426] bg-[#2a1315] p-3 text-xs text-[#ff7b72]"
            >
              {detailError}
            </div>
          ) : detailLoading && !selectedDatasetDetail ? (
            <div className="space-y-2" data-testid="detail-loading">
              <div className="h-6 animate-pulse rounded bg-[#161c25]" />
              <div className="h-24 animate-pulse rounded bg-[#161c25]" />
            </div>
          ) : (
            <div className="space-y-3">
              {qualityError && (
                <div
                  role="alert"
                  className="rounded border border-[#6e2426] bg-[#2a1315] p-2 font-mono text-[11px] text-[#ff7b72]"
                >
                  Quality audit failed: {qualityError}
                </div>
              )}

              <dl className="grid grid-cols-2 gap-2 text-xs">
                <div className="rounded border border-[#242d3a] bg-[#0d1117] p-2">
                  <dt className="font-mono text-[10px] uppercase text-[#8b949e]">
                    Dataset File
                  </dt>
                  <dd className="mt-0.5 truncate font-mono text-[#e6edf3]">
                    {selectedDatasetDetail?.filename ??
                      selectedSummary?.filename ??
                      selectedDatasetId}
                  </dd>
                </div>

                <div className="rounded border border-[#242d3a] bg-[#0d1117] p-2">
                  <dt className="font-mono text-[10px] uppercase text-[#8b949e]">
                    Schema Profile
                  </dt>
                  <dd className="mt-0.5 font-mono text-[#74a9d8]">
                    {selectedDatasetDetail?.schema_version ??
                      selectedSummary?.schema_version ??
                      "Unavailable"}
                  </dd>
                </div>

                <div className="rounded border border-[#242d3a] bg-[#0d1117] p-2">
                  <dt className="font-mono text-[10px] uppercase text-[#8b949e]">
                    Record Count
                  </dt>
                  <dd className="mt-0.5 font-mono text-[#e6edf3]">
                    {selectedDatasetDetail
                      ? selectedDatasetDetail.num_records.toLocaleString()
                      : selectedSummary?.num_records != null
                        ? selectedSummary.num_records.toLocaleString()
                        : "Unavailable"}
                  </dd>
                </div>

                <div className="rounded border border-[#242d3a] bg-[#0d1117] p-2">
                  <dt className="font-mono text-[10px] uppercase text-[#8b949e]">
                    Duration
                  </dt>
                  <dd className="mt-0.5 font-mono text-[#e6edf3]">
                    {durationSecondsFromNav !== null
                      ? `${durationSecondsFromNav.toFixed(2)} s (nav window)`
                      : "Not in metadata"}
                  </dd>
                </div>

                <div className="col-span-2 rounded border border-[#242d3a] bg-[#0d1117] p-2">
                  <dt className="font-mono text-[10px] uppercase text-[#8b949e]">
                    SHA-256 Provenance
                  </dt>
                  <dd className="mt-0.5 break-all font-mono text-[11px] text-[#c9d1d9]">
                    {selectedDatasetDetail?.sha256 ??
                      selectedSummary?.sha256 ??
                      "Computed on load"}
                  </dd>
                </div>

                <div className="col-span-2 rounded border border-[#242d3a] bg-[#0d1117] p-2">
                  <dt className="font-mono text-[10px] uppercase text-[#8b949e]">
                    Message Streams
                  </dt>
                  <dd className="mt-1 font-mono text-[11px] text-[#c9d1d9]">
                    {observedStreams.length > 0
                      ? observedStreams.join(", ")
                      : "Click 'Run Quality Check' to inspect observed MAVLink streams."}
                  </dd>
                </div>
              </dl>

              {selectedDatasetDetail &&
                selectedDatasetDetail.validation_warnings.length > 0 && (
                  <div className="rounded border border-[#5e4716] bg-[#272010] p-2 text-[11px] text-[#e3b341]">
                    {selectedDatasetDetail.validation_warnings.map((warn) => (
                      <div key={warn} className="font-mono">
                        {warn}
                      </div>
                    ))}
                  </div>
                )}
            </div>
          )}
        </section>

        {/* D. Analysis Shortcuts & Background Job Status */}
        <section
          aria-label="Analysis Shortcuts"
          className="rounded border border-[#242d3a] bg-[#0f141b] p-4 xl:col-span-7"
        >
          <div className="mb-3 flex items-center justify-between border-b border-[#242d3a] pb-2.5">
            <div>
              <h2 className="text-sm font-semibold text-[#e6edf3]">
                D. Offline Analysis & Evaluation Shortcuts
              </h2>
              <p className="text-xs text-[#8b949e]">
                Dispatches asynchronous background jobs via /api/v1/jobs and /api/v1/evaluation/run.
              </p>
            </div>
            <StatusBadge tone="info">ASYNC WORKER QUEUE</StatusBadge>
          </div>

          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
            <button
              type="button"
              disabled={!selectedDatasetId || jobBusy}
              onClick={() => handleRunAnalysis("navigation")}
              className="flex items-center justify-between rounded border border-[#2c3544] bg-[#161c25] px-3 py-2 text-left text-xs font-medium text-[#e6edf3] hover:border-[#4c82af] disabled:cursor-not-allowed disabled:opacity-45"
            >
              <span className="flex items-center gap-2">
                <Compass className="h-4 w-4 text-[#74a9d8]" />
                Run Navigation Analysis
              </span>
              <Play className="h-3.5 w-3.5 text-[#8b949e]" />
            </button>

            <button
              type="button"
              disabled={!selectedDatasetId || jobBusy}
              onClick={() => handleRunAnalysis("anomalies")}
              className="flex items-center justify-between rounded border border-[#2c3544] bg-[#161c25] px-3 py-2 text-left text-xs font-medium text-[#e6edf3] hover:border-[#4c82af] disabled:cursor-not-allowed disabled:opacity-45"
            >
              <span className="flex items-center gap-2">
                <AlertCircle className="h-4 w-4 text-[#e3b341]" />
                Run M3.4.1 Anomalies
              </span>
              <Play className="h-3.5 w-3.5 text-[#8b949e]" />
            </button>

            <button
              type="button"
              disabled={!selectedDatasetId || jobBusy}
              onClick={() => handleRunAnalysis("multisensor")}
              className="flex items-center justify-between rounded border border-[#2c3544] bg-[#161c25] px-3 py-2 text-left text-xs font-medium text-[#e6edf3] hover:border-[#4c82af] disabled:cursor-not-allowed disabled:opacity-45"
            >
              <span className="flex items-center gap-2">
                <ShieldAlert className="h-4 w-4 text-[#56d364]" />
                Run M3.8 Multi-Sensor
              </span>
              <Play className="h-3.5 w-3.5 text-[#8b949e]" />
            </button>

            <button
              type="button"
              disabled={!selectedDatasetId || jobBusy}
              onClick={() => handleRunAnalysis("diagnostics")}
              className="flex items-center justify-between rounded border border-[#2c3544] bg-[#161c25] px-3 py-2 text-left text-xs font-medium text-[#e6edf3] hover:border-[#4c82af] disabled:cursor-not-allowed disabled:opacity-45"
            >
              <span className="flex items-center gap-2">
                <FileText className="h-4 w-4 text-[#74a9d8]" />
                Generate Diagnostic Report
              </span>
              <Play className="h-3.5 w-3.5 text-[#8b949e]" />
            </button>

            <button
              type="button"
              disabled={jobBusy}
              onClick={handleRunEvaluation}
              className="flex items-center justify-between rounded border border-[#2d4f73] bg-[#132234] px-3 py-2 text-left text-xs font-medium text-[#e6edf3] hover:bg-[#192d45] disabled:cursor-not-allowed disabled:opacity-45 sm:col-span-2"
            >
              <span className="flex items-center gap-2">
                <FlaskConical className="h-4 w-4 text-[#74a9d8]" />
                Start M3.9 Evaluation Suite (M3.4.1 + M3.8)
              </span>
              <Play className="h-3.5 w-3.5 text-[#74a9d8]" />
            </button>
          </div>

          {!selectedDatasetId && (
            <p className="mt-2 font-mono text-[11px] text-[#8b949e]">
              Select a dataset to enable per-flight analysis actions. M3.9 evaluation runs
              across the registered benchmark suite.
            </p>
          )}

          {/* Active / Latest Job Execution Panel */}
          <div className="mt-4 rounded border border-[#242d3a] bg-[#0d1117] p-3">
            {!jobState.submitResponse && !jobState.isSubmitting && !jobState.error ? (
              <div className="font-mono text-xs text-[#8b949e]">
                IDLE — No active background job in progress.
              </div>
            ) : (
              <div className="space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-xs font-semibold uppercase text-[#e6edf3]">
                      {jobState.jobType ?? "job"}
                    </span>
                    {jobState.statusResponse && (
                      <StatusBadge tone={jobStatusTone(jobState.statusResponse.status)}>
                        {jobState.isPolling && (
                          <Loader2 className="h-3 w-3 animate-spin" />
                        )}
                        {jobState.statusResponse.status}
                      </StatusBadge>
                    )}
                    {jobState.submitResponse && (
                      <span className="font-mono text-[11px] text-[#8b949e]">
                        ID: {jobState.submitResponse.job_id}
                      </span>
                    )}
                  </div>

                  <div className="flex items-center gap-2">
                    {jobState.statusResponse &&
                      (jobState.statusResponse.status === "queued" ||
                        jobState.statusResponse.status === "running") && (
                        <button
                          type="button"
                          disabled={jobState.isCancelling}
                          onClick={() => void requestCancel()}
                          className="inline-flex items-center gap-1 rounded border border-[#5e4716] bg-[#272010] px-2 py-0.5 font-mono text-[11px] text-[#e3b341] hover:bg-[#352b16] disabled:opacity-50"
                        >
                          <Square className="h-3 w-3" />
                          {jobState.isCancelling ? "Cancelling..." : "Cancel"}
                        </button>
                      )}

                    {jobState.statusResponse?.status === "completed" &&
                      jobState.jobType && (
                        <Link
                          to={JOB_TARGET_ROUTE[jobState.jobType].to}
                          className="inline-flex items-center gap-1 rounded border border-[#235634] bg-[#12261c] px-2.5 py-0.5 font-mono text-[11px] text-[#56d364] hover:bg-[#183325]"
                        >
                          {JOB_TARGET_ROUTE[jobState.jobType].label}
                          <ArrowRight className="h-3 w-3" />
                        </Link>
                      )}
                  </div>
                </div>

                {jobState.statusResponse?.progress && (
                  <div className="font-mono text-xs text-[#c9d1d9]">
                    Stage:{" "}
                    <span className="text-[#74a9d8]">
                      {jobState.statusResponse.progress.current_stage}
                    </span>{" "}
                    ({jobState.statusResponse.progress.completed_stages}/
                    {jobState.statusResponse.progress.total_stages} discrete stages)
                  </div>
                )}

                {jobState.cancelNotice && (
                  <div className="rounded border border-[#5e4716] bg-[#272010] px-2.5 py-1.5 font-mono text-[11px] text-[#e3b341]">
                    {jobState.cancelNotice}
                  </div>
                )}

                {jobState.error && (
                  <div
                    role="alert"
                    className="rounded border border-[#6e2426] bg-[#2a1315] px-2.5 py-1.5 font-mono text-[11px] text-[#ff7b72]"
                  >
                    {jobState.error.code}: {jobState.error.message}
                  </div>
                )}

                {jobState.resultResponse && (
                  <div className="font-mono text-[11px] text-[#56d364]">
                    Completed at {jobState.resultResponse.completed_at_utc} — Result
                    retrieved and cached for workspace pages.
                  </div>
                )}
              </div>
            )}
          </div>
        </section>
      </div>

      {/* E. Telemetry Preview */}
      <TelemetryPreviewCard
        datasetId={selectedDatasetId}
        navigationResult={selectedNavigationPreview}
      />
    </div>
  );
}
