# NAVGUARD — M3.9 Independent Validation Data Collection Plan

- **Milestone:** M3.9 — Rigorous Experimental Evaluation and Generalization (Planning Deliverable Only)
- **Execution Status:** **PLAN READY — NO LIVE FLIGHTS, ARMING, FAULT INJECTIONS, OR PX4 CHANGES PERFORMED**
- **Prerequisite Baseline:** [M3_5_Run01_normal_flight_report.md](file:///home/sejal/NAVGUARD/docs/experiments/M3_5_Run01_normal_flight_report.md) (`Run01` `ACCEPTED` 20/20 calibration baseline)
- **Evaluation Protocol & Framework:** [M3_9_evaluation_protocol.md](file:///home/sejal/NAVGUARD/docs/M3_9_evaluation_protocol.md) / [evaluation.py](file:///home/sejal/NAVGUARD/telemetry_analysis/evaluation.py)
- **Frozen Detector Under Test:** [multisensor_detector.py](file:///home/sejal/NAVGUARD/telemetry_analysis/multisensor_detector.py) (`detector_version = "M3.8-v1"`)

---

## 1. Purpose & Configuration Freeze Commitment

M3.9 development evaluation ([M3_9_evaluation_results.md](file:///home/sejal/NAVGUARD/docs/experiments/M3_9_evaluation_results.md)) established `m3_9_fully_validated = false` because:
1. `Run01` (`baseline_normal_run01_flight_20261207.csv`) was used directly to calibrate M3.8 empirical thresholds.
2. M3.7 Stage A (`m3_7_A..H`) derives offline from `Run01` rather than independent flights.
3. M3.7 Stage B (`sitl_*`) consists of disarmed ground captures inspected during M3.8 development.
4. Independent normal flights (`Run02`, `Run03`) and held-out fault captures do **not** exist yet.

### Detector Freeze Rule
- During **all** held-out evaluations against `Run02`, `Run03`, and held-out fault scenarios, `MultiSensorDetectorConfig` (`detector_version = "M3.8-v1"`) and `AnomalyConfig` (`M3.4.1-v1`) **MUST remain strictly frozen**.
- Thresholds must **not** be retuned to improve metrics on `Run02`, `Run03`, or held-out fault captures. If held-out evaluation reveals unexpected false alarms or misses, those failures must be recorded transparently first; any future fix would constitute a new detector version rather than retroactive held-out validation.

---

## 2. Inspected Infrastructure & Safety Architecture Summary

### A. Normal-Flight Orchestration (`mission_runner.py` & M3.5 Protocol)
Verified directly against [`mission_runner.py`](file:///home/sejal/NAVGUARD/mission_runner.py) and [`M3_5_normal_baseline_protocol.md`](file:///home/sejal/NAVGUARD/docs/M3_5_normal_baseline_protocol.md):
- **Role separation:** `mission_runner.py` connects strictly as MAVLink 2.0 GCS (`sysid=255`, `compid=190`) on `udpout:127.0.0.1:18570`; passive [`telemetry_collector.py`](file:///home/sejal/NAVGUARD/telemetry_collector.py) records onboard streams independently on `udpin:0.0.0.0:14540`.
- **Zero PX4 parameter mutation:** `mission_runner.py` never writes `PARAM_SET` or alters PX4 safety parameters.
- **No dataset overwrites:** Refuses to run if `--meta-output` exists; `telemetry_collector.py` opens `--output` in append mode (`"a"`), so every run requires a brand-new, non-existent file path.
- **7 Mandatory Preflight Gates (`evaluate_preflight_state`):**
  1. Fresh PX4 `HEARTBEAT` (`MAV_AUTOPILOT_PX4`, age `<= 2.5 s`).
  2. Active `1 Hz` GCS `HEARTBEAT`.
  3. Disarmed and `MAV_LANDED_STATE_ON_GROUND`.
  4. Valid finite non-zero `HOME_POSITION`.
  5. `GPS_RAW_INT`: `fix_type >= 3`, `satellites_visible >= 8`, finite `hdop <= 2.0`, finite `h_acc <= 3.0 m`.
  6. `ESTIMATOR_STATUS`: all finite innovation ratios `<= 0.5`.
  7. `SYS_STATUS`: `MAV_SYS_STATUS_PREARM_CHECK` health bit set.
- **Bounded Queue Drain & Post-Confirm Revalidation:** `drain_and_pump_backlog` caps draining at `0.5 s` / `5,000` packets while sustaining `1 Hz` GCS heartbeats; all 7 preflight gates are revalidated *after* explicit operator `ARM` confirmation before `MISSION_START` / `ARM` (single attempt, no `force`, zero automatic retries).
- **Abort & Verified Recovery:** On stale telemetry (`telemetry_stale_abort_s = 5.0 s`), unexpected mode change, failsafe, altitude excursion breach (`max_altitude_agl_m = 35.0 m`), timeout (`max_flight_duration_s = 420.0 s`), or `Ctrl+C`, `monitor_recovery_until_disarm()` attempts `RTL` then `LAND` fallback (`recovery_timeout_s = 120.0 s`) and holds continuous `1 Hz` heartbeats requiring operator `RELEASE` if timeout expires while live telemetry remains active.

### B. M3.9 Dataset Registry Matching (`evaluation.py`)
- `build_default_dataset_registry()` automatically scans `data/baseline_normal_run02*.csv` and `data/baseline_normal_run03*.csv` as `split="held_out"`, `label_kind="normal_flight"`.
- **Registry Naming Hygiene:** Never save stationary `--mode preflight-only` metadata or static test CSVs under `data/baseline_normal_run02*.csv` or `data/baseline_normal_run03*.csv`. Keep dry-run/preflight diagnostics under `data/preflight_run02_*.meta.json` and reserve `data/baseline_normal_run0{2,3}_flight_YYYYMMDD.csv` strictly for the supervised airborne flights.

---

## 3. Held-Out Normal-Flight Collection Plan (`Run02` & `Run03`)

Both runs launch from a fresh PX4 SITL Gazebo Harmonic (`gz_x500`) instance with calm default physics, no fault injection, and unique non-existent CSV/metadata paths. Trajectories deliberately differ from calibration `Run01` (`15.0 m AGL`, `30.0 m` box, `4` laps, `2.0 s` corner hold) within `MissionProfileConfig` validated limits (`altitude_agl_m in [3.0, 35.0]`, `box_size_m in [5.0, 50.0]`, `laps in [1, 10]`):

| Parameter | Calibration `Run01` *(Reference)* | Planned Held-Out `Run02` *(Low-Alt / Dense Hover)* | Planned Held-Out `Run03` *(High-Alt / Long-Cruise)* |
| --- | --- | --- | --- |
| **Output CSV** | `baseline_normal_run01_flight_20261207.csv` | `data/baseline_normal_run02_flight_YYYYMMDD.csv` | `data/baseline_normal_run03_flight_YYYYMMDD.csv` |
| **Altitude AGL (`--altitude-agl-m`)** | `15.0 m` | **`10.0 m`** | **`25.0 m`** |
| **Square Box Size (`--box-size-m`)** | `30.0 m` | **`20.0 m`** (`28.3 m` diagonal) | **`45.0 m`** (`63.6 m` diagonal) |
| **Laps (`--laps`)** | `4` | **`5`** (`20` corners) | **`3`** (`12` corners) |
| **Corner Hold (`--corner-hold-s`)** | `2.0 s` | **`5.0 s`** | **`1.0 s`** |
| **Post-Takeoff Hover** | `10.0 s` | **`15.0 s`** | **`10.0 s`** |
| **Pre-Land Hover** | `15.0 s` | **`20.0 s`** | **`10.0 s`** |
| **Ground Settle (Pre-Arm / Post-Disarm)** | `15.0 s / 10.0 s` | `15.0 s / 10.0 s` | `15.0 s / 10.0 s` |
| **Abort Action** | `rtl` | `rtl` | `rtl` |
| **Telemetry Regimes Exercised** | Baseline nominal profile | Lower baro climb, extended hover steadiness, dense corner turns | Higher vertical baro/GPS climb (`25 m`), higher cruise speeds, longer sustained straight acceleration/deceleration transitions |

### Pre-Flight, In-Flight & Post-Flight Verification Protocol (Per Run)
1. **Offline Dry-Run Check (Safe, No PX4 Connection Needed):**
   - Run `mission_runner.py --run-id baseline_normal_run0X_flight_YYYYMMDD --mode dry-run --meta-output data/baseline_normal_run0X_flight_YYYYMMDD.dryrun.meta.json ...` to validate mission geometry (`MissionProfileConfig` & `SafetyConfig`).
2. **Pre-Flight SHA-256 Check:** Confirm all existing protected datasets (`Run01`, Stage A `A..H`, Stage B `sitl_*`) match `PROTECTED_DATASET_SHA256`.
3. **Live Preflight-Only Gate Check (`--mode preflight-only`):** Verify all 7 PX4 health/GPS/EKF2 gates pass prior to starting flight recording (save `.preflight.meta.json`).
4. **Telemetry Collection (`telemetry_collector.py`):** Launch passive collector on `udpin:0.0.0.0:14540` writing a brand-new CSV path; confirm initial banner (`System ID: 1`, MAVLink `2.0`) and first flush before launching `--mode execute`.
5. **Supervised Execution (`--mode execute`):** Operator verifies mission summary and manually enters `ARM`. Target capture duration **`>= 180 s`** (mandatory minimum `>= 120.0 s`, safety ceiling `max_flight_duration_s = 420.0 s`), returning to auto-disarm plus `10.0 s` settle before `SIGINT` cleanly flushes the CSV.
6. **Mandatory `20/20` Baseline Acceptance (`BaselineAcceptanceCriteria` in `baseline_analyzer.py`):**
   - **Schema & validity:** `integrity_v2.1` (86 columns, `VALID`), `0` unknown records, `0` invalid numeric/boolean tokens.
   - **Streams & completeness:** All 8 required MAVLink messages present (`HEARTBEAT ~1 Hz`, `SYS_STATUS ~5 Hz`, `GPS_RAW_INT ~30 Hz`, `GLOBAL_POSITION_INT ~50 Hz`, `LOCAL_POSITION_NED ~30 Hz`, `ATTITUDE ~100 Hz`, `HIGHRES_IMU ~50 Hz`, `ESTIMATOR_STATUS ~1 Hz`); `expected_field_completeness == 100.0%`; `GPS_RAW_INT >= 300` rows. *(Note: optional fields `gps_yaw_deg`, `sys_battery_current_a`, `est_hagl_ratio`, `est_tas_ratio` are expected unpopulated on single-GPS X500 SITL.)*
   - **Clock & session:** `received_mono_ns` missing `== 0`, out-of-order `== 0`; `single_session == True`; `single_source == True`; `duration_s >= 120.0 s`.
   - **GNSS & alignment:** `gps_valid_fix_pct >= 99.0%`, `excluded_invalid_gps_rows == 0`, `unmatched_gpos_rows == 0`.
   - **M3.4.1 navigation consistency:** `navigation_consistency_anomalies == 0`.
   - **Airborne motion proof (anti-static gate):** `altitude_excursion_m >= 3.0 m`, `horizontal_path_span_m >= 5.0 m`, `peak_horizontal_speed_mps >= 1.0 m/s`.
   - **Required Artifacts:** `.csv`, `.meta.json` (`status == "COMPLETED_NOMINAL"`), `.preflight.meta.json`, plus M3.5 baseline validation report and SHA-256 digest.
7. **Frozen M3.9 Held-Out Normal Evaluation:**
   - Only after `Run02` and `Run03` pass `ACCEPTED 20/20`, execute `evaluate_scenario_registry(include_calibration_dev=False)` with frozen `MultiSensorDetectorConfig` (`M3.8-v1`) to measure held-out normal-flight false positives per flight and per flight hour.

---

## 4. Separate Held-Out Fault Dataset Plan (Three Safety Tiers)

Held-out fault evaluation **must** run strictly on independent trajectories (`Run02` / `Run03` or newly collected SITL runs) — never by slicing alternative windows out of `Run01`.

| Tier | Execution Environment | PX4 Arming / Flight | Hardware / Stability Risk | Approval Required |
| --- | --- | --- | --- | --- |
| **Tier 1: Offline Injection** | Pure Python (`fault_injection.py`) on accepted `Run02`/`Run03` CSV copies | None (post-flight CSV analysis) | **Zero** simulation/flight risk | Minimal (approval to generate held-out offline test files once `Run02`/`Run03` exist) |
| **Tier 2: Disarmed SITL** | Live PX4 `gz_x500` on ground (`sitl_fault_experiments.py`, `require_disarmed=True`) | **Disarmed only** (strict guard auto-clears & aborts if armed) | Low simulator risk (stationary; **no physical motion**) | Operator approval to launch SITL for new disarmed sensor channels |
| **Tier 3: Armed SITL** | Live PX4 `gz_x500` in cruise mission | **Armed & airborne** | **High simulator / crash risk** if safety envelope or clear trigger fails | **Dedicated safety review & separate explicit approval required** |

### Tier 1 — Offline Held-Out Fault Suite (Derived Only from `Run02` & `Run03`, No Arming)
Generate reproducible held-out scenarios stored under `data/experiments/m3_9_heldout_offline/` (outside `m3_7/`) using fresh parameters unseen during M3.8 tuning:
1. **Single-Fault Generalization (from `Run02` & `Run03`):**
   - `H_offset_west_15m`: `-15.0 m` West GPS offset (tests smaller magnitude step on `Run02` lower-speed corners).
   - `H_drift_slow_20m`: `0 -> +20.0 m` linear drift over `25 s` on `Run03` long cruise.
   - `H_gps_freeze_cruise`: GPS coordinate freeze during `Run03` fast `45 m` straight leg vs `Run02` `5 s` corner hover (quantifies motion-rate dependence).
   - `H_gps_dropout_8s` & `H_gps_oob_coords`: missing data gap and invalid WGS-84 bounds.
   - `H_accel_bias_1_4mps2`, `H_accel_spike_8mps2`, `H_gyro_bias_0_18rads`: held-out inertial amplitudes above maneuver floor on unseen dynamic legs.
2. **Untested Modalities & Multi-Sensor Corroboration (Tests `CRITICAL` / `STRONG` Escalation):**
   - `H_baro_step_8m` and `H_mag_norm_shift`: held-out barometer step (`+8.0 m`) and magnetometer norm excursion (`1.25 G`) verified against `Run02`/`Run03` natural profiles.
   - `H_multi_gps_plus_baro` and `H_multi_gps_plus_accel`: simultaneous independent physical faults (`GPS + Baro`, `GPS + Accel`) within `2.0 s` causal correlation window to evaluate `multi_sensor_corroborated_anomaly` (`CRITICAL`, `STRONG`) precision and recall on real flight dynamics.

### Tier 2 — Disarmed SITL Held-Out Experiments (Safe Without Arming)
Executed on ground with `require_disarmed=True` and stored under `data/experiments/m3_9_heldout_disarmed/`, testing PX4 SITL failure mechanisms not yet covered in M3.7 Stage B (verifying `COMMAND_ACK`, `STATUSTEXT`, and `FAILURE_TYPE_OK` full recovery before each next test):
- **`sitl_mag_off` (`unit=2, type=1`) & `sitl_mag_stuck` (`unit=2, type=2`):** Tests real PX4 EKF2 heading/aiding response and M3.8 `MS_QUAL_MAG_STALE_GAP` / `MS_SYS_3D_MAG_UNHEALTHY`.
- **`sitl_baro_off` (`unit=3, type=1`) & `sitl_baro_stuck` (`unit=3, type=2`):** Tests M3.8 `MS_QUAL_BARO_STALE_GAP` / `MS_SYS_ABS_PRESSURE_BARO_UNHEALTHY` and EKF2 vertical height reference fallback.
- **`sitl_accel_wrong` (`unit=1, type=4`), `sitl_accel_drift` (`unit=1, type=8`), `sitl_gyro_wrong` (`unit=0, type=4`), `sitl_gyro_drift` (`unit=0, type=8`):** Tests whether PX4's default biases/ramps (`0.2 m/s²`, `0.005 m/s³`, `0.01 rad/s`, `0.001 rad/s²`) are masked by EKF2 `estimator_sensor_bias` subtraction in `HIGHRES_IMU` or cross M3.8 disarmed thresholds (`0.25 m/s²`, `0.05 rad/s`).
- **Explicit Exclusion:** Do **not** run `imu_off` or `imu_stuck` in disarmed readiness if leaving simulator unrebooted cleanly, and **never** use stationary `sitl_gps_stuck` as a divergence benchmark.

### Tier 3 — Armed In-Flight PX4 SITL Fault Experiments (Separate Safety Review Required)
**Why needed:** Stationary disarmed `sitl_gps_stuck` produces zero innovation growth; closed-loop EKF2 rejection and failsafe timing during real flight can only be observed when airborne (`gpos_relative_altitude_m >= 20 m`, horizontal motion active).
- **Candidate Experiments (Only After Explicit Safety Review & Wrapper Hardening):**
  1. `sitl_armed_normal_control`: Clean baseline flight without injected failures inside the M3.7B script harness.
  2. `sitl_armed_gps_stuck` (`unit=4, type=2`, bounded `<= 12 s` mid-cruise on `45 m` leg at `25 m AGL`): Tests EKF2 position/velocity innovation escalation (`EKF2_GPS_P_GATE`, `est_flag_gps_glitch`) and M3.8 detection.
  3. `sitl_armed_gps_wrong` (`unit=4, type=4`, bounded `<= 12 s`) and `sitl_armed_gps_loss` (`unit=4, type=1`, bounded `<= 10 s`): Evaluates airborne GNSS loss/degradation + dead-reckoning + failsafe transitions.
  4. `sitl_armed_accel_garbage` (`unit=1, type=3`, `<= 8 s`) and `sitl_armed_gyro_garbage` (`unit=0, type=3`, `<= 8 s`): Bounded noise injection leaving average rate/gravity track intact under closed-loop flight control.
- **Strictly Forbidden While Armed (Never Execute on Single-IMU `gz_x500`):**
  - **`FAILURE_UNIT_SENSOR_ACCEL` (`1`) with `OFF` (`1`) or `STUCK` (`2`)**
  - **`FAILURE_UNIT_SENSOR_GYRO` (`0`) with `OFF` (`1`) or `STUCK` (`2`)**
  - On `gz_x500` (`SIM_GZ_EN_IMU=1`), freezing or killing the sole IMU starves attitude stabilization and guarantees loss-of-control crash.
- **Mandatory Pre-Approval Safety Review Requirements for Tier 3:**
  - Extend runner logic with automatic `MAV_CMD_INJECT_FAILURE(unit, OK=0, 0)` emergency clear on: timer expiry (`<= 12 s`), excessive attitude tilt/altitude loss, telemetry stale warn (`> 2.5 s`), PX4 failsafe mode entry, or `Ctrl+C`.
  - Verify automatic `AUTO.LAND` / `AUTO.RTL` recovery to `ON_GROUND` + disarmed after clearing sensor failure in simulation safety review before any real test.

---

## 5. Expected Final Artifacts & Held-Out Sign-Off Criteria

Once authorized data are collected:
1. Held-out CSVs + metadata under `data/baseline_normal_run0{2,3}_flight_YYYYMMDD.*`, `data/experiments/m3_9_heldout_offline/`, and approved Stage B held-out folders (git-ignored, immutable once recorded, SHA-256 checksummed).
2. Unmodified M3.8 evaluation outputs via:
   - `evaluate_baseline_run()` confirming **Run02 = ACCEPTED 20/20** and **Run03 = ACCEPTED 20/20**.
   - `evaluate_scenario_registry(include_calibration_dev=False)` reporting strictly held-out Precision, Recall, F1, Wilson 95% CIs, latency distribution (`P95` if `N >= 20`), normal-flight FAR across `Run02 + Run03`, and M3.4.1 vs. M3.8 delta.
3. Protected checksum verification confirming `Run01`, Stage A `A..H`, and Stage B checksums remain untouched.

---

## 6. Outstanding Operator Decisions Required Before Proceeding

Before any execution begins, explicit operator approval is needed on:
1. **Run02 & Run03 Normal Flights:** Approve launching PX4 SITL (`gz_x500`) + `mission_runner.py` under `--altitude-agl-m 10.0 --box-size-m 20.0 --laps 5 --corner-hold-s 5.0` (`Run02`) and `--altitude-agl-m 25.0 --box-size-m 45.0 --laps 3 --corner-hold-s 1.0` (`Run03`) with manual `ARM` supervision.
2. **Tier 1 Offline Held-Out Generation:** Approve generating the new held-out offline single-fault and multi-sensor (`GPS+Baro`, `GPS+Accel`, `Mag`, `Baro`) datasets derived strictly from `Run02`/`Run03` once those baselines pass 20/20.
3. **Tier 2 Disarmed SITL Scope:** Approve running disarmed PX4 failure injections for `mag off/stuck`, `baro off/stuck`, `accel wrong/drift`, and `gyro wrong/drift`.
4. **Tier 3 Armed SITL Safety Review:** Decide whether to authorize writing and reviewing an auto-clear failsafe wrapper for armed `gps_stuck`, `gps_wrong`, `gps_loss`, and `accel/gyro garbage` (keeping `imu off/stuck` permanently banned), or defer Tier 3 completely.
