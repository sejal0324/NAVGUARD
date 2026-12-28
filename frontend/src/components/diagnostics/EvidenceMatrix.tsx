import {
  AlertTriangle,
  Ban,
  CheckCircle2,
  Clock,
  Info,
  MinusCircle,
  ShieldAlert,
} from "lucide-react";

import { NormalizedDiagnosticEvent } from "../../utils/anomalyLinks";
import { StatusBadge, StatusTone } from "../StatusBadge";

export type MatrixSensorStatus =
  | "NOMINAL"
  | "WARNING"
  | "DEGRADED"
  | "STALE"
  | "UNAVAILABLE"
  | "NOT EVALUATED";

interface MatrixGroupSpec {
  id:
    | "gps"
    | "imu_accel"
    | "imu_gyro"
    | "magnetometer"
    | "barometer"
    | "estimator"
    | "telemetry_quality";
  label: string;
  signalKeys: string[];
  roleLabel: string;
  isPhysicalIndependent: boolean;
  caveat: string;
}

const SENSOR_GROUPS: readonly MatrixGroupSpec[] = [
  {
    id: "gps",
    label: "1. GPS / Navigation",
    signalKeys: ["gps"],
    roleLabel: "INDEPENDENT PHYSICAL",
    isPhysicalIndependent: true,
    caveat: "GPS_RAW_INT measurements compared with coupled EKF2 fused position.",
  },
  {
    id: "imu_accel",
    label: "2. Accelerometer",
    signalKeys: ["imu_accel"],
    roleLabel: "INDEPENDENT PHYSICAL",
    isPhysicalIndependent: true,
    caveat: "HIGHRES_IMU specific force magnitude & vertical consistency.",
  },
  {
    id: "imu_gyro",
    label: "3. Gyroscope",
    signalKeys: ["imu_gyro"],
    roleLabel: "INDEPENDENT PHYSICAL",
    isPhysicalIndependent: true,
    caveat: "HIGHRES_IMU angular velocity norm & body-rate delta.",
  },
  {
    id: "magnetometer",
    label: "4. Magnetometer",
    signalKeys: ["magnetometer"],
    roleLabel: "INDEPENDENT PHYSICAL",
    isPhysicalIndependent: true,
    caveat: "HIGHRES_IMU 3-axis magnetic field norm & heading consistency.",
  },
  {
    id: "barometer",
    label: "5. Barometer",
    signalKeys: ["barometer"],
    roleLabel: "INDEPENDENT PHYSICAL",
    isPhysicalIndependent: true,
    caveat: "HIGHRES_IMU barometric pressure altitude & step/session drift.",
  },
  {
    id: "estimator",
    label: "6. EKF2 Estimator State",
    signalKeys: ["estimator"],
    roleLabel: "COUPLED EKF2 (NON-INDEPENDENT)",
    isPhysicalIndependent: false,
    caveat:
      "Coupled PX4 EKF2 output; NOT counted as a second independent physical sensor for corroboration.",
  },
  {
    id: "telemetry_quality",
    label: "7. SYS_STATUS & Telemetry Quality",
    signalKeys: ["telemetry_quality"],
    roleLabel: "SYSTEM / QUALITY",
    isPhysicalIndependent: false,
    caveat: "Onboard sensor health bitmasks, comm drop rate, and stream gaps.",
  },
];

interface EvidenceMatrixProps {
  events: readonly NormalizedDiagnosticEvent[];
  sensorAvailability: Record<string, unknown> | null;
  multisensorFeatureSummary?: Record<string, unknown> | null;
  provenanceConfig?: Record<string, unknown> | null;
  m38Evaluated?: boolean;
  missingMessageStreams?: readonly string[];
  onSelectEvent?: (event: NormalizedDiagnosticEvent) => void;
}

function asRecord(val: unknown): Record<string, unknown> | null {
  return val && typeof val === "object" && !Array.isArray(val)
    ? (val as Record<string, unknown>)
    : null;
}

function asNum(val: unknown): number | null {
  return typeof val === "number" && Number.isFinite(val) ? val : null;
}

