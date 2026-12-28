"""Tests for Phase 4B historical flight replay summary, sessions, and bounded telemetry endpoints."""

from __future__ import annotations

import csv
import io
import math
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from backend.config import BackendSettings
from backend.main import create_app
from backend.services.flight_service import ned_to_scene_euler_yxz, ned_to_scene_position
from telemetry_analysis.alignment import AlignmentConfig, align_reference_stream
from telemetry_analysis.loader import load_telemetry_csv
from telemetry_analysis.schema import INTEGRITY_V2_1_SCHEMA


def _build_csv_bytes(columns: tuple[str, ...], rows: list[dict[str, object]]) -> bytes:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(columns), extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({col: row.get(col, "") for col in columns})
    return buf.getvalue().encode("utf-8")


def _upload_csv(client: TestClient, filename: str, rows: list[dict[str, object]]) -> str:
    payload = _build_csv_bytes(INTEGRITY_V2_1_SCHEMA.columns, rows)
    resp = client.post(
        "/api/v1/datasets/upload",
        files={"file": (filename, payload, "text/csv")},
    )
    assert resp.status_code == 201
    return str(resp.json()["dataset_id"])


def _make_app_client(tmp_path: Path, *, include_workspace: bool = False) -> TestClient:
    repo_root = (
        Path(__file__).resolve().parents[2]
        if include_workspace
        else (tmp_path / "empty_repo")
    )
    if not include_workspace:
        (repo_root / "data").mkdir(parents=True, exist_ok=True)
    settings = BackendSettings(
        repo_root=repo_root,
        upload_dir=tmp_path / "uploads",
        include_workspace_datasets=include_workspace,
    )
    return TestClient(create_app(settings))


def _sample_multi_session_rows() -> list[dict[str, object]]:
    # Session 0: two LOCAL_POSITION_NED points separated by 1.0s with Attitude + GPOS + GPS
    # Session 1: after > 5.0s host gap (+7.0s)
    # Session 2: clock inversion (timestamp decreases vs Session 1)
    return [
        # Session 0
        {
            "received_at_utc": "2026-12-08T10:00:01.000000+00:00",
            "received_mono_ns": 1_000_000_000,
            "message_type": "ATTITUDE",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 1000,
            "roll_rad": 0.1,
            "pitch_rad": 0.05,
            "yaw_rad": 1.5707963267948966,
        },
        {
            "received_at_utc": "2026-12-08T10:00:01.005000+00:00",
            "received_mono_ns": 1_005_000_000,
            "message_type": "GLOBAL_POSITION_INT",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 1005,
            "gpos_latitude_deg": 47.397742,
            "gpos_longitude_deg": 8.545594,
            "gpos_altitude_m": 490.0,
            "gpos_relative_altitude_m": 2.0,
            "gpos_velocity_x_mps": 3.0,
            "gpos_velocity_y_mps": 4.0,
            "gpos_velocity_z_mps": -1.0,
        },
        {
            "received_at_utc": "2026-12-08T10:00:01.010000+00:00",
            "received_mono_ns": 1_010_000_000,
            "message_type": "GPS_RAW_INT",
            "src_system": 1,
            "src_component": 1,
            "time_usec": 1010000,
            "time_usec_domain": "boot_us",
            "gps_fix_type": 3,
            "gps_position_valid": True,
            "satellites_visible": 11,
            "gps_latitude_deg": 47.397742,
            "gps_longitude_deg": 8.545594,
        },
        {
            "received_at_utc": "2026-12-08T10:00:01.020000+00:00",
            "received_mono_ns": 1_020_000_000,
            "message_type": "LOCAL_POSITION_NED",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 1020,
            "position_x_m": 0.0,
            "position_y_m": 0.0,
            "position_z_m": -2.0,
            "local_velocity_x_mps": 3.0,
            "local_velocity_y_mps": 4.0,
            "local_velocity_z_mps": -1.5,
        },
        {
            "received_at_utc": "2026-12-08T10:00:02.020000+00:00",
            "received_mono_ns": 2_020_000_000,
            "message_type": "ATTITUDE",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 2020,
            "roll_rad": -0.2,
            "pitch_rad": 0.1,
            "yaw_rad": 0.0,
        },
        {
            "received_at_utc": "2026-12-08T10:00:02.030000+00:00",
            "received_mono_ns": 2_030_000_000,
            "message_type": "LOCAL_POSITION_NED",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 2030,
            "position_x_m": 3.0,
            "position_y_m": 4.0,
            "position_z_m": -2.0,
            "local_velocity_x_mps": 0.0,
            "local_velocity_y_mps": 0.0,
            "local_velocity_z_mps": 0.0,
        },
        # Session 1 (> 5s gap: 2_030_000_000 -> 9_000_000_000)
        {
            "received_at_utc": "2026-12-08T10:00:09.000000+00:00",
            "received_mono_ns": 9_000_000_000,
            "message_type": "LOCAL_POSITION_NED",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 9000,
            "position_x_m": 100.0,
            "position_y_m": 0.0,
            "position_z_m": -10.0,
            "local_velocity_x_mps": 1.0,
            "local_velocity_y_mps": 0.0,
            "local_velocity_z_mps": 0.0,
        },
        {
            "received_at_utc": "2026-12-08T10:00:09.500000+00:00",
            "received_mono_ns": 9_500_000_000,
            "message_type": "LOCAL_POSITION_NED",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 9500,
            "position_x_m": 106.0,
            "position_y_m": 8.0,
            "position_z_m": -10.0,
            "local_velocity_x_mps": 2.0,
            "local_velocity_y_mps": 0.0,
            "local_velocity_z_mps": 0.0,
        },
        # Session 2 (clock inversion: 9_500_000_000 -> 500_000_000)
        {
            "received_at_utc": "2026-12-08T10:00:00.500000+00:00",
            "received_mono_ns": 500_000_000,
            "message_type": "LOCAL_POSITION_NED",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 500,
            "position_x_m": 1.0,
            "position_y_m": 1.0,
            "position_z_m": -1.0,
        },
    ]


