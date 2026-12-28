/** Bounded sliding-window time-series charts for Live Monitoring telemetry. */

import { useMemo } from "react";
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { LiveConnectionState } from "../../api/live";
import { LiveChartPoint, MAX_LIVE_CHART_POINTS } from "../../utils/liveTelemetry";

interface LiveChartsPanelProps {
  points: readonly LiveChartPoint[];
  connectionState: LiveConnectionState;
  sessionId: string | null;
  maxPoints?: number;
}

const TOOLTIP_STYLE = {
  backgroundColor: "#0b0f14",
  borderColor: "#242d3a",
  borderRadius: "4px",
  fontSize: "11px",
  fontFamily: "monospace",
  color: "#e6edf3",
};

function LiveChartCard({
  title,
  unit,
  available,
  emptyMessage,
  children,
}: {
  title: string;
  unit: string;
  available: boolean;
  emptyMessage: string;
  children: React.ReactNode;
}) {
  return (
    <div className="rounded border border-[#242d3a] bg-[#0f141b] p-3">
      <div className="mb-2 flex items-center justify-between gap-2">
        <h3 className="text-xs font-semibold text-[#e6edf3]">{title}</h3>
        <span className="font-mono text-[10px] text-[#8b949e]">{unit}</span>
      </div>
      {available ? (
        <div className="h-44 w-full">{children}</div>
      ) : (
        <div className="flex h-44 items-center justify-center rounded border border-dashed border-[#242d3a] bg-[#0b0f14] px-4 text-center font-mono text-[11px] text-[#8b949e]">
          {emptyMessage}
        </div>
      )}
    </div>
  );
}

