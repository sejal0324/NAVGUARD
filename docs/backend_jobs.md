# NAVGUARD Backend — Phase 3A Background Analysis Job Infrastructure

**Module:** [backend/jobs.py](file:///home/sejal/NAVGUARD/backend/jobs.py)  
**Router:** [backend/routers/jobs.py](file:///home/sejal/NAVGUARD/backend/routers/jobs.py)  
**Schemas:** [backend/schemas/jobs.py](file:///home/sejal/NAVGUARD/backend/schemas/jobs.py)  
**Tests:** [tests/backend/test_jobs.py](file:///home/sejal/NAVGUARD/tests/backend/test_jobs.py)

---

## 1. Architecture & Job Lifecycle

Long-running Pandas/NumPy analyses (`navigation`, `anomalies`, `multisensor`, `diagnostics`) execute on a bounded in-process FIFO worker pool (`threading.Thread` workers reading from `queue.Queue`, synchronized by a single `threading.RLock()`).

```text
POST /api/v1/jobs
       │
       ▼ (validated dataset_id, analysis_type, Pydantic & domain configs, queue capacity)
   [ queued ] ──(POST /cancel)──▶ [ cancelled ]  (worker skips if dequeued later)
       │
       ▼ (worker dequeues job)
   [ running ] ──(exception)────▶ [ failed ]     (structured ErrorDetail stored)
       │
       ▼ (pipeline completes)
  [ completed ] ──▶ GET /api/v1/jobs/{job_id}/result
```

### Progress Reporting Semantics
- `progress` is `null` while queued.
- While running, `progress` reports only genuine discrete pipeline stages (`current_stage`, `completed_stages`, `total_stages`) updated at actual stage boundaries inside [analysis_service.py](file:///home/sejal/NAVGUARD/backend/services/analysis_service.py).
- **No synthetic progress percentages** (`0%..100%`) are fabricated because stage CPU durations vary non-linearly across CSV size and active rules.

### Cancellation Semantics
- **`queued` jobs:** `POST /api/v1/jobs/{job_id}/cancel` transitions the job atomically to `cancelled`, sets `completed_at_utc`, and records `ErrorDetail(code="JOB_CANCELLED", ...)`. Workers skip cancelled jobs upon dequeue.
- **`running` jobs:** Existing `telemetry_analysis` routines execute synchronous NumPy/Pandas computations without mid-flight cancellation hooks. `POST /api/v1/jobs/{job_id}/cancel` explicitly returns **`409 Conflict` (`RUNNING_JOB_NOT_CANCELLABLE`)** and leaves status as `running` — it never claims a running analysis has stopped while still executing.
- **`completed` / `failed` jobs:** Return `409 Conflict` (`JOB_ALREADY_TERMINAL`); already-`cancelled` jobs return `200 OK` idempotently.

---

## 2. API Endpoints

### `POST /api/v1/jobs` — Submit Background Analysis Job (`202 Accepted`)

Request example (`multisensor` with optional threshold override):
```json
{
  "dataset_id": "stage_a_A",
  "analysis_type": "multisensor",
  "config": {
    "nav_config": {
      "residual_consistency_threshold_m": 15.0
    }
  }
}
```

Supported `analysis_type` values: `"navigation"`, `"anomalies"`, `"multisensor"`, `"diagnostics"`.

Response (`202 Accepted`):
```json
{
  "job_id": "3c7c0d2a-8b4d-4d6b-9f11-1234567890ab",
  "dataset_id": "stage_a_A",
  "analysis_type": "multisensor",
  "status": "queued",
  "created_at_utc": "2026-12-08T11:45:00.000000+00:00",
  "persistent": false,
  "status_url": "/api/v1/jobs/3c7c0d2a-8b4d-4d6b-9f11-1234567890ab",
  "result_url": "/api/v1/jobs/3c7c0d2a-8b4d-4d6b-9f11-1234567890ab/result"
}
```

### `GET /api/v1/jobs/{job_id}` — Poll Job Status (`200 OK` / `404 Not Found`)

Response example (`running`):
```json
{
  "job_id": "3c7c0d2a-8b4d-4d6b-9f11-1234567890ab",
  "dataset_id": "stage_a_A",
  "analysis_type": "multisensor",
  "status": "running",
  "created_at_utc": "2026-12-08T11:45:00.000000+00:00",
  "started_at_utc": "2026-12-08T11:45:00.015000+00:00",
  "completed_at_utc": null,
  "progress": {
    "current_stage": "extracting_multisensor_features",
    "completed_stages": 3,
    "total_stages": 6
  },
  "error": null,
  "result_available": false,
  "persistent": false
}
```

### `GET /api/v1/jobs/{job_id}/result` — Retrieve Completed Result

- **`200 OK`**: Returns `{ job_id, dataset_id, analysis_type, status: "completed", created_at_utc, started_at_utc, completed_at_utc, result: <identical Phase 2 response payload> }`.
- **`409 Conflict` (`JOB_NOT_COMPLETED`)**: Job is still `queued` or `running`.
- **`409 Conflict` (`JOB_FAILED` / `JOB_CANCELLED`)**: Job failed (includes structured `job_error`) or was cancelled.
- **`410 Gone` (`JOB_RESULT_EVICTED`)**: Completed result payload was evicted past the in-memory `job_max_retained_results` limit.
- **`404 Not Found` (`JOB_NOT_FOUND`)**: Unknown or pruned `job_id`.

### `POST /api/v1/jobs/{job_id}/cancel` — Cancel Queued Job

- **`200 OK`**: Queued job cancelled atomically (`cancelled: true`, `status: "cancelled"`).
- **`409 Conflict`**: Job is currently `running` (`RUNNING_JOB_NOT_CANCELLABLE`), `completed`, or `failed` (`JOB_ALREADY_TERMINAL`).

---

## 3. Worker, Queue & Retention Configuration

Configured in [backend/config.py](file:///home/sejal/NAVGUARD/backend/config.py):

| Setting | Environment Variable | Default | Purpose |
| --- | --- | ---: | --- |
| `job_worker_count` | `NAVGUARD_JOB_WORKERS` | `2` | Fixed daemon worker threads processing queued analysis jobs |
| `job_max_queue_size` | `NAVGUARD_JOB_MAX_QUEUE_SIZE` | `16` | Maximum combined `queued + running` jobs; submissions beyond capacity return `429 JOB_QUEUE_FULL` |
| `job_max_retained_records` | `NAVGUARD_JOB_MAX_RETAINED` | `200` | Maximum job status records kept in memory; oldest terminal records are pruned automatically |
| `job_max_retained_results` | `NAVGUARD_JOB_MAX_RESULTS` | `50` | Maximum completed result payloads retained in memory (`LRU`/`FIFO` eviction marks older jobs `result_available=false`) |

---

## 4. Operational Limitations

1. **Volatile In-Process State (No Restart Persistence):** All job metadata, queued tasks, and cached results live in process RAM (`persistent=false`). Restarting `uvicorn` clears all jobs cleanly; no Redis, Celery, or database is used in Phase 3A.
2. **Thread-Pool Concurrency & GIL / Memory Bounds:** Python/Pandas computations run inside in-process worker threads rather than separate OS worker processes. Large (~100k-row) flight CSVs hold NumPy/Pandas DataFrames in memory; `job_worker_count` and `job_max_queue_size` should stay conservative on memory-constrained hosts.
3. **Non-Interruptible Running Stages:** Cancelling a `running` job is refused with `409 Conflict` because existing `telemetry_analysis` computations are synchronous and unmodified.
4. **Uploaded Dataset Deletion Race:** If an uploaded dataset is deleted via `DELETE /api/v1/datasets/{dataset_id}` while a job referencing it is still `queued`, the worker transitions that job cleanly to `failed` (`DATASET_NOT_FOUND`).
