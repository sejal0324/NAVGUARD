# NAVGUARD M3.7 (Stage A) — Offline Fault-Injection Experiment Results

- **Source Baseline Control:** [`data/baseline_normal_run01_flight_20261207.csv`](file:///home/sejal/NAVGUARD/data/baseline_normal_run01_flight_20261207.csv) (`124,576` records, `integrity_v2.1`)
- **Pre-Experiment Source SHA-256:** `9f0800f9a0bced54f13daad37535b7278b2324092f222c74eee736ea4071a730`
- **Post-Experiment Source SHA-256:** `9f0800f9a0bced54f13daad37535b7278b2324092f222c74eee736ea4071a730` *(verified unchanged)*
- **Control Feature Baseline:**
  - M3.6 `imu_features_frame`: `23,329` rows (`accel_norm` & `gyro_norm` `VALID: 23,329`; `ned_specific_force_vert_residual` & `gyro_vs_att_rate_vector_diff` `VALID: 23,328`, `STALE: 1`)
  - M3.6 `nav_features_frame`: `13,997` rows (`est_matched = 13,997`, `est_fresh = 13,997`)
  - M3.3.3 `consistency_indicator_counts`: `{"consistent": 13997}` (`0` invalid coordinates, `0` excluded rows)

---

## 1. Generated Scenario Artifacts (`data/experiments/m3_7/`)

| ID | Fault Type | Row Span `[start, end]` | Modified Count | UTC Window | Generated CSV SHA-256 |
|---|---|---|---:|---|---|
| `m3_7_A_gps_constant_offset` | `gps_constant_offset` | `[47684, 53238]` | `625` (`GPS_RAW_INT`) | `09:36:47.240Z..09:37:08.041Z` | `486eeb8195507bd7a91064204547419af771d81c8cfe3a1a15f7aaab9f4cf3d2` |
| `m3_7_B_gps_gradual_drift` | `gps_gradual_drift` | `[54805, 63161]` | `940` (`GPS_RAW_INT`) | `09:37:13.905Z..09:37:45.205Z` | `bad87f50634f41a2225aab2b104cfb2d728048a4c8d9f6f733bbf00c4cc32dd7` |
| `m3_7_C_gps_position_freeze` | `gps_position_freeze` | `[64594, 70148]` | `625` (`GPS_RAW_INT`) | `09:37:50.573Z..09:38:11.373Z` | `1d967f779c07edec8b055270ba067263d09cde87a1be19746a03f816b03985db` |
| `m3_7_D_gps_missing_data` | `gps_missing_data` | `[71714, 74510]` | `315` (`GPS_RAW_INT`) | `09:38:17.240Z..09:38:27.705Z` | `316af6ced30aed3d93fe6e3d820a2cd21dd16f367ebc344399472bcaf3614452` |
| `m3_7_E_gps_invalid_measurement` | `gps_invalid_measurement` | `[76165, 77579]` | `160` (`GPS_RAW_INT`) | `09:38:33.905Z..09:38:39.205Z` | `49a877932510c5e07be07b024f7310e4feb8ab7a1f068b2d47e6b555904a5010` |
| `m3_7_F_imu_accel_bias` | `imu_accel_bias` | `[48578, 53912]` | `1,000` (`HIGHRES_IMU`) | `09:36:50.592Z..09:37:10.572Z` | `0950df329aba0e0b1f2695505df040554b5aad8cea1f1a71100ecd9c11b06d1c` |
| `m3_7_G_imu_accel_spike` | `imu_accel_spike` | `[56588, 56717]` | `25` (`HIGHRES_IMU`) | `09:37:20.592Z..09:37:21.073Z` | `3ff636baf38dbd36ce52100f1e5429a0a201b194d30bffd720df16bcd0c974af` |
| `m3_7_H_imu_gyro_bias` | `imu_gyro_bias` | `[61928, 67262]` | `1,000` (`HIGHRES_IMU`) | `09:37:40.593Z..09:38:00.572Z` | `879753d8fe98b5ac43d8ae228fc58ebf83bb916027d95a16de05beae54f4c4d1` |

All `8` generated CSVs reloaded cleanly through `load_telemetry_csv()` with `schema_version = "integrity_v2.1"`, `124,576` rows, and `0` invalid numeric/boolean parsing tokens.

---

## 2. Measured Feature Responses vs. Nominal Run01

### Scenario A — GPS Constant Offset (`+25.0 m` East, `625` rows)
- **M3.3.3 response:** `horizontal_residual_m` in window min `24.9548 m`, median **`25.0376 m`**, mean `25.0430 m`, P95 `25.1204 m`, max `25.2183 m` (`max_abs_delta_in_window = 25.0000 m`); consistency flags shifted `consistent: 13,997 -> 13,372` and `divergent: 625`. Step entry/exit created expected transient rate spikes in `host_residual_rate_mps` (`697.60 m/s` in-window entry, `772.11 m/s` at exit row); post-window position residual recovered cleanly (`max_abs_delta_post_window = 0.0 m`).
- **M3.6 response (unchanged as expected):** `0.0` delta across all M3.6 IMU/nav features (`gps_velocity_mps`, `gps_course_deg`, `gps_altitude_m` were preserved untouched, and horizontal WGS-84 coordinate residuals reside in M3.3.3 rather than M3.6).

### Scenario B — Gradual GPS Drift (`0.0 -> +40.0 m` North, `940` rows)
- **M3.3.3 response:** `horizontal_residual_m` ramped smoothly across `[0.0321, 39.9926] m` (median `19.9916 m`, P95 `37.9388 m`; `max_abs_delta_in_window = 39.9584 m`); `586` samples exceeded M3.3.3 `15.0 m` (`divergent: 586`, `consistent: 13,411`). `host_residual_rate_mps` tracked the steady drift slope (`median = +1.2780 m/s`, `max = 4.1496 m/s`) before snapping back at interval end (`1,122.74 m/s` exit edge), with `0.0 m` post-window position residual delta afterward.
- **M3.6 response (unchanged as expected):** `0.0` delta across M3.6 velocity/course/altitude/IMU channels because only latitude/longitude were drifted.

### Scenario C — GPS Position Freeze (`625` rows frozen at row `64594`: `47.3979741, 8.5465583`)
- **M3.3.3 response:** As the quadrotor moved along the `30 m × 30 m` box away from the frozen South-East corner, `horizontal_residual_m` grew from `0.0403 m` to **`41.7392 m`** (median `29.3258 m`, P95 `41.6215 m`; `divergent: 517`, `consistent: 13,480`), `host_residual_rate_mps` median rose to `1.4381 m/s` (`max 6.4774 m/s`), and exit step produced `1,314.97 m/s` spike before recovering cleanly (`max_abs_delta_post_window = 0.0 m`).
- **M3.6 response (unchanged as expected):** `0.0` delta because `gps_velocity_mps` was preserved unchanged (`5.0 m/s` reported speed despite frozen coordinates). This directly motivates M3.8 cross-checking coordinate position stasis against reported GPS/EKF speed!

### Scenario D — Controlled Missing GPS Interval (`315` rows: `lat, lon, alt, speed, course, gps_position_valid -> NaN/<NA>`)
- **M3.6 & M3.3.3 response:** Alignment (`require_valid_gps_fix=True`) cleanly excluded all `315` missing-validity rows (`excluded_invalid_gps_rows: 0 -> 315`), reducing `nav_features_frame` from `13,997 -> 13,682` aligned rows (`gps_course_vs_vel_track_diff_status`: `VALID 3,711 -> 3,480`, `NOT_APPLICABLE 10,286 -> 10,202`; remaining aligned nav statuses `VALID 13,682`; M3.3.3 `consistent: 13,682`). CSV row count (`124,576`), timestamps, IMU features, and post-window rows remained untouched (`0.0` delta post-window).

### Scenario E — Invalid GPS Coordinate Measurement (`160` rows: `95.0 deg, 185.0 deg`)
- **Loader & M3.3.3 response:** `load_telemetry_csv()` parsed all rows with `0` token errors; M3.3.3 rejected all `160` out-of-range pairs cleanly via `validate_wgs84_coordinates()` (`excluded_invalid_coordinate_pairs = 160`, `consistency_indicator_counts = {"consistent": 13837, "invalid_coordinates": 160}`), emitting `NaN` residuals without zero-imputation and recovering cleanly (`0.0` post-window delta).
- **M3.6 response:** `nav_features_frame` kept all `13,997` rows (`gps_position_valid = True`, speed/course/alt intact), confirming M3.6 does not duplicate M3.3.3's WGS-84 bounds check unless explicitly added or combined in M3.8.

### Scenario F — IMU Accelerometer Bias (`+1.5 m/s²` on `accel_z_mps2`, `1,000` rows)
- **M3.3.3 response:** `0.0` change (`{"consistent": 13997}` — completely invisible to GPS-vs-GPOS comparison alone).
- **M3.6 response (`imu_features_frame`):**
  - `accel_norm_mps2`: baseline median `9.8658` (range `[9.7411, 10.2252]`) → injected median **`8.3667 m/s²`** (`[8.2411, 8.7254]`; `max_abs_delta_in_window = 1.5000 m/s²`).
  - `ned_specific_force_vert_residual_mps2`: baseline median `-0.00305` (`[-0.1593, +0.2040]`) → injected median **`+1.4897 m/s²`** (`[+1.3126, +1.6268]`; `max_abs_delta_in_window = 1.5000 m/s²`).
  - Post-window recovery: `max_abs_delta_post_window = 0.0 m/s²`. Status counts unchanged (`VALID: 23,329` / `23,328`).

### Scenario G — IMU Accelerometer Spike (`+12.0 m/s²` on `accel_z_mps2`, `25` rows / `~0.5 s`)
- **M3.3.3 response:** `0.0` change (`{"consistent": 13997}`).
- **M3.6 response (`imu_features_frame`):**
  - `accel_norm_mps2`: baseline median `9.8826` (`[9.8700, 9.8998]`) → injected median **`2.2197 m/s²`** (`[2.1939, 2.2332]`; `max_abs_delta_in_window = 7.7054 m/s²`, because $-9.8 + 12.0 = +2.2\text{ m/s}^2$).
  - `ned_specific_force_vert_residual_mps2`: baseline median `-0.0530` (`[-0.0793, -0.0208]`) → injected median **`+11.8780 m/s²`** (`[+11.7939, +11.9410]`; `max_abs_delta_in_window = 11.9842 m/s²`).
  - Post-window recovery: `max_abs_delta_post_window = 0.0 m/s²`.

### Scenario H — IMU Gyroscope Bias (`+0.25 rad/s` on `gyro_z_rad_s`, `1,000` rows)
- **M3.3.3 response:** `0.0` change (`{"consistent": 13997}`).
- **M3.6 response (`imu_features_frame`):**
  - `gyro_norm_rad_s`: baseline median `0.05037` (`[0.00390, 0.80773]`) → injected median **`0.2622 rad/s`** (`[0.1896, 1.0440]`; `max_abs_delta_in_window = 0.2500 rad/s`).
  - `gyro_vs_att_rate_vector_diff_rad_s`: baseline median `0.00266` (`[0.00018, 0.03079]`, P95 `0.01728`) → injected median **`0.24997 rad/s`** (`[0.24123, 0.25827]`, P95 `0.25534`; `max_abs_delta_in_window = 0.2500 rad/s`).
  - Post-window recovery: `max_abs_delta_post_window = 0.0 rad/s`.

---

## 3. Key Findings for M3.8 Design

1. **Clear complementarity across M3.3.3 and M3.6:** M3.3.3 immediately captures horizontal GPS position faults (Scenarios A, B, C, E) but has zero visibility into IMU faults (Scenarios F, G, H). Conversely, M3.6 immediately captures accelerometer bias, spikes, and gyro yaw bias relative to EKF2 attitude/gravity but does not monitor raw horizontal lat/lon offsets unless paired with M3.3.3.
2. **Post-injection boundary effects on finite differences:** Instant step transitions in Scenarios A/B/C generate large boundary rate spikes (`host_residual_rate_mps`) on the discontinuity edge, confirming M3.8 should consider sustained continuity / paired residual behavior rather than raw difference edges alone.
3. **Open-loop Stage-A scope:** These results prove deterministic feature sensitivity on Run01 telemetry; no detection thresholds, anomaly classifications, or real-world RF spoofing claims are established here.
