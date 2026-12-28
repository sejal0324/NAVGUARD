"""Tests for Phase 1 CSV upload, dataset management, isolation, and quality analysis."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path
import uuid

from fastapi.testclient import TestClient
import pytest

from backend.config import BackendSettings
from backend.main import create_app
from backend.serialization import to_json_safe
from telemetry_analysis.loader import load_telemetry_csv
from telemetry_analysis.quality_analyzer import analyze_telemetry_quality
from telemetry_analysis.schema import INTEGRITY_V2_1_SCHEMA, LEGACY_V1_SCHEMA


def _build_csv_bytes(columns: tuple[str, ...], rows: list[dict[str, object]]) -> bytes:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(columns), extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({col: row.get(col, "") for col in columns})
    return buf.getvalue().encode("utf-8")


def _sample_integrity_rows() -> list[dict[str, object]]:
    return [
        {
            "received_at_utc": "2026-12-08T10:00:00.000000+00:00",
            "received_mono_ns": 1_000_000_000,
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
            "received_at_utc": "2026-12-08T10:00:00.050000+00:00",
            "received_mono_ns": 1_050_000_000,
            "message_type": "GPS_RAW_INT",
            "src_system": 1,
            "src_component": 1,
            "time_usec": 1733652000050000,
            "time_usec_domain": "unix_epoch_us",
            "latitude_deg": 47.397742,
            "longitude_deg": 8.545594,
            "altitude_m": 488.5,
            "gps_fix_type": 3,
            "gps_position_valid": True,
            "satellites_visible": 12,
            "gps_hdop": 0.85,
            "gps_h_acc_m": 0.9,
        },
        {
            "received_at_utc": "2026-12-08T10:00:00.070000+00:00",
            "received_mono_ns": 1_070_000_000,
            "message_type": "GLOBAL_POSITION_INT",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 10070,
            "latitude_deg": 47.397742,
            "longitude_deg": 8.545594,
            "altitude_m": 488.6,
            "relative_altitude_m": 10.2,
            "velocity_x_mps": 0.1,
            "velocity_y_mps": -0.05,
            "velocity_z_mps": 0.0,
            "heading_deg": 90.0,
        },
        {
            "received_at_utc": "2026-12-08T10:00:00.080000+00:00",
            "received_mono_ns": 1_080_000_000,
            "message_type": "HIGHRES_IMU",
            "src_system": 1,
            "src_component": 1,
            "time_usec": 10080000,
            "time_usec_domain": "boot_us",
            "accel_x_mps2": 0.0,
            "accel_y_mps2": 0.0,
            "accel_z_mps2": -9.80665,
            "gyro_x_rad_s": 0.001,
            "gyro_y_rad_s": -0.001,
            "gyro_z_rad_s": 0.0,
            "imu_fields_updated": 7167,
        },
    ]


def _make_client(
    tmp_path: Path,
    *,
    max_upload_bytes: int = 10 * 1024 * 1024,
    include_workspace: bool = False,
) -> tuple[TestClient, BackendSettings]:
    repo_root = tmp_path / "repo"
    (repo_root / "data").mkdir(parents=True, exist_ok=True)
    upload_dir = tmp_path / "isolated_uploads"
    settings = BackendSettings(
        repo_root=repo_root,
        upload_dir=upload_dir,
        max_upload_bytes=max_upload_bytes,
        upload_chunk_bytes=256,
        include_workspace_datasets=include_workspace,
    )
    return TestClient(create_app(settings)), settings


def test_upload_list_detail_quality_parity_and_delete(tmp_path: Path) -> None:
    client, settings = _make_client(tmp_path)
    csv_bytes = _build_csv_bytes(INTEGRITY_V2_1_SCHEMA.columns, _sample_integrity_rows())
    expected_sha = hashlib.sha256(csv_bytes).hexdigest()

    upload_resp = client.post(
        "/api/v1/datasets/upload",
        files={"file": ("flight_sample.csv", csv_bytes, "text/csv")},
    )
    assert upload_resp.status_code == 201
    uploaded = upload_resp.json()

    # Valid UUIDv4 dataset ID & isolated storage outside data/
    parsed_uuid = uuid.UUID(uploaded["dataset_id"])
    assert parsed_uuid.version == 4
    assert uploaded["source_kind"] == "upload"
    assert uploaded["deletable"] is True
    assert uploaded["filename"] == "flight_sample.csv"
    assert uploaded["sha256"] == expected_sha
    assert uploaded["byte_size"] == len(csv_bytes)
    assert uploaded["schema_version"] == "integrity_v2.1"
    assert uploaded["num_records"] == 4
    assert uploaded["num_columns"] == 86
    assert uploaded["invalid_numeric_count"] == 0
    assert uploaded["invalid_boolean_count"] == 0

    stored_csv = settings.upload_dir / "datasets" / uploaded["dataset_id"] / "source.csv"
    assert stored_csv.is_file()
    assert not list((settings.repo_root / "data").rglob("*"))

    # List endpoint reflects upload
    list_resp = client.get("/api/v1/datasets")
    assert list_resp.status_code == 200
    listed = list_resp.json()
    assert listed["total_count"] == 1
    assert listed["upload_count"] == 1
    assert listed["workspace_count"] == 0
    assert listed["datasets"][0]["dataset_id"] == uploaded["dataset_id"]

    # Detail endpoint matches metadata
    detail_resp = client.get(f"/api/v1/datasets/{uploaded['dataset_id']}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["sha256"] == expected_sha
    assert detail["columns"] == list(INTEGRITY_V2_1_SCHEMA.columns)

    # Quality endpoint matches direct telemetry_analysis call identically
    quality_resp = client.post(f"/api/v1/datasets/{uploaded['dataset_id']}/quality")
    assert quality_resp.status_code == 200
    quality_body = quality_resp.json()

    reference_path = tmp_path / "ref.csv"
    reference_path.write_bytes(csv_bytes)
    direct_quality = to_json_safe(
        analyze_telemetry_quality(load_telemetry_csv(reference_path))
    )
    for key in (
        "message_distribution",
        "field_completeness",
        "timestamp_quality",
        "gps_quality",
        "sensor_availability",
        "duplicate_analysis",
        "numeric_validity",
        "limitations",
    ):
        assert quality_body[key] == direct_quality[key]
    assert quality_body["dataset_summary"]["total_records"] == direct_quality["dataset_summary"]["total_records"]
    assert quality_body["dataset_summary"]["schema_version"] == direct_quality["dataset_summary"]["schema_version"]
    assert quality_body["sha256"] == expected_sha

    # Delete removes uploaded files and returns 404 afterwards
    del_resp = client.delete(f"/api/v1/datasets/{uploaded['dataset_id']}")
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted"] is True
    assert not stored_csv.exists()
    assert client.get(f"/api/v1/datasets/{uploaded['dataset_id']}").status_code == 404


def test_upload_supports_legacy_v1_and_surfaces_cell_coercion_warnings(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    csv_bytes = _build_csv_bytes(
        LEGACY_V1_SCHEMA.columns,
        [
            {
                "received_at_utc": "2026-12-08T10:00:00+00:00",
                "message_type": "GPS_RAW_INT",
                "time_usec": 1000,
                "latitude_deg": "not_a_float",
                "gps_fix_type": 3,
            }
        ],
    )
    resp = client.post(
        "/api/v1/datasets/upload",
        files={"file": ("legacy_test.csv", csv_bytes, "text/csv")},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["schema_version"] == "legacy_v1"
    assert body["num_columns"] == 38
    assert body["invalid_numeric_count"] == 1
    assert any("invalid numeric" in w for w in body["validation_warnings"])


@pytest.mark.parametrize(
    "bad_header",
    [
        "received_at_utc,message_type\n",
        ",".join(list(INTEGRITY_V2_1_SCHEMA.columns) + ["extra_col"]) + "\n",
        ",".join(["received_at_utc", "received_at_utc"] + list(INTEGRITY_V2_1_SCHEMA.columns[2:])) + "\n",
        ",".join(reversed(INTEGRITY_V2_1_SCHEMA.columns)) + "\n",
    ],
)
def test_upload_rejects_invalid_headers_and_cleans_staging(
    tmp_path: Path, bad_header: str
) -> None:
    client, settings = _make_client(tmp_path)
    resp = client.post(
        "/api/v1/datasets/upload",
        files={"file": ("bad_schema.csv", bad_header.encode("utf-8"), "text/csv")},
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "SCHEMA_VALIDATION_ERROR"
    assert list((settings.upload_dir / ".staging").iterdir()) == []
    assert list((settings.upload_dir / "datasets").iterdir()) == []


def test_upload_rejects_empty_binary_and_malformed_csv_with_cleanup(tmp_path: Path) -> None:
    client, settings = _make_client(tmp_path)

    # Empty 0-byte file
    empty_resp = client.post(
        "/api/v1/datasets/upload",
        files={"file": ("empty.csv", b"", "text/csv")},
    )
    assert empty_resp.status_code == 422
    assert empty_resp.json()["error"]["code"] == "EMPTY_CSV_FILE"

    # Invalid UTF-8 binary disguised as .csv
    binary_resp = client.post(
        "/api/v1/datasets/upload",
        files={"file": ("binary.csv", b"\xff\xfe\x00\x01not_utf8", "text/csv")},
    )
    assert binary_resp.status_code == 422
    assert binary_resp.json()["error"]["code"] == "MALFORMED_CSV"

    # Valid header followed by jagged row with extra fields (would shift Pandas MultiIndex)
    valid_hdr = ",".join(INTEGRITY_V2_1_SCHEMA.columns)
    extra_fields = ",".join(["x"] * (len(INTEGRITY_V2_1_SCHEMA.columns) + 4))
    jagged_bytes = f"{valid_hdr}\n{extra_fields}\n".encode("utf-8")
    jagged_resp = client.post(
        "/api/v1/datasets/upload",
        files={"file": ("jagged.csv", jagged_bytes, "text/csv")},
    )
    assert jagged_resp.status_code == 422
    assert jagged_resp.json()["error"]["code"] == "MALFORMED_CSV"

    # Valid header followed by truncated row with too few fields
    short_bytes = f"{valid_hdr}\n2026-12-08T10:00:00Z,HEARTBEAT\n".encode("utf-8")
    short_resp = client.post(
        "/api/v1/datasets/upload",
        files={"file": ("short_row.csv", short_bytes, "text/csv")},
    )
    assert short_resp.status_code == 422
    assert short_resp.json()["error"]["code"] == "MALFORMED_CSV"

    assert list((settings.upload_dir / ".staging").iterdir()) == []
    assert list((settings.upload_dir / "datasets").iterdir()) == []


def test_upload_enforces_max_size_and_cleans_staging(tmp_path: Path) -> None:
    client, settings = _make_client(tmp_path, max_upload_bytes=512)
    oversized = _build_csv_bytes(INTEGRITY_V2_1_SCHEMA.columns, _sample_integrity_rows())
    assert len(oversized) > 512

    resp = client.post(
        "/api/v1/datasets/upload",
        files={"file": ("too_large.csv", oversized, "text/csv")},
    )
    assert resp.status_code == 413
    assert resp.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
    assert list((settings.upload_dir / ".staging").iterdir()) == []
    assert list((settings.upload_dir / "datasets").iterdir()) == []


@pytest.mark.parametrize(
    "unsafe_name",
    [
        "../../etc/passwd.csv",
        "../secret.csv",
        "subdir/flight.csv",
        "subdir\\flight.csv",
        ".hidden.csv",
        "payload.exe",
        "flight\x00.csv",
        "   ",
    ],
)
def test_upload_rejects_path_traversal_and_unsafe_filenames(
    tmp_path: Path, unsafe_name: str
) -> None:
    client, _ = _make_client(tmp_path)
    resp = client.post(
        "/api/v1/datasets/upload",
        files={"file": (unsafe_name, b"received_at_utc,message_type\n", "text/csv")},
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "INVALID_FILENAME"


def test_dataset_id_path_traversal_and_upload_dir_isolation(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    (repo_root / "data").mkdir(parents=True)
    with pytest.raises(ValueError, match="outside the repository data/"):
        BackendSettings(repo_root=repo_root, upload_dir=repo_root / "data" / "uploads")

    client, _ = _make_client(tmp_path)
    for bad_id in ("..secret", "bad..id", "bad$id", ".hidden"):
        assert client.get(f"/api/v1/datasets/{bad_id}").status_code == 400
        assert client.delete(f"/api/v1/datasets/{bad_id}").status_code == 400
        assert client.post(f"/api/v1/datasets/{bad_id}/quality").status_code == 400


def test_workspace_datasets_are_readonly_and_quality_matches_core(tmp_path: Path) -> None:
    # Point repo_root at real read-only NAVGUARD repository, upload_dir cleanly in tmp_path
    real_repo = Path(__file__).resolve().parents[2]
    settings = BackendSettings(
        repo_root=real_repo,
        upload_dir=tmp_path / "isolated_uploads",
        include_workspace_datasets=True,
    )
    client = TestClient(create_app(settings))

    listed = client.get("/api/v1/datasets").json()
    by_id = {d["dataset_id"]: d for d in listed["datasets"]}
    assert "archival_telemetry_v2" in by_id
    assert by_id["archival_telemetry_v2"]["source_kind"] == "workspace_readonly"
    assert by_id["archival_telemetry_v2"]["deletable"] is False

    # Deleting any workspace dataset is strictly forbidden (403)
    target_ws = real_repo / "data" / "telemetry_v2.csv"
    before_bytes = target_ws.read_bytes()
    del_resp = client.delete("/api/v1/datasets/archival_telemetry_v2")
    assert del_resp.status_code == 403
    assert del_resp.json()["error"]["code"] == "WORKSPACE_DATASET_READ_ONLY"
    assert target_ws.read_bytes() == before_bytes

    # Quality analysis on read-only workspace dataset matches direct Python call
    q_resp = client.post("/api/v1/datasets/archival_telemetry_v2/quality")
    assert q_resp.status_code == 200
    q_body = q_resp.json()
    direct_q = to_json_safe(analyze_telemetry_quality(load_telemetry_csv(target_ws)))
    assert q_body["dataset_summary"] == direct_q["dataset_summary"]
    assert q_body["message_distribution"] == direct_q["message_distribution"]
    assert q_body["limitations"] == direct_q["limitations"]


def test_dataset_listing_avoids_full_csv_parse_and_coalesces_concurrent_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression test: GET /api/v1/datasets must not parse 100k+ row CSVs or double-build concurrently."""
    from concurrent.futures import ThreadPoolExecutor
    import time

    from backend import storage as storage_mod
    from telemetry_analysis import evaluation as eval_mod

    real_repo = Path(__file__).resolve().parents[2]
    settings = BackendSettings(
        repo_root=real_repo,
        upload_dir=tmp_path / "isolated_uploads",
        include_workspace_datasets=True,
    )

    def _forbid_full_csv_load(*args, **kwargs):
        raise AssertionError("load_telemetry_csv must not be called during dataset listing")

    def _forbid_slow_heldout_scan(*args, **kwargs):
        raise AssertionError("_validate_heldout_normal_candidate must not run for verified protected datasets")

    monkeypatch.setattr(eval_mod, "load_telemetry_csv", _forbid_full_csv_load)
    monkeypatch.setattr(storage_mod, "_validate_heldout_normal_candidate", _forbid_slow_heldout_scan)

    app = create_app(settings)
    storage_inst = app.state.dataset_storage
    orig_discover = storage_inst._discover_workspace_datasets_fast
    discover_calls = {"count": 0}

    def _counted_discover():
        discover_calls["count"] += 1
        time.sleep(0.05)
        return orig_discover()

    monkeypatch.setattr(storage_inst, "_discover_workspace_datasets_fast", _counted_discover)

    with TestClient(app) as client:
        csv_bytes = _build_csv_bytes(INTEGRITY_V2_1_SCHEMA.columns, _sample_integrity_rows())
        up_resp = client.post(
            "/api/v1/datasets/upload",
            files={"file": ("quick_flight.csv", csv_bytes, "text/csv")},
        )
        assert up_resp.status_code == 201
        uploaded_id = up_resp.json()["dataset_id"]

        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(lambda _: client.get("/api/v1/datasets"), range(4)))

        assert all(r.status_code == 200 for r in responses)
        assert discover_calls["count"] == 1

        body = responses[0].json()
        assert body["upload_count"] == 1
        assert body["workspace_count"] >= 30
        by_id = {d["dataset_id"]: d for d in body["datasets"]}
        assert by_id[uploaded_id]["source_kind"] == "upload"
        assert by_id[uploaded_id]["deletable"] is True
        assert by_id["run02_heldout_flight"]["source_kind"] == "workspace_readonly"
        assert by_id["run02_heldout_flight"]["deletable"] is False
        assert by_id["run02_heldout_flight"]["sha256"] == eval_mod.PROTECTED_DATASET_SHA256[
            "data/baseline_normal_run02_flight_20261207_final_retry.csv"
        ]
        assert by_id["run03_heldout_flight"]["workspace_info"]["split"] == "held_out"


