"""Tests for CORS policy and centralized structured exception handling."""

from __future__ import annotations

from pathlib import Path

from fastapi import Query
from fastapi.testclient import TestClient
import pytest

from backend.config import DEFAULT_CORS_ORIGINS, load_settings_from_env
from backend.main import create_app
from telemetry_analysis.alignment import AlignmentError
from telemetry_analysis.anomaly_detector import AnomalyDetectionError
from telemetry_analysis.baseline_analyzer import BaselineAnalysisError
from telemetry_analysis.evaluation import EvaluationError
from telemetry_analysis.multisensor_detector import MultiSensorDetectionError
from telemetry_analysis.navigation_features import NavigationFeatureError
from telemetry_analysis.schema import SchemaValidationError


@pytest.mark.parametrize("origin", ["http://localhost:5173", "http://127.0.0.1:5173"])
def test_cors_allows_configured_vite_dev_origins(origin: str) -> None:
    client = TestClient(create_app())

    preflight = client.options(
        "/api/v1/health",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Content-Type",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers.get("access-control-allow-origin") == origin

    get_resp = client.get("/api/v1/health", headers={"Origin": origin})
    assert get_resp.status_code == 200
    assert get_resp.headers.get("access-control-allow-origin") == origin


def test_cors_blocks_unlisted_origin() -> None:
    client = TestClient(create_app())
    resp = client.get("/api/v1/health", headers={"Origin": "http://untrusted.example.com"})
    assert resp.status_code == 200
    assert "access-control-allow-origin" not in resp.headers


def test_load_settings_from_env_cors_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NAVGUARD_CORS_ORIGINS", raising=False)
    assert load_settings_from_env().cors_origins == DEFAULT_CORS_ORIGINS

    monkeypatch.setenv("NAVGUARD_CORS_ORIGINS", "http://localhost:3000, http://127.0.0.1:4173")
    assert load_settings_from_env().cors_origins == (
        "http://localhost:3000",
        "http://127.0.0.1:4173",
    )


def test_structured_exception_handlers_map_domain_and_http_errors() -> None:
    app = create_app()

    @app.get("/_test/schema-err")
    def _schema_err() -> None:
        raise SchemaValidationError(
            "Invalid header",
            path=Path("/tmp/bad.csv"),
            header=["a", "a"],
            missing_columns=["gps_fix_type"],
            unexpected_columns=["extra_col"],
            duplicate_columns=["a"],
        )

    @app.get("/_test/align-err")
    def _align_err() -> None:
        raise AlignmentError("Clock mismatch")

    @app.get("/_test/nav-err")
    def _nav_err() -> None:
        raise NavigationFeatureError("Invalid nav threshold")

    @app.get("/_test/anom-err")
    def _anom_err() -> None:
        raise AnomalyDetectionError("Invalid anomaly config")

    @app.get("/_test/ms-err")
    def _ms_err() -> None:
        raise MultiSensorDetectionError("Detector failure")

    @app.get("/_test/base-err")
    def _base_err() -> None:
        raise BaselineAnalysisError("Invalid baseline criteria")

    @app.get("/_test/eval-hash-err")
    def _eval_hash_err() -> None:
        raise EvaluationError("SHA-256 mismatch for data/run01.csv")

    @app.get("/_test/eval-cfg-err")
    def _eval_cfg_err() -> None:
        raise EvaluationError("Unsupported confidence_level")

    @app.get("/_test/missing-file")
    def _missing_file() -> None:
        raise FileNotFoundError("Dataset not found")

    @app.get("/_test/validated-query")
    def _validated_query(limit: int = Query(ge=1)) -> dict[str, int]:
        return {"limit": limit}

    @app.get("/_test/unhandled")
    def _unhandled() -> None:
        raise RuntimeError("sensitive internal detail")

    client = TestClient(app, raise_server_exceptions=False)

    r_schema = client.get("/_test/schema-err")
    assert r_schema.status_code == 422
    assert r_schema.json()["error"]["code"] == "SCHEMA_VALIDATION_ERROR"
    assert r_schema.json()["error"]["details"]["path"] == "/tmp/bad.csv"
    assert r_schema.json()["error"]["details"]["missing_columns"] == ["gps_fix_type"]

    assert client.get("/_test/align-err").json()["error"]["code"] == "ALIGNMENT_ERROR"
    assert client.get("/_test/nav-err").json()["error"]["code"] == "NAVIGATION_FEATURE_ERROR"
    assert client.get("/_test/anom-err").json()["error"]["code"] == "ANOMALY_DETECTION_ERROR"
    assert client.get("/_test/ms-err").json()["error"]["code"] == "MULTISENSOR_DETECTION_ERROR"
    assert client.get("/_test/base-err").json()["error"]["code"] == "BASELINE_ANALYSIS_ERROR"

    r_hash = client.get("/_test/eval-hash-err")
    assert r_hash.status_code == 409
    assert r_hash.json()["error"]["code"] == "PROTECTED_DATASET_INTEGRITY_ERROR"

    r_eval = client.get("/_test/eval-cfg-err")
    assert r_eval.status_code == 422
    assert r_eval.json()["error"]["code"] == "EVALUATION_ERROR"

    r_file = client.get("/_test/missing-file")
    assert r_file.status_code == 404
    assert r_file.json()["error"]["code"] == "RESOURCE_NOT_FOUND"

    r_404 = client.get("/api/v1/does-not-exist")
    assert r_404.status_code == 404
    assert r_404.json()["error"]["code"] == "HTTP_404"

    r_req = client.get("/_test/validated-query?limit=0")
    assert r_req.status_code == 422
    assert r_req.json()["error"]["code"] == "REQUEST_VALIDATION_ERROR"
    assert len(r_req.json()["error"]["details"]["errors"]) >= 1

    r_500 = client.get("/_test/unhandled")
    assert r_500.status_code == 500
    assert r_500.json()["error"]["code"] == "INTERNAL_SERVER_ERROR"
    assert "sensitive internal detail" not in r_500.text
