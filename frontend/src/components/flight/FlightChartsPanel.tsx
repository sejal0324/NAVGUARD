import { useMemo } from "react";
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

import { FlightTelemetrySample } from "../../api/flight";
import { ChartDecimationPoint, decimateSamplesForCharts } from "../../utils/flightReplay";

export interface ChartAnomalyMarker {
  id: string;
  code: string;
  relTimeS: number;
  color: string;
}

interface FlightChartsPanelProps {
  samples: readonly FlightTelemetrySample[];
  currentRelativeTimeS: number;
  onSeekRelativeTime: (relativeTimeS: number) => void;
  anomalyMarkers?: readonly ChartAnomalyMarker[];
}

function ChartCard({
  title,
  unit,
  available,
  unavailableMessage,
  children,
}: {
  title: string;
  unit: string;
  available: boolean;
  unavailableMessage: string;
  children: React.ReactNode;
}) {
  return (
    <div className="rounded border border-[#242d3a] bg-[#0f141b] p-3">
      <div className="mb-2 flex items-center justify-between">
        <h3 className="text-xs font-semibold text-[#e6edf3]">{title}</h3>
        <span className="font-mono text-[10px] text-[#8b949e]">{unit}</span>
      </div>
      {available ? (
        <div className="h-44 w-full">{children}</div>
      ) : (
        <div className="flex h-44 items-center justify-center rounded border border-dashed border-[#242d3a] bg-[#0b0f14] px-4 text-center font-mono text-[11px] text-[#8b949e]">
          {unavailableMessage}
        </div>
      )}
    </div>
  );
}

const TOOLTIP_STYLE = {
  backgroundColor: "#0b0f14",
  borderColor: "#242d3a",
  borderRadius: "4px",
  fontSize: "11px",
  fontFamily: "monospace",
  color: "#e6edf3",
};

