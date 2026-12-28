# NAVGUARD — M3.9 Experimental Evaluation & Generalization Results

**Evaluation Framework:** [evaluation.py](file:///home/sejal/NAVGUARD/telemetry_analysis/evaluation.py)  
**Evaluation Protocol:** [M3_9_evaluation_protocol.md](file:///home/sejal/NAVGUARD/docs/M3_9_evaluation_protocol.md)  
**Test Suite:** [test_evaluation.py](file:///home/sejal/NAVGUARD/tests/test_evaluation.py)

> [!WARNING]
> **Validation Status: Held-Out Normal Baselines & M3.9.2 Offline Held-Out Faults Complete (`0` False Positives); Closed-Loop Armed Fault Flights Pending (`m3_9_fully_validated = false`).**  
> Two independent held-out normal flights (`Run02`, `Run03`, `0.198625 h`, `0` FPs) and **14** offline M3.9.2 held-out fault experiments (**6** previously unseen fault types, **8** independent-source replications) have been evaluated cleanly under frozen `M3.4.1-v1` and `M3.8-v1` thresholds (`M3.8`: `14/14` held-out detection; `M3.4.1`: `7/14`, missing barometer/magnetometer/IMU and seeing only GPS on combined faults). Because `m3_9_2` uses offline telemetry perturbations without closed-loop EKF2 feedback (`held_out_closed_loop_fault_flights_available = 0`), `m3_9_fully_validated` strictly remains **`false`**.

---

## 1. Dataset Registry Summary (35 Inventoried Datasets)

| Dataset ID | Split | Kind | Flight / Ground | Eligible | SHA-256 Prefix | Status / Exclusion Reason |
| --- | --- | --- | --- | :---: | --- | --- |
| `run01_normal_flight` | `calibration` | `normal_flight` | `airborne_flight` | Yes | `9f0800f9a0bc` | Calibration normal baseline (`466.60 s`, M3.5 `ACCEPTED 20/20`) |
| `stage_a_A` (`gps_constant_offset`) | `development` | `injected_fault` | `airborne_flight` | Yes | `486eeb819550` | Offline Stage A perturbation of Run01 |
| `stage_a_B` (`gps_gradual_drift`) | `development` | `injected_fault` | `airborne_flight` | Yes | `bad87f50634f` | Offline Stage A perturbation of Run01 |
| `stage_a_C` (`gps_position_freeze`) | `development` | `injected_fault` | `airborne_flight` | Yes | `1d967f779c07` | Offline Stage A perturbation of Run01 |
| `stage_a_D` (`gps_missing_data`) | `development` | `injected_fault` | `airborne_flight` | Yes | `316af6ced30a` | Offline Stage A perturbation of Run01 |
| `stage_a_E` (`gps_invalid_measurement`) | `development` | `injected_fault` | `airborne_flight` | Yes | `49a877932510` | Offline Stage A perturbation of Run01 |
| `stage_a_F` (`imu_accel_bias`) | `development` | `injected_fault` | `airborne_flight` | Yes | `0950df329aba` | Offline Stage A perturbation of Run01 |
| `stage_a_G` (`imu_accel_spike`) | `development` | `injected_fault` | `airborne_flight` | Yes | `3ff636baf38d` | Offline Stage A perturbation of Run01 |
| `stage_a_H` (`imu_gyro_bias`) | `development` | `injected_fault` | `airborne_flight` | Yes | `879753d8fe98` | Offline Stage A perturbation of Run01 |
| `stage_b_gps_loss` | `development` | `injected_fault` | `disarmed_ground` | Yes | `287f660288d6` | Disarmed SITL fault injection |
| `stage_b_gps_wrong` | `development` | `injected_fault` | `disarmed_ground` | Yes | `d2aa374d8290` | Disarmed SITL fault injection |
| `stage_b_imu_accel_garbage` | `development` | `injected_fault` | `disarmed_ground` | Yes | `e3dfa00959a5` | Disarmed SITL fault injection |
| `stage_b_imu_gyro_garbage` | `development` | `injected_fault` | `disarmed_ground` | Yes | `a1c746ec3055` | Disarmed SITL fault injection |
| `stage_b_gps_stuck_handshake` | `development` | `stationary_control` | `disarmed_ground` | No | `77153cb34c3e` | Stationary control: frozen GPS cannot diverge while motionless |
| `archival_run01_preflight` | `development` | `archival` | `stationary_ground` | No | `971834c4ee07` | Rejected preflight static capture (`alt_exc=0.133 m`) |
| `archival_telemetry_m2_1` | `development` | `archival` | `stationary_ground` | No | `722caa1e3e6b` | Static M2.1 diagnostic capture (`alt_exc=0.093 m`) |
| `archival_telemetry_v2` | `development` | `archival` | `stationary_ground` | No | `1ec2e32c4542` | Archival 600-row `integrity_v2` capture |
| `archival_telemetry_v1` | `development` | `archival` | `stationary_ground` | No | `ef22e7e98332` | Legacy `legacy_v1` static capture |
| `rejected_baseline_normal_run02_flight_20261207` | `development` | `archival` | `stationary_ground` | No | `90e1b820c99d` | Rejected aborted ground capture (`PREFLIGHT_FAILED`: stale heartbeat prior to `recv_match` fix) |
| `run02_heldout_flight` | `held_out` | `normal_flight` | `airborne_flight` | Yes | `c08aac310edd` | Supervised Run02 (`349.73 s`, `10 m AGL`, `5` laps x `20 m`, M3.5 `ACCEPTED 20/20`) |
| `run03_heldout_flight` | `held_out` | `normal_flight` | `airborne_flight` | Yes | `10178225d76e` | Supervised Run03 (`365.32 s`, `25 m AGL`, `3` laps x `45 m`, M3.5 `ACCEPTED 20/20`) |
| `m3_9_2_A1..A6` (`6` unseen fault scenarios) | `held_out` | `injected_fault` | `airborne_flight` | Yes | `data/experiments/m3_9_2/` | Offline held-out unseen faults (`baro_bias`, `baro_freeze`, `mag_disturbance`, `gps_plus_baro`, `gps_plus_accel`) |
| `m3_9_2_B1..B8` (`8` replications) | `held_out` | `injected_fault` | `airborne_flight` | Yes | `data/experiments/m3_9_2/` | Offline held-out independent-source replications on `Run02` & `Run03` |

### Four-Category Separated Results (M3.8-v1 vs. M3.4.1-v1)
Full per-scenario breakdown and manifests are detailed in [M3_9_2_heldout_fault_results.md](file:///home/sejal/NAVGUARD/docs/experiments/M3_9_2_heldout_fault_results.md) and [M3_5_Run03_normal_flight_report.md](file:///home/sejal/NAVGUARD/docs/experiments/M3_5_Run03_normal_flight_report.md):

| Evaluation Category | Datasets | M3.8-v1 (`TP/FP/FN`, `F1` / Normal FP) | M3.4.1-v1 (`TP/FP/FN`, `F1` / Normal FP) |
| --- | :---: | --- | --- |
| **1. Development Fault Benchmark (`m3_7` + `m3_7b`)** | `12` | `12/0/0`, `P=1.0, R=1.0, F1=1.0000` | `7/0/5`, `P=1.0, R=0.5833, F1=0.7368` |
| **2. Held-Out Known-Fault Replications (`m3_9_2 B1..B8`)** | `8` | `8/0/0`, `P=1.0, R=1.0, F1=1.0000` (mean lat `2.0622 s`) | `5/0/3`, `P=1.0, R=0.6250, F1=0.7692` |
| **3. Held-Out Unseen Fault Types (`m3_9_2 A1..A6`)** | `6` | `6/0/0`, `P=1.0, R=1.0, F1=1.0000` (mean lat `0.6586 s`; `2/2 CRITICAL`) | `2/0/4` *(GPS-only)*, `P=1.0, R=0.3333, F1=0.5000` |
| **4. Held-Out Normal Flights (`Run02 + Run03`, `0.198625 h`)** | `2` | `0` FPs (`0.0 / flight`, `0.0 / h`) | `0` FPs (`0.0 / flight`, `0.0 / h`) |
| **Calibration Normal Flight (`Run01`, `0.129612 h`)** | `1` | `0` FPs (`0.0 / flight`, `0.0 / h`) | `0` FPs (`0.0 / flight`, `0.0 / h`) |

- **`m3_9_offline_heldout_validated`:** `True` (`Run02`, `Run03`, `Group A` `6/6`, `Group B` `8/8`)
- **`m3_9_fully_validated`:** **`False`** (`held_out_closed_loop_fault_flights_available = 0`; Tier 3 armed SITL fault flights remain pending)

---

## 2. Identical-Population Head-to-Head Comparison: M3.4.1 vs. M3.8

Evaluated identically across the **15 eligible datasets** (`1` calibration normal flight + `2` held-out normal flights + `12` development injected-fault episodes):

| Metric | M3.4.1 (`M3.4.1-v1`) | M3.8 (`M3.8-v1`) |
| --- | :---: | :---: |
| **Datasets Evaluated** | `15` (`3` normal + `12` dev fault) | `15` (`3` normal + `12` dev fault) |
| **Episode TP / FP / FN** | `7` / `0` / `5` | `12` / `0` / `0` |
| **Duplicate Detections Suppressed** | `48` | `0` (already consolidated by M3.8 correlation) |
| **Precision** | `1.0000` (95% Wilson CI: `[0.6457, 1.0000]`) | `1.0000` (95% Wilson CI: `[0.7575, 1.0000]`) |
| **Recall** | `0.5833` (95% Wilson CI: `[0.3195, 0.8067]`) | `1.0000` (95% Wilson CI: `[0.7575, 1.0000]`) |
| **F1 Score** | `0.7368` | `1.0000` |
| **Scenario Detection Rate** | `0.5833` (`7 / 12`) | `1.0000` (`12 / 12`) |
| **Timed Detections (`N`)** | `6` (`StageA_D` aggregate-only has no timestamp) | `12` |
| **Latency (min / median / mean / max)** | `0.0000` / `1.8068` / `5.5733` / `18.0264 s` | `-0.0357` / `0.0000` / `1.0844` / `11.8000 s` |
| **P95 Latency (`min_p95_samples=20`)** | `None` (undefined: `N=6 < 20`) | `None` (undefined: `N=12 < 20`) |
| **Negative Latencies Preserved** | `0` | `2` (`-0.0357 s` on `StageA_D`, `-0.0055 s` on `StageB_gps_loss`) |
| **Normal-Flight FPs (`Run01 + Run02 + Run03`, `0.328237 h`)** | `0` (`0.0 / flight`, `0.0 / h`) | `0` (`0.0 / flight`, `0.0 / h`) |
| **Explainability Completeness** | `100.0%` (`56` records) | `100.0%` (`14` correlated diagnostics) |

### Fault-Category Detection Breakdown

| Fault Category | GT Episodes | M3.4.1 Detected / Rate | M3.8 Detected / Rate | Notes |
| --- | :---: | :---: | :---: | --- |
| `gps_position_fault` (`A, B, C`) | `3` | `3` (`100%`) | `3` (`100%`) | Both detect; M3.8 consolidates `StageA_C`'s `42` extra rate bursts (`lat=1.10 s` vs `3.60 s`) |
| `gps_data_quality` (`D, E`) | `2` | `2` (`100%`) | `2` (`100%`) | M3.4.1 `StageA_D` is untimed aggregate only (`latency=None`); M3.8 localizes gap (`-0.0357 s`) |
| `gps_sitl_fault` (`gps_loss, gps_wrong`) | `2` | `2` (`100%`) | `2` (`100%`) | In `sitl_gps_loss`, M3.4.1 cannot timestamp the outage until post-recovery (`+18.03 s`), whereas M3.8 detects stream gap at `-0.0055 s` |
| `imu_accel` (`F, G, sitl_accel_garbage`) | `3` | **`0` (`0%`)** | **`3` (`100%`)** | Completely missed by GPS-vs-fused alone; M3.8 catches at `0.000–0.035 s` |
| `imu_gyro` (`H, sitl_gyro_garbage`) | `2` | **`0` (`0%`)** | **`2` (`100%`)** | Completely missed by GPS-vs-fused alone; M3.8 catches at `0.000–0.105 s` |

### M3.8 Diagnostic Distributions (`14` Emitted Diagnostics)
- **Severity:** `HIGH: 10`, `MEDIUM: 1`, `LOW: 3`, `CRITICAL: 0` (single-modality/single-fault scenarios never auto-escalate to `CRITICAL`).
- **Evidence Strength:** `MODERATE: 8`, `LIMITED: 4`, `STRONG: 2` (`sitl_gps_loss`, `sitl_gps_wrong`).
- **Correlation Types:** `single_sensor_anomaly: 5`, `telemetry_quality_issue: 4`, `navigation_inconsistency: 3`, `correlated_estimator_and_physical_sensor: 2`.

---

## 3. Robustness Evaluation & Discovered M3.8 Defect

Running `evaluate_robustness_suite()` stress-tested M3.8 across 6 controlled degraded telemetry regimes:

| Check ID | Condition Tested | Expected & Observed Outcome | Status |
| --- | --- | --- | :---: |
| `missing_streams` | Absent `ATTITUDE`, `HIGHRES_IMU`, `ESTIMATOR_STATUS`, `LOCAL_POSITION_NED` | `overall_status = insufficient_evidence`, `MS_QUAL_MISSING_REQUIRED_STREAMS`, `0` physical faults claimed, `LIMITED` strength | Pass |
| `stale_telemetry_gap` | Barometer updates frozen permanently after step 10 (`3.5 s` trailing stall) | `overall_status = quality_advisory`, `MS_QUAL_BARO_STALE_GAP`, zero false `MS_BARO_*` alerts | Pass |
| `invalid_wgs84_fields` | Out-of-bounds `(95.0, 185.0)` deg WGS-84 coordinates | `overall_status = quality_advisory`, `NAV_DATA_INVALID_COORDINATES` | Pass |
| `altered_message_rate_nominal` | `10 Hz` cadence, 4-step sub-rate baro updates | `overall_status = nominal`, `0` events | Pass |
| `session_boundary_isolation` | `7.0 s` clock gap splitting session `0` and session `1` inside accel spike | Emits isolated detections in sessions `[0, 1]` without cross-session merge | Pass |
| `degraded_timestamp_ordering` | Non-monotonic host timestamp regression | `overall_status = insufficient_evidence`, `MS_QUAL_TIMESTAMP_DISCONTINUITY` | Pass |

**Defect Discovered & Fixed (`test_trailing_stale_substream_freeze_detected`):**
During the first M3.9 run (`task-1795`), `stale_telemetry_gap` failed because `_detect_group_f_system_and_quality` in [multisensor_detector.py](file:///home/sejal/NAVGUARD/telemetry_analysis/multisensor_detector.py) only inspected `fresh_rows.diff()`, missing a permanent sub-stream freeze that persists through session end (`t_max - last_fresh > max_mag_baro_stale_gap_s`). Per M3.9 defect handling rules, we added regression test `test_trailing_stale_substream_freeze_detected` in [test_multisensor_detector.py](file:///home/sejal/NAVGUARD/tests/test_multisensor_detector.py) (verified failing before the fix), then added trailing and leading stall checks without altering any calibration thresholds.

---

## 4. Statistical & Generalization Limitations

1. **Partial Held-Out Validation Only (`m3_9_fully_validated = False`):** `Run01` was used for M3.8 calibration; `Stage A (A..H)` derive from `Run01`; `Stage B` runs were disarmed captures inspected during M3.8 development. `Run02` (`0.097148 h`) and `Run03` (`0.101477 h`) plus `m3_9_2` (`14` offline scenarios across `Group A` unseen faults & `Group B` replications) establish offline held-out performance with `0` normal-flight FPs, while closed-loop armed SITL fault captures remain uncollected.
2. **Wide Confidence Intervals at Small Sample Sizes:** Even at `100%` point recall, Wilson 95% CIs span `[0.7575, 1.0000]` (dev `N=12`), `[0.6756, 1.0000]` (`Group B`, `N=8`), and `[0.6097, 1.0000]` (`Group A`, `N=6`).
3. **Zero FPs Across `3` Calm SITL Flights (`0.328237 h`) != Zero Real-World FAR:** Unseen flights with windy disturbances, aggressive maneuvers, QNH barometric drift, or urban magnetic/RF anomalies remain untested.
4. **No Closed-Loop Airborne PX4 EKF2 Fault Response Telemetry Yet:** Concurrent `GPS + Baro` and `GPS + Accel` corroboration was validated on offline held-out telemetry (`m3_9_2_A5` & `A6`); closed-loop armed SITL EKF2 rejection and PX4 failsafe behavior (`Tier 3`) remain pending.
