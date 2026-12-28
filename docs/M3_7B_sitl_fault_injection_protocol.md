# NAVGUARD M3.7 (Stage B) — PX4 SITL Sensor Fault-Injection Protocol

- **Milestone:** M3.7 Stage B — PX4 SITL & Gazebo Sensor Fault-Injection Investigation
- **Protocol Status:** Phase 1 & Phase 2 (Disarmed Ground Experiments Only) Complete (`5/5` verified clean recovery); Armed Flight Experiments Pending Separate Operator Approval
- **Target Results Report:** [`docs/experiments/M3_7B_sitl_fault_injection_results.md`](file:///home/sejal/NAVGUARD/docs/experiments/M3_7B_sitl_fault_injection_results.md)
- **Stage A Reference:** [`docs/M3_7_fault_injection_protocol.md`](file:///home/sejal/NAVGUARD/docs/M3_7_fault_injection_protocol.md) / [`M3_5_Run01_normal_flight_report.md`](file:///home/sejal/NAVGUARD/docs/experiments/M3_5_Run01_normal_flight_report.md)

---

## 1. Experiment Objectives

Stage B investigates actual **PX4 SITL + Gazebo Harmonic (`gz_x500`)** sensor-failure behavior when PX4's built-in failure-injection subsystem injects simulated GNSS and IMU failures into live estimator and MAVLink pipelines.

Specifically, Stage B measures:
1. How simulated failures propagate from driver/bridge producers (`GZBridge`, `PX4Accelerometer`, `PX4Gyroscope`) into MAVLink telemetry (`GPS_RAW_INT`, `GLOBAL_POSITION_INT`, `LOCAL_POSITION_NED`, `HIGHRES_IMU`, `ESTIMATOR_STATUS`, `SYS_STATUS`, `HEARTBEAT`, and `STATUSTEXT`).
2. How EKF2, `gnss_checks`, and `commander` distinguish sensor loss, quality degradation, estimator rejection/fallback, and navigation/failsafe state transitions.
3. How real closed-loop PX4 SITL responses compare against Stage A offline CSV perturbations.

This milestone is strictly an open-science simulator study — **not** real-world RF GPS spoofing detection, autonomous flight control, or Stage M3.8 anomaly classification.

---

## 2. Inspected PX4 & Gazebo Environment

Verified directly against [`~/PX4-Autopilot`](file:///home/sejal/PX4-Autopilot) and the live disarmed SITL session:

| Component | Verified Value / Location |
|---|---|
| **PX4 Firmware Repo** | `/home/sejal/PX4-Autopilot` (`HEAD`: `96e2f636609bff70247b79b21d371898b87cbd75`, grafted `main`) |
| **Gazebo Version** | `Gazebo Sim, version 8.16.0` |
| **Airframe / World** | `gz_x500` (`4001_gz_x500`, quadrotor, `worlds/default.sdf`, startup `make px4_sitl gz_x500`) |
| **Simulated Sensors Active** | `SIM_GZ_EN_IMU=1`, `SIM_GZ_EN_GPS=1`, `SIM_GZ_EN_MAG=1`, `SIM_GZ_EN_BARO=1`, `SIM_GPS_USED=10` (1 IMU instance, 1 GNSS instance on `x500`) |
| **Failure Injection Build & Init** | `CONFIG_MODULES_FAILURE_INJECTION_MANAGER=y` in `px4_sitl_default`; `init.d-posix/rcS` sets `SYS_FAILURE_EN = 1` default and starts `failure_injection_manager` at boot |
| **Live Failure Params (Verified Read-Only)** | `SYS_FAILURE_EN=1`, `SYS_FAIL_GPS_WRG=2` (`2D Fix`), `SYS_FAIL_GPS_JAM=0` (`Unchanged`), `SYS_FAIL_A_BIAS=0.2 m/s²`, `SYS_FAIL_A_NOISE=1.0 m/s²`, `SYS_FAIL_A_DRIFT=0.005 m/s³`, `SYS_FAIL_G_BIAS=0.01 rad/s`, `SYS_FAIL_G_NOISE=0.05 rad/s`, `SYS_FAIL_G_DRIFT=0.001 rad/s²` |
| **Live EKF2 / Commander Params** | `EKF2_GPS_CTRL=7`, `EKF2_GPS_MODE=0`, `EKF2_GPS_P_NOISE=0.5`, `EKF2_GPS_V_NOISE=0.3`, `EKF2_GPS_P_GATE=5.0`, `EKF2_GPS_V_GATE=5.0`, `EKF2_NOAID_TOUT=5000000 us` (5.0 s), `EKF2_HGT_REF=1`, `EKF2_IMU_CTRL=7`, `EKF2_BARO_CTRL=1`, `COM_ARM_WO_GPS=1`, `COM_POS_FS_EPH=5.0`, `COM_POS_LOW_ACT=3`, `NAV_RCL_ACT=2`, `NAV_DLL_ACT=2` |
| **MAVLink Ports** | Collector (passive RX): `udpin:0.0.0.0:14540`; GCS control / mission / command TX: `udpout:127.0.0.1:18570` |

**No persistent PX4 parameters need modification** to run core `SYS_FAILURE_EN` failure injection in SITL (`SYS_FAILURE_EN=1` is already active by default). Any non-default `SYS_FAIL_*` amplitude tuning would require explicit operator approval first.

---

## 3. Verified PX4 Failure-Injection Mechanisms & Exact Interfaces

Inspected in `FailureInjectionManager.cpp`, `FailureTable.cpp`, `FailureInjection.hpp/.cpp`, `GZBridge.cpp`, `PX4Accelerometer.cpp`, `PX4Gyroscope.cpp`, `GPS_RAW_INT.hpp`, `HIGHRES_IMU.hpp`, and `gps_control.cpp`.

### 3.1 Command Interface

- **MAVLink Command:** `MAV_CMD_INJECT_FAILURE` (`command = 420`) sent via `COMMAND_LONG` on GCS link `udpout:127.0.0.1:18570` (`target_system=1`, `target_component=1`):
  - `param1`: Failure unit (`4` = `FAILURE_UNIT_SENSOR_GPS`, `1` = `FAILURE_UNIT_SENSOR_ACCEL`, `0` = `FAILURE_UNIT_SENSOR_GYRO`, `2` = `MAG`, `3` = `BARO`)
  - `param2`: Failure type (`0` = `OK` clear, `1` = `OFF`, `2` = `STUCK`, `3` = `GARBAGE`, `4` = `WRONG`, `8` = `DRIFT`)
  - `param3`: `0.0` (all instances; or `1.0` for primary instance; `NaN` selects `param4` bitmask)
  - PX4 responds with `COMMAND_ACK(command=420, result=MAV_RESULT_ACCEPTED=0)` and `STATUSTEXT` warning (`"Injected: <unit> <type>, ..."` / `"Cleared: <unit>, ..."`).
- **PX4 Console Equivalent (`build/px4_sitl_default/bin/px4-failure`):** `failure <unit> <type>` (e.g. `failure gps off`, `failure gps ok`).

### 3.2 Supported Matrix (`FailureTable::isSupported`)

| Unit | `OK (0)` | `OFF (1)` | `STUCK (2)` | `GARBAGE (3)` | `WRONG (4)` | `DRIFT (8)` | `SLOW`/`DELAYED`/`INTERMITTENT` |
|---|---|---|---|---|---|---|---|
| **GPS (`4`)** | Yes | Yes | Yes | No | Yes | No | **No (`UNSUPPORTED`)** |
| **Accel (`1`)** | Yes | Yes | Yes | Yes | Yes | Yes | **No (`UNSUPPORTED`)** |
| **Gyro (`0`)** | Yes | Yes | Yes | Yes | Yes | Yes | **No (`UNSUPPORTED`)** |
| **Baro (`3`) / Mag (`2`)** | Yes | Yes | Yes | No | No | No | **No (`UNSUPPORTED`)** |

**Unsupported GPS fault classes in this PX4 build:** `DRIFT`, `GARBAGE`, `SLOW`, `DELAYED`, and `INTERMITTENT` are NOT supported on `FAILURE_UNIT_SENSOR_GPS` — there is **no built-in gradual GPS position spoofing/drift command** in PX4 SITL.

### 3.3 Exact Internal & MAVLink Effects per Supported Mechanism

#### A. GPS `OFF` (`gps off`: unit=4, type=1)
- **Where it acts:** `GZBridge::navSatCallback` calls `failure_injection::process_gnss()`, which returns `false` and **suppresses `_sensor_gnss_pub[0].publish()`** (driver/bridge producer output).
- **Expected `GPS_RAW_INT` effect:** Normal 30 Hz stream stops; after `kNoGpsSendInterval = 1_s` (`GPS_RAW_INT.hpp`), PX4 falls back to **1 Hz `GPS_RAW_INT`** with `fix_type = 0` (`NO_GPS`), `lat=0`, `lon=0`, `alt=0`, `eph/epv/vel/cog = UINT16_MAX`, `satellites_visible = UINT8_MAX` (`255`).
- **Expected EKF2 & System effect:** `ekf2` detects `"GNSS data stopped"` after timeout, stops GNSS pos/vel fusion (`stopGnssFusion()`), updates `ESTIMATOR_STATUS` flags (loses GNSS aiding / enters dead-reckoning or constant-position mode after `EKF2_NOAID_TOUT=5 s`), clears `SYS_STATUS` GPS health bit (`MAV_SYS_STATUS_SENSOR_GPS`), and triggers position-loss handling (`COM_POS_LOW_ACT=3`) if airborne.
- **Reversibility:** Fully reversible via `failure gps ok` (`MAV_CMD_INJECT_FAILURE(4, 0, 0)`). Confirmed clean once `sensor_gnss` resumes, `fix_type=3`, and `SYS_STATUS` prearm/GPS health returns.

#### B. GPS `STUCK` (`gps stuck`: unit=4, type=2)
- **Where it acts:** `failure_injection::process_gnss()` overwrites `sensor_gnss` with the **last healthy pre-fault `sensor_gnss_s` sample**, while updating `timestamp` and `timestamp_sample` to current `hrt_absolute_time()`.
- **Expected `GPS_RAW_INT` effect:** Continues publishing at **30 Hz** with `fix_type = 3`, `satellites_visible = 10`, `eph = 0.7`, `h_acc = 0.9 m`, **frozen `lat`, `lon`, `alt`, `vel`, and `cog`**.
- **Expected EKF2 & Motion Requirement:**
  - **On stationary ground (disarmed):** Vehicle truth position does not move, so frozen GNSS agrees with truth (`horizontal_residual_m` only freezes ~cm Gazebo noise; no innovation growth).
  - **In flight (armed motion required):** True vehicle state diverges from frozen `sensor_gnss`, causing EKF2 horizontal position & velocity innovation ratios (`est_pos_horiz_ratio`, `est_vel_ratio`) to climb past `EKF2_GPS_P_GATE=5.0` / `EKF2_GPS_V_GATE=5.0`, triggering EKF2 innovation rejection, `stopGnssFusion()`, or `GPS glitch` / failsafe transitions.
- **Reversibility:** Fully reversible via `failure gps ok`.

#### C. GPS `WRONG` (`gps wrong`: unit=4, type=4)
- **Where it acts:** `failure_injection::process_gnss()` leaves `latitude`, `longitude`, `altitude_msl`, `vel_*`, `eph`, and `satellites_used` **COMPLETELY UNTOUCHED**! It overwrites ONLY:
  - `sensor_gnss.fix_type = SYS_FAIL_GPS_WRG` (default `2` = `2D Fix`), and
  - `sensor_gnss.jamming_state = SYS_FAIL_GPS_JAM` (when non-zero; default `0` = `Unchanged`).
- **Expected `GPS_RAW_INT` & EKF2 effect:**
  - `GPS_RAW_INT` continues at 30 Hz reporting true coordinates/speed, with **`gps_fix_type = 2`**.
  - **Critical design contrast:** `lib/gnss/gnss_checks.cpp` fails `CHECK_FIX` whenever `fix_type < 3`, causing EKF2 to log `"GNSS quality poor - stopping use"` and drop GNSS fusion; meanwhile `telemetry_collector.py`'s `is_gps_position_valid()` (`fix_type >= 2`) still flags `gps_position_valid = True`.
  - **Does NOT shift GPS coordinates** and is **NOT** a position spoofing/drift mechanism.
- **Reversibility:** Fully reversible via `failure gps ok`.

#### D. IMU Failures (`accel` / `gyro`: unit=1 / unit=0)
- **Where it acts:** `GZBridge::imuCallback` -> `PX4Accelerometer` / `PX4Gyroscope` -> `failure_injection::process_imu()`.
  - `WRONG (4)`: Adds constant equal-axis bias `[b, b, b]` (`SYS_FAIL_A_BIAS = 0.2 m/s²` or `SYS_FAIL_G_BIAS = 0.01 rad/s`) to all 3 axes **before** EKF2 & `vehicle_imu`. Note that `MavlinkStreamHighresIMU` publishes `(imu_delta / dt) - estimator_sensor_bias`, so EKF2's dynamic bias estimator can partially absorb small constant biases in `HIGHRES_IMU` over time!
  - `GARBAGE (3)`: Adds bounded uniform random noise (`±1.0 m/s²` accel, `±0.05 rad/s` gyro per axis) — cannot be absorbed by a constant EKF2 bias state.
  - `DRIFT (8)`: Linearly ramps equal-axis bias (`0.005 m/s³` accel, `0.001 rad/s²` gyro).
  - `STUCK (2)` / `OFF (1)`: Freezes or suppresses **the single IMU (`SIM_GZ_EN_IMU = 1`)** on `gz_x500`. **CRITICAL SAFETY LIMIT:** Injecting IMU `OFF` or `STUCK` while armed on a single-IMU quadrotor starves EKF2 propagation and attitude control, inducing an uncontrolled crash in SITL.
- **Verified Live Handshake (Phase 1 Smoke Check, Disarmed):**
  - `MAV_CMD_INJECT_FAILURE(4, 4, 0)` returned `COMMAND_ACK(result=0)`, emitted `STATUSTEXT` `"Injected: gps wrong, all instances"`, shifted `GPS_RAW_INT.fix_type` `3 -> 2`; clearing with `(4, 0, 0)` returned `COMMAND_ACK(result=0)`, emitted `"Cleared: gps, all instances"`, and restored `fix_type = 3`.

---

## 4. Preflight Checks & Telemetry Streams

### 4.1 Preflight Checks (Before Every Run)
1. Confirm ` ~/PX4-Autopilot` `gz_x500` SITL is running cleanly and no lingering `telemetry_collector.py` process holds port `14540`.
2. Confirm target CSV and `.meta.json` paths under `data/experiments/m3_7b/` do **not** exist (`overwrite=False` safety).
3. Verify pre-run SHA-256 of protected baseline (`baseline_normal_run01_flight_20261207.csv`) and Stage A datasets.
4. Confirm vehicle is disarmed (`MAV_MODE_FLAG_SAFETY_ARMED == 0`) with healthy PX4 `HEARTBEAT`, `GPS_RAW_INT` (`fix_type >= 3`, `satellites_visible >= 8`, `hdop <= 2.0`), `ESTIMATOR_STATUS` ratios `<= 0.5`, and `SYS_STATUS` `PREARM_CHECK` passing.

### 4.2 Collected Telemetry & Metadata
- **Collector:** Unmodified [`telemetry_collector.py`](file:///home/sejal/NAVGUARD/telemetry_collector.py) (`udpin:0.0.0.0:14540`, `integrity_v2.1`, 86 columns, 8 required streams: `HEARTBEAT`, `SYS_STATUS`, `GPS_RAW_INT`, `GLOBAL_POSITION_INT`, `ATTITUDE`, `LOCAL_POSITION_NED`, `HIGHRES_IMU`, `ESTIMATOR_STATUS`).
- **Companion Controller Metadata (`.meta.json`):** Records `experiment_id`, PX4 version & commit, Gazebo version, vehicle model, pre/post timestamps (UTC & monotonic), exact `MAV_CMD_INJECT_FAILURE` activation/deactivation timestamps & ACKs, expected vs observed effect, `STATUSTEXT` events, `EXTENDED_SYS_STATE` / armed state transitions, recovery verification, and SHA-256 digests.

---

## 5. Experiment Matrix & Current Execution Status

| Experiment ID | Output Files (`data/experiments/m3_7b/`) | Condition / Fault | Vehicle State | Status |
|---|---|---|---|---|
| `sitl_gps_loss` | `sitl_gps_loss.csv` + `.meta.json` | `gps off` (`unit=4, type=1`) | **Disarmed ground** (`12/18/15 s`) | **Executed & Verified** (`recovery_verified=True`) |
| `sitl_gps_wrong` | `sitl_gps_wrong.csv` + `.meta.json` | `gps wrong` (`unit=4, type=4`) | **Disarmed ground** (`12/18/15 s`) | **Executed & Verified** (`recovery_verified=True`) |
| `sitl_imu_accel_garbage` | `sitl_imu_accel_garbage.csv` + `.meta.json` | `accel garbage` (`unit=1, type=3`) | **Disarmed ground** (`12/18/15 s`) | **Executed & Verified** (`recovery_verified=True`) |
| `sitl_imu_gyro_garbage` | `sitl_imu_gyro_garbage.csv` + `.meta.json` | `gyro garbage` (`unit=0, type=3`) | **Disarmed ground** (`12/18/15 s`) | **Executed & Verified** (`recovery_verified=True`) |
| `sitl_gps_stuck_handshake` | `sitl_gps_stuck_handshake.csv` + `.meta.json` | `gps stuck` (`unit=4, type=2`, verification only) | **Disarmed ground** (`8/8/8 s`) | **Executed & Verified** *(handshake & freeze only)* |
| `sitl_normal_control` | `sitl_normal_control.csv` + `.meta.json` | No failure (`OK`) | **Armed flight** | **Pending separate approval** |
| `sitl_gps_stuck` *(in-flight)* | `sitl_gps_stuck.csv` + `.meta.json` | `gps stuck` (`unit=4, type=2`) | **Armed flight** | **Pending separate approval** |

*(Empirical EKF2 note from disarmed runs: while stationary on the ground, nominal `ESTIMATOR_STATUS.flags = 959` includes bit `7` (`128`, `const_pos_mode`) because `ekf_helper.cpp` sets it whenever `vehicle_at_rest` is true; `gps off`/`wrong` drop horizontal aiding flags (`959 -> 933 -> 165`), whereas `gyro garbage` flips `vehicle_at_rest` to false (`959 -> 831`).)*

---

## 6. Recovery Procedure & Acceptance Criteria

1. **Immediate Clear:** After the injection window (or on any unexpected estimator/attitude instability or `mission_runner` failsafe trigger), immediately transmit `MAV_CMD_INJECT_FAILURE(unit, FAILURE_TYPE_OK=0, 0)`.
2. **Armed Abort Handling:** If airborne during an injected fault triggers PX4 failsafe (`NAV_DLL_ACT` / `COM_POS_LOW_ACT` land/descend) or operator abort, maintain `1 Hz` GCS heartbeat, restore sensor (`OK`), and monitor until `ON_GROUND` & disarmed (or issue `AUTO.LAND` / `AUTO.RTL` once sensor/estimator aiding recovers).
3. **Experiment Acceptance Criteria:**
   - Unique CSV & `.meta.json` written; protected baseline & Stage A files hash-verified unchanged.
   - Zero `telemetry_collector.py` schema errors (`load_telemetry_csv()` & `analyze_telemetry_quality()` clean).
   - Valid `COMMAND_ACK` (`result=0`) and `STATUSTEXT` confirmation for both activation and recovery.
   - Measurable, documented response (or justified invariance, e.g., stationary `gps stuck` vs in-flight `gps stuck`) across GPS, IMU, EKF2, and system health channels, plus verified post-clear return to nominal state.

---

## 7. Known Limitations

- Single-IMU (`SIM_GZ_EN_IMU=1`) and single-GPS (`SIM_GZ_EN_GPS=1`) airframe (`gz_x500`): cannot test redundant IMU/GPS failover/voting without modifying PX4 model/airframe config.
- `GPS WRONG` in PX4 `96e2f636` degrades `fix_type` (and optionally `jamming_state`), NOT coordinates; gradual coordinate spoofing has no native PX4 failure command here.
- Telemetry CSV omits `STATUSTEXT` and `GNSS_INTEGRITY`; these must be captured in the companion GCS metadata JSON.
- `HIGHRES_IMU` subtracts EKF2's `estimator_sensor_bias` output, coupling IMU telemetry to estimator state.
