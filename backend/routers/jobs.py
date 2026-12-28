"""REST endpoints for Phase 3A background analysis jobs."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, status

from backend.jobs import JobManager
from backend.schemas.jobs import (
    JobCancelResponse,
    JobResultResponse,
    JobStatusResponse,
    JobSubmitRequest,
    JobSubmitResponse,
)

router = APIRouter(prefix="/jobs", tags=["jobs"])


def get_job_manager(request: Request) -> JobManager:
    """Resolve the application-scoped JobManager instance."""
    return request.app.state.job_manager


@router.post(
    "",
    response_model=JobSubmitResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Submit an asynchronous background analysis job",
)
def submit_analysis_job(
    body: JobSubmitRequest,
    manager: JobManager = Depends(get_job_manager),
) -> JobSubmitResponse:
    """Validate dataset/config and enqueue an asynchronous navigation/multisensor job."""
    return manager.submit_job(
        dataset_id=body.dataset_id,
        analysis_type=body.analysis_type,
        config=body.config,
    )


@router.get(
    "/{job_id}",
    response_model=JobStatusResponse,
    summary="Get background job status, timestamps, and stage progress",
)
def get_analysis_job_status(
    job_id: str,
    manager: JobManager = Depends(get_job_manager),
) -> JobStatusResponse:
    """Poll current job status without triggering duplicate execution."""
    return manager.get_job_status(job_id)


@router.get(
    "/{job_id}/result",
    response_model=JobResultResponse,
    summary="Retrieve the completed analysis result for a background job",
)
def get_analysis_job_result(
    job_id: str,
    manager: JobManager = Depends(get_job_manager),
) -> JobResultResponse:
    """Return completed result or structured conflict/error if queued, running, failed, or cancelled."""
    return manager.get_job_result(job_id)


@router.post(
    "/{job_id}/cancel",
    response_model=JobCancelResponse,
    summary="Cancel a queued background job (running jobs return 409 Conflict)",
)
def cancel_analysis_job(
    job_id: str,
    manager: JobManager = Depends(get_job_manager),
) -> JobCancelResponse:
    """Cancel a queued job atomically; never falsely report cancellation for a running job."""
    return manager.cancel_job(job_id)
