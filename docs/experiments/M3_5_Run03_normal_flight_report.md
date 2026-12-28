# NAVGUARD M3.9 — Run 03 Held-Out Normal-Flight Experiment Report

- **Milestone:** M3.9 — Independent Validation Data Collection (Held-Out Normal Flight `Run03`)
- **Run ID:** `baseline_normal_run03_flight_20261207`
- **Acceptance Verdict (`evaluate_baseline_run()`):** **`ACCEPTED`** (**`20 / 20`** baseline acceptance checks passed, `rejection_reasons = []`)
- **Held-Out Normal-Flight Dataset:** [`data/baseline_normal_run03_flight_20261207.csv`](file:///home/sejal/NAVGUARD/data/baseline_normal_run03_flight_20261207.csv) (SHA-256 `10178225d76e4baba1a77549ab4910ed661b80a51cce34a7cbdd3b7f698132fb`)
- **Mission Metadata Sidecar:** [`data/baseline_normal_run03_flight_20261207.meta.json`](file:///home/sejal/NAVGUARD/data/baseline_normal_run03_flight_20261207.meta.json) (SHA-256 `22524a825aa99d8579108a138f58d0d0ee490a9d5e37d8650856fa3dbd58fb35`)
- **Pre-Flight Diagnostic Sidecar:** [`data/baseline_normal_run03_flight_20261207.preflight.meta.json`](file:///home/sejal/NAVGUARD/data/baseline_normal_run03_flight_20261207.preflight.meta.json) (SHA-256 `982872edbfc0dab7fa6eb52c2027eabcbc9ef72d2c0d7fafba91bbb049c3a2ed`)

---

## 1. Experiment Objective and Setup

### Objective
Execute an independent, higher-altitude, longer-cruise normal-flight baseline (`Run03`) using a distinct trajectory (`25.0 m AGL`, `45.0 m` box, `3` laps, `1.0 s` corner hold) for strictly held-out false-positive evaluation of the frozen M3.4.1 (`M3.4.1-v1`) and M3.8 (`M3.8-v1`) detectors without tuning any thresholds.

### Experimental Setup (PX4 SITL, Gazebo, MAVLink)
- **Simulator & Airframe:** PX4 SITL (`gz_x500`) + Gazebo Harmonic (`default.sdf`), no fault injection, calm default physics.
- **MAVLink Telemetry Collector:** [`telemetry_collector.py`](file:///home/sejal/NAVGUARD/telemetry_collector.py) listening passively on `udpin:0.0.0.0:14540` (MAVLink 2.0, `src_system=1, src_component=1`) writing `integrity_v2.1` (`86` columns) to [`baseline_normal_run03_flight_20261207.csv`](file:///home/sejal/NAVGUARD/data/baseline_normal_run03_flight_20261207.csv).
- **Supervised Mission Runner:** [`mission_runner.py`](file:///home/sejal/NAVGUARD/mission_runner.py) over `udpout:127.0.0.1:18570` (`sysid=255, compid=190`) in `--mode execute`, verifying simulation clock advancement, all 7 preflight gates before upload, explicit operator `ARM` confirmation, and post-confirmation preflight revalidation before takeoff.

---

## 2. Normal-Flight Mission Profile & Measured Kinematics

### Mission Profile (`16` Mission Items, `MAV_FRAME_GLOBAL_RELATIVE_ALT_INT`)
Reference home (`HOME_POSITION`): latitude `47.3979712 deg`, longitude `8.546163 deg`, altitude `488.243 m MSL`.

1. **Pre-arm ground settle (`15 s` configured):** Disarmed stationary baseline prior to arming.
2. **Takeoff (`seq 0`, `MAV_CMD_NAV_TAKEOFF`) & climb hover (`seq 1`, `10 s`):** Climb above home to `25.0 m` AGL and stabilize hover.
3. **High-altitude square cruise (`seq 2..13`, `3` laps):** Unrolled `45.0 m × 45.0 m` square (`North (45N, 0E)` → `North-East (45N, 45E)` → `East (0N, 45E)` → `Home-Corner (0N, 0E)`) at `25.0 m` AGL with `2.0 m` acceptance radius and `1.0 s` corner hold.
4. **Pre-land return hover (`seq 14`, `10 s`) & vertical landing (`seq 15`, `MAV_CMD_NAV_LAND`):** Stabilize at `25.0 m` AGL, descend to touchdown, verify auto-disarm, and hold `10 s` post-disarm ground settle (`abort_action = rtl`, `max_altitude_agl_m = 35.0 m`, `max_flight_duration_s = 420.0 s`).

### Measured Flight Kinematics & Horizontal Trajectory
- **Altitude excursion:** **`25.132 m`** (`gpos_altitude_excursion_m = 25.132 m`; `local_ned_altitude_excursion_m = 25.094 m`; `gpos_relative_altitude_m` range `-0.071 m` to `25.061 m`, with `10,296` airborne samples `>= 1.0 m`).
- **Measured horizontal movement (`LOCAL_POSITION_NED`):**
  - North axis (`position_x_m`): `-0.1196 m` to `+44.9536 m` (`45.073 m` span).
  - East axis (`position_y_m`): `-0.1178 m` to `+45.0036 m` (`45.121 m` span).
  - **Horizontal path span:** **`63.7772 m`** (matching the diagonal of a `45 m × 45 m` square, `63.64 m`); `max_horizontal_displacement_m = 63.1120 m`.
- **Peak horizontal speed:** **`5.2135 m/s`** (`local_peak_horizontal_speed_mps = 5.2135 m/s`, `gpos_peak_horizontal_speed_mps = 5.2106 m/s`, `gps_peak_horizontal_speed_mps = 5.22 m/s`).

---

## 3. Dataset Integrity, Duration & Required Streams

Validated read-only via [`load_telemetry_csv()`](file:///home/sejal/NAVGUARD/telemetry_analysis/loader.py) and [`evaluate_baseline_run()`](file:///home/sejal/NAVGUARD/telemetry_analysis/baseline_analyzer.py):

- **Total records:** **`97,506`**
- **Duration:** **`365.3174 s`** (`365.317371672 s` on `received_mono_ns`; UTC span `2026-12-07T18:16:01.718027+00:00` to `2026-12-07T18:22:07.035399+00:00`)
- **Schema:** **`integrity_v2.1`**, **`86` columns** (`column_validation_status = VALID`)
- **Expected field completeness:** **`100.0%`** (`0` unknown records, `0` invalid numeric tokens, `0` invalid boolean tokens)
- **Clock & source integrity:** `0` missing or out-of-order `received_mono_ns`; `single_session = 1`, `single_source = [[1, 1]]`.

### All 8 Required MAVLink Streams Observed

| Stream | Count | Share (%) |
|---|---:|---:|
| `ATTITUDE` | `36,517` | `37.4510%` |
| `HIGHRES_IMU` | `18,260` | `18.7271%` |
| `GLOBAL_POSITION_INT` | `18,260` | `18.7271%` |
| `GPS_RAW_INT` | `10,956` | `11.2362%` |
| `LOCAL_POSITION_NED` | `10,956` | `11.2362%` |
| `SYS_STATUS` | `1,826` | `1.8727%` |
| `ESTIMATOR_STATUS` | `366` | `0.3754%` |
| `HEARTBEAT` | `365` | `0.3743%` |

---

## 4. GPS Quality, Frozen Detector Results & Acceptance Checks (`20 / 20`)

### GPS Quality & Fused-Position Consistency (`GPS_RAW_INT`, `10,956` samples)
- **Fix type & validity:** `gps_fix_type = 3` on `10,956 / 10,956` (`100.0%` valid), `satellites_visible = 10`, `gps_hdop = 0.7`, `gps_h_acc_m = 0.9 m`.
- **Horizontal residual (`horizontal_residual_m`):** median `0.0374 m`, mean `0.0423 m`, P95 `0.0963 m`, max `0.1670 m`.
- **Aligned rows:** `10,956` (`excluded_invalid_gps_rows = 0`, `unmatched_gpos_rows = 0`).

### Frozen Detector Evaluation on Held-Out Run03
- **M3.4.1 (`M3.4.1-v1`):** **`0` events** across `10,956` evaluated GPS rows (`0` false positives, `0.0 / flight`, `0.0 / h`).
- **M3.8 (`M3.8-v1`):** **`overall_status = nominal`**, `highest_severity = INFO`, **`0` events**, **`0` correlated diagnostics**, `is_degraded_clock = False` (`0` false positives, `0.0 / flight`, `0.0 / h`).

### `evaluate_baseline_run()` Acceptance Summary (**`20 / 20` Passed**)

| Check | Observed | Expected | Result |
|---|---|---|---|
| `schema_version` | `integrity_v2.1` | `== integrity_v2.1` | PASS |
| `column_validation` | `VALID` | `== VALID` | PASS |
| `invalid_numeric_count` | `0` | `<= 0` | PASS |
| `invalid_boolean_count` | `0` | `<= 0` | PASS |
| `unknown_record_count` | `0` | `<= 0` | PASS |
| `required_message_types` | All 8 required streams | Contains all 8 | PASS |
| `expected_field_completeness_pct` | `100.0` | `>= 100.0%` | PASS |
| `missing_received_mono_ns` | `0` | `<= 0` | PASS |
| `out_of_order_received_mono_ns` | `0` | `<= 0` | PASS |
| `duration_s` | `365.317371672` | `>= 120.0 s` | PASS |
| `single_session` | `1` | `== 1` | PASS |
| `single_source` | `[[1, 1]]` | `== 1` source group | PASS |
| `gps_raw_int_count` | `10,956` | `>= 300` | PASS |
| `gps_valid_fix_pct` | `100.0` | `>= 99.0%` | PASS |
| `excluded_invalid_gps_rows` | `0` | `<= 0` | PASS |
| `unmatched_gpos_rows` | `0` | `<= 0` | PASS |
| `navigation_consistency_anomalies` | `0` | `<= 0` | PASS |
| `airborne_altitude_excursion_m` | `25.132` | `>= 3.0 m` | PASS |
| `airborne_horizontal_span_m` | `63.777188887710125` | `>= 5.0 m` | PASS |
| `airborne_peak_horizontal_speed_mps` | `5.21354879158332` | `>= 1.0 m/s` | PASS |

---

## 5. Landing and Disarm Evidence

Confirmed across MAVLink telemetry and [`baseline_normal_run03_flight_20261207.meta.json`](file:///home/sejal/NAVGUARD/data/baseline_normal_run03_flight_20261207.meta.json):
- **PX4 `STATUSTEXT`:**
  - `18:17:53.920708Z`: `"Armed by external command"`
  - `18:17:53.972235Z`: `"Executing Mission"`
  - `18:17:55.724093Z`: `"Takeoff detected"`
  - `18:21:28.326749Z`: **`"Landing detected"`**
  - `18:21:28.378607Z`: **`"Mission finished, landed"`**
  - `18:21:28.426872Z`: **`"Disarmed by landing"`**
- **Telemetry `HEARTBEAT` & altitude:** `214` armed heartbeats (`18:17:54.780068Z` to `18:21:27.846797Z`, `213.067 s` armed span) bracketed by `151` disarmed heartbeats; final `100` `GLOBAL_POSITION_INT` records have median `gpos_relative_altitude_m = 0.015 m`.
- **Metadata status:** **`COMPLETED_NOMINAL`**, `recovery_verified = true`, `recovery_note = "Verified landing and disarm on ground."`, `abort_reason = null`.

---

## 6. Scientific Scope & Remaining M3.9 Gaps

- `Run03` contains zero injected faults and passes under calm PX4 SITL physics (`10` satellites, `HDOP = 0.7`, zero wind). Zero false positives across `Run01 + Run02 + Run03` does not prove zero false positives under real-world wind, thermal barometer drift, or RF interference.
- Held-out normal flights `Run02` (`10 m` AGL / `20 m` box) and `Run03` (`25 m` AGL / `45 m` box) are now complete (`0.198625 h` total held-out flight, `0` FPs), while held-out fault trajectories remain uncollected (`m3_9_fully_validated = false`).
