"""Tests for NAVGUARD Phase 0 health and disabled live telemetry endpoints."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.config import BackendSettings
from backend.main import create_app
from telemetry_analysis.schema import SCHEMA_PROFILES


def test_health_endpoint_reports_actual_schemas_detectors_and_disabled_flags() -> None:
    app = create_app()
    client = TestClient(app)

    response = client.get("/api/v1/health")
    assert response.status_code == 200

    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "NAVGUARD API"
    assert body["phase"] == "phase_3b_evaluation_api"

    schema_versions = {item["version"]: item for item in body["supported_schemas"]}
    expected_versions = {profile.version: profile for profile in SCHEMA_PROFILES}
    assert set(schema_versions.keys()) == set(expected_versions.keys())
    for version, profile in expected_versions.items():
        assert schema_versions[version]["column_count"] == profile.column_count
        assert schema_versions[version]["timestamp_domains"] == dict(profile.timestamp_domains)

    detectors = body["detector_versions"]
    assert detectors["m3_4_1_navigation"]["version"] == "M3.4.1-v1"
    assert detectors["m3_4_1_navigation"]["rule_based"] is True
    assert detectors["m3_8_multisensor"]["version"] == "M3.8-v1"
    assert detectors["m3_8_multisensor"]["rule_based"] is True

    caps = body["capabilities"]
    assert caps["live_mavlink_enabled"] is False
    assert caps["csv_upload_enabled"] is True
    assert caps["csv_quality_enabled"] is True
    assert caps["csv_analysis_enabled"] is True
    assert caps["background_jobs_enabled"] is True
    assert caps["jobs_persistent"] is False
    assert caps["job_worker_count"] == 2
    assert caps["job_max_queue_size"] == 16
    assert caps["evaluation_api_enabled"] is True
    assert caps["database_enabled"] is False
    assert caps["auth_enabled"] is False
    assert "telemetry_analysis.multisensor_detector" in caps["core_modules_available"]
    assert "telemetry_analysis.evaluation" in caps["core_modules_available"]


def test_live_router_when_disabled_reports_status_and_rejects_active_ops() -> None:
    client = TestClient(create_app())

    status_resp = client.get("/api/v1/live/status")
    assert status_resp.status_code == 200
    status_body = status_resp.json()
    assert status_body["enabled"] is False
    assert status_body["read_only"] is True
    assert status_body["receiver_state"] == "stopped"
    assert status_body["connection_state"] == "DISABLED"

    for method, path in (
        ("POST", "/api/v1/live/start"),
        ("GET", "/api/v1/live/snapshot"),
        ("GET", "/api/v1/live/history"),
    ):
        resp = client.request(method, path)
        assert resp.status_code == 501
        payload = resp.json()
        assert payload["error"]["code"] == "LIVE_MAVLINK_DISABLED"
        assert payload["error"]["details"]["live_mavlink_enabled"] is False

    stop_resp = client.post("/api/v1/live/stop")
    assert stop_resp.status_code == 200
    assert stop_resp.json()["connection_state"] == "DISABLED"


def test_live_mavlink_remains_disabled_by_default_and_validates_opt_in(
    tmp_path,
) -> None:
    default_settings = BackendSettings()
    assert default_settings.live_mavlink_enabled is False
    assert default_settings.live_auto_start is False
    assert default_settings.live_connection_str == "udpin:0.0.0.0:14540"

    enabled_settings = BackendSettings(
        live_mavlink_enabled=True,
        live_session_dir=tmp_path / "live_sessions",
    )
    assert enabled_settings.live_mavlink_enabled is True
    assert enabled_settings.to_live_config().read_only is True

    with pytest.raises(ValueError, match="passive/read endpoint"):
        BackendSettings(
            live_mavlink_enabled=True,
            live_connection_str="udpout:127.0.0.1:18570",
        )

    with pytest.raises(ValueError, match="outside the repository data/ directory"):
        BackendSettings(
            live_mavlink_enabled=True,
            live_session_dir=default_settings.repo_root / "data" / "live_bad",
        )
