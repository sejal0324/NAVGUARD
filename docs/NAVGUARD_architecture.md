# NAVGUARD System Architecture

**Status:** Post-M3.9.2 Offline Validation Complete (`m3_9_offline_heldout_validated = True`, `m3_9_fully_validated = False`)  
**Repository Scope:** Python PX4 SITL telemetry collection, supervised baseline flight automation, offline multi-rate diagnostic pipelines, controlled fault injection, and held-out evaluation.

---

## 1. Project Overview

**NAVGUARD** is an explainable, rule-based multi-sensor navigation integrity and flight diagnostics platform for Unmanned Aerial Vehicles (UAVs). It analyzes multi-stream MAVLink telemetry from PX4 Software-In-The-Loop (SITL) simulations to detect navigation inconsistencies, single-sensor anomalies, system health degradations, and cross-sensor corroboration episodes without machine-learning black boxes.

Design principles observed in the current codebase:
- **Explainable & deterministic rules:** Every anomaly event and correlated diagnostic records explicit rule IDs, measured evidence values, active thresholds, causal timestamps, contributing signals, and explicit limitations.
- **Physical vs. coupled estimator separation:** Outputs explicitly distinguish independent physical sensor modalities (`gps`, `imu_accel`, `imu_gyro`, `magnetometer`, `barometer`) from coupled PX4 EKF2 estimator states (`GLOBAL_POSITION_INT`, `LOCAL_POSITION_NED`, `ATTITUDE`, `ESTIMATOR_STATUS`).
- **Read-only analysis & dataset immutability:** Ingestion and analysis modules operate strictly read-only on collected CSV telemetry and enforce SHA-256 protection on calibration and benchmark datasets.
- **Safety-gated SITL execution:** Autonomous normal-flight collection and disarmed SITL fault injection run through dedicated MAVLink 2.0 orchestrators that enforce preflight gates and never alter PX4 firmware source code or persistent parameters.

---

## 2. Current System Architecture

The diagram below depicts the implemented data, simulation, diagnostic, and evaluation flows across the repository.

```mermaid
flowchart TD
    subgraph SIM["Simulation & Telemetry Capture"]
        PX4["PX4 SITL"] <--> GZ["Gazebo Harmonic Simulation"]
        PX4 <--> MAV["MAVLink 2.0 Telemetry"]
        MR["Supervised Mission Runner (mission_runner.py)"] <--> MAV
        BFI["Disarmed SITL Fault Orchestrator (sitl_fault_experiments.py)"] <--> MAV
        MAV --> COL["Python Telemetry Collector (telemetry_collector.py)"]
        COL --> CSV["CSV Datasets (integrity_v2.1)"]
    end

    subgraph INJ_PIPE["Offline Fault Generation"]
        CSV --> OFI["Controlled Offline Fault Injection (fault_injection.py)"]
        OFI --> INJ["Injected Fault Datasets & Manifests"]
    end

    subgraph DIAG["Read-Only Diagnostic Pipeline"]
        CSV --> SCH["Schema Validation (schema.py, loader.py)"]
        INJ --> SCH
        SCH --> QA["Data Quality Analysis (quality_analyzer.py)"]
        QA --> ALN["Time Alignment (alignment.py)"]

        ALN --> GFE["GPS Feature Extraction (navigation_features.py)"]
        GFE --> M341["M3.4.1 Navigation Anomaly Detector (anomaly_detector.py)"]

        ALN --> MFE["Multi-Sensor Feature Extraction (multisensor_features.py)"]
        MFE --> M38["M3.8 Multi-Sensor Detector (multisensor_detector.py)"]
        M341 --> M38

        M341 --> REP["Explainable Diagnostic Reports"]
        M38 --> REP
    end

    subgraph VAL["Validation & Acceptance"]
        SCH --> BA["Baseline Acceptance Analyzer (baseline_analyzer.py)"]
        REP --> EVAL["Evaluation Framework (evaluation.py)"]
        CSV --> EVAL
        INJ --> EVAL
        EVAL --> MET["Metrics, Latency & Robustness Reports"]
    end
```

---

## 3. Major Components

