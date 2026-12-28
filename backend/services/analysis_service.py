"""Service adapters for M3.3 navigation features, M3.4.1 anomaly detection, and M3.8 diagnostics."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Union

import anyio
from fastapi import status
from pydantic import ValidationError

from backend.errors import BackendApiError
from backend.schemas.analysis import (
    AnomalyAnalysisRequest,
    AnomalyAnalysisResponse,
    CorrelatedDiagnosticModel,
    DiagnosticReportCounts,
    DiagnosticReportResponse,
    M341AnomalyEventModel,
    MultiSensorAnalysisRequest,
    MultiSensorAnalysisResponse,
    NavigationAnalysisRequest,
    NavigationAnalysisResponse,
    UnifiedAnomalyEventModel,
)
from backend.schemas.jobs import AnalysisType
from backend.serialization import to_json_safe
from backend.storage import DatasetStorage, StoredDatasetRecord
from telemetry_analysis.anomaly_detector import detect_navigation_anomalies
from telemetry_analysis.applicability import get_schema_applicability
from telemetry_analysis.evaluation import EvaluationConfig
from telemetry_analysis.multisensor_detector import (
    MultiSensorDetectionResult,
    build_diagnostic_report,
    detect_multisensor_anomalies,
)
from telemetry_analysis.multisensor_features import (
    MultiSensorFeatureResult,
    extract_multisensor_features,
)
from telemetry_analysis.navigation_features import extract_gps_consistency_features
from telemetry_analysis.quality_analyzer import analyze_telemetry_quality

_M3_8_VERSION = EvaluationConfig().detector_version
_M3_4_1_VERSION = "M3.4.1-v1"

SUPPORTED_ANALYSIS_TYPES: tuple[AnalysisType, ...] = (
    "navigation",
    "anomalies",
    "multisensor",
    "diagnostics",
)
ProgressCallback = Callable[[str, int, int], None]
ParsedAnalysisRequest = Union[
    NavigationAnalysisRequest,
    AnomalyAnalysisRequest,
    MultiSensorAnalysisRequest,
]


def _emit_progress(
    cb: ProgressCallback | None, stage: str, completed: int, total: int
) -> None:
    if cb is not None:
        cb(stage, completed, total)


def validate_analysis_request_payload(
    analysis_type: str,
    raw_config: dict[str, Any] | None = None,
) -> tuple[AnalysisType, ParsedAnalysisRequest]:
    """Validate analysis_type, Pydantic schema fields, and domain threshold constraints."""
    if analysis_type not in SUPPORTED_ANALYSIS_TYPES:
        raise BackendApiError(
            status_code=getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422),
            code="UNSUPPORTED_ANALYSIS_TYPE",
            message=(
                f"Unsupported analysis_type '{analysis_type}'. "
                f"Supported types: {', '.join(SUPPORTED_ANALYSIS_TYPES)}."
            ),
            details={
                "analysis_type": analysis_type,
                "supported_analysis_types": list(SUPPORTED_ANALYSIS_TYPES),
            },
        )

    payload = raw_config if raw_config is not None else {}
    try:
        if analysis_type == "navigation":
            parsed = NavigationAnalysisRequest(**payload)
            if parsed.config is not None:
                parsed.config.to_dataclass()
            return "navigation", parsed

        if analysis_type == "anomalies":
            parsed_anom = AnomalyAnalysisRequest(**payload)
            if parsed_anom.feature_config is not None:
                parsed_anom.feature_config.to_dataclass()
            if parsed_anom.anomaly_config is not None:
                parsed_anom.anomaly_config.to_dataclass()
            return "anomalies", parsed_anom

        parsed_ms = MultiSensorAnalysisRequest(**payload)
        if parsed_ms.nav_config is not None:
            parsed_ms.nav_config.to_dataclass()
        if parsed_ms.multisensor_config is not None:
            parsed_ms.multisensor_config.to_dataclass()
        if parsed_ms.nav_anomaly_config is not None:
            parsed_ms.nav_anomaly_config.to_dataclass()
        if parsed_ms.detector_config is not None:
            parsed_ms.detector_config.to_dataclass()
        return analysis_type, parsed_ms  # type: ignore[return-value]
    except ValidationError as exc:
        raise BackendApiError(
            status_code=getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422),
            code="INVALID_ANALYSIS_CONFIG",
            message="Analysis configuration failed validation.",
            details={"errors": to_json_safe(exc.errors())},
        ) from exc


@dataclass(frozen=True)
class _MultiSensorPipelineBundle:
    record: StoredDatasetRecord
    sha256_hex: str
    quality_report: dict[str, Any]
    multisensor_features: MultiSensorFeatureResult
    detection_result: MultiSensorDetectionResult
    missing_message_streams: list[str]


def _compute_missing_streams(schema_version: str, quality_report: dict[str, Any]) -> list[str]:
    expected = set(get_schema_applicability(schema_version).keys())
    observed = set(quality_report.get("message_distribution", {}).get("by_message_type", {}).keys())
    return sorted(expected - observed)


def _execute_navigation_analysis(
    storage: DatasetStorage,
    dataset_id: str,
    req: NavigationAnalysisRequest,
    progress_callback: ProgressCallback | None = None,
) -> NavigationAnalysisResponse:
    _emit_progress(progress_callback, "loading_dataset", 0, 2)
    record = storage.get_record(dataset_id)
    dataset, sha256_hex = storage.load_dataset(record)
    nav_cfg = req.config.to_dataclass() if req.config is not None else None
    _emit_progress(progress_callback, "extracting_gps_features", 1, 2)
    nav_result = extract_gps_consistency_features(dataset, config=nav_cfg)

    frame = nav_result.features_frame
    total_rows = int(len(frame))
    preview_rows: list[dict[str, Any]] | None = None
    if req.include_series_preview:
        sliced = frame.iloc[req.series_offset : req.series_offset + req.series_limit]
        preview_rows = to_json_safe(sliced)

    return NavigationAnalysisResponse(
        dataset_id=record.dataset_id,
        source_kind=record.source_kind,
        sha256=sha256_hex,
        schema_version=nav_result.schema_version,
        alignment_clock=nav_result.alignment_clock,
        is_degraded_clock=nav_result.is_degraded_clock,
        session_count=nav_result.alignment_result.session_count,
        source_groups=[list(src) for src in nav_result.alignment_result.source_groups],
        alignment_diagnostics=to_json_safe(nav_result.alignment_result.diagnostics),
        summary=to_json_safe(nav_result.summary),
        provenance=to_json_safe(nav_result.provenance),
        limitations=list(nav_result.limitations),
        series_total_rows=total_rows,
        series_rows=preview_rows,
    )


def _execute_anomaly_analysis(
    storage: DatasetStorage,
    dataset_id: str,
    req: AnomalyAnalysisRequest,
    progress_callback: ProgressCallback | None = None,
) -> AnomalyAnalysisResponse:
    _emit_progress(progress_callback, "loading_dataset", 0, 3)
    record = storage.get_record(dataset_id)
    dataset, sha256_hex = storage.load_dataset(record)
    feat_cfg = req.feature_config.to_dataclass() if req.feature_config is not None else None
    anom_cfg = req.anomaly_config.to_dataclass() if req.anomaly_config is not None else None

    # Compute features once and reuse directly for anomaly detection
    _emit_progress(progress_callback, "extracting_gps_features", 1, 3)
    nav_features = extract_gps_consistency_features(dataset, config=feat_cfg)
    _emit_progress(progress_callback, "detecting_navigation_anomalies", 2, 3)
    anom_result = detect_navigation_anomalies(nav_features, config=anom_cfg)
    anom_dict = to_json_safe(anom_result.to_dict())

    return AnomalyAnalysisResponse(
        dataset_id=record.dataset_id,
        source_kind=record.source_kind,
        sha256=sha256_hex,
        detector_version=_M3_4_1_VERSION,
        schema_version=anom_dict["schema_version"],
        alignment_clock=anom_dict["alignment_clock"],
        is_degraded_clock=anom_dict["is_degraded_clock"],
        events=[M341AnomalyEventModel(**ev) for ev in anom_dict["events"]],
        summary=anom_dict["summary"],
        navigation_feature_summary=to_json_safe(nav_features.summary),
        provenance=anom_dict["provenance"],
        limitations=anom_dict["limitations"],
    )


def _run_multisensor_pipeline(
    storage: DatasetStorage,
    dataset_id: str,
    req: MultiSensorAnalysisRequest,
    progress_callback: ProgressCallback | None = None,
    total_stages: int = 6,
) -> _MultiSensorPipelineBundle:
    """Execute quality, M3.3.3, M3.6, M3.4.1, and M3.8 once without redundant recomputation."""
    _emit_progress(progress_callback, "loading_dataset", 0, total_stages)
    record = storage.get_record(dataset_id)
    dataset, sha256_hex = storage.load_dataset(record)

    nav_cfg = req.nav_config.to_dataclass() if req.nav_config is not None else None
    ms_cfg = req.multisensor_config.to_dataclass() if req.multisensor_config is not None else None
    nav_anom_cfg = (
        req.nav_anomaly_config.to_dataclass() if req.nav_anomaly_config is not None else None
    )
    det_cfg = req.detector_config.to_dataclass() if req.detector_config is not None else None

    _emit_progress(progress_callback, "analyzing_telemetry_quality", 1, total_stages)
    quality_report = analyze_telemetry_quality(dataset)
    _emit_progress(progress_callback, "extracting_gps_features", 2, total_stages)
    nav_features = extract_gps_consistency_features(dataset, config=nav_cfg)
    _emit_progress(progress_callback, "extracting_multisensor_features", 3, total_stages)
    multisensor_features = extract_multisensor_features(dataset, config=ms_cfg)
    _emit_progress(progress_callback, "detecting_navigation_anomalies", 4, total_stages)
    nav_anomalies = detect_navigation_anomalies(nav_features, config=nav_anom_cfg)
    _emit_progress(progress_callback, "detecting_multisensor_anomalies", 5, total_stages)
    detection_result = detect_multisensor_anomalies(
        nav_features,
        multisensor_features,
        nav_anomalies,
        quality_report=quality_report,
        dataset=dataset,
        config=det_cfg,
    )
    missing_streams = _compute_missing_streams(dataset.schema_version, quality_report)

    return _MultiSensorPipelineBundle(
        record=record,
        sha256_hex=sha256_hex,
        quality_report=quality_report,
        multisensor_features=multisensor_features,
        detection_result=detection_result,
        missing_message_streams=missing_streams,
    )


def _execute_multisensor_analysis(
    storage: DatasetStorage,
    dataset_id: str,
    req: MultiSensorAnalysisRequest,
    progress_callback: ProgressCallback | None = None,
) -> MultiSensorAnalysisResponse:
    bundle = _run_multisensor_pipeline(
        storage, dataset_id, req, progress_callback=progress_callback, total_stages=6
    )
    result_dict = to_json_safe(bundle.detection_result.to_dict())
    summary = result_dict["summary"]

    return MultiSensorAnalysisResponse(
        dataset_id=bundle.record.dataset_id,
        source_kind=bundle.record.source_kind,
        sha256=bundle.sha256_hex,
        detector_version=_M3_8_VERSION,
        schema_version=str(summary["schema_version"]),
        alignment_clock=str(summary["alignment_clock"]),
        is_degraded_clock=bool(summary["is_degraded_clock"]),
        events=[UnifiedAnomalyEventModel(**ev) for ev in result_dict["events"]],
        correlated_diagnostics=[
            CorrelatedDiagnosticModel(**diag) for diag in result_dict["correlated_diagnostics"]
        ],
        summary=summary,
        multisensor_feature_summary=to_json_safe(bundle.multisensor_features.summary),
        sensor_availability=to_json_safe(bundle.quality_report.get("sensor_availability", {})),
        missing_message_streams=bundle.missing_message_streams,
        provenance=result_dict["provenance"],
        limitations=result_dict["limitations"],
    )


def _execute_diagnostic_report(
    storage: DatasetStorage,
    dataset_id: str,
    req: MultiSensorAnalysisRequest,
    progress_callback: ProgressCallback | None = None,
) -> DiagnosticReportResponse:
    bundle = _run_multisensor_pipeline(
        storage, dataset_id, req, progress_callback=progress_callback, total_stages=7
    )
    _emit_progress(progress_callback, "building_diagnostic_report", 6, 7)
    report = to_json_safe(build_diagnostic_report(bundle.detection_result))

    return DiagnosticReportResponse(
        dataset_id=bundle.record.dataset_id,
        source_kind=bundle.record.source_kind,
        sha256=bundle.sha256_hex,
        detector_version=_M3_8_VERSION,
        report_type=report["report_type"],
        overall_status=report["overall_status"],
        highest_severity=report["highest_severity"],
        schema_version=report["schema_version"],
        alignment_clock=report["alignment_clock"],
        is_degraded_clock=bool(report["is_degraded_clock"]),
        counts=DiagnosticReportCounts(**report["counts"]),
        diagnostics=[CorrelatedDiagnosticModel(**diag) for diag in report["diagnostics"]],
        events=[UnifiedAnomalyEventModel(**ev) for ev in report["events"]],
        telemetry_quality=report.get("telemetry_quality"),
        multisensor_feature_summary=to_json_safe(bundle.multisensor_features.summary),
        sensor_availability=to_json_safe(bundle.quality_report.get("sensor_availability", {})),
        missing_message_streams=bundle.missing_message_streams,
        provenance=report["provenance"],
        limitations=report["limitations"],
    )


async def run_navigation_analysis(
    storage: DatasetStorage,
    dataset_id: str,
    request_body: NavigationAnalysisRequest | None = None,
) -> NavigationAnalysisResponse:
    """Run M3.3 GPS consistency feature extraction asynchronously in a worker thread."""
    req = request_body if request_body is not None else NavigationAnalysisRequest()
    return await anyio.to_thread.run_sync(_execute_navigation_analysis, storage, dataset_id, req)


async def run_anomaly_analysis(
    storage: DatasetStorage,
    dataset_id: str,
    request_body: AnomalyAnalysisRequest | None = None,
) -> AnomalyAnalysisResponse:
    """Run M3.4.1 rule-based navigation anomaly detection in a worker thread."""
    req = request_body if request_body is not None else AnomalyAnalysisRequest()
    return await anyio.to_thread.run_sync(_execute_anomaly_analysis, storage, dataset_id, req)


async def run_multisensor_analysis(
    storage: DatasetStorage,
    dataset_id: str,
    request_body: MultiSensorAnalysisRequest | None = None,
) -> MultiSensorAnalysisResponse:
    """Run M3.8 unified multi-sensor anomaly detection in a worker thread."""
    req = request_body if request_body is not None else MultiSensorAnalysisRequest()
    return await anyio.to_thread.run_sync(_execute_multisensor_analysis, storage, dataset_id, req)


async def run_diagnostic_report(
    storage: DatasetStorage,
    dataset_id: str,
    request_body: MultiSensorAnalysisRequest | None = None,
) -> DiagnosticReportResponse:
    """Run M3.8 detection and build an explainable diagnostic report in a worker thread."""
    req = request_body if request_body is not None else MultiSensorAnalysisRequest()
    return await anyio.to_thread.run_sync(_execute_diagnostic_report, storage, dataset_id, req)


def execute_analysis_for_job(
    storage: DatasetStorage,
    dataset_id: str,
    analysis_type: AnalysisType,
    parsed_request: ParsedAnalysisRequest,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Execute one validated analysis pipeline synchronously inside a background job worker."""
    if analysis_type == "navigation":
        assert isinstance(parsed_request, NavigationAnalysisRequest)
        resp = _execute_navigation_analysis(
            storage, dataset_id, parsed_request, progress_callback=progress_callback
        )
    elif analysis_type == "anomalies":
        assert isinstance(parsed_request, AnomalyAnalysisRequest)
        resp = _execute_anomaly_analysis(
            storage, dataset_id, parsed_request, progress_callback=progress_callback
        )
    elif analysis_type == "multisensor":
        assert isinstance(parsed_request, MultiSensorAnalysisRequest)
        resp = _execute_multisensor_analysis(
            storage, dataset_id, parsed_request, progress_callback=progress_callback
        )
    elif analysis_type == "diagnostics":
        assert isinstance(parsed_request, MultiSensorAnalysisRequest)
        resp = _execute_diagnostic_report(
            storage, dataset_id, parsed_request, progress_callback=progress_callback
        )
    else:
        raise BackendApiError(
            status_code=getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422),
            code="UNSUPPORTED_ANALYSIS_TYPE",
            message=f"Unsupported analysis_type '{analysis_type}'.",
        )
    return to_json_safe(resp.model_dump())
