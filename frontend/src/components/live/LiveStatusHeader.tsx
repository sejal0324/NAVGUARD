/** Operational command bar, connection state, session identity, and timing telemetry header. */

import {
  AlertTriangle,
  Play,
  Radio,
  RefreshCw,
  ShieldCheck,
  Square,
  WifiOff,
} from "lucide-react";

import {
  LiveConnectionState,
  LiveServiceStatus,
  LiveTelemetrySnapshot,
} from "../../api/live";
import { LiveWebSocketStatus } from "../../hooks/useLiveTelemetry";
import {
  formatAgeMs,
  formatLandedState,
  formatMavAutopilot,
  formatMavType,
  formatPx4Mode,
  formatUtcShortTime,
} from "../../utils/liveTelemetry";
import { StatusBadge, StatusTone } from "../StatusBadge";

interface LiveStatusHeaderProps {
  status: LiveServiceStatus | null;
  snapshot: LiveTelemetrySnapshot | null;
  connectionState: LiveConnectionState;
  wsStatus: LiveWebSocketStatus;
  wsReconnectAttempt: number;
  wsError: string | null;
  previousSessionId: string | null;
  sessionRotatedCount: number;
  actionLoading: "start" | "stop" | null;
  actionError: string | null;
  onStart: () => void;
  onStop: () => void;
  onRefresh: () => void;
}

function connectionTone(state: LiveConnectionState): StatusTone {
  switch (state) {
    case "LIVE":
      return "healthy";
    case "STALE":
      return "warning";
    case "CONNECTING":
      return "info";
    case "DISCONNECTED":
    case "ERROR":
      return "critical";
    case "DISABLED":
    default:
      return "neutral";
  }
}

function wsTone(wsStatus: LiveWebSocketStatus): StatusTone {
  switch (wsStatus) {
    case "open":
      return "healthy";
    case "connecting":
    case "reconnecting":
      return "info";
    case "paused_hidden":
      return "warning";
    case "error":
      return "critical";
    case "idle":
    case "closed":
    default:
      return "neutral";
  }
}

function wsLabel(wsStatus: LiveWebSocketStatus, attempt: number): string {
  switch (wsStatus) {
    case "open":
      return "WS: OPEN";
    case "connecting":
      return "WS: CONNECTING";
    case "reconnecting":
      return `WS: RETRY #${attempt}`;
    case "paused_hidden":
      return "WS: TAB HIDDEN";
    case "error":
      return "WS: ERROR";
    case "closed":
      return "WS: CLOSED";
    case "idle":
    default:
      return "WS: IDLE";
  }
}

function MetaTile({
  label,
  value,
  subValue,
  tone = "normal",
  testId,
}: {
  label: string;
  value: string;
  subValue?: string;
  tone?: "normal" | "good" | "warn" | "bad" | "muted";
  testId?: string;
}) {
  const color =
    value === "N/A" || value === "NONE" || tone === "muted"
      ? "text-[#8b949e]"
      : tone === "good"
        ? "text-[#56d364]"
        : tone === "warn"
          ? "text-[#e3b341]"
          : tone === "bad"
            ? "text-[#ff7b72]"
            : "text-[#e6edf3]";

  return (
    <div className="rounded border border-[#1c2430] bg-[#0b0f14] px-3 py-2">
      <div className="font-mono text-[10px] uppercase tracking-wider text-[#8b949e]">
        {label}
      </div>
      <div
        data-testid={testId}
        className={`mt-0.5 truncate font-mono text-xs font-medium tabular-nums ${color}`}
        title={value}
      >
        {value}
      </div>
      {subValue && (
        <div className="mt-0.5 truncate font-mono text-[10px] text-[#6e7681]" title={subValue}>
          {subValue}
        </div>
      )}
    </div>
  );
}

