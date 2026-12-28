import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  BarChart3,
  CheckSquare,
  FlaskConical,
  Play,
  RefreshCw,
  ShieldAlert,
} from "lucide-react";

import {
  EvaluationDatasetItem,
  EvaluationDetectorMetrics,
  EvaluationReportPayload,
} from "../api/evaluation";
import { JobResultResponse } from "../api/jobs";
import { JobStatusBanner } from "../components/diagnostics/JobStatusBanner";
import { StatusBadge, StatusTone } from "../components/StatusBadge";
import { useNavguard } from "../context/NavguardContext";
import { useAnalysisJob } from "../hooks/useAnalysisJob";

type ExperimentCategoryFilter =
  | "all"
  | "normal"
  | "offline_injected"
  | "disarmed_sitl"
  | "heldout_offline"
  | "excluded";

function fmtMetricNum(val: number | null | undefined, digits = 3): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "N/A";
  return val.toFixed(digits);
}

function fmtPct(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "N/A";
  return `${(val * 100).toFixed(1)}%`;
}

function fmtCi(ci: [number, number] | null | undefined): string {
  if (!ci || ci.length !== 2) return "N/A";
  return `[${(ci[0] * 100).toFixed(1)}%, ${(ci[1] * 100).toFixed(1)}%]`;
}

function classifyExperimentBucket(
  item: EvaluationDatasetItem,
): Exclude<ExperimentCategoryFilter, "all"> {
  if (!item.eligible_for_evaluation) return "excluded";
  if (item.label_kind === "normal_flight") return "normal";
  if (item.flight_status === "disarmed_ground") return "disarmed_sitl";
  if (
    item.dataset_role === "heldout_unseen_fault" ||
    item.dataset_role === "heldout_known_replication"
  ) {
    return "heldout_offline";
  }
  return "offline_injected";
}

function bucketEvidenceTag(bucket: Exclude<ExperimentCategoryFilter, "all">): {
  label: string;
  tone: StatusTone;
  caveat: string;
} {
  switch (bucket) {
    case "normal":
      return {
        label: "A. NORMAL FLIGHT OBSERVATION",
        tone: "healthy",
        caveat: "Nominal PX4 SITL airborne mission capture.",
      };
    case "offline_injected":
      return {
        label: "B. OFFLINE INJECTED FAULT",
        tone: "info",
        caveat: "Offline software-perturbed CSV (NOT a physical flight fault).",
      };
    case "disarmed_sitl":
      return {
        label: "C. DISARMED SITL EXPERIMENT",
        tone: "warning",
        caveat: "Bench disarmed SITL capture (NOT armed closed-loop flight validation).",
      };
    case "heldout_offline":
      return {
        label: "D. HELD-OUT OFFLINE VALIDATION",
        tone: "info",
        caveat: "Offline fault injection on independent Run02/Run03 flight (no EKF2 feedback).",
      };
    case "excluded":
      return {
        label: "EXCLUDED / ARCHIVAL",
        tone: "neutral",
        caveat: "Excluded from M3.9 benchmark scoring.",
      };
  }
}

