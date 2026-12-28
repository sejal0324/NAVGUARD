# NAVGUARD M3.6 — Multi-Sensor Feature Implementation Plan

- **Milestone:** M3.6 — Explainable Multi-Sensor Consistency Feature Engineering
- **Core Research Question:** *"Can explainable multi-sensor consistency analysis identify navigation anomalies that are not apparent from GPS-versus-fused-position comparison alone?"*
- **Prerequisite Gate:** Completion and independent acceptance of M3.5 normal baseline runs (`Run01` **`ACCEPTED`**; `Run02` & `Run03` **`PENDING`**). Final feature thresholds must wait until `Run01`–`Run03` are aggregated without weakening M3.5 gates.
- **Governing Codebase:** Read-only architecture grounded in [`schema.py`](file:///home/sejal/NAVGUARD/telemetry_analysis/schema.py) (`integrity_v2.1`), [`loader.py`](file:///home/sejal/NAVGUARD/telemetry_analysis/loader.py), [`alignment.py`](file:///home/sejal/NAVGUARD/telemetry_analysis/alignment.py), [`navigation_features.py`](file:///home/sejal/NAVGUARD/telemetry_analysis/navigation_features.py), and [`anomaly_detector.py`](file:///home/sejal/NAVGUARD/telemetry_analysis/anomaly_detector.py).
- **Evidence Base:** Direct empirical telemetry inspection of accepted Run01 ([`baseline_normal_run01_flight_20261207.csv`](file:///home/sejal/NAVGUARD/data/baseline_normal_run01_flight_20261207.csv), `124,576` records). No M3.6 code is implemented in this document.

---

## 1. Available Signals and Actual Empirical Data Quality (`Run01` Inspected)

Every stream in `Run01` comes from `(src_system=1, src_component=1)` in a single continuous monotonic capture (`466.60140374 s`, `100.0%` expected completeness, `0` out-of-order timestamps). Inspection of unique value counts (`nunique`), `std`, and update masks reveals critical distinctions between active hardware telemetry, cached channels, coupled EKF2 outputs, SITL constants, and unpopulated fields:

### 1.1 `HIGHRES_IMU` (`23,329` rows, ~50 Hz, `time_usec_domain = boot_us`)

| Field(s) | Populated / Total | `nunique` | Run01 Observed Values / Variation | Quality Classification & Epistemic Role |
|---|---:|---:|---|---|
| `accel_x_mps2`, `accel_y_mps2`, `accel_z_mps2` | `23,329 / 23,329` | `23,319 / 23,324 / 19,022` | `ax` `[-0.627, +0.066]`, `ay` `[-0.353, +0.412]`, `az` `[-11.604, -7.127] m/s²`; `||a||` `7.127–11.604`, med `9.811 m/s²` | **Direct physical IMU specific force** (gravity + linear acceleration in body frame; updates every tick). |
| `gyro_x_rad_s`, `gyro_y_rad_s`, `gyro_z_rad_s` | `23,329 / 23,329` | `23,328 / 23,329 / 23,327` | `gx` `[-0.479, +0.400]`, `gy` `[-0.251, +0.445]`, `gz` `[-0.738, +0.783] rad/s` | **Direct physical IMU body angular rate** (updates every tick). |
| `mag_x_gauss`, `mag_y_gauss`, `mag_z_gauss` | `23,329 / 23,329` | `7,013 / 6,994 / 6,935` | `||mag||` median `0.4807 G`, range `0.4736–0.4873 G`, `std = 0.0016 G` | **Direct hardware sensor, intermittently cached:** only **`6,665 / 23,329` (`28.6%`, ~14.3 Hz)** rows reflect fresh sensor reads; `16,664` rows repeat cached readings! |
| `abs_pressure_hpa`, `pressure_alt_m` | `23,329 / 23,329` | `2,598 / 1,031` | `954.05–956.07 hPa`; `pressure_alt_m` `487.31–505.00 m` (`std = 7.660 m`) | **Direct barometric sensor, intermittently cached:** only **`9,332 / 23,329` (`40.0%`, ~20 Hz)** rows reflect fresh baro reads. |
| `diff_pressure_hpa` | `23,329 / 23,329` | **`1`** | Constant **`0.0`** (`std = 0.0`) | **Unsuitable / Constant dummy** (`gz_x500` has no pitot differential pressure sensor). |
| `temperature_c` | `23,329 / 23,329` | **`1`** | Constant **`15.0 °C`** (`std = 0.0`) | **Unsuitable / Constant in SITL** (provides zero thermal drift observability here). |
| `imu_fields_updated` | `23,329 / 23,329` | `4` | Observed masks: `63` (`10,000`), `511` (`3,997`), `6719` (`6,664`), `7167` (`2,668`) | **Provenance bitmask**: accel/gyro (`0x3F`) always active (`1.0` change rate); mag (`0x1C0`) fresh only in `{511, 7167}` (`1.0` change rate vs `0.019–0.024` otherwise); baro (`0x0A00`) fresh only in `{6719, 7167}` (`>= 0.999` vs `0.0`). |

### 1.2 `ATTITUDE` (`46,657` rows, ~100 Hz, `time_boot_ms`)

- **Fields:** `roll_rad` (`[-0.349, +0.321]`), `pitch_rad` (`[-0.245, +0.142]`), `yaw_rad` (`[-3.142, +3.142]`, `nunique = 34,026`), `roll_speed_rad_s` (`[-0.479, +0.399]`), `pitch_speed_rad_s` (`[-0.251, +0.446]`), `yaw_speed_rad_s` (`[-0.739, +0.782]`), all `100%` populated (`nunique > 46,645` on attitude & rates).
- **Critical Empirical Finding (`Run01` Aligned Check):** Comparing `HIGHRES_IMU` gyros with aligned `ATTITUDE` angular rates (`99.9957%` matched within `250 ms`):
  - Direct norm discrepancy `| ||gyro|| - ||att_rates|| |`: median **`0.00051 rad/s`**, p95 **`0.00502 rad/s`**, max **`0.03169 rad/s`**.
  - Applying an Euler-derivative-to-body matrix transform (`p = rollspeed - sin(p)*yawspeed`, etc.) yielded `0.1213 rad/s` p95 / `0.2458 rad/s` max error during banking — proving PX4's `ATTITUDE.*speed` fields emit **bias-compensated body angular rates**, NOT Euler angle derivatives.
- **Role:** **Derived EKF2 attitude estimate** coupled to `HIGHRES_IMU` gyros/accels/mag.

### 1.3 `LOCAL_POSITION_NED` (`13,998` rows, ~31.25 Hz) & `GLOBAL_POSITION_INT` (`23,329` rows, ~50 Hz)

- `LOCAL_POSITION_NED`: `position_x/y/z_m` (`x` `[-0.074, 30.046] m`, `y` `[-0.343, 30.033] m`, `z` `[-15.040, +0.062] m`), `local_velocity_x/y/z_mps` (`vx/vy` up to `±5.224 m/s`, `vz` `[-2.041, +1.501] m/s`), `100%` populated.
- `GLOBAL_POSITION_INT`: `gpos_latitude_deg`, `gpos_longitude_deg`, `gpos_altitude_m` (`488.183–503.285 m`), `gpos_relative_altitude_m` (`-0.046–15.055 m`), `gpos_velocity_x/y/z_mps` (`±5.220 m/s`), `gpos_heading_deg` (`0–359.99 deg`), `100%` populated.
- **Role:** **Derived EKF2 navigation outputs** fused from GNSS, IMU, baro, and mag. Not independent of GPS, IMU, or `ATTITUDE`.

### 1.4 `GPS_RAW_INT` (`13,997` rows, ~31.25 Hz, `time_usec_domain = boot_us`)

- **Dynamic raw GNSS signals:** `gps_latitude_deg`, `gps_longitude_deg`, `gps_altitude_m`, `gps_velocity_mps` (`0.0–5.24 m/s`), `gps_course_deg` (`0–359.99 deg`, **stationary noise finding:** when `gps_velocity_mps < 0.2 m/s` [`8,982` samples], course-vs-velocity-track error has median `76.95 deg` and max `179.99 deg`; when moving `>= 1.0 m/s` [`3,720` samples], median **`0.256 deg`**, p95 **`1.101 deg`**, max **`2.894 deg`**).
- **SITL-constant qualification signals:** `gps_fix_type` (`3`), `gps_position_valid` (`True`), `satellites_visible` (`10`), `gps_hdop` (`0.7`), `gps_vdop` (`1.1`), `gps_h_acc_m` (`0.9 m`), `gps_v_acc_m` (`1.78 m`), `gps_vel_acc_mps` (`0.4 m/s`) all had `nunique = 1` / `std ≈ 0` on clean Run01 SITL. Useful as degradation/integrity flags rather than dynamic SITL baseline distributions.
- **Unavailable optional field:** `gps_yaw_deg` (`0 / 13,997` populated).

### 1.5 `ESTIMATOR_STATUS` (`467` rows, ~1 Hz, `time_usec_domain = boot_us`)

- **Populated innovation test ratios (all `100%`, `nunique = 467`):** `est_vel_ratio` (`0.0020–0.0244`), `est_pos_horiz_ratio` (`0.0003–0.0124`), `est_pos_vert_ratio` (`0.0004–0.0141`), `est_mag_ratio` (`0.0030–0.0240`).
- **Populated EKF accuracy & bitmask flags:** `est_pos_horiz_accuracy_m` (`0.1510–0.1536 m`), `est_pos_vert_accuracy_m` (`0.1652–0.1679 m`), `est_flags` (`{831: 225, 959: 242}`, reflecting `ESTIMATOR_CONST_POS_MODE` clearing in flight; `ESTIMATOR_GPS_GLITCH` = 0 and `ESTIMATOR_ACCEL_ERROR` = 0).
- **Unavailable optional fields:** `est_hagl_ratio` (`0 / 467`), `est_tas_ratio` (`0 / 467`).
- **Role:** **Coupled estimator diagnostics**, never independent physical sensors.

### 1.6 `SYS_STATUS` (`2,333` rows, ~5 Hz) & `HEARTBEAT` (`466` rows, ~1 Hz)

- `SYS_STATUS`: `sys_cpu_load_pct` (`30–50%`), `sys_battery_voltage_v` (`15.60–16.80 V`), `sys_battery_remaining_pct` (`51–100%`), `sys_sensors_present/enabled/health` (`sys_sensors_health` transitioned cleanly only on `MAV_SYS_STATUS_PREARM_CHECK` `1 << 28` between disarmed/ready `75.23%` and armed flight — **never treat `PREARM_CHECK=0` while armed as a fault**). `sys_drop_rate_comm_pct` and `sys_errors_comm` are constant `0.0`. `sys_battery_current_a` is unavailable (`0 / 2,333`).
- `HEARTBEAT`: armed bit `128`, `hb_px4_main_mode`/`sub_mode`, `hb_system_status` (context gates for ground vs airborne).

---

## 2. Proposed M3.6 Feature Groups & Exact Source Fields

All M3.6 outputs distinguish **Evidence Tier**: `[Direct Physical Sensor]` vs `[Hybrid Sensor vs EKF]` vs `[Coupled Estimator Diagnostic]` vs `[Timing/Quality Provenance]`.

| Feature Group | Feature Name(s) | Exact Source Fields | Evidence Classification |
|---|---|---|---|
| **G1. IMU Motion & Consistency** | `accel_norm_mps2`, `ned_specific_force_vert_residual_mps2`, `mag_norm_gauss` (fresh only), `baro_vs_gpos_alt_residual_m` (fresh only, delta-referenced) | `HIGHRES_IMU` (`accel_x/y/z_mps2`, `mag_x/y/z_gauss`, `pressure_alt_m`, `imu_fields_updated`), `ATTITUDE` (`roll_rad`, `pitch_rad`), `GLOBAL_POSITION_INT` (`gpos_altitude_m`, `gpos_relative_altitude_m`, `gpos_velocity_z_mps`) | `accel_norm`, `mag_norm`: `[Direct Physical Sensor]`; specific-force NED projection & baro-vs-GPOS: `[Hybrid Sensor vs EKF]` |
| **G2. Attitude & Angular-Rate Consistency** | `gyro_norm_rad_s`, `att_rate_norm_rad_s`, `gyro_vs_att_rate_vector_diff_rad_s`, `mag_heading_vs_yaw_diff_deg` (tilt-compensated, fresh mag only) | `HIGHRES_IMU` (`gyro_x/y/z_rad_s`, `mag_x/y/z_gauss`, `imu_fields_updated`), `ATTITUDE` (`roll_rad`, `pitch_rad`, `yaw_rad`, `roll_speed_rad_s`, `pitch_speed_rad_s`, `yaw_speed_rad_s`), `GLOBAL_POSITION_INT` (`gpos_heading_deg`) | `[Hybrid Sensor vs EKF]` (checks gyro/mag consistency against EKF attitude/bias state) |
| **G3. GPS / Navigation Quality** | `gps_vs_gpos_horiz_speed_diff_mps`, `gps_vs_local_horiz_speed_diff_mps`, `gps_vs_gpos_alt_diff_m`, `gps_course_vs_vel_track_diff_deg` (gated on moving speed `>= 1.0 m/s`), `gps_fix_degraded`, `gps_accuracy_exceeded` | `GPS_RAW_INT` (`gps_velocity_mps`, `gps_altitude_m`, `gps_course_deg`, `gps_fix_type`, `gps_position_valid`, `satellites_visible`, `gps_hdop`, `gps_h_acc_m`), `GLOBAL_POSITION_INT` (`gpos_altitude_m`, `gpos_velocity_x/y_mps`), `LOCAL_POSITION_NED` (`local_velocity_x/y_mps`) | Speed/alt/course diffs: `[Hybrid Sensor vs EKF]`; fix/hdop/sats/h_acc: `[Direct Physical Sensor]` |
| **G4. Estimator Diagnostic Evidence** | `est_max_innovation_ratio`, `est_vel_ratio`, `est_pos_horiz_ratio`, `est_pos_vert_ratio`, `est_mag_ratio`, `est_pos_horiz_accuracy_m`, `est_pos_vert_accuracy_m`, `est_flag_gps_glitch`, `est_flag_accel_error`, `est_flag_const_pos_while_airborne`, `sys_comm_drop_or_error` | `ESTIMATOR_STATUS` (`est_vel_ratio`, `est_pos_horiz_ratio`, `est_pos_vert_ratio`, `est_mag_ratio`, `est_pos_horiz_accuracy_m`, `est_pos_vert_accuracy_m`, `est_flags`), `HEARTBEAT` (`hb_base_mode`), `SYS_STATUS` (`sys_drop_rate_comm_pct`, `sys_errors_comm`) | `[Coupled Estimator Diagnostic]` (corroborating EKF health; cannot substitute for raw sensor independence) |
| **G5. Cross-Stream Timing & Availability** | `att_match_age_ms`, `imu_match_age_ms`, `lpn_match_age_ms`, `est_match_age_ms`, `mag_fresh_update_rate_hz`, `baro_fresh_update_rate_hz`, `stale_or_missing_stream_count` | `received_mono_ns` (`alignment_clock_ns`), `alignment_session_id`, `time_usec_domain`, `imu_fields_updated`, match masks from `align_reference_stream()` | `[Timing/Quality Provenance]` |

---

## 3. Alignment, Clock-Domain Handling, Masking & Outputs

### 3.1 Alignment & Clock Domains (M3.3.1 / M3.3.2 Reused)
- **Host alignment reference:** Align strictly on `received_mono_ns` (or opt-in `received_at_utc` fallback for `legacy_v1`, marked `is_degraded_clock=True`) via [`align_reference_stream()`](file:///home/sejal/NAVGUARD/telemetry_analysis/alignment.py) within each `(src_system, src_component, alignment_session_id)`.
- **Dual reference views (no unnecessary downsampling of 50 Hz IMU dynamics):**
  1. **IMU-rate stream (`HIGHRES_IMU` ~50 Hz reference)** aligned backward-asof to `ATTITUDE` (tolerance `100–250 ms`), `GLOBAL_POSITION_INT` (`250 ms`), and `HEARTBEAT`/`ESTIMATOR_STATUS` (`2.0 s`) for G1/G2 high-rate kinematics.
  2. **GPS-rate stream (`GPS_RAW_INT` ~31.25 Hz reference)** aligned backward-asof to `GLOBAL_POSITION_INT`, `LOCAL_POSITION_NED`, `ATTITUDE`, `HIGHRES_IMU` (`250 ms`), and `ESTIMATOR_STATUS`/`SYS_STATUS`/`HEARTBEAT` (`2.0 s`) for G3/G4/G5 cross-domain comparison.
- **No mixed-clock arithmetic:** `time_usec` (`boot_us`) and `time_boot_ms` remain telemetry metadata / single-stream gap checks only; host `received_mono_ns` governs cross-stream pairing (`match_age_ms` logged cleanly).

### 3.2 Missing-Data & `imu_fields_updated` Mask Handling
- **Zero-imputation prohibited:** Any missing column, stale alignment (`matched == False`), or failed precondition emits `NaN` plus an explicit qualification boolean (`False`).
- **Bitmask gating on `HIGHRES_IMU`:**
  - Accelerometer/gyro features require `(imu_fields_updated & 0x003F) == 0x003F`.
  - Magnetometer features (`mag_norm_gauss`, magnetic heading) filter strictly to rows with `(imu_fields_updated & 0x01C0) != 0` (`masks 511, 7167` observed in Run01; cached rows marked unpopulated/`NaN` with status `CACHED_SENSOR_SKIPPED`).
  - Barometer features (`baro_vs_gpos_alt_residual_m`, delta pressure altitude) filter strictly to `(imu_fields_updated & 0x0A00) != 0` (`masks 6719, 7167`).
  - Pre-align filtering option: before aligning mag/baro targets to GPS, slice `HIGHRES_IMU` to fresh-mag / fresh-baro rows so stale cached readings never masquerade as zero-age updates.

### 3.3 Expected Outputs & Feature Status Classifications
- Read-only `MultiSensorFeatureResult` dataclass with:
  - Per-sample aligned feature DataFrame(s) + provenance notes.
  - Per-feature status enum:
    - `ACTIVE_NOMINAL`: Populated & dynamic in `integrity_v2.1` (`>= min_populated_samples`).
    - `CONSTANT_IN_ENV`: Populated but zero variance (`nunique == 1`, e.g., SITL `gps_hdop`, `satellites_visible`, `sys_drop_rate_comm_pct`) — active for integrity gate evaluation, excluded from dynamic variance bounds.
    - `UNAVAILABLE`: `0%` populated in schema/airframe (`est_hagl_ratio`, `est_tas_ratio`, `gps_yaw_deg`, `sys_battery_current_a`).
    - `CACHED_GATED`: Filtered via `imu_fields_updated` bitmask (`mag_*`, `pressure_alt_m`).

---

## 4. Potential False-Positive Conditions & Physical Limitations

1. **Accelerometer specific force != static gravity during maneuvers:** During takeoff climb and landing braking in Run01, Earth-vertical specific force deviated from `-g` by up to `2.68 m/s²` (`p95 = 0.133 m/s²`). Thresholding raw `||a|| - g` without accounting for thrust/vertical acceleration and attitude (`roll`, `pitch`) creates false positives on normal flight! And double-integrating accelerometer readings causes unbounded quadratic drift due to bias/scale errors — **never treat accelerometer readings as independent position estimates**.
2. **Stationary GPS course noise:** Below `~0.2 m/s`, `gps_course_deg` is random heading noise (`median 76.95 deg`, max `179.99 deg` vs velocity track in Run01), vs `0.256 deg` median above `1.0 m/s`. Course consistency MUST carry an explicit minimum-speed gate (`gps_velocity_mps >= 1.0 m/s`).
3. **Barometric baseline offset & weather drift:** `pressure_alt_m` uses standard atmosphere pressure offset (`488.5 m` median vs `488.2 m` GPS/GPOS MSL, differing with sea-level QNH changes over time). Use baseline-subtracted relative altitude deltas (`Δbaro_alt - Δgpos_rel_alt`) rather than raw MSL offsets.
4. **Telemetry arrival lag during agile turns:** Host UDP alignment lag (`gpos_age_ms` up to `17.6 ms`) plus `HIGHRES_IMU` vs `ATTITUDE` arrival skew (`~5–10 ms`) introduces up to `~0.03 rad/s` rate norm difference during rapid corner banking (`5.22 m/s`).
5. **Coupled EKF2 circularity (shared-mode failures):** If a slow ramp GPS spoofing attack pulls EKF2 states gradually without tripping innovation gates, `GLOBAL_POSITION_INT`, `LOCAL_POSITION_NED`, `ATTITUDE`, and `ESTIMATOR_STATUS` can all stay mutually consistent with the spoofed trajectory! Only independent physical channels (calibrated IMU kinetic consistency, magnetometer anomaly, baro climb divergence, or sudden GNSS jumps exceeding kinematic feasibility) can break shared-mode estimator coupling — and SITL results do not prove physical RF resilience.
6. **`SYS_STATUS` prearm health bit (`1 << 28`):** PX4 clears `MAV_SYS_STATUS_PREARM_CHECK` during armed flight (`75.23%` set in Run01); checking this bit while armed causes false alarms.

---

## 5. Features Explicitly Excluded (Unsupported by Available Telemetry)

1. **`est_hagl_ratio` / terrain-AGL consistency:** `0 / 467` populated (`gz_x500` has no rangefinder).
2. **`est_tas_ratio` / pitot airspeed consistency (`diff_pressure_hpa`):** `est_tas_ratio` is `0 / 467`; `HIGHRES_IMU.diff_pressure_hpa` is constant `0.0` (`nunique = 1`).
3. **Dual-antenna GPS heading (`gps_yaw_deg` vs `yaw_rad`):** `0 / 13,997` populated in `GPS_RAW_INT`.
4. **Power-draw / thrust-current modeling (`sys_battery_current_a`):** `0 / 2,333` populated in `SYS_STATUS`.
5. **Temperature-compensated IMU bias modeling (`temperature_c`):** Constant `15.0 °C` (`nunique = 1`) across the entire flight.
6. **Direct accelerometer double-integrated dead-reckoning position:** Physically unsound over `400+ s` multi-lap flights without per-step strapdown inertial error modeling and violates non-overclaiming principles.
7. **ML classifiers, RF I/Q features, or flight-control intervention logic:** Excluded by fixed NAVGUARD M3.6 scope.

---

## 6. Proposed Unit & Integration Tests (`tests/test_multisensor_features.py`)

1. **`imu_fields_updated` Bitmask Enforcement:** Synthetic cached-repeat rows (`mask=63`) vs fresh mag (`mask=511`) / fresh baro (`mask=6719`) confirm cached ticks emit `NaN` + `False` qualification flags and never distort noise/delta features.
2. **Body Angular Rate Parity Verification:** Synthetic banked `ATTITUDE` + `HIGHRES_IMU` gyro dataset confirms norm/vector parity without wrongly applying an Euler-rate matrix.
3. **Stationary vs. Moving Speed Gate on GPS Course:** Low-speed random `gps_course_deg` (`< 1.0 m/s`) produces `NaN`/unqualified course difference rather than triggering false errors, whereas moving segments (`>= 1.0 m/s`) compute wrapped `[-180, 180]` degree discrepancies accurately.
4. **Baro Constant-Offset Invariance & Altitude Excursion Check:** Barometric reference bias offset cancels under baseline-referenced vertical deltas (`d(pressure_alt) - d(gpos_rel_alt)`).
5. **Unavailable / Constant Field Handling & `legacy_v1` Degradation:** Missing columns in `legacy_v1` (`est_*`, `imu_fields_updated`) cleanly mark features `UNAVAILABLE` without crashing or zero-imputing.
6. **Estimator Coupled-Evidence Tagging & `PREARM_CHECK` Armed Immunity:** `est_flags` decoder catches `GPS_GLITCH` (`1024`), `ACCEL_ERROR` (`2048`), and `CONST_POS_MODE` while airborne (`128`), and ignores normal `PREARM_CHECK == 0` when `HEARTBEAT` reports armed.
7. **Synthetic Divergence Tests (GPS-consistent vs. IMU/Baro-divergent Anomaly):** Synthetic test case where `GPS_RAW_INT` and `GLOBAL_POSITION_INT` move smoothly together (passing M3.3.3/M3.4.1 GPS-vs-GPOS residuals) while IMU horizontal acceleration or fresh baro altitude disagrees, testing the core M3.6 research question cleanly without modifying M3.4.1 baseline behavior.
8. **`Run01` Accepted Flight Integration Smoke Test:** Verify bounded Run01 summary distributions and `0` unavailable-field crashes on [`baseline_normal_run01_flight_20261207.csv`](file:///home/sejal/NAVGUARD/data/baseline_normal_run01_flight_20261207.csv) (or skipped/light slice if keeping fast unit suite bounds).
