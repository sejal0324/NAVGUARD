"""Pydantic v2 schemas for Phase 3A/3B background analysis and evaluation job infrastructure."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.errors import ErrorDetail

AnalysisType = Literal["navigation", "anomalies", "multisensor", "diagnostics"]
JobType = Literal["navigation", "anomalies", "multisensor", "diagnostics", "evaluation"]
JobStatus = Literal["queued", "running", "completed", "failed", "cancelled"]


class JobProgress(BaseModel):
    """Discrete pipeline stage progress (reported only when genuinely known; no fake percentages)."""

    current_stage: str
    completed_stages: int
    total_stages: int


class JobSubmitRequest(BaseModel):
    """Request body for POST /api/v1/jobs."""

    model_config = ConfigDict(extra="forbid")

    dataset_id: str
    analysis_type: str
    config: dict[str, Any] = Field(default_factory=dict)


class JobSubmitResponse(BaseModel):
    """Response body returned immediately with HTTP 202 on job creation."""

    job_id: str
    dataset_id: str | None = None
    analysis_type: JobType
    status: JobStatus
    created_at_utc: str
    persistent: bool = False
    status_url: str
    result_url: str


class JobStatusResponse(BaseModel):
    """Response body for GET /api/v1/jobs/{job_id}."""

    job_id: str
    dataset_id: str | None = None
    analysis_type: JobType
    status: JobStatus
    created_at_utc: str
    started_at_utc: str | None = None
    completed_at_utc: str | None = None
    progress: JobProgress | None = None
    error: ErrorDetail | None = None
    result_available: bool = False
    persistent: bool = False


class JobResultResponse(BaseModel):
    """Response body for GET /api/v1/jobs/{job_id}/result once completed."""

    job_id: str
    dataset_id: str | None = None
    analysis_type: JobType
    status: Literal["completed"]
    created_at_utc: str
    started_at_utc: str | None = None
    completed_at_utc: str | None = None
    result: dict[str, Any]


class JobCancelResponse(BaseModel):
    """Response body for POST /api/v1/jobs/{job_id}/cancel."""

    job_id: str
    dataset_id: str | None = None
    analysis_type: JobType
    status: JobStatus
    cancelled: bool
    created_at_utc: str
    completed_at_utc: str | None = None
    message: str
