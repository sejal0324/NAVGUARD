# NAVGUARD M3.5 — Standalone PX4 SITL Mission Runner Safety & Run 01 Guide

- **Module:** [`mission_runner.py`](file:///home/sejal/NAVGUARD/mission_runner.py)
- **Unit Tests:** [`tests/test_mission_runner.py`](file:///home/sejal/NAVGUARD/tests/test_mission_runner.py)
- **Experiment Protocol:** [`docs/M3_5_normal_baseline_protocol.md`](file:///home/sejal/NAVGUARD/docs/M3_5_normal_baseline_protocol.md)
- **Status:** Mock-tested offline (`25/25` unit tests) and **live-validated on supervised PX4 SITL Run 01** ([`M3_5_Run01_normal_flight_report.md`](file:///home/sejal/NAVGUARD/docs/experiments/M3_5_Run01_normal_flight_report.md) — `COMPLETED_NOMINAL`, `20/20` baseline checks `ACCEPTED`). Live Run 02 and Run 03 remain pending.

---

## 1. Architecture & Separation from Collector

[`mission_runner.py`](file:///home/sejal/NAVGUARD/mission_runner.py) operates strictly as a **MAVLink 2.0 Ground Control Station (`src_sys=255`, `src_comp=190`)** against PX4's GCS UDP interface (`udpout:127.0.0.1:18570`), completely separate from [`telemetry_collector.py`](file:///home/sejal/NAVGUARD/telemetry_collector.py), which passively logs onboard streams on `udpin:0.0.0.0:14540`.

- **No PX4 parameter writes:** The runner never sends `PARAM_SET` or alters `NAV_DLL_ACT`, `COM_RC_IN_MODE`, `MPC_XY_CRUISE`, or failsafe settings.
- **No dataset overwrites:** The runner never writes CSV rows, verifies upfront that `--meta-output` does not already exist, and writes `.meta.json` diagnostics cleanly even across preflight/cancel/abort paths.

---

## 2. Verified PX4 SITL Mission Geometry & Wire Details

Verified directly against [`PX4-Autopilot`](file:///home/sejal/PX4-Autopilot) (commit `96e2f636`):

1. **MAVLink 2.0 Enforcement:** `MAVLINK20=1` is set prior to importing `pymavlink`, ensuring `MISSION_ITEM_INT`, `MISSION_CLEAR_ALL`, and `MISSION_COUNT` use MAVLink 2.0 `mission_type=0`.
2. **Coordinate Frame:** Uses `MAV_FRAME_GLOBAL_RELATIVE_ALT_INT` (`6`) with `lat_int = round(lat_deg * 1e7)`, `lon_int = round(lon_deg * 1e7)`, and `z = 15.0 m` AGL relative to live `HOME_POSITION`.
3. **PX4 Parameter Mask Compliance ([`mavlink_command_params.hpp`](file:///home/sejal/PX4-Autopilot/src/modules/mavlink/mavlink_command_params.hpp)):**
   - Item `0`: `MAV_CMD_NAV_TAKEOFF` (`22`) at home `(0, 0, 15.0 m)` with `p1..p4 = NaN`.
   - Item `1`: `MAV_CMD_NAV_WAYPOINT` (`16`) at home `(0, 0, 15.0 m)` with `p1 = 10.0 s` post-takeoff hover, `p2 = 2.0 m` acceptance radius, `p3 = NaN`, `p4 = NaN`.
   - Items `2..17`: **4 explicit laps** of the `30 m × 30 m` horizontal box (`North -> North-East -> East -> Home`, `2.0 s` corner dwell) unrolled linearly so `MISSION_CURRENT.seq` advances monotonically.
   - Item `18`: `MAV_CMD_NAV_WAYPOINT` return-to-home hover (`15.0 s` at `15.0 m` AGL).
   - Item `19`: `MAV_CMD_NAV_LAND` (`21`) at home `(0, 0, 0.0 m)`.

---

## 3. Hardened Safety Gates & Failsafe Strategy

### A. Non-Blocking Stream Pump, Stale-ACK Filtering & Preflight Gates
- **Bounded backlog draining (`drain_and_pump_backlog`):** Every single-shot flush and pre-arm revalidation drains queued MAVLink packets repeatedly in 500-packet batches while keeping `1 Hz` GCS heartbeats serviced, capped by a bounded processing budget (`max_duration_s = 0.5 s`, `max_total_packets = 5000`). If sustained backlog prevents reaching the queue head right before `MISSION_START`, preflight revalidation aborts with `PreflightCheckError` rather than arming on stale telemetry.
- **Protocol filtering:** `MISSION_ACK`, `MISSION_REQUEST_INT`, and `COMMAND_ACK` verify matching `src_system`, `mission_type == 0`, and GCS target; stale buffered ACKs are drained prior to each transaction.
- **All 7 preflight gates (`evaluate_preflight_state`)** must pass before upload AND are revalidated after operator confirmation:
  1. Fresh PX4 `HEARTBEAT` (`autopilot == MAV_AUTOPILOT_PX4`, age <= 2.5 s).
  2. Active `1 Hz` GCS `HEARTBEAT` transmitting (`MAV_TYPE_GCS`).
  3. Vehicle currently **disarmed** and **`MAV_LANDED_STATE_ON_GROUND` (`1`)**.
  4. Non-zero finite `HOME_POSITION` received.
  5. `GPS_RAW_INT`: `fix_type >= 3`, `satellites_visible >= 8`, **valid finite `hdop <= 2.0`** (rejects missing/`65535`), and **valid finite `h_acc <= 3.0 m`** (rejects missing).
  6. `ESTIMATOR_STATUS` finite innovation ratios all `<= 0.5`.
  7. `SYS_STATUS.onboard_control_sensors_health & MAV_SYS_STATUS_PREARM_CHECK != 0`.

### B. Non-Blocking Confirmation, Arming Failure & State Verification
- **Continuous heartbeat during prompt:** `await_operator_confirmation()` runs input reading on a background thread while the main loop continuously sends `1 Hz` GCS heartbeats and drains telemetry, then immediately **revalidates all preflight checks** before `MISSION_START` / `ARM`.
- **`MISSION_START -> ARM` failure handling:**
  - Single `MAV_CMD_MISSION_START(0, 0)` followed by single `MAV_CMD_COMPONENT_ARM_DISARM(1, 0)` (no force flag, zero automatic retries).
  - If `ARM` is rejected or its `COMMAND_ACK` times out (`CommandAckTimeoutError`), `_confirm_actual_vehicle_state()` requires a **strictly newer post-ARM `HEARTBEAT`**:
    - If confirmed **disarmed on ground**: calls `revert_to_safe_loiter()` (`MAV_CMD_DO_SET_MODE -> AUTO.LOITER`) and re-inspects drained post-revert telemetry (`drain_and_pump_backlog`). Only if `reverted` AND `armed is False` AND `ON_GROUND` AND fresh heartbeat all hold does it exit cleanly (`ABORTED_ARM_FAILED_DISARMED_SAFE`); if late arming occurs or state becomes uncertain/unconfirmed, it hands directly to `monitor_recovery_until_disarm()` without closing the connection.
    - If confirmed **armed or airborne**: stays connected, issues conservative `RTL`/`LAND`, and monitors until landed & disarmed (`ABORTED_AFTER_ARM_ANOMALY`).
    - If **telemetry is silent/uncertain**: does not close blindly; attempts bounded conservative recovery and records `recovery_verified = False` (`ABORTED_ARM_STATE_UNCERTAIN`).

### C. In-Flight Monitoring & Bounded Recovery Monitoring
- Tracks per-message state transitions even inside batch drains (never misses transient `IN_AIR -> ON_GROUND`), and accepts either `mission_last_reached_seq >= total_items - 2` **or** `mission_current_seq >= total_items - 1` so a dropped penultimate `MISSION_ITEM_REACHED` packet does not falsely reject a complete landing.
- On **any** in-flight abort (`ABORTED_ALTITUDE_LIMIT`, `ABORTED_UNEXPECTED_MODE`, `ABORTED_VEHICLE_FAILSAFE`, `ABORTED_TIMEOUT`, `ABORTED_KEYBOARD_INTERRUPT`), `monitor_recovery_until_disarm()` continues sending `1 Hz` GCS heartbeats and monitors until `landed_state == ON_GROUND` and `armed == False` (subject to `recovery_timeout_s = 120.0 s`), trying `RTL` then `LAND` fallback if denied.
- **No silent abandonment past recovery timeout:** Under supervised execution, if `recovery_timeout_s` expires while vehicle telemetry remains live, the runner alerts the operator and keeps sending `1 Hz` GCS heartbeats (`_wait_for_recovery_intervention_or_disarm`) until landing/disarm completes or the operator explicitly types `RELEASE` (recording `recovery_verified = False`).
- On `ABORTED_COMMS_LOSS`, sets `recovery_verified = False` explicitly—never pretending recovery was verified without live telemetry.
- `KeyboardInterrupt` during confirmation, `MISSION_START`, `ARM`, or flight invokes cleanup/recovery and saves diagnostic `.meta.json`.

---

## 4. Tested vs. Untested Behavior (Honest Scope)

- **Tested (Mocked MAVLink Connections in [`tests/test_mission_runner.py`](file:///home/sejal/NAVGUARD/tests/test_mission_runner.py)):**
  - Offline `dry-run` geometry, upfront metadata overwrite block, `preflight-only` gate checks (including missing HDOP/`h_acc`), stale/wrong-source/wrong-mission-type ACK filtering, 0.35 s slow operator confirmation with continuous concurrent GCS heartbeats, 1,200-packet multi-batch queue draining, bounded overload termination (refusing arming under sustained backlog), post-confirm degraded-GPS block, `MISSION_START` denial without arming, `ARM` denial with verified `AUTO.LOITER` revert, late `ARM` / uncertain state after failed `LOITER` revert entering `RTL` recovery without socket close, live recovery timeout requiring operator intervention while maintaining heartbeats, `ARM` timeout while armed and uncertain, `RTL -> LAND` fallback, comms-loss non-verified honesty, dropped `MISSION_ITEM_REACHED` completion fallback, operator cancel, in-flight `Ctrl+C`, and CLI exit codes.
- **Not Yet Tested Live in PX4 SITL (`gz_x500`):**
  - Actual UDP connection/telemetry rates on `udpout:127.0.0.1:18570`, live PX4 acceptance of the 20-item `MISSION_ITEM_INT` upload + `MISSION_START` + `ARM`, physical Gazebo flight trajectory/duration, and `baseline_analyzer.py` validation on Run 01 telemetry.

---

## 5. Run 01 Execution Instructions (For Operator Review — Not Launched Automatically)

1. **Offline dry-run verification:**
   ```bash
   cd /home/sejal/NAVGUARD
   .venv/bin/python mission_runner.py --run-id baseline_normal_run01_20261207 --mode dry-run
   ```
2. **Live preflight-only check (PX4 SITL running, zero upload/arm):**
   ```bash
   cd /home/sejal/NAVGUARD
   .venv/bin/python mission_runner.py --run-id baseline_normal_run01_20261207 --mode preflight-only
   ```
3. **Terminal A — Start passive telemetry collector on a new file:**
   ```bash
   cd /home/sejal/NAVGUARD
   .venv/bin/python telemetry_collector.py \
     --connection udpin:0.0.0.0:14540 \
     --output data/baseline_normal_run01_20261207.csv
   ```
4. **Terminal B — Execute supervised Run 01 & type `ARM` when ready:**
   ```bash
   cd /home/sejal/NAVGUARD
   .venv/bin/python mission_runner.py \
     --run-id baseline_normal_run01_20261207 \
     --mode execute \
     --collector-csv data/baseline_normal_run01_20261207.csv \
     --meta-output data/baseline_normal_run01_20261207.meta.json
   ```
5. After `mission_runner.py` confirms touchdown, disarm, and 10 s settle (`COMPLETED_NOMINAL`), stop Terminal A cleanly with `Ctrl+C` and run offline baseline validation with `evaluate_baseline_run('data/baseline_normal_run01_20261207.csv')`.