def test_coordinate_transformation_conventions() -> None:
    # NED (N=10, E=20, D=-5) -> Scene (+E=20, -D=5, -N=-10)
    pos = ned_to_scene_position(10.0, 20.0, -5.0)
    assert pos == (20.0, 5.0, -10.0)
    # Missing / non-finite values stay None and are never fabricated as zero
    assert ned_to_scene_position(None, 20.0, -5.0) is None
    assert ned_to_scene_position(float("nan"), 0.0, 0.0) is None

    # Euler (roll=0.1, pitch=0.2, yaw=1.5) -> YXZ (pitch=0.2, -yaw=-1.5, -roll=-0.1)
    rot = ned_to_scene_euler_yxz(0.1, 0.2, 1.5)
    assert rot == (0.2, -1.5, -0.1)
    assert ned_to_scene_euler_yxz(0.1, None, 1.5) is None


def test_flight_summary_sessions_bounded_telemetry_and_boundaries(tmp_path: Path) -> None:
    with _make_app_client(tmp_path) as client:
        dataset_id = _upload_csv(client, "multi_sess.csv", _sample_multi_session_rows())

        # 1. Summary
        sum_resp = client.get(f"/api/v1/datasets/{dataset_id}/flight/summary")
        assert sum_resp.status_code == 200
        summary = sum_resp.json()
        assert summary["replay_label"] == "HISTORICAL TELEMETRY REPLAY"
        assert summary["live_mavlink_enabled"] is False
        assert summary["replay_available"] is True
        assert summary["replay_status"] == "full"
        assert summary["position_available"] is True
        assert summary["orientation_available"] is True
        assert summary["global_position_available"] is True
        assert summary["gps_available"] is True
        assert summary["horizontal_residual_available"] is True
        assert summary["session_count"] == 3
        assert summary["aligned_sample_count"] == 5
        # Trajectory lengths: session 0 = hypot(3, 4) = 5.0m, session 1 = hypot(6, 8) = 10.0m; NEVER bridges across gaps/inversions!
        assert summary["summary_metrics"]["trajectory_length_m"] == pytest.approx(15.0)
        assert summary["summary_metrics"]["max_altitude_m"] == pytest.approx(10.0)
        assert summary["summary_metrics"]["min_altitude_m"] == pytest.approx(1.0)
        assert summary["summary_metrics"]["max_speed_mps"] == pytest.approx(5.0)

        # 2. Sessions
        sess_resp = client.get(f"/api/v1/datasets/{dataset_id}/flight/sessions")
        assert sess_resp.status_code == 200
        sess_body = sess_resp.json()
        assert sess_body["session_count"] == 3
        sessions = sess_body["sessions"]
        assert [s["boundary_reason"] for s in sessions] == [
            "initial_session",
            "host_gap_exceeded",
            "clock_inversion",
        ]
        assert sessions[0]["trajectory_length_m"] == pytest.approx(5.0)
        assert sessions[1]["trajectory_length_m"] == pytest.approx(10.0)
        assert sessions[2]["trajectory_length_m"] is None

        # 3. Bounded telemetry retrieval & pagination inside session 0
        page1 = client.get(
            f"/api/v1/datasets/{dataset_id}/flight/telemetry?session_id=0&offset=0&limit=1"
        )
        assert page1.status_code == 200
        p1_body = page1.json()
        assert p1_body["session_id"] == 0
        assert p1_body["total_session_samples"] == 2
        assert p1_body["returned_count"] == 1
        assert p1_body["has_more"] is True
        assert p1_body["next_offset"] == 1
        sample0 = p1_body["samples"][0]
        assert sample0["north_m"] == pytest.approx(0.0)
        assert sample0["east_m"] == pytest.approx(0.0)
        assert sample0["down_m"] == pytest.approx(-2.0)
        assert sample0["altitude_m"] == pytest.approx(2.0)
        assert sample0["roll_rad"] == pytest.approx(0.1)
        assert sample0["yaw_rad"] == pytest.approx(math.pi / 2)
        assert sample0["ground_speed_mps"] == pytest.approx(5.0)
        assert sample0["vertical_speed_mps"] == pytest.approx(1.5)
        assert sample0["gps_fix_type"] == 3
        assert sample0["satellites_visible"] == 11
        assert sample0["horizontal_residual_m"] == pytest.approx(0.0)

        page2 = client.get(
            f"/api/v1/datasets/{dataset_id}/flight/telemetry?session_id=0&offset=1&limit=1"
        )
        assert page2.status_code == 200
        p2_body = page2.json()
        assert p2_body["has_more"] is False
        assert p2_body["next_offset"] is None
        assert p2_body["samples"][0]["relative_time_s"] == pytest.approx(1.01)

        # 4. Field projection and bounded time-range filter
        proj = client.get(
            f"/api/v1/datasets/{dataset_id}/flight/telemetry"
            "?session_id=1&fields=north_m,east_m,altitude_m&start_time_ns=9200000000"
        )
        assert proj.status_code == 200
        proj_body = proj.json()
        assert proj_body["filtered_sample_count"] == 1
        s_proj = proj_body["samples"][0]
        assert s_proj["north_m"] == pytest.approx(106.0)
        assert s_proj["ground_speed_mps"] is None

        # Verify session 2 did NOT receive stale ATTITUDE from earlier session
        s2_resp = client.get(f"/api/v1/datasets/{dataset_id}/flight/telemetry?session_id=2")
        assert s2_resp.status_code == 200
        s2_sample = s2_resp.json()["samples"][0]
        assert s2_sample["roll_rad"] is None
        assert s2_sample["pitch_rad"] is None
        assert s2_sample["yaw_rad"] is None


