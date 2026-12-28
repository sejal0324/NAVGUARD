"""Dataset upload, validation, metadata, and quality-analysis service adapters."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

import anyio
from fastapi import UploadFile, status
import pandas as pd

from backend.errors import BackendApiError
from backend.schemas.datasets import (
    DatasetDeleteResponse,
    DatasetDetailResponse,
    DatasetListResponse,
    DatasetSummary,
    DatasetUploadResponse,
    QualityAnalysisResponse,
)
from backend.serialization import to_json_safe
from backend.storage import DatasetStorage, StoredDatasetRecord
from telemetry_analysis.loader import TelemetryDataset, load_telemetry_csv
from telemetry_analysis.quality_analyzer import analyze_telemetry_quality
from telemetry_analysis.schema import SchemaValidationError, validate_csv_header


def _validate_and_load_csv(csv_path: Path) -> TelemetryDataset:
    """Validate header, verify rectangular CSV syntax, and load via telemetry_analysis."""
    try:
        profile = validate_csv_header(csv_path)
        expected_cols = profile.column_count
        with csv_path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.reader(handle)
            next(reader, None)  # Header already validated by validate_csv_header
            for line_no, row in enumerate(reader, start=2):
                if not row:
                    continue
                if len(row) != expected_cols:
                    raise BackendApiError(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        code="MALFORMED_CSV",
                        message=(
                            f"CSV row {line_no} has {len(row)} column(s), expected "
                            f"{expected_cols} for schema '{profile.version}'."
                        ),
                        details={
                            "line_number": line_no,
                            "observed_columns": len(row),
                            "expected_columns": expected_cols,
                            "schema_version": profile.version,
                        },
                    )
        return load_telemetry_csv(csv_path)
    except (BackendApiError, SchemaValidationError):
        raise
    except UnicodeDecodeError as exc:
        raise BackendApiError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="MALFORMED_CSV",
            message=f"Uploaded file is not valid UTF-8 CSV text: {exc}",
        ) from exc
    except (csv.Error, pd.errors.ParserError, pd.errors.EmptyDataError) as exc:
        raise BackendApiError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="MALFORMED_CSV",
            message=f"Uploaded file could not be parsed as a valid CSV: {exc}",
        ) from exc


def _build_validation_warnings(metadata: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    num_records = int(metadata.get("num_records", 0))
    invalid_num = int(metadata.get("invalid_numeric_count", 0))
    invalid_bool = int(metadata.get("invalid_boolean_count", 0))
    if num_records == 0:
        warnings.append("CSV header is valid, but dataset contains 0 telemetry records.")
    if invalid_num > 0:
        warnings.append(
            f"Coerced {invalid_num} invalid numeric cell(s) to missing values during load."
        )
    if invalid_bool > 0:
        warnings.append(
            f"Coerced {invalid_bool} invalid boolean cell(s) to missing values during load."
        )
    return warnings


async def upload_and_validate_csv(
    storage: DatasetStorage,
    upload_file: UploadFile,
) -> DatasetUploadResponse:
    """Stream upload, validate against telemetry_analysis schemas, and return metadata."""
    record, dataset = await storage.store_uploaded_csv(upload_file, _validate_and_load_csv)
    meta = to_json_safe(dataset.metadata)
    return DatasetUploadResponse(
        dataset_id=record.dataset_id,
        filename=record.filename,
        sha256=record.sha256 or "",
        byte_size=record.byte_size or 0,
        schema_version=str(meta["schema_version"]),
        schema_description=str(meta["schema_description"]),
        column_validation_status=str(meta["column_validation_status"]),
        num_records=int(meta["num_records"]),
        num_columns=int(meta["num_columns"]),
        invalid_numeric_count=int(meta["invalid_numeric_count"]),
        invalid_boolean_count=int(meta["invalid_boolean_count"]),
        missing_value_count=int(meta["missing_value_count"]),
        timestamp_domains=dict(meta["timestamp_domains"]),
        created_at_utc=record.created_at_utc or "",
        validation_warnings=_build_validation_warnings(meta),
    )


def _record_to_summary(rec: StoredDatasetRecord) -> DatasetSummary:
    load_meta = rec.load_metadata or {}
    return DatasetSummary(
        dataset_id=rec.dataset_id,
        source_kind=rec.source_kind,
        deletable=rec.deletable,
        filename=rec.filename,
        sha256=rec.sha256,
        byte_size=rec.byte_size,
        schema_version=rec.schema_version,
        num_records=load_meta.get("num_records"),
        num_columns=load_meta.get("num_columns"),
        created_at_utc=rec.created_at_utc,
        workspace_info=to_json_safe(rec.workspace_info) if rec.workspace_info else None,
    )


async def list_all_datasets(storage: DatasetStorage) -> DatasetListResponse:
    """List uploaded and read-only workspace datasets."""
    records = await anyio.to_thread.run_sync(storage.list_datasets)
    summaries = [_record_to_summary(rec) for rec in records]
    upload_count = sum(1 for item in summaries if item.source_kind == "upload")
    workspace_count = len(summaries) - upload_count
    return DatasetListResponse(
        datasets=summaries,
        total_count=len(summaries),
        upload_count=upload_count,
        workspace_count=workspace_count,
    )


def _load_and_build_detail(storage: DatasetStorage, dataset_id: str) -> DatasetDetailResponse:
    record = storage.get_record(dataset_id)
    dataset, sha256_hex = storage.load_dataset(record)
    meta = to_json_safe(dataset.metadata)
    stat_size = (
        record.byte_size
        if record.byte_size is not None
        else int(record.csv_path.stat().st_size)
    )
    return DatasetDetailResponse(
        dataset_id=record.dataset_id,
        source_kind=record.source_kind,
        deletable=record.deletable,
        filename=record.filename,
        sha256=sha256_hex,
        byte_size=stat_size,
        schema_version=str(meta["schema_version"]),
        schema_description=str(meta["schema_description"]),
        column_validation_status=str(meta["column_validation_status"]),
        num_records=int(meta["num_records"]),
        num_columns=int(meta["num_columns"]),
        invalid_numeric_count=int(meta["invalid_numeric_count"]),
        invalid_boolean_count=int(meta["invalid_boolean_count"]),
        missing_value_count=int(meta["missing_value_count"]),
        columns=list(meta["columns"]),
        timestamp_domains=dict(meta["timestamp_domains"]),
        created_at_utc=record.created_at_utc,
        validation_warnings=_build_validation_warnings(meta),
        workspace_info=(
            to_json_safe(record.workspace_info) if record.workspace_info else None
        ),
    )


async def get_dataset_details(
    storage: DatasetStorage, dataset_id: str
) -> DatasetDetailResponse:
    """Load and return validated metadata for an uploaded or workspace dataset."""
    return await anyio.to_thread.run_sync(_load_and_build_detail, storage, dataset_id)


async def delete_dataset(
    storage: DatasetStorage, dataset_id: str
) -> DatasetDeleteResponse:
    """Delete an uploaded dataset while protecting workspace datasets."""
    await anyio.to_thread.run_sync(storage.delete_uploaded_dataset, dataset_id)
    return DatasetDeleteResponse(
        dataset_id=dataset_id,
        deleted=True,
        message=f"Uploaded dataset '{dataset_id}' deleted.",
    )


def _load_and_analyze_quality(
    storage: DatasetStorage, dataset_id: str
) -> QualityAnalysisResponse:
    record = storage.get_record(dataset_id)
    dataset, sha256_hex = storage.load_dataset(record)
    raw_report = analyze_telemetry_quality(dataset)
    safe_report = to_json_safe(raw_report)
    return QualityAnalysisResponse(
        dataset_id=record.dataset_id,
        source_kind=record.source_kind,
        sha256=sha256_hex,
        schema_version=dataset.schema_version,
        dataset_summary=safe_report["dataset_summary"],
        message_distribution=safe_report["message_distribution"],
        field_completeness=safe_report["field_completeness"],
        timestamp_quality=safe_report["timestamp_quality"],
        gps_quality=safe_report["gps_quality"],
        sensor_availability=safe_report["sensor_availability"],
        duplicate_analysis=safe_report["duplicate_analysis"],
        numeric_validity=safe_report["numeric_validity"],
        limitations=safe_report["limitations"],
    )


async def run_dataset_quality_analysis(
    storage: DatasetStorage, dataset_id: str
) -> QualityAnalysisResponse:
    """Run telemetry_analysis.quality_analyzer.analyze_telemetry_quality on a dataset."""
    return await anyio.to_thread.run_sync(_load_and_analyze_quality, storage, dataset_id)
