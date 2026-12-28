import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  CheckSquare,
  ChevronDown,
  ChevronRight,
  Download,
  Info,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  SlidersHorizontal,
  XCircle,
} from "lucide-react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import {
  EvaluationConfigPayload,
  EvaluationDatasetItem,
  EvaluationDetectorMetrics,
  EvaluationReportPayload,
  EvaluationRunRequest,
} from "../api/evaluation";
import { JobResultResponse } from "../api/jobs";
import { JobStatusBanner } from "../components/diagnostics/JobStatusBanner";
import { StatusBadge, StatusTone } from "../components/StatusBadge";
import { useNavguard } from "../context/NavguardContext";
import { useAnalysisJob } from "../hooks/useAnalysisJob";

type RoleGroupFilter =
  | "all"
  | "normal_flights"
  | "offline_injected_dev"
  | "heldout_offline"
  | "disarmed_sitl"
  | "excluded";

const TOOLTIP_STYLE = {
  backgroundColor: "#0b0f14",
  borderColor: "#242d3a",
  borderRadius: "4px",
  fontSize: "11px",
  fontFamily: "monospace",
  color: "#e6edf3",
};

const ROBUSTNESS_EXPLANATIONS: Record<string, { title: string; validates: string }> = {
  missing_streams: {
    title: "Missing Message Streams Handling",
    validates:
      "Verifies that absent ATTITUDE & HIGHRES_IMU streams trigger insufficient_evidence (LIMITED strength) rather than claiming a physical sensor fault.",
  },
  stale_telemetry_gap: {
    title: "Stale Telemetry Update Detection",
    validates:
      "Verifies that barometer update gaps (>2.0 s) emit a telemetry quality gap advisory (MS_QUAL_BARO_STALE_GAP) instead of a false physical barometer fault.",
  },
  invalid_wgs84_fields: {
    title: "Invalid Coordinate Sanitization",
    validates:
      "Verifies corrupted/non-finite WGS-84 GPS coordinates are rejected and flagged as NAV_DATA_INVALID_COORDINATES without crashing or falsely triggering divergence.",
  },
  altered_message_rate_nominal: {
    title: "Multi-Rate Nominal Tolerance",
    validates:
      "Verifies nominal flight telemetry at altered barometer cadence produces zero false alarms under sub-rate alignment.",
  },
  session_boundary_isolation: {
    title: "Session Boundary & Reconnect Isolation",
    validates:
      "Verifies discontinuities (>5 s gap) split alignment into separate session IDs cleanly and isolate per-session anomaly attribution.",
  },
  degraded_timestamp_ordering: {
    title: "Non-Monotonic Clock Regression Guard",
    validates:
      "Verifies timestamp inversions emit timestamp discontinuity / stream-gap quality warnings without fabricating physical fault claims.",
  },
};

function classifyRoleGroup(item: EvaluationDatasetItem): Exclude<RoleGroupFilter, "all"> {
  if (!item.eligible_for_evaluation || !item.available_on_disk) return "excluded";
  if (item.label_kind === "normal_flight") return "normal_flights";
  if (item.flight_status === "disarmed_ground") return "disarmed_sitl";
  if (
    item.dataset_role === "heldout_known_replication" ||
    item.dataset_role === "heldout_unseen_fault" ||
    item.split === "held_out"
  ) {
    return "heldout_offline";
  }
  return "offline_injected_dev";
}

function roleGroupBadge(group: Exclude<RoleGroupFilter, "all">): {
  label: string;
  tone: StatusTone;
  detail: string;
} {
  switch (group) {
    case "normal_flights":
      return {
        label: "NORMAL FLIGHT",
        tone: "healthy",
        detail: "Airborne baseline flight telemetry.",
      };
    case "offline_injected_dev":
      return {
        label: "OFFLINE INJECTED DEV",
        tone: "info",
        detail: "Controlled software perturbation on development flight.",
      };
    case "heldout_offline":
      return {
        label: "HELD-OUT OFFLINE",
        tone: "info",
        detail: "Held-out offline fault scenario on Run02/Run03 (open-loop).",
      };
    case "disarmed_sitl":
      return {
        label: "DISARMED SITL",
        tone: "warning",
        detail: "Disarmed bench PX4 SITL capture (not armed flight).",
      };
    case "excluded":
      return {
        label: "EXCLUDED",
        tone: "neutral",
        detail: "Excluded from M3.9 scoring by manifest/applicability gate.",
      };
  }
}

function fmtNum(val: number | null | undefined, digits = 3, unit = ""): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "N/A";
  return `${val.toFixed(digits)}${unit ? ` ${unit}` : ""}`;
}

function fmtPct(val: number | null | undefined, digits = 1): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "N/A";
  return `${(val * 100).toFixed(digits)}%`;
}

function fmtCi(ci: [number, number] | null | undefined): { text: string; available: boolean } {
  if (!ci || ci.length !== 2 || !Number.isFinite(ci[0]) || !Number.isFinite(ci[1])) {
    return { text: "UNAVAILABLE", available: false };
  }
  return {
    text: `[${(ci[0] * 100).toFixed(1)}%, ${(ci[1] * 100).toFixed(1)}%]`,
    available: true,
  };
}

function fmtLatency(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "N/A";
  return `${val.toFixed(3)} s`;
}

function summarizeMatches(matches: Array<Record<string, unknown>>) {
  let tp = 0;
  let fp = 0;
  let fn = 0;
  for (const m of matches) {
    if (m.outcome === "TP") tp += 1;
    else if (m.outcome === "FP") fp += 1;
    else if (m.outcome === "FN") fn += 1;
  }
  return { tp, fp, fn };
}

