# NAVGUARD M3.9.2 — Independent Held-Out Fault Evaluation Results

- **Milestone:** M3.9.2 — Independent Held-Out Fault Validation of Frozen Detectors
- **Protocol:** [M3_9_2_heldout_fault_validation_protocol.md](file:///home/sejal/NAVGUARD/docs/M3_9_2_heldout_fault_validation_protocol.md)
- **Frozen Detectors Under Test:** `M3.4.1-v1` ([anomaly_detector.py](file:///home/sejal/NAVGUARD/telemetry_analysis/anomaly_detector.py)), `M3.8-v1` ([multisensor_detector.py](file:///home/sejal/NAVGUARD/telemetry_analysis/multisensor_detector.py)) — zero rules or thresholds modified
- **Held-Out Source Baselines:**
  - `Run02` ([baseline_normal_run02_flight_20261207_final_retry.csv](file:///home/sejal/NAVGUARD/data/baseline_normal_run02_flight_20261207_final_retry.csv), SHA-256 `c08aac310edda89b66ba12ed09ea0f1d5ed046c41875653840c8f0fca28295a1`)
  - `Run03` ([baseline_normal_run03_flight_20261207.csv](file:///home/sejal/NAVGUARD/data/baseline_normal_run03_flight_20261207.csv), SHA-256 `10178225d76e4baba1a77549ab4910ed661b80a51cce34a7cbdd3b7f698132fb`)

> [!IMPORTANT]
> **Partial Held-Out Generalization Confirmed; `m3_9_fully_validated = false`.**
> Across **16** independent held-out datasets (**6** previously unseen fault scenarios, **8** independent-source fault replications, **2** held-out normal flights), frozen **`M3.8-v1`** achieved **`14 / 14` (`100%`)** fault detection with **`0` false positives** across `0.198625 h` of unseen normal flight, whereas **`M3.4.1-v1`** missed **`7 / 14`** scenarios (`0/2` barometer, `0/2` magnetometer, `0/3` IMU) and only partially detected the `2` combined multi-sensor scenarios (GPS-only). Because M3.9.2 injects faults offline into post-capture telemetry rather than executing closed-loop armed PX4 SITL fault flights (`Tier 3`), `m3_9_fully_validated` strictly remains **`false`**.

---

## 1. Experiment Summary Across Four Strictly Separated Categories

| Evaluation Category | Datasets | Fault Scenarios | M3.8 TP / FP / FN | M3.8 Precision / Recall / F1 | M3.4.1 TP / FP / FN | M3.4.1 Precision / Recall / F1 | Notes |
|---|---:|---:| :---: | :---: | :---: | :---: |---|
| **1. Development Fault Benchmark (`m3_7` + `m3_7b`)** | `12` | `12` | `12 / 0 / 0` | `1.0000 / 1.0000 / 1.0000` | `7 / 0 / 5` | `1.0000 / 0.5833 / 0.7368` | M3.7 Stage A (`Run01` derived) + Stage B disarmed |
| **2. Held-Out Known-Fault Replications (`Group B`)** | `8` | `8` | **`8 / 0 / 0`** | **`1.0000 / 1.0000 / 1.0000`** *(Recall 95% CI `[0.6756, 1.0]`)* | `5 / 0 / 3` | `1.0000 / 0.6250 / 0.7692` *(Recall 95% CI `[0.3057, 0.8632]`)* | Known fault types on independent `Run02`/`Run03` flights |
| **3. Held-Out Unseen Fault Types (`Group A`)** | `6` | `6` | **`6 / 0 / 0`** | **`1.0000 / 1.0000 / 1.0000`** *(Recall 95% CI `[0.6097, 1.0]`)* | `2* / 0 / 4` | `1.0000 / 0.3333 / 0.5000` *(Recall 95% CI `[0.0968, 0.7]`)* | `*M3.4.1` only sees GPS half of `A5`/`A6` (`0/4` baro/mag) |
| **4. Held-Out Normal Flights (`Run02` + `Run03`)** | `2` | `0` | `0` FPs (`0.0 / flight`, `0.0 / h`) | `Precision=None, Recall=None` | `0` FPs (`0.0 / flight`, `0.0 / h`) | `Precision=None, Recall=None` | `0.198625 h` (`715.05 s`) zero false alarms |

*(Undefined denominators — normal-flight precision/recall and fault-only FP/flight-hour rates — are explicitly reported as `None` rather than fabricated `0.0`/`1.0` values.)*

---

## 2. Group A — Previously Unseen Held-Out Fault Scenarios (`6` Experiments)

| Scenario ID | Source | Fault Type | Target Stream (`Rows Mod`) | GT Interval (`mono_ns`) & Dur | SHA-256 Prefix | M3.8 Result (`Latency`, `Severity`, `Strength`, `Codes`) | M3.4.1 Result (`Latency`, `Codes`) |
|---|---|---|---|---|---|---|---|
| `m3_9_2_A1_run02_baro_bias` | `Run02` | `baro_bias` | `HIGHRES_IMU` (`400`) | `40895045984622`–`40914971587904` (`19.93 s`) | `89e016ab862f` | **`TP`** (`0.0000 s`, `MEDIUM`, `MODERATE`, `MS_BARO_SESSION_ALT_DRIFT`) | **`FN`** (`None`, `[]`) |
| `m3_9_2_A2_run03_baro_freeze` | `Run03` | `baro_freeze` | `HIGHRES_IMU` (`400`) | `45464494723604`–`45484439299855` (`19.95 s`) | `10c3afa373e0` | **`TP`** (`+3.9399 s`, `HIGH`, `MODERATE`, `MS_BARO_SESSION_ALT_DRIFT`) | **`FN`** (`None`, `[]`) |
| `m3_9_2_A3_run02_mag_disturbance` | `Run02` | `mag_disturbance` | `HIGHRES_IMU` (`143`) | `40927131617363`–`40947012190691` (`19.88 s`) | `94dae7fc744e` | **`TP`** (`0.0000 s`, `HIGH`, `MODERATE`, `MS_MAG_NORM_ANOMALY`) | **`FN`** (`None`, `[]`) |
| `m3_9_2_A4_run03_mag_disturbance_drop` | `Run03` | `mag_disturbance` | `HIGHRES_IMU` (`286`) | `45511123882038`–`45531038969425` (`19.92 s`) | `2d7a44572538` | **`TP`** (`0.0000 s`, `HIGH`, `MODERATE`, `MS_MAG_NORM_ANOMALY`) | **`FN`** (`None`, `[]`) |
| `m3_9_2_A5_run02_gps_plus_baro` | `Run02` | `gps_plus_baro` | `GPS_RAW_INT`+`HIGHRES_IMU` (`1000`) | `40927060161407`–`40947051858023` (`19.99 s`) | `e9453ea82e77` | **`TP`** (`0.0000 s`, **`CRITICAL`**, **`STRONG`**, `multi_sensor_corroborated_anomaly` `['gps','barometer','estimator']`) | `TP` *(GPS only)* (`0.0000 s`, `LOW/HIGH`, `2` dups) |
| `m3_9_2_A6_run03_gps_plus_accel` | `Run03` | `gps_plus_accel` | `GPS_RAW_INT`+`HIGHRES_IMU` (`1999`) | `45523778755540`–`45548769697760` (`24.99 s`) | `1fc139291cbb` | **`TP`** (`+0.0120 s`, **`CRITICAL`**, **`STRONG`**, `multi_sensor_corroborated_anomaly` `['gps','imu_accel','estimator']`) | `TP` *(GPS only)* (`+12.5142 s`, `LIMITED`, `1` dup) |

### Group A Latency, Diagnostic & Modality Coverage Summary
- **M3.8 Group A Latency (`N=6`):** `min = 0.0000 s`, `median = 0.0000 s`, `mean = 0.6586 s`, `max = 3.9399 s` (`P95 = None`, `N < 20`). On `A2_run03_baro_freeze`, the `3.94 s` delay reflects genuine climb accumulation before barometric altitude diverged `>= 5.0 m` from the session datum.
- **M3.4.1 Group A Latency (`N=2`):** `min = 0.0000 s`, `median = 6.2571 s`, `max = 12.5142 s`.
- **Combined-Fault Corroboration (`A5`, `A6`):** **`M3.8-v1` corroborated both physical modalities (`2 / 2`, `100%`)**, escalating severity to `CRITICAL` and evidence strength to `STRONG`; **`M3.4.1-v1` covered `0 / 2` non-GPS modalities** and lagged by `12.51 s` on `gps_plus_accel` while waiting for linear GPS drift alone.
- **Explainability Completeness:** `100.0%` across all emitted diagnostics/events in both detectors.

---

## 3. Group B — Independent-Source Known-Fault Replications (`8` Experiments)

| Scenario ID | Source | Fault Type | Target Stream (`Rows Mod`) | GT Interval (`mono_ns`) & Dur | SHA-256 Prefix | M3.8 Result (`Latency`, `Severity`, `Strength`, `Codes`) | M3.4.1 Result (`Latency`, `Codes`) |
|---|---|---|---|---|---|---|---|
| `m3_9_2_B1_run02_gps_constant_offset` | `Run02` | `gps_constant_offset` | `GPS_RAW_INT` (`625`) | `40893722026656`–`40914527868197` (`20.81 s`) | `d9e0062c0120` | **`TP`** (`0.0000 s`, `HIGH`, `MODERATE`, `NAV_POS_SUSTAINED_DIVERGENCE`) | **`TP`** (`0.0000 s`, `2` dups) |
| `m3_9_2_B2_run03_gps_gradual_drift` | `Run03` | `gps_gradual_drift` | `GPS_RAW_INT` (`750`) | `45493773126005`–`45518746911693` (`24.97 s`) | `6e65cd99d883` | **`TP`** (`+11.6310 s`, `HIGH`, `MODERATE`, `NAV_POS_SUSTAINED_DIVERGENCE`) | **`TP`** (`+11.6310 s`, `1` dup) |
| `m3_9_2_B3_run02_gps_position_freeze` | `Run02` | `gps_position_freeze` | `GPS_RAW_INT` (`625`) | `40957059925246`–`40977868396438` (`20.81 s`) | `bf36a2cf1553` | **`TP`** (`+4.9000 s`, `HIGH`, `MODERATE`, `NAV_HOST_RESIDUAL_RATE_*` + `NAV_POS_*`) | **`TP`** (`+7.7000 s`, `21` dups) |
| `m3_9_2_B4_run03_gps_missing_data` | `Run03` | `gps_missing_data` | `GPS_RAW_INT` (`315`) | `45563798160784`–`45574264924864` (`10.47 s`) | `97e3def01ddf` | **`TP`** (`-0.0331 s`, `LOW`, `LIMITED`, `MS_QUAL_GPS_STREAM_GAP` + `NAV_GPS_INVALID_FIX_EXCLUDED`) | **`TP`** (`None`, `NAV_GPS_INVALID_FIX_EXCLUDED`) |
| `m3_9_2_B5_run02_gps_invalid_measurement` | `Run02` | `gps_invalid_measurement` | `GPS_RAW_INT` (`160`) | `40983736785670`–`40989036700971` (`5.30 s`) | `d93e1567e8d2` | **`TP`** (`0.0000 s`, `MEDIUM`, `LIMITED`, `NAV_DATA_INVALID_COORDINATES`) | **`TP`** (`0.0000 s`, `NAV_DATA_INVALID_COORDINATES`) |
| `m3_9_2_B6_run03_imu_accel_bias` | `Run03` | `imu_accel_bias` | `HIGHRES_IMU` (`1000`) | `45549128753171`–`45569109108413` (`19.98 s`) | `b0b0b5b9cde4` | **`TP`** (`0.0000 s`, `HIGH`, `MODERATE`, `MS_IMU_ACCEL_SUSTAINED_RESIDUAL`) | **`FN`** (`None`, `[]`) |
| `m3_9_2_B7_run02_imu_accel_spike` | `Run02` | `imu_accel_spike` | `HIGHRES_IMU` (`25`) | `40967051635209`–`40967531933531` (`0.48 s`) | `b72b8dfe7ea6` | **`TP`** (`0.0000 s`, `HIGH`, `MODERATE`, `MS_IMU_ACCEL_SPIKE`) | **`FN`** (`None`, `[]`) |
| `m3_9_2_B8_run03_imu_gyro_bias` | `Run03` | `imu_gyro_bias` | `HIGHRES_IMU` (`1000`) | `45575128799071`–`45595115490105` (`19.99 s`) | `c1fedd423dfe` | **`TP`** (`0.0000 s`, `HIGH`, `MODERATE`, `MS_IMU_GYRO_ATT_RATE_INCONSISTENCY`) | **`FN`** (`None`, `[]`) |

### Group B Replication Findings
- **M3.8 Group B Latency (`N=8`):** `min = -0.0331 s` (`B4_gps_missing_data`), `median = 0.0000 s`, `mean = 2.0622 s`, `max = 11.6310 s` (`B2_gps_gradual_drift`). Zero false positives; all multi-burst GPS freeze alerts in `B3` were consolidated into `1` diagnostic (`0` duplicates vs `21` duplicates in M3.4.1).
- **Motion-Rate Effect Observed (`B3_run02_gps_position_freeze`):** Lower-speed `Run02` (`10 m` AGL / `5 s` corner hold) slowed horizontal freeze divergence relative to fast `Run01` (`+4.90 s` M3.8 / `+7.70 s` M3.4.1 vs `+1.10 s` in M3.7 `StageA_C`), confirming trajectory dependence without tuning thresholds.

---

## 4. Limitations & Remaining Validation Gaps

1. **Offline Injection vs. Closed-Loop PX4 EKF2 Physics:** M3.9.2 injects faults post-capture into `Run02` and `Run03` CSVs; coupled EKF2 estimates (`GLOBAL_POSITION_INT`, `ATTITUDE`, `ESTIMATOR_STATUS`) retain nominal flight trajectories and cannot test closed-loop EKF2 rejection or PX4 failsafes (`Tier 3` armed SITL fault captures remain pending, so `m3_9_fully_validated = false`).
2. **Sample Size Uncertainty:** Despite `100%` point recall in both held-out groups (`6/6` Group A, `8/8` Group B), small-sample Wilson 95% CIs span `[0.6097, 1.0]` (Group A) and `[0.6756, 1.0]` (Group B).
3. **Calm SITL Environment Only:** Real-world weather/wind gusts, thermal barometer drift, electromagnetic interference, and RF spoofing waveforms are outside SITL simulation scope.
