# NAVGUARD — M3.8 Multi-Sensor Anomaly Detection Experimental Evaluation

**Detector Implementation:** [multisensor_detector.py](file:///home/sejal/NAVGUARD/telemetry_analysis/multisensor_detector.py)  
**Design Specification:** [M3_8_unified_multisensor_detection_design.md](file:///home/sejal/NAVGUARD/docs/M3_8_unified_multisensor_detection_design.md)

---

## 1. Central Research Question & Summary Answer

**Research Question:** *Can explainable multi-sensor consistency analysis identify navigation and sensor anomalies that are not apparent from GPS-versus-fused-position comparison alone?*

**Measured Finding:** **Yes.** Evaluated read-only across the accepted nominal Run01 flight, all 8 M3.7 Stage A offline fault-injection datasets, and all 4 active M3.7 Stage B disarmed PX4 SITL failure datasets:
- **GPS-vs-fused baseline alone (`M3.4.1`):** Produced `0` anomaly events on **5 of 12** injected fault scenarios (`StageA_F` IMU accel bias, `StageA_G` IMU accel spike, `StageA_H` IMU gyro bias, `StageB_sitl_imu_accel_garbage`, and `StageB_sitl_imu_gyro_garbage`).
- **M3.8 Unified Engine:** Detected all **12 / 12** active fault episodes with **0 false alarms** on Run01 nominal flight (124,576 rows) and **0 false alarms** on outside-window baseline segments (**Episode Precision = 1.0000, Recall = 1.0000, F1 = 1.0000**; see scoring protocol below).

---

## 2. Evaluation Datasets & Scoring Protocol

### Evaluated Datasets (All Read-Only, SHA-256 Protected)

1. **Nominal Baseline:** `data/baseline_normal_run01_flight_20261207.csv` (124,576 records, 466.60 s dynamic SITL flight).
2. **M3.7 Stage A (`data/experiments/m3_7/m3_7_{A..H}_*.csv`):** 8 controlled offline injections into immutable Run01 telemetry (`124,576` records each).
3. **M3.7 Stage B Active SITL Faults (`data/experiments/m3_7b/sitl_*.csv`):** 4 disarmed PX4 SITL hardware/sensor failure injections (`sitl_gps_loss`, `sitl_gps_wrong`, `sitl_imu_accel_garbage`, `sitl_imu_gyro_garbage`).
4. **Stationary Handshake Control (Excluded from Fault TP/Recall Scoring):** `data/experiments/m3_7b/sitl_gps_stuck_handshake.csv` (6,615 rows; disarmed stationary ground run — reported separately for false-positive safety verification only).

### Episode-Level Scoring Rules (No Double Counting)

- Ground-truth intervals `[gt_start_ns, gt_end_ns]` come directly from Stage A `manifest.json` (`start_timestamp_mono_ns` / `end_timestamp_mono_ns`) and Stage B `.meta.json` (`fault_activated_mono_ns` / `fault_cleared_mono_ns`) with a ±2.0 s boundary matching window for EKF2 recovery settling.
- Each scenario contains at most **one** fault episode: correlated diagnostics overlapping `[gt_start_ns, gt_end_ns]` (e.g., all 43 sub-events in `StageA_C` merged into 1 `CorrelatedDiagnostic`) count as **at most 1 TP** (`max 1 TP per scenario`). Aggregate `NAV_GPS_INVALID_FIX_EXCLUDED` companion advisories (`start_time=None`) paired with a timed GPS gap diagnostic in `StageA_D` / `StageB_sitl_gps_loss` are neither double-counted as an extra TP nor penalized as an FP.
- Any diagnostic outside the ground-truth window or on nominal `Run01` is counted as a **False Positive (`FP`)**.

---

## 3. Scenario-by-Scenario Results

| Scenario | Rows | M3.4.1 Events | M3.8 Events | M3.8 Diagnostics | M3.8 Status / Highest Sev | Correlation Class & Strength | Latency (s) | TP / FP / FN |
| --- | ---: | ---: | ---: | ---: | --- | --- | ---: | :---: |
| `Run01_normal` | 124,576 | 0 | 0 | 0 | `nominal` / `INFO` | — | — | 0 / 0 / 0 |
| `StageA_A_gps_constant_offset` | 124,576 | 3 | 3 | 1 | `anomaly_detected` / `HIGH` | `navigation_inconsistency` (`MODERATE`) | 0.000 | 1 / 0 / 0 |
| `StageA_B_gps_gradual_drift` | 124,576 | 2 | 2 | 1 | `anomaly_detected` / `HIGH` | `navigation_inconsistency` (`MODERATE`) | 11.800 | 1 / 0 / 0 |
| `StageA_C_gps_position_freeze` | 124,576 | 43 | 43 | 1 | `anomaly_detected` / `HIGH` | `navigation_inconsistency` (`MODERATE`) | 1.100 | 1 / 0 / 0 |
| `StageA_D_gps_missing_data` | 124,576 | 1 | 2 | 2 (1 timed + 1 agg) | `quality_advisory` / `LOW` | `telemetry_quality_issue` (`LIMITED`) | -0.036 | 1 / 0 / 0 |
| `StageA_E_gps_invalid_measurement` | 124,576 | 1 | 1 | 1 | `quality_advisory` / `MEDIUM` | `telemetry_quality_issue` (`LIMITED`) | 0.000 | 1 / 0 / 0 |
| `StageA_F_imu_accel_bias` (+1.5 m/s²) | 124,576 | **0** | 1 | 1 | `anomaly_detected` / `HIGH` | `single_sensor_anomaly` (`MODERATE`) | 0.000 | 1 / 0 / 0 |
| `StageA_G_imu_accel_spike` (+12.0 m/s²) | 124,576 | **0** | 1 | 1 | `anomaly_detected` / `HIGH` | `single_sensor_anomaly` (`MODERATE`) | 0.000 | 1 / 0 / 0 |
| `StageA_H_imu_gyro_bias` (+0.25 rad/s) | 124,576 | **0** | 1 | 1 | `anomaly_detected` / `HIGH` | `single_sensor_anomaly` (`MODERATE`) | 0.000 | 1 / 0 / 0 |
| `StageB_sitl_gps_loss` (disarmed SITL) | 11,688 | 3 | 4 | 2 (1 timed + 1 agg) | `anomaly_detected` / `HIGH` | `correlated_estimator_and_physical_sensor` (`STRONG`) | -0.005 | 1 / 0 / 0 |
| `StageB_sitl_gps_wrong` (disarmed SITL) | 12,216 | 3 | 3 | 1 | `anomaly_detected` / `HIGH` | `correlated_estimator_and_physical_sensor` (`STRONG`) | 0.014 | 1 / 0 / 0 |
| `StageB_sitl_imu_accel_garbage` (disarmed SITL) | 12,213 | **0** | 1 | 1 | `anomaly_detected` / `HIGH` | `single_sensor_anomaly` (`MODERATE`) | 0.035 | 1 / 0 / 0 |
| `StageB_sitl_imu_gyro_garbage` (disarmed SITL) | 12,216 | **0** | 1 | 1 | `anomaly_detected` / `HIGH` | `single_sensor_anomaly` (`MODERATE`) | 0.105 | 1 / 0 / 0 |
| *Control:* `StageB_sitl_gps_stuck_handshake` | 6,615 | 0 | 0 | 0 | `nominal` / `INFO` | — *(stationary control, excluded)* | — | 0 / 0 / — |

### Aggregate Metrics (Run01 + Stage A `A..H` + Stage B Active Faults)

- **True Positives (Episode TP):** `12`
- **False Positives (FP):** `0`
- **False Negatives (FN):** `0`
- **Precision:** `1.0000`
- **Recall:** `1.0000`
- **F1 Score:** `1.0000`

---

## 4. Key Diagnostic Insights

1. **Detection Where Scalar Position Comparison Was Blind (`F, G, H, StageB IMU`):**
   - `StageA_F` sustained accel bias (`MS_IMU_ACCEL_SUSTAINED_RESIDUAL`, `19.98 s` exact match), `StageA_G` accel spike (`MS_IMU_ACCEL_SPIKE`, `0.48 s`), `StageA_H` gyro bias (`MS_IMU_GYRO_ATT_RATE_INCONSISTENCY`, `19.98 s`), `sitl_imu_accel_garbage` (`MS_IMU_ACCEL_DISARMED_INCONSISTENCY`, `17.94 s`), and `sitl_imu_gyro_garbage` (`MS_IMU_GYRO_ATT_RATE_INCONSISTENCY`, `17.84 s`) were all cleanly isolated with `0.000–0.105 s` latency, while `Run01` dynamic maneuvers triggered zero false alarms.
2. **Episode Consolidation Prevents Alert Flooding:**
   - In `StageA_C` (`gps_position_freeze`), 43 raw events (`NAV_HOST_RESIDUAL_RATE_*` + `NAV_POS_SUSTAINED_DIVERGENCE`) consolidated causally into **1** coherent `navigation_inconsistency` diagnostic spanning `19.73 s`.
3. **Coupled Estimator Separation Preserved:**
   - Both `sitl_gps_loss` and `sitl_gps_wrong` correlated raw GPS degradation (`NAV_GPS_INSUFFICIENT_FIX` / `MS_QUAL_GPS_STREAM_GAP` + `NAV_GPS_SENSOR_UNHEALTHY`) with EKF2 `NAV_GNSS_FUSION_UNAVAILABLE` into `correlated_estimator_and_physical_sensor` (`HIGH`, `STRONG`) while accurately keeping `independent_physical_sensor_count = 1` (never upgrading GPS + EKF2 to `CRITICAL` multi-sensor corroboration).
4. **Negative Latency Note (`-0.036 s`, `-0.005 s`):**
   - For cadence-gap detectors (`MS_QUAL_GPS_STREAM_GAP`), the reported `start_time` is the timestamp of the last valid `GPS_RAW_INT` message immediately preceding the suppressed window (`36 ms` / `5 ms` before the logged command boundary).

---

## 5. Limitations

- Stage A datasets inject offline synthetic perturbations without re-running PX4 EKF2 dynamics; Stage B datasets are disarmed ground SITL runs rather than dynamic in-flight hardware-in-the-loop faults.
- Only one accepted normal flight dataset (`Run01`) is currently available; `Run02` and `Run03` baseline validation remain pending.
- Stationary GPS-stuck runs (`sitl_gps_stuck_handshake`) yield zero divergence and cannot evaluate position-freeze detection without platform motion.
- All anomaly explanations strictly state observable telemetry inconsistencies and **cannot establish real-world RF GPS spoofing proof**.
