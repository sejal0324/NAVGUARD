import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { NavigationAnalysisResultPayload } from "../api/datasets";
import { StatusBadge } from "./StatusBadge";

export function TelemetryPreviewCard({
  datasetId,
  navigationResult,
}: {
  datasetId: string | null;
  navigationResult: NavigationAnalysisResultPayload | null;
}) {
  const rows = navigationResult?.series_rows ?? [];
  const chartData = rows
    .filter(
      (r) =>
        typeof r.horizontal_residual_m === "number" &&
        Number.isFinite(r.horizontal_residual_m),
    )
    .map((r, idx) => ({
      sampleIndex: r.ref_row_index ?? idx,
      residualM: Number(r.horizontal_residual_m!.toFixed(3)),
      clockSec:
        typeof r.alignment_clock_ns === "number"
          ? Number((r.alignment_clock_ns / 1e9).toFixed(2))
          : idx,
    }));

  return (
    <section className="rounded border border-[#242d3a] bg-[#0f141b] p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-[#1c2430] pb-2.5">
        <div>
          <h2 className="text-sm font-semibold text-[#e6edf3]">
            Telemetry Preview — GPS vs. Fused Horizontal Residual
          </h2>
          <p className="text-xs text-[#8b949e]">
            Rendered only from real completed M3.3 navigation analysis series rows.
          </p>
        </div>
        {navigationResult && (
          <StatusBadge tone="info">
            {chartData.length} / {navigationResult.series_total_rows} ROWS
          </StatusBadge>
        )}
      </div>

      {!datasetId ? (
        <div className="rounded border border-dashed border-[#242d3a] bg-[#0b0f14] px-4 py-8 text-center">
          <p className="font-mono text-xs text-[#8b949e]">
            NO DATASET SELECTED — Select a dataset above and run Navigation Analysis to preview real residual traces.
          </p>
        </div>
      ) : chartData.length === 0 ? (
        <div className="rounded border border-dashed border-[#242d3a] bg-[#0b0f14] px-4 py-8 text-center">
          <p className="font-mono text-xs text-[#8b949e]">
            No navigation telemetry preview is loaded for{" "}
            <span className="text-[#c9d1d9]">{datasetId}</span>. Run{" "}
            <span className="text-[#74a9d8]">Navigation Analysis</span> from the
            shortcuts panel to load real residual telemetry.
          </p>
        </div>
      ) : (
        <div className="h-56 w-full" data-testid="telemetry-preview-chart">
          <ResponsiveContainer width="100%" height={224}>
            <LineChart data={chartData} margin={{ top: 8, right: 16, left: 0, bottom: 4 }}>
              <CartesianGrid stroke="#1e2733" strokeDasharray="3 3" />
              <XAxis
                dataKey="clockSec"
                stroke="#8b949e"
                tick={{ fontSize: 11, fill: "#8b949e" }}
                unit="s"
              />
              <YAxis
                stroke="#8b949e"
                tick={{ fontSize: 11, fill: "#8b949e" }}
                unit="m"
                width={52}
              />
              <Tooltip
                contentStyle={{
                  backgroundColor: "#0f141b",
                  borderColor: "#2c3544",
                  fontSize: "12px",
                  fontFamily: "monospace",
                }}
              />
              <Line
                type="monotone"
                dataKey="residualM"
                name="horizontal_residual_m"
                stroke="#5b9bd5"
                strokeWidth={1.75}
                dot={false}
                isAnimationActive={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </div>
      )}
    </section>
  );
}