function fmtStatValue(
  statObj: unknown,
  field: "min" | "median" | "p95" | "max",
  digits = 2,
  unit = "",
): string | null {
  const rec = asRecord(statObj);
  if (!rec) return null;
  const val = asNum(rec[field]);
  if (val === null) return null;
  return `${val.toFixed(digits)}${unit ? ` ${unit}` : ""}`;
}

interface FreshnessDisplay {
  text: string;
  state: "fresh" | "reference" | "stale" | "unavailable";
  tooltip: string;
}

function fmtAgeMs(
  statObj: unknown,
  contextLabel: string,
  missingReason: string,
): FreshnessDisplay {
  const rec = asRecord(statObj);
  if (!rec) {
    return {
      text: "NOT AVAILABLE",
      state: "unavailable",
      tooltip: missingReason,
    };
  }
  const med = asNum(rec.median);
  const p95 = asNum(rec.p95);
  const max = asNum(rec.max);
  const min = asNum(rec.min);
  const count = asNum(rec.count);
  if (med === null && max === null) {
    return {
      text: "NOT AVAILABLE",
      state: "unavailable",
      tooltip: missingReason,
    };
  }
  const summaryParts: string[] = [];
  if (med !== null) summaryParts.push(`${med.toFixed(1)} ms med`);
  if (max !== null) summaryParts.push(`${max.toFixed(1)} ms max`);
  const detailParts = [
    contextLabel,
    count !== null ? `n=${Math.round(count)}` : null,
    min !== null ? `min=${min.toFixed(2)} ms` : null,
    med !== null ? `med=${med.toFixed(2)} ms` : null,
    p95 !== null ? `p95=${p95.toFixed(2)} ms` : null,
    max !== null ? `max=${max.toFixed(2)} ms` : null,
  ]
    .filter(Boolean)
    .join(" · ");

  return {
    text: summaryParts.join(" / "),
    state: "fresh",
    tooltip: detailParts,
  };
}

function sumStatusCounts(
  distMap: Record<string, unknown> | null,
  keys: string[],
): Record<string, number> {
  const totals: Record<string, number> = {
    VALID: 0,
    STALE: 0,
    INVALID: 0,
    UNAVAILABLE: 0,
    NOT_APPLICABLE: 0,
  };
  if (!distMap) return totals;
  for (const key of keys) {
    const rec = asRecord(distMap[key]);
    if (!rec) continue;
    for (const [st, cnt] of Object.entries(rec)) {
      if (typeof cnt === "number" && Number.isFinite(cnt)) {
        totals[st] = (totals[st] ?? 0) + cnt;
      }
    }
  }
  return totals;
}

interface FieldAvailInfo {
  availabilityText: string;
  avgPct: number | null;
  minPct: number | null;
  missingFields: string[];
  streamMissing: boolean;
  emptyRows: boolean;
}

function extractFieldStats(
  sensorAvailability: Record<string, unknown> | null,
  streamName: string,
  fieldPrefixOrNames: string[],
): FieldAvailInfo {
  if (!sensorAvailability) {
    return {
      availabilityText: "Availability not provided",
      avgPct: null,
      minPct: null,
      missingFields: [],
      streamMissing: false,
      emptyRows: false,
    };
  }
  const stream = asRecord(sensorAvailability[streamName]);
  if (!stream) {
    return {
      availabilityText: `${streamName} not reported`,
      avgPct: 0,
      minPct: 0,
      missingFields: [streamName],
      streamMissing: true,
      emptyRows: true,
    };
  }
  const recCnt = typeof stream.record_count === "number" ? stream.record_count : 0;
  const fieldsMap = asRecord(stream.fields);
  if (!fieldsMap) {
    return {
      availabilityText: `${recCnt.toLocaleString()} row(s)`,
      avgPct: recCnt > 0 ? 100 : 0,
      minPct: recCnt > 0 ? 100 : 0,
      missingFields: recCnt === 0 ? [streamName] : [],
      streamMissing: recCnt === 0,
      emptyRows: recCnt === 0,
    };
  }

  const pcts: number[] = [];
  const missing: string[] = [];
  for (const fname of fieldPrefixOrNames) {
    const fObj = asRecord(fieldsMap[fname]);
    if (!fObj) {
      missing.push(`${fname} (absent)`);
      continue;
    }
    const pct = asNum(fObj.availability_pct);
    if (pct !== null) {
      pcts.push(pct);
      if (pct < 100) {
        missing.push(`${fname} (${pct.toFixed(1)}%)`);
      }
    }
  }
  if (pcts.length === 0) {
    return {
      availabilityText: recCnt === 0 ? `0 rows (${streamName})` : "Fields unavailable",
      avgPct: 0,
      minPct: 0,
      missingFields: missing,
      streamMissing: recCnt === 0,
      emptyRows: true,
    };
  }
  const minPct = Math.min(...pcts);
  const avgPct = pcts.reduce((a, b) => a + b, 0) / pcts.length;
  return {
    availabilityText: `${avgPct.toFixed(1)}% avg (${minPct.toFixed(1)}% min)`,
    avgPct,
    minPct,
    missingFields: missing,
    streamMissing: recCnt === 0 || avgPct === 0,
    emptyRows: recCnt === 0,
  };
}

