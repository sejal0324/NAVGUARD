"""Centralized structured exception handling for the NAVGUARD FastAPI backend."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.serialization import SafeJSONResponse, to_json_safe
from telemetry_analysis.alignment import AlignmentError
from telemetry_analysis.anomaly_detector import AnomalyDetectionError
from telemetry_analysis.baseline_analyzer import BaselineAnalysisError
from telemetry_analysis.evaluation import EvaluationError
from telemetry_analysis.fault_injection import FaultInjectionError
from telemetry_analysis.multisensor_detector import MultiSensorDetectionError
from telemetry_analysis.multisensor_features import MultiSensorFeatureError
from telemetry_analysis.navigation_features import NavigationFeatureError
from telemetry_analysis.schema import SchemaValidationError

logger = logging.getLogger(__name__)


class ErrorDetail(BaseModel):
    """Structured machine-readable error payload."""

    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorResponse(BaseModel):
    """Standard top-level API error envelope."""

    error: ErrorDetail


class BackendApiError(Exception):
    """Base application error carrying an HTTP status code and structured error code."""

    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = code
        self.message = message
        self.details = dict(details) if details else {}


class FeatureNotImplementedError(BackendApiError):
    """Raised when an explicitly disabled or planned endpoint is invoked."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "NOT_IMPLEMENTED",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            code=code,
            message=message,
            details=details,
        )


_DOMAIN_ERROR_CODES: tuple[tuple[type[Exception], str], ...] = (
    (AlignmentError, "ALIGNMENT_ERROR"),
    (NavigationFeatureError, "NAVIGATION_FEATURE_ERROR"),
    (AnomalyDetectionError, "ANOMALY_DETECTION_ERROR"),
    (MultiSensorFeatureError, "MULTISENSOR_FEATURE_ERROR"),
    (MultiSensorDetectionError, "MULTISENSOR_DETECTION_ERROR"),
    (BaselineAnalysisError, "BASELINE_ANALYSIS_ERROR"),
    (FaultInjectionError, "FAULT_INJECTION_ERROR"),
)


_HTTP_422 = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)


def classify_exception(exc: Exception) -> tuple[int, ErrorDetail]:
    """Map application and telemetry_analysis exceptions to HTTP status and ErrorDetail."""
    if isinstance(exc, BackendApiError):
        return exc.status_code, ErrorDetail(
            code=exc.code,
            message=exc.message,
            details=to_json_safe(exc.details),
        )

    if isinstance(exc, SchemaValidationError):
        return _HTTP_422, ErrorDetail(
            code="SCHEMA_VALIDATION_ERROR",
            message=str(exc),
            details=to_json_safe(
                {
                    "path": exc.path,
                    "header": exc.header,
                    "missing_columns": exc.missing_columns,
                    "unexpected_columns": exc.unexpected_columns,
                    "duplicate_columns": exc.duplicate_columns,
                }
            ),
        )

    if isinstance(exc, EvaluationError):
        msg = str(exc)
        is_hash_mismatch = "sha-256 mismatch" in msg.lower()
        return (
            status.HTTP_409_CONFLICT if is_hash_mismatch else _HTTP_422,
            ErrorDetail(
                code=(
                    "PROTECTED_DATASET_INTEGRITY_ERROR"
                    if is_hash_mismatch
                    else "EVALUATION_ERROR"
                ),
                message=msg,
            ),
        )

    for exc_type, error_code in _DOMAIN_ERROR_CODES:
        if isinstance(exc, exc_type):
            return _HTTP_422, ErrorDetail(code=error_code, message=str(exc))

    if isinstance(exc, FileNotFoundError):
        return status.HTTP_404_NOT_FOUND, ErrorDetail(
            code="RESOURCE_NOT_FOUND", message=str(exc)
        )

    if isinstance(exc, IsADirectoryError):
        return _HTTP_422, ErrorDetail(
            code="INVALID_RESOURCE_PATH", message=str(exc)
        )

    logger.exception("Unexpected internal error: %s", exc)
    return status.HTTP_500_INTERNAL_SERVER_ERROR, ErrorDetail(
        code="INTERNAL_SERVER_ERROR",
        message="An unexpected internal error occurred.",
    )


def _error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> SafeJSONResponse:
    payload = ErrorResponse(
        error=ErrorDetail(
            code=code,
            message=message,
            details=to_json_safe(details or {}),
        )
    ).model_dump()
    return SafeJSONResponse(status_code=status_code, content=payload, headers=headers)


def register_exception_handlers(app: FastAPI) -> None:
    """Attach structured JSON exception handlers to the FastAPI application."""

    for exc_type in (
        BackendApiError,
        SchemaValidationError,
        EvaluationError,
        FileNotFoundError,
        IsADirectoryError,
        *(cls for cls, _ in _DOMAIN_ERROR_CODES),
    ):

        async def _domain_or_api_handler(
            request: Request, exc: Exception
        ) -> SafeJSONResponse:
            status_code, detail = classify_exception(exc)
            return _error_response(
                status_code=status_code,
                code=detail.code,
                message=detail.message,
                details=detail.details,
            )

        app.add_exception_handler(exc_type, _domain_or_api_handler)

    @app.exception_handler(RequestValidationError)
    async def handle_request_validation_error(
        request: Request, exc: RequestValidationError
    ) -> SafeJSONResponse:
        return _error_response(
            status_code=_HTTP_422,
            code="REQUEST_VALIDATION_ERROR",
            message="Request parameters failed validation.",
            details={"errors": exc.errors()},
        )

    @app.exception_handler(HTTPException)
    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> SafeJSONResponse:
        if isinstance(exc.detail, dict) and "code" in exc.detail:
            code = str(exc.detail["code"])
            message = str(exc.detail.get("message", "HTTP error"))
            details = {k: v for k, v in exc.detail.items() if k not in {"code", "message"}}
        else:
            code = f"HTTP_{exc.status_code}"
            message = str(exc.detail) if exc.detail is not None else "HTTP error"
            details = {}

        return _error_response(
            status_code=exc.status_code,
            code=code,
            message=message,
            details=details,
            headers=dict(exc.headers) if exc.headers else None,
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(
        request: Request, exc: Exception
    ) -> SafeJSONResponse:
        status_code, detail = classify_exception(exc)
        return _error_response(
            status_code=status_code,
            code=detail.code,
            message=detail.message,
            details=detail.details,
        )
