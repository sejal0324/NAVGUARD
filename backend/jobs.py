"""Thread-safe bounded in-process background job manager for NAVGUARD analyses."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
import queue
import re
import threading
from typing import Any
import uuid

from fastapi import status

from backend.config import BackendSettings
from backend.errors import BackendApiError, ErrorDetail, classify_exception
from backend.schemas.jobs import (
    JobCancelResponse,
    JobProgress,
    JobResultResponse,
    JobStatus,
    JobStatusResponse,
    JobSubmitResponse,
    JobType,
)
from backend.services.analysis_service import (
    ParsedAnalysisRequest,
    execute_analysis_for_job,
    validate_analysis_request_payload,
)
from backend.services.evaluation_service import (
    ValidatedEvaluationPlan,
    execute_evaluation_for_job,
)
from backend.storage import DatasetStorage

_SAFE_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_job_id(job_id: str) -> str:
    """Validate job_id syntax and block path-traversal or control characters."""
    if (
        not job_id
        or "/" in job_id
        or "\\" in job_id
        or ".." in job_id
        or "\x00" in job_id
        or not _SAFE_JOB_ID_RE.fullmatch(job_id)
    ):
        raise BackendApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_JOB_ID",
            message="Invalid job_id format.",
            details={"job_id": job_id},
        )
    return job_id


@dataclass
class _JobRecord:
    """Mutable internal job state protected exclusively by JobManager._lock."""

    job_id: str
    dataset_id: str | None
    analysis_type: JobType
    status: JobStatus
    created_at_utc: str
    parsed_request: ParsedAnalysisRequest | ValidatedEvaluationPlan
    started_at_utc: str | None = None
    completed_at_utc: str | None = None
    progress: JobProgress | None = None
    error: ErrorDetail | None = None
    result_available: bool = False


class JobManager:
    """Bounded in-process FIFO worker pool for asynchronous NAVGUARD analysis jobs.

    Jobs and cached results are held in volatile process memory and do NOT persist
    across server restarts. Running jobs execute existing synchronous telemetry_analysis
    pipelines and cannot be cancelled mid-execution.
    """

    def __init__(self, settings: BackendSettings, storage: DatasetStorage) -> None:
        self._settings = settings
        self._storage = storage
        self._lock = threading.RLock()
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._records: OrderedDict[str, _JobRecord] = OrderedDict()
        self._results: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._shutdown_requested = False

        self._workers: list[threading.Thread] = []
        for idx in range(settings.job_worker_count):
            worker = threading.Thread(
                target=self._worker_loop,
                name=f"navguard-job-worker-{idx}",
                daemon=True,
            )
            worker.start()
            self._workers.append(worker)

    @property
    def worker_count(self) -> int:
        return self._settings.job_worker_count

    @property
    def max_queue_size(self) -> int:
        return self._settings.job_max_queue_size

    def _enqueue_job(
        self,
        *,
        dataset_id: str | None,
        job_type: JobType,
        parsed_request: ParsedAnalysisRequest | ValidatedEvaluationPlan,
    ) -> JobSubmitResponse:
        with self._lock:
            if self._shutdown_requested:
                raise BackendApiError(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    code="JOB_MANAGER_SHUTTING_DOWN",
                    message="Backend job manager is shutting down and cannot accept new jobs.",
                )

            active_count = sum(
                1 for rec in self._records.values() if rec.status in ("queued", "running")
            )
            if active_count >= self._settings.job_max_queue_size:
                raise BackendApiError(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    code="JOB_QUEUE_FULL",
                    message=(
                        f"Job queue capacity reached ({self._settings.job_max_queue_size} active jobs)."
                    ),
                    details={
                        "max_queue_size": self._settings.job_max_queue_size,
                        "active_jobs": active_count,
                    },
                )

            job_id = str(uuid.uuid4())
            created_at = _utc_now_iso()
            self._records[job_id] = _JobRecord(
                job_id=job_id,
                dataset_id=dataset_id,
                analysis_type=job_type,
                status="queued",
                created_at_utc=created_at,
                parsed_request=parsed_request,
            )
            self._queue.put(job_id)

        prefix = self._settings.api_prefix
        return JobSubmitResponse(
            job_id=job_id,
            dataset_id=dataset_id,
            analysis_type=job_type,
            status="queued",
            created_at_utc=created_at,
            persistent=False,
            status_url=f"{prefix}/jobs/{job_id}",
            result_url=f"{prefix}/jobs/{job_id}/result",
        )

    def submit_job(
        self,
        *,
        dataset_id: str,
        analysis_type: str,
        config: dict[str, Any] | None = None,
    ) -> JobSubmitResponse:
        """Validate dataset and analysis configuration, enforce capacity limits, and enqueue job."""
        validated_type, parsed_request = validate_analysis_request_payload(
            analysis_type, config
        )
        dataset_record = self._storage.get_record(dataset_id)
        return self._enqueue_job(
            dataset_id=dataset_record.dataset_id,
            job_type=validated_type,
            parsed_request=parsed_request,
        )

    def submit_evaluation_job(
        self,
        *,
        plan: ValidatedEvaluationPlan,
    ) -> JobSubmitResponse:
        """Enqueue a pre-validated M3.9 evaluation plan through the shared worker queue."""
        single_or_none = (
            plan.selected_dataset_ids[0]
            if (plan.selected_dataset_ids is not None and len(plan.selected_dataset_ids) == 1)
            else None
        )
        return self._enqueue_job(
            dataset_id=single_or_none,
            job_type="evaluation",
            parsed_request=plan,
        )

    def get_job_status(self, job_id: str) -> JobStatusResponse:
        """Return a thread-safe status snapshot without side effects or duplicate execution."""
        safe_id = validate_job_id(job_id)
        with self._lock:
            rec = self._records.get(safe_id)
            if rec is None:
                raise BackendApiError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="JOB_NOT_FOUND",
                    message=f"Job '{safe_id}' was not found.",
                    details={"job_id": safe_id},
                )
            return JobStatusResponse(
                job_id=rec.job_id,
                dataset_id=rec.dataset_id,
                analysis_type=rec.analysis_type,
                status=rec.status,
                created_at_utc=rec.created_at_utc,
                started_at_utc=rec.started_at_utc,
                completed_at_utc=rec.completed_at_utc,
                progress=rec.progress.model_copy() if rec.progress is not None else None,
                error=rec.error.model_copy() if rec.error is not None else None,
                result_available=rec.result_available,
                persistent=False,
            )

    def get_job_result(self, job_id: str) -> JobResultResponse:
        """Retrieve completed job results, or raise structured state conflict/error responses."""
        safe_id = validate_job_id(job_id)
        with self._lock:
            rec = self._records.get(safe_id)
            if rec is None:
                raise BackendApiError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="JOB_NOT_FOUND",
                    message=f"Job '{safe_id}' was not found.",
                    details={"job_id": safe_id},
                )

            if rec.status in ("queued", "running"):
                raise BackendApiError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="JOB_NOT_COMPLETED",
                    message=f"Job '{safe_id}' is currently '{rec.status}' and has no result yet.",
                    details={"job_id": safe_id, "status": rec.status},
                )

            if rec.status == "failed":
                err_dict = rec.error.model_dump() if rec.error is not None else {}
                raise BackendApiError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="JOB_FAILED",
                    message=(
                        rec.error.message
                        if rec.error is not None
                        else f"Job '{safe_id}' failed."
                    ),
                    details={"job_id": safe_id, "status": "failed", "job_error": err_dict},
                )

            if rec.status == "cancelled":
                err_dict = rec.error.model_dump() if rec.error is not None else {}
                raise BackendApiError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="JOB_CANCELLED",
                    message=f"Job '{safe_id}' was cancelled before execution completed.",
                    details={"job_id": safe_id, "status": "cancelled", "job_error": err_dict},
                )

            payload = self._results.get(safe_id)
            if payload is None or not rec.result_available:
                raise BackendApiError(
                    status_code=status.HTTP_410_GONE,
                    code="JOB_RESULT_EVICTED",
                    message=(
                        f"Result for completed job '{safe_id}' is no longer in volatile memory cache."
                    ),
                    details={"job_id": safe_id, "status": rec.status},
                )

            return JobResultResponse(
                job_id=rec.job_id,
                dataset_id=rec.dataset_id,
                analysis_type=rec.analysis_type,
                status="completed",
                created_at_utc=rec.created_at_utc,
                started_at_utc=rec.started_at_utc,
                completed_at_utc=rec.completed_at_utc,
                result=payload,
            )

    def cancel_job(self, job_id: str) -> JobCancelResponse:
        """Cancel a queued job atomically; refuse mid-flight cancellation for running jobs."""
        safe_id = validate_job_id(job_id)
        with self._lock:
            rec = self._records.get(safe_id)
            if rec is None:
                raise BackendApiError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="JOB_NOT_FOUND",
                    message=f"Job '{safe_id}' was not found.",
                    details={"job_id": safe_id},
                )

            if rec.status == "queued":
                rec.status = "cancelled"
                rec.completed_at_utc = _utc_now_iso()
                rec.error = ErrorDetail(
                    code="JOB_CANCELLED",
                    message="Job was cancelled while queued before execution started.",
                )
                rec.result_available = False
                self._prune_terminal_records_locked()
                return JobCancelResponse(
                    job_id=rec.job_id,
                    dataset_id=rec.dataset_id,
                    analysis_type=rec.analysis_type,
                    status="cancelled",
                    cancelled=True,
                    created_at_utc=rec.created_at_utc,
                    completed_at_utc=rec.completed_at_utc,
                    message="Queued job cancelled before execution started.",
                )

            if rec.status == "cancelled":
                return JobCancelResponse(
                    job_id=rec.job_id,
                    dataset_id=rec.dataset_id,
                    analysis_type=rec.analysis_type,
                    status="cancelled",
                    cancelled=True,
                    created_at_utc=rec.created_at_utc,
                    completed_at_utc=rec.completed_at_utc,
                    message="Job was already cancelled.",
                )

            if rec.status == "running":
                raise BackendApiError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="RUNNING_JOB_NOT_CANCELLABLE",
                    message=(
                        f"Job '{safe_id}' is already running an uninterruptible analysis pipeline "
                        "and cannot be cancelled mid-execution."
                    ),
                    details={"job_id": safe_id, "status": "running"},
                )

            raise BackendApiError(
                status_code=status.HTTP_409_CONFLICT,
                code="JOB_ALREADY_TERMINAL",
                message=f"Job '{safe_id}' already finished with status '{rec.status}'.",
                details={"job_id": safe_id, "status": rec.status},
            )

    def _store_result_locked(self, job_id: str, payload: dict[str, Any]) -> None:
        self._results[job_id] = payload
        self._results.move_to_end(job_id)
        max_results = self._settings.job_max_retained_results
        while len(self._results) > max_results:
            evicted_id, _ = self._results.popitem(last=False)
            evicted_rec = self._records.get(evicted_id)
            if evicted_rec is not None:
                evicted_rec.result_available = False

    def _prune_terminal_records_locked(self) -> None:
        max_records = self._settings.job_max_retained_records
        if len(self._records) <= max_records:
            return
        terminal_ids = [
            jid
            for jid, rec in self._records.items()
            if rec.status in ("completed", "failed", "cancelled")
        ]
        for jid in terminal_ids:
            if len(self._records) <= max_records:
                break
            self._records.pop(jid, None)
            self._results.pop(jid, None)

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                self._queue.task_done()
                break

            try:
                self._run_single_job(item)
            finally:
                self._queue.task_done()

    def _run_single_job(self, job_id: str) -> None:
        with self._lock:
            rec = self._records.get(job_id)
            if rec is None or rec.status != "queued" or self._shutdown_requested:
                return
            rec.status = "running"
            rec.started_at_utc = _utc_now_iso()
            dataset_id = rec.dataset_id
            analysis_type = rec.analysis_type
            parsed_request = rec.parsed_request

        def _on_progress(stage: str, completed: int, total: int) -> None:
            with self._lock:
                current = self._records.get(job_id)
                if current is not None and current.status == "running":
                    current.progress = JobProgress(
                        current_stage=stage,
                        completed_stages=completed,
                        total_stages=total,
                    )

        try:
            if analysis_type == "evaluation":
                assert isinstance(parsed_request, ValidatedEvaluationPlan)
                result_payload = execute_evaluation_for_job(
                    parsed_request, progress_callback=_on_progress
                )
            else:
                assert dataset_id is not None
                result_payload = execute_analysis_for_job(
                    self._storage,
                    dataset_id,
                    analysis_type,
                    parsed_request,  # type: ignore[arg-type]
                    progress_callback=_on_progress,
                )
        except Exception as exc:
            _, detail = classify_exception(exc)
            with self._lock:
                current = self._records.get(job_id)
                if current is not None:
                    current.status = "failed"
                    current.completed_at_utc = _utc_now_iso()
                    current.error = detail
                    current.result_available = False
                    self._prune_terminal_records_locked()
            return

        with self._lock:
            current = self._records.get(job_id)
            if current is not None:
                self._store_result_locked(job_id, result_payload)
                current.status = "completed"
                current.completed_at_utc = _utc_now_iso()
                current.result_available = True
                if current.progress is not None:
                    total = current.progress.total_stages
                    current.progress = JobProgress(
                        current_stage="completed",
                        completed_stages=total,
                        total_stages=total,
                    )
                self._prune_terminal_records_locked()

    def shutdown(self, *, wait: bool = True, timeout: float = 5.0) -> None:
        """Stop worker threads cleanly during application shutdown."""
        with self._lock:
            if self._shutdown_requested:
                return
            self._shutdown_requested = True
            for _ in self._workers:
                self._queue.put(None)

        if wait:
            for worker in self._workers:
                worker.join(timeout=timeout)