function statusToTone(status: MatrixSensorStatus): StatusTone {
  switch (status) {
    case "NOMINAL":
      return "healthy";
    case "WARNING":
    case "STALE":
      return "warning";
    case "DEGRADED":
      return "critical";
    case "UNAVAILABLE":
    case "NOT EVALUATED":
    default:
      return "neutral";
  }
}

export function EvidenceMatrix({
  events,
  sensorAvailability,
  multisensorFeatureSummary,
  provenanceConfig,
  m38Evaluated = true,
  missingMessageStreams = [],
  onSelectEvent,
}: EvidenceMatrixProps) {
  const imuFeat = asRecord(multisensorFeatureSummary?.imu_features);
  const navFeat = asRecord(multisensorFeatureSummary?.nav_features);
  const imuStats = asRecord(imuFeat?.numeric_stats);
  const navStats = asRecord(navFeat?.numeric_stats);
  const imuDist = asRecord(imuFeat?.status_distributions);
  const navDist = asRecord(navFeat?.status_distributions);
  const imuFreshCounts = asRecord(imuFeat?.freshness_counts);
  const excludedImu = asRecord(imuFeat?.excluded_unavailable_signals);
  const excludedNav = asRecord(navFeat?.excluded_unavailable_signals);

  return (
    <section
      aria-label="Multi-sensor evidence matrix"
      className="rounded border border-[#242d3a] bg-[#0f141b] p-4"
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
            Multi-Sensor Evidence Matrix
          </h2>
          <p className="mt-0.5 text-xs text-[#8b949e]">
            Physical sensor modalities separated explicitly from coupled PX4 EKF2 estimator states and
            telemetry-quality metadata. Availability reflects populated telemetry; Freshness reflects
            actual backend cross-stream alignment age when computed.
          </p>
        </div>
        <span className="rounded border border-[#29435f] bg-[#132234] px-2 py-0.5 font-mono text-[10px] text-[#74a9d8]">
          EKF2 != INDEPENDENT PHYSICAL SENSOR
        </span>
      </div>

      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-left text-xs">
          <thead>
            <tr className="border-b border-[#242d3a] font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
              <th className="py-2 pr-3">Sensor / Signal Group</th>
              <th className="py-2 pr-3">Status</th>
              <th className="py-2 pr-3">Signal Availability</th>
              <th className="py-2 pr-3">Freshness (Age / Bitmask)</th>
              <th className="py-2 pr-3">Observed Values &amp; Thresholds</th>
              <th className="py-2 pr-3">Supporting Events</th>
              <th className="py-2">Missing Data / Gaps</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[#1c2430]">
            {SENSOR_GROUPS.map((group) => {
              const matchedEvents = events.filter((ev) =>
                ev.contributingSignals.some((sig) => group.signalKeys.includes(sig)),
              );

              let availabilityText = "Not evaluated";
              let freshness: FreshnessDisplay = {
                text: "NOT AVAILABLE",
                state: "unavailable",
                tooltip:
                  "Backend did not supply cross-stream alignment freshness statistics for this signal group.",
              };
              const missingList: string[] = [];
              const metricSummaryLines: string[] = [];
              let distTotals: Record<string, number> | null = null;
              let streamMissing = false;
              let partialAvail = false;
              let evaluatedForGroup = m38Evaluated;

              if (group.id === "gps") {
                const gpsCnt = asNum(navFeat?.nav_rows_aligned);
                const gpsMissing = missingMessageStreams.includes("GPS_RAW_INT");
                if (!m38Evaluated || (!navFeat && !gpsMissing && !sensorAvailability)) {
                  availabilityText = "Not evaluated in current view";
                  evaluatedForGroup = false;
                } else if (gpsMissing || gpsCnt === 0) {
                  availabilityText = gpsMissing ? "GPS_RAW_INT missing" : "0 aligned GPS rows";
                  streamMissing = true;
                  if (gpsMissing) missingList.push("GPS_RAW_INT absent");
                } else if (gpsCnt !== null) {
                  availabilityText = `${gpsCnt.toLocaleString()} aligned GPS rows`;
                } else {
                  availabilityText = "Reported in M3.8 summary";
                }

                freshness =
                  gpsCnt !== null && gpsCnt > 0
                    ? {
                        text: "Reference stream",
                        state: "reference",
                        tooltip:
                          "GPS_RAW_INT serves as the navigation alignment reference clock; cross-stream age applies to fused target streams (GLOBAL_POSITION_INT / ESTIMATOR_STATUS).",
                      }
                    : {
                        text: "NOT AVAILABLE",
                        state: "unavailable",
                        tooltip:
                          "No aligned GPS_RAW_INT rows were available to establish reference freshness.",
                      };

                distTotals = sumStatusCounts(navDist, [
                  "gps_quality_feature_status",
                  "gps_vs_gpos_speed_diff_status",
                  "gps_vs_gpos_alt_diff_status",
                ]);

                const spdDiffMax = fmtStatValue(navStats?.gps_vs_gpos_speed_diff_mps, "max", 2, "m/s");
                const altDiffMax = fmtStatValue(navStats?.gps_vs_gpos_alt_diff_m, "max", 2, "m");
                if (spdDiffMax) {
                  metricSummaryLines.push(`GPS vs GPOS speed diff max: ${spdDiffMax}`);
                }
                if (altDiffMax) {
                  metricSummaryLines.push(`GPS vs GPOS alt diff max: ${altDiffMax}`);
                }
                if (excludedNav?.gps_yaw_deg) {
                  missingList.push("gps_yaw_deg: UNAVAILABLE");
                }
              } else if (group.id === "imu_accel") {
                const info = extractFieldStats(sensorAvailability, "HIGHRES_IMU", [
                  "accel_x_mps2",
                  "accel_y_mps2",
                  "accel_z_mps2",
                ]);
                availabilityText = info.availabilityText;
                streamMissing = info.streamMissing || missingMessageStreams.includes("HIGHRES_IMU");
                partialAvail = info.minPct !== null && info.minPct < 100 && !streamMissing;
                missingList.push(...info.missingFields);

                freshness = fmtAgeMs(
                  imuStats?.att_age_ms,
                  "HIGHRES_IMU aligned against ATTITUDE (received_mono_ns)",
                  imuStats
                    ? "att_age_ms was empty because ATTITUDE alignment yielded no valid pairs."
                    : "Backend did not return multisensor_feature_summary ATTITUDE alignment age for accelerometer checks.",
                );

                distTotals = sumStatusCounts(imuDist, [
                  "accel_norm_status",
                  "ned_specific_force_vert_residual_status",
                ]);
                const accMin = fmtStatValue(imuStats?.accel_norm_mps2, "min", 2);
                const accMax = fmtStatValue(imuStats?.accel_norm_mps2, "max", 2, "m/s^2");
                const sfMax = fmtStatValue(
                  imuStats?.ned_specific_force_vert_residual_mps2,
                  "max",
                  2,
                  "m/s^2",
                );
                const sfThresh = asNum(provenanceConfig?.accel_vert_residual_sustained_mps2);
                const spikeThresh = asNum(provenanceConfig?.accel_vert_residual_spike_mps2);
                if (accMin && accMax) metricSummaryLines.push(`|a| range: ${accMin}..${accMax}`);
                if (sfMax) {
                  metricSummaryLines.push(
                    `Vert SF resid max: ${sfMax}${
                      sfThresh !== null || spikeThresh !== null
                        ? ` (sust ${sfThresh ?? "?"} / spike ${spikeThresh ?? "?"} m/s^2)`
                        : ""
                    }`,
                  );
                }
                const freshCnt = asNum(imuFreshCounts?.accel_gyro_fresh);
                const imuTotal = asNum(imuFeat?.imu_rows_aligned);
                if (freshCnt !== null && imuTotal !== null && imuTotal > 0) {
                  metricSummaryLines.push(
                    `imu_fields_updated fresh: ${freshCnt.toLocaleString()}/${imuTotal.toLocaleString()}`,
                  );
                }
              } else if (group.id === "imu_gyro") {
                const info = extractFieldStats(sensorAvailability, "HIGHRES_IMU", [
                  "gyro_x_rad_s",
                  "gyro_y_rad_s",
                  "gyro_z_rad_s",
                ]);
                availabilityText = info.availabilityText;
                streamMissing = info.streamMissing || missingMessageStreams.includes("HIGHRES_IMU");
                partialAvail = info.minPct !== null && info.minPct < 100 && !streamMissing;
                missingList.push(...info.missingFields);

                freshness = fmtAgeMs(
                  imuStats?.att_age_ms,
                  "HIGHRES_IMU gyro aligned against ATTITUDE body rates (received_mono_ns)",
                  imuStats
                    ? "att_age_ms was empty because ATTITUDE alignment yielded no valid pairs."
                    : "Backend did not return multisensor_feature_summary ATTITUDE alignment age for gyroscope checks.",
                );

                distTotals = sumStatusCounts(imuDist, [
                  "gyro_norm_status",
                  "gyro_vs_att_rate_vector_diff_status",
                ]);
                const gMax = fmtStatValue(imuStats?.gyro_norm_rad_s, "max", 3, "rad/s");
                const gDiffMax = fmtStatValue(
                  imuStats?.gyro_vs_att_rate_vector_diff_rad_s,
                  "max",
                  3,
                  "rad/s",
                );
                const gWarn = asNum(provenanceConfig?.gyro_att_rate_diff_warn_rad_s);
                if (gMax) metricSummaryLines.push(`|w| max: ${gMax}`);
                if (gDiffMax) {
                  metricSummaryLines.push(
                    `Gyro vs ATT rate vec diff max: ${gDiffMax}${
                      gWarn !== null ? ` (warn ${gWarn} rad/s)` : ""
                    }`,
                  );
                }
              } else if (group.id === "magnetometer") {
                const info = extractFieldStats(sensorAvailability, "HIGHRES_IMU", [
                  "mag_x_gauss",
                  "mag_y_gauss",
                  "mag_z_gauss",
                ]);
                availabilityText = info.availabilityText;
                streamMissing = info.streamMissing || missingMessageStreams.includes("HIGHRES_IMU");
                partialAvail = info.minPct !== null && info.minPct < 100 && !streamMissing;
                missingList.push(...info.missingFields);

                freshness = fmtAgeMs(
                  imuStats?.gpos_age_ms,
                  "Magnetometer aligned against GLOBAL_POSITION_INT (received_mono_ns)",
                  imuStats
                    ? "gpos_age_ms was empty because GLOBAL_POSITION_INT alignment yielded no valid pairs."
                    : "Backend did not return multisensor_feature_summary GLOBAL_POSITION_INT alignment age for magnetometer checks.",
                );

                distTotals = sumStatusCounts(imuDist, [
                  "mag_norm_status",
                  "mag_heading_vs_yaw_diff_status",
                ]);
                const mMin = fmtStatValue(imuStats?.mag_norm_gauss, "min", 3);
                const mMax = fmtStatValue(imuStats?.mag_norm_gauss, "max", 3, "G");
                const bounds = Array.isArray(provenanceConfig?.mag_norm_bounds_gauss)
                  ? provenanceConfig?.mag_norm_bounds_gauss
                  : null;
                if (mMin && mMax) {
                  metricSummaryLines.push(
                    `|B| range: ${mMin}..${mMax}${
                      bounds && bounds.length === 2 ? ` (bounds [${bounds[0]}, ${bounds[1]}] G)` : ""
                    }`,
                  );
                }
                if (
                  imuDist?.mag_heading_vs_yaw_diff_status &&
                  asNum(asRecord(imuDist.mag_heading_vs_yaw_diff_status)?.VALID) === null
                ) {
                  missingList.push("mag_heading_vs_yaw_diff: NOT_APPLICABLE (3-axis norm checked)");
                }
                if (excludedImu?.mag_heading_vs_yaw_diff_deg) {
                  missingList.push("mag_heading_vs_yaw_diff_deg unavailable");
                }
              } else if (group.id === "barometer") {
                const info = extractFieldStats(sensorAvailability, "HIGHRES_IMU", [
                  "pressure_alt_m",
                  "abs_pressure_hpa",
                ]);
                availabilityText = info.availabilityText;
                streamMissing = info.streamMissing || missingMessageStreams.includes("HIGHRES_IMU");
                partialAvail = info.minPct !== null && info.minPct < 100 && !streamMissing;
                missingList.push(...info.missingFields);

                freshness = fmtAgeMs(
                  imuStats?.gpos_age_ms,
                  "Barometer aligned against GLOBAL_POSITION_INT (received_mono_ns)",
                  imuStats
                    ? "gpos_age_ms was empty because GLOBAL_POSITION_INT alignment yielded no valid pairs."
                    : "Backend did not return multisensor_feature_summary GLOBAL_POSITION_INT alignment age for barometer checks.",
                );

                distTotals = sumStatusCounts(imuDist, [
                  "baro_vs_gpos_alt_step_diff_status",
                  "baro_vs_gpos_session_alt_diff_status",
                ]);
                const stepMax = fmtStatValue(imuStats?.baro_vs_gpos_alt_step_diff_m, "max", 2, "m");
                const sessMax = fmtStatValue(
                  imuStats?.baro_vs_gpos_session_alt_diff_m,
                  "max",
                  2,
                  "m",
                );
                const stepThresh = asNum(provenanceConfig?.baro_alt_step_diff_threshold_m);
                if (stepMax) {
                  metricSummaryLines.push(
                    `Baro step diff max: ${stepMax}${
                      stepThresh !== null ? ` (thresh ${stepThresh} m)` : ""
                    }`,
                  );
                }
                if (sessMax) metricSummaryLines.push(`Baro session diff max: ${sessMax}`);
              } else if (group.id === "estimator") {
                const info = extractFieldStats(sensorAvailability, "ESTIMATOR_STATUS", [
                  "est_flags",
                  "est_vel_ratio",
                  "est_pos_horiz_ratio",
                  "est_pos_vert_ratio",
                  "est_mag_ratio",
                ]);
                availabilityText = info.availabilityText;
                streamMissing =
                  info.streamMissing || missingMessageStreams.includes("ESTIMATOR_STATUS");
                partialAvail = info.minPct !== null && info.minPct < 100 && !streamMissing;
                missingList.push(...info.missingFields);

                freshness = fmtAgeMs(
                  navStats?.est_age_ms ?? navStats?.gpos_age_ms,
                  "ESTIMATOR_STATUS aligned against GPS navigation clock (received_mono_ns)",
                  navStats
                    ? "est_age_ms was empty because ESTIMATOR_STATUS alignment yielded no valid pairs."
                    : "Backend did not return multisensor_feature_summary ESTIMATOR_STATUS alignment age.",
                );

                distTotals = sumStatusCounts(navDist, ["est_innovation_status", "est_flags_status"]);
                const innovMax = fmtStatValue(navStats?.est_max_innovation_ratio, "max", 3);
                const innovWarn = asNum(provenanceConfig?.est_innovation_warn_ratio);
                if (innovMax) {
                  metricSummaryLines.push(
                    `Max innovation ratio: ${innovMax}${
                      innovWarn !== null ? ` (warn ${innovWarn})` : ""
                    }`,
                  );
                }
                if (excludedNav?.est_hagl_ratio) missingList.push("est_hagl_ratio: UNAVAILABLE");
                if (excludedNav?.est_tas_ratio) missingList.push("est_tas_ratio: UNAVAILABLE");
              } else if (group.id === "telemetry_quality") {
                const info = extractFieldStats(sensorAvailability, "SYS_STATUS", [
                  "sys_sensors_health",
                  "sys_drop_rate_comm_pct",
                ]);
                availabilityText = info.availabilityText;
                streamMissing = info.streamMissing || missingMessageStreams.includes("SYS_STATUS");
                partialAvail =
                  (info.minPct !== null && info.minPct < 100 && !streamMissing) ||
                  missingMessageStreams.length > 0;
                missingList.push(...info.missingFields, ...missingMessageStreams);

                freshness = {
                  text: "NOT AVAILABLE",
                  state: "unavailable",
                  tooltip:
                    "Backend M3.8 feature summary does not compute a message-age freshness statistic for SYS_STATUS; missing stream counts are tracked in Missing Data / Gaps.",
                };

                distTotals = sumStatusCounts(navDist, ["sys_health_status"]);
                if (missingMessageStreams.length > 0) {
                  metricSummaryLines.push(
                    `${missingMessageStreams.length} required MAVLink stream(s) missing`,
                  );
                } else {
                  metricSummaryLines.push("Required MAVLink streams present");
                }
              }

              // Derive strict, truthful status badge without defaulting un-evaluated/missing rows to NOMINAL
              const hasCriticalOrHigh = matchedEvents.some((e) =>
                ["CRITICAL", "HIGH"].includes(e.displaySeverity),
              );
              const hasWarnOrLowOrInfo = matchedEvents.some((e) =>
                ["MEDIUM", "LOW", "WARNING", "INFO"].includes(e.displaySeverity),
              );

              const validCount = distTotals?.VALID ?? 0;
              const staleCount = distTotals?.STALE ?? 0;
              const unavailOrInvalidCount =
                (distTotals?.UNAVAILABLE ?? 0) + (distTotals?.INVALID ?? 0);

              let statusLabel: MatrixSensorStatus;
              if (!evaluatedForGroup) {
                statusLabel = streamMissing ? "UNAVAILABLE" : "NOT EVALUATED";
              } else if (streamMissing) {
                statusLabel = "UNAVAILABLE";
              } else if (hasCriticalOrHigh) {
                statusLabel = "DEGRADED";
              } else if (hasWarnOrLowOrInfo) {
                statusLabel = "WARNING";
              } else if (
                multisensorFeatureSummary &&
                validCount === 0 &&
                staleCount > 0 &&
                unavailOrInvalidCount === 0
              ) {
                statusLabel = "STALE";
              } else if (
                multisensorFeatureSummary &&
                validCount === 0 &&
                unavailOrInvalidCount > 0
              ) {
                statusLabel = "UNAVAILABLE";
              } else if (
                !multisensorFeatureSummary &&
                availabilityText === "Availability not provided"
              ) {
                statusLabel = "NOT EVALUATED";
              } else if (partialAvail) {
                statusLabel = "WARNING";
              } else {
                statusLabel = "NOMINAL";
              }

              const statusTone = statusToTone(statusLabel);

              return (
                <tr key={group.id} className="align-top hover:bg-[#131922]">
                  <td className="py-2.5 pr-3">
                    <div className="font-medium text-[#e6edf3]">{group.label}</div>
                    <div className="mt-0.5 flex items-center gap-1.5">
                      <span
                        className={`rounded border px-1.5 py-0.5 font-mono text-[9px] uppercase ${
                          group.isPhysicalIndependent
                            ? "border-[#284b36] bg-[#12241a] text-[#56d364]"
                            : group.id === "estimator"
                              ? "border-[#5a4218] bg-[#2a2110] text-[#e3b341]"
                              : "border-[#29435f] bg-[#132234] text-[#74a9d8]"
                        }`}
                      >
                        {group.roleLabel}
                      </span>
                    </div>
                    <div className="mt-1 text-[11px] text-[#6e7681]">{group.caveat}</div>
                  </td>

                  <td className="py-2.5 pr-3 whitespace-nowrap">
                    <StatusBadge tone={statusTone}>
                      <span className="inline-flex items-center gap-1">
                        {statusLabel === "NOMINAL" && <CheckCircle2 className="h-3 w-3" />}
                        {statusLabel === "WARNING" && <AlertTriangle className="h-3 w-3" />}
                        {statusLabel === "DEGRADED" && <ShieldAlert className="h-3 w-3" />}
                        {statusLabel === "STALE" && <Clock className="h-3 w-3" />}
                        {statusLabel === "UNAVAILABLE" && <Ban className="h-3 w-3" />}
                        {statusLabel === "NOT EVALUATED" && <MinusCircle className="h-3 w-3" />}
                        {statusLabel}
                      </span>
                    </StatusBadge>
                  </td>

                  <td className="py-2.5 pr-3 font-mono text-[11px] text-[#c9d1d9]">
                    {availabilityText}
                  </td>

                  <td className="py-2.5 pr-3 font-mono text-[11px]">
                    <span
                      title={freshness.tooltip}
                      className={`inline-flex items-center gap-1 ${
                        freshness.state === "fresh"
                          ? "text-[#c9d1d9]"
                          : freshness.state === "reference"
                            ? "text-[#74a9d8]"
                            : "text-[#8b949e]"
                      }`}
                    >
                      <span>{freshness.text}</span>
                      <Info className="h-3 w-3 shrink-0 opacity-70" />
                    </span>
                  </td>

                  <td className="py-2.5 pr-3 text-[11px] text-[#c9d1d9]">
                    {matchedEvents.length > 0 && (
                      <div className="mb-1 space-y-1">
                        {matchedEvents.slice(0, 3).map((ev) => (
                          <div key={ev.id} className="max-w-xs truncate" title={ev.explanation}>
                            <span className="font-mono text-[#e6edf3]">{ev.code}:</span>{" "}
                            {ev.explanation}
                          </div>
                        ))}
                        {matchedEvents.length > 3 && (
                          <div className="font-mono text-[10px] text-[#8b949e]">
                            +{matchedEvents.length - 3} more observation(s)
                          </div>
                        )}
                      </div>
                    )}
                    {metricSummaryLines.length > 0 ? (
                      <div className="space-y-0.5 font-mono text-[10px] text-[#8b949e]">
                        {metricSummaryLines.map((line, idx) => (
                          <div key={idx}>{line}</div>
                        ))}
                      </div>
                    ) : matchedEvents.length === 0 ? (
                      <span className="text-[#6e7681]">
                        {statusLabel === "NOT EVALUATED"
                          ? "M3.8 cross-sensor features not executed"
                          : statusLabel === "UNAVAILABLE"
                            ? "No valid telemetry available"
                            : "No anomalous signals flagged"}
                      </span>
                    ) : null}
                  </td>

                  <td className="py-2.5 pr-3">
                    {matchedEvents.length > 0 ? (
                      <div className="flex flex-wrap gap-1">
                        {matchedEvents.map((ev) => (
                          <button
                            key={ev.id}
                            type="button"
                            onClick={() => onSelectEvent?.(ev)}
                            className="rounded border border-[#242d3a] bg-[#0b0f14] px-1.5 py-0.5 font-mono text-[10px] text-[#74a9d8] hover:border-[#5b9bd5] hover:text-[#e6edf3]"
                            title={`${ev.code} (${ev.displaySeverity})`}
                          >
                            {ev.id}
                          </button>
                        ))}
                      </div>
                    ) : (
                      <span className="font-mono text-[11px] text-[#6e7681]">None</span>
                    )}
                  </td>

                  <td className="py-2.5 font-mono text-[11px] text-[#8b949e]">
                    {missingList.length > 0 ? (
                      <span className="text-[#e3b341]">{missingList.slice(0, 3).join(", ")}</span>
                    ) : (
                      "None detected"
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
