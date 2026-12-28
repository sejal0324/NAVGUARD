/** Dedicated Live Monitoring page connected to read-only FastAPI live MAVLink REST & WebSocket APIs. */

import { LiveChartsPanel } from "../components/live/LiveChartsPanel";
import { LiveStatusHeader } from "../components/live/LiveStatusHeader";
import { LiveTelemetryGrid } from "../components/live/LiveTelemetryGrid";
import { useLiveTelemetry, UseLiveTelemetryOptions } from "../hooks/useLiveTelemetry";
import { MAX_LIVE_CHART_POINTS } from "../utils/liveTelemetry";

export function LiveMonitoringPage(props: UseLiveTelemetryOptions = {}) {
  const maxChartPoints = props.maxChartPoints ?? MAX_LIVE_CHART_POINTS;
  const {
    status,
    snapshot,
    chartPoints,
    connectionState,
    wsStatus,
    wsReconnectAttempt,
    wsError,
    previousSessionId,
    sessionRotatedCount,
    initialLoading,
    actionLoading,
    actionError,
    start,
    stop,
    refreshStatus,
  } = useLiveTelemetry({
    maxChartPoints,
    webSocketFactory: props.webSocketFactory,
  });

  if (initialLoading && !status) {
    return (
      <div className="rounded border border-[#242d3a] bg-[#0f141b] p-6 text-center font-mono text-xs text-[#74a9d8]">
        Connecting to NAVGUARD live telemetry service...
      </div>
    );
  }

  const activeSessionId = status?.session_id ?? snapshot?.session_id ?? null;

  return (
    <div className="space-y-4">
      <LiveStatusHeader
        status={status}
        snapshot={snapshot}
        connectionState={connectionState}
        wsStatus={wsStatus}
        wsReconnectAttempt={wsReconnectAttempt}
        wsError={wsError}
        previousSessionId={previousSessionId}
        sessionRotatedCount={sessionRotatedCount}
        actionLoading={actionLoading}
        actionError={actionError}
        onStart={() => void start()}
        onStop={() => void stop()}
        onRefresh={() => void refreshStatus()}
      />

      <LiveTelemetryGrid snapshot={snapshot} connectionState={connectionState} />

      <LiveChartsPanel
        points={chartPoints}
        connectionState={connectionState}
        sessionId={activeSessionId}
        maxPoints={maxChartPoints}
      />

      <footer className="rounded border border-[#1c2430] bg-[#0f141b] px-3.5 py-2 font-mono text-[10px] text-[#6e7681]">
        LIVE MONITORING SCOPE: Strictly read-only passive MAVLink UDP ingestion. Missing or
        unobserved fields remain N/A without zero-imputation; onboard EKF2 outputs reflect
        coupled autopilot state estimates rather than independent physical sensors. Historical
        CSV datasets and batch M3.4.1 / M3.8 detectors remain isolated.
      </footer>
    </div>
  );
}
