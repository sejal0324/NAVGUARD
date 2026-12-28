/** React hook managing read-only live PX4 REST controls and /api/v1/live/stream WebSocket lifecycle. */

import { useCallback, useEffect, useRef, useState } from "react";

import { ApiClientError } from "../api/client";
import {
  fetchLiveHistory,
  fetchLiveStatus,
  getLiveWebSocketUrl,
  LiveConnectionState,
  LiveErrorInfo,
  LiveServiceStatus,
  LiveTelemetrySnapshot,
  LiveWebSocketEnvelope,
  startLiveMonitoring,
  stopLiveMonitoring,
} from "../api/live";
import {
  appendBoundedChartPoint,
  LiveChartPoint,
  MAX_LIVE_CHART_POINTS,
  seedChartBufferFromHistory,
} from "../utils/liveTelemetry";

export type LiveWebSocketStatus =
  | "idle"
  | "connecting"
  | "open"
  | "reconnecting"
  | "paused_hidden"
  | "closed"
  | "error";

const RECONNECT_BACKOFF_MS: readonly number[] = [500, 1000, 2000, 4000, 8000, 15000];

function formatApiError(err: unknown): string {
  if (err instanceof ApiClientError) {
    return `${err.code}: ${err.message}`;
  }
  if (err instanceof Error) {
    return err.message;
  }
  return "Unknown error";
}

export interface UseLiveTelemetryOptions {
  maxChartPoints?: number;
  webSocketFactory?: (url: string) => WebSocket;
}

export interface UseLiveTelemetryResult {
  status: LiveServiceStatus | null;
  snapshot: LiveTelemetrySnapshot | null;
  chartPoints: readonly LiveChartPoint[];
  connectionState: LiveConnectionState;
  wsStatus: LiveWebSocketStatus;
  wsReconnectAttempt: number;
  wsError: string | null;
  previousSessionId: string | null;
  sessionRotatedCount: number;
  initialLoading: boolean;
  actionLoading: "start" | "stop" | null;
  actionError: string | null;
  tabVisible: boolean;
  start: () => Promise<void>;
  stop: () => Promise<void>;
  refreshStatus: () => Promise<void>;
  clearActionError: () => void;
}

