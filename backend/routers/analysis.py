"""REST endpoints for M3.3 navigation features, M3.4.1 anomaly detection, and M3.8 diagnostics."""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends

from backend.routers.datasets import get_dataset_storage
from backend.schemas.analysis import (
    AnomalyAnalysisRequest,
    AnomalyAnalysisResponse,
    DiagnosticReportResponse,
    MultiSensorAnalysisRequest,
    MultiSensorAnalysisResponse,
    NavigationAnalysisRequest,
    NavigationAnalysisResponse,
)
from backend.services.analysis_service import (
    run_anomaly_analysis,
    run_diagnostic_report,
    run_multisensor_analysis,
    run_navigation_analysis,
)
from backend.storage import DatasetStorage

router = APIRouter(prefix="/datasets/{dataset_id}", tags=["analysis"])


@router.post(
    "/navigation",
    response_model=NavigationAnalysisResponse,
    summary="Run M3.3 GPS vs fused navigation consistency analysis",
)
async def analyze_navigation(
    dataset_id: str,
    body: NavigationAnalysisRequest | None = Body(default=None),
    storage: DatasetStorage = Depends(get_dataset_storage),
) -> NavigationAnalysisResponse:
    """Extract GPS_RAW_INT vs GLOBAL_POSITION_INT consistency features using alignment.py & navigation_features.py."""
    return await run_navigation_analysis(storage, dataset_id, body)


@router.post(
    "/anomalies",
    response_model=AnomalyAnalysisResponse,
    summary="Run M3.4.1 rule-based navigation anomaly detection",
)
async def analyze_anomalies(
    dataset_id: str,
    body: AnomalyAnalysisRequest | None = Body(default=None),
    storage: DatasetStorage = Depends(get_dataset_storage),
) -> AnomalyAnalysisResponse:
    """Run M3.3.3 feature extraction + M3.4.1 rule-based anomaly detection in a single pass."""
    return await run_anomaly_analysis(storage, dataset_id, body)


@router.post(
    "/multisensor",
    response_model=MultiSensorAnalysisResponse,
    summary="Run M3.8 unified explainable multi-sensor anomaly detection",
)
async def analyze_multisensor(
    dataset_id: str,
    body: MultiSensorAnalysisRequest | None = Body(default=None),
    storage: DatasetStorage = Depends(get_dataset_storage),
) -> MultiSensorAnalysisResponse:
    """Run M3.2 quality + M3.3.3 + M3.6 + M3.4.1 + M3.8 unified correlation in a single pass."""
    return await run_multisensor_analysis(storage, dataset_id, body)


@router.post(
    "/diagnostics",
    response_model=DiagnosticReportResponse,
    summary="Generate M3.8 explainable multi-sensor diagnostic report",
)
async def generate_diagnostics(
    dataset_id: str,
    body: MultiSensorAnalysisRequest | None = Body(default=None),
    storage: DatasetStorage = Depends(get_dataset_storage),
) -> DiagnosticReportResponse:
    """Generate the structured M3.8 diagnostic report preserving evidence, physical-vs-EKF separation, and caveats."""
    return await run_diagnostic_report(storage, dataset_id, body)
