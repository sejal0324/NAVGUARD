import { FlightSummaryResponse, FlightTelemetrySample } from "../../api/flight";
import { radToDeg } from "../../utils/flightCoordinates";

interface TelemetryReadoutPanelProps {
  sample: FlightTelemetrySample | null;
  summary: FlightSummaryResponse | null;
}

function fmtNum(val: number | null | undefined, digits = 2, unit = ""): string {
  if (val === null || val === undefined || !Number.isFinite(val)) {
    return "N/A";
  }
  return `${val.toFixed(digits)}${unit ? ` ${unit}` : ""}`;
}

function fmtAngle(rad: number | null | undefined): string {
  if (rad === null || rad === undefined || !Number.isFinite(rad)) {
    return "N/A";
  }
  const deg = radToDeg(rad)!;
  return `${deg.toFixed(2)}° (${rad.toFixed(3)} rad)`;
}

function formatGpsFixType(fixType: number | null | undefined): string {
  if (fixType === null || fixType === undefined) return "N/A";
  const labels: Record<number, string> = {
    0: "No GPS (0)",
    1: "No Fix (1)",
    2: "2D Fix (2)",
    3: "3D Fix (3)",
    4: "DGPS (4)",
    5: "RTK Float (5)",
    6: "RTK Fixed (6)",
  };
  return labels[fixType] ?? `Type ${fixType}`;
}

function TelemetryRow({
  label,
  value,
  tone = "normal",
}: {
  label: string;
  value: string;
  tone?: "normal" | "muted" | "warn" | "good";
}) {
  const valueClass =
    value === "N/A" || tone === "muted"
      ? "text-[#6e7681]"
      : tone === "warn"
        ? "text-[#e3b341]"
        : tone === "good"
          ? "text-[#56d364]"
          : "text-[#e6edf3]";

  return (
    <div className="flex items-center justify-between gap-2 border-b border-[#1c2430] py-1.5 text-xs last:border-b-0">
      <span className="text-[#8b949e]">{label}</span>
      <span className={`font-mono tabular-nums ${valueClass}`}>{value}</span>
    </div>
  );
}

export function TelemetryReadoutPanel({ sample, summary }: TelemetryReadoutPanelProps) {
  const fixTone =
    sample?.gps_fix_type === null || sample?.gps_fix_type === undefined
      ? "muted"
      : sample.gps_fix_type >= 3
        ? "good"
        : "warn";

  const residualTone =
    sample?.horizontal_residual_m === null || sample?.horizontal_residual_m === undefined
      ? "muted"
      : sample.horizontal_residual_m >= 15.0
        ? "warn"
        : "normal";

  return (
    <aside
      aria-label="Live replay telemetry readout"
      className="flex h-full flex-col justify-between rounded border border-[#242d3a] bg-[#0f141b] p-3.5"
    >
      <div className="space-y-4">
        <div className="flex items-center justify-between border-b border-[#242d3a] pb-2">
          <div>
            <h2 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
              Frame Telemetry
            </h2>
            <p className="font-mono text-[10px] text-[#8b949e]">
              Recorded Host Clock: {summary?.alignment_clock ?? "N/A"}
            </p>
          </div>
          <span className="rounded border border-[#242d3a] bg-[#0d1117] px-2 py-0.5 font-mono text-[10px] text-[#74a9d8]">
            {sample ? `S${sample.session_id} #${sample.sample_index}` : "NO FRAME"}
          </span>
        </div>

        {/* Geodetic Position */}
        <div>
          <div className="mb-1 font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
            Fused Global Position (WGS-84)
          </div>
          <TelemetryRow label="Latitude" value={fmtNum(sample?.latitude_deg, 6, "°")} />
          <TelemetryRow label="Longitude" value={fmtNum(sample?.longitude_deg, 6, "°")} />
        </div>

        {/* Local NED & Altitude */}
        <div>
          <div className="mb-1 font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
            Local NED Frame (m)
          </div>
          <TelemetryRow label="North (X)" value={fmtNum(sample?.north_m, 3, "m")} />
          <TelemetryRow label="East (Y)" value={fmtNum(sample?.east_m, 3, "m")} />
          <TelemetryRow label="Down (Z)" value={fmtNum(sample?.down_m, 3, "m")} />
          <TelemetryRow
            label="Altitude (-Down)"
            value={fmtNum(sample?.altitude_m, 3, "m")}
            tone="normal"
          />
        </div>

        {/* Attitude */}
        <div>
          <div className="mb-1 font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
            ATTITUDE Orientation
          </div>
          <TelemetryRow label="Roll" value={fmtAngle(sample?.roll_rad)} />
          <TelemetryRow label="Pitch" value={fmtAngle(sample?.pitch_rad)} />
          <TelemetryRow label="Yaw" value={fmtAngle(sample?.yaw_rad)} />
        </div>

        {/* Speeds */}
        <div>
          <div className="mb-1 font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
            Velocity &amp; Kinematics
          </div>
          <TelemetryRow
            label="Ground Speed"
            value={fmtNum(sample?.ground_speed_mps, 2, "m/s")}
          />
          <TelemetryRow
            label="Vertical Speed (+Up)"
            value={fmtNum(sample?.vertical_speed_mps, 2, "m/s")}
          />
        </div>

        {/* GPS & Consistency */}
        <div>
          <div className="mb-1 font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
            GNSS &amp; Integrity
          </div>
          <TelemetryRow
            label="GPS Fix Type"
            value={formatGpsFixType(sample?.gps_fix_type)}
            tone={fixTone}
          />
          <TelemetryRow
            label="Satellites Visible"
            value={
              sample?.satellites_visible !== null && sample?.satellites_visible !== undefined
                ? String(sample.satellites_visible)
                : "N/A"
            }
          />
          <TelemetryRow
            label="GPS vs Fused Residual"
            value={fmtNum(sample?.horizontal_residual_m, 3, "m")}
            tone={residualTone}
          />
        </div>
      </div>

      <div className="mt-4 border-t border-[#242d3a] pt-2 font-mono text-[10px] text-[#6e7681]">
        Missing or unaligned fields explicitly display N/A; no zero-fill or inference.
      </div>
    </aside>
  );
}