export function useLiveTelemetry(
  options: UseLiveTelemetryOptions = {},
): UseLiveTelemetryResult {
  const maxChartPoints = options.maxChartPoints ?? MAX_LIVE_CHART_POINTS;
  const webSocketFactory = options.webSocketFactory;

  const [status, setStatus] = useState<LiveServiceStatus | null>(null);
  const [snapshot, setSnapshot] = useState<LiveTelemetrySnapshot | null>(null);
  const [chartPoints, setChartPoints] = useState<LiveChartPoint[]>([]);
  const [wsStatus, setWsStatus] = useState<LiveWebSocketStatus>("idle");
  const [wsReconnectAttempt, setWsReconnectAttempt] = useState(0);
  const [wsError, setWsError] = useState<string | null>(null);
  const [previousSessionId, setPreviousSessionId] = useState<string | null>(null);
  const [sessionRotatedCount, setSessionRotatedCount] = useState(0);
  const [initialLoading, setInitialLoading] = useState(true);
  const [actionLoading, setActionLoading] = useState<"start" | "stop" | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [tabVisible, setTabVisible] = useState<boolean>(() =>
    typeof document !== "undefined" ? document.visibilityState !== "hidden" : true,
  );

  const mountedRef = useRef(true);
  const wsRef = useRef<WebSocket | null>(null);
  const generationRef = useRef(0);
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const reconnectAttemptRef = useRef(0);
  const allowReconnectRef = useRef(true);
  const enabledRef = useRef<boolean | null>(null);
  const activeSessionIdRef = useRef<string | null>(null);
  const lastNonNullSessionIdRef = useRef<string | null>(null);
  const hiddenRef = useRef(
    typeof document !== "undefined" ? document.visibilityState === "hidden" : false,
  );

  const clearReconnectTimer = useCallback(() => {
    if (reconnectTimerRef.current !== null) {
      clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
  }, []);

  const closeCurrentSocket = useCallback(
    (code = 1000, reason = "Live monitoring cleanup") => {
      clearReconnectTimer();
      generationRef.current += 1;
      const ws = wsRef.current;
      wsRef.current = null;
      if (ws) {
        try {
          if (
            ws.readyState === WebSocket.OPEN ||
            ws.readyState === WebSocket.CONNECTING
          ) {
            ws.close(code, reason);
          }
        } catch {
          // Ignore close errors during teardown
        }
      }
    },
    [clearReconnectTimer],
  );

  const applySessionTransition = useCallback(
    (nextState: LiveConnectionState, nextSessionId: string | null) => {
      const prevSession = activeSessionIdRef.current;

      if (nextState === "DISCONNECTED" || nextState === "DISABLED") {
        if (prevSession !== null) {
          lastNonNullSessionIdRef.current = prevSession;
        }
        activeSessionIdRef.current = null;
        setSnapshot(null);
        setChartPoints([]);
        return;
      }

      if (nextState === "CONNECTING" && nextSessionId === null) {
        if (prevSession !== null) {
          lastNonNullSessionIdRef.current = prevSession;
        }
        activeSessionIdRef.current = null;
        setSnapshot(null);
        setChartPoints([]);
        return;
      }

      if (nextSessionId !== null && nextSessionId !== prevSession) {
        if (
          lastNonNullSessionIdRef.current !== null &&
          lastNonNullSessionIdRef.current !== nextSessionId
        ) {
          setPreviousSessionId(lastNonNullSessionIdRef.current);
          setSessionRotatedCount((c) => c + 1);
        } else if (prevSession !== null && prevSession !== nextSessionId) {
          setPreviousSessionId(prevSession);
          setSessionRotatedCount((c) => c + 1);
        }
        activeSessionIdRef.current = nextSessionId;
        lastNonNullSessionIdRef.current = nextSessionId;
        setChartPoints([]);
        setSnapshot((prevSnap) =>
          prevSnap && prevSnap.session_id === nextSessionId ? prevSnap : null,
        );
      }
    },
    [],
  );

  const handleEnvelope = useCallback(
    (envelope: LiveWebSocketEnvelope) => {
      if (!mountedRef.current) return;

      if (envelope.type === "error") {
        const errInfo: LiveErrorInfo | null | undefined = envelope.error;
        const msg = errInfo ? `${errInfo.code}: ${errInfo.message}` : "Live stream error";
        setWsError(msg);
        if (errInfo?.code === "LIVE_MAVLINK_DISABLED") {
          allowReconnectRef.current = false;
          enabledRef.current = false;
          setStatus((prev) =>
            prev
              ? { ...prev, enabled: false, connection_state: "DISABLED", session_id: null }
              : null,
          );
          applySessionTransition("DISABLED", null);
        }
        return;
      }

      if (envelope.type === "status" || envelope.type === "heartbeat") {
        const incomingStatus = envelope.status ?? null;
        const nextState = incomingStatus?.connection_state ?? envelope.connection_state;
        const nextSession = incomingStatus?.session_id ?? envelope.session_id ?? null;
        if (incomingStatus) {
          enabledRef.current = incomingStatus.enabled;
          setStatus(incomingStatus);
        } else {
          setStatus((prev) =>
            prev
              ? {
                  ...prev,
                  connection_state: nextState,
                  session_id: nextSession,
                }
              : prev,
          );
        }
        applySessionTransition(nextState, nextSession);
        if (nextState === "STALE") {
          setSnapshot((prev) => (prev ? { ...prev, connection_state: "STALE" } : prev));
        }
        return;
      }

      if (envelope.type === "connection_state") {
        const nextState = envelope.connection_state;
        const nextSession = envelope.session_id ?? null;
        applySessionTransition(nextState, nextSession);
        setStatus((prev) =>
          prev
            ? {
                ...prev,
                connection_state: nextState,
                session_id: nextSession,
                ...(envelope.reason === "receiver_stopped"
                  ? { receiver_state: "stopped" }
                  : {}),
                ...(nextState === "LIVE"
                  ? {
                      heartbeat_received: true,
                      heartbeat_fresh: true,
                    }
                  : nextState === "STALE"
                    ? {
                        heartbeat_fresh: false,
                      }
                    : nextState === "DISCONNECTED"
                      ? {
                          target_system: null,
                          target_component: null,
                          heartbeat_received: false,
                          heartbeat_fresh: false,
                          heartbeat_age_ms: null,
                          telemetry_age_ms: null,
                        }
                      : {}),
              }
            : prev,
        );
        if (nextState === "STALE") {
          setSnapshot((prev) => (prev ? { ...prev, connection_state: "STALE" } : prev));
        }
        return;
      }

      if (envelope.type === "telemetry_snapshot") {
        const snap = envelope.snapshot;
        if (!snap) return;

        const hbAgeMs =
          snap.freshness.last_heartbeat_mono_ns !== null
            ? Math.max(
                0,
                (snap.published_mono_ns - snap.freshness.last_heartbeat_mono_ns) / 1_000_000,
              )
            : null;
        const telAgeMs =
          snap.freshness.last_msg_mono_ns !== null
            ? Math.max(
                0,
                (snap.published_mono_ns - snap.freshness.last_msg_mono_ns) / 1_000_000,
              )
            : null;
        const hbReceived =
          snap.freshness.last_heartbeat_mono_ns !== null ||
          snap.connection_state === "LIVE" ||
          snap.connection_state === "STALE";

        applySessionTransition(snap.connection_state, snap.session_id);
        setStatus((prev) =>
          prev
            ? {
                ...prev,
                connection_state: snap.connection_state,
                session_id: snap.session_id,
                target_system: snap.source.src_system ?? prev.target_system,
                target_component: snap.source.src_component ?? prev.target_component,
                heartbeat_received:
                  snap.connection_state === "DISCONNECTED" ? false : hbReceived,
                heartbeat_fresh:
                  snap.connection_state === "LIVE" && !snap.freshness.is_stale,
                heartbeat_age_ms:
                  snap.connection_state === "DISCONNECTED"
                    ? null
                    : hbAgeMs ?? prev.heartbeat_age_ms,
                telemetry_age_ms:
                  snap.connection_state === "DISCONNECTED"
                    ? null
                    : telAgeMs ?? prev.telemetry_age_ms,
                last_message_utc: snap.freshness.last_msg_utc ?? prev.last_message_utc,
                snapshots_published: Math.max(prev.snapshots_published, snap.seq),
              }
            : prev,
        );

        if (snap.connection_state === "DISCONNECTED" || !snap.session_id) {
          setSnapshot(null);
          setChartPoints([]);
          return;
        }

        setSnapshot(snap);
        setChartPoints((prev) => appendBoundedChartPoint(prev, snap, maxChartPoints));
      }
    },
    [applySessionTransition, maxChartPoints],
  );

  const backfillHistoryIfActive = useCallback(
    async (sessionId: string | null, state: LiveConnectionState) => {
      if (!sessionId || (state !== "LIVE" && state !== "STALE")) {
        return;
      }
      try {
        const history = await fetchLiveHistory({
          limit: maxChartPoints,
          currentSessionOnly: true,
        });
        if (!mountedRef.current) return;
        if (activeSessionIdRef.current !== sessionId) return;
        const seeded = seedChartBufferFromHistory(
          history.samples,
          sessionId,
          maxChartPoints,
        );
        if (seeded.length > 0) {
          setChartPoints((prev) => {
            if (prev.length === 0 || prev[0].sessionId !== sessionId) {
              return seeded;
            }
            let merged = seeded;
            for (const p of prev) {
              if (!merged.some((m) => m.seq === p.seq)) {
                merged = [...merged, p];
              }
            }
            merged.sort((a, b) => a.seq - b.seq);
            return merged.length > maxChartPoints
              ? merged.slice(merged.length - maxChartPoints)
              : merged;
          });
        }
      } catch {
        // Non-fatal: WebSocket stream still supplies live snapshots
      }
    },
    [maxChartPoints],
  );

  const connectWebSocketRef = useRef<() => void>(() => {});

  const scheduleReconnect = useCallback(() => {
    if (!mountedRef.current || !allowReconnectRef.current) {
      return;
    }
    if (enabledRef.current === false) {
      setWsStatus("closed");
      return;
    }
    if (hiddenRef.current) {
      setWsStatus("paused_hidden");
      return;
    }
    clearReconnectTimer();
    const attempt = reconnectAttemptRef.current;
    const delayMs =
      RECONNECT_BACKOFF_MS[Math.min(attempt, RECONNECT_BACKOFF_MS.length - 1)];
    reconnectAttemptRef.current = attempt + 1;
    setWsReconnectAttempt(reconnectAttemptRef.current);
    setWsStatus("reconnecting");
    reconnectTimerRef.current = setTimeout(() => {
      reconnectTimerRef.current = null;
      if (mountedRef.current && allowReconnectRef.current && !hiddenRef.current) {
        connectWebSocketRef.current();
      }
    }, delayMs);
  }, [clearReconnectTimer]);

  const connectWebSocket = useCallback(() => {
    if (!mountedRef.current || !allowReconnectRef.current) {
      return;
    }
    if (enabledRef.current === false) {
      setWsStatus("closed");
      return;
    }
    const existing = wsRef.current;
    if (
      existing &&
      (existing.readyState === WebSocket.OPEN ||
        existing.readyState === WebSocket.CONNECTING)
    ) {
      return;
    }

    clearReconnectTimer();
    const gen = ++generationRef.current;
    const url = getLiveWebSocketUrl();
    setWsStatus(reconnectAttemptRef.current > 0 ? "reconnecting" : "connecting");

    let ws: WebSocket;
    try {
      ws = webSocketFactory ? webSocketFactory(url) : new WebSocket(url);
    } catch (err) {
      setWsError(formatApiError(err));
      setWsStatus("error");
      scheduleReconnect();
      return;
    }

    wsRef.current = ws;

    ws.onopen = () => {
      if (!mountedRef.current || generationRef.current !== gen) {
        try {
          ws.close(1000, "Stale socket connection");
        } catch {
          // Ignore
        }
        return;
      }
      reconnectAttemptRef.current = 0;
      setWsReconnectAttempt(0);
      setWsError(null);
      setWsStatus("open");
    };

    ws.onmessage = (event: MessageEvent) => {
      if (!mountedRef.current || generationRef.current !== gen) return;
      try {
        const parsed = JSON.parse(String(event.data)) as LiveWebSocketEnvelope;
        handleEnvelope(parsed);
      } catch {
        setWsError("Received malformed WebSocket telemetry frame.");
      }
    };

    ws.onerror = () => {
      if (!mountedRef.current || generationRef.current !== gen) return;
      setWsError("WebSocket transport error.");
      setWsStatus("error");
    };

    ws.onclose = (event: CloseEvent) => {
      if (wsRef.current === ws) {
        wsRef.current = null;
      }
      if (!mountedRef.current || generationRef.current !== gen) {
        return;
      }
      // 1008 = policy violation (live disabled); do not spin reconnect loops
      if (event.code === 1008 || !allowReconnectRef.current || enabledRef.current === false) {
        setWsStatus("closed");
        return;
      }
      scheduleReconnect();
    };
  }, [clearReconnectTimer, handleEnvelope, scheduleReconnect, webSocketFactory]);

  connectWebSocketRef.current = connectWebSocket;

  const refreshStatus = useCallback(async () => {
    try {
      const nextStatus = await fetchLiveStatus();
      if (!mountedRef.current) return;
      enabledRef.current = nextStatus.enabled;
      setStatus(nextStatus);
      applySessionTransition(nextStatus.connection_state, nextStatus.session_id);
      if (nextStatus.enabled) {
        allowReconnectRef.current = true;
        connectWebSocket();
        void backfillHistoryIfActive(nextStatus.session_id, nextStatus.connection_state);
      } else {
        allowReconnectRef.current = false;
        closeCurrentSocket(1000, "Live telemetry disabled");
        setWsStatus("closed");
      }
    } catch (err) {
      if (!mountedRef.current) return;
      setWsError(formatApiError(err));
    } finally {
      if (mountedRef.current) {
        setInitialLoading(false);
      }
    }
  }, [applySessionTransition, backfillHistoryIfActive, closeCurrentSocket, connectWebSocket]);

  useEffect(() => {
    mountedRef.current = true;
    allowReconnectRef.current = true;
    void refreshStatus();

    return () => {
      mountedRef.current = false;
      allowReconnectRef.current = false;
      closeCurrentSocket(1000, "LiveMonitoringPage unmounted");
    };
  }, [closeCurrentSocket, refreshStatus]);

  useEffect(() => {
    if (typeof document === "undefined") {
      return undefined;
    }
    const onVisibilityChange = () => {
      const hidden = document.visibilityState === "hidden";
      hiddenRef.current = hidden;
      if (!mountedRef.current) return;
      setTabVisible(!hidden);

      if (hidden) {
        clearReconnectTimer();
        if (
          !wsRef.current ||
          wsRef.current.readyState === WebSocket.CLOSED ||
          wsRef.current.readyState === WebSocket.CLOSING
        ) {
          setWsStatus("paused_hidden");
        }
        return;
      }

      // Tab returned to foreground: resync backend status + history and ensure WS is live
      void refreshStatus();
    };

    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [clearReconnectTimer, refreshStatus]);

  const start = useCallback(async () => {
    setActionLoading("start");
    setActionError(null);
    try {
      const nextStatus = await startLiveMonitoring();
      if (!mountedRef.current) return;
      enabledRef.current = nextStatus.enabled;
      allowReconnectRef.current = nextStatus.enabled;
      setStatus(nextStatus);
      applySessionTransition(nextStatus.connection_state, nextStatus.session_id);
      if (nextStatus.enabled) {
        reconnectAttemptRef.current = 0;
        setWsReconnectAttempt(0);
        connectWebSocket();
      }
    } catch (err) {
      if (!mountedRef.current) return;
      setActionError(formatApiError(err));
      try {
        const currentStatus = await fetchLiveStatus();
        if (mountedRef.current) {
          setStatus(currentStatus);
        }
      } catch {
        // Keep primary actionError
      }
    } finally {
      if (mountedRef.current) {
        setActionLoading(null);
      }
    }
  }, [applySessionTransition, connectWebSocket]);

  const stop = useCallback(async () => {
    setActionLoading("stop");
    setActionError(null);
    try {
      const nextStatus = await stopLiveMonitoring();
      if (!mountedRef.current) return;
      setStatus(nextStatus);
      applySessionTransition(nextStatus.connection_state, nextStatus.session_id);
    } catch (err) {
      if (!mountedRef.current) return;
      setActionError(formatApiError(err));
    } finally {
      if (mountedRef.current) {
        setActionLoading(null);
      }
    }
  }, [applySessionTransition]);

  const clearActionError = useCallback(() => {
    setActionError(null);
  }, []);

  const connectionState: LiveConnectionState = status?.connection_state ?? "DISCONNECTED";

  return {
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
    tabVisible,
    start,
    stop,
    refreshStatus,
    clearActionError,
  };
}
