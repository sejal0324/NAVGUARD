# NAVGUARD Phase L2 — Live Telemetry API & WebSocket Streaming

**Status:** Phase L2 Implemented & Mock-Verified (`NAVGUARD_LIVE_MAVLINK_ENABLED=false` by default)  
**Scope:** Strictly read-only FastAPI REST and WebSocket endpoints over the Phase L1 PX4 SITL MAVLink ingestion service (`udpin:0.0.0.0:14540`).

---

## 1. Read-Only Safety Boundary

NAVGUARD Live Monitoring is **strictly passive and read-only**:

- `MavlinkLiveReceiver` ([backend/live/receiver.py](file:///home/sejal/NAVGUARD/backend/live/receiver.py)) only calls `recv_match(...)` and `close()` on the MAVLink connection and never accesses `conn.mav` or any transmission methods.
- `LiveMavlinkConfig` ([backend/live/config.py](file:///home/sejal/NAVGUARD/backend/live/config.py)) enforces `read_only=True` and restricts endpoints to passive/read prefixes (`udpin:`, `udp:`, `tcp:`, `tcpin:`), rejecting `udpout:` links.
- No ARM/DISARM, TAKEOFF/LAND, mission upload/modification, parameter writes (`PARAM_SET`), flight-mode changes, RC overrides, or actuator commands exist anywhere in `backend/live/` or `backend/routers/live.py`.
- `telemetry_collector.py`, `mission_runner.py`, `telemetry_analysis/`, and historical CSV datasets under `data/` remain completely isolated and unmodified.

---

## 2. Deployment Requirements & Port `14540` Ownership

### Single-Worker Deployment Requirement
The live service uses an in-process singleton receiver (`app.state.live_service`), an in-process ring buffer (`collections.deque`), and per-subscriber `asyncio.Queue` instances. Multiple Uvicorn workers (`--workers > 1`) **are unsupported**: multiple worker processes cannot share `app.state` buffers or bind `udpin:0.0.0.0:14540` simultaneously.

Run with a single worker (`--workers 1`):

```bash
NAVGUARD_LIVE_MAVLINK_ENABLED=true .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1
```

### Port `14540` Ownership & Conflict with `telemetry_collector.py`
PX4 SITL (`px4-rc.mavlink`, `px4_instance=0`) pushes `onboard` mode streams (`-u 14580 -m onboard -o 14540`) to UDP port `14540` while binding the GCS interface separately on `18570`:

- **Coexistence with `mission_runner.py`:** `mission_runner.py` uses `udpout:127.0.0.1:18570`, which does not conflict with passive live monitoring on `udpin:0.0.0.0:14540`.
- **Conflict with `telemetry_collector.py`:** Both `telemetry_collector.py` and the FastAPI live receiver bind `udpin:0.0.0.0:14540`. They cannot run simultaneously against the same `14540` stream. If another process already holds port `14540`, `POST /api/v1/live/start` returns HTTP `409 Conflict` (`LIVE_PORT_IN_USE`), and `GET /api/v1/live/status` reports `receiver_state: "error"` and `connection_state: "ERROR"`.

---

## 3. Configuration Variables

Live telemetry is **disabled by default**. Set `NAVGUARD_LIVE_MAVLINK_ENABLED=true` to opt in.

| Variable | Default | Description |
|---|---|---|
| `NAVGUARD_LIVE_MAVLINK_ENABLED` | `false` | Master opt-in flag (`POST /start`, `/snapshot`, `/history`, and WS `/stream` reject with `LIVE_MAVLINK_DISABLED` when `false`). |
| `NAVGUARD_LIVE_AUTO_START` | `false` | If `true` and enabled, starts the receiver during FastAPI lifespan startup. |
| `NAVGUARD_LIVE_CONNECTION` | `udpin:0.0.0.0:14540` | Passive MAVLink endpoint (`udpin:`, `udp:`, `tcp:`, `tcpin:`). |
| `NAVGUARD_LIVE_PUBLISH_HZ` | `10.0` | Snapshot publication frequency (`[0.5, 50.0]` Hz). |
| `NAVGUARD_LIVE_STALE_WARN_S` | `2.0` | Heartbeat/stream age threshold before `STALE` state. |
| `NAVGUARD_LIVE_STALE_DISCONNECT_S` | `5.0` | Heartbeat silence threshold before `DISCONNECTED` reset. |
| `NAVGUARD_LIVE_RING_BUFFER_SIZE` | `3000` | Bounded snapshot history capacity (`collections.deque`). |
| `NAVGUARD_LIVE_MAX_HISTORY_LIMIT` | `500` | Hard maximum items returned by `GET /api/v1/live/history`. |
| `NAVGUARD_LIVE_WS_CLIENT_QUEUE_SIZE` | `32` | Bounded per-WebSocket queue size (oldest-drop coalescing when full). |
| `NAVGUARD_LIVE_MAX_WS_CLIENTS` | `16` | Maximum concurrent WebSocket subscribers (`1013` close when exceeded). |
| `NAVGUARD_LIVE_WS_HEARTBEAT_INTERVAL_S` | `1.0` | Periodic `heartbeat` frame interval when no telemetry arrives. |
| `NAVGUARD_LIVE_WS_SEND_TIMEOUT_S` | `2.0` | Timeout for WebSocket `send_text` before dropping dead clients. |
| `NAVGUARD_LIVE_SESSION_DIR` | `<tempdir>/navguard_live_sessions` | Isolated directory validated to stay outside `data/`. |

---

## 4. Receiver Lifecycle

```text
  [DISABLED]  (enabled=false)
       │
       ▼ (enabled=true)
  [DISCONNECTED] ──POST /start──▶ [CONNECTING] ──PX4 HEARTBEAT──▶ [LIVE]
       ▲                              │                            │
       │                              │ EADDRINUSE                 │ hb age > stale_warn_s
       │                              ▼                            ▼
       │                           [ERROR]                       [STALE]
       │                                                           │
       └─────── POST /stop OR hb age > stale_disconnect_s ─────────┘
```

- **Session Identity Lifecycle (L2.2):**
  - `session_id` is `null` while `DISABLED`, `DISCONNECTED`, or `CONNECTING` (before PX4 `HEARTBEAT` acquisition).
  - Initial successful PX4 `HEARTBEAT` acquisition creates a new `session_id` (and status & snapshot endpoints agree on it).
  - Normal heartbeats and high-rate telemetry never rotate `session_id`.
  - Temporary `STALE` recovery (`LIVE -> STALE -> LIVE` without reaching `DISCONNECTED`) preserves the active `session_id`.
  - Confirmed disconnect (`LIVE/STALE -> DISCONNECTED`) or explicit `POST /stop` clears `session_id` to `null` and resets telemetry fields so old-session samples are not presented as active-session state.
  - Reacquisition after `DISCONNECTED` or after `POST /stop` -> `POST /start` generates a brand-new `session_id`.
- **PX4 Reboot Detection:** If onboard `time_boot_ms` or `boot_us` drops (`clock_reboot_drop_ms = 1000`), `LiveVehicleStateAggregator` clears stale vehicle state, increments `reboot_count`, rotates `session_id` immediately without stopping the socket, and notifies WebSocket subscribers with `connection_state` (`reason="px4_reboot"`).
- **Shutdown:** FastAPI `_lifespan` calls `live_service.shutdown()` on app exit, closing the UDP socket, joining the receiver thread, and sending a `server_shutdown` notice before closing active WebSockets (`1001`).

---

## 5. REST Endpoints (`/api/v1/live`)

### `GET /api/v1/live/status`
Always available (even when disabled); never exposes internal filesystem paths or secrets.

Example (`200 OK`):
```json
{
  "enabled": true,
  "read_only": true,
  "receiver_state": "running",
  "connection_state": "LIVE",
  "connection_str": "udpin:0.0.0.0:14540",
  "source_mode": "px4_sitl",
  "session_id": "live-20261209T132500Z-a1b2c3d4",
  "target_system": 1,
  "target_component": 1,
  "heartbeat_received": true,
  "heartbeat_fresh": true,
  "heartbeat_age_ms": 142.5,
  "last_message_utc": "2026-12-09T07:55:00.123456+00:00",
  "telemetry_age_ms": 12.4,
  "messages_received": 1480,
  "messages_ignored": 2,
  "snapshots_published": 54,
  "reboot_count": 0,
  "reconnect_count": 0,
  "active_subscribers": 1,
  "ring_buffer_size": 54,
  "ring_buffer_capacity": 3000,
  "dropped_frames_total": 0,
  "last_error": null,
  "started_at_utc": "2026-12-09T07:54:54.000000+00:00",
  "last_heartbeat_utc": "2026-12-09T07:55:00.000000+00:00"
}
```

### `POST /api/v1/live/start`
Starts the single passive receiver. Idempotent when already running.
- `200 OK`: Returns `LiveServiceStatus`.
- `409 Conflict` (`LIVE_PORT_IN_USE`): Port `14540` is already bound (e.g., by `telemetry_collector.py`).
- `501 Not Implemented` (`LIVE_MAVLINK_DISABLED`): Live telemetry is disabled.

### `POST /api/v1/live/stop`
Stops the receiver thread, closes the UDP socket, stops broadcaster activity, and pushes a `DISCONNECTED` (`reason: "receiver_stopped"`) notification to WebSocket subscribers. Idempotent when already stopped or disabled (`200 OK`, `LiveServiceStatus`).

### `GET /api/v1/live/snapshot`
Returns the latest `LiveTelemetrySnapshot` (`schema: "navguard.live.v1"`). Missing or sentinel values (`255`, `65535`, `-1`, `NaN`) remain `null` and are never zero-imputed.
- `404 Not Found` (`LIVE_SNAPSHOT_UNAVAILABLE`): No snapshot has been produced yet.
- `501 Not Implemented` (`LIVE_MAVLINK_DISABLED`): Live telemetry is disabled.

Example (`200 OK`, truncated):
```json
{
  "schema": "navguard.live.v1",
  "seq": 54,
  "session_id": "live-20261209T132500Z-a1b2c3d4",
  "connection_state": "LIVE",
  "read_only": true,
  "published_at_utc": "2026-12-09T07:55:00.123456+00:00",
  "published_mono_ns": 123456789000,
  "source": { "src_system": 1, "src_component": 1, "autopilot": 12, "vehicle_type": 2, "mavlink_version": 3 },
  "freshness": { "last_msg_utc": "2026-12-09T07:55:00.111000+00:00", "onboard_time_usec_domain": "boot_us", "stream_ages_ms": { "heartbeat": 142.5, "gps": 21.0 }, "is_stale": false },
  "vehicle": { "armed": false, "px4_main_mode": 4, "px4_sub_mode": 3, "landed_state": 1 },
  "gps": { "latitude_deg": 47.3979714, "longitude_deg": 8.5461641, "fix_type": 3, "position_valid": true, "satellites_visible": 10, "fresh": true },
  "global_position": { "relative_alt_m": 0.02, "fresh": true },
  "local_position": { "north_m": 0.01, "east_m": -0.02, "down_m": -0.02, "fresh": true },
  "attitude": { "roll_rad": 0.001, "pitch_rad": -0.002, "yaw_rad": 0.05, "fresh": true },
  "imu": { "accel_z_mps2": -9.806, "accel_gyro_fresh": true, "mag_fresh": false },
  "barometer": { "pressure_alt_m": 488.1, "baro_fresh": true },
  "estimator": { "vel_ratio": 0.02, "decoded_flags": { "ESTIMATOR_POS_HORIZ_ABS": true }, "fresh": true },
  "sys_status": { "battery_voltage_v": 16.1, "battery_current_a": null, "fresh": true },
  "derived": { "horizontal_residual_m": 0.031, "gps_ground_speed_mps": 0.01, "gpos_ground_speed_mps": 0.01, "local_ground_speed_mps": 0.01 }
}
```

### `GET /api/v1/live/history?limit=200&session_id=...&current_session_only=false`
Returns bounded recent snapshots ordered oldest-to-newest (`samples` is a shallow copy of immutable models) with monotonic `seq` and `published_mono_ns`. `limit` must be `>= 1` and is clamped to `min(max_history_limit, ring_buffer_size)`.

The ring buffer intentionally retains recent telemetry across session boundaries (reconnections, restarts, and reboots) up to `ring_buffer_size`, tagging every sample with its `session_id` and listing retained `session_ids_in_buffer` in the response:
- Default (`current_session_only=false`, `session_id` omitted): returns recent samples across retained sessions.
- `current_session_only=true`: filters strictly to the active `session_id` (returns `samples=[]` when `session_id` is `null`, e.g., while `DISCONNECTED` or `CONNECTING`).
- `session_id=<id>`: filters strictly to the specified session ID (`session_filter` echoes the effective filter).

---

## 6. WebSocket Endpoint (`WS /api/v1/live/stream`)

Envelopes conform to `LiveWebSocketEnvelope` (`schema: "navguard.live.ws.v1"`):

- **`status` (initial on connect):** Includes current `status` (`LiveServiceStatus`).
- **`telemetry_snapshot`:** Includes `seq`, `session_id`, `connection_state`, `timestamp_utc`, and `snapshot`.
- **`connection_state`:** Emitted on transitions (`previous_state`, `connection_state`, optional `reason` such as `"receiver_stopped"` or `"server_shutdown"`).
- **`heartbeat`:** Periodic status keepalive emitted every `ws_heartbeat_interval_s` when no telemetry arrives.
- **`error`:** Emitted before closing when disabled (`1008`) or when `max_ws_clients` is exceeded (`1013`).

Example `telemetry_snapshot` frame:
```json
{
  "schema": "navguard.live.ws.v1",
  "type": "telemetry_snapshot",
  "timestamp_utc": "2026-12-09T07:55:00.123456+00:00",
  "session_id": "live-20261209T132500Z-a1b2c3d4",
  "connection_state": "LIVE",
  "read_only": true,
  "seq": 54,
  "snapshot": { "...": "LiveTelemetrySnapshot" }
}
```

Slow clients use per-subscriber bounded `asyncio.Queue` with oldest-frame drop coalescing; disconnected clients are cleaned up automatically in `finally:`.

---

## 7. Current Limitations

1. **Mocked Validation Only (in L2):** Phase L2 endpoints and WebSocket streaming are verified against strict read-only mocked MAVLink connections; live PX4 SITL (`make px4_sitl gz_x500`) integration has not yet been executed in this phase.
2. **No Frontend Live Page Yet:** React UI integration belongs to Phase L3.
3. **No Streaming Diagnostic Engine Yet:** Real-time anomaly advisories belong to Phase L4.
4. **No Persistent Live Storage:** Live telemetry is retained only in the volatile bounded in-memory ring buffer.
