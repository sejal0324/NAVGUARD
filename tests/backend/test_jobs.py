"""Tests for Phase 3A background analysis job infrastructure."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import io
from pathlib import Path
import threading
import time
import uuid

from fastapi.testclient import TestClient
import pytest

from backend import jobs as jobs_module
from backend.config import BackendSettings
from backend.main import create_app
from telemetry_analysis.schema import INTEGRITY_V2_1_SCHEMA


def _build_csv_bytes(columns: tuple[str, ...], rows: list[dict[str, object]]) -> bytes:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(columns), extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({col: row.get(col, "") for col in columns})
    return buf.getvalue().encode("utf-8")


def _small_gps_divergence_csv() -> bytes:
    rows: list[dict[str, object]] = []
    base_ns = 10_000_000_000
    for step in range(10):
        t_ns = base_ns + step * 100_000_000
        t_us = 1_733_652_000_000_000 + step * 100_000
        t_boot_ms = 20_000 + step * 100
        utc = f"2026-12-08T10:00:{step // 10:02d}.{(step % 10) * 100_000:06d}+00:00"
        lat = 47.397742
        gpos_lon = 8.545594
        gps_lon = gpos_lon + (0.00033 if step >= 3 else 0.0)
        rows.extend(
            [
                {
                    "received_at_utc": utc,
                    "received_mono_ns": t_ns,
                    "message_type": "HEARTBEAT",
                    "src_system": 1,
                    "src_component": 1,
                    "hb_type": 2,
                    "hb_autopilot": 12,
                    "hb_base_mode": 209,
                    "hb_custom_mode": 262144,
                    "hb_system_status": 4,
                    "hb_mavlink_version": 3,
                },
                {
                    "received_at_utc": utc,
                    "received_mono_ns": t_ns + 5_000_000,
                    "message_type": "SYS_STATUS",
                    "src_system": 1,
                    "src_component": 1,
                    "sys_sensors_present": 63,
                    "sys_sensors_enabled": 63,
                    "sys_sensors_health": 63,
                },
                {
                    "received_at_utc": utc,
                    "received_mono_ns": t_ns + 10_000_000,
                    "message_type": "ESTIMATOR_STATUS",
                    "src_system": 1,
                    "src_component": 1,
                    "time_usec": t_boot_ms * 1000,
                    "time_usec_domain": "boot_us",
                    "est_flags": 959,
                    "est_vel_ratio": 0.04,
                    "est_pos_horiz_ratio": 0.03,
                    "est_pos_vert_ratio": 0.02,
                    "est_mag_ratio": 0.02,
                    "est_hagl_ratio": 0.01,
                    "est_tas_ratio": 0.0,
                    "est_pos_horiz_accuracy_m": 0.3,
                    "est_pos_vert_accuracy_m": 0.4,
                },
                {
                    "received_at_utc": utc,
                    "received_mono_ns": t_ns + 15_000_000,
                    "message_type": "GLOBAL_POSITION_INT",
                    "src_system": 1,
                    "src_component": 1,
                    "time_boot_ms": t_boot_ms,
                    "gpos_latitude_deg": lat,
                    "gpos_longitude_deg": gpos_lon,
                    "gpos_altitude_m": 488.5,
                    "gpos_relative_altitude_m": 15.0,
                    "gpos_velocity_x_mps": 0.0,
                    "gpos_velocity_y_mps": 0.0,
                    "gpos_velocity_z_mps": 0.0,
                    "gpos_heading_deg": 0.0,
                },
                {
                    "received_at_utc": utc,
                    "received_mono_ns": t_ns + 20_000_000,
                    "message_type": "GPS_RAW_INT",
                    "src_system": 1,
                    "src_component": 1,
                    "time_usec": t_us,
                    "time_usec_domain": "unix_epoch_us",
                    "gps_latitude_deg": lat,
                    "gps_longitude_deg": gps_lon,
                    "gps_altitude_m": 488.5,
                    "gps_fix_type": 3,
                    "gps_position_valid": True,
                    "satellites_visible": 12,
                    "gps_hdop": 0.8,
                    "gps_h_acc_m": 0.9,
                    "gps_velocity_mps": 0.0,
                    "gps_course_deg": 0.0,
                },
            ]
        )
    return _build_csv_bytes(INTEGRITY_V2_1_SCHEMA.columns, rows)


def _make_settings(
    tmp_path: Path,
    *,
    job_worker_count: int = 2,
    job_max_queue_size: int = 16,
    job_max_retained_records: int = 200,
    job_max_retained_results: int = 50,
    include_workspace_datasets: bool = False,
) -> BackendSettings:
    repo_root = tmp_path / "repo"
    (repo_root / "data").mkdir(parents=True, exist_ok=True)
    return BackendSettings(
        repo_root=repo_root,
        upload_dir=tmp_path / "uploads",
        include_workspace_datasets=include_workspace_datasets,
        job_worker_count=job_worker_count,
        job_max_queue_size=job_max_queue_size,
        job_max_retained_records=job_max_retained_records,
        job_max_retained_results=job_max_retained_results,
    )


def _upload_sample(client: TestClient) -> tuple[str, str]:
    raw = _small_gps_divergence_csv()
    resp = client.post(
        "/api/v1/datasets/upload",
        files={"file": ("job_sample.csv", raw, "text/csv")},
    )
    assert resp.status_code == 201
    return resp.json()["dataset_id"], hashlib.sha256(raw).hexdigest()


def _wait_for_terminal(client: TestClient, job_id: str, timeout_s: float = 10.0) -> dict[str, object]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/jobs/{job_id}")
        assert resp.status_code == 200
        body = resp.json()
        if body["status"] in ("completed", "failed", "cancelled"):
            return body
        time.sleep(0.02)
    raise AssertionError(f"Job {job_id} did not finish within {timeout_s}s")


def test_submit_validation_rejects_unknown_dataset_unsupported_type_and_bad_config(
    tmp_path: Path,
) -> None:
    with TestClient(create_app(_make_settings(tmp_path))) as client:
        dataset_id, _ = _upload_sample(client)

        # Unknown dataset -> 404
        r_unknown_ds = client.post(
            "/api/v1/jobs",
            json={"dataset_id": "nonexistent-dataset", "analysis_type": "navigation"},
        )
        assert r_unknown_ds.status_code == 404
        assert r_unknown_ds.json()["error"]["code"] == "DATASET_NOT_FOUND"

        # Invalid traversal dataset_id -> 400
        r_bad_ds = client.post(
            "/api/v1/jobs",
            json={"dataset_id": "../secret", "analysis_type": "navigation"},
        )
        assert r_bad_ds.status_code == 400
        assert r_bad_ds.json()["error"]["code"] == "INVALID_DATASET_ID"

        # Unsupported analysis type -> 422
        r_bad_type = client.post(
            "/api/v1/jobs",
            json={"dataset_id": dataset_id, "analysis_type": "ml_predictor"},
        )
        assert r_bad_type.status_code == 422
        assert r_bad_type.json()["error"]["code"] == "UNSUPPORTED_ANALYSIS_TYPE"

        # Invalid Pydantic field -> 422
        r_bad_key = client.post(
            "/api/v1/jobs",
            json={
                "dataset_id": dataset_id,
                "analysis_type": "multisensor",
                "config": {"detector_config": {"bogus_threshold": 1.0}},
            },
        )
        assert r_bad_key.status_code == 422
        assert r_bad_key.json()["error"]["code"] == "INVALID_ANALYSIS_CONFIG"

        # Invalid domain threshold (-1.0) -> 422 caught before queuing
        r_bad_domain = client.post(
            "/api/v1/jobs",
            json={
                "dataset_id": dataset_id,
                "analysis_type": "navigation",
                "config": {"config": {"residual_consistency_threshold_m": -1.0}},
            },
        )
        assert r_bad_domain.status_code == 422
        assert r_bad_domain.json()["error"]["code"] == "NAVIGATION_FEATURE_ERROR"

        # Unknown job ID -> 404 across status, result, and cancel
        assert client.get("/api/v1/jobs/unknown-job-1").status_code == 404
        assert client.get("/api/v1/jobs/unknown-job-1/result").status_code == 404
        assert client.post("/api/v1/jobs/unknown-job-1/cancel").status_code == 404


def test_queued_running_completed_lifecycle_and_early_result_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started_evt = threading.Event()
    release_evt = threading.Event()
    orig_execute = jobs_module.execute_analysis_for_job

    def _gated_execute(*args, **kwargs):
        progress_cb = kwargs.get("progress_callback")
        if progress_cb is not None:
            progress_cb("analyzing_telemetry_quality", 1, 6)
        started_evt.set()
        assert release_evt.wait(timeout=5.0)
        return orig_execute(*args, **kwargs)

    monkeypatch.setattr(jobs_module, "execute_analysis_for_job", _gated_execute)

    settings = _make_settings(tmp_path, job_worker_count=1, job_max_queue_size=4)
    with TestClient(create_app(settings)) as client:
        dataset_id, _ = _upload_sample(client)

        # Submit job 1 -> enters running and pauses on release_evt
        r1 = client.post(
            "/api/v1/jobs",
            json={"dataset_id": dataset_id, "analysis_type": "multisensor"},
        )
        assert r1.status_code == 202
        j1 = r1.json()
        assert uuid.UUID(j1["job_id"]).version == 4
        assert j1["status"] == "queued"
        assert j1["persistent"] is False
        assert started_evt.wait(timeout=5.0)

        # Submit job 2 while worker 1 is busy -> stays queued cleanly
        r2 = client.post(
            "/api/v1/jobs",
            json={"dataset_id": dataset_id, "analysis_type": "navigation"},
        )
        assert r2.status_code == 202
        j2_id = r2.json()["job_id"]
        st2 = client.get(f"/api/v1/jobs/{j2_id}").json()
        assert st2["status"] == "queued"
        assert st2["started_at_utc"] is None
        assert st2["progress"] is None

        # Result retrieval while queued -> 409 Conflict
        res2_early = client.get(f"/api/v1/jobs/{j2_id}/result")
        assert res2_early.status_code == 409
        assert res2_early.json()["error"]["code"] == "JOB_NOT_COMPLETED"

        # Status and result retrieval while running -> running + 409 Conflict
        st1 = client.get(f"/api/v1/jobs/{j1['job_id']}").json()
        assert st1["status"] == "running"
        assert st1["started_at_utc"] is not None
        assert st1["completed_at_utc"] is None
        assert st1["progress"] == {
            "current_stage": "analyzing_telemetry_quality",
            "completed_stages": 1,
            "total_stages": 6,
        }
        res1_early = client.get(f"/api/v1/jobs/{j1['job_id']}/result")
        assert res1_early.status_code == 409
        assert res1_early.json()["error"]["code"] == "JOB_NOT_COMPLETED"

        # Release worker -> both jobs complete
        release_evt.set()
        done1 = _wait_for_terminal(client, j1["job_id"])
        done2 = _wait_for_terminal(client, j2_id)
        assert done1["status"] == "completed"
        assert done1["completed_at_utc"] is not None
        assert done1["result_available"] is True
        assert done1["progress"]["current_stage"] == "completed"
        assert done2["status"] == "completed"

        res1 = client.get(f"/api/v1/jobs/{j1['job_id']}/result")
        assert res1.status_code == 200
        assert res1.json()["status"] == "completed"
        assert res1.json()["result"]["dataset_id"] == dataset_id


def test_queued_and_running_cancellation_semantics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started_evt = threading.Event()
    release_evt = threading.Event()
    executed_jobs: list[str] = []
    orig_execute = jobs_module.execute_analysis_for_job

    def _gated_execute(storage, dataset_id, analysis_type, parsed_request, progress_callback=None):
        executed_jobs.append(analysis_type)
        if analysis_type == "navigation":
            started_evt.set()
            assert release_evt.wait(timeout=5.0)
        return orig_execute(
            storage, dataset_id, analysis_type, parsed_request, progress_callback=progress_callback
        )

    monkeypatch.setattr(jobs_module, "execute_analysis_for_job", _gated_execute)

    settings = _make_settings(tmp_path, job_worker_count=1, job_max_queue_size=4)
    with TestClient(create_app(settings)) as client:
        dataset_id, _ = _upload_sample(client)

        j_running = client.post(
            "/api/v1/jobs",
            json={"dataset_id": dataset_id, "analysis_type": "navigation"},
        ).json()["job_id"]
        assert started_evt.wait(timeout=5.0)

        j_queued = client.post(
            "/api/v1/jobs",
            json={"dataset_id": dataset_id, "analysis_type": "anomalies"},
        ).json()["job_id"]

        # Running job CANNOT be falsely cancelled -> 409 Conflict
        cancel_run_resp = client.post(f"/api/v1/jobs/{j_running}/cancel")
        assert cancel_run_resp.status_code == 409
        assert cancel_run_resp.json()["error"]["code"] == "RUNNING_JOB_NOT_CANCELLABLE"
        assert client.get(f"/api/v1/jobs/{j_running}").json()["status"] == "running"

        # Queued job CAN be cancelled atomically before worker picks it up
        cancel_q_resp = client.post(f"/api/v1/jobs/{j_queued}/cancel")
        assert cancel_q_resp.status_code == 200
        assert cancel_q_resp.json()["cancelled"] is True
        assert cancel_q_resp.json()["status"] == "cancelled"

        # Result for cancelled job returns structured 409 error
        cancelled_res = client.get(f"/api/v1/jobs/{j_queued}/result")
        assert cancelled_res.status_code == 409
        assert cancelled_res.json()["error"]["code"] == "JOB_CANCELLED"

        release_evt.set()
        done_running = _wait_for_terminal(client, j_running)
        assert done_running["status"] == "completed"
        # Cancelled queued job was never executed by worker
        assert executed_jobs == ["navigation"]

        # Cancelling completed job returns 409 terminal conflict
        assert client.post(f"/api/v1/jobs/{j_running}/cancel").status_code == 409


def test_queue_capacity_limit_enforced_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started_evt = threading.Event()
    release_evt = threading.Event()
    orig_execute = jobs_module.execute_analysis_for_job

    def _gated_execute(*args, **kwargs):
        started_evt.set()
        assert release_evt.wait(timeout=5.0)
        return orig_execute(*args, **kwargs)

    monkeypatch.setattr(jobs_module, "execute_analysis_for_job", _gated_execute)

    settings = _make_settings(tmp_path, job_worker_count=1, job_max_queue_size=2)
    with TestClient(create_app(settings)) as client:
        dataset_id, _ = _upload_sample(client)

        j1 = client.post(
            "/api/v1/jobs", json={"dataset_id": dataset_id, "analysis_type": "navigation"}
        )
        assert j1.status_code == 202
        assert started_evt.wait(timeout=5.0)

        j2 = client.post(
            "/api/v1/jobs", json={"dataset_id": dataset_id, "analysis_type": "anomalies"}
        )
        assert j2.status_code == 202

        # 3rd active job exceeds capacity=2 -> 429 JOB_QUEUE_FULL
        j3 = client.post(
            "/api/v1/jobs", json={"dataset_id": dataset_id, "analysis_type": "diagnostics"}
        )
        assert j3.status_code == 429
        assert j3.json()["error"]["code"] == "JOB_QUEUE_FULL"

        release_evt.set()
        assert _wait_for_terminal(client, j1.json()["job_id"])["status"] == "completed"
        assert _wait_for_terminal(client, j2.json()["job_id"])["status"] == "completed"

        # Capacity opens back up after completion
        j4 = client.post(
            "/api/v1/jobs", json={"dataset_id": dataset_id, "analysis_type": "navigation"}
        )
        assert j4.status_code == 202
        assert _wait_for_terminal(client, j4.json()["job_id"])["status"] == "completed"


def test_worker_exception_handling_and_failed_job_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orig_execute = jobs_module.execute_analysis_for_job
    trigger = {"mode": "runtime_err"}

    def _flaky_execute(*args, **kwargs):
        if trigger["mode"] == "runtime_err":
            raise RuntimeError("sensitive stack detail should stay internal")
        return orig_execute(*args, **kwargs)

    monkeypatch.setattr(jobs_module, "execute_analysis_for_job", _flaky_execute)

    settings = _make_settings(tmp_path, job_worker_count=1)
    with TestClient(create_app(settings)) as client:
        dataset_id, _ = _upload_sample(client)

        r_fail = client.post(
            "/api/v1/jobs", json={"dataset_id": dataset_id, "analysis_type": "navigation"}
        )
        assert r_fail.status_code == 202
        fail_id = r_fail.json()["job_id"]

        st = _wait_for_terminal(client, fail_id)
        assert st["status"] == "failed"
        assert st["result_available"] is False
        assert st["error"]["code"] == "INTERNAL_SERVER_ERROR"
        assert "sensitive stack detail" not in st["error"]["message"]

        res = client.get(f"/api/v1/jobs/{fail_id}/result")
        assert res.status_code == 409
        assert res.json()["error"]["code"] == "JOB_FAILED"
        assert res.json()["error"]["details"]["job_error"]["code"] == "INTERNAL_SERVER_ERROR"

        # Worker thread stayed alive and processes subsequent jobs normally
        trigger["mode"] = "ok"
        r_ok = client.post(
            "/api/v1/jobs", json={"dataset_id": dataset_id, "analysis_type": "navigation"}
        )
        assert r_ok.status_code == 202
        assert _wait_for_terminal(client, r_ok.json()["job_id"])["status"] == "completed"


def test_concurrent_polling_no_duplicate_execution_and_retention_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exec_counts: dict[str, int] = {}
    count_lock = threading.Lock()
    orig_execute = jobs_module.execute_analysis_for_job

    def _counting_execute(storage, dataset_id, analysis_type, parsed_request, progress_callback=None):
        with count_lock:
            exec_counts[analysis_type] = exec_counts.get(analysis_type, 0) + 1
        return orig_execute(
            storage, dataset_id, analysis_type, parsed_request, progress_callback=progress_callback
        )

    monkeypatch.setattr(jobs_module, "execute_analysis_for_job", _counting_execute)

    settings = _make_settings(
        tmp_path,
        job_worker_count=2,
        job_max_retained_records=3,
        job_max_retained_results=2,
    )
    with TestClient(create_app(settings)) as client:
        dataset_id, _ = _upload_sample(client)

        job_id = client.post(
            "/api/v1/jobs", json={"dataset_id": dataset_id, "analysis_type": "multisensor"}
        ).json()["job_id"]

        def _poll_once(_) -> int:
            return client.get(f"/api/v1/jobs/{job_id}").status_code

        with ThreadPoolExecutor(max_workers=6) as pool:
            statuses = list(pool.map(_poll_once, range(24)))
        assert all(code == 200 for code in statuses)

        done = _wait_for_terminal(client, job_id)
        assert done["status"] == "completed"
        assert exec_counts["multisensor"] == 1

        # Submit 2 more jobs -> total 3 jobs kept, but result cache holds max 2 => job 1 result evicted (410)
        j2 = client.post(
            "/api/v1/jobs", json={"dataset_id": dataset_id, "analysis_type": "navigation"}
        ).json()["job_id"]
        assert _wait_for_terminal(client, j2)["status"] == "completed"

        j3 = client.post(
            "/api/v1/jobs", json={"dataset_id": dataset_id, "analysis_type": "anomalies"}
        ).json()["job_id"]
        assert _wait_for_terminal(client, j3)["status"] == "completed"

        assert client.get(f"/api/v1/jobs/{job_id}").json()["result_available"] is False
        evicted_res = client.get(f"/api/v1/jobs/{job_id}/result")
        assert evicted_res.status_code == 410
        assert evicted_res.json()["error"]["code"] == "JOB_RESULT_EVICTED"

        # Submit 4th job -> oldest terminal record (job 1) pruned from retained records
        j4 = client.post(
            "/api/v1/jobs", json={"dataset_id": dataset_id, "analysis_type": "diagnostics"}
        ).json()["job_id"]
        assert _wait_for_terminal(client, j4)["status"] == "completed"
        assert client.get(f"/api/v1/jobs/{job_id}").status_code == 404


@pytest.mark.parametrize(
    ("analysis_type", "sync_suffix", "config_body"),
    [
        ("navigation", "navigation", {"include_series_preview": True, "series_limit": 3}),
        ("anomalies", "anomalies", {}),
        ("multisensor", "multisensor", {}),
        ("diagnostics", "diagnostics", {}),
    ],
)
def test_background_results_match_synchronous_endpoints_and_preserve_dataset_sha256(
    tmp_path: Path,
    analysis_type: str,
    sync_suffix: str,
    config_body: dict[str, object],
) -> None:
    settings = _make_settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        dataset_id, expected_sha = _upload_sample(client)

        sync_resp = client.post(
            f"/api/v1/datasets/{dataset_id}/{sync_suffix}",
            json=config_body if config_body else None,
        )
        assert sync_resp.status_code == 200
        sync_body = sync_resp.json()

        submit_resp = client.post(
            "/api/v1/jobs",
            json={
                "dataset_id": dataset_id,
                "analysis_type": analysis_type,
                "config": config_body,
            },
        )
        assert submit_resp.status_code == 202
        job_id = submit_resp.json()["job_id"]

        done = _wait_for_terminal(client, job_id)
        assert done["status"] == "completed"

        async_result = client.get(f"/api/v1/jobs/{job_id}/result")
        assert async_result.status_code == 200
        assert async_result.json()["result"] == sync_body

        # Stored dataset file remained untouched
        csv_path = settings.upload_dir / "datasets" / dataset_id / "source.csv"
        assert hashlib.sha256(csv_path.read_bytes()).hexdigest() == expected_sha


def test_real_small_workspace_dataset_job_preserves_immutability(tmp_path: Path) -> None:
    real_repo = Path(__file__).resolve().parents[2]
    target_ws = real_repo / "data" / "telemetry_v2.csv"
    before_sha = hashlib.sha256(target_ws.read_bytes()).hexdigest()

    settings = BackendSettings(
        repo_root=real_repo,
        upload_dir=tmp_path / "ws_uploads",
        include_workspace_datasets=True,
    )
    with TestClient(create_app(settings)) as client:
        sub = client.post(
            "/api/v1/jobs",
            json={"dataset_id": "archival_telemetry_v2", "analysis_type": "navigation"},
        )
        assert sub.status_code == 202
        done = _wait_for_terminal(client, sub.json()["job_id"])
        assert done["status"] == "completed"
        res = client.get(f"/api/v1/jobs/{sub.json()['job_id']}/result")
        assert res.status_code == 200
        assert res.json()["result"]["source_kind"] == "workspace_readonly"
        assert res.json()["result"]["sha256"] == before_sha

    assert hashlib.sha256(target_ws.read_bytes()).hexdigest() == before_sha
