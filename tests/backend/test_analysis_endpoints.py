"""Integration and parity tests for Phase 2 navigation, anomaly, multisensor, and diagnostic endpoints."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from backend.config import BackendSettings
from backend.main import create_app
from backend.serialization import to_json_safe
from backend.services import analysis_service
from telemetry_analysis.anomaly_detector import (
    detect_navigation_anomalies,
)
from telemetry_analysis.evaluation import PROTECTED_DATASET_SHA256, compute_sha256
from telemetry_analysis.loader import load_telemetry_csv
from telemetry_analysis.multisensor_detector import (
    analyze_multisensor_navigation,
    build_diagnostic_report,
)
from telemetry_analysis.navigation_features import extract_gps_consistency_features
from telemetry_analysis.schema import INTEGRITY_V2_1_SCHEMA


def _build_csv_bytes(columns: tuple[str, ...], rows: list[dict[str, object]]) -> bytes:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(columns), extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({col: row.get(col, "") for col in columns})
    return buf.getvalue().encode("utf-8")


def _synthetic_gps_divergence_rows() -> list[dict[str, object]]:
    """Create a minimal integrity_v2.1 flight window with a sustained GPS +25 m East offset."""
    rows: list[dict[str, object]] = []
    base_ns = 10_000_000_000
    for step in range(12):
        t_ns = base_ns + step * 100_000_000  # 10 Hz steps
        t_us = 1_733_652_000_000_000 + step * 100_000
        t_boot_ms = 20_000 + step * 100
        utc = f"2026-12-08T10:00:{step // 10:02d}.{(step % 10) * 100_000:06d}+00:00"
        lat = 47.397742
        gpos_lon = 8.545594
        gps_lon = gpos_lon + (0.00033 if step >= 4 else 0.0)  # ~25 m East at lat 47.4

        rows.append(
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
            }
        )
        rows.append(
            {
                "received_at_utc": utc,
                "received_mono_ns": t_ns + 5_000_000,
                "message_type": "SYS_STATUS",
                "src_system": 1,
                "src_component": 1,
                "sys_sensors_present": 63,
                "sys_sensors_enabled": 63,
                "sys_sensors_health": 63,
            }
        )
        rows.append(
            {
                "received_at_utc": utc,
                "received_mono_ns": t_ns + 10_000_000,
                "message_type": "ESTIMATOR_STATUS",
                "src_system": 1,
                "src_component": 1,
                "time_usec": t_boot_ms * 1000,
                "time_usec_domain": "boot_us",
                "est_flags": 959,
                "est_vel_ratio": 0.05,
                "est_pos_horiz_ratio": 0.04,
                "est_pos_vert_ratio": 0.03,
                "est_mag_ratio": 0.02,
                "est_hagl_ratio": 0.01,
                "est_tas_ratio": 0.0,
                "est_pos_horiz_accuracy_m": 0.3,
                "est_pos_vert_accuracy_m": 0.4,
            }
        )
        rows.append(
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
            }
        )
        rows.append(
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
            }
        )
    return rows


def _make_isolated_client(tmp_path: Path) -> tuple[TestClient, BackendSettings]:
    repo_root = tmp_path / "repo"
    (repo_root / "data").mkdir(parents=True, exist_ok=True)
    settings = BackendSettings(
        repo_root=repo_root,
        upload_dir=tmp_path / "uploads",
        include_workspace_datasets=False,
    )
    return TestClient(create_app(settings)), settings


@pytest.fixture(scope="module")
def workspace_client(tmp_path_factory: pytest.TempPathFactory) -> TestClient:
    real_repo = Path(__file__).resolve().parents[2]
    settings = BackendSettings(
        repo_root=real_repo,
        upload_dir=tmp_path_factory.mktemp("real_ws_uploads"),
        include_workspace_datasets=True,
    )
    return TestClient(create_app(settings))


def test_phase2_endpoints_match_direct_core_calls_on_uploaded_csv(tmp_path: Path) -> None:
    client, _ = _make_isolated_client(tmp_path)
    csv_bytes = _build_csv_bytes(INTEGRITY_V2_1_SCHEMA.columns, _synthetic_gps_divergence_rows())
    up = client.post(
        "/api/v1/datasets/upload",
        files={"file": ("gps_div.csv", csv_bytes, "text/csv")},
    )
    assert up.status_code == 201
    dataset_id = up.json()["dataset_id"]

    ref_csv = tmp_path / "ref.csv"
    ref_csv.write_bytes(csv_bytes)
    ds = load_telemetry_csv(ref_csv)

    direct_nav = extract_gps_consistency_features(ds)
    direct_anom = detect_navigation_anomalies(direct_nav)
    direct_ms = analyze_multisensor_navigation(ds)
    direct_report = to_json_safe(build_diagnostic_report(direct_ms))

    # 1. Navigation consistency endpoint + bounded series preview
    nav_resp = client.post(
        f"/api/v1/datasets/{dataset_id}/navigation",
        json={"include_series_preview": True, "series_offset": 2, "series_limit": 4},
    )
    assert nav_resp.status_code == 200
    nav_body = nav_resp.json()
    assert nav_body["summary"] == to_json_safe(direct_nav.summary)
    assert nav_body["alignment_diagnostics"] == to_json_safe(
        direct_nav.alignment_result.diagnostics
    )
    assert nav_body["limitations"] == list(direct_nav.limitations)
    assert nav_body["series_total_rows"] == len(direct_nav.features_frame)
    assert len(nav_body["series_rows"]) == 4

    # 2. M3.4.1 anomaly detection endpoint
    anom_resp = client.post(f"/api/v1/datasets/{dataset_id}/anomalies")
    assert anom_resp.status_code == 200
    anom_body = anom_resp.json()
    direct_anom_dict = to_json_safe(direct_anom.to_dict())
    assert anom_body["detector_version"] == "M3.4.1-v1"
    assert any(ev["category"] == "gps_fused_position_divergence" for ev in anom_body["events"])
    assert anom_body["events"] == direct_anom_dict["events"]
    assert anom_body["summary"] == direct_anom_dict["summary"]
    assert anom_body["limitations"] == direct_anom_dict["limitations"]
    assert anom_body["navigation_feature_summary"] == to_json_safe(direct_nav.summary)

    # 3. M3.8 multi-sensor detection endpoint
    ms_resp = client.post(f"/api/v1/datasets/{dataset_id}/multisensor")
    assert ms_resp.status_code == 200
    ms_body = ms_resp.json()
    direct_ms_dict = to_json_safe(direct_ms.to_dict())
    assert ms_body["detector_version"] == "M3.8-v1"
    assert ms_body["events"] == direct_ms_dict["events"]
    assert ms_body["correlated_diagnostics"] == direct_ms_dict["correlated_diagnostics"]
    assert ms_body["summary"] == direct_ms_dict["summary"]
    assert ms_body["limitations"] == direct_ms_dict["limitations"]
    assert "HIGHRES_IMU" in ms_body["missing_message_streams"]
    assert "ATTITUDE" in ms_body["missing_message_streams"]
    assert ms_body["sensor_availability"] != {}

    # 4. M3.8 diagnostic report endpoint + explainability/caveat invariants
    diag_resp = client.post(f"/api/v1/datasets/{dataset_id}/diagnostics")
    assert diag_resp.status_code == 200
    diag_body = diag_resp.json()
    assert diag_body["report_type"] == direct_report["report_type"]
    assert diag_body["overall_status"] == direct_report["overall_status"]
    assert diag_body["highest_severity"] == direct_report["highest_severity"]
    assert diag_body["counts"] == direct_report["counts"]
    assert diag_body["diagnostics"] == direct_report["diagnostics"]
    assert diag_body["events"] == direct_report["events"]
    assert diag_body["limitations"] == direct_report["limitations"]
    assert diag_body["multisensor_feature_summary"] == ms_body["multisensor_feature_summary"]

    # Ensure zero confidence percentages invented & no false spoofing proof claims
    encoded = json.dumps(diag_body)
    assert "confidence_score" not in encoded
    assert "confidence_pct" not in encoded
    assert any("spoofing" in lim.lower() for lim in diag_body["limitations"])


def test_single_pass_execution_avoids_redundant_recomputation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = _make_isolated_client(tmp_path)
    csv_bytes = _build_csv_bytes(INTEGRITY_V2_1_SCHEMA.columns, _synthetic_gps_divergence_rows())
    dataset_id = client.post(
        "/api/v1/datasets/upload",
        files={"file": ("single_pass.csv", csv_bytes, "text/csv")},
    ).json()["dataset_id"]

    calls = {"nav": 0, "ms_feat": 0, "anom": 0, "ms_det": 0}
    orig_nav = analysis_service.extract_gps_consistency_features
    orig_ms_feat = analysis_service.extract_multisensor_features
    orig_anom = analysis_service.detect_navigation_anomalies
    orig_ms_det = analysis_service.detect_multisensor_anomalies

    def _spy_nav(*args, **kwargs):
        calls["nav"] += 1
        return orig_nav(*args, **kwargs)

    def _spy_ms_feat(*args, **kwargs):
        calls["ms_feat"] += 1
        return orig_ms_feat(*args, **kwargs)

    def _spy_anom(*args, **kwargs):
        calls["anom"] += 1
        return orig_anom(*args, **kwargs)

    def _spy_ms_det(*args, **kwargs):
        calls["ms_det"] += 1
        return orig_ms_det(*args, **kwargs)

    monkeypatch.setattr(analysis_service, "extract_gps_consistency_features", _spy_nav)
    monkeypatch.setattr(analysis_service, "extract_multisensor_features", _spy_ms_feat)
    monkeypatch.setattr(analysis_service, "detect_navigation_anomalies", _spy_anom)
    monkeypatch.setattr(analysis_service, "detect_multisensor_anomalies", _spy_ms_det)

    assert client.post(f"/api/v1/datasets/{dataset_id}/anomalies").status_code == 200
    assert calls == {"nav": 1, "ms_feat": 0, "anom": 1, "ms_det": 0}

    assert client.post(f"/api/v1/datasets/{dataset_id}/diagnostics").status_code == 200
    assert calls == {"nav": 2, "ms_feat": 1, "anom": 2, "ms_det": 1}


def test_phase2_config_overrides_and_validation_errors(tmp_path: Path) -> None:
    client, _ = _make_isolated_client(tmp_path)
    csv_bytes = _build_csv_bytes(INTEGRITY_V2_1_SCHEMA.columns, _synthetic_gps_divergence_rows())
    dataset_id = client.post(
        "/api/v1/datasets/upload",
        files={"file": ("cfg_test.csv", csv_bytes, "text/csv")},
    ).json()["dataset_id"]

    # Raise horizontal residual threshold above +25 m divergence -> divergence events cleared
    anom_resp = client.post(
        f"/api/v1/datasets/{dataset_id}/anomalies",
        json={"feature_config": {"residual_consistency_threshold_m": 40.0}},
    )
    assert anom_resp.status_code == 200
    assert [
        ev
        for ev in anom_resp.json()["events"]
        if ev["category"] == "gps_fused_position_divergence"
    ] == []

    # Also raise host residual rate threshold -> zero events remaining
    anom_both_resp = client.post(
        f"/api/v1/datasets/{dataset_id}/anomalies",
        json={
            "feature_config": {"residual_consistency_threshold_m": 40.0},
            "anomaly_config": {"max_abs_host_residual_rate_mps": 500.0},
        },
    )
    assert anom_both_resp.status_code == 200
    assert anom_both_resp.json()["events"] == []

    # Invalid domain threshold -> 422 from underlying dataclass validation
    bad_domain = client.post(
        f"/api/v1/datasets/{dataset_id}/navigation",
        json={"config": {"residual_consistency_threshold_m": -1.0}},
    )
    assert bad_domain.status_code == 422
    assert bad_domain.json()["error"]["code"] == "NAVIGATION_FEATURE_ERROR"

    # Unknown threshold key -> 422 from Pydantic extra='forbid'
    bad_key = client.post(
        f"/api/v1/datasets/{dataset_id}/multisensor",
        json={"detector_config": {"nonexistent_threshold": 1.0}},
    )
    assert bad_key.status_code == 422
    assert bad_key.json()["error"]["code"] == "REQUEST_VALIDATION_ERROR"

    # Missing & traversal IDs
    assert client.post("/api/v1/datasets/does_not_exist/diagnostics").status_code == 404
    assert client.post("/api/v1/datasets/..bad/multisensor").status_code == 400


@pytest.mark.parametrize(
    "workspace_id",
    ["run01_normal_flight", "run02_heldout_flight", "run03_heldout_flight"],
)
def test_nominal_run01_run02_run03_zero_false_positives_and_immutability(
    workspace_client: TestClient, workspace_id: str
) -> None:
    nav_resp = workspace_client.post(f"/api/v1/datasets/{workspace_id}/navigation")
    assert nav_resp.status_code == 200
    assert nav_resp.json()["summary"]["consistency_indicator_counts"].get("divergent", 0) == 0

    anom_resp = workspace_client.post(f"/api/v1/datasets/{workspace_id}/anomalies")
    assert anom_resp.status_code == 200
    assert anom_resp.json()["events"] == []

    diag_resp = workspace_client.post(f"/api/v1/datasets/{workspace_id}/diagnostics")
    assert diag_resp.status_code == 200
    diag = diag_resp.json()
    assert diag["overall_status"] == "nominal"
    assert diag["counts"]["non_quality_diagnostics"] == 0
    assert diag["missing_message_streams"] == []


@pytest.mark.parametrize(
    ("workspace_id", "expected_m341_nonzero", "expected_m38_status", "expected_signal"),
    [
        ("stage_a_A", True, "anomaly_detected", "gps"),
        ("stage_a_F", False, "anomaly_detected", "imu_accel"),
        ("stage_b_gps_wrong", True, "anomaly_detected", "gps"),
    ],
)
def test_fault_injection_datasets_and_protected_hashes_preserved(
    workspace_client: TestClient,
    workspace_id: str,
    expected_m341_nonzero: bool,
    expected_m38_status: str,
    expected_signal: str,
) -> None:
    real_repo = Path(__file__).resolve().parents[2]

    anom_resp = workspace_client.post(f"/api/v1/datasets/{workspace_id}/anomalies")
    assert anom_resp.status_code == 200
    anom_events = anom_resp.json()["events"]
    assert (len(anom_events) > 0) is expected_m341_nonzero

    ms_resp = workspace_client.post(f"/api/v1/datasets/{workspace_id}/multisensor")
    assert ms_resp.status_code == 200
    ms_body = ms_resp.json()
    assert ms_body["summary"]["overall_status"] == expected_m38_status

    diag_resp = workspace_client.post(f"/api/v1/datasets/{workspace_id}/diagnostics")
    assert diag_resp.status_code == 200
    diag_body = diag_resp.json()
    assert diag_body["overall_status"] == expected_m38_status
    non_quality = [
        d
        for d in diag_body["diagnostics"]
        if d["correlation_type"] not in ("telemetry_quality_issue", "insufficient_evidence")
    ]
    assert len(non_quality) >= 1
    assert any(expected_signal in d["contributing_signals"] for d in non_quality)

    if workspace_id == "stage_b_gps_wrong":
        assert any(d["includes_estimator_evidence"] is True for d in non_quality)
        assert all(d["independent_physical_sensor_count"] == 1 for d in non_quality)

    # Protected datasets remain untouched on disk
    for rel_path, expected_sha in PROTECTED_DATASET_SHA256.items():
        assert compute_sha256(real_repo / rel_path) == expected_sha
