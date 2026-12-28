# NAVGUARD — M3.9 Experimental Evaluation & Generalization Protocol

**Evaluation Engine:** [evaluation.py](file:///home/sejal/NAVGUARD/telemetry_analysis/evaluation.py)  
**Test Suite:** [test_evaluation.py](file:///home/sejal/NAVGUARD/tests/test_evaluation.py)  
**Experimental Report:** [M3_9_evaluation_results.md](file:///home/sejal/NAVGUARD/docs/experiments/M3_9_evaluation_results.md)

---

## 1. Purpose & Methodological Principles

M3.9 establishes a deterministic, non-inflating evaluation protocol for comparing **M3.4.1** ([anomaly_detector.py](file:///home/sejal/NAVGUARD/telemetry_analysis/anomaly_detector.py)) and **M3.8** ([multisensor_detector.py](file:///home/sejal/NAVGUARD/telemetry_analysis/multisensor_detector.py)) without re-implementing detection logic or presenting development-set numbers as independent generalization proof.

Core rules enforced by code (`EvaluationConfig`, `build_default_dataset_registry()`):
1. **Calibration / Development / Held-Out Separation:** Run01 (`data/baseline_normal_run01_flight_20261207.csv`) was used to inspect empirical quantiles and calibrate M3.8 thresholds; Stage A (`A..H`) perturbations derive directly from Run01; Stage B (`sitl_*`) disarmed runs were inspected during M3.8 development. All 13 active datasets are strictly tagged `split="calibration"` or `split="development"` and **never** reported as held-out validation.
2. **Held-Out Honesty:** When `Run02`/`Run03` or unseen held-out fault flights do not exist on disk (`evaluate_scenario_registry(include_calibration_dev=False)`), M3.9 evaluates `0` held-out datasets and sets `m3_9_fully_validated = False` with explicit blocking gaps.
3. **No Threshold Tuning on Held-Out Data:** Detector config `detector_version = "M3.8-v1"` is evaluated unmodified. A single genuine edge-case bug discovered by the M3.9 robustness harness (trailing sub-stream staleness freeze in `MS_QUAL_{MAG,BARO}_STALE_GAP`) was reproduced first with a regression test (`test_trailing_stale_substream_freeze_detected`) and fixed cleanly without altering any calibration threshold.

---

## 2. Structured Dataset Registry

`build_default_dataset_registry()` inventories every repository CSV with SHA-256 verification (`compute_sha256()`), schema profile, flight/ground status, eligibility, and explicit exclusion reasons:

- **Calibration (`1` eligible normal flight):** `data/baseline_normal_run01_flight_20261207.csv` (`integrity_v2.1`, 124,576 rows, 466.601 s, M3.5 `ACCEPTED 20/20`).
- **Development Faults (`12` eligible scenarios):**
  - `8` Stage A offline scenarios (`m3_7_A`..`m3_7_H`) with `.manifest.json` interval ground truth.
  - `4` Stage B disarmed SITL captures (`sitl_gps_loss`, `sitl_gps_wrong`, `sitl_imu_accel_garbage`, `sitl_imu_gyro_garbage`) with `.meta.json` `fault_activated_mono_ns` / `fault_cleared_mono_ns` truth.
- **Excluded Stationary / Archival Captures (`5` excluded):**
  - `sitl_gps_stuck_handshake.csv` (disarmed stationary control; true vehicle stays stationary so frozen GPS cannot diverge — checked separately for FP safety only).
  - `baseline_normal_run01_20261207.csv` (rejected preflight stationary capture, `alt_exc=0.133 m < 3.0 m`).
  - `telemetry_m2_1.csv`, `telemetry_v2.csv`, `telemetry.csv` (archival static captures).
- **Held-Out Normal Flights (`Run02`, `Run03`):** **Pending** (not yet collected on disk).

---

## 3. Ground-Truth Schema & Event Matching Algorithm

### Ground-Truth Schema (`GroundTruthEvent`)
Each fault episode carries: `gt_id`, `scenario_id`, `dataset_id`, `fault_category` (`gps_position_fault`, `gps_data_quality`, `gps_sitl_fault`, `imu_accel`, `imu_gyro`, `magnetometer`, `barometer`, `multi_sensor`), `fault_type`, `source_system`, `source_component`, `session_id`, `start_time_ns`, `end_time_ns`, `recovery_time_ns`, `ground_truth_source`, and `limitations`.

### Identical Matching Algorithm (`match_detected_events()`)
Both M3.4.1 `AnomalyEvent`s and M3.8 `CorrelatedDiagnostic`s are converted into uniform `NormalizedDetection` objects via `normalize_detector_records()`:

1. **Candidate Filtering:** A timed `NormalizedDetection` is eligible to match a `GroundTruthEvent` iff:
   - Source and session match (`src_system`, `src_component`, `session_id` where non-null on both).
   - Fault category domain matches (`_are_categories_compatible()` — checks contributing signal family and `event_codes` prefix so unrelated anomalies, e.g., `MS_MAG_NORM_ANOMALY` vs `imu_accel` GT, cannot match).
   - Interval `[rec.start_time_ns, rec.end_time_ns]` overlaps `[gt.start_time_ns - onset_tolerance_ns, gt.end_time_ns + end_tolerance_ns]` (default `2.0 s` each) with raw overlap `>= min_overlap_ns`.
2. **Primary Selection & Duplicate Suppression:** Candidates are sorted descending by `(raw_overlap_ns, -|rec.start_time_ns - gt.start_time_ns|)` and greedily assigned 1-to-1 so **each GT receives at most 1 TP**. Remaining compatible detections overlapping the same GT are placed into `duplicate_record_ids` (suppressed cleanly — neither double-counted as extra TPs nor penalized as FPs).
3. **Companion Aggregate Diagnostics:** Untimed aggregate exclusions (`NAV_GPS_INVALID_FIX_EXCLUDED`, `start_time_ns=None`) are linked into `secondary_record_ids` if a timed detection already satisfies the GT, or satisfy a compatible GT as primary with `latency_s = None` (e.g., M3.4.1 on `StageA_D`).
4. **Residual Accounting:** Unmatched GT episodes become `FN`; unmatched detections become `FP`.

---

## 4. Metric & Uncertainty Definitions

- **Event-Level Precision / Recall / F1:**
  - $\text{Precision} = \frac{\text{TP}}{\text{TP} + \text{FP}}$ (undefined/`None` if $\text{TP}+\text{FP}=0$)
  - $\text{Recall} = \frac{\text{TP}}{\text{TP} + \text{FN}}$ (undefined/`None` if $\text{TP}+\text{FN}=0$)
  - $F_1 = \frac{2 \cdot \text{Precision} \cdot \text{Recall}}{\text{Precision} + \text{Recall}}$
- **Wilson Score 95% Binomial CI (`wilson_confidence_interval()`):**
  $$\frac{\hat{p} + \frac{z^2}{2n} \pm z\sqrt{\frac{\hat{p}(1-\hat{p})}{n} + \frac{z^2}{4n^2}}}{1 + \frac{z^2}{n}}, \quad z = 1.9600$$
  Reported explicitly as an approximate binomial interval noting that Stage A perturbations share a single underlying flight trajectory and are not independent flights.
- **Detection Latency:** $\Delta t = (t_{\text{detect,start}} - t_{\text{gt,start}}) / 10^9\text{ s}$. Negative latency (possible when cadence-gap detectors anchor at the last valid message immediately prior to suppressed dropouts) is preserved verbatim without clamping. `p95` is reported strictly when $N \ge \text{min\_p95\_samples}=20$, else undefined (`None`).
- **False-Positive Rates:** Reported on normal flights (`fp_per_normal_flight`, `fp_per_normal_flight_hour`, `normal_flight_false_alarm_rate`), returning `None` when $N_{\text{normal}} = 0$.

---

## 5. Held-Out Validation Collection Plan (Run02, Run03 & Independent Faults)

When explicitly authorized by the operator in future live PX4 SITL testing:
1. **Run02 & Run03 Normal Baselines:** Execute the M3.5 [`mission_runner.py`](file:///home/sejal/NAVGUARD/mission_runner.py) profile under **independent seeded/profiled trajectories** (varying cruise altitudes e.g. `12 m` / `20 m` AGL, different waypoint headings/speeds, longer hover/turn segments, no fault injection), validate 20/20 acceptance with `evaluate_baseline_run()`, and evaluate M3.8 **strictly once without changing `MultiSensorDetectorConfig` thresholds**.
2. **Held-Out Fault Scenarios:** Generate new Stage A injections from Run02/Run03 (including combined multi-sensor scenarios such as simultaneous GPS + baro/mag faults) plus supervised Stage B armed SITL `gps_loss`, `gps_wrong`, `gps_stuck` (where vehicle motion reveals frozen GPS innovation growth), and safe `accel`/`gyro` `garbage` tests (never IMU `off`/`stuck` while armed).

---

## 6. Reproducibility Instructions

Run full read-only M3.9 evaluation cleanly from repository root (modifies zero files):

```bash
.venv/bin/python - << 'EOF'
from telemetry_analysis.evaluation import evaluate_scenario_registry, build_evaluation_report
report = evaluate_scenario_registry(include_calibration_dev=True, run_robustness=True)
print(report.to_json())
EOF
```
