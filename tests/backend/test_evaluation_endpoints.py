"""Tests for Phase 3B M3.9 evaluation registry and asynchronous benchmark endpoints."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import threading
import time

from fastapi.testclient import TestClient
import pytest

from backend import jobs as jobs_module
from backend.config import BackendSettings
from backend.main import create_app
from backend.serialization import to_json_safe
from backend.services import evaluation_service
from telemetry_analysis.evaluation import (
    PROTECTED_DATASET_SHA256,
    EvaluationConfig,
    EvaluationDataset,
    EvaluationError,
    GroundTruthEvent,
    _build_synthetic_nominal_frame,
    build_default_dataset_registry,
    build_evaluation_report,
    compute_sha256,
    evaluate_scenario_registry,
)
from telemetry_analysis.schema import INTEGRITY_V2_1_SCHEMA


def _real_repo() -> Path:
    return Path(__file__).resolve().parents[2]


def _make_settings(
    tmp_path: Path,
    *,
    repo_root: Path | None = None,
    job_worker_count: int = 1,
    job_max_queue_size: int = 8,
) -> BackendSettings:
    resolved_repo = repo_root if repo_root is not None else _real_repo()
    return BackendSettings(
        repo_root=resolved_repo,
        upload_dir=tmp_path / "uploads",
        include_workspace_datasets=True,
        job_worker_count=job_worker_count,
        job_max_queue_size=job_max_queue_size,
    )


def _wait_for_terminal(client: TestClient, job_id: str, timeout_s: float = 30.0) -> dict[str, object]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/jobs/{job_id}")
        assert resp.status_code == 200
        body = resp.json()
        if body["status"] in ("completed", "failed", "cancelled"):
            return body
        time.sleep(0.05)
    raise AssertionError(f"Evaluation job {job_id} timed out after {timeout_s}s")


def _write_minimal_normal_csv(path: Path) -> None:
    df = _build_synthetic_nominal_frame(n_steps=20)
    df.to_csv(path, index=False)


def test_registry_listing_eligibility_exclusions_validation_flags_and_no_paths(
    tmp_path: Path,
) -> None:
    with TestClient(create_app(_make_settings(tmp_path))) as client:
        resp = client.get("/api/v1/evaluation/datasets")
        assert resp.status_code == 200
        body = resp.json()

        assert body["total_count"] == body["eligible_count"] + body["excluded_count"]
        assert body["supported_detectors"] == ["both"]

        # Real source-of-truth validation flags from repository M3.9.2 state
        ivs = body["independent_validation_status"]
        assert ivs["m3_9_offline_heldout_validated"] is True
        assert ivs["m3_9_fully_validated"] is False
        assert ivs["held_out_normal_flights_available"] >= 2
        assert ivs["held_out_closed_loop_fault_flights_available"] == 0

        by_id = {item["dataset_id"]: item for item in body["datasets"]}
        assert by_id["run01_normal_flight"]["eligible_for_evaluation"] is True
        assert by_id["run01_normal_flight"]["dataset_role"] == "calibration_normal"
        assert by_id["run02_heldout_flight"]["eligible_for_evaluation"] is True
        assert by_id["run02_heldout_flight"]["dataset_role"] == "heldout_normal"
        assert by_id["run03_heldout_flight"]["eligible_for_evaluation"] is True
        assert by_id["stage_b_gps_stuck_handshake"]["eligible_for_evaluation"] is False
        assert by_id["stage_b_gps_stuck_handshake"]["exclusion_reason"] is not None
        assert by_id["archival_telemetry_v1"]["eligible_for_evaluation"] is False
        assert by_id["rejected_baseline_normal_run02_flight_20261207"]["eligible_for_evaluation"] is False

        # Protected SHA-256 verified cleanly and zero internal paths exposed
        assert by_id["run01_normal_flight"]["sha256_verified"] is True
        serialized = json.dumps(body)
        assert "/home/" not in serialized
        assert str(_real_repo()) not in serialized
        for item in body["datasets"]:
            assert "dataset_path" not in item
            assert "metadata_path" not in item

        # eligible_only=true excludes all non-eligible entries
        eligible_resp = client.get("/api/v1/evaluation/datasets?eligible_only=true")
        assert eligible_resp.status_code == 200
        elig_body = eligible_resp.json()
        assert elig_body["total_count"] == body["eligible_count"]
        assert all(item["eligible_for_evaluation"] is True for item in elig_body["datasets"])


def test_evaluation_submission_validation_rejects_bad_inputs(tmp_path: Path) -> None:
    with TestClient(create_app(_make_settings(tmp_path))) as client:
        # Unknown dataset -> 404
        r_unknown = client.post(
            "/api/v1/evaluation/run",
            json={"dataset_ids": ["does_not_exist"]},
        )
        assert r_unknown.status_code == 404
        assert r_unknown.json()["error"]["code"] == "UNKNOWN_EVALUATION_DATASET"

        # Traversal dataset -> 400
        assert client.post("/api/v1/evaluation/run", json={"dataset_ids": ["../bad"]}).status_code == 400

        # Empty selection -> 422
        r_empty = client.post("/api/v1/evaluation/run", json={"dataset_ids": []})
        assert r_empty.status_code == 422
        assert r_empty.json()["error"]["code"] == "EMPTY_DATASET_SELECTION"

        # Excluded dataset -> 422
        r_excl = client.post(
            "/api/v1/evaluation/run",
            json={"dataset_ids": ["archival_telemetry_v1"]},
        )
        assert r_excl.status_code == 422
        assert r_excl.json()["error"]["code"] == "EXCLUDED_EVALUATION_DATASET"

        r_ctrl = client.post(
            "/api/v1/evaluation/run",
            json={"dataset_ids": ["stage_b_gps_stuck_handshake"]},
        )
        assert r_ctrl.status_code == 422
        assert r_ctrl.json()["error"]["code"] == "EXCLUDED_EVALUATION_DATASET"

        # Development dataset rejected if include_calibration_dev=False
        r_split = client.post(
            "/api/v1/evaluation/run",
            json={"dataset_ids": ["stage_b_gps_loss"], "include_calibration_dev": False},
        )
        assert r_split.status_code == 422
        assert r_split.json()["error"]["code"] == "DATASET_NOT_IN_EVALUATION_SPLIT"

        # Unsupported single-detector selections & invalid detector names -> 422
        for single in ("m3_8", "m3_4_1"):
            r_det = client.post("/api/v1/evaluation/run", json={"detector": single})
            assert r_det.status_code == 422
            assert r_det.json()["error"]["code"] == "UNSUPPORTED_DETECTOR_SELECTION"

        r_bad_det = client.post("/api/v1/evaluation/run", json={"detector": "ml_detector"})
        assert r_bad_det.status_code == 422
        assert r_bad_det.json()["error"]["code"] == "INVALID_DETECTOR_NAME"

        # Invalid EvaluationConfig domain values -> 422
        r_bad_ci = client.post(
            "/api/v1/evaluation/run",
            json={"eval_config": {"confidence_level": 0.75}},
        )
        assert r_bad_ci.status_code == 422
        assert r_bad_ci.json()["error"]["code"] == "EVALUATION_ERROR"

        # Invalid extra config field -> 422
        r_extra = client.post(
            "/api/v1/evaluation/run",
            json={"eval_config": {"nonexistent_field": 1}},
        )
        assert r_extra.status_code == 422
        assert r_extra.json()["error"]["code"] == "REQUEST_VALIDATION_ERROR"


def test_real_evaluation_subset_parity_and_sha256_integrity(tmp_path: Path) -> None:
    repo = _real_repo()
    subset_ids = ("stage_b_gps_loss", "stage_b_imu_accel_garbage")

    full_reg = build_default_dataset_registry(repo)
    subset_reg = tuple(e for e in full_reg if e.dataset_id in subset_ids)
    direct_report = evaluate_scenario_registry(
        registry=subset_reg,
        repo_root=repo,
        include_calibration_dev=True,
        run_robustness=False,
    )
    direct_dict = to_json_safe(build_evaluation_report(direct_report))

    with TestClient(create_app(_make_settings(tmp_path))) as client:
        sub = client.post(
            "/api/v1/evaluation/run",
            json={
                "dataset_ids": list(subset_ids),
                "detector": "both",
                "include_calibration_dev": True,
                "run_robustness": False,
            },
        )
        assert sub.status_code == 202
        sub_body = sub.json()
        assert sub_body["analysis_type"] == "evaluation"
        assert sub_body["status"] == "queued"

        job_id = sub_body["job_id"]
        done = _wait_for_terminal(client, job_id, timeout_s=30.0)
        assert done["status"] == "completed"
        assert done["progress"]["current_stage"] == "completed"

        res = client.get(f"/api/v1/jobs/{job_id}/result")
        assert res.status_code == 200
        payload = res.json()["result"]

        # Exact metric, comparison, match, and limitation parity with core evaluation.py
        assert payload["report_type"] == direct_dict["report_type"]
        assert payload["m3_8_metrics"] == direct_dict["m3_8_metrics"]
        assert payload["m3_4_1_metrics"] == direct_dict["m3_4_1_metrics"]
        assert payload["comparison"] == direct_dict["comparison"]
        assert payload["robustness_results"] == direct_dict["robustness_results"]
        assert payload["independent_validation_status"] == direct_dict["independent_validation_status"]
        assert payload["statistical_limitations"] == direct_dict["statistical_limitations"]
        assert payload["provenance"] == direct_dict["provenance"]

        # No normal flights in subset -> false-positive rates stay undefined (None), never forced to 0
        fp_m = payload["m3_8_metrics"]["false_positive_metrics"]
        assert fp_m["fp_per_normal_flight"] is None
        assert fp_m["fp_per_normal_flight_hour"] is None
        # Only 2 GT events < min_p95_samples=20 -> p95 stays None
        assert payload["m3_8_metrics"]["latency_stats_s"]["p95"] is None
        assert "dataset_path" not in json.dumps(payload)

    # Confirm all 16 protected SHA-256 hashes unchanged
    for rel_path, expected_sha in PROTECTED_DATASET_SHA256.items():
        assert compute_sha256(repo / rel_path) == expected_sha


def test_evaluation_lifecycle_concurrent_polling_no_duplicate_and_undefined_normal_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    csv_path = tmp_path / "mini_normal.csv"
    _write_minimal_normal_csv(csv_path)

    synthetic_entry = EvaluationDataset(
        dataset_id="mini_heldout_normal",
        scenario_id="Mini_heldout_normal",
        dataset_path=csv_path,
        dataset_profile="integrity_v2.1",
        split="held_out",
        label_kind="normal_flight",
        flight_status="airborne_flight",
        evaluation_group="heldout_normal",
        has_ground_truth=False,
        has_injection_metadata=False,
        eligible_for_evaluation=True,
    )

    started_evt = threading.Event()
    release_evt = threading.Event()
    call_counter = {"count": 0}
    orig_eval = evaluation_service.evaluate_scenario_registry

    def _gated_eval(*args, **kwargs):
        call_counter["count"] += 1
        started_evt.set()
        assert release_evt.wait(timeout=5.0)
        return orig_eval(*args, **kwargs)

    monkeypatch.setattr(evaluation_service, "build_default_dataset_registry", lambda root: (synthetic_entry,))
    monkeypatch.setattr(evaluation_service, "evaluate_scenario_registry", _gated_eval)

    with TestClient(create_app(_make_settings(tmp_path))) as client:
        sub = client.post(
            "/api/v1/evaluation/run",
            json={"dataset_ids": ["mini_heldout_normal"], "run_robustness": False},
        )
        assert sub.status_code == 202
        job_id = sub.json()["job_id"]
        assert started_evt.wait(timeout=5.0)

        # Result unavailable while running
        early = client.get(f"/api/v1/jobs/{job_id}/result")
        assert early.status_code == 409
        assert early.json()["error"]["code"] == "JOB_NOT_COMPLETED"

        # Concurrent polling does not trigger duplicate execution
        with ThreadPoolExecutor(max_workers=4) as pool:
            codes = list(pool.map(lambda _: client.get(f"/api/v1/jobs/{job_id}").status_code, range(12)))
        assert all(c == 200 for c in codes)

        release_evt.set()
        done = _wait_for_terminal(client, job_id)
        assert done["status"] == "completed"
        assert call_counter["count"] == 1

        res = client.get(f"/api/v1/jobs/{job_id}/result").json()["result"]
        # Normal-only subset -> undefined precision, recall, f1, CIs, latency stay None (not 0!)
        m38 = res["m3_8_metrics"]
        assert m38["precision"] is None
        assert m38["recall"] is None
        assert m38["f1"] is None
        assert m38["precision_ci_95"] is None
        assert m38["recall_ci_95"] is None
        assert m38["scenario_detection_rate"] is None
        assert m38["latency_stats_s"]["min"] is None
        assert m38["latency_stats_s"]["p95"] is None
        assert m38["diagnostic_metrics"]["explainability_completeness_pct"] is None
        assert res["independent_validation_status"]["m3_9_fully_validated"] is False


def test_failed_evaluation_job_on_sha256_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    csv_path = tmp_path / "tampered.csv"
    _write_minimal_normal_csv(csv_path)

    tampered_entry = EvaluationDataset(
        dataset_id="tampered_dataset",
        scenario_id="Tampered",
        dataset_path=csv_path,
        expected_sha256="0" * 64,
        dataset_profile="integrity_v2.1",
        split="held_out",
        label_kind="normal_flight",
        flight_status="airborne_flight",
        evaluation_group="heldout_normal",
        has_ground_truth=False,
        has_injection_metadata=False,
        eligible_for_evaluation=True,
    )
    monkeypatch.setattr(evaluation_service, "build_default_dataset_registry", lambda root: (tampered_entry,))

    with TestClient(create_app(_make_settings(tmp_path))) as client:
        sub = client.post(
            "/api/v1/evaluation/run",
            json={"dataset_ids": ["tampered_dataset"], "run_robustness": False},
        )
        assert sub.status_code == 202
        job_id = sub.json()["job_id"]

        done = _wait_for_terminal(client, job_id)
        assert done["status"] == "failed"
        assert done["error"]["code"] == "PROTECTED_DATASET_INTEGRITY_ERROR"

        res = client.get(f"/api/v1/jobs/{job_id}/result")
        assert res.status_code == 409
        assert res.json()["error"]["code"] == "JOB_FAILED"


def test_phase3a_jobs_and_evaluation_jobs_coexist_cleanly(tmp_path: Path) -> None:
    csv_path = tmp_path / "mini.csv"
    _write_minimal_normal_csv(csv_path)

    with TestClient(create_app(_make_settings(tmp_path))) as client:
        # Upload synthetic CSV and submit a Phase 3A navigation job
        up = client.post(
            "/api/v1/datasets/upload",
            files={"file": ("coexist.csv", csv_path.read_bytes(), "text/csv")},
        )
        assert up.status_code == 201
        ds_id = up.json()["dataset_id"]

        nav_sub = client.post(
            "/api/v1/jobs",
            json={"dataset_id": ds_id, "analysis_type": "navigation"},
        )
        assert nav_sub.status_code == 202
        nav_done = _wait_for_terminal(client, nav_sub.json()["job_id"])
        assert nav_done["status"] == "completed"
        assert nav_done["analysis_type"] == "navigation"

        # Submitting unsupported 'evaluation' to /api/v1/jobs rejects cleanly
        bad_sub = client.post(
            "/api/v1/jobs",
            json={"dataset_id": ds_id, "analysis_type": "evaluation"},
        )
        assert bad_sub.status_code == 422
        assert bad_sub.json()["error"]["code"] == "UNSUPPORTED_ANALYSIS_TYPE"
