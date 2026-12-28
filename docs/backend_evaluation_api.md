# NAVGUARD Backend — Phase 3B M3.9 Evaluation API

**Router:** [backend/routers/evaluation.py](file:///home/sejal/NAVGUARD/backend/routers/evaluation.py)  
**Service:** [backend/services/evaluation_service.py](file:///home/sejal/NAVGUARD/backend/services/evaluation_service.py)  
**Schemas:** [backend/schemas/evaluation.py](file:///home/sejal/NAVGUARD/backend/schemas/evaluation.py)  
**Tests:** [tests/backend/test_evaluation_endpoints.py](file:///home/sejal/NAVGUARD/tests/backend/test_evaluation_endpoints.py)  
**Underlying Engine:** [telemetry_analysis/evaluation.py](file:///home/sejal/NAVGUARD/telemetry_analysis/evaluation.py) (`M3.9` / `M3.9.2`, unmodified)

---

## 1. Endpoints

### `GET /api/v1/evaluation/datasets`
Returns the registered M3.9 / M3.9.2 dataset inventory from `build_default_dataset_registry()`, preserving inclusion/exclusion status, roles, ground-truth availability, SHA-256 verification flags, and source-of-truth validation flags **without exposing internal filesystem paths** (`dataset_path` and `metadata_path` are omitted and replaced by safe basenames).

Query parameters:
- `eligible_only: bool = false` — when `true`, filters out excluded datasets while retaining aggregate counts.

Example response snippet:
```json
{
  "total_count": 32,
  "eligible_count": 26,
  "excluded_count": 6,
  "supported_detectors": ["both"],
  "independent_validation_status": {
    "m3_9_fully_validated": false,
    "m3_9_offline_heldout_validated": true,
    "held_out_normal_flights_available": 2,
    "held_out_closed_loop_fault_flights_available": 0
  }
}
```

### `POST /api/v1/evaluation/run` (`202 Accepted`)
Validates detector selection, dataset IDs, eligibility, split rules, and `EvaluationConfig` / detector configuration overrides upfront, then submits an `"evaluation"` job through the Phase 3A `JobManager` (`backend/jobs.py`).

Request example (selected eligible subset):
```json
{
  "dataset_ids": ["stage_b_gps_loss", "stage_b_imu_accel_garbage"],
  "detector": "both",
  "include_calibration_dev": true,
  "run_robustness": false,
  "eval_config": {
    "onset_tolerance_ns": 2000000000,
    "end_tolerance_ns": 2000000000,
    "confidence_level": 0.95,
    "min_p95_samples": 20
  }
}
```

Response (`202 Accepted` — reuse Phase 3A job endpoints for polling, results, and queued cancellation):
```json
{
  "job_id": "a7d1e8c4-...",
  "dataset_id": null,
  "analysis_type": "evaluation",
  "status": "queued",
  "created_at_utc": "2026-12-08T12:00:00.000000+00:00",
  "persistent": false,
  "status_url": "/api/v1/jobs/a7d1e8c4-...",
  "result_url": "/api/v1/jobs/a7d1e8c4-.../result"
}
```

---

## 2. Dataset Eligibility & Role Rules

Eligibility is governed strictly by `telemetry_analysis.evaluation.build_default_dataset_registry()`:
- **Eligible calibration normal:** `run01_normal_flight` (`calibration_normal`).
- **Eligible held-out normal:** `run02_heldout_flight`, `run03_heldout_flight` (`heldout_normal`).
- **Eligible development faults:** `stage_a_A`..`stage_a_H` and `stage_b_gps_loss`, `stage_b_gps_wrong`, `stage_b_imu_accel_garbage`, `stage_b_imu_gyro_garbage` (`development_fault`).
- **Eligible held-out offline faults (M3.9.2):** Group A unseen faults (`heldout_unseen_fault`) and Group B known replications (`heldout_known_replication`) derived from verified `Run02`/`Run03` captures.
- **Excluded datasets:** Stationary disarmed control (`stage_b_gps_stuck_handshake` — `excluded_control`), rejected/aborted captures (`rejected_baseline_normal_run02_flight_20261207`), and preflight/legacy static archives (`archival_run01_preflight`, `archival_telemetry_*` — `archival_rejected`). Requesting any excluded dataset in `POST /api/v1/evaluation/run` fails with `422 EXCLUDED_EVALUATION_DATASET`.

---

## 3. Supported Detector Selection

- Supported: `"both"` (evaluates both `M3.4.1-v1` and `M3.8-v1` over identical datasets and ground truth using `evaluate_scenario_registry()`).
- Unsupported single-detector options (`"m3_4_1"` or `"m3_8"` alone): explicitly rejected with **`422 UNSUPPORTED_DETECTOR_SELECTION`** rather than silently falling back to `"both"`, because `telemetry_analysis.evaluation.evaluate_scenario_registry()` executes the paired comparative protocol without a standalone single-detector flag.
- Unknown detector names: rejected with **`422 INVALID_DETECTOR_NAME`**.

---

## 4. Metrics, Undefined Values & Research Limitations

Evaluated reports retrieved from `GET /api/v1/jobs/{job_id}/result` mirror `build_evaluation_report()`:
- **Undefined metrics stay `null`:** When denominators are zero or sample thresholds are unmet (`TP+FP=0`, `TP+FN=0`, `normal_flights_evaluated=0`, or `N_latencies < min_p95_samples`), `precision`, `recall`, `f1`, `precision_ci_95`, `recall_ci_95`, `scenario_detection_rate`, `p95`, `fp_per_normal_flight`, `fp_per_normal_flight_hour`, and `explainability_completeness_pct` remain `null` (never coerced to `0`).
- **Signed latencies:** Genuine negative detection latencies (e.g., `MS_QUAL_GPS_STREAM_GAP` anchored to last pre-dropout packet) are preserved without clamping.
- **Validation status flags:** `independent_validation_status` comes directly from actual registry state (`m3_9_offline_heldout_validated=True` when `Run02`, `Run03`, unseen, and replications exist; `m3_9_fully_validated=False` until closed-loop armed PX4 SITL fault flights exist).
- **Limitations explicitly preserved:** Offline fault injection does not reproduce closed-loop EKF2 feedback or PX4 failsafe behavior; development benchmark results are not independent real-world spoofing proof; zero observed normal false positives over finite SITL flights do not prove zero false-positive rate in field conditions; and the API does not imply production readiness.

---

## 5. Error Handling & Performance Limitations

- `400 INVALID_DATASET_ID` — traversal or malformed ID.
- `404 UNKNOWN_EVALUATION_DATASET` — dataset ID absent from registry.
- `422 EXCLUDED_EVALUATION_DATASET` / `DATASET_NOT_IN_EVALUATION_SPLIT` / `EMPTY_DATASET_SELECTION` / `UNSUPPORTED_DETECTOR_SELECTION` / `INVALID_DETECTOR_NAME` / `EVALUATION_ERROR` — domain and configuration rejections before queueing.
- `409 PROTECTED_DATASET_INTEGRITY_ERROR` — SHA-256 mismatch detected during `evaluate_dataset()` (job transitions to `failed`).
- `429 JOB_QUEUE_FULL` — Phase 3A active job limit reached.
- **Performance:** Full-registry evaluation (`26` eligible datasets, several ~100k rows each, plus the 6-check synthetic robustness suite) runs CPU-bound in an in-process worker thread and can take several minutes; smaller subset evaluations (`dataset_ids`) complete in seconds. Jobs are non-persistent across restarts.
