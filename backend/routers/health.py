"""Health and capability reporting endpoint for the NAVGUARD backend."""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from backend.config import BackendSettings
from telemetry_analysis.evaluation import EvaluationConfig
from telemetry_analysis.schema import SCHEMA_PROFILES

router = APIRouter(tags=["health"])


class SchemaVersionInfo(BaseModel):
    """Metadata describing a supported telemetry CSV schema profile."""

    version: str
    description: str
    column_count: int
    timestamp_domains: dict[str, str]


class DetectorVersionInfo(BaseModel):
    """Metadata describing an implemented rule-based detector engine."""

    version: str
    module: str
    rule_based: bool
    status: str


class BackendCapabilities(BaseModel):
    """Truthful runtime capability flags for the active backend phase."""

    live_mavlink_enabled: bool
    csv_upload_enabled: bool
    csv_quality_enabled: bool
    csv_analysis_enabled: bool
    background_jobs_enabled: bool
    jobs_persistent: bool
    job_worker_count: int
    job_max_queue_size: int
    evaluation_api_enabled: bool
    database_enabled: bool
    auth_enabled: bool
    max_upload_bytes: int
    core_modules_available: list[str]


class HealthResponse(BaseModel):
    """Response model for GET /api/v1/health."""

    status: str
    service: str
    version: str
    phase: str
    supported_schemas: list[SchemaVersionInfo]
    detector_versions: dict[str, DetectorVersionInfo]
    capabilities: BackendCapabilities


_IMPLEMENTED_CORE_MODULES: tuple[str, ...] = (
    "telemetry_analysis.schema",
    "telemetry_analysis.loader",
    "telemetry_analysis.applicability",
    "telemetry_analysis.quality_analyzer",
    "telemetry_analysis.alignment",
    "telemetry_analysis.navigation_features",
    "telemetry_analysis.anomaly_detector",
    "telemetry_analysis.multisensor_features",
    "telemetry_analysis.multisensor_detector",
    "telemetry_analysis.baseline_analyzer",
    "telemetry_analysis.fault_injection",
    "telemetry_analysis.evaluation",
)


@router.get("/health", response_model=HealthResponse, summary="Backend health and capabilities")
def get_health(request: Request) -> HealthResponse:
    """Return service health, supported schemas, detector versions, and honest capability flags."""
    settings: BackendSettings = request.app.state.settings

    schemas = [
        SchemaVersionInfo(
            version=profile.version,
            description=profile.description,
            column_count=profile.column_count,
            timestamp_domains=dict(profile.timestamp_domains),
        )
        for profile in SCHEMA_PROFILES
    ]

    detectors = {
        "m3_4_1_navigation": DetectorVersionInfo(
            version="M3.4.1-v1",
            module="telemetry_analysis.anomaly_detector",
            rule_based=True,
            status="implemented_offline",
        ),
        "m3_8_multisensor": DetectorVersionInfo(
            version=EvaluationConfig().detector_version,
            module="telemetry_analysis.multisensor_detector",
            rule_based=True,
            status="implemented_offline",
        ),
    }

    return HealthResponse(
        status="ok",
        service=settings.app_name,
        version=settings.app_version,
        phase="phase_3b_evaluation_api",
        supported_schemas=schemas,
        detector_versions=detectors,
        capabilities=BackendCapabilities(
            live_mavlink_enabled=settings.live_mavlink_enabled,
            csv_upload_enabled=True,
            csv_quality_enabled=True,
            csv_analysis_enabled=True,
            background_jobs_enabled=True,
            jobs_persistent=False,
            job_worker_count=settings.job_worker_count,
            job_max_queue_size=settings.job_max_queue_size,
            evaluation_api_enabled=True,
            database_enabled=False,
            auth_enabled=False,
            max_upload_bytes=settings.max_upload_bytes,
            core_modules_available=list(_IMPLEMENTED_CORE_MODULES),
        ),
    )