export function LiveStatusHeader({
  status,
  snapshot,
  connectionState,
  wsStatus,
  wsReconnectAttempt,
  wsError,
  previousSessionId,
  sessionRotatedCount,
  actionLoading,
  actionError,
  onStart,
  onStop,
  onRefresh,
}: LiveStatusHeaderProps) {
  const enabled = status?.enabled ?? false;
  const receiverState = status?.receiver_state ?? "stopped";
  const isRunning = receiverState === "running";
  const sessionId = status?.session_id ?? snapshot?.session_id ?? null;

  const armed =
    connectionState === "LIVE" || connectionState === "STALE"
      ? snapshot?.vehicle.armed ?? null
      : null;
  const armedLabel = armed === null ? "N/A" : armed ? "ARMED" : "DISARMED";
  const armedTone = armed === null ? "muted" : armed ? "warn" : "good";

  const px4Mode =
    connectionState === "LIVE" || connectionState === "STALE"
      ? formatPx4Mode(snapshot?.vehicle.px4_main_mode, snapshot?.vehicle.px4_sub_mode)
      : "N/A";
  const landedLabel =
    connectionState === "LIVE" || connectionState === "STALE"
      ? formatLandedState(snapshot?.vehicle.landed_state)
      : "N/A";

  const srcSystem = status?.target_system ?? snapshot?.source.src_system ?? null;
  const srcComponent = status?.target_component ?? snapshot?.source.src_component ?? null;
  const identityLabel =
    srcSystem !== null && srcComponent !== null
      ? `SYS ${srcSystem} / COMP ${srcComponent}`
      : "N/A";

  const autopilotLabel =
    snapshot?.source.autopilot !== null && snapshot?.source.autopilot !== undefined
      ? formatMavAutopilot(snapshot.source.autopilot)
      : "N/A";
  const vehicleTypeLabel =
    snapshot?.source.vehicle_type !== null && snapshot?.source.vehicle_type !== undefined
      ? formatMavType(snapshot.source.vehicle_type)
      : "N/A";

  const hbAgeLabel = formatAgeMs(status?.heartbeat_age_ms);
  const telAgeLabel = formatAgeMs(status?.telemetry_age_ms);

  return (
    <section
      aria-label="Live telemetry connection and vehicle status"
      className="space-y-3 rounded border border-[#242d3a] bg-[#0f141b] p-4"
    >
      {/* Command Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#242d3a] pb-3">
        <div className="flex flex-wrap items-center gap-2">
          <Radio className="h-4 w-4 text-[#5b9bd5]" aria-hidden="true" />
          <h2 className="text-sm font-semibold tracking-tight text-[#e6edf3]">
            PX4 SITL Live Telemetry Monitor
          </h2>
          <StatusBadge tone={connectionTone(connectionState)}>
            <span data-testid="live-connection-state">{connectionState}</span>
          </StatusBadge>
          <StatusBadge tone={wsTone(wsStatus)}>
            <span data-testid="live-ws-status">{wsLabel(wsStatus, wsReconnectAttempt)}</span>
          </StatusBadge>
          <StatusBadge tone="neutral">
            RECEIVER: {receiverState.toUpperCase()}
          </StatusBadge>
          <StatusBadge tone="info">
            <ShieldCheck className="h-3 w-3" aria-hidden="true" />
            READ-ONLY · NO VEHICLE CONTROL
          </StatusBadge>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={onStart}
            disabled={!enabled || isRunning || actionLoading !== null}
            data-testid="live-start-button"
            className="inline-flex items-center gap-1.5 rounded border border-[#235634] bg-[#12261c] px-3 py-1.5 font-mono text-xs font-medium text-[#56d364] transition-colors hover:bg-[#193527] disabled:cursor-not-allowed disabled:border-[#242d3a] disabled:bg-[#141a22] disabled:text-[#6e7681]"
          >
            <Play className="h-3.5 w-3.5" aria-hidden="true" />
            {actionLoading === "start" ? "Starting..." : "Start Monitoring"}
          </button>

          <button
            type="button"
            onClick={onStop}
            disabled={!enabled || !isRunning || actionLoading !== null}
            data-testid="live-stop-button"
            className="inline-flex items-center gap-1.5 rounded border border-[#6e2426] bg-[#2a1315] px-3 py-1.5 font-mono text-xs font-medium text-[#ff7b72] transition-colors hover:bg-[#3a191c] disabled:cursor-not-allowed disabled:border-[#242d3a] disabled:bg-[#141a22] disabled:text-[#6e7681]"
          >
            <Square className="h-3.5 w-3.5" aria-hidden="true" />
            {actionLoading === "stop" ? "Stopping..." : "Stop Monitoring"}
          </button>

          <button
            type="button"
            onClick={onRefresh}
            disabled={actionLoading !== null}
            aria-label="Refresh live service status"
            className="inline-flex items-center gap-1.5 rounded border border-[#2c3544] bg-[#141a22] px-2.5 py-1.5 font-mono text-xs text-[#c9d1d9] hover:border-[#5b9bd5] hover:text-[#e6edf3] disabled:opacity-50"
          >
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            Refresh
          </button>
        </div>
      </div>

      {/* State & Safety Banners */}
      {status && !status.enabled && (
        <div
          role="status"
          className="rounded border border-[#2d4f73] bg-[#132234] px-3 py-2 font-mono text-xs text-[#74a9d8]"
        >
          Live MAVLink ingestion is disabled on the backend (
          <code className="text-[#e6edf3]">NAVGUARD_LIVE_MAVLINK_ENABLED=false</code>). Launch
          the backend with <code className="text-[#e6edf3]">NAVGUARD_LIVE_MAVLINK_ENABLED=true</code>{" "}
          and one Uvicorn worker to activate live monitoring.
        </div>
      )}

      {connectionState === "STALE" && (
        <div
          role="alert"
          data-testid="live-stale-banner"
          className="flex items-start gap-2 rounded border border-[#5e4716] bg-[#272010] px-3 py-2 font-mono text-xs text-[#e3b341]"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <div>
            <strong>STALE TELEMETRY WARNING:</strong> Heartbeat/telemetry age exceeded freshness
            threshold ({hbAgeLabel}). Displayed sensor values reflect the last received frame and
            are no longer fresh.
          </div>
        </div>
      )}

      {enabled && connectionState === "DISCONNECTED" && (
        <div
          role="status"
          data-testid="live-disconnected-banner"
          className="flex items-start gap-2 rounded border border-[#6e2426] bg-[#2a1315] px-3 py-2 font-mono text-xs text-[#ff7b72]"
        >
          <WifiOff className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <div>
            <strong>MAVLINK DISCONNECTED:</strong> Current-session live telemetry values have been
            cleared.{" "}
            {isRunning
              ? "Listening for PX4 SITL HEARTBEAT on UDP endpoint..."
              : "Click Start Monitoring to open the passive UDP receiver."}
          </div>
        </div>
      )}

      {sessionRotatedCount > 0 && previousSessionId && sessionId && (
        <div
          data-testid="live-session-rotated-banner"
          className="rounded border border-[#2d4f73] bg-[#132234] px-3 py-1.5 font-mono text-[11px] text-[#74a9d8]"
        >
          Session rotated ({sessionRotatedCount}×): previous session{" "}
          <span className="text-[#8b949e]">{previousSessionId}</span> cleared; active session is{" "}
          <span className="text-[#e6edf3]">{sessionId}</span>.
        </div>
      )}

      {(actionError || wsError || status?.last_error) && (
        <div
          role="alert"
          data-testid="live-error-banner"
          className="rounded border border-[#6e2426] bg-[#2a1315] px-3 py-2 font-mono text-xs text-[#ff7b72]"
        >
          {actionError && <div>Action error: {actionError}</div>}
          {status?.last_error && (
            <div>
              Receiver error ({status.last_error.code}): {status.last_error.message}
            </div>
          )}
          {wsError && <div>WebSocket notice: {wsError}</div>}
        </div>
      )}

      {/* Primary Telemetry & Session Metadata Strip */}
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
        <MetaTile
          label="Active Session ID"
          value={sessionId ?? "NONE"}
          subValue={
            status?.source_mode
              ? `${status.source_mode} · ${status.connection_str}`
              : undefined
          }
          tone={sessionId ? "normal" : "muted"}
          testId="live-session-id"
        />
        <MetaTile
          label="PX4 Target Identity"
          value={identityLabel}
          subValue={`HB received: ${status?.heartbeat_received ? "YES" : "NO"}`}
          tone={status?.heartbeat_received ? "good" : "muted"}
        />
        <MetaTile
          label="Autopilot / Vehicle"
          value={vehicleTypeLabel}
          subValue={autopilotLabel}
          tone={snapshot?.source.autopilot !== null && snapshot?.source.autopilot !== undefined ? "normal" : "muted"}
        />
        <MetaTile
          label="Armed / Flight Mode"
          value={`${armedLabel} · ${px4Mode}`}
          subValue={`Landed: ${landedLabel}`}
          tone={armedTone}
          testId="live-armed-state"
        />
        <MetaTile
          label="Reconnect / Reboot"
          value={
            status
              ? `Reconn ${status.reconnect_count} · Reboot ${status.reboot_count}`
              : "N/A"
          }
          subValue={
            status
              ? `Rx ${status.messages_received} · Ignored ${status.messages_ignored}`
              : undefined
          }
          tone={status ? "normal" : "muted"}
          testId="live-reconnect-reboot"
        />
        <MetaTile
          label="Freshness Ages"
          value={`HB ${hbAgeLabel} · Tel ${telAgeLabel}`}
          subValue={`Last msg: ${formatUtcShortTime(status?.last_message_utc)} · Pub #${snapshot?.seq ?? "—"}`}
          tone={
            connectionState === "LIVE"
              ? "good"
              : connectionState === "STALE"
                ? "warn"
                : "muted"
          }
          testId="live-ages"
        />
      </div>
    </section>
  );
}
