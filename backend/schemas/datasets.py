"""Pydantic schemas for CSV dataset upload, management, and data quality endpoints."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

DatasetSourceKind = Literal["upload", "workspace_readonly"]


class DatasetSummary(BaseModel):
    """Lightweight dataset descriptor returned by dataset listing endpoints."""

    dataset_id: str
    source_kind: DatasetSourceKind
    deletable: bool
    filename: str
    sha256: str | None = None
    byte_size: int | None = None
    schema_version: str | None = None
    num_records: int | None = None
    num_columns: int | None = None
    created_at_utc: str | None = None
    workspace_info: dict[str, Any] | None = None


class DatasetListResponse(BaseModel):
    """Response model for GET /api/v1/datasets."""

    datasets: list[DatasetSummary]
    total_count: int
    upload_count: int
    workspace_count: int


class DatasetUploadResponse(BaseModel):
    """Response model for POST /api/v1/datasets/upload."""

    dataset_id: str
    source_kind: Literal["upload"] = "upload"
    deletable: bool = True
    filename: str
    sha256: str
    byte_size: int
    schema_version: str
    schema_description: str
    column_validation_status: str
    num_records: int
    num_columns: int
    invalid_numeric_count: int
    invalid_boolean_count: int
    missing_value_count: int
    timestamp_domains: dict[str, str]
    created_at_utc: str
    validation_warnings: list[str] = Field(default_factory=list)


class DatasetDetailResponse(BaseModel):
    """Detailed dataset metadata & schema validation summary for GET /api/v1/datasets/{dataset_id}."""

    dataset_id: str
    source_kind: DatasetSourceKind
    deletable: bool
    filename: str
    sha256: str
    byte_size: int
    schema_version: str
    schema_description: str
    column_validation_status: str
    num_records: int
    num_columns: int
    invalid_numeric_count: int
    invalid_boolean_count: int
    missing_value_count: int
    columns: list[str]
    timestamp_domains: dict[str, str]
    created_at_utc: str | None = None
    validation_warnings: list[str] = Field(default_factory=list)
    workspace_info: dict[str, Any] | None = None


class DatasetDeleteResponse(BaseModel):
    """Response model for DELETE /api/v1/datasets/{dataset_id}."""

    dataset_id: str
    deleted: bool
    message: str


class QualityAnalysisResponse(BaseModel):
    """Response model mirroring telemetry_analysis.quality_analyzer.analyze_telemetry_quality."""

    dataset_id: str
    source_kind: DatasetSourceKind
    sha256: str
    schema_version: str
    dataset_summary: dict[str, Any]
    message_distribution: dict[str, Any]
    field_completeness: dict[str, Any]
    timestamp_quality: dict[str, Any]
    gps_quality: dict[str, Any]
    sensor_availability: dict[str, Any]
    duplicate_analysis: dict[str, Any]
    numeric_validity: dict[str, Any]
    limitations: list[str]