def test_missing_fields_empty_dataset_and_error_validation(tmp_path: Path) -> None:
    with _make_app_client(tmp_path) as client:
        # Empty dataset
        empty_id = _upload_csv(client, "empty.csv", [])
        empty_sum = client.get(f"/api/v1/datasets/{empty_id}/flight/summary").json()
        assert empty_sum["replay_available"] is False
        assert empty_sum["replay_status"] == "unavailable"
        assert empty_sum["session_count"] == 0
        assert client.get(f"/api/v1/datasets/{empty_id}/flight/sessions").json()["sessions"] == []
        assert client.get(f"/api/v1/datasets/{empty_id}/flight/telemetry").json()["samples"] == []

        # Partial telemetry: LOCAL_POSITION_NED present without ATTITUDE or GPS
        pos_only_id = _upload_csv(
            client,
            "pos_only.csv",
            [
                {
                    "received_mono_ns": 1_000_000_000,
                    "message_type": "LOCAL_POSITION_NED",
                    "src_system": 1,
                    "src_component": 1,
                    "position_x_m": 1.0,
                    "position_y_m": 2.0,
                    "position_z_m": -3.0,
                }
            ],
        )
        part_sum = client.get(f"/api/v1/datasets/{pos_only_id}/flight/summary").json()
        assert part_sum["replay_available"] is True
        assert part_sum["replay_status"] == "partial"
        assert part_sum["position_available"] is True
        assert part_sum["orientation_available"] is False
        assert "roll_rad" in part_sum["unavailable_fields"]
        part_tel = client.get(f"/api/v1/datasets/{pos_only_id}/flight/telemetry").json()["samples"][0]
        assert part_tel["altitude_m"] == pytest.approx(3.0)
        assert part_tel["roll_rad"] is None
        assert part_tel["latitude_deg"] is None
        assert part_tel["gps_fix_type"] is None

        # Error checks: invalid ID, unknown ID, unknown session, invalid fields, out-of-range limit, bad time range
        assert client.get("/api/v1/datasets/bad..id/flight/summary").status_code == 400
        assert client.get("/api/v1/datasets/does_not_exist/flight/summary").status_code == 404
        assert client.get(f"/api/v1/datasets/{pos_only_id}/flight/telemetry?session_id=99").status_code == 404
        assert client.get(f"/api/v1/datasets/{pos_only_id}/flight/telemetry?fields=bogus").status_code == 422
        assert client.get(f"/api/v1/datasets/{pos_only_id}/flight/telemetry?limit=5001").status_code == 422
        assert (
            client.get(
                f"/api/v1/datasets/{pos_only_id}/flight/telemetry?start_time_ns=500&end_time_ns=100"
            ).status_code
            == 422
        )