def test_dataset_listing_detects_tampered_protected_file_without_trusting_stale_cache(
    tmp_path: Path,
) -> None:
    """Stat-keyed SHA cache must invalidate and reject tampered held-out files."""
    repo_root = tmp_path / "repo"
    data_dir = repo_root / "data"
    data_dir.mkdir(parents=True)
    run02_csv = data_dir / "baseline_normal_run02_flight_20261207_final_retry.csv"
    run02_meta = data_dir / "baseline_normal_run02_flight_20261207_final_retry.meta.json"
    run02_csv.write_bytes(_build_csv_bytes(INTEGRITY_V2_1_SCHEMA.columns, _sample_integrity_rows()))
    run02_meta.write_text(
        json.dumps(
            {
                "status": "COMPLETED_NOMINAL",
                "condition": "normal_nominal",
                "recovery_verified": True,
                "abort_reason": None,
            }
        ),
        encoding="utf-8",
    )

    settings = BackendSettings(
        repo_root=repo_root,
        upload_dir=tmp_path / "uploads",
        include_workspace_datasets=True,
    )
    with TestClient(create_app(settings)) as client:
        resp = client.get("/api/v1/datasets")
        assert resp.status_code == 200
        by_id = {d["dataset_id"]: d for d in resp.json()["datasets"]}
        # Protected hash mismatch causes candidate rejection rather than falsely trusting file
        assert "run02_heldout_flight" not in by_id
        assert "rejected_baseline_normal_run02_flight_20261207_final_retry" in by_id