export function EvaluationPage() {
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

  const [roleFilter, setRoleFilter] = useState<RoleGroupFilter>("all");
  const [eligibleOnlyFilter, setEligibleOnlyFilter] = useState<boolean>(false);
  const [includeCalibrationDev, setIncludeCalibrationDev] = useState<boolean>(true);
  const [runRobustness, setRunRobustness] = useState<boolean>(true);
  const [showAdvancedOverrides, setShowAdvancedOverrides] = useState<boolean>(false);

  // Backend EvaluationConfigModel overrides
  const [onsetToleranceS, setOnsetToleranceS] = useState<string>("5.0");
  const [endToleranceS, setEndToleranceS] = useState<string>("5.0");
  const [minOverlapS, setMinOverlapS] = useState<string>("0.1");
  const [confidenceLevel, setConfidenceLevel] = useState<string>("0.95");
  const [minP95Samples, setMinP95Samples] = useState<string>("20");
  const [requireCategoryMatch, setRequireCategoryMatch] = useState<boolean>(true);
  const [requireSourceSessionMatch, setRequireSourceSessionMatch] = useState<boolean>(true);
  const [verifySha256, setVerifySha256] = useState<boolean>(true);

  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [selectionInitialized, setSelectionInitialized] = useState<boolean>(false);
  const [configValidationError, setConfigValidationError] = useState<string | null>(null);
  const [lastSubmittedPayload, setLastSubmittedPayload] = useState<EvaluationRunRequest | null>(
    null,
  );
  const [scenarioOutcomeFilter, setScenarioOutcomeFilter] = useState<string>("all");

  useEffect(() => {
    void loadEvaluationRegistry(false);
  }, [loadEvaluationRegistry]);

  const datasets = useMemo(
    () => evaluationRegistry?.datasets ?? [],
    [evaluationRegistry],
  );

  const selectableIds = useMemo(() => {
    return new Set(
      datasets
        .filter((d) => {
          if (!d.eligible_for_evaluation || !d.available_on_disk) return false;
          if (!includeCalibrationDev && d.split !== "held_out") return false;
          return true;
        })
        .map((d) => d.dataset_id),
    );
  }, [datasets, includeCalibrationDev]);

  // Seed default quick subset once registry arrives
  useEffect(() => {
    if (!selectionInitialized && datasets.length > 0) {
      const quickDefaults = datasets
        .filter(
          (d) =>
            d.eligible_for_evaluation &&
            d.available_on_disk &&
            (d.dataset_id === "run02_heldout_flight" ||
              d.dataset_id === "stage_b_gps_loss" ||
              d.dataset_id === "stage_b_gps_wrong" ||
              d.dataset_id === "stage_b_imu_accel_garbage"),
        )
        .map((d) => d.dataset_id);
      if (quickDefaults.length > 0) {
        setSelectedIds(quickDefaults);
      } else {
        setSelectedIds(Array.from(selectableIds));
      }
      setSelectionInitialized(true);
    }
  }, [datasets, selectableIds, selectionInitialized]);

  // Automatically drop non-held_out selections if includeCalibrationDev is turned off
  useEffect(() => {
    setSelectedIds((prev) => {
      const filtered = prev.filter((id) => selectableIds.has(id));
      return filtered.length === prev.length ? prev : filtered;
    });
  }, [selectableIds]);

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
  const cachedEvalEntry = latestResultsByType.evaluation ?? null;
  const report = (cachedEvalEntry?.result ?? null) as unknown as EvaluationReportPayload | null;

  const visibleDatasets = useMemo(() => {
    return datasets.filter((d) => {
      if (eligibleOnlyFilter && (!d.eligible_for_evaluation || !d.available_on_disk)) {
        return false;
      }
      if (roleFilter === "all") return true;
      return classifyRoleGroup(d) === roleFilter;
    });
  }, [datasets, eligibleOnlyFilter, roleFilter]);

  const roleCounts = useMemo(() => {
    const counts: Record<RoleGroupFilter, number> = {
      all: datasets.length,
      normal_flights: 0,
      offline_injected_dev: 0,
      heldout_offline: 0,
      disarmed_sitl: 0,
      excluded: 0,
    };
    for (const d of datasets) {
      counts[classifyRoleGroup(d)] += 1;
    }
    return counts;
  }, [datasets]);

  const toggleDatasetSelection = (item: EvaluationDatasetItem) => {
    if (!selectableIds.has(item.dataset_id)) return;
    setConfigValidationError(null);
    setSelectedIds((prev) =>
      prev.includes(item.dataset_id)
        ? prev.filter((id) => id !== item.dataset_id)
        : [...prev, item.dataset_id],
    );
  };

  const applySelectionPreset = (
    preset: "all_eligible" | "heldout_only" | "stage_b" | "clear",
  ) => {
    setConfigValidationError(null);
    if (preset === "clear") {
      setSelectedIds([]);
      return;
    }
    if (preset === "all_eligible") {
      setSelectedIds(Array.from(selectableIds));
      return;
    }
    if (preset === "heldout_only") {
      setSelectedIds(
        datasets
          .filter(
            (d) => d.eligible_for_evaluation && d.available_on_disk && d.split === "held_out",
          )
          .map((d) => d.dataset_id),
      );
      return;
    }
    setIncludeCalibrationDev(true);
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
  };

  const buildValidatedConfig = (): EvaluationConfigPayload | null => {
    const onsetS = Number(onsetToleranceS);
    const endS = Number(endToleranceS);
    const overlapS = Number(minOverlapS);
    const conf = Number(confidenceLevel);
    const p95Min = Number(minP95Samples);

    if (!Number.isFinite(onsetS) || onsetS < 0) {
      setConfigValidationError("Onset tolerance must be a finite number >= 0 seconds.");
      return null;
    }
    if (!Number.isFinite(endS) || endS < 0) {
      setConfigValidationError("End tolerance must be a finite number >= 0 seconds.");
      return null;
    }
    if (!Number.isFinite(overlapS) || overlapS < 0) {
      setConfigValidationError("Minimum overlap must be a finite number >= 0 seconds.");
      return null;
    }
    if (!Number.isFinite(conf) || conf <= 0 || conf >= 1) {
      setConfigValidationError("Wilson confidence level must be strictly between 0 and 1.");
      return null;
    }
    if (!Number.isInteger(p95Min) || p95Min < 1) {
      setConfigValidationError("Minimum P95 latency sample count must be an integer >= 1.");
      return null;
    }
    return {
      onset_tolerance_ns: Math.round(onsetS * 1e9),
      end_tolerance_ns: Math.round(endS * 1e9),
      min_overlap_ns: Math.round(overlapS * 1e9),
      require_category_match: requireCategoryMatch,
      require_source_session_match: requireSourceSessionMatch,
      verify_dataset_sha256: verifySha256,
      confidence_level: conf,
      min_p95_samples: p95Min,
    };
  };

  const handleStartEvaluation = () => {
    setConfigValidationError(null);
    const validSelected = selectedIds.filter((id) => selectableIds.has(id));
    if (validSelected.length === 0) {
      setConfigValidationError(
        "Select at least one eligible dataset matching the active split filter.",
      );
      return;
    }

    const payload: EvaluationRunRequest = {
      dataset_ids: validSelected,
      detector: "both",
      include_calibration_dev: includeCalibrationDev,
      run_robustness: runRobustness,
    };

    if (showAdvancedOverrides) {
      const cfg = buildValidatedConfig();
      if (!cfg) return;
      payload.eval_config = cfg;
    }

    setLastSubmittedPayload(payload);
    void evalJob.submitEvaluation(payload);
  };

  const handleRetryEvaluation = () => {
    if (!lastSubmittedPayload || evalJob.state.isSubmitting || evalJob.state.isPolling) return;
    void evalJob.submitEvaluation(lastSubmittedPayload);
  };

  const handleDownloadReportJson = () => {
    if (!report) return;
    const bundle = {
      exported_at_utc: new Date().toISOString(),
      job_id: cachedEvalEntry?.jobId ?? null,
      completed_at_utc: cachedEvalEntry?.completedAtUtc ?? null,
      evaluation_report: report,
    };
    const blob = new Blob([JSON.stringify(bundle, null, 2)], {
      type: "application/json",
    });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `navguard_m3_9_evaluation_${cachedEvalEntry?.jobId ?? "report"}.json`;
    anchor.click();
    URL.revokeObjectURL(url);
  };

  const validationStatus =
    report?.independent_validation_status ??
    (evaluationRegistry?.independent_validation_status as
      | EvaluationReportPayload["independent_validation_status"]
      | undefined);

  const comparisonScoreChartData = useMemo(() => {
    if (!report) return [];
    const m341 = report.m3_4_1_metrics;
    const m38 = report.m3_8_metrics;
    const toPctNum = (v: number | null | undefined) =>
      v !== null && v !== undefined && Number.isFinite(v) ? Number((v * 100).toFixed(1)) : null;

    return [
      {
        metric: "Precision (%)",
        "M3.4.1": toPctNum(m341.precision),
        "M3.8": toPctNum(m38.precision),
      },
      {
        metric: "Recall (%)",
        "M3.4.1": toPctNum(m341.recall),
        "M3.8": toPctNum(m38.recall),
      },
      {
        metric: "F1 (%)",
        "M3.4.1": toPctNum(m341.f1),
        "M3.8": toPctNum(m38.f1),
      },
      {
        metric: "Scenario Rate (%)",
        "M3.4.1": toPctNum(m341.scenario_detection_rate),
        "M3.8": toPctNum(m38.scenario_detection_rate),
      },
    ];
  }, [report]);

  const comparisonCountChartData = useMemo(() => {
    if (!report) return [];
    return [
      { metric: "True Positives", "M3.4.1": report.m3_4_1_metrics.tp, "M3.8": report.m3_8_metrics.tp },
      { metric: "False Positives", "M3.4.1": report.m3_4_1_metrics.fp, "M3.8": report.m3_8_metrics.fp },
      { metric: "False Negatives", "M3.4.1": report.m3_4_1_metrics.fn, "M3.8": report.m3_8_metrics.fn },
    ];
  }, [report]);

  const filteredScenarioRows = useMemo(() => {
    if (!report) return [];
    const rows = report.per_dataset_results ?? [];
    if (scenarioOutcomeFilter === "all") return rows;
    if (scenarioOutcomeFilter === "normal") return rows.filter((r) => r.label_kind === "normal_flight");
    if (scenarioOutcomeFilter === "missed_m341") {
      return rows.filter((r) => summarizeMatches(r.m3_4_1_matches).fn > 0);
    }
    if (scenarioOutcomeFilter === "missed_m38") {
      return rows.filter((r) => summarizeMatches(r.m3_8_matches).fn > 0);
    }
    return rows.filter((r) => r.split === scenarioOutcomeFilter);
  }, [report, scenarioOutcomeFilter]);

  const jobBusy = evalJob.state.isSubmitting || evalJob.state.isPolling;
  const supportedDetectors = evaluationRegistry?.supported_detectors ?? ["both"];

  const renderDetectorStatsCard = (m: EvaluationDetectorMetrics, accentColor: string) => {
    const precCi = fmtCi(m.precision_ci_95);
    const recCi = fmtCi(m.recall_ci_95);
    return (
      <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-3.5 text-xs">
        <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2 border-b border-[#1c2430] pb-2">
          <div>
            <span className="font-mono text-sm font-semibold" style={{ color: accentColor }}>
              {m.detector_name}
            </span>
            <span className="ml-2 font-mono text-[11px] text-[#8b949e]">
              {m.detector_version}
            </span>
          </div>
          <span className="font-mono text-[10px] text-[#8b949e]">
            {m.datasets_evaluated} dataset(s) · {m.total_gt_events} GT event(s)
          </span>
        </div>

        {/* Performance metrics */}
        <div className="grid grid-cols-3 gap-2 font-mono text-[11px]">
          <div className="rounded border border-[#1c2430] bg-[#0f141b] p-2">
            <div className="text-[10px] uppercase text-[#8b949e]">TP / FP / FN</div>
            <div className="mt-0.5 text-sm font-semibold text-[#e6edf3]">
              <span className="text-[#56d364]">{m.tp}</span> /{" "}
              <span className={m.fp > 0 ? "text-[#ff7b72]" : "text-[#e6edf3]"}>{m.fp}</span> /{" "}
              <span className={m.fn > 0 ? "text-[#e3b341]" : "text-[#e6edf3]"}>{m.fn}</span>
            </div>
            <div className="text-[10px] text-[#6e7681]">
              Dup suppressed: {m.duplicate_suppressed_count}
            </div>
          </div>

          <div className="rounded border border-[#1c2430] bg-[#0f141b] p-2">
            <div className="text-[10px] uppercase text-[#8b949e]">F1 / Scenario Rate</div>
            <div className="mt-0.5 text-sm font-semibold text-[#e6edf3]">
              {fmtNum(m.f1, 3)}
            </div>
            <div className="text-[10px] text-[#8b949e]">
              Scenario: {fmtPct(m.scenario_detection_rate)}
            </div>
          </div>

          <div className="rounded border border-[#1c2430] bg-[#0f141b] p-2">
            <div className="text-[10px] uppercase text-[#8b949e]">Normal-Flight FP</div>
            <div className="mt-0.5 text-sm font-semibold text-[#e6edf3]">
              {m.false_positive_metrics?.fp_per_normal_flight !== null &&
              m.false_positive_metrics?.fp_per_normal_flight !== undefined
                ? `${m.false_positive_metrics.fp_per_normal_flight.toFixed(3)} /flt`
                : "N/A"}
            </div>
            <div className="text-[10px] text-[#6e7681]">
              {m.normal_flights_evaluated > 0
                ? `${m.false_positive_metrics?.normal_flight_fp_count ?? 0} FP / ${fmtNum(m.false_positive_metrics?.total_normal_flight_hours, 2)}h`
                : "0 normal flights in run"}
            </div>
          </div>
        </div>

        {/* Precision / Recall & Wilson 95% CI */}
        <div className="mt-2.5 grid grid-cols-1 gap-2 rounded border border-[#1c2430] bg-[#0f141b] p-2.5 font-mono text-[11px] sm:grid-cols-2">
          <div>
            <div className="text-[10px] uppercase text-[#8b949e]">Precision &amp; Wilson 95% CI</div>
            <div className="mt-0.5 text-[#e6edf3]">
              <span className="font-semibold">{fmtPct(m.precision)}</span>{" "}
              <span className={precCi.available ? "text-[#74a9d8]" : "text-[#8b949e]"}>
                {precCi.text}
              </span>
            </div>
          </div>
          <div>
            <div className="text-[10px] uppercase text-[#8b949e]">Recall &amp; Wilson 95% CI</div>
            <div className="mt-0.5 text-[#e6edf3]">
              <span className="font-semibold">{fmtPct(m.recall)}</span>{" "}
              <span className={recCi.available ? "text-[#74a9d8]" : "text-[#8b949e]"}>
                {recCi.text}
              </span>
            </div>
          </div>
        </div>

        {/* Detection latency distribution */}
        <div className="mt-2.5 rounded border border-[#1c2430] bg-[#0f141b] p-2.5 font-mono text-[11px]">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-[10px] uppercase text-[#8b949e]">
              Detection Latency (seconds, matched TPs: {m.latency_stats_s.count ?? 0})
            </span>
            {typeof m.latency_stats_s.negative_latency_count === "number" &&
              m.latency_stats_s.negative_latency_count > 0 && (
                <span
                  className="text-[10px] text-[#74a9d8]"
                  title="Negative latency occurs when a causal window triggers within pre-onset tolerance."
                >
                  {m.latency_stats_s.negative_latency_count} pre-onset match(es)
                </span>
              )}
          </div>

          <div className="mt-1.5 grid grid-cols-2 gap-1.5 text-center sm:grid-cols-5">
            <div className="rounded bg-[#0b0f14] px-1 py-1.5">
              <div className="text-[9px] text-[#8b949e]">MIN</div>
              <div className="whitespace-nowrap text-[10px] sm:text-[11px] text-[#e6edf3]">
                {fmtLatency(m.latency_stats_s.min)}
              </div>
            </div>
            <div className="rounded bg-[#0b0f14] px-1 py-1.5">
              <div className="text-[9px] text-[#8b949e]">MEDIAN</div>
              <div className="whitespace-nowrap text-[10px] sm:text-[11px] text-[#e6edf3]">
                {fmtLatency(m.latency_stats_s.median)}
              </div>
            </div>
            <div className="rounded bg-[#0b0f14] px-1 py-1.5">
              <div className="text-[9px] text-[#8b949e]">MEAN</div>
              <div className="whitespace-nowrap text-[10px] sm:text-[11px] text-[#e6edf3]">
                {fmtLatency(m.latency_stats_s.mean)}
              </div>
            </div>
            <div className="rounded bg-[#0b0f14] px-1 py-1.5">
              <div className="text-[9px] text-[#8b949e]">MAX</div>
              <div className="whitespace-nowrap text-[10px] sm:text-[11px] text-[#e6edf3]">
                {fmtLatency(m.latency_stats_s.max)}
              </div>
            </div>
            <div
              className="col-span-2 rounded bg-[#0b0f14] px-1 py-1.5 sm:col-span-1"
              title={
                m.latency_stats_s.p95_note ??
                "P95 is computed only when matched latency sample count meets min_p95_samples."
              }
            >
              <div className="text-[9px] text-[#8b949e]">P95</div>
              <div
                className={`whitespace-nowrap text-[10px] sm:text-[11px] ${
                  m.latency_stats_s.p95 !== null ? "text-[#e6edf3]" : "text-[#8b949e]"
                }`}
              >
                {m.latency_stats_s.p95 !== null ? fmtLatency(m.latency_stats_s.p95) : "N/A"}
              </div>
            </div>
          </div>

          {m.latency_stats_s.p95 === null && m.latency_stats_s.p95_note && (
            <div className="mt-1.5 text-[10px] text-[#8b949e]">
              {m.latency_stats_s.p95_note}
            </div>
          )}
        </div>

        {/* Explainability completeness */}
        <div className="mt-2 flex flex-wrap items-center justify-between gap-2 font-mono text-[10px] text-[#8b949e]">
          <span>
            Explainability Completeness:{" "}
            <span className="text-[#e6edf3]">
              {m.diagnostic_metrics?.explainability_completeness_pct !== null &&
              m.diagnostic_metrics?.explainability_completeness_pct !== undefined
                ? `${m.diagnostic_metrics.explainability_completeness_pct.toFixed(1)}%`
                : "N/A"}
            </span>
          </span>
          <span>
            Emitted Records: {m.diagnostic_metrics?.total_records_emitted ?? "N/A"}
          </span>
        </div>
      </div>
    );
  };

  return (
    <div className="space-y-4">
      {/* Page Header & Validation Scope */}
      <section className="rounded border border-[#242d3a] bg-[#0f141b] p-4">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge
                tone={validationStatus?.m3_9_offline_heldout_validated ? "info" : "warning"}
              >
                OFFLINE HELD-OUT VALIDATED:{" "}
                {validationStatus?.m3_9_offline_heldout_validated ? "YES" : "NO"}
              </StatusBadge>
              <StatusBadge tone={validationStatus?.m3_9_fully_validated ? "healthy" : "critical"}>
                CLOSED-LOOP FULLY VALIDATED:{" "}
                {validationStatus?.m3_9_fully_validated ? "YES" : "NO"}
              </StatusBadge>
              <StatusBadge tone="warning">
                CLOSED-LOOP ARMED FAULT FLIGHTS:{" "}
                {validationStatus?.held_out_closed_loop_fault_flights_available ?? 0}
              </StatusBadge>
            </div>

            <h2 className="flex items-center gap-2 text-sm font-semibold text-[#e6edf3]">
              <BarChart3 className="h-4 w-4 text-[#5b9bd5]" />
              M3.9 Comparative Detector Evaluation Workstation
            </h2>
            <p className="text-xs text-[#8b949e]">
              Configure and execute asynchronous M3.9 benchmark evaluations comparing deterministic
              M3.4.1 navigation rules against M3.8 multi-sensor correlation, including Wilson 95%
              confidence intervals, latency distributions, and degraded-telemetry robustness checks.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={evaluationRegistryLoading}
              onClick={() => void loadEvaluationRegistry(true)}
              className="inline-flex items-center gap-1.5 rounded border border-[#242d3a] bg-[#0b0f14] px-2.5 py-1.5 font-mono text-xs text-[#c9d1d9] hover:border-[#344154] disabled:opacity-50"
            >
              <RefreshCw
                className={`h-3.5 w-3.5 ${evaluationRegistryLoading ? "animate-spin" : ""}`}
              />
              Refresh Registry
            </button>
            {report && (
              <button
                type="button"
                onClick={handleDownloadReportJson}
                className="inline-flex items-center gap-1.5 rounded border border-[#2d4f73] bg-[#132234] px-2.5 py-1.5 font-mono text-xs text-[#74a9d8] hover:bg-[#192d45]"
              >
                <Download className="h-3.5 w-3.5" />
                Export Report JSON
              </button>
            )}
          </div>
        </div>

        {/* Scientific Caveats Strip */}
        <div
          aria-label="Scientific caveats"
          className="mt-3 rounded border border-[#5a4218] bg-[#211a0e] p-3 text-[11px] text-[#e3b341]"
        >
          <div className="mb-1 flex items-center gap-1.5 font-mono text-[10px] font-semibold uppercase tracking-wider">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
            Mandatory Scientific Scope &amp; Evaluation Caveats
          </div>
          <ul className="grid grid-cols-1 gap-x-4 gap-y-1 pl-4 list-disc md:grid-cols-2">
            <li>
              F1 = 1.0 applies strictly to the controlled development benchmark, not universal
              real-world generalization.
            </li>
            <li>
              Offline fault injection perturbs recorded CSVs and does not provide independent
              physical fault observations.
            </li>
            <li>
              Held-out offline fault experiments are open-loop and are NOT equivalent to closed-loop
              armed PX4 SITL fault flights.
            </li>
            <li>
              A zero false-positive count over limited flight hours does not establish a zero
              false-positive rate.
            </li>
            <li>NAVGUARD does not currently detect RF / IQ-level GPS spoofing.</li>
          </ul>
        </div>

        {evaluationRegistryError && (
          <div
            role="alert"
            className="mt-3 flex items-center justify-between gap-2 rounded border border-[#6e2c2a] bg-[#241314] p-2.5 font-mono text-xs text-[#ff7b72]"
          >
            <span>Registry error: {evaluationRegistryError}</span>
            <button
              type="button"
              onClick={() => void loadEvaluationRegistry(true)}
              className="rounded border border-[#6e2c2a] bg-[#1a0d0e] px-2 py-0.5 text-[11px]"
            >
              Retry
            </button>
          </div>
        )}
      </section>

      {/* A. Evaluation Configuration */}
      <section
        aria-label="Evaluation configuration"
        className="rounded border border-[#242d3a] bg-[#0f141b] p-4 space-y-3.5"
      >
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#1c2430] pb-2.5">
          <div>
            <h3 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
              A. Evaluation Configuration ({selectedIds.length} selected /{" "}
              {evaluationRegistry?.eligible_count ?? 0} eligible)
            </h3>
            <p className="mt-0.5 font-mono text-[11px] text-[#8b949e]">
              Registry: {evaluationRegistry?.total_count ?? 0} total scenarios (
              {evaluationRegistry?.excluded_count ?? 0} excluded). Backend enforces comparative{" "}
              <span className="text-[#c9d1d9]">detector=&quot;{supportedDetectors.join(", ")}&quot;</span>{" "}
              evaluation (M3.4.1 + M3.8 side by side).
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => applySelectionPreset("stage_b")}
              className="rounded border border-[#242d3a] bg-[#0b0f14] px-2 py-1 font-mono text-[11px] text-[#c9d1d9] hover:border-[#344154]"
            >
              Disarmed SITL ({roleCounts.disarmed_sitl})
            </button>
            <button
              type="button"
              onClick={() => applySelectionPreset("heldout_only")}
              className="rounded border border-[#242d3a] bg-[#0b0f14] px-2 py-1 font-mono text-[11px] text-[#c9d1d9] hover:border-[#344154]"
            >
              Held-Out Only ({roleCounts.heldout_offline})
            </button>
            <button
              type="button"
              onClick={() => applySelectionPreset("all_eligible")}
              className="rounded border border-[#242d3a] bg-[#0b0f14] px-2 py-1 font-mono text-[11px] text-[#c9d1d9] hover:border-[#344154]"
            >
              Select All Eligible ({selectableIds.size})
            </button>
            <button
              type="button"
              onClick={() => applySelectionPreset("clear")}
              className="rounded border border-[#242d3a] bg-[#0b0f14] px-2 py-1 font-mono text-[11px] text-[#8b949e] hover:text-[#e6edf3]"
            >
              Clear
            </button>
          </div>
        </div>

        {/* Configuration options bar */}
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-12">
          <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-3 text-xs lg:col-span-3">
            <div className="font-mono text-[10px] uppercase text-[#8b949e]">
              Detector Mode
            </div>
            <div className="mt-1 flex flex-wrap items-center justify-between gap-2 font-mono">
              <span className="text-[#e6edf3]">M3.4.1 vs M3.8 (&quot;both&quot;)</span>
              <StatusBadge tone="info">COMPARATIVE</StatusBadge>
            </div>
            <p className="mt-1 text-[11px] text-[#6e7681]">
              Evaluates both detectors on the exact same scenario subset for valid statistical
              comparison.
            </p>
          </div>

          <div className="space-y-2 rounded border border-[#1c2430] bg-[#0b0f14] p-3 text-xs lg:col-span-5">
            <label className="flex items-center gap-2 font-mono text-[11px] text-[#c9d1d9]">
              <input
                type="checkbox"
                checked={includeCalibrationDev}
                onChange={(e) => setIncludeCalibrationDev(e.target.checked)}
                className="accent-[#5b9bd5]"
              />
              Include calibration &amp; development datasets
            </label>
            <label className="flex items-center gap-2 font-mono text-[11px] text-[#c9d1d9]">
              <input
                type="checkbox"
                checked={runRobustness}
                onChange={(e) => setRunRobustness(e.target.checked)}
                className="accent-[#5b9bd5]"
              />
              Execute M3.9 robustness suite (6 checks)
            </label>
            <label className="flex items-center gap-2 font-mono text-[11px] text-[#c9d1d9]">
              <input
                type="checkbox"
                checked={eligibleOnlyFilter}
                onChange={(e) => setEligibleOnlyFilter(e.target.checked)}
                className="accent-[#5b9bd5]"
              />
              Show eligible datasets only
            </label>
          </div>

          <div className="flex flex-col justify-between gap-2.5 rounded border border-[#1c2430] bg-[#0b0f14] p-3 lg:col-span-4">
            <div className="flex items-center justify-between gap-2">
              <button
                type="button"
                onClick={() => setShowAdvancedOverrides((v) => !v)}
                className="inline-flex items-center gap-1.5 whitespace-nowrap font-mono text-[11px] text-[#74a9d8] hover:text-[#e6edf3]"
              >
                <SlidersHorizontal className="h-3.5 w-3.5 shrink-0" />
                {showAdvancedOverrides ? (
                  <ChevronDown className="h-3.5 w-3.5 shrink-0" />
                ) : (
                  <ChevronRight className="h-3.5 w-3.5 shrink-0" />
                )}
                Evaluation Matching Overrides
              </button>
              <span className="font-mono text-[10px] text-[#6e7681]">eval_config</span>
            </div>

            <div className="flex flex-wrap items-center justify-end gap-2">
              {(evalJob.state.error || evalJob.state.statusResponse?.status === "cancelled") &&
                lastSubmittedPayload && (
                  <button
                    type="button"
                    disabled={jobBusy}
                    onClick={handleRetryEvaluation}
                    className="inline-flex items-center gap-1 whitespace-nowrap rounded border border-[#5e4716] bg-[#272010] px-2.5 py-1.5 font-mono text-xs text-[#e3b341] hover:bg-[#352b16]"
                  >
                    <RotateCcw className="h-3.5 w-3.5 shrink-0" />
                    Retry Last Run
                  </button>
                )}

              <button
                type="button"
                disabled={jobBusy || selectedIds.length === 0}
                onClick={handleStartEvaluation}
                className="inline-flex items-center gap-1.5 whitespace-nowrap rounded border border-[#2f5b88] bg-[#162b40] px-3 py-1.5 font-mono text-xs font-medium text-[#e6edf3] hover:bg-[#1c3854] disabled:cursor-not-allowed disabled:opacity-45"
              >
                <Play className="h-3.5 w-3.5 shrink-0" />
                Run M3.9 Evaluation Job
              </button>
            </div>
          </div>
        </div>

        {/* Collapsible eval_config overrides matching backend EvaluationConfigModel */}
        {showAdvancedOverrides && (
          <div className="grid grid-cols-2 gap-2.5 rounded border border-[#1c2430] bg-[#0b0f14] p-3 font-mono text-[11px] sm:grid-cols-4">
            <label className="space-y-1">
              <span className="block text-[10px] text-[#8b949e]">Onset Tolerance (s)</span>
              <input
                type="number"
                step="0.5"
                min="0"
                value={onsetToleranceS}
                onChange={(e) => setOnsetToleranceS(e.target.value)}
                className="w-full rounded border border-[#242d3a] bg-[#0f141b] px-2 py-1 text-[#e6edf3]"
              />
            </label>
            <label className="space-y-1">
              <span className="block text-[10px] text-[#8b949e]">End Tolerance (s)</span>
              <input
                type="number"
                step="0.5"
                min="0"
                value={endToleranceS}
                onChange={(e) => setEndToleranceS(e.target.value)}
                className="w-full rounded border border-[#242d3a] bg-[#0f141b] px-2 py-1 text-[#e6edf3]"
              />
            </label>
            <label className="space-y-1">
              <span className="block text-[10px] text-[#8b949e]">Min Overlap (s)</span>
              <input
                type="number"
                step="0.1"
                min="0"
                value={minOverlapS}
                onChange={(e) => setMinOverlapS(e.target.value)}
                className="w-full rounded border border-[#242d3a] bg-[#0f141b] px-2 py-1 text-[#e6edf3]"
              />
            </label>
            <label className="space-y-1">
              <span className="block text-[10px] text-[#8b949e]">
                Wilson Confidence / Min P95 N
              </span>
              <div className="flex gap-1.5">
                <input
                  type="number"
                  step="0.01"
                  min="0.5"
                  max="0.99"
                  value={confidenceLevel}
                  onChange={(e) => setConfidenceLevel(e.target.value)}
                  className="w-1/2 rounded border border-[#242d3a] bg-[#0f141b] px-2 py-1 text-[#e6edf3]"
                />
                <input
                  type="number"
                  step="1"
                  min="1"
                  value={minP95Samples}
                  onChange={(e) => setMinP95Samples(e.target.value)}
                  className="w-1/2 rounded border border-[#242d3a] bg-[#0f141b] px-2 py-1 text-[#e6edf3]"
                />
              </div>
            </label>

            <label className="flex items-center gap-1.5 text-[#c9d1d9]">
              <input
                type="checkbox"
                checked={requireCategoryMatch}
                onChange={(e) => setRequireCategoryMatch(e.target.checked)}
                className="accent-[#5b9bd5]"
              />
              Require category match
            </label>
            <label className="flex items-center gap-1.5 text-[#c9d1d9]">
              <input
                type="checkbox"
                checked={requireSourceSessionMatch}
                onChange={(e) => setRequireSourceSessionMatch(e.target.checked)}
                className="accent-[#5b9bd5]"
              />
              Require session match
            </label>
            <label className="flex items-center gap-1.5 text-[#c9d1d9]">
              <input
                type="checkbox"
                checked={verifySha256}
                onChange={(e) => setVerifySha256(e.target.checked)}
                className="accent-[#5b9bd5]"
              />
              Verify dataset SHA-256
            </label>
          </div>
        )}

        {configValidationError && (
          <div
            role="alert"
            className="rounded border border-[#6e2c2a] bg-[#241314] px-3 py-2 font-mono text-xs text-[#ff7b72]"
          >
            {configValidationError}
          </div>
        )}

        {/* Role filter tabs + Dataset Registry checklist */}
        <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
          <div className="flex flex-wrap gap-1">
            {(
              [
                { id: "all", label: `All (${roleCounts.all})` },
                { id: "normal_flights", label: `Normal Flights (${roleCounts.normal_flights})` },
                {
                  id: "offline_injected_dev",
                  label: `Offline Injected Dev (${roleCounts.offline_injected_dev})`,
                },
                {
                  id: "heldout_offline",
                  label: `Held-Out Offline (${roleCounts.heldout_offline})`,
                },
                { id: "disarmed_sitl", label: `Disarmed SITL (${roleCounts.disarmed_sitl})` },
                { id: "excluded", label: `Excluded (${roleCounts.excluded})` },
              ] as const
            ).map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => setRoleFilter(tab.id)}
                className={`rounded border px-2 py-1 font-mono text-[10px] ${
                  roleFilter === tab.id
                    ? "border-[#5b9bd5] bg-[#16283d] text-[#e6edf3]"
                    : "border-[#242d3a] bg-[#0b0f14] text-[#8b949e] hover:text-[#c9d1d9]"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
        </div>

        {evaluationRegistryLoading && datasets.length === 0 ? (
          <div
            data-testid="eval-registry-loading"
            className="space-y-2 rounded border border-[#1c2430] bg-[#0b0f14] p-4"
          >
            <div className="h-5 w-64 animate-pulse rounded bg-[#161c25]" />
            <div className="h-24 animate-pulse rounded bg-[#161c25]" />
          </div>
        ) : visibleDatasets.length === 0 ? (
          <div className="rounded border border-dashed border-[#242d3a] bg-[#0b0f14] p-6 text-center font-mono text-xs text-[#8b949e]">
            No datasets match the active role / eligibility filters.
          </div>
        ) : (
          <div className="max-h-72 overflow-auto rounded border border-[#1c2430] bg-[#0b0f14]">
            <table className="w-full border-collapse text-left text-xs">
              <thead className="sticky top-0 bg-[#11161d]">
                <tr className="border-b border-[#242d3a] font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
                  <th className="px-2.5 py-2">Select</th>
                  <th className="px-2.5 py-2">Dataset / Scenario</th>
                  <th className="px-2.5 py-2">Role Group</th>
                  <th className="px-2.5 py-2">Split / Flight</th>
                  <th className="px-2.5 py-2">GT / SHA-256</th>
                  <th className="px-2.5 py-2">Eligibility &amp; Exclusion Reason</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1c2430]">
                {visibleDatasets.map((item) => {
                  const grp = classifyRoleGroup(item);
                  const badge = roleGroupBadge(grp);
                  const allowed = selectableIds.has(item.dataset_id);
                  const checked = selectedIds.includes(item.dataset_id);
                  const blockedReason = !item.eligible_for_evaluation
                    ? item.exclusion_reason ?? "Ineligible per manifest"
                    : !item.available_on_disk
                      ? "File missing on disk"
                      : !includeCalibrationDev && item.split !== "held_out"
                        ? "Blocked: include_calibration_dev is disabled (held_out only)"
                        : null;

                  return (
                    <tr
                      key={item.dataset_id}
                      className={`align-top ${allowed ? "hover:bg-[#131922]" : "opacity-65"}`}
                    >
                      <td className="px-2.5 py-2">
                        <button
                          type="button"
                          disabled={!allowed}
                          aria-label={`Select evaluation dataset ${item.dataset_id}`}
                          onClick={() => toggleDatasetSelection(item)}
                          className={`rounded border p-1 ${
                            checked
                              ? "border-[#5b9bd5] bg-[#16283d] text-[#5b9bd5]"
                              : "border-[#242d3a] bg-[#0f141b] text-[#6e7681]"
                          } disabled:cursor-not-allowed disabled:opacity-35`}
                        >
                          <CheckSquare className="h-3.5 w-3.5" />
                        </button>
                      </td>
                      <td className="px-2.5 py-2 font-mono">
                        <div className="font-semibold text-[#e6edf3]">{item.dataset_id}</div>
                        <div className="text-[10px] text-[#8b949e]">
                          {item.scenario_id} · {item.dataset_filename}
                        </div>
                      </td>
                      <td className="px-2.5 py-2">
                        <StatusBadge tone={badge.tone}>{badge.label}</StatusBadge>
                        <div className="mt-0.5 text-[10px] text-[#6e7681]">{item.evaluation_group}</div>
                      </td>
                      <td className="px-2.5 py-2 font-mono text-[11px] text-[#c9d1d9]">
                        <div>split: {item.split}</div>
                        <div className="text-[10px] text-[#8b949e]">{item.flight_status}</div>
                      </td>
                      <td className="px-2.5 py-2 font-mono text-[11px]">
                        <div className="text-[#c9d1d9]">GT: {item.ground_truth_event_count}</div>
                        <div className="text-[10px] text-[#8b949e]">
                          {item.sha256_verified === true
                            ? "SHA VERIFIED"
                            : item.sha256_verified === false
                              ? "SHA MISMATCH"
                              : "SHA UNTRACKED"}
                        </div>
                      </td>
                      <td className="px-2.5 py-2 font-mono text-[11px]">
                        {blockedReason ? (
                          <span className="text-[#e3b341]">{blockedReason}</span>
                        ) : (
                          <span className="text-[#56d364]">ELIGIBLE ({item.dataset_profile})</span>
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

      {/* B. Job Execution Banner */}
      <JobStatusBanner
        jobState={evalJob.state}
        onCancel={() => void evalJob.requestCancel()}
        title="M3.9 Background Evaluation Job"
      />

      {/* Empty State before any completed evaluation run */}
      {!report ? (
        <section className="rounded border border-dashed border-[#242d3a] bg-[#0f141b] p-8 text-center">
          <div className="font-mono text-xs font-semibold text-[#e6edf3]">
            NO M3.9 EVALUATION REPORT LOADED IN SESSION
          </div>
          <p className="mt-1.5 text-xs text-[#8b949e]">
            Select eligible scenarios in Section A and click{" "}
            <span className="font-mono text-[#c9d1d9]">Run M3.9 Evaluation Job</span> to execute
            real backend scoring, Wilson 95% confidence intervals, detection latency, and robustness
            checks.
          </p>
        </section>
      ) : (
        <>
          {/* C1. Validation Status Distinction Panel */}
          <section
            aria-label="Validation status"
            className="rounded border border-[#242d3a] bg-[#0f141b] p-4 space-y-3"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#1c2430] pb-2">
              <div>
                <h3 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
                  C. Validation Readiness &amp; Results Overview
                </h3>
                <p className="mt-0.5 font-mono text-[11px] text-[#8b949e]">
                  Job: {cachedEvalEntry?.jobId ?? "N/A"} · Completed:{" "}
                  {cachedEvalEntry?.completedAtUtc ?? "N/A"} · Report: {report.report_type}
                </p>
              </div>
              <StatusBadge tone="neutral">
                POPULATION IDENTICAL:{" "}
                {report.comparison.evaluation_population_identical ? "YES" : "NO"}
              </StatusBadge>
            </div>

            <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
              <div className="min-w-0 rounded border border-[#1c2430] bg-[#0b0f14] p-3">
                <div className="flex flex-wrap items-center justify-between gap-1.5">
                  <span className="break-all font-mono text-[10px] uppercase text-[#8b949e]">
                    m3_9_offline_heldout_validated
                  </span>
                  <StatusBadge
                    tone={
                      report.independent_validation_status.m3_9_offline_heldout_validated
                        ? "info"
                        : "warning"
                    }
                  >
                    {report.independent_validation_status.m3_9_offline_heldout_validated
                      ? "TRUE"
                      : "FALSE"}
                  </StatusBadge>
                </div>
                <div className="mt-1.5 font-mono text-[11px] text-[#c9d1d9]">
                  Held-out normal:{" "}
                  {report.independent_validation_status.held_out_normal_flights_available ?? 0} ·
                  Unseen offline:{" "}
                  {report.independent_validation_status.held_out_unseen_fault_scenarios_available ??
                    0}{" "}
                  · Replications:{" "}
                  {report.independent_validation_status
                    .held_out_known_replication_scenarios_available ?? 0}
                </div>
                <p className="mt-1 text-[11px] text-[#6e7681]">
                  Open-loop fault injections overlaid on independent held-out nominal flights
                  (Run02/Run03) without closed-loop EKF2 flight feedback.
                </p>
              </div>

              <div className="min-w-0 rounded border border-[#1c2430] bg-[#0b0f14] p-3">
                <div className="flex flex-wrap items-center justify-between gap-1.5">
                  <span className="break-all font-mono text-[10px] uppercase text-[#8b949e]">
                    m3_9_fully_validated
                  </span>
                  <StatusBadge
                    tone={
                      report.independent_validation_status.m3_9_fully_validated
                        ? "healthy"
                        : "critical"
                    }
                  >
                    {report.independent_validation_status.m3_9_fully_validated ? "TRUE" : "FALSE"}
                  </StatusBadge>
                </div>
                <div className="mt-1.5 break-all font-mono text-[11px] text-[#c9d1d9]">
                  held_out_closed_loop_fault_flights_available:{" "}
                  <span className="font-semibold text-[#ff7b72]">
                    {report.independent_validation_status
                      .held_out_closed_loop_fault_flights_available ?? 0}
                  </span>
                </div>
                <p className="mt-1 text-[11px] text-[#6e7681]">
                  Requires live/armed closed-loop PX4 SITL fault flights (Tier 3) beyond offline CSV
                  perturbations.
                </p>
              </div>

              <div className="min-w-0 rounded border border-[#1c2430] bg-[#0b0f14] p-3">
                <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                  Blocking Validation Gaps
                </div>
                {report.independent_validation_status.blocking_gaps &&
                report.independent_validation_status.blocking_gaps.length > 0 ? (
                  <ul className="mt-1.5 list-disc space-y-1 pl-4 text-[11px] text-[#e3b341]">
                    {report.independent_validation_status.blocking_gaps.map((g, idx) => (
                      <li key={idx}>{g}</li>
                    ))}
                  </ul>
                ) : (
                  <p className="mt-1.5 text-[11px] text-[#56d364]">No blocking gaps reported.</p>
                )}
              </div>
            </div>
          </section>

          {/* C2 + D. Detector Comparison & Performance Metrics */}
          <section
            aria-label="Detector comparison"
            className="rounded border border-[#242d3a] bg-[#0f141b] p-4 space-y-4"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#1c2430] pb-2">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
                D. M3.4.1 vs M3.8 Comparative Performance, Confidence &amp; Latency
              </h3>
              <span className="font-mono text-[11px] text-[#8b949e]">
                Evaluated {report.comparison.datasets_evaluated ?? 0} dataset(s) ·{" "}
                {report.comparison.fault_scenarios_evaluated ?? 0} fault scenario(s)
              </span>
            </div>

            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              {renderDetectorStatsCard(report.m3_4_1_metrics, "#e3b341")}
              {renderDetectorStatsCard(report.m3_8_metrics, "#56d364")}
            </div>

            {/* Comparative Recharts Visuals */}
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-3">
                <div className="mb-2 flex items-center justify-between">
                  <span className="text-xs font-semibold text-[#e6edf3]">
                    Precision, Recall, F1 &amp; Scenario Rate (%)
                  </span>
                  <span className="font-mono text-[10px] text-[#8b949e]">M3.4.1 vs M3.8</span>
                </div>
                <div className="h-52 w-full">
                  <ResponsiveContainer width="100%" height={208}>
                    <BarChart data={comparisonScoreChartData}>
                      <CartesianGrid stroke="#1c2430" strokeDasharray="3 3" />
                      <XAxis dataKey="metric" tick={{ fill: "#8b949e", fontSize: 10 }} />
                      <YAxis domain={[0, 100]} tick={{ fill: "#8b949e", fontSize: 10 }} width={36} />
                      <Tooltip contentStyle={TOOLTIP_STYLE} />
                      <Legend wrapperStyle={{ fontSize: "10px", fontFamily: "monospace" }} />
                      <Bar dataKey="M3.4.1" fill="#e3b341" radius={[2, 2, 0, 0]} isAnimationActive={false} />
                      <Bar dataKey="M3.8" fill="#56d364" radius={[2, 2, 0, 0]} isAnimationActive={false} />
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              </div>

              <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-3">
                <div className="mb-2 flex items-center justify-between">
                  <span className="text-xs font-semibold text-[#e6edf3]">
                    Event Outcome Counts (TP / FP / FN)
                  </span>
                  <span className="font-mono text-[10px] text-[#8b949e]">event counts</span>
                </div>
                <div className="h-52 w-full">
                  <ResponsiveContainer width="100%" height={208}>
                    <BarChart data={comparisonCountChartData}>
                      <CartesianGrid stroke="#1c2430" strokeDasharray="3 3" />
                      <XAxis dataKey="metric" tick={{ fill: "#8b949e", fontSize: 10 }} />
                      <YAxis allowDecimals={false} tick={{ fill: "#8b949e", fontSize: 10 }} width={36} />
                      <Tooltip contentStyle={TOOLTIP_STYLE} />
                      <Legend wrapperStyle={{ fontSize: "10px", fontFamily: "monospace" }} />
                      <Bar dataKey="M3.4.1" fill="#d29922" radius={[2, 2, 0, 0]} isAnimationActive={false} />
                      <Bar dataKey="M3.8" fill="#5b9bd5" radius={[2, 2, 0, 0]} isAnimationActive={false} />
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              </div>
            </div>

            {/* Technical interpretation */}
            <div className="grid grid-cols-1 gap-3 text-xs md:grid-cols-2">
              <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-3">
                <div className="font-mono text-[10px] uppercase text-[#56d364]">
                  Technical Interpretation — Where M3.8 Adds Value
                </div>
                <p className="mt-1 text-[#c9d1d9]">
                  {report.comparison.where_m38_adds_value ?? "N/A"}
                </p>
                {report.comparison.m3_4_1_missed_scenarios &&
                  report.comparison.m3_4_1_missed_scenarios.length > 0 && (
                    <div className="mt-2 font-mono text-[11px] text-[#e3b341]">
                      Missed by M3.4.1 ({report.comparison.m3_4_1_missed_scenarios.length}):{" "}
                      {report.comparison.m3_4_1_missed_scenarios.join(", ")}
                    </div>
                  )}
              </div>

              <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-3">
                <div className="font-mono text-[10px] uppercase text-[#8b949e]">
                  Where M3.8 Does Not Improve &amp; Statistical Limits
                </div>
                <p className="mt-1 text-[#c9d1d9]">
                  {report.comparison.where_m38_does_not_improve ?? "N/A"}
                </p>
                {report.comparison.m3_8_missed_scenarios &&
                  report.comparison.m3_8_missed_scenarios.length > 0 && (
                    <div className="mt-2 font-mono text-[11px] text-[#ff7b72]">
                      Missed by M3.8 ({report.comparison.m3_8_missed_scenarios.length}):{" "}
                      {report.comparison.m3_8_missed_scenarios.join(", ")}
                    </div>
                  )}
              </div>
            </div>

            {/* Category breakdown table if available */}
            {report.comparison.category_breakdown &&
              Object.keys(report.comparison.category_breakdown).length > 0 && (
                <div className="overflow-x-auto rounded border border-[#1c2430] bg-[#0b0f14]">
                  <table className="w-full border-collapse text-left font-mono text-[11px]">
                    <thead>
                      <tr className="border-b border-[#242d3a] text-[10px] uppercase text-[#8b949e]">
                        <th className="px-3 py-2">Evaluation Group Breakdown</th>
                        <th className="px-3 py-2">M3.4.1 TP/FP/FN</th>
                        <th className="px-3 py-2">M3.4.1 F1</th>
                        <th className="px-3 py-2">M3.8 TP/FP/FN</th>
                        <th className="px-3 py-2">M3.8 F1</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[#1c2430]">
                      {Object.entries(report.comparison.category_breakdown).map(([grp, pair]) => (
                        <tr key={grp}>
                          <td className="px-3 py-1.5 text-[#e6edf3]">{grp}</td>
                          <td className="px-3 py-1.5 text-[#c9d1d9]">
                            {pair.m3_4_1.tp} / {pair.m3_4_1.fp} / {pair.m3_4_1.fn}
                          </td>
                          <td className="px-3 py-1.5 text-[#e3b341]">
                            {fmtNum(pair.m3_4_1.f1, 3)}
                          </td>
                          <td className="px-3 py-1.5 text-[#c9d1d9]">
                            {pair.m3_8.tp} / {pair.m3_8.fp} / {pair.m3_8.fn}
                          </td>
                          <td className="px-3 py-1.5 text-[#56d364]">{fmtNum(pair.m3_8.f1, 3)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
          </section>

          {/* C3. Robustness Suite Results */}
          <section
            aria-label="Robustness suite results"
            className="rounded border border-[#242d3a] bg-[#0f141b] p-4 space-y-3"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#1c2430] pb-2">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
                M3.9 Robustness Suite Checks
              </h3>
              {report.robustness_results?.skipped ? (
                <StatusBadge tone="neutral">SKIPPED IN RUN CONFIG</StatusBadge>
              ) : (
                <StatusBadge
                  tone={report.robustness_results?.all_passed ? "healthy" : "critical"}
                >
                  {report.robustness_results?.passed_checks ?? 0} /{" "}
                  {report.robustness_results?.total_checks ?? 0} PASSED
                </StatusBadge>
              )}
            </div>

            {report.robustness_results?.skipped ? (
              <div className="rounded border border-dashed border-[#242d3a] bg-[#0b0f14] p-4 font-mono text-xs text-[#8b949e]">
                Robustness checks were disabled for this evaluation run. Enable{" "}
                <span className="text-[#c9d1d9]">Execute M3.9 robustness suite</span> and rerun to
                verify missing-stream, stale-baro, invalid-coordinate, rate, boundary, and clock
                regression handling.
              </div>
            ) : (
              <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2 lg:grid-cols-3">
                {(report.robustness_results?.checks ?? []).map((chk) => {
                  const meta = ROBUSTNESS_EXPLANATIONS[chk.check_id];
                  return (
                    <div
                      key={chk.check_id}
                      className="rounded border border-[#1c2430] bg-[#0b0f14] p-3 text-xs"
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div>
                          <div className="font-mono font-semibold text-[#e6edf3]">
                            {meta?.title ?? chk.check_id}
                          </div>
                          <div className="font-mono text-[10px] text-[#6e7681]">
                            {chk.check_id}
                          </div>
                        </div>
                        <StatusBadge tone={chk.passed ? "healthy" : "critical"}>
                          <span className="inline-flex items-center gap-1">
                            {chk.passed ? (
                              <CheckCircle2 className="h-3 w-3" />
                            ) : (
                              <XCircle className="h-3 w-3" />
                            )}
                            {chk.passed ? "PASSED" : "FAILED"}
                          </span>
                        </StatusBadge>
                      </div>

                      <p className="mt-1.5 text-[11px] text-[#8b949e]">
                        {meta?.validates ??
                          `Validates status='${chk.overall_status}' under degraded input.`}
                      </p>

                      <div className="mt-2 font-mono text-[10px] text-[#74a9d8]">
                        Status: {chk.overall_status}
                        {chk.event_codes && chk.event_codes.length > 0
                          ? ` · Codes: ${chk.event_codes.join(", ")}`
                          : ""}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </section>

          {/* Scenario-Level Outcomes */}
          <section
            aria-label="Scenario level evaluation outcomes"
            className="rounded border border-[#242d3a] bg-[#0f141b] p-4 space-y-3"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
                Scenario-Level Outcomes ({filteredScenarioRows.length} /{" "}
                {report.per_dataset_results.length})
              </h3>
              <div className="flex flex-wrap gap-1">
                {[
                  { id: "all", label: "All Scenarios" },
                  { id: "normal", label: "Normal Flights" },
                  { id: "held_out", label: "Held-Out" },
                  { id: "development", label: "Development" },
                  { id: "missed_m341", label: "M3.4.1 Missed (FN)" },
                  { id: "missed_m38", label: "M3.8 Missed (FN)" },
                ].map((tab) => (
                  <button
                    key={tab.id}
                    type="button"
                    onClick={() => setScenarioOutcomeFilter(tab.id)}
                    className={`rounded border px-2 py-0.5 font-mono text-[10px] ${
                      scenarioOutcomeFilter === tab.id
                        ? "border-[#5b9bd5] bg-[#16283d] text-[#e6edf3]"
                        : "border-[#242d3a] bg-[#0b0f14] text-[#8b949e]"
                    }`}
                  >
                    {tab.label}
                  </button>
                ))}
              </div>
            </div>

            {filteredScenarioRows.length === 0 ? (
              <div className="rounded border border-dashed border-[#242d3a] bg-[#0b0f14] p-5 text-center font-mono text-xs text-[#8b949e]">
                No scenario results match the active filter.
              </div>
            ) : (
              <div className="overflow-x-auto rounded border border-[#1c2430] bg-[#0b0f14]">
                <table className="w-full border-collapse text-left text-xs">
                  <thead>
                    <tr className="border-b border-[#242d3a] font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
                      <th className="px-3 py-2">Dataset / Scenario</th>
                      <th className="px-3 py-2">Split / Group</th>
                      <th className="px-3 py-2">Rows / Hours</th>
                      <th className="px-3 py-2">GT</th>
                      <th className="px-3 py-2">M3.4.1 (TP/FP/FN)</th>
                      <th className="px-3 py-2">M3.8 Status &amp; (TP/FP/FN)</th>
                      <th className="px-3 py-2">Latency (M3.4.1 / M3.8)</th>
                      <th className="px-3 py-2">Inspect</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#1c2430] font-mono text-[11px]">
                    {filteredScenarioRows.map((row) => {
                      const m341Sum = summarizeMatches(row.m3_4_1_matches);
                      const m38Sum = summarizeMatches(row.m3_8_matches);
                      const m341Lat = row.m3_4_1_matches.find(
                        (m) => m.outcome === "TP" && typeof m.latency_s === "number",
                      )?.latency_s as number | undefined;
                      const m38Lat = row.m3_8_matches.find(
                        (m) => m.outcome === "TP" && typeof m.latency_s === "number",
                      )?.latency_s as number | undefined;

                      return (
                        <tr key={row.dataset_id} className="hover:bg-[#131922]">
                          <td className="px-3 py-2">
                            <div className="font-semibold text-[#e6edf3]">{row.dataset_id}</div>
                            <div className="text-[10px] text-[#8b949e]">{row.scenario_id}</div>
                          </td>
                          <td className="px-3 py-2">
                            <div className="text-[#c9d1d9]">{row.split}</div>
                            <div className="text-[10px] text-[#8b949e]">{row.evaluation_group}</div>
                          </td>
                          <td className="px-3 py-2 text-[#c9d1d9]">
                            {row.row_count.toLocaleString()} / {row.duration_hours.toFixed(3)}h
                          </td>
                          <td className="px-3 py-2 text-[#e6edf3]">{row.gt_events.length}</td>
                          <td className="px-3 py-2">
                            <span className="text-[#56d364]">{m341Sum.tp}</span> /{" "}
                            <span className={m341Sum.fp > 0 ? "text-[#ff7b72]" : "text-[#8b949e]"}>
                              {m341Sum.fp}
                            </span>{" "}
                            /{" "}
                            <span className={m341Sum.fn > 0 ? "text-[#e3b341]" : "text-[#8b949e]"}>
                              {m341Sum.fn}
                            </span>
                          </td>
                          <td className="px-3 py-2">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <StatusBadge
                                tone={
                                  row.m3_8_status === "nominal"
                                    ? "healthy"
                                    : row.m3_8_highest_severity === "HIGH" ||
                                        row.m3_8_highest_severity === "CRITICAL"
                                      ? "critical"
                                      : "warning"
                                }
                              >
                                {row.m3_8_status} ({row.m3_8_highest_severity})
                              </StatusBadge>
                              <span>
                                {m38Sum.tp}/{m38Sum.fp}/{m38Sum.fn}
                              </span>
                            </div>
                          </td>
                          <td className="px-3 py-2 text-[#c9d1d9]">
                            {m341Lat !== undefined ? `${m341Lat.toFixed(2)}s` : "N/A"} /{" "}
                            {m38Lat !== undefined ? `${m38Lat.toFixed(2)}s` : "N/A"}
                          </td>
                          <td className="px-3 py-2">
                            <div className="flex flex-wrap gap-1">
                              <button
                                type="button"
                                onClick={() => {
                                  selectDataset(row.dataset_id);
                                  navigate("/reports");
                                }}
                                className="rounded border border-[#242d3a] bg-[#0f141b] px-2 py-0.5 text-[10px] text-[#74a9d8] hover:border-[#5b9bd5]"
                              >
                                Report
                              </button>
                              <button
                                type="button"
                                onClick={() => {
                                  selectDataset(row.dataset_id);
                                  navigate(`/analysis?dataset=${encodeURIComponent(row.dataset_id)}`);
                                }}
                                className="inline-flex items-center gap-1 rounded border border-[#242d3a] bg-[#0f141b] px-2 py-0.5 text-[10px] text-[#c9d1d9] hover:border-[#5b9bd5]"
                              >
                                <ShieldAlert className="h-3 w-3" />
                                3D
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}

            {/* Statistical Limitations from backend report */}
            {report.statistical_limitations && report.statistical_limitations.length > 0 && (
              <div className="rounded border border-[#1c2430] bg-[#0b0f14] p-3 text-xs">
                <div className="mb-1 flex items-center gap-1.5 font-mono text-[10px] uppercase text-[#8b949e]">
                  <Info className="h-3.5 w-3.5" />
                  Backend Statistical Limitations
                </div>
                <ul className="list-disc space-y-0.5 pl-4 text-[11px] text-[#8b949e]">
                  {report.statistical_limitations.map((lim, idx) => (
                    <li key={idx}>{lim}</li>
                  ))}
                </ul>
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