def test_flight_replay_matches_core_align_reference_stream_parity(tmp_path: Path) -> None:
    """Confirm alignment parity on real workspace dataset telemetry_v2 against core alignment.py."""
    with _make_app_client(tmp_path, include_workspace=True) as client:
        repo_root = Path(__file__).resolve().parents[2]
        core_ds = load_telemetry_csv(repo_root / "data/telemetry_v2.csv")
        core_aligned = align_reference_stream(
            core_ds,
            "LOCAL_POSITION_NED",
            ("ATTITUDE", "GLOBAL_POSITION_INT", "GPS_RAW_INT"),
            AlignmentConfig(require_valid_gps_fix=False),
        ).aligned_frame

        resp = client.get("/api/v1/datasets/archival_telemetry_v2/flight/telemetry?limit=500")
        assert resp.status_code == 200
        samples = resp.json()["samples"]
        assert len(samples) == len(core_aligned)

        for idx, sample in enumerate(samples):
            assert sample["timestamp_ns"] == int(core_aligned["alignment_clock_ns"].iloc[idx])
            assert sample["session_id"] == int(core_aligned["alignment_session_id"].iloc[idx])
            assert sample["north_m"] == pytest.approx(float(core_aligned["ref_position_x_m"].iloc[idx]))
            assert sample["east_m"] == pytest.approx(float(core_aligned["ref_position_y_m"].iloc[idx]))
            assert sample["down_m"] == pytest.approx(float(core_aligned["ref_position_z_m"].iloc[idx]))
            assert sample["roll_rad"] == pytest.approx(float(core_aligned["attitude__roll_rad"].iloc[idx]))
            assert sample["pitch_rad"] == pytest.approx(float(core_aligned["attitude__pitch_rad"].iloc[idx]))
            assert sample["yaw_rad"] == pytest.approx(float(core_aligned["attitude__yaw_rad"].iloc[idx]))
