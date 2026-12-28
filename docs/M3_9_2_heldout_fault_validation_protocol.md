# NAVGUARD M3.9.2 — Independent Held-Out Fault Validation Protocol

- **Milestone:** M3.9.2 — Independent Held-Out Fault Validation of Frozen Detectors
- **Frozen Detectors Under Test:** `M3.4.1-v1` ([anomaly_detector.py](file:///home/sejal/NAVGUARD/telemetry_analysis/anomaly_detector.py)), `M3.8-v1` ([multisensor_detector.py](file:///home/sejal/NAVGUARD/telemetry_analysis/multisensor_detector.py))
- **Source Held-Out Normal Flights:**
  - `Run02` ([baseline_normal_run02_flight_20261207_final_retry.csv](file:///home/sejal/NAVGUARD/data/baseline_normal_run02_flight_20261207_final_retry.csv)): `93,356` rows, `349.731 s`, `10.0 m AGL`, `20 m` box, `5` laps, `5 s` corner hold (`ACCEPTED 20/20`).
  - `Run03` ([baseline_normal_run03_flight_20261207.csv](file:///home/sejal/NAVGUARD/data/baseline_normal_run03_flight_20261207.csv)): `97,506` rows, `365.317 s`, `25.0 m AGL`, `45 m` box, `3` laps, `1 s` corner hold (`ACCEPTED 20/20`).
- **Output Directory:** `data/experiments/m3_9_2/` (strictly separate from `data/experiments/m3_7/` and `data/experiments/m3_7b/`)

---

## 1. Research Question

Can the frozen **M3.8** (`M3.8-v1`) explainable multi-sensor consistency detector identify previously unseen fault scenarios (and unseen trajectories of known faults) on independent airborne telemetry without altering any thresholds or rules calibrated on `Run01`?

---

## 2. Phase 1 Code Inspection Findings

Direct inspection of [fault_injection.py](file:///home/sejal/NAVGUARD/telemetry_analysis/fault_injection.py), [multisensor_features.py](file:///home/sejal/NAVGUARD/telemetry_analysis/multisensor_features.py), [multisensor_detector.py](file:///home/sejal/NAVGUARD/telemetry_analysis/multisensor_detector.py), and [evaluation.py](file:///home/sejal/NAVGUARD/telemetry_analysis/evaluation.py) established:

1. **Existing Injectors (`8` types):** `fault_injection.py` implements `gps_constant_offset`, `gps_gradual_drift`, `gps_position_freeze`, `gps_missing_data`, `gps_invalid_measurement`, `imu_accel_bias`, `imu_accel_spike`, and `imu_gyro_bias`.
2. **Missing Modalities:** Barometer (`baro_bias`, `baro_freeze`) and magnetometer (`mag_disturbance`) fault injectors do not yet exist and must be added cleanly using the existing schema/bitmask guards.
3. **Sub-stream Hardware Masks (`HIGHRES_IMU.imu_fields_updated`):**
   - `IMU_ACCEL_GYRO_MASK = 0x003F` (accel + gyro fresh on all `Run02` / `Run03` `HIGHRES_IMU` rows).
   - `IMU_MAG_MASK = 0x01C0` (mag fresh on `2,498 / 17,483` rows in `Run02` and `5,218 / 18,260` rows in `Run03`; nominal Earth field norm `~0.47–0.49 G`).
   - `IMU_BARO_ALT_MASK = 0x0A00` (baro fresh on `6,992 / 17,483` rows in `Run02` and `7,304 / 18,260` rows in `Run03`).
   - Both `multisensor_features.py` and `multisensor_detector.py` gate magnetometer and barometer checks strictly on `imu_mag_fresh` / `imu_baro_fresh`. Offline injections into magnetometer or barometer payloads **must** verify and operate on fresh-mask rows while leaving `imu_fields_updated` and unrelated fields untouched.
4. **Barometer Step vs. Session Residual Physics:**
   - `baro_vs_gpos_alt_step_diff_m` measures consecutive sample deltas `(curr_b - prev_b) - (curr_g - prev_g)` (`~50 ms`), whereas `baro_vs_gpos_session_alt_diff_m` measures `(curr_b - anchor_b) - (curr_g - anchor_g)` against the session initial datum.
   - Freezing `pressure_alt_m` & `abs_pressure_hpa` during level cruise yields `~0 m` residual, whereas freezing across a vertical climb (`Run03` takeoff climb `2 m -> 25 m AGL`) creates physical divergence without fabricating synthetic spikes.
5. **Cruise Window Selection Generalization:** `build_standard_m37_scenarios()` hardcodes `gpos_relative_altitude_m >= 14.0 m`, excluding low-altitude profiles such as `Run02` (`10 m AGL`). Held-out builders must parameterize minimum cruise altitude safely (`min_cruise_alt_m`).
6. **Combined-Fault Manifest & Category Separation in `evaluation.py`:** `_CATEGORY_COMPAT_RULES` already includes `"magnetometer"`, `"barometer"`, and `"multi_sensor"`, but `_parse_stage_a_manifest()` and `build_default_dataset_registry()` do not yet index `data/experiments/m3_9_2/` or report the 4 required evaluation categories separately.

---

## 3. Held-Out Scenario Matrix (`14` Experiments)

### Group A — Previously Unseen Fault Types (`6` Scenarios)
*(Modalities and concurrent combinations absent from M3.7 `m3_7` and `m3_7b` benchmarks.)*

| Scenario ID | Source Flight | Fault Type | Target Stream & Fields | Injection Parameters & Physical Model | Window (~s) | Expected M3.8 Evidence |
|---|---|---|---|---|---|---|
| `m3_9_2_A1_run02_baro_bias` | `Run02` | `baro_bias` | `HIGHRES_IMU` (`pressure_alt_m`, `abs_pressure_hpa`) | `+7.5 m` altitude bias (hydrostatic pressure shift) on fresh `IMU_BARO_ALT_MASK` cruise rows | `~20 s` cruise | `MS_BARO_SESSION_ALT_DRIFT` (`barometer`) |
| `m3_9_2_A2_run03_baro_freeze` | `Run03` | `baro_freeze` | `HIGHRES_IMU` (`pressure_alt_m`, `abs_pressure_hpa`) | Freezes baro altitude & pressure at early-climb sample across `~2 -> 25 m AGL` ascent | `~20 s` climb | `MS_BARO_SESSION_ALT_DRIFT` (`barometer`) |
| `m3_9_2_A3_run02_mag_disturbance` | `Run02` | `mag_disturbance` | `HIGHRES_IMU` (`mag_x_gauss`, `mag_y_gauss`, `mag_z_gauss`) | Additive vector bias `(+0.55, +0.45, +0.40) G` + zero-mean deterministic noise (`seed=102`) pushing norm `> 0.75 G` | `~20 s` cruise | `MS_MAG_NORM_ANOMALY` (`magnetometer`) |
| `m3_9_2_A4_run03_mag_disturbance_drop` | `Run03` | `mag_disturbance` | `HIGHRES_IMU` (`mag_x_gauss`, `mag_y_gauss`, `mag_z_gauss`) | Deterministic scaling (`scale=0.25`) attenuating field norm `< 0.20 G` (`seed=103`) | `~20 s` cruise | `MS_MAG_NORM_ANOMALY` (`magnetometer`) |
| `m3_9_2_A5_run02_gps_plus_baro` | `Run02` | `gps_plus_baro` (`multi_sensor`) | `GPS_RAW_INT` + `HIGHRES_IMU` | Concurrent `-20.0 m` West `gps_constant_offset` AND `+7.5 m` `baro_bias` in matching `[t0, t1]` cruise window | `~20 s` cruise | `multi_sensor_corroborated_anomaly` (`CRITICAL`, `STRONG`) |
| `m3_9_2_A6_run03_gps_plus_accel` | `Run03` | `gps_plus_accel` (`multi_sensor`) | `GPS_RAW_INT` + `HIGHRES_IMU` | Concurrent `0 -> +30.0 m` East `gps_gradual_drift` AND `+1.6 m/s^2` Z-axis `imu_accel_bias` in matching `[t0, t1]` cruise window | `~25 s` cruise | `multi_sensor_corroborated_anomaly` (`CRITICAL`, `STRONG`) |

### Group B — Independent-Source Replications of Known Fault Types (`8` Scenarios)
*(Previously developed fault types applied to independent flights `Run02` & `Run03`; strictly labeled `heldout_known_replication`, never `heldout_unseen_fault`.)*

| Scenario ID | Source Flight | Fault Type | Parameters | Window (~s) | Category |
|---|---|---|---|---|---|
| `m3_9_2_B1_run02_gps_constant_offset` | `Run02` | `gps_constant_offset` | `+18.0 m` North, `-12.0 m` East (`21.6 m`) | `~20 s` cruise | `gps_position_fault` |
| `m3_9_2_B2_run03_gps_gradual_drift` | `Run03` | `gps_gradual_drift` | `0.0 -> +32.0 m` East linear ramp | `~25 s` cruise | `gps_position_fault` |
| `m3_9_2_B3_run02_gps_position_freeze` | `Run02` | `gps_position_freeze` | Freeze at first sample across low-speed box & `5 s` corner holds | `~20 s` cruise | `gps_position_fault` |
| `m3_9_2_B4_run03_gps_missing_data` | `Run03` | `gps_missing_data` | Controlled missing GPS payload + `gps_position_valid = <NA>` | `~10 s` cruise | `gps_data_quality` |
| `m3_9_2_B5_run02_gps_invalid_measurement` | `Run02` | `gps_invalid_measurement` | Finite out-of-range WGS-84 `(92.5 deg, -184.0 deg)` | `~5 s` cruise | `gps_data_quality` |
| `m3_9_2_B6_run03_imu_accel_bias` | `Run03` | `imu_accel_bias` | `+1.4 m/s^2` on `accel_z_mps2` | `~20 s` cruise | `imu_accel` |
| `m3_9_2_B7_run02_imu_accel_spike` | `Run02` | `imu_accel_spike` | `+10.5 m/s^2` on `accel_z_mps2` (`seed=207`) | `~0.5 s` cruise | `imu_accel` |
| `m3_9_2_B8_run03_imu_gyro_bias` | `Run03` | `imu_gyro_bias` | `-0.22 rad/s` on `gyro_z_rad_s` | `~20 s` cruise | `imu_gyro` |

---

## 4. Zero-Leakage & Integrity Guarantees

1. **Source Immutability:** `Run01`, `Run02`, `Run03`, and M3.7 Stage A/B CSVs/metadata remain strictly untouched; SHA-256 checksums verified before and after dataset generation.
2. **Schema, Clock & Identity Preservation:** Every output preserves the exact `86`-column `integrity_v2.1` schema, column order, row count, `received_at_utc`, `received_mono_ns`, `time_usec`, `time_boot_ms`, `src_system`, `src_component`, `message_type`, and unrelated telemetry streams.
3. **Frozen Detectors:** Neither `M3.4.1-v1` nor `M3.8-v1` rules, constants, or thresholds may be modified or tuned on any `m3_9_2` result.
4. **Strict Evaluation Category Separation:** Results must be reported across 4 distinct categories:
   1. `development_fault_benchmark` (`m3_7` + `m3_7b`)
   2. `heldout_known_replication` (`Group B`, 8 experiments)
   3. `heldout_unseen_fault` (`Group A`, 6 experiments)
   4. `heldout_normal` (`Run02` + `Run03`, 2 flights)
5. **Combined-Fault Independence & Accounting:** Combined faults emit explicit provenance for both independent component perturbations and are evaluated on both episode-level matching (`multi_sensor` GT) and modality-corroboration accuracy (reporting explicitly whether a detector caught only 1 modality vs corroborated both modalities).
6. **Validation Gate (`m3_9_fully_validated`):** Remains `false` unless *all* required protocol validation tiers (including closed-loop armed SITL fault captures not yet performed) are genuinely satisfied.
