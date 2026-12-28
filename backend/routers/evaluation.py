"""REST endpoints for Phase 3B M3.9 evaluation dataset registry and benchmark runs."""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Query, Request, status

from backend.config import BackendSettings
from backend.jobs import JobManager
from backend.routers.jobs import get_job_manager
from backend.schemas.evaluation import (
    EvaluationDatasetRegistryResponse,
    EvaluationRunRequest,
)
from backend.schemas.jobs import JobSubmitResponse
from backend.services.evaluation_service import (
    list_evaluation_datasets,
    validate_evaluation_run_request,
)

router = APIRouter(prefix="/evaluation", tags=["evaluation"])


def _get_settings(request: Request) -> BackendSettings:
    return request.app.state.settings


@router.get(
    "/datasets",
    response_model=EvaluationDatasetRegistryResponse,
    summary="List M3.9 registered evaluation datasets with eligibility and exclusions",
)
async def get_evaluation_datasets(
    eligible_only: bool = Query(default=False),
    settings: BackendSettings = Depends(_get_settings),
) -> EvaluationDatasetRegistryResponse:
    """Return M3.9 evaluation registry entries without exposing internal filesystem paths."""
    return await list_evaluation_datasets(settings.repo_root, eligible_only=eligible_only)


@router.post(
    "/run",
    response_model=JobSubmitResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Submit an asynchronous M3.9 evaluation run via the background job queue",
)
async def submit_evaluation_run(
    body: EvaluationRunRequest | None = Body(default=None),
    settings: BackendSettings = Depends(_get_settings),
    job_manager: JobManager = Depends(get_job_manager),
) -> JobSubmitResponse:
    """Validate evaluation request, registry eligibility, and detector mode, then enqueue via JobManager."""
    req = body if body is not None else EvaluationRunRequest()
    plan = validate_evaluation_run_request(settings.repo_root, req)
    return job_manager.submit_evaluation_job(plan=plan)