export function FlightChartsPanel({
  samples,
  currentRelativeTimeS,
  onSeekRelativeTime,
  anomalyMarkers = [],
}: FlightChartsPanelProps) {
  const chartData = useMemo(() => decimateSamplesForCharts(samples, 900), [samples]);

  const hasAlt = useMemo(() => chartData.some((d) => d.altitudeM !== null), [chartData]);
  const hasSpeed = useMemo(() => chartData.some((d) => d.groundSpeedMps !== null), [chartData]);
  const hasAttitude = useMemo(
    () => chartData.some((d) => d.rollDeg !== null || d.pitchDeg !== null),
    [chartData],
  );
  const hasResidual = useMemo(
    () => chartData.some((d) => d.horizontalResidualM !== null),
    [chartData],
  );

  // Closest decimated X tick for Recharts ReferenceLine
  const markerX = useMemo(() => {
    if (chartData.length === 0) return 0;
    let best = chartData[0].relativeTimeS;
    let bestDist = Math.abs(best - currentRelativeTimeS);
    for (let i = 1; i < chartData.length; i += 1) {
      const dist = Math.abs(chartData[i].relativeTimeS - currentRelativeTimeS);
      if (dist < bestDist) {
        best = chartData[i].relativeTimeS;
        bestDist = dist;
      }
    }
    return best;
  }, [chartData, currentRelativeTimeS]);

  const snapChartX = useMemo(
    () => (relTimeS: number) => {
      if (chartData.length === 0) return relTimeS;
      let best = chartData[0].relativeTimeS;
      let bestDist = Math.abs(best - relTimeS);
      for (let i = 1; i < chartData.length; i += 1) {
        const dist = Math.abs(chartData[i].relativeTimeS - relTimeS);
        if (dist < bestDist) {
          best = chartData[i].relativeTimeS;
          bestDist = dist;
        }
      }
      return best;
    },
    [chartData],
  );

  const snappedAnomalyRefs = useMemo(
    () =>
      anomalyMarkers.map((m) => ({
        ...m,
        chartX: snapChartX(m.relTimeS),
      })),
    [anomalyMarkers, snapChartX],
  );

  const handleChartClick = (state: { activeLabel?: string | number } | null) => {
    if (!state || state.activeLabel === undefined) return;
    const t = Number(state.activeLabel);
    if (Number.isFinite(t)) {
      onSeekRelativeTime(t);
    }
  };

  return (
    <section aria-label="Synchronized flight telemetry charts" className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
          Synchronized Telemetry Time Series
        </h2>
        <span className="font-mono text-[11px] text-[#8b949e]">
          Click any trace or drag the timeline scrubber to seek replay · Marker:{" "}
          {currentRelativeTimeS.toFixed(2)}s
        </span>
      </div>

      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        {/* 1. Altitude (-Down) */}
        <ChartCard
          title="Local Altitude (-Down)"
          unit="meters"
          available={hasAlt}
          unavailableMessage="Altitude unavailable: LOCAL_POSITION_NED position_z_m not present."
        >
          <ResponsiveContainer width="100%" height={176}>
            <LineChart data={chartData} onClick={handleChartClick}>
              <CartesianGrid stroke="#1c2430" strokeDasharray="3 3" />
              <XAxis
                dataKey="relativeTimeS"
                tick={{ fill: "#8b949e", fontSize: 10 }}
                tickFormatter={(v: number) => `${v.toFixed(0)}s`}
              />
              <YAxis tick={{ fill: "#8b949e", fontSize: 10 }} width={42} />
              <Tooltip contentStyle={TOOLTIP_STYLE} />
              {snappedAnomalyRefs.map((m) => (
                <ReferenceLine
                  key={`alt-anom-${m.id}`}
                  x={m.chartX}
                  stroke={m.color}
                  strokeDasharray="3 3"
                  strokeOpacity={0.75}
                />
              ))}
              <ReferenceLine x={markerX} stroke="#e3b341" strokeWidth={1.5} />
              <Line
                type="monotone"
                dataKey="altitudeM"
                name="Altitude (m)"
                stroke="#56d364"
                dot={false}
                strokeWidth={1.6}
                isAnimationActive={false}
                connectNulls={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </ChartCard>

        {/* 2. Ground Speed */}
        <ChartCard
          title="Ground Speed"
          unit="m/s"
          available={hasSpeed}
          unavailableMessage="Ground speed unavailable: local/global horizontal velocity streams missing."
        >
          <ResponsiveContainer width="100%" height={176}>
            <LineChart data={chartData} onClick={handleChartClick}>
              <CartesianGrid stroke="#1c2430" strokeDasharray="3 3" />
              <XAxis
                dataKey="relativeTimeS"
                tick={{ fill: "#8b949e", fontSize: 10 }}
                tickFormatter={(v: number) => `${v.toFixed(0)}s`}
              />
              <YAxis tick={{ fill: "#8b949e", fontSize: 10 }} width={42} />
              <Tooltip contentStyle={TOOLTIP_STYLE} />
              {snappedAnomalyRefs.map((m) => (
                <ReferenceLine
                  key={`spd-anom-${m.id}`}
                  x={m.chartX}
                  stroke={m.color}
                  strokeDasharray="3 3"
                  strokeOpacity={0.75}
                />
              ))}
              <ReferenceLine x={markerX} stroke="#e3b341" strokeWidth={1.5} />
              <Line
                type="monotone"
                dataKey="groundSpeedMps"
                name="Speed (m/s)"
                stroke="#5b9bd5"
                dot={false}
                strokeWidth={1.6}
                isAnimationActive={false}
                connectNulls={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </ChartCard>

        {/* 3. Roll & Pitch */}
        <ChartCard
          title="Roll & Pitch"
          unit="degrees"
          available={hasAttitude}
          unavailableMessage="Attitude unavailable: ATTITUDE roll_rad / pitch_rad streams missing."
        >
          <ResponsiveContainer width="100%" height={176}>
            <LineChart data={chartData} onClick={handleChartClick}>
              <CartesianGrid stroke="#1c2430" strokeDasharray="3 3" />
              <XAxis
                dataKey="relativeTimeS"
                tick={{ fill: "#8b949e", fontSize: 10 }}
                tickFormatter={(v: number) => `${v.toFixed(0)}s`}
              />
              <YAxis tick={{ fill: "#8b949e", fontSize: 10 }} width={42} />
              <Tooltip contentStyle={TOOLTIP_STYLE} />
              <Legend wrapperStyle={{ fontSize: "10px", fontFamily: "monospace" }} />
              {snappedAnomalyRefs.map((m) => (
                <ReferenceLine
                  key={`att-anom-${m.id}`}
                  x={m.chartX}
                  stroke={m.color}
                  strokeDasharray="3 3"
                  strokeOpacity={0.75}
                />
              ))}
              <ReferenceLine x={markerX} stroke="#e3b341" strokeWidth={1.5} />
              <Line
                type="monotone"
                dataKey="rollDeg"
                name="Roll (°)"
                stroke="#74a9d8"
                dot={false}
                strokeWidth={1.5}
                isAnimationActive={false}
                connectNulls={false}
              />
              <Line
                type="monotone"
                dataKey="pitchDeg"
                name="Pitch (°)"
                stroke="#d29922"
                dot={false}
                strokeWidth={1.5}
                isAnimationActive={false}
                connectNulls={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </ChartCard>

        {/* 4. GPS vs Fused Horizontal Residual */}
        <ChartCard
          title="GPS vs Fused Horizontal Residual"
          unit="meters"
          available={hasResidual}
          unavailableMessage="Horizontal residual unavailable: requires valid GPS_RAW_INT and GLOBAL_POSITION_INT coordinates."
        >
          <ResponsiveContainer width="100%" height={176}>
            <LineChart data={chartData} onClick={handleChartClick}>
              <CartesianGrid stroke="#1c2430" strokeDasharray="3 3" />
              <XAxis
                dataKey="relativeTimeS"
                tick={{ fill: "#8b949e", fontSize: 10 }}
                tickFormatter={(v: number) => `${v.toFixed(0)}s`}
              />
              <YAxis tick={{ fill: "#8b949e", fontSize: 10 }} width={42} />
              <Tooltip contentStyle={TOOLTIP_STYLE} />
              {snappedAnomalyRefs.map((m) => (
                <ReferenceLine
                  key={`res-anom-${m.id}`}
                  x={m.chartX}
                  stroke={m.color}
                  strokeDasharray="3 3"
                  strokeOpacity={0.75}
                />
              ))}
              <ReferenceLine x={markerX} stroke="#e3b341" strokeWidth={1.5} />
              <Line
                type="monotone"
                dataKey="horizontalResidualM"
                name="Residual (m)"
                stroke="#f85149"
                dot={false}
                strokeWidth={1.6}
                isAnimationActive={false}
                connectNulls={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </ChartCard>
      </div>
    </section>
  );
}

export type { ChartDecimationPoint };
