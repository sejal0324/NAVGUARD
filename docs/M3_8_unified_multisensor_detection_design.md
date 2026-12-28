# NAVGUARD — M3.8 Unified Explainable Multi-Sensor Anomaly Detection Design

**Module:** [multisensor_detector.py](file:///home/sejal/NAVGUARD/telemetry_analysis/multisensor_detector.py)  
**Test Suite:** [test_multisensor_detector.py](file:///home/sejal/NAVGUARD/tests/test_multisensor_detector.py)  
**Empirical Evaluation:** [M3_8_multisensor_detection_results.md](file:///home/sejal/NAVGUARD/docs/experiments/M3_8_multisensor_detection_results.md)

---

## 1. Objective & Research Scope

NAVGUARD M3.8 provides a deterministic, rule-based, explainable unified multi-sensor anomaly detection and correlation engine answering the project's central research question:

> *Can explainable multi-sensor consistency analysis identify navigation and sensor anomalies that are not apparent from GPS-versus-fused-position comparison alone?*

In accordance with fixed NAVGUARD scope:
- Purely **rule-based and evidence-driven** (no machine learning, deep learning, or percentage confidence scores).
- **Read-only** consumer of validated telemetry; preserves `integrity_v2.1` (86-column) and `legacy_v1` schema compatibility.
- Strictly distinguishes **coupled EKF2 estimator state** (`GLOBAL_POSITION_INT`, `LOCAL_POSITION_NED`, `ATTITUDE`, `ESTIMATOR_STATUS`) from **independent physical sensor modalities** (`gps`, `imu_accel`, `imu_gyro`, `magnetometer`, `barometer`).
- Does **not** claim real-world RF GPS spoofing proof from SITL telemetry or consistency residuals.

---

## 2. Architecture & Reuse Pipeline

M3.8 orchestrates and reuses upstream NAVGUARD modules rather than duplicating timestamp alignment, geodesic projection, or feature extraction:

```mermaid
flowchart TD
    DS["TelemetryDataset (M3.1 Loader)"] --> QA["analyze_telemetry_quality (M3.2)"]
    DS --> NF["extract_gps_consistency_features (M3.3.3)"]
    DS --> MS["extract_multisensor_features (M3.6)"]
    NF --> NA["detect_navigation_anomalies (M3.4.1)"]

    QA --> DET["detect_multisensor_anomalies (M3.8)"]
    NF --> DET
    NA --> DET
    MS --> DET

    DET --> GRP["Groups A..F Rule Evaluators"]
    GRP --> COR["correlate_anomaly_events (Causal Sweep-Line)"]
    COR --> RES["MultiSensorDetectionResult"]
    RES --> REP["build_diagnostic_report (Explainable JSON/Dict)"]
```

### Public API

- `MultiSensorDetectionError(ValueError)`: validation/input error type.
- `MultiSensorDetectorConfig`: frozen threshold & correlation configuration dataclass.
- `UnifiedAnomalyEvent`: single-rule event (`event_id`, `event_code`, `category`, `severity`, `start_time`, `end_time`, `duration`, `sample_count`, `source_system`, `source_component`, `session_id`, `evidence`, `contributing_signals`, `explanation`, `limitations`, `related_event_ids`).
- `CorrelatedDiagnostic`: causal episode diagnostic synthesis (`diagnostic_id`, `correlation_type`, `severity`, `evidence_strength`, `independent_physical_sensor_count`, `includes_estimator_evidence`, `what_was_observed`, `why_classified`, `alternative_explanations`, `missing_telemetry`, `cannot_conclude`, `limitations`).
- `MultiSensorDetectionResult`: container holding `events`, `events_frame`, `correlated_diagnostics`, `summary`, `provenance`, `limitations`, with `.to_dict()` and `.to_json()`.
- Entry points: `detect_multisensor_anomalies()`, `analyze_multisensor_navigation()`, `correlate_anomaly_events()`, `build_diagnostic_report()`.

---

## 3. Evidence Groups & Empirically Grounded Rules

Thresholds are calibrated against the accepted nominal Run01 flight (`data/baseline_normal_run01_flight_20261207.csv`, 124,576 rows, 466.60 s) so normal dynamic maneuvers, ground spool-up, and sub-rate magnetometer/barometer cadence do not trigger false alarms:

| Group | Upstream Source | Rule Codes | Default Thresholds | Physical vs Coupled Tag |
| --- | --- | --- | --- | --- |
| **A. GPS & Navigation** | M3.4.1 `events` + M3.6 `nav_features_frame` | `NAV_*` (reused verbatim), `MS_GPS_GPOS_SPEED_MISMATCH`, `MS_GPS_COURSE_TRACK_MISMATCH` | Speed diff `>= 0.75 m/s` (`n >= 3`), course diff `>= 20.0 deg` (`n >= 3`, speed-qualified `VALID`) | `gps` + `estimator` |
| **B. IMU Accel & Gyro** | M3.6 `imu_features_frame` (`VALID` only) | `MS_IMU_ACCEL_SPIKE`, `MS_IMU_ACCEL_SUSTAINED_RESIDUAL`, `MS_IMU_ACCEL_DISARMED_INCONSISTENCY`, `MS_IMU_GYRO_ATT_RATE_INCONSISTENCY` | Spike `\|ned_sf_res\| >= 4.0 m/s^2` or `accel_norm` outside `[4.5, 16.5] m/s^2`; sustained `>= 1.2 m/s^2` for `>= 100` samples; disarmed `>= 0.25 m/s^2` (`n >= 10`); gyro-vs-att `>= 0.05 rad/s` (`HIGH >= 0.15` or `n >= 50`) | `imu_accel`, `imu_gyro` (+ `estimator` reference for `ATTITUDE` rate) |
| **C. Magnetometer** | M3.6 `imu_features_frame` (`mag_norm_status == VALID` only) | `MS_MAG_NORM_ANOMALY`, `MS_MAG_HEADING_YAW_DIVERGENCE` | `mag_norm` outside `[0.20, 0.75] G` (`n >= 5`); heading diff `>= 35.0 deg` only when `VALID` | `magnetometer` |
| **D. Barometer** | M3.6 `imu_features_frame` (`VALID` only) | `MS_BARO_ALT_STEP_DIVERGENCE`, `MS_BARO_SESSION_ALT_DRIFT` | Step diff `>= 3.0 m` (`n >= 5`); session drift `>= 5.0 m` (`n >= 10`); datum caveats preserved | `barometer` + `estimator` |
| **E. EKF2 Estimator** | M3.6 `nav_features_frame` (`est_fresh == True`) | `MS_EST_INNOVATION_HIGH`, `MS_EST_FLAG_ACTIVE` | `est_max_innovation_ratio >= 0.50` (`HIGH >= 1.00`, `n >= 3`); `est_flag_gps_glitch`, `est_flag_accel_error`, or `est_flag_const_pos_mode` **only when armed and moving** (`gpos_horiz_speed_mps >= 0.5`) | `estimator` (coupled) |
| **F. System Health & Quality** | `SYS_STATUS` + M3.2 `quality_report` + freshness | `MS_SYS_*_UNHEALTHY`, `MS_SYS_COMM_DEGRADED`, `MS_QUAL_*_UNAVAILABLE`, `MS_QUAL_*_STALE_GAP`, `MS_QUAL_GPS_STREAM_GAP`, `MS_QUAL_MISSING_REQUIRED_STREAMS`, `MS_QUAL_TIMESTAMP_DISCONTINUITY` | Comm drop `>= 5.0%`; non-GPS sensor bits `1,2,4,8` (`n >= 3`); stream gaps `> 2.0 s` | `telemetry_quality` / sensor health |

> [!NOTE]
> Intermediate 50 Hz `HIGHRES_IMU` rows that do not carry a fresh magnetometer or barometer update are marked `STALE` in M3.6 and are strictly skipped by physical rule checks so normal sub-rate sensor cadence produces zero false alarms. Similarly, `est_flag_const_pos_mode` while disarmed or stationary on the launch pad is ignored as nominal PX4 ground behavior.

---

## 4. Causal Correlation, Severity & Evidence Strength

### Source, Session, and Causal Time Isolation

`correlate_anomaly_events()` partitions events strictly by `(source_system, source_component, session_id)` and whether valid timestamps exist (`start_time is not None`). Within each timestamped partition, events are sorted canonically by `(start_time, end_time, event_id)` and clustered via causal sweep-line grouping whenever `next.start_time <= cluster_end + correlation_window_ns` (default `2.0 s`), never merging across sessions, components, vehicles, or time regressions.

### Severity Levels

- **`INFO`:** Missing stream advisories, unverified metadata without fault evidence.
- **`LOW`:** Minor single-sample spikes, stale context warnings, stream cadence gaps.
- **`MEDIUM`:** Transient single-sensor deviations, GPS fix/quality degradation, moderate estimator innovation (`0.5–1.0`).
- **`HIGH`:** Sustained single-sensor fault (`>= 100` accel bias, disarmed accel corruption, gyro rate mismatch), sustained GPS position/speed divergence, `NAV_GNSS_FUSION_UNAVAILABLE`, `NAV_GPS_SENSOR_UNHEALTHY`, or coupled estimator + physical sensor correlation. **Individual single-sensor events are capped at `HIGH` and never auto-escalated to `CRITICAL`.**
- **`CRITICAL`:** Assigned **exclusively** by correlation when `independent_physical_sensor_count >= 2` within the same causal window and at least one constituent event has severity `HIGH`.

### Correlation Classes & Evidence Strength

| Correlation Type | Condition | Physical Count Rule | Typical Evidence Strength |
| --- | --- | --- | --- |
| `multi_sensor_corroborated_anomaly` | `>= 2` distinct `PHYSICAL_SENSOR_FAMILIES` (`gps`, `imu_accel`, `imu_gyro`, `magnetometer`, `barometer`) | Counts unique physical modalities only (`estimator` excluded) | `STRONG` |
| `correlated_estimator_and_physical_sensor` | `1` physical modality + explicit EKF2 rejection/innovation/flag or `SYS_STATUS` health alert | Strictly `1` physical modality | `STRONG` (when `HIGH`), else `MODERATE` |
| `navigation_inconsistency` | GPS vs coupled GPOS/LPN divergence or isolated EKF2 innovation/flag excursion without independent physical corroboration | `1` (`gps`) or `0` (estimator-only) | `MODERATE` (when sustained `HIGH`), else `LIMITED` |
| `single_sensor_anomaly` | Only `1` physical modality anomalous | `1` | `MODERATE` / `LIMITED` |
| `telemetry_quality_issue` | Timing discontinuity, dropped packets, excluded invalid records, stream gap without physical confirmation | `0` | `LIMITED` |
| `insufficient_evidence` | Required streams or sub-streams absent | `0` | `LIMITED` |

---

## 5. Limitations

1. Rule-based thresholds rely on recorded telemetry and calibrated nominal flight bounds; subtle in-flight faults below dynamic maneuver envelopes or faults suppressed prior to logging cannot be guaranteed detectable.
2. Stationary tests (e.g., GPS stuck position while disarmed on ground) yield near-zero navigation residuals and are outside motion-dependent divergence observability.
3. Coupled PX4 EKF2 outputs (`ATTITUDE`, `GLOBAL_POSITION_INT`, `LOCAL_POSITION_NED`, `ESTIMATOR_STATUS`) cannot prove whether raw sensor anomalies originate from external interference vs sensor hardware faults vs estimator sensitivity.