export function LiveChartsPanel({
  points,
  connectionState,
  sessionId,
  maxPoints = MAX_LIVE_CHART_POINTS,
}: LiveChartsPanelProps) {
  const data = useMemo(() => points.slice(-maxPoints), [points, maxPoints]);

  const timeBySeq = useMemo(() => {
    const map = new Map<number, string>();
    for (const p of data) {
      map.set(p.seq, p.timeLabel);
    }
    return map;
  }, [data]);

  const formatTick = (seq: number | string) => timeBySeq.get(Number(seq)) ?? `#${seq}`;

  const hasAlt = useMemo(
    () =>
      data.some(
        (d) =>
          d.relativeAltM !== null ||
          d.localAltUpM !== null ||
          d.gpsAltMslM !== null ||
          d.baroPressureAltM !== null,
      ),
    [data],
  );
  const hasAttitude = useMemo(
    () =>
      data.some(
        (d) => d.rollDeg !== null || d.pitchDeg !== null || d.yawDeg !== null,
      ),
    [data],
  );
  const hasAccel = useMemo(
    () =>
      data.some(
        (d) =>
          d.accelXMps2 !== null || d.accelYMps2 !== null || d.accelZMps2 !== null,
      ),
    [data],
  );
  const hasGyro = useMemo(
    () =>
      data.some(
        (d) => d.gyroXRads !== null || d.gyroYRads !== null || d.gyroZRads !== null,
      ),
    [data],
  );
  const hasNav = useMemo(
    () =>
      data.some(
        (d) =>
          d.gpsGroundSpeedMps !== null ||
          d.gposGroundSpeedMps !== null ||
          d.horizontalResidualM !== null,
      ),
    [data],
  );

  const firstTs = data[0]?.timeLabel ?? "N/A";
  const lastTs = data[data.length - 1]?.timeLabel ?? "N/A";
  const emptyReason =
    connectionState === "DISCONNECTED" || !sessionId
      ? "Session disconnected — bounded chart buffer cleared."
      : "Waiting for live telemetry stream data...";

  return (
    <section aria-label="Live telemetry time-series charts" className="space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-[#e6edf3]">
          Real-Time Telemetry Traces (Bounded Sliding Window)
        </h2>
        <div
          data-testid="live-chart-buffer-meta"
          className="font-mono text-[11px] text-[#8b949e]"
        >
          Buffer: {data.length} / {maxPoints} samples · Window: {firstTs} → {lastTs}
          {sessionId ? ` · Session ${sessionId}` : ""}
        </div>
      </div>

      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        {/* 1. Altitude */}
        <LiveChartCard
          title="Altitude Traces"
          unit="meters"
          available={hasAlt}
          emptyMessage={emptyReason}
        >
          <ResponsiveContainer width="100%" height={176}>
            <LineChart data={data}>
              <CartesianGrid stroke="#1c2430" strokeDasharray="3 3" />
              <XAxis
                dataKey="seq"
                tickFormatter={formatTick}
                tick={{ fill: "#8b949e", fontSize: 10 }}
                minTickGap={30}
              />
              <YAxis tick={{ fill: "#8b949e", fontSize: 10 }} width={48} />
              <Tooltip contentStyle={TOOLTIP_STYLE} labelFormatter={formatTick} />
              <Legend wrapperStyle={{ fontSize: "10px", fontFamily: "monospace" }} />
              <Line
                type="monotone"
                dataKey="relativeAltM"
                name="Rel Alt"
                stroke="#56d364"
                dot={false}
                strokeWidth={1.6}
                isAnimationActive={false}
                connectNulls={false}
              />
              <Line
                type="monotone"
                dataKey="localAltUpM"
                name="NED -Down"
                stroke="#5b9bd5"
                dot={false}
                strokeWidth={1.4}
                isAnimationActive={false}
                connectNulls={false}
              />
              <Line
                type="monotone"
                dataKey="baroPressureAltM"
                name="Baro Alt"
                stroke="#e3b341"
                dot={false}
                strokeWidth={1.3}
                isAnimationActive={false}
                connectNulls={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </LiveChartCard>

        {/* 2. Attitude */}
        <LiveChartCard
          title="Vehicle Attitude (Roll / Pitch / Yaw)"
          unit="degrees"
          available={hasAttitude}
          emptyMessage={emptyReason}
        >
          <ResponsiveContainer width="100%" height={176}>
            <LineChart data={data}>
              <CartesianGrid stroke="#1c2430" strokeDasharray="3 3" />
              <XAxis
                dataKey="seq"
                tickFormatter={formatTick}
                tick={{ fill: "#8b949e", fontSize: 10 }}
                minTickGap={30}
              />
              <YAxis tick={{ fill: "#8b949e", fontSize: 10 }} width={48} />
              <Tooltip contentStyle={TOOLTIP_STYLE} labelFormatter={formatTick} />
              <Legend wrapperStyle={{ fontSize: "10px", fontFamily: "monospace" }} />
              <Line
                type="monotone"
                dataKey="rollDeg"
                name="Roll °"
                stroke="#74a9d8"
                dot={false}
                strokeWidth={1.5}
                isAnimationActive={false}
                connectNulls={false}
              />
              <Line
                type="monotone"
                dataKey="pitchDeg"
                name="Pitch °"
                stroke="#56d364"
                dot={false}
                strokeWidth={1.5}
                isAnimationActive={false}
                connectNulls={false}
              />
              <Line
                type="monotone"
                dataKey="yawDeg"
                name="Yaw °"
                stroke="#e3b341"
                dot={false}
                strokeWidth={1.3}
                isAnimationActive={false}
                connectNulls={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </LiveChartCard>

        {/* 3. IMU Accelerometer */}
        <LiveChartCard
          title="IMU Specific Force (Accelerometer)"
          unit="m/s²"
          available={hasAccel}
          emptyMessage={emptyReason}
        >
          <ResponsiveContainer width="100%" height={176}>
            <LineChart data={data}>
              <CartesianGrid stroke="#1c2430" strokeDasharray="3 3" />
              <XAxis
                dataKey="seq"
                tickFormatter={formatTick}
                tick={{ fill: "#8b949e", fontSize: 10 }}
                minTickGap={30}
              />
              <YAxis tick={{ fill: "#8b949e", fontSize: 10 }} width={48} />
              <Tooltip contentStyle={TOOLTIP_STYLE} labelFormatter={formatTick} />
              <Legend wrapperStyle={{ fontSize: "10px", fontFamily: "monospace" }} />
              <Line
                type="monotone"
                dataKey="accelXMps2"
                name="Accel X"
                stroke="#74a9d8"
                dot={false}
                strokeWidth={1.4}
                isAnimationActive={false}
                connectNulls={false}
              />
              <Line
                type="monotone"
                dataKey="accelYMps2"
                name="Accel Y"
                stroke="#56d364"
                dot={false}
                strokeWidth={1.4}
                isAnimationActive={false}
                connectNulls={false}
              />
              <Line
                type="monotone"
                dataKey="accelZMps2"
                name="Accel Z"
                stroke="#ff7b72"
                dot={false}
                strokeWidth={1.4}
                isAnimationActive={false}
                connectNulls={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </LiveChartCard>

        {/* 4. IMU Gyroscope */}
        <LiveChartCard
          title="IMU Angular Velocity (Gyroscope)"
          unit="rad/s"
          available={hasGyro}
          emptyMessage={emptyReason}
        >
          <ResponsiveContainer width="100%" height={176}>
            <LineChart data={data}>
              <CartesianGrid stroke="#1c2430" strokeDasharray="3 3" />
              <XAxis
                dataKey="seq"
                tickFormatter={formatTick}
                tick={{ fill: "#8b949e", fontSize: 10 }}
                minTickGap={30}
              />
              <YAxis tick={{ fill: "#8b949e", fontSize: 10 }} width={48} />
              <Tooltip contentStyle={TOOLTIP_STYLE} labelFormatter={formatTick} />
              <Legend wrapperStyle={{ fontSize: "10px", fontFamily: "monospace" }} />
              <Line
                type="monotone"
                dataKey="gyroXRads"
                name="Gyro X"
                stroke="#74a9d8"
                dot={false}
                strokeWidth={1.4}
                isAnimationActive={false}
                connectNulls={false}
              />
              <Line
                type="monotone"
                dataKey="gyroYRads"
                name="Gyro Y"
                stroke="#56d364"
                dot={false}
                strokeWidth={1.4}
                isAnimationActive={false}
                connectNulls={false}
              />
              <Line
                type="monotone"
                dataKey="gyroZRads"
                name="Gyro Z"
                stroke="#e3b341"
                dot={false}
                strokeWidth={1.4}
                isAnimationActive={false}
                connectNulls={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </LiveChartCard>

        {/* 5. GPS & Fused Navigation Consistency */}
        <div className="lg:col-span-2">
          <LiveChartCard
            title="GPS & Fused Navigation Speed + Horizontal Residual"
            unit="m/s · meters"
            available={hasNav}
            emptyMessage={emptyReason}
          >
            <ResponsiveContainer width="100%" height={176}>
              <LineChart data={data}>
                <CartesianGrid stroke="#1c2430" strokeDasharray="3 3" />
                <XAxis
                  dataKey="seq"
                  tickFormatter={formatTick}
                  tick={{ fill: "#8b949e", fontSize: 10 }}
                  minTickGap={30}
                />
                <YAxis tick={{ fill: "#8b949e", fontSize: 10 }} width={48} />
                <Tooltip contentStyle={TOOLTIP_STYLE} labelFormatter={formatTick} />
                <Legend wrapperStyle={{ fontSize: "10px", fontFamily: "monospace" }} />
                <Line
                  type="monotone"
                  dataKey="gpsGroundSpeedMps"
                  name="GPS Speed (m/s)"
                  stroke="#74a9d8"
                  dot={false}
                  strokeWidth={1.5}
                  isAnimationActive={false}
                  connectNulls={false}
                />
                <Line
                  type="monotone"
                  dataKey="gposGroundSpeedMps"
                  name="Fused Speed (m/s)"
                  stroke="#56d364"
                  dot={false}
                  strokeWidth={1.5}
                  isAnimationActive={false}
                  connectNulls={false}
                />
                <Line
                  type="monotone"
                  dataKey="horizontalResidualM"
                  name="GPS-Fused Residual (m)"
                  stroke="#e3b341"
                  dot={false}
                  strokeWidth={1.6}
                  isAnimationActive={false}
                  connectNulls={false}
                />
              </LineChart>
            </ResponsiveContainer>
          </LiveChartCard>
        </div>
      </div>
    </section>
  );
}
