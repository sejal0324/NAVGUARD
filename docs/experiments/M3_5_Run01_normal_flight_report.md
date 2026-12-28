# NAVGUARD M3.5 — Run 01 Normal-Flight Experiment Report

- **Milestone:** M3.5 — Experiment Design and Normal Baseline
- **Run ID:** `baseline_normal_run01_flight_20261207`
- **Acceptance Verdict (`evaluate_baseline_run()`):** **`ACCEPTED`** (**`20 / 20`** baseline acceptance checks passed, `rejection_reasons = []`)
- **Accepted Normal-Flight Dataset:** [`data/baseline_normal_run01_flight_20261207.csv`](file:///home/sejal/NAVGUARD/data/baseline_normal_run01_flight_20261207.csv) (`33M`, SHA-256 `9f0800f9a0bced54f13daad37535b7278b2324092f222c74eee736ea4071a730`)
- **Mission Metadata Sidecar:** [`data/baseline_normal_run01_flight_20261207.meta.json`](file:///home/sejal/NAVGUARD/data/baseline_normal_run01_flight_20261207.meta.json) (`7.8K`, SHA-256 `8a539a80bc324ddbb09937bd19a989f8fab9f4e26cadfe1cc1176f680f0dd449`)
- **Pre-Flight Diagnostic Sidecar:** [`data/baseline_normal_run01_flight_20261207.preflight.meta.json`](file:///home/sejal/NAVGUARD/data/baseline_normal_run01_flight_20261207.preflight.meta.json)

---

## 1. Experiment Objective and Setup

### Objective
Establish the first validated, closed-loop airborne normal-flight baseline run (`Run01`) under clean PX4 SITL conditions to characterize nominal multi-sensor stream behavior, flight envelope kinematics, and GPS-versus-fused-position consistency residuals without injected faults.

### Experimental Setup (PX4 SITL, Gazebo, MAVLink)
- **Simulator & Airframe:** PX4 SITL (`gz_x500`) coupled with Gazebo Harmonic default world (`default.sdf`), no fault injection, calm default simulation physics.
- **MAVLink Telemetry Collector:** [`telemetry_collector.py`](file:///home/sejal/NAVGUARD/telemetry_collector.py) listening passively on `udpin:0.0.0.0:14540` (MAVLink 2.0, `src_system=1, src_component=1`) writing schema `integrity_v2.1` (`86` columns) to [`baseline_normal_run01_flight_20261207.csv`](file:///home/sejal/NAVGUARD/data/baseline_normal_run01_flight_20261207.csv).
- **Supervised Mission Runner:** [`mission_runner.py`](file:///home/sejal/NAVGUARD/mission_runner.py) operating over `udpout:127.0.0.1:18570` as GCS (`sysid=255, compid=190`) in `--mode execute`, verifying all 7 preflight gates before upload and again after explicit operator `ARM` confirmation while maintaining 1 Hz GCS heartbeats.

---

## 2. Normal-Flight Mission Profile & Measured Horizontal Movement

### Mission Profile (`20` Mission Items, `MAV_FRAME_GLOBAL_RELATIVE_ALT_INT`)
Reference home (`HOME_POSITION`): latitude `47.3979711 deg`, longitude `8.5461637 deg`, altitude `488.194 m MSL`.

1. **Pre-arm ground settle (`15 s` configured):** Collector captures clean disarmed stationary baseline while PX4 rests on the pad (`hb_base_mode = 29`, `hb_px4_sub_mode = 3`).
2. **Takeoff (`seq 0`, `MAV_CMD_NAV_TAKEOFF`) & climb hover (`seq 1`, `10 s`):** Climb vertically above home to `15.0 m` AGL and stabilize hover.
3. **Nominal horizontal square loop (`seq 2..17`, `4` laps):** Unrolled `30.0 m × 30.0 m` square pattern (`North (30N, 0E)` → `North-East (30N, 30E)` → `East (0N, 30E)` → `Home-Corner (0N, 0E)`) at `15.0 m` AGL with `2.0 m` acceptance radius and `2.0 s` corner dwell per waypoint.
4. **Pre-land return hover (`seq 18`, `15 s`) & vertical landing (`seq 19`, `MAV_CMD_NAV_LAND`):** Stabilize above home at `15.0 m` AGL, descend smoothly to touchdown, and allow auto-disarm plus `10 s` post-disarm ground settle.

### Measured Flight Kinematics & Horizontal Trajectory
- **Altitude excursion:** **`15.101 m`** (`gpos_altitude_excursion_m = 15.101 m`; `local_ned_altitude_excursion_m = 15.1020 m`; `gpos_relative_altitude_m` range `-0.046 m` to `15.055 m`, with `10,876` airborne samples `>= 1.0 m` spanning `217.506534 s` and `9,728` samples `>= 14.0 m`).
- **Measured horizontal movement (`LOCAL_POSITION_NED`):**
  - North axis (`position_x_m`): `-0.0739 m` to `+30.0465 m` (**`30.1204 m`** span, `2,003` samples at `>= 25.0 m` North).
  - East axis (`position_y_m`): `-0.3432 m` to `+30.0328 m` (**`30.3759 m`** span, `2,002` samples at `>= 25.0 m` East; `743` samples inside the North-East corner `>= 25.0 m, >= 25.0 m`).
  - **Horizontal path span:** **`42.7778 m`** (`42.77775259879784 m`), matching the diagonal of a `30 m × 30 m` square (`42.43 m`); `max_horizontal_displacement_m = 42.2568 m`.
- **Peak horizontal speed:** **`5.224 m/s`** (`local_peak_horizontal_speed_mps = 5.2239632837886685 m/s`, `gpos_peak_horizontal_speed_mps = 5.220086206184721 m/s`, `gps_peak_horizontal_speed_mps = 5.24 m/s`).

---

## 3. Dataset Integrity, Duration & Required Streams

Validated read-only via [`load_telemetry_csv()`](file:///home/sejal/NAVGUARD/telemetry_analysis/loader.py) and [`analyze_telemetry_quality()`](file:///home/sejal/NAVGUARD/telemetry_analysis/quality_analyzer.py):

- **Total records:** **`124,576`**
- **Duration:** **`466.601403` seconds** (`466.60140374 s` on `received_mono_ns`; `466.601403 s` UTC span `2026-12-07T09:33:48.644063+00:00` to `2026-12-07T09:41:35.245466+00:00`)
- **Schema:** **`integrity_v2.1`**, **`86` columns** (`column_validation_status = VALID`)
- **Expected field completeness:** **`100%`** (`100.0%`; `0` unknown records, `0` invalid numeric values, `0` invalid boolean values)
- **Clock & duplicate integrity:** `0` missing/invalid/out-of-order `received_mono_ns` or `received_at_utc`; `0` missing/out-of-order/duplicate `time_usec` (`boot_us`) or `time_boot_ms`; `0` exact duplicate CSV rows; `single_session = 1`, `single_source = [(1, 1)]`.

### All 8 Required MAVLink Streams Observed

| Stream | Count | Share (%) | Clock Domain / Tag |
|---|---:|---:|---|
| `ATTITUDE` | `46,657` | `37.4526%` | `time_boot_ms` |
| `GLOBAL_POSITION_INT` | `23,329` | `18.7267%` | `time_boot_ms` |
| `HIGHRES_IMU` | `23,329` | `18.7267%` | `time_usec` (`boot_us`) |
| `LOCAL_POSITION_NED` | `13,998` | `11.2365%` | `time_boot_ms` |
| `GPS_RAW_INT` | `13,997` | `11.2357%` | `time_usec` (`boot_us`) |
| `SYS_STATUS` | `2,333` | `1.8728%` | host clocks |
| `ESTIMATOR_STATUS` | `467` | `0.3749%` | `time_usec` (`boot_us`) |
| `HEARTBEAT` | `466` | `0.3741%` | host clocks |

---

## 4. GPS Quality, Consistency Statistics & Acceptance Checks

### GPS Quality Measurements (`GPS_RAW_INT`, `13,997` samples)
- **Fix type & validity:** `gps_fix_type = 3` (3D fix on `13,997 / 13,997`), `gps_position_valid = True` (`100.0%`).
- **Satellites visible:** `10` (min / median / max).
- **Dilution & reported accuracies:** `gps_hdop = 0.7`, `gps_vdop = 1.1`, `gps_h_acc_m = 0.9 m`, `gps_v_acc_m = 1.78 m`, `gps_vel_acc_mps = 0.4 m/s`.

### GPS / Fused-Position Consistency (M3.3.3 / M3.4.1)
- **Aligned & qualified GPS samples:** **`13,997`** (`excluded_invalid_gps_rows = 0`, `unmatched_gpos_rows = 0`)
- **Median residual (`horizontal_residual_m`):** **`0.0342 m`**
- **Mean residual:** **`0.0381 m`**
- **P95 residual:** **`0.0823 m`**
- **Maximum residual:** **`0.2186 m`**
- **Host matching lag (`gpos_age_ms`):** median `7.5756 ms`, p95 `12.0714 ms`, max `17.6211 ms`
- **Absolute residual rate (`abs_host_residual_rate_mps`):** median `0.2351 m/s`, p95 `1.1069 m/s`, max `3.1536 m/s`
- **Detected anomaly events (M3.4.1):** **`0`** (`navigation_consistency_event_count = 0`, `data_quality_event_count = 0`, `warning_event_count = 0`)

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
| `duration_s` | `466.60140374` | `>= 120.0 s` | PASS |
| `single_session` | `1` | `== 1` | PASS |
| `single_source` | `[[1, 1]]` | `== 1` source group | PASS |
| `gps_raw_int_count` | `13,997` | `>= 300` | PASS |
| `gps_valid_fix_pct` | `100.0` | `>= 99.0%` | PASS |
| `excluded_invalid_gps_rows` | `0` | `<= 0` | PASS |
| `unmatched_gpos_rows` | `0` | `<= 0` | PASS |
| `navigation_consistency_anomalies` | `0` | `<= 0` | PASS |
| `airborne_altitude_excursion_m` | `15.101` | `>= 3.0 m` | PASS |
| `airborne_horizontal_span_m` | `42.77775259879784` | `>= 5.0 m` | PASS |
| `airborne_peak_horizontal_speed_mps` | `5.2239632837886685` | `>= 1.0 m/s` | PASS |

---

## 5. Landing and Disarm Evidence

Confirmed consistently across MAVLink telemetry and [`baseline_normal_run01_flight_20261207.meta.json`](file:///home/sejal/NAVGUARD/data/baseline_normal_run01_flight_20261207.meta.json):

- **PX4 `STATUSTEXT` flight events:**
  - `09:36:09.959249Z`: `"Armed by external command"`
  - `09:36:10.011098Z`: `"Executing Mission"`
  - `09:36:11.698930Z`: `"Takeoff detected"`
  - `09:39:55.952427Z`: **`"Landing detected"`**
  - `09:39:56.004476Z`: **`"Mission finished, landed"`**
  - `09:39:56.052398Z`: **`"Disarmed by landing"`**
- **Telemetry `HEARTBEAT` & altitude:** `226` armed samples (`09:36:10.643109Z` to `09:39:55.664232Z`, `225.021123 s` armed span) bracketed by `240` disarmed samples (`hb_base_mode = 29`); final `100` `GLOBAL_POSITION_INT` records show median `gpos_relative_altitude_m = 0.014 m`.
- **Metadata status:** **`COMPLETED_NOMINAL`**
- **`recovery_verified`:** **`true`** (`recovery_note = "Verified landing and disarm on ground."`, `abort_reason = null`).

---

## 6. Limitations and Scientific Boundaries

- **Single run only:** This is **one accepted normal-flight run only** (`Run01`).
- **Pending baseline runs:** **`Run02` and `Run03` have not yet been accepted**; multi-run M3.5 baseline aggregation (`aggregate_baseline_runs()`) must not run until Run02 and Run03 pass acceptance independently.
- **Zero fault injection:** **No faults were injected** into this dataset.
- **No fault-detection proof:** **Zero detected anomalies represents nominal behavior; it does not prove fault-detection performance** (neither detection sensitivity/recall nor false-negative bounds under attacks or sensor degradation).
- **Coupled estimator outputs:** **`ESTIMATOR_STATUS` innovation ratios** (as well as `GLOBAL_POSITION_INT`, `LOCAL_POSITION_NED`, and `ATTITUDE`) **are coupled EKF2 estimator evidence, not independent physical sensor measurements**.
- **No real-world RF spoofing claim:** **This PX4 SITL experiment does not establish real-world RF GPS spoofing detection.** Simulation uses idealized constant GNSS lock (`10` satellites, `HDOP 0.7`, `h_acc 0.9 m`), zero wind gusts, and simplified sensor noise. **The results must not be presented as proof of spoofing detection.**
- **Expected unpopulated optional fields in `gz_x500`:** `ESTIMATOR_STATUS.est_hagl_ratio`, `ESTIMATOR_STATUS.est_tas_ratio`, `GPS_RAW_INT.gps_yaw_deg`, and `SYS_STATUS.sys_battery_current_a` have `0` populated records (`available=False`).
