# NAVGUARD M3.5 — Diagnostic Dataset Quality and Sensor Availability Report

- **Target Dataset:** [`data/telemetry_m2_1.csv`](file:///home/sejal/NAVGUARD/data/telemetry_m2_1.csv)
- **File Size:** `21,764,962` bytes (~20.76 MiB / 21.8 MB decimal)
- **SHA-256:** `722caa1e3e6b027e4ec439c64400bda034df31f0e83b018852d3cddab62ab69`
- **Assessment Tools Used (Read-Only):**
  - M3.1 `load_telemetry_csv()` ([loader.py](file:///home/sejal/NAVGUARD/telemetry_analysis/loader.py))
  - M3.2 `analyze_telemetry_quality()` ([quality_analyzer.py](file:///home/sejal/NAVGUARD/telemetry_analysis/quality_analyzer.py))
  - M3.3.3 `extract_gps_consistency_features()` ([navigation_features.py](file:///home/sejal/NAVGUARD/telemetry_analysis/navigation_features.py))
  - M3.4.1 `detect_navigation_anomalies()` ([anomaly_detector.py](file:///home/sejal/NAVGUARD/telemetry_analysis/anomaly_detector.py))

---

## 1. Executive Verdict

`data/telemetry_m2_1.csv` is an **uncorrupted, schema-valid, 100%-expected-complete M2.1 capture** from a single continuous PX4 SITL session (`src_system=1`, `src_component=1`) spanning **`294.837 s`** (`78,705` MAVLink records). It demonstrates that the M2.1 collector hardening, 86-column `integrity_v2.1` schema, host monotonic clock tracking, `boot_us` clock-domain tagging, GPS vs. fused position alignment, and rule-based anomaly detector work cleanly end-to-end with **zero consistency anomalies**.

However, **`data/telemetry_m2_1.csv` is NOT suitable as an airborne normal-flight baseline**. Kinematic and heartbeat inspection confirms that the vehicle remained **stationary on the ground** throughout the entire capture (`LOCAL_POSITION_NED` XY excursion `~0.10 m`, `gpos_relative_altitude_m` in `[-0.013, 0.080] m`, `gps_velocity_mps <= 0.08 m/s`, constant `hb_base_mode=29` / `hb_system_status=0`). Accordingly, this file serves as a **static/idle pipeline & sensor-noise diagnostic capture**, while airborne baseline modeling requires three independent flight captures under the M3.5 experiment protocol ([M3_5_normal_baseline_protocol.md](file:///home/sejal/NAVGUARD/docs/M3_5_normal_baseline_protocol.md)).

---

## 2. Dataset Summary & Structural Integrity

| Metric | Observed Value |
|---|---|
| Schema version | `integrity_v2.1` (`Integrity M2.1 telemetry schema (86 columns)`) |
| Header validation status | `VALID` |
| Total records | `78,705` |
| Total columns | `86` |
| Total cells | `6,768,630` |
| Missing cells (structural N/A + optional unpopulated) | `5,575,674` (`82.3752%`) |
| Empty rows | `0` |
| Invalid numeric tokens | `0` |
| Invalid boolean tokens | `0` |
| Unknown message types / records | `0` (`0.0%`) |
| Overall applicable expected completeness | `1,135,475 / 1,135,475` (`100.0%`) |
| Capture window (UTC) | `2026-12-07T06:51:00.960023+00:00` to `2026-12-07T06:55:55.796663+00:00` |
| Host monotonic span (`received_mono_ns`) | `294.836636 s` |
| Observed `(src_system, src_component)` | `(1, 1)` (single source, single session) |

---

## 3. Message Type Distribution & Empirical Stream Rates

| Message Type | Count | Share (%) | Empirical Avg Rate (Hz) | Expected Completeness (%) |
|---|---:|---:|---:|---:|
| `ATTITUDE` | `29,478` | `37.4538%` | `~99.98 Hz` | `100.0%` (`353,736 / 353,736`) |
| `GLOBAL_POSITION_INT` | `14,739` | `18.7269%` | `~49.99 Hz` | `100.0%` |
| `HIGHRES_IMU` | `14,739` | `18.7269%` | `~49.99 Hz` | `100.0%` |
| `GPS_RAW_INT` | `8,843` | `11.2356%` | `~29.99 Hz` | `100.0%` |
| `LOCAL_POSITION_NED` | `8,843` | `11.2356%` | `~29.99 Hz` | `100.0%` |
| `SYS_STATUS` | `1,474` | `1.8728%` | `~5.00 Hz` | `100.0%` (`16,214 / 16,214`) |
| `ESTIMATOR_STATUS` | `295` | `0.3748%` | `~1.00 Hz` | `100.0%` (`4,130 / 4,130`) |
| `HEARTBEAT` | `294` | `0.3735%` | `~1.00 Hz` | `100.0%` |
| **Total** | **`78,705`** | **`100.0%`** | **`~266.94 Hz` aggregate** | **`100.0%` (`1,135,475 / 1,135,475`)** |

**Stream-rate observation:** Under the observed PX4 SITL Gazebo Harmonic X500 configuration (`udpin:0.0.0.0:14540` onboard stream), `ATTITUDE` runs at ~100 Hz, `HIGHRES_IMU` and `GLOBAL_POSITION_INT` at ~50 Hz, `GPS_RAW_INT` and `LOCAL_POSITION_NED` at ~30 Hz, `SYS_STATUS` at 5 Hz, and `ESTIMATOR_STATUS`/`HEARTBEAT` at 1 Hz. Notice `GPS_RAW_INT` (~30 Hz) is significantly higher than typical real hardware (5–10 Hz), and `GLOBAL_POSITION_INT` (~50 Hz) exceeds `GPS_RAW_INT`, supporting backward-asof host alignment with low match staleness.

---

## 4. Clock Domains & Timestamp Quality

| Clock Column | Clock Domain | Applicable / Total Records | Valid | Missing / Invalid / Out-of-Order | Duplicates | Positive Inter-Arrival / Sample Gap (`min` / `median` / `max`) |
|---|---|---:|---:|---:|---:|---|
| `received_mono_ns` | `host_monotonic_ns` | `78,705 / 78,705` | `78,705` | `0 / 0 / 0` | `0` | `64,392 ns` / `3,854,253.0 ns` / `16,371,222 ns` (`~16.37 ms` max) |
| `received_at_utc` | `host_utc_iso8601` | `78,705 / 78,705` | `78,705` (`0` naive) | `0 / 0 / 0` | `0` | `63 us` / `3.856 ms` / `16.323 ms` |
| `time_usec` | `onboard_usec_tagged` (`boot_us` = `23,877`) | `23,877` (`GPS_RAW_INT`, `HIGHRES_IMU`, `ESTIMATOR_STATUS`) | `23,877` | `0 / 0 / 0` (`0` missing domain) | `0` | `GPS_RAW_INT`: `32,000 / 32,000 / 36,000 us`; `HIGHRES_IMU`: `16,000 / 20,000 / 24,000 us`; `ESTIMATOR_STATUS`: `992,000 / 1,000,000 / 1,008,000 us` |
| `time_boot_ms` | `onboard_boot_ms` | `53,060` (`ATTITUDE`, `GLOBAL_POSITION_INT`, `LOCAL_POSITION_NED`) | `53,060` | `0 / 0 / 0` | `2` (both in `ATTITUDE`) | `ATTITUDE`: `4 / 12.0 / 20 ms`; `GLOBAL_POSITION_INT`: `12 / 20.0 / 28 ms`; `LOCAL_POSITION_NED`: `24 / 32.0 / 40 ms` |

- **Duplicate analysis:** `exact_duplicate_rows = 0`. Both identifiable stream duplicates (`2 / 53,060`) occur in `ATTITUDE` on `time_boot_ms`, consistent with integer millisecond truncation at ~100 Hz (`10 ms` average period rounded onto integer milliseconds), not duplicated transmissions (`0` duplicates on `received_mono_ns` and `time_usec`).
- **Missing onboard timestamps:** `1,768` rows without onboard timestamps correspond exactly to `SYS_STATUS` (`1,474`) + `HEARTBEAT` (`294`), which carry no MAVLink timestamp in standard schema definitions.

---

## 5. Sensor Availability Report

### 5.1 GNSS (`GPS_RAW_INT`, `8,843` rows)

- **Fix quality:** `100.0%` (`8,843 / 8,843`) report `fix_type = 3` (3D fix) and `gps_position_valid = True` (`0` missing or invalid).
- **Satellites visible:** `min = 10`, `median = 10.0`, `max = 10` (`100.0%` populated).
- **Populated `100.0%` accuracy/kinematic fields:** `gps_hdop` (`0.7`), `gps_vdop` (`1.1`), `gps_h_acc_m` (`0.9 m`), `gps_v_acc_m` (`1.78 m`), `gps_vel_acc_mps` (`0.4 m/s`), `gps_alt_ellipsoid_m`, `gps_velocity_mps` (`[0.0, 0.08] m/s`, median `0.02 m/s`), `gps_course_deg`.
- **Unpopulated optional field (`0.0%`):** `gps_yaw_deg` (`0 / 8,843` populated, `8,843` missing). Dual-antenna / moving-baseline GPS heading is not configured in standard single-GPS X500 SITL.

### 5.2 Inertial & Environmental (`HIGHRES_IMU`, `14,739` rows)

- **All 14 `HIGHRES_IMU` fields populated `100.0%` (`14,739 / 14,739`):**
  `accel_{x,y,z}_mps2`, `gyro_{x,y,z}_rad_s`, `mag_{x,y,z}_gauss`, `abs_pressure_hpa`, `diff_pressure_hpa`, `pressure_alt_m`, `temperature_c`, `imu_fields_updated`.
- **Observed `imu_fields_updated` bitmasks:** `[63, 511, 6719, 7167]` (all expected lower sensor masks active; partial updates vs. cached values—per [M3_3_1_clock_domain_design.md](file:///home/sejal/NAVGUARD/docs/M3_3_1_clock_domain_design.md), magnetometer/barometer fields can repeat cached sensor readings between lower-rate hardware updates).

### 5.3 Attitude (`ATTITUDE`, `29,478` rows)

- **All 6 attitude state fields populated `100.0%`:** `roll_rad` (`[-0.000622, +0.000681] rad`), `pitch_rad` (`[-0.000774, +0.000675] rad`), `yaw_rad` (`[1.582376, 1.587435] rad`, stationary heading ~90.8 deg), plus `roll_speed_rad_s`, `pitch_speed_rad_s`, `yaw_speed_rad_s`.

### 5.4 Fused Navigation Estimates (`GLOBAL_POSITION_INT` & `LOCAL_POSITION_NED`)

- `GLOBAL_POSITION_INT` (`14,739` rows): all expected fields plus optional `gpos_heading_deg` populated `100.0%` (`14,739 / 14,739`). `gpos_altitude_m` in `[488.181, 488.275] m` MSL (median `488.224 m`), `gpos_relative_altitude_m` in `[-0.013, 0.080] m` (median `0.029 m`), `gpos_velocity_{x,y,z}_mps` all within `[-0.02, +0.02] m/s`.
- `LOCAL_POSITION_NED` (`8,843` rows): all expected fields populated `100.0%`. `position_x_m` in `[-0.0617, +0.0405] m`, `position_y_m` in `[-0.0530, +0.0455] m`, `position_z_m` in `[-0.0295, +0.0644] m`, `local_velocity_{x,y,z}_mps` all within `[-0.027, +0.030] m/s`.

### 5.5 Estimator & System Health (`ESTIMATOR_STATUS` & `SYS_STATUS` & `HEARTBEAT`)

- `ESTIMATOR_STATUS` (`295` rows):
  - Observed constant flag bitmask: `est_flags = [959]`.
  - Populated `100.0%` (`295 / 295`): `est_vel_ratio` (`0.0037`–`0.0171`), `est_pos_horiz_ratio` (`0.0011`–`0.0143`), `est_pos_vert_ratio` (`0.0005`–`0.0090`), `est_mag_ratio` (`0.0046`–`0.0229`), `est_pos_horiz_accuracy_m` (`0.1510`–`0.1527 m`), `est_pos_vert_accuracy_m` (`0.1651`–`0.1660 m`).
  - **Unpopulated optional fields (`0.0%`):** `est_hagl_ratio` (`0 / 295`) and `est_tas_ratio` (`0 / 295`). Neither terrain rangefinder HAGL nor airspeed TAS is configured on the default X500 quadrotor in SITL.
- `SYS_STATUS` (`1,474` rows):
  - Observed constant health/sensor masks: `sys_sensors_present=[1124122671]`, `sys_sensors_enabled=[1124188207]`, `sys_sensors_health=[1126222143]`, `sys_sensors_present_extended=[0]`, `sys_sensors_enabled_extended=[0]`, `sys_sensors_health_extended=[1]`.
  - `sys_cpu_load_pct` in `[34.0, 60.0]%` (median `44.0%`), `sys_battery_voltage_v` constant `16.8 V`, `sys_battery_remaining_pct` constant `100.0%`, `sys_drop_rate_comm_pct` constant `0.0%`, `sys_errors_comm` constant `0`.
  - **Unpopulated optional field (`0.0%`):** `sys_battery_current_a` (`0 / 1,474`; collector filters MAVLink invalid `-1` sentinel into empty cell / `NaN`).
- `HEARTBEAT` (`294` rows): constant `hb_type=2`, `hb_autopilot=12`, `hb_base_mode=29`, `hb_custom_mode=50593792`, `hb_px4_main_mode=4`, `hb_px4_sub_mode=3`, `hb_system_status=0`, `hb_mavlink_version=3` across all 294 heartbeats.

---

## 6. M3.3.3 Navigation Consistency & M3.4.1 Anomaly Results

- **GPS vs. `GLOBAL_POSITION_INT` alignment:** `8,843 / 8,843` (`100.0%`) matched and evaluated; `0` excluded invalid fix rows; `0` unmatched rows; `0` invalid coordinate pairs.
- **Horizontal residual (`horizontal_residual_m`):**
  - `count = 8,843` (`consistent = 8,843`), `min = 0.0 m`, `median = 0.031693 m`, `p95 = 0.063226 m`, `max = 0.133646 m`.
- **Host residual rate (`host_residual_rate_mps`, `received_mono_ns` basis):**
  - `count = 8,842` (`ok = 8,842`, `stream_start = 1`), `min = -0.999174 m/s`, `median = 0.0 m/s`, `p95 = +0.419560 m/s`, `max = +0.970539 m/s`; `abs_residual_rate_mps`: `median = 0.188020 m/s`, `p95 = 0.543616 m/s`, `max = 0.999174 m/s`.
- **M3.4.1 rule-based anomalies:** `0` total events (`0` `navigation_consistency`, `0` `data_quality`); `8,843 / 8,843` rows fully qualified (`comparison_qualified` & `gps_quality_qualified`).

---

## 7. Implications for M3.5 Baseline Design

1. **Four optional columns are expected `0%` in healthy X500 SITL:** Baseline statistical tooling must never fail acceptance or substitute zeros for `gps_yaw_deg`, `sys_battery_current_a`, `est_hagl_ratio`, or `est_tas_ratio`; they must explicitly be reported as `available: false` (`populated_count = 0`).
2. **Derived/coupled signal interpretation:** `GLOBAL_POSITION_INT`, `LOCAL_POSITION_NED`, and `ESTIMATOR_STATUS` are EKF2 outputs coupled to `GPS_RAW_INT` and `HIGHRES_IMU`; statistical summaries must avoid treating coupled fields as independent sensors.
3. **Motion verification gate required:** Because a healthy idle ground capture passes all M3.2 completeness, clock-domain, and M3.4.1 anomaly checks with 0 events, M3.5 baseline acceptance must explicitly verify airborne kinematic flight motion (`altitude_excursion_m`, `horizontal_displacement_m`, `peak_horizontal_speed_mps`) so ground diagnostics are never mistaken for flight baselines.
