# NAVGUARD M3.7 (Stage B) — Disarmed PX4 SITL Fault-Injection Results & Stage A Comparison

- **Protocol Reference:** [`docs/M3_7B_sitl_fault_injection_protocol.md`](file:///home/sejal/NAVGUARD/docs/M3_7B_sitl_fault_injection_protocol.md)
- **Runner & Analyzer:** [`telemetry_analysis/sitl_fault_experiments.py`](file:///home/sejal/NAVGUARD/telemetry_analysis/sitl_fault_experiments.py)
- **Verification Suite:** [`tests/test_sitl_fault_experiments.py`](file:///home/sejal/NAVGUARD/tests/test_sitl_fault_experiments.py)
- **Execution Scope Completed:** **Disarmed Ground Experiments Only** (`vehicle_ever_armed = False`, `armed_heartbeat_count = 0` across all `5` runs). **Zero armed flights, zero persistent PX4 parameter writes, and zero PX4 source edits were performed.**

---

## 1. Environment & Provenance Verified

| Item | Verified Value |
|---|---|
| **PX4 Firmware Commit** | `96e2f636609bff70247b79b21d371898b87cbd75` (`/home/sejal/PX4-Autopilot`) |
| **Gazebo Version** | `Gazebo Sim, version 8.16.0` |
| **Vehicle / Startup** | `gz_x500` (`make px4_sitl gz_x500`, `SIM_GZ_EN_IMU=1`, `SIM_GZ_EN_GPS=1`) |
| **Failure Command** | MAVLink `MAV_CMD_INJECT_FAILURE` (`cmd=420`) via `udpout:127.0.0.1:18570`; passive collector `telemetry_collector.py` on `udpin:0.0.0.0:14540` (`integrity_v2.1`, 86 cols) |
| **Protected Baselines** | Pre/post `sha256sum` verified unchanged for `baseline_normal_run01_flight_20261207.csv` (`9f0800f9...a730`), legacy baselines, and all 8 M3.7 Stage A CSVs/manifests |

---

## 2. Executed Disarmed Datasets & Evidence Summary (`data/experiments/m3_7b/`)

| Experiment ID | Fault (`cmd=420`) | Rows | Activation -> Clear (UTC) | `COMMAND_ACK` & `STATUSTEXT` Evidence | Dataset SHA-256 | Recovery Verified |
|---|---|---:|---|---|---|---|
| `sitl_gps_loss` | `unit=4 (gps), type=1 (off)` | `11,688` | `11:29:23.890Z` -> `11:29:41.898Z` | Inject `ACK=0`, Clear `ACK=0`; `"Injected: gps off, all instances"`, `"Cleared: gps, all instances"` | `287f660288d6e2eb03342264c60a47274ba8d451f256df312f73bae058a1de02` | **Yes** |
| `sitl_gps_wrong` | `unit=4 (gps), type=4 (wrong)` | `12,216` | `11:30:21.889Z` -> `11:30:39.905Z` | Inject `ACK=0`, Clear `ACK=0`; `"Injected: gps wrong, all instances"`, `"Preflight: GPS fix too low"` (`x3`), `"Cleared: gps, all instances"` | `d2aa374d82909cab936c1b6e11992d6e57d52c9650ca9872d541b0f8635ec0bc` | **Yes** |
| `sitl_imu_accel_garbage` | `unit=1 (accel), type=3 (garbage)` | `12,213` | `11:31:21.917Z` -> `11:31:39.933Z` | Inject `ACK=0`, Clear `ACK=0`; `"Injected: accel garbage, all instances"`, `"Cleared: accel, all instances"` | `e3dfa00959a5b9ce796a7f3ab0bde83d88808dd6e4f605bf5777e68ba5049a08` | **Yes** |
| `sitl_imu_gyro_garbage` | `unit=0 (gyro), type=3 (garbage)` | `12,216` | `11:32:21.939Z` -> `11:32:39.957Z` | Inject `ACK=0`, Clear `ACK=0`; `"Injected: gyro garbage, all instances"`, `"Cleared: gyro, all instances"` | `a1c746ec3055a434a0a23f00221c4bead88bbb6d5c5c0887d2cd2d598c13d8e4` | **Yes** |
| `sitl_gps_stuck_handshake` *(verification only)* | `unit=4 (gps), type=2 (stuck)` | `6,615` | `11:33:17.974Z` -> `11:33:25.980Z` | Inject `ACK=0`, Clear `ACK=0`; `"Injected: gps stuck, all instances"`, `"Cleared: gps, all instances"` | `77153cb34c3ed443d441b2c764f93708c50af6b5a0658d7a49150a9c7a5cacb1` | **Yes** |

All 5 CSVs include every one of the 8 collector streams (`HEARTBEAT`, `SYS_STATUS`, `GPS_RAW_INT`, `GLOBAL_POSITION_INT`, `ATTITUDE`, `LOCAL_POSITION_NED`, `HIGHRES_IMU`, `ESTIMATOR_STATUS`), zero missing expected fields, and `armed = 0` throughout.

---

## 3. Observed Telemetry Responses by Category

### 3.1 `sitl_gps_loss` (`gps off`)
- **Sensor / Driver Effect (`GPS_RAW_INT`):** Pre-fault (`12.72 s`) streamed at **`30.03 Hz`** (`382` rows, `fix_type=3`, `valid=True`, Gazebo noise span `0.122 m N × 0.105 m E`). During the `18.0 s` fault window, `GZBridge` suppressed `sensor_gnss`, causing `MavlinkStreamGPSRawInt` to drop to **`0.94 Hz`** (`17` fallback `NO_GPS` packets, ALL `fix_type=0`, `gps_position_valid=False`, coordinate span `0.0 m`).
- **Estimator Response (`ESTIMATOR_STATUS`):** `est_flags` transitioned `959` (`13/13` pre) → `933` (`2` msgs: `vel_horiz`, `pos_horiz_rel`, `pos_horiz_abs` cleared) → `165` (`11/18` msgs: `pred_pos_horiz_rel` and `pred_pos_horiz_abs` cleared after `EKF2_NOAID_TOUT = 5.0 s`). Because the vehicle was stationary (`vehicle_at_rest`), `est_pos_horiz_accuracy_m` median shifted from **`0.152653 m` → `0.016488 m`** under synthetic rest constraints, while innovation ratios stayed low (`vel_ratio max = 0.00961`, `pos_horiz_ratio max = 0.00676`).
- **System / Detector Response:** `SYS_STATUS` cleared `MAV_SYS_STATUS_SENSOR_GPS` in `sys_sensors_present` and `sys_sensors_enabled` (`36` healthy → `54` unhealthy) and cleared `xy_pos_ctrl` and `prearm_check` in `sys_sensors_health` (`26` healthy, `64` unhealthy), **while leaving `MAV_SYS_STATUS_SENSOR_GPS` bit `32` set in `sys_sensors_health` (`90/90`)**. M3.4.1 logged 1 aggregate warning (`NAV_GPS_INVALID_FIX_EXCLUDED`, `sample_count = 17`) and `0` consistency faults; M3.3.3 skipped the `17` invalid rows cleanly (`consistent = 832`).
- **Recovery (`14.997 s`):** Restored `30.01 Hz` (`450/450` `fix_type=3`), `est_flags = 959` (`14/15` msgs after brief re-acquisition), `est_pos_horiz_accuracy_m = 0.15167 m`, and nominal `SYS_STATUS`.

### 3.2 `sitl_gps_wrong` (`gps wrong`, `SYS_FAIL_GPS_WRG = 2`)
- **Sensor Quality vs Coordinates (`GPS_RAW_INT`):** Stream rate stayed **`30.04 Hz`** (`541` rows) with normal Gazebo position noise (`0.089 m N × 0.098 m E`) and velocity; ONLY `gps_fix_type` downgraded **`3 → 2`** (`2D Fix`).
- **Estimator & System Response:** Identical EKF2 GNSS rejection sequence (`est_flags`: `959 → 933 → 165`; `est_pos_horiz_accuracy_m` median `0.15203 → 0.015567 m`). Unlike `gps off`, Commander emitted `STATUSTEXT` **`"Preflight: GPS fix too low"`** (×3) and immediately set `SYS_STATUS` `sys_sensors_health` `gps` **unhealthy (`0/90`)** alongside `xy_pos_ctrl` / `prearm_check` (`64` unhealthy).
- **Critical NAVGUARD Gap Identified:** Because [`telemetry_collector.py`](file:///home/sejal/NAVGUARD/telemetry_collector.py#L147-L154) defines `is_gps_position_valid()` as `fix_type >= 2`, all `541` downgraded `2D Fix` samples stayed marked `gps_position_valid = True`, M3.3.3 emitted `consistent: 541` (median `0.031693 m`), and **M3.4.1 emitted `0` anomaly events** even while PX4 EKF2 completely rejected GNSS aiding!
- **Recovery (`15.008 s`):** `fix_type = 3` (`450/450`), `hlth_gps = 75/75` healthy, `est_flags = 959` (`14/15`).

### 3.3 `sitl_imu_accel_garbage` (`accel garbage`, `±1.0 m/s²` noise)
- **IMU / M3.6 Feature Response (`HIGHRES_IMU`):** `accel_norm_mps2` P95 increased `9.816392 → 10.512066 m/s²`; **`ned_specific_force_vert_residual_mps2`** P95 increased by ~100× from **`0.006784 → 0.677850 m/s²`** (`max = 0.964796 m/s²`). Gyro features remained unaffected (`gyro_norm` median `0.000972 → 0.000965 rad/s`).
- **Estimator & System Response:** `est_vel_ratio` max rose slightly (`0.013772 → 0.029651`), `est_pos_horiz_ratio` max `0.007417 → 0.011774`; `est_flags` remained `959` (`18/18`), `accel_error` stayed `False`, and `SYS_STATUS` `accel_3d` / `prearm_check` stayed `90/90` healthy.
- **Recovery (`14.993 s`):** `ned_specific_force_vert_residual_mps2` P95 recovered immediately to `0.006339 m/s²`.

### 3.4 `sitl_imu_gyro_garbage` (`gyro garbage`, `±0.05 rad/s` noise)
- **IMU / M3.6 Feature Response (`HIGHRES_IMU`):** `gyro_norm_rad_s` median jumped **`0.000967 → 0.033202 rad/s`** (`P95 = 0.052453 rad/s`), and **`gyro_vs_att_rate_vector_diff_rad_s`** jumped from median `0.001144` (`P95 = 0.002017`) to **`0.037312 rad/s`** (`P95 = 0.065305`, `max = 0.086313 rad/s`). Accelerometer features stayed untouched (`accel_norm` median `9.808299 m/s²`).
- **Estimator Side-Effect (`ESTIMATOR_STATUS`):** Adding `±0.05 rad/s` gyro noise defeated EKF2's stationary `vehicle_at_rest` detector (`ekf_helper.cpp:773`), clearing bit `7` (`128`, `const_pos_mode`) so `est_flags` switched from `959 → 831` (`17/18` messages) even though the X500 never moved! Innovation ratios ticked upward slightly (`est_vel_ratio` max `0.011497 → 0.026142`, `est_mag_ratio` max `0.011504 → 0.019856`). Zero `SYS_STATUS` faults or `M3.4.1` events.
- **Recovery (`15.005 s`):** Restored `gyro_norm_rad_s` median `0.000966 rad/s`, `gdiff_p95 = 0.002068 rad/s`, and `est_flags = 959` (`13/15` msgs).

### 3.5 `sitl_gps_stuck_handshake` (`gps stuck`, Disarmed Handshake & Recovery Only)
- **What Was Verified:** Command acceptance (`COMMAND_ACK = 0`), `STATUSTEXT` (`"Injected: gps stuck..."`, `"Cleared: gps..."`), raw `GPS_RAW_INT` `30.12 Hz` rate preservation, and coordinate freeze (`lat_span_m = 0.0`, `lon_span_m = 0.0` vs nominal `0.100 m N × 0.105 m E` Gazebo random walk).
- **Why Stationary Result Is Not a Fault-Detection Test:** Because the disarmed vehicle did not translate, true position stayed within centimeters of the frozen sample (`M3.3.3` median residual `0.06419 m`, `est_pos_horiz_ratio max = 0.014403`). **No navigation-divergence or EKF2 rejection claim is made from this stationary check**; testing genuine `gps stuck` divergence requires an approved moving flight.

---

## 4. Stage A (Offline CSV) vs Stage B (Disarmed PX4 SITL) Comparison

| Fault Scenario | Stage A (Offline Flight Copy) | Stage B (Disarmed PX4 SITL) | Same Underlying Failure? & Key Differences |
|---|---|---|---|
| **GPS Constant Offset** (`+25 m` E) | Direct `GPS_RAW_INT` `lat/lon` perturbation in Run01 cruise (`M3.3.3` `25.04 m`, `divergent: 625`) | **Not natively supported** in PX4 `FailureTable` (`GPS` has no offset/spoof mode) | **No.** PX4 has no native coordinate-offset injection; Stage A isolates horizontal coordinate residuals whereas Stage B cannot reproduce coordinate spoofing without modifying PX4/Gazebo. |
| **GPS Gradual Drift** (`0 -> +40 m` N) | Linear `GPS_RAW_INT` coordinate ramp (`host_residual_rate_mps` `+1.28 m/s`) | **Not supported** (`GPS DRIFT` is `UNSUPPORTED` in PX4 `96e2f636`) | **No.** Verified unsupported in PX4 `FailureTable`. |
| **GPS Loss** (`missing_data` vs `gps off`) | Stage A nulled `lat/lon/alt/vel/cog/gps_position_valid` at `30 Hz` (`315` rows); EKF2 outputs stayed nominal | `GZBridge` suppressed `sensor_gnss`; `GPS_RAW_INT` fell to `0.94 Hz NO_GPS` (`17` rows); EKF2 dropped horiz aiding (`est_flags 959->933->165`); `SYS_STATUS` updated | **Partially / Different layer.** Stage B reproduces real driver-timeout fallback (`0.94 Hz NO_GPS`) and closed-loop EKF2 `const_pos_mode`/health transitions that open-loop Stage A cannot produce. |
| **GPS Quality / Invalid** (`invalid_measurement` vs `gps wrong`) | Stage A wrote `(95°, 185°)` out-of-range WGS-84 coordinates (`M3.3.3` rejected `160` pairs) | PX4 `gps wrong` kept real coords/speed untouched and downgraded `gps_fix_type: 3 -> 2` (`SYS_FAIL_GPS_WRG=2`); EKF2 dropped GPS while NAVGUARD `fix_type>=2` kept it `valid=True` | **No (distinct failure modes).** Stage A tested coordinate bounds; Stage B tested GNSS fix-quality rejection and uncovered NAVGUARD's `fix_type == 2` blind spot. |
| **GPS Position Freeze** (`gps stuck`) | Froze `GPS_RAW_INT` coords during `30 m × 30 m` cruise (`M3.3.3` `41.74 m`, `divergent: 517`) | Disarmed handshake/freeze confirmed `(0.0, 0.0) m` coordinate span at `30.12 Hz`; vehicle stationary so no position divergence occurred | **Mechanism matches at driver layer**, but navigation divergence requires armed moving flight (pending separate approval). |
| **IMU Disturbance** (`accel`/`gyro`) | Stage A added open-loop single-axis `Z` bias (`+1.5 m/s²`, `+0.25 rad/s`) & `+12 m/s²` spike; `ATTITUDE` stayed untouched | `PX4Accelerometer` / `PX4Gyroscope` added uniform 3-axis noise (`±1.0 m/s²`, `±0.05 rad/s`) **upstream of EKF2 & `HIGHRES_IMU`**, triggering `M3.6` residuals AND flipping `est_flags 959 -> 831` on gyro noise | **Yes at M3.6 residual level**, **differently coupled:** Stage B propagates IMU noise into EKF2 ratios & `vehicle_at_rest` logic (`831`) and notes `HIGHRES_IMU` subtracts `estimator_sensor_bias`. |

---

## 5. Limitations, Unresolved Safety Considerations & M3.8 Recommendations

1. **Limitations of Disarmed Runs:** Stationary experiments cannot measure closed-loop flight-controller tracking errors, failsafe transitions (`NAV_DLL_ACT` / `COM_POS_LOW_ACT` land/RTL), `gps stuck` innovation growth (`est_pos_horiz_ratio`), or in-flight `HIGHRES_IMU` EKF bias absorption. `telemetry_collector.py` also omits `STATUSTEXT` and `GNSS_INTEGRITY` from CSV logs.
2. **Unresolved Safety Considerations Before Any Armed Stage B Flight:**
   - **Single-IMU `gz_x500` (`SIM_GZ_EN_IMU=1`):** Never inject IMU `off` or `stuck` while armed (guaranteed estimator starvation / crash). Armed IMU testing should remain limited to bounded `garbage` / `wrong` with continuous heartbeat & immediate `FAILURE_TYPE_OK` abort-on-tilt/altitude triggers.
   - **Airborne GNSS Loss / Stuck / Wrong:** Dropping GPS aiding for >`5 s` (`EKF2_NOAID_TOUT`) in `AUTO.MISSION` will trigger PX4 position-loss failsafe (`COM_POS_LOW_ACT=3`), potentially descending or holding altitude; any armed fault run must use supervised hover/short box bounds with instant `OK` restoration + manual/runner RTL/LAND verification.
3. **Recommendations for M3.8 Multi-Sensor Anomaly Detection:**
   - Fix NAVGUARD's GNSS validity criterion or distinguish `fix_type == 2` (`2D_FIX`) vs `fix_type >= 3` (`3D_FIX`), because PX4 EKF2 rejects `2D_FIX` while current collector telemetry still marks `gps_position_valid = True`.
   - Combine M3.3.3 horizontal/rate features, M3.6 IMU-vs-attitude residuals (`ned_specific_force_vert_residual_mps2`, `gyro_vs_att_rate_vector_diff_rad_s` — both proven sensitive in live PX4 `garbage` runs), `GPS_RAW_INT` stream rate drop / `NO_GPS` detection, and EKF2 `est_flags` (`pos_horiz_abs_good`, `pred_pos_horiz_abs`, `vel_horiz_good`) + `SYS_STATUS` `gps`/`xy_pos_ctrl` monitoring.
   - Do **not** treat `ESTIMATOR_CONST_POS_MODE` (`bit 7 = 128`) as an anomaly alone, because PX4 `96e2f636` sets it whenever `vehicle_at_rest` is true on healthy ground telemetry (`flags = 959`).