export function ExperimentsPage() {
  const navigate = useNavigate();
  const {
    evaluationRegistry,
    evaluationRegistryLoading,
    evaluationRegistryError,
    loadEvaluationRegistry,
    latestResultsByType,
    recordCompletedJobResult,
    selectDataset,
  } = useNavguard();

  const [bucketFilter, setBucketFilter] = useState<ExperimentCategoryFilter>("all");
  const [selectedIds, setSelectedIds] = useState<string[]>([
    "stage_b_gps_loss",
    "stage_b_imu_accel_garbage",
    "run02_heldout_flight",
  ]);
  const [runRobustness, setRunRobustness] = useState(false);

  useEffect(() => {
    void loadEvaluationRegistry(false);
  }, [loadEvaluationRegistry]);

  const handleEvalComplete = useCallback(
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

  const evalJob = useAnalysisJob({ onCompleted: handleEvalComplete });
  const report = (latestResultsByType.evaluation?.result ??
    null) as unknown as EvaluationReportPayload | null;

  const datasets = evaluationRegistry?.datasets ?? [];
  const filteredDatasets = useMemo(() => {
    if (bucketFilter === "all") return datasets;
    return datasets.filter((d) => classifyExperimentBucket(d) === bucketFilter);
  }, [bucketFilter, datasets]);

  const eligibleIds = useMemo(
    () => datasets.filter((d) => d.eligible_for_evaluation && d.available_on_disk).map((d) => d.dataset_id),
    [datasets],
  );

  const validationStatus =
    report?.independent_validation_status ??
    (evaluationRegistry?.independent_validation_status as
      | EvaluationReportPayload["independent_validation_status"]
      | undefined);

  const perDatasetById = useMemo(() => {
    const map: Record<string, EvaluationReportPayload["per_dataset_results"][number]> = {};
    for (const item of report?.per_dataset_results ?? []) {
      map[item.dataset_id] = item;
    }
    return map;
  }, [report]);

  const toggleSelect = (datasetId: string) => {
    setSelectedIds((prev) =>
      prev.includes(datasetId) ? prev.filter((id) => id !== datasetId) : [...prev, datasetId],
    );
  };

  const applyPreset = (kind: "stage_b" | "heldout" | "all_eligible") => {
    if (kind === "stage_b") {
      setSelectedIds(
        datasets
          .filter(
            (d) =>
              d.eligible_for_evaluation &&
              d.available_on_disk &&
              d.flight_status === "disarmed_ground",
          )
          .map((d) => d.dataset_id),
      );
    } else if (kind === "heldout") {
      setSelectedIds(
        datasets
          .filter((d) => d.eligible_for_evaluation && d.available_on_disk && d.split === "held_out")
          .map((d) => d.dataset_id),
      );
    } else {
      setSelectedIds(eligibleIds);
    }
  };

  const handleRunEvaluation = () => {
    const validSelected = selectedIds.filter((id) => eligibleIds.includes(id));
    if (validSelected.length === 0) return;
    void evalJob.submitEvaluation({
      dataset_ids: validSelected,
      detector: "both",
      include_calibration_dev: true,
      run_robustness: runRobustness,
    });
  };

  const renderDetectorColumn = (m: EvaluationDetectorMetrics | undefined, label: string) => {
    if (!m) return null;
    return (
      <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-3 text-xs">
        <div className="mb-2 flex items-center justify-between border-b border-[#1c2430] pb-2">
          <span className="font-mono font-semibold text-[#e6edf3]">{label}</span>
          <span className="font-mono text-[10px] text-[#74a9d8]">{m.detector_version}</span>
        </div>
        <dl className="grid grid-cols-2 gap-x-3 gap-y-1.5 font-mono text-[11px]">
          <dt className="text-[#8b949e]">TP / FP / FN</dt>
          <dd className="text-right tabular-nums text-[#e6edf3]">
            {m.tp} / {m.fp} / {m.fn}
          </dd>

          <dt className="text-[#8b949e]">Precision (95% CI)</dt>
          <dd className="text-right tabular-nums text-[#e6edf3]">
            {fmtPct(m.precision)} {m.precision_ci_95 ? fmtCi(m.precision_ci_95) : ""}
          </dd>

          <dt className="text-[#8b949e]">Recall (95% CI)</dt>
          <dd className="text-right tabular-nums text-[#e6edf3]">
            {fmtPct(m.recall)} {m.recall_ci_95 ? fmtCi(m.recall_ci_95) : ""}
          </dd>

          <dt className="text-[#8b949e]">F1 Score</dt>
          <dd className="text-right tabular-nums font-semibold text-[#e6edf3]">
            {fmtMetricNum(m.f1, 3)}
          </dd>

          <dt className="text-[#8b949e]">Scenario Detection Rate</dt>
          <dd className="text-right tabular-nums text-[#e6edf3]">
            {fmtPct(m.scenario_detection_rate)}
          </dd>

          <dt className="text-[#8b949e]">Latency (med / max / p95)</dt>
          <dd className="text-right tabular-nums text-[#e6edf3]">
            {m.latency_stats_s.median !== null ? `${m.latency_stats_s.median.toFixed(2)}s` : "N/A"} /{" "}
            {m.latency_stats_s.max !== null ? `${m.latency_stats_s.max.toFixed(2)}s` : "N/A"} /{" "}
            {m.latency_stats_s.p95 !== null ? `${m.latency_stats_s.p95.toFixed(2)}s` : "N/A"}
          </dd>

          <dt className="text-[#8b949e]">Normal-Flight FP / flight</dt>
          <dd className="text-right tabular-nums text-[#e6edf3]">
            {fmtMetricNum(m.false_positive_metrics?.fp_per_normal_flight, 3)}
          </dd>

          <dt className="text-[#8b949e]">Normal-Flight FP / hour</dt>
          <dd className="text-right tabular-nums text-[#e6edf3]">
            {fmtMetricNum(m.false_positive_metrics?.fp_per_normal_flight_hour, 3)}
          </dd>

          <dt className="text-[#8b949e]">Explainability Completeness</dt>
          <dd className="text-right tabular-nums text-[#e6edf3]">
            {m.diagnostic_metrics?.explainability_completeness_pct !== null &&
            m.diagnostic_metrics?.explainability_completeness_pct !== undefined
              ? `${m.diagnostic_metrics.explainability_completeness_pct.toFixed(1)}%`
              : "N/A"}
          </dd>
        </dl>
      </div>
    );
  };

  return (
    <div className="space-y-4">
      {/* Header & Honest Validation Scope */}
      <section className="rounded border border-[#242d3a] bg-[#0f141b] p-4">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge tone="warning">
                CLOSED-LOOP ARMED SITL FAULT FLIGHTS NOT YET AVAILABLE
              </StatusBadge>
              <StatusBadge tone={validationStatus?.m3_9_fully_validated ? "healthy" : "critical"}>
                M3.9 FULLY VALIDATED: {validationStatus?.m3_9_fully_validated ? "YES" : "NO"}
              </StatusBadge>
              {validationStatus?.m3_9_offline_heldout_validated && (
                <StatusBadge tone="info">M3.9.2 OFFLINE HELD-OUT AVAILABLE</StatusBadge>
              )}
            </div>
            <h2 className="flex items-center gap-2 text-sm font-semibold text-[#e6edf3]">
              <FlaskConical className="h-4 w-4 text-[#5b9bd5]" />
              Experiments Registry &amp; M3.4.1 vs M3.8 Detector Comparison
            </h2>
            <p className="text-xs text-[#8b949e]">
              Inspect baseline normal flights, Stage A offline injected faults, Stage B disarmed
              SITL captures, M3.9.2 held-out offline fault scenarios, and comparative M3.9 metrics.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => navigate("/evaluation")}
              className="inline-flex items-center gap-1.5 rounded border border-[#2d4f73] bg-[#132234] px-2.5 py-1.5 font-mono text-xs text-[#74a9d8] hover:bg-[#192d45]"
            >
              <BarChart3 className="h-3.5 w-3.5" />
              Open Evaluation Workstation
            </button>
            <button
              type="button"
              disabled={evaluationRegistryLoading}
              onClick={() => void loadEvaluationRegistry(true)}
              className="inline-flex items-center gap-1.5 rounded border border-[#242d3a] bg-[#0b0f14] px-2.5 py-1.5 font-mono text-xs text-[#c9d1d9] hover:border-[#344154]"
            >
              <RefreshCw
                className={`h-3.5 w-3.5 ${evaluationRegistryLoading ? "animate-spin" : ""}`}
              />
              Refresh Registry
            </button>
          </div>
        </div>

        {/* Strict Scientific Scope Caveat */}
        <div className="mt-3 rounded border border-[#5a4218] bg-[#211a0e] px-3 py-2 text-xs text-[#e3b341]">
          <strong>Scope Caveat:</strong> Controlled development &amp; offline fault-injection
          metrics (including any F1 = 1.0 score) do NOT represent proven real-world generalization.
          Stage A and M3.9.2 faults are offline CSV perturbations without EKF2 feedback; Stage B
          experiments are disarmed bench SITL captures.{" "}
          <span className="font-mono">CLOSED-LOOP ARMED SITL FAULT FLIGHTS NOT YET AVAILABLE.</span>
        </div>

        {evaluationRegistryError && (
          <div
            role="alert"
            className="mt-3 rounded border border-[#6e2c2a] bg-[#241314] p-2.5 font-mono text-xs text-[#ff7b72]"
          >
            {evaluationRegistryError}
          </div>
        )}
      </section>

      {/* Run Comparative Evaluation Bar */}
      <section className="rounded border border-[#242d3a] bg-[#0f141b] p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
              <BarChart3 className="h-3.5 w-3.5 text-[#5b9bd5]" />
              Run Comparative M3.4.1 vs M3.8 Evaluation (`detector=&quot;both&quot;`)
            </h3>
            <p className="mt-0.5 font-mono text-[11px] text-[#8b949e]">
              Selected {selectedIds.length} eligible scenario(s). Full 27-scenario evaluation may
              take over 60s via background job; use subsets for rapid interactive checks.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => applyPreset("stage_b")}
              className="rounded border border-[#242d3a] bg-[#0b0f14] px-2 py-1 font-mono text-[11px] text-[#c9d1d9] hover:border-[#344154]"
            >
              Preset: Stage B Disarmed
            </button>
            <button
              type="button"
              onClick={() => applyPreset("heldout")}
              className="rounded border border-[#242d3a] bg-[#0b0f14] px-2 py-1 font-mono text-[11px] text-[#c9d1d9] hover:border-[#344154]"
            >
              Preset: Held-Out Offline
            </button>
            <button
              type="button"
              onClick={() => applyPreset("all_eligible")}
              className="rounded border border-[#242d3a] bg-[#0b0f14] px-2 py-1 font-mono text-[11px] text-[#c9d1d9] hover:border-[#344154]"
            >
              Select All Eligible ({eligibleIds.length})
            </button>
            <label className="flex items-center gap-1.5 font-mono text-[11px] text-[#c9d1d9]">
              <input
                type="checkbox"
                checked={runRobustness}
                onChange={(e) => setRunRobustness(e.target.checked)}
                className="accent-[#5b9bd5]"
              />
              Robustness checks
            </label>
            <button
              type="button"
              disabled={selectedIds.length === 0 || evalJob.state.isSubmitting || evalJob.state.isPolling}
              onClick={handleRunEvaluation}
              className="inline-flex items-center gap-1.5 rounded border border-[#2f5b88] bg-[#162b40] px-3 py-1.5 font-mono text-xs font-medium text-[#e6edf3] hover:bg-[#1c3854] disabled:cursor-not-allowed disabled:opacity-45"
            >
              <Play className="h-3.5 w-3.5" />
              Run Comparison Job
            </button>
          </div>
        </div>

        <div className="mt-3">
          <JobStatusBanner
            jobState={evalJob.state}
            onCancel={() => void evalJob.requestCancel()}
            title="M3.9 Evaluation Job"
          />
        </div>
      </section>

      {/* M3.4.1 vs M3.8 Comparison Results */}
      {report && (
        <section
          aria-label="M3.4.1 vs M3.8 detector comparison"
          className="rounded border border-[#242d3a] bg-[#0f141b] p-4 space-y-4"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
                M3.4.1 vs M3.8 Head-to-Head Detector Comparison
              </h3>
              <p className="mt-0.5 font-mono text-[11px] text-[#8b949e]">
                Datasets evaluated: {report.comparison.datasets_evaluated ?? "N/A"} · Fault
                scenarios: {report.comparison.fault_scenarios_evaluated ?? "N/A"} · Normal flights:{" "}
                {report.m3_8_metrics.normal_flights_evaluated}
              </p>
            </div>
            <StatusBadge tone="neutral">
              IDENTICAL POPULATION: {report.comparison.evaluation_population_identical ? "YES" : "NO"}
            </StatusBadge>
          </div>

          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            {renderDetectorColumn(report.m3_4_1_metrics, "M3.4.1 Rule-Based Navigation Detector")}
            {renderDetectorColumn(report.m3_8_metrics, "M3.8 Unified Multi-Sensor Detector")}
          </div>

          <div className="grid grid-cols-1 gap-3 text-xs md:grid-cols-2">
            <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-3">
              <div className="font-mono text-[10px] uppercase text-[#56d364]">
                Where M3.8 Adds Value
              </div>
              <p className="mt-1 text-[#c9d1d9]">
                {report.comparison.where_m38_adds_value ?? "N/A"}
              </p>
              {report.comparison.m3_4_1_missed_scenarios &&
                report.comparison.m3_4_1_missed_scenarios.length > 0 && (
                  <div className="mt-1.5 font-mono text-[11px] text-[#e3b341]">
                    Missed by M3.4.1 ({report.comparison.m3_4_1_missed_scenarios.length}):{" "}
                    {report.comparison.m3_4_1_missed_scenarios.join(", ")}
                  </div>
                )}
            </div>
            <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-3">
              <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                Statistical &amp; Scope Limitations
              </div>
              <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[11px] text-[#8b949e]">
                {report.statistical_limitations.map((lim, i) => (
                  <li key={i}>{lim}</li>
                ))}
              </ul>
            </div>
          </div>
        </section>
      )}

      {/* Registry Scenarios Table with A/B/C/D Distinction */}
      <section
        aria-label="Experiment scenarios registry"
        className="rounded border border-[#242d3a] bg-[#0f141b] p-4"
      >
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
              Experiment &amp; Validation Scenarios ({filteredDatasets.length} / {datasets.length})
            </h3>
            <p className="mt-0.5 text-xs text-[#8b949e]">
              Explicitly separates normal flights, offline CSV fault perturbations, disarmed SITL
              captures, held-out offline validation, and excluded files.
            </p>
          </div>

          <div className="flex flex-wrap gap-1">
            {(
              [
                { id: "all", label: "All" },
                { id: "normal", label: "A. Normal Flights" },
                { id: "offline_injected", label: "B. Offline Injected" },
                { id: "disarmed_sitl", label: "C. Disarmed SITL" },
                { id: "heldout_offline", label: "D. Held-Out Offline" },
                { id: "excluded", label: "Excluded / Archival" },
              ] as const
            ).map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => setBucketFilter(tab.id)}
                className={`rounded border px-2 py-1 font-mono text-[10px] ${
                  bucketFilter === tab.id
                    ? "border-[#5b9bd5] bg-[#16283d] text-[#e6edf3]"
                    : "border-[#242d3a] bg-[#0b0f14] text-[#8b949e]"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
        </div>

        {evaluationRegistryLoading && datasets.length === 0 ? (
          <div className="rounded border border-[#242d3a] bg-[#0b0f14] p-6 text-center font-mono text-xs text-[#74a9d8]">
            Loading M3.9 experiment registry &amp; verifying protected SHA-256 manifests...
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-[#242d3a] font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
                  <th className="py-2 pr-2">Run</th>
                  <th className="py-2 pr-3">Dataset / Scenario</th>
                  <th className="py-2 pr-3">Evidence Category</th>
                  <th className="py-2 pr-3">Split &amp; Flight Status</th>
                  <th className="py-2 pr-3">GT / SHA-256</th>
                  <th className="py-2 pr-3">Detector Response</th>
                  <th className="py-2">Inspect</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1c2430]">
                {filteredDatasets.map((item) => {
                  const bucket = classifyExperimentBucket(item);
                  const badge = bucketEvidenceTag(bucket);
                  const evalRes = perDatasetById[item.dataset_id];
                  const isChecked = selectedIds.includes(item.dataset_id);
                  const canSelect = item.eligible_for_evaluation && item.available_on_disk;

                  return (
                    <tr key={item.dataset_id} className="align-top hover:bg-[#131922]">
                      <td className="py-2 pr-2">
                        <button
                          type="button"
                          disabled={!canSelect}
                          aria-label={`Select ${item.dataset_id} for evaluation`}
                          onClick={() => toggleSelect(item.dataset_id)}
                          className={`rounded border p-1 ${
                            isChecked
                              ? "border-[#5b9bd5] bg-[#16283d] text-[#5b9bd5]"
                              : "border-[#242d3a] bg-[#0b0f14] text-[#6e7681]"
                          } disabled:cursor-not-allowed disabled:opacity-30`}
                        >
                          <CheckSquare className="h-3.5 w-3.5" />
                        </button>
                      </td>
                      <td className="py-2 pr-3">
                        <div className="font-mono font-semibold text-[#e6edf3]">
                          {item.dataset_id}
                        </div>
                        <div className="font-mono text-[10px] text-[#8b949e]">
                          {item.scenario_id} · {item.dataset_filename}
                        </div>
                        {item.exclusion_reason && (
                          <div className="mt-1 max-w-md text-[11px] text-[#e3b341]">
                            Excluded: {item.exclusion_reason}
                          </div>
                        )}
                      </td>
                      <td className="py-2 pr-3">
                        <StatusBadge tone={badge.tone}>{badge.label}</StatusBadge>
                        <div className="mt-1 max-w-xs text-[11px] text-[#6e7681]">
                          {badge.caveat}
                        </div>
                      </td>
                      <td className="py-2 pr-3 font-mono text-[11px]">
                        <div className="text-[#c9d1d9]">split: {item.split}</div>
                        <div className="text-[#8b949e]">flight: {item.flight_status}</div>
                      </td>
                      <td className="py-2 pr-3 font-mono text-[11px]">
                        <div className="text-[#c9d1d9]">
                          GT events: {item.ground_truth_event_count}
                        </div>
                        <div className="text-[#8b949e]">
                          SHA:{" "}
                          {item.sha256_verified === true
                            ? "VERIFIED"
                            : item.sha256_verified === false
                              ? "MISMATCH"
                              : "UNTRACKED"}
                        </div>
                      </td>
                      <td className="py-2 pr-3 font-mono text-[11px]">
                        {evalRes ? (
                          <div>
                            <StatusBadge
                              tone={
                                evalRes.m3_8_status === "nominal"
                                  ? "healthy"
                                  : evalRes.m3_8_highest_severity === "HIGH" ||
                                      evalRes.m3_8_highest_severity === "CRITICAL"
                                    ? "critical"
                                    : "warning"
                              }
                            >
                              M3.8: {evalRes.m3_8_highest_severity}
                            </StatusBadge>
                            <div className="mt-1 text-[10px] text-[#8b949e]">
                              M3.8 matches: {evalRes.m3_8_matches.length} · M3.4.1:{" "}
                              {evalRes.m3_4_1_matches.length}
                            </div>
                          </div>
                        ) : (
                          <span className="text-[#6e7681]">Run comparison</span>
                        )}
                      </td>
                      <td className="py-2">
                        {item.available_on_disk && (
                          <div className="flex flex-wrap gap-1">
                            <button
                              type="button"
                              onClick={() => {
                                selectDataset(item.dataset_id);
                                navigate("/anomalies");
                              }}
                              className="inline-flex items-center gap-1 rounded border border-[#242d3a] bg-[#0b0f14] px-2 py-0.5 font-mono text-[10px] text-[#74a9d8] hover:border-[#5b9bd5]"
                            >
                              <ShieldAlert className="h-3 w-3" />
                              Anomalies
                            </button>
                            <button
                              type="button"
                              onClick={() => {
                                selectDataset(item.dataset_id);
                                navigate("/reports");
                              }}
                              className="inline-flex items-center gap-1 rounded border border-[#242d3a] bg-[#0b0f14] px-2 py-0.5 font-mono text-[10px] text-[#56d364] hover:border-[#5b9bd5]"
                            >
                              Report
                            </button>
                            <button
                              type="button"
                              onClick={() => {
                                selectDataset(item.dataset_id);
                                navigate(`/analysis?dataset=${encodeURIComponent(item.dataset_id)}`);
                              }}
                              className="inline-flex items-center gap-1 rounded border border-[#242d3a] bg-[#0b0f14] px-2 py-0.5 font-mono text-[10px] text-[#c9d1d9] hover:border-[#5b9bd5]"
                            >
                              3D Replay
                            </button>
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