| Component | Primary Module(s) | Core Responsibilities & Key Interfaces |
| --- | --- | --- |
| **Telemetry Collector** | [telemetry_collector.py](file:///home/sejal/NAVGUARD/telemetry_collector.py) | Passively subscribes to 8 MAVLink streams (`HEARTBEAT`, `SYS_STATUS`, `GPS_RAW_INT`, `GLOBAL_POSITION_INT`, `ATTITUDE`, `LOCAL_POSITION_NED`, `HIGHRES_IMU`, `ESTIMATOR_STATUS`) on `udpin:0.0.0.0:14540` and appends `integrity_v2.1` (86-column) CSV rows with monotonic (`received_mono_ns`) and UTC (`received_at_utc`) host timestamps, `time_usec_domain`, `src_system`, `src_component`, and `gps_position_valid` (`FLUSH_EVERY_N = 50`). |
| **Schema Validation & Loader** | [schema.py](file:///home/sejal/NAVGUARD/telemetry_analysis/schema.py), [loader.py](file:///home/sejal/NAVGUARD/telemetry_analysis/loader.py), [applicability.py](file:///home/sejal/NAVGUARD/telemetry_analysis/applicability.py) | Enforces exact column-order and duplicate-free header checks across three supported profiles (`LEGACY_V1_SCHEMA` 38 cols, `INTEGRITY_V2_SCHEMA` 85 cols, `INTEGRITY_V2_1_SCHEMA` 86 cols) via `validate_csv_header()`, loads read-only `TelemetryDataset` objects (`load_telemetry_csv()`), and defines per-message expected/optional/conditional field applicability (`get_schema_applicability()`). |
| **Data Quality Analyzer** | [quality_analyzer.py](file:///home/sejal/NAVGUARD/telemetry_analysis/quality_analyzer.py) | Executes deterministic, message-aware audits via `analyze_telemetry_quality()`: message counts, stream completeness without false missingness on multi-rate rows, UTC/monotonic/onboard timestamp monotonicity and gap statistics, GPS fix/satellite quality, sensor availability, duplicate timestamps, and coercion validity. |
| **Time Alignment** | [alignment.py](file:///home/sejal/NAVGUARD/telemetry_analysis/alignment.py) | Implements M3.3.1/M3.3.2 clock-domain invariants via `align_reference_stream()`. Rejects mixing uncalibrated host and onboard clocks (`validate_clock_compatibility()`), defaults to `received_mono_ns` (with explicit degraded fallback option to `received_at_utc`), isolates `(src_system, src_component)` streams, splits sessions on clock inversions or gaps (`> 5.0 s`), and matches target streams causally using backward nearest-past lookup within bounded tolerances (`250 ms` dynamic nav, `2.0 s` 1 Hz state streams). |
| **GPS Feature Extraction** | [navigation_features.py](file:///home/sejal/NAVGUARD/telemetry_analysis/navigation_features.py) | Extracts horizontal geodesic consistency features between `GPS_RAW_INT` and matched `GLOBAL_POSITION_INT` via `extract_gps_consistency_features()` (`horizontal_residual_m` via spherical haversine projection, `host_residual_rate_mps`, GPS fix/satellite/HDOP/`h_acc` qualification, and `SYS_STATUS`/`ESTIMATOR_STATUS` context flags). Altitude residuals are intentionally uncomputed when vertical datum compatibility is unverified. |
| **M3.4.1 Navigation Detector** | [anomaly_detector.py](file:///home/sejal/NAVGUARD/telemetry_analysis/anomaly_detector.py) | Consumes M3.3.3 features via `detect_navigation_anomalies()` / `analyze_navigation_anomalies()` to emit rule-based events for sustained horizontal position divergence (`>= 15.0 m`), high host residual rates, `NAV_GPS_SENSOR_UNHEALTHY`, `NAV_GNSS_FUSION_UNAVAILABLE`, invalid GPS fix exclusions, and stale/unknown context advisories. |
| **Multi-Sensor Feature Extraction** | [multisensor_features.py](file:///home/sejal/NAVGUARD/telemetry_analysis/multisensor_features.py) | Computes cross-domain physical and estimator features via `extract_multisensor_features()`: `HIGHRES_IMU` accel/gyro norms, attitude-rotated vertical specific-force residuals (`body_to_ned_down_component()`), gyro-vs-`ATTITUDE` angular rate discrepancies, cadence-aware `VALID`/`STALE` magnetometer norm and tilt-compensated heading (`tilt_compensated_mag_heading_rad()`), barometric step/session drift, GPS-vs-GPOS velocity/course residuals, and decoded EKF2 `ESTIMATOR_STATUS` innovation ratios and bitmasks. |
| **M3.8 Multi-Sensor Detector & Reports** | [multisensor_detector.py](file:///home/sejal/NAVGUARD/telemetry_analysis/multisensor_detector.py) | Unifies evidence across Groups A–F (`GPS & Navigation`, `IMU Accel & Gyro`, `Magnetometer`, `Barometer`, `EKF2 Estimator`, `System Health & Quality`) via `detect_multisensor_anomalies()` and `analyze_multisensor_navigation()`. Groups timestamped events per `(source_system, source_component, session_id)` via causal sweep-line correlation (`correlate_anomaly_events()`), distinguishes independent physical modalities from estimator coupling (`CRITICAL` requires `>= 2` independent physical modalities + `HIGH` constituent), and exports explainable JSON/dict `CorrelatedDiagnostic` reports (`build_diagnostic_report()`). |
| **Baseline & Mission Execution** | [mission_runner.py](file:///home/sejal/NAVGUARD/mission_runner.py), [baseline_analyzer.py](file:///home/sejal/NAVGUARD/telemetry_analysis/baseline_analyzer.py) | `mission_runner.py` is a standalone MAVLink 2.0 GCS (`src_sys=255`, `src_comp=190`, `udpout:127.0.0.1:18570`) with `dry-run`, `preflight-only`, and `execute` modes, 7 preflight gates, continuous `1 Hz` GCS heartbeats, operator `ARM` confirmation with pre-arm queue draining/revalidation, square-box `MISSION_ITEM_INT` uploads, in-flight safety monitoring (altitude cap, stale-telemetry abort, mode/failsafe watch, timeout), and `RTL`/`LAND` recovery until disarm. `baseline_analyzer.py` scores normal-flight captures against 20 baseline acceptance checks (`evaluate_baseline_acceptance()`). |
| **Fault Injection (Offline & Disarmed SITL)** | [fault_injection.py](file:///home/sejal/NAVGUARD/telemetry_analysis/fault_injection.py), [sitl_fault_experiments.py](file:///home/sejal/NAVGUARD/telemetry_analysis/sitl_fault_experiments.py) | `fault_injection.py` generates deterministic open-loop perturbations across 11 fault types (5 GPS, 3 IMU, 2 barometer, 1 magnetometer) on copies of baseline flight CSVs with JSON ground-truth manifests and SHA-256 verification. `sitl_fault_experiments.py` automates disarmed-only PX4 SITL fault injection (`MAV_CMD_INJECT_FAILURE`, `cmd=420`), verifying `COMMAND_ACK`, `STATUSTEXT`, and sensor recovery while blocking single-IMU `off`/`stuck` unless disarmed. |
| **Evaluation Framework** | [evaluation.py](file:///home/sejal/NAVGUARD/telemetry_analysis/evaluation.py) | Evaluates `M3.8-v1` and `M3.4.1-v1` across strictly separated categories (`calibration_normal`, `heldout_normal`, `development_fault_benchmark`, `heldout_known_replication`, `heldout_unseen_fault`, `disarmed_sitl_fault`, `rejected_diagnostic`) via `build_evaluation_report()`, computing event-level TP/FP/FN, Precision/Recall/F1, Wilson 95% CIs, FP/flight, FP/hour, detection latency, robustness suites, and `PROTECTED_DATASET_SHA256` integrity enforcement (`16` protected hashes). |

---

## 4. Current Implementation Status

All Python modules listed in Section 3 are implemented and verified by automated unit/integration tests (`229` pytest tests passing at the M3.9.2 baseline check).

### Milestone Summary (`M1` – `M3.9.2`)

- **M1–M2 (PX4 SITL Telemetry Integration & Integrity Schema):** Established `pymavlink` MAVLink 2.0 collection against PX4 SITL + Gazebo Harmonic (`gz_x500`) and upgraded CSV logging from `legacy_v1` (38 columns) and `integrity_v2` (85 columns) to `integrity_v2.1` (86 columns, 8 streams).
- **M3.1–M3.2 (Read-Only Ingestion & Data Quality):** Implemented strict schema detection, message-aware field applicability, and deterministic dataset auditing.
- **M3.3–M3.4.1 (Clock-Domain Alignment & GPS Consistency Detector):** Implemented host-monotonic causal alignment, `GPS_RAW_INT` vs. `GLOBAL_POSITION_INT` haversine residuals, and rule-based navigation anomaly reporting.
- **M3.5 & M3.9.1 (Normal Flight Baseline Collection & Acceptance):** Collected and verified three independent supervised normal-flight baselines passing all `20/20` acceptance checks in `baseline_analyzer.py`:
  - `Run01` (`baseline_normal_run01_flight_20261207.csv`, calibration baseline): `466.601 s`, `124,576` rows, `ACCEPTED (20/20)`, `0` false positives.
  - `Run02` (`baseline_normal_run02_flight_20261207_final_retry.csv`, held-out normal): `349.731 s`, `93,356` rows, `ACCEPTED (20/20)`, `0` false positives. (An earlier ground-aborted capture `baseline_normal_run02_flight_20261207.csv` is quarantined as `rejected_diagnostic` and excluded from held-out normal flight metrics.)
  - `Run03` (`baseline_normal_run03_flight_20261207.csv`, held-out normal): `365.317 s`, `97,506` rows, `ACCEPTED (20/20)`, `0` false positives.
- **M3.6 (Multi-Sensor Feature Pipeline):** Added IMU, attitude-coupled specific-force/gyro consistency, cadence-aware magnetometer/barometer, GPS speed/course, and EKF2 estimator innovation/flag features.
- **M3.7 Stage A & Stage B (Controlled Fault Injection):**
  - Stage A (`data/experiments/m3_7/`): `8` offline fault scenarios generated on `Run01` copies, plus `4` additional Stage B calibration scenarios in `development_fault_benchmark` (`12` total).
  - Stage B (`data/experiments/m3_7b/`): `5` disarmed PX4 SITL `MAV_CMD_INJECT_FAILURE` experiments (`sitl_gps_loss`, `sitl_gps_wrong`, `sitl_imu_accel_garbage`, `sitl_imu_gyro_garbage`, `sitl_gps_stuck_handshake`), confirming recovery on all runs and revealing that PX4 EKF2 drops GNSS aiding when `gps_fix_type` drops `3 -> 2` (`gps wrong`) and clears stationary `const_pos_mode` under gyro noise (`vehicle_at_rest`).
- **M3.8 (Unified Explainable Multi-Sensor Detector):** Calibrated deterministic Groups A–F rules and causal sweep-line correlation against `Run01`.
- **M3.9 & M3.9.2 (Independent Held-Out Evaluation):** Evaluated frozen `M3.8-v1` and `M3.4.1-v1` across calibration normal, held-out normal (`0.198625 h` / `715.05 s`), `12` development fault scenarios, and `14` held-out offline fault scenarios derived from `Run02` and `Run03` (`data/experiments/m3_9_2/`):
  - `heldout_normal` (`Run02` + `Run03`): `0` false positives (`0.0 / flight`, `0.0 / h`) for both detectors (`calibration_normal` `Run01`: `0` FPs).
  - `development_fault_benchmark` (`12` scenarios): `M3.8` `12 TP / 0 FP / 0 FN` (`F1 = 1.0000`, CI `[0.7575, 1.0]`); `M3.4.1` `7 TP / 0 FP / 5 FN` (`Recall = 0.5833`, `F1 = 0.7368`).
  - `heldout_known_replication` (`8` Group B scenarios): `M3.8` `8 TP / 0 FP / 0 FN` (`F1 = 1.0000`, Recall CI `[0.6756, 1.0]`, mean latency `2.0622 s`); `M3.4.1` `5 TP / 0 FP / 3 FN` (`Recall = 0.6250`, `F1 = 0.7692`).
  - `heldout_unseen_fault` (`6` Group A scenarios): `M3.8` `6 TP / 0 FP / 0 FN` (`F1 = 1.0000`, Recall CI `[0.6097, 1.0]`, mean latency `0.6586 s`, `2/2 CRITICAL`/`STRONG` on multi-sensor episodes); `M3.4.1` `2 TP / 0 FP / 4 FN` (`Recall = 0.3333`, `F1 = 0.5000`).
  - Current validation gates in [evaluation.py](file:///home/sejal/NAVGUARD/telemetry_analysis/evaluation.py): `m3_9_offline_heldout_validated = True`, `m3_9_fully_validated = False` (because `held_out_closed_loop_fault_flights_available = 0`; Tier 3 armed closed-loop SITL fault flights have not yet been executed).

---

## 5. Planned Platform Extensions (Not Yet Implemented)

> [!NOTE]
> The items listed in this section are **planned architectural extensions**. None of the backend web API, database/storage layer, frontend UI components, or live streaming dashboard exist in the repository today.

1. **Python Backend API (`FastAPI` planned):**
   - Service wrapper around existing `telemetry_analysis` entry points (`load_telemetry_csv`, `analyze_telemetry_quality`, `analyze_multisensor_navigation`, `evaluate_baseline_acceptance`, `build_evaluation_report`) returning structured JSON diagnostics without duplicating detection logic.
2. **Web Dashboard (`React + Vite + Tailwind CSS` planned):**
   - Browser-based operator and researcher console consuming the Python backend API.
3. **CSV Upload & Post-Flight Replay:**
   - Upload/select recorded telemetry CSVs, step through aligned timelines, inspect synchronized `GPS_RAW_INT` vs. `GLOBAL_POSITION_INT` residuals, IMU/baro/mag features, EKF2 flags, and drill into `CorrelatedDiagnostic` episode explanations.
4. **Live MAVLink Monitoring Interface:**
   - Real-time stream status, preflight gate checklist visualization, heartbeat/link-freshness indicators, and live non-intervening integrity alerts fed from the MAVLink collector/runner telemetry stream.
5. **Experiment Comparison & Evaluation Visualizations:**
   - Side-by-side comparison views across normal baselines, injected scenarios, `M3.4.1` vs. `M3.8` confusion/F1/Wilson CI summaries, detection latency distributions, and robustness suite sweeps.

---

## 6. Limitations

1. **No raw GNSS RF or IQ-level spoofing detection:** NAVGUARD analyzes MAVLink navigation, inertial, barometric, magnetic, system health, and EKF2 estimator telemetry only (`STATUSTEXT` and `GNSS_INTEGRITY` are not currently logged in collector CSVs).
2. **GPS/fused-position divergence alone does not prove spoofing:** Position residuals between `GPS_RAW_INT` and `GLOBAL_POSITION_INT` can result from estimator lag, filter rejection, fix degradation, multipath, or faulty GNSS receivers; NAVGUARD explicitly flags such divergence as navigation inconsistency rather than RF spoofing proof.
3. **No autonomous flight intervention in the diagnostic pipeline:** `telemetry_analysis` is strictly read-only and post-capture. Only `mission_runner.py` sends MAVLink flight commands during supervised baseline collection (`MISSION_START`, `ARM`, conservative `RTL`/`LAND` aborts), and neither detector triggers autonomous mid-flight failover.
4. **Offline fault injection lacks closed-loop EKF2 feedback:** Stage A and M3.9.2 offline perturbations (`fault_injection.py`) inject synthetic errors onto recorded flight CSVs without feeding perturbed measurements back through PX4 EKF2, Gazebo dynamics, or flight-controller failsafes. Disarmed Stage B (`sitl_fault_experiments.py`) exercises real PX4 EKF2/health coupling, but while stationary on the ground. Armed closed-loop SITL fault flights (`Tier 3`) remain pending.
5. **Current scope is Python offline diagnostics on SITL telemetry:** NAVGUARD runs as host-side Python modules using `numpy`, `pandas`, and `pymavlink`, not embedded PX4 flight-controller firmware or real-time onboard companion software, and host-clock alignment (`received_mono_ns`) reflects UDP receive jitter without `TIMESYNC` host-to-autopilot calibration.
