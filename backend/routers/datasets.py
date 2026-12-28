"""REST endpoints for CSV dataset upload, inspection, deletion, and quality analysis."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Request, UploadFile, status

from backend.schemas.datasets import (
    DatasetDeleteResponse,
    DatasetDetailResponse,
    DatasetListResponse,
    DatasetUploadResponse,
    QualityAnalysisResponse,
)
from backend.services.dataset_service import (
    delete_dataset,
    get_dataset_details,
    list_all_datasets,
    run_dataset_quality_analysis,
    upload_and_validate_csv,
)
from backend.storage import DatasetStorage

router = APIRouter(prefix="/datasets", tags=["datasets"])


def get_dataset_storage(request: Request) -> DatasetStorage:
    """Resolve the application-scoped DatasetStorage instance."""
    return request.app.state.dataset_storage


@router.post(
    "/upload",
    response_model=DatasetUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload and validate a telemetry CSV dataset",
)
async def upload_dataset(
    file: UploadFile = File(...),
    storage: DatasetStorage = Depends(get_dataset_storage),
) -> DatasetUploadResponse:
    """Stream a CSV upload to isolated storage, validate schema via telemetry_analysis, and load metadata."""
    try:
        return await upload_and_validate_csv(storage, file)
    finally:
        await file.close()


@router.get(
    "",
    response_model=DatasetListResponse,
    summary="List uploaded and read-only workspace datasets",
)
async def list_datasets(
    storage: DatasetStorage = Depends(get_dataset_storage),
) -> DatasetListResponse:
    """List isolated uploaded CSVs and read-only workspace baseline/experiment datasets."""
    return await list_all_datasets(storage)


@router.get(
    "/{dataset_id}",
    response_model=DatasetDetailResponse,
    summary="Get dataset metadata and schema validation details",
)
async def get_dataset(
    dataset_id: str,
    storage: DatasetStorage = Depends(get_dataset_storage),
) -> DatasetDetailResponse:
    """Load dataset via telemetry_analysis.loader and return metadata + validation details."""
    return await get_dataset_details(storage, dataset_id)


@router.delete(
    "/{dataset_id}",
    response_model=DatasetDeleteResponse,
    summary="Delete an uploaded dataset (workspace datasets are protected)",
)
async def remove_dataset(
    dataset_id: str,
    storage: DatasetStorage = Depends(get_dataset_storage),
) -> DatasetDeleteResponse:
    """Delete an uploaded CSV dataset; rejects deletion of read-only workspace datasets."""
    return await delete_dataset(storage, dataset_id)


@router.post(
    "/{dataset_id}/quality",
    response_model=QualityAnalysisResponse,
    summary="Run M3.2 message-aware data quality analysis",
)
async def analyze_dataset_quality(
    dataset_id: str,
    storage: DatasetStorage = Depends(get_dataset_storage),
) -> QualityAnalysisResponse:
    """Run telemetry_analysis.quality_analyzer.analyze_telemetry_quality on a dataset."""
    return await run_dataset_quality_analysis(storage, dataset_id)
