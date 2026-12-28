"""Service adapters for Phase 3B M3.9 dataset registry and asynchronous evaluation runs."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

import anyio
from fastapi import status

from backend.errors import BackendApiError
from backend.schemas.evaluation import (
    EvaluationDatasetItem,
    EvaluationDatasetRegistryResponse,
    EvaluationDatasetRole,
    EvaluationRunRequest,
)
from backend.serialization import to_json_safe
from backend.storage import validate_dataset_id
from telemetry_analysis.anomaly_detector import AnomalyConfig
from telemetry_analysis.evaluation import (
    EvaluationConfig,
    EvaluationDataset,
    build_default_dataset_registry,
    build_evaluation_report,
    compute_sha256,
    evaluate_scenario_registry,
)
from telemetry_analysis.multisensor_detector import MultiSensorDetectorConfig
from telemetry_analysis.multisensor_features import MultiSensorFeatureConfig
from telemetry_analysis.navigation_features import NavigationFeatureConfig

SUPPORTED_EVALUATION_DETECTORS: tuple[str, ...] = ("both",)
ProgressCallback = Callable[[str, int, int], None]


@dataclass(frozen=True)
class ValidatedEvaluationPlan:
    """Eagerly validated evaluation execution specification ready for worker dispatch."""

    repo_root: Path
    selected_dataset_ids: tuple[str, ...] | None
    selected_registry: tuple[EvaluationDataset, ...] | None
    detector_selection: str
    include_calibration_dev: bool
    run_robustness: bool
    eval_config: EvaluationConfig
    detector_config: MultiSensorDetectorConfig | None
    nav_config: NavigationFeatureConfig | None
    multisensor_config: MultiSensorFeatureConfig | None
    nav_anomaly_config: AnomalyConfig | None


def _emit_progress(
    cb: ProgressCallback | None, stage: str, completed: int, total: int
) -> None:
    if cb is not None:
        cb(stage, completed, total)


def classify_dataset_role(entry: EvaluationDataset) -> EvaluationDatasetRole:
    """Map actual registry attributes to a clear evaluation dataset role."""
    if not entry.eligible_for_evaluation:
        if entry.label_kind == "stationary_control":
            return "excluded_control"
        return "archival_rejected"
    if entry.split == "calibration" and entry.label_kind == "normal_flight":
        return "calibration_normal"
    if entry.split == "held_out" and entry.label_kind == "normal_flight":
        return "heldout_normal"
    if entry.evaluation_group == "heldout_known_replication":
        return "heldout_known_replication"
    if entry.evaluation_group == "heldout_unseen_fault":
        return "heldout_unseen_fault"
    return "development_fault"


def sanitize_registry_entry(
    entry: EvaluationDataset,
    *,
    actual_sha256: str | None = None,
) -> EvaluationDatasetItem:
    """Convert EvaluationDataset to a path-safe schema omitting internal filesystem paths."""
    available = entry.dataset_path.is_file()
    if actual_sha256 is None and available:
        actual_sha256 = compute_sha256(entry.dataset_path)

    sha_verified = (
        None
        if (entry.expected_sha256 is None or actual_sha256 is None)
        else (actual_sha256 == entry.expected_sha256)
    )
    return EvaluationDatasetItem(
        dataset_id=entry.dataset_id,
        scenario_id=entry.scenario_id,
        dataset_filename=entry.dataset_path.name,
        metadata_filename=entry.metadata_path.name if entry.metadata_path else None,
        dataset_profile=entry.dataset_profile,
        split=entry.split,
        evaluation_group=entry.evaluation_group,
        dataset_role=classify_dataset_role(entry),
        label_kind=entry.label_kind,
        flight_status=entry.flight_status,
        available_on_disk=available,
        eligible_for_evaluation=entry.eligible_for_evaluation,
        exclusion_reason=entry.exclusion_reason,
        has_ground_truth=entry.has_ground_truth,
        has_injection_metadata=entry.has_injection_metadata,
        ground_truth_event_count=len(entry.ground_truth_events),
        expected_sha256=entry.expected_sha256,
        actual_sha256=actual_sha256,
        sha256_verified=sha_verified,
        notes=list(entry.notes),
    )


def _derive_registry_validation_status(
    registry: Sequence[EvaluationDataset],
) -> dict[str, Any]:
    """Derive honest M3.9 validation flags directly from registry state without hardcoding."""
    heldout_eligible = [
        d for d in registry if d.split == "held_out" and d.eligible_for_evaluation
    ]
    heldout_normal = [d for d in heldout_eligible if d.label_kind == "normal_flight"]
    heldout_fault = [d for d in heldout_eligible if d.label_kind == "injected_fault"]
    heldout_unseen = [
        d for d in heldout_fault if d.evaluation_group == "heldout_unseen_fault"
    ]
    heldout_replications = [
        d for d in heldout_fault if d.evaluation_group == "heldout_known_replication"
    ]
    heldout_closed_loop = [
        d
        for d in heldout_fault
        if d.evaluation_group not in ("heldout_unseen_fault", "heldout_known_replication")
    ]
    return {
        "m3_9_fully_validated": bool(heldout_normal and heldout_closed_loop),
        "m3_9_offline_heldout_validated": bool(
            heldout_normal and heldout_unseen and heldout_replications
        ),
        "held_out_normal_flights_available": len(heldout_normal),
        "held_out_fault_scenarios_available": len(heldout_fault),
        "held_out_unseen_fault_scenarios_available": len(heldout_unseen),
        "held_out_known_replication_scenarios_available": len(heldout_replications),
        "held_out_closed_loop_fault_flights_available": len(heldout_closed_loop),
        "calibration_normal_flights": len(
            [
                d
                for d in registry
                if d.split == "calibration"
                and d.label_kind == "normal_flight"
                and d.eligible_for_evaluation
            ]
        ),
        "development_fault_scenarios": len(
            [
                d
                for d in registry
                if d.split == "development"
                and d.label_kind == "injected_fault"
                and d.eligible_for_evaluation
            ]
        ),
    }


def _list_registry_sync(
    repo_root: Path,
    *,
    eligible_only: bool = False,
) -> EvaluationDatasetRegistryResponse:
    registry = build_default_dataset_registry(repo_root)
    all_items = [sanitize_registry_entry(entry) for entry in registry]
    filtered = [item for item in all_items if item.eligible_for_evaluation] if eligible_only else all_items

    return EvaluationDatasetRegistryResponse(
        datasets=filtered,
        total_count=len(filtered),
        eligible_count=sum(1 for item in all_items if item.eligible_for_evaluation),
        excluded_count=sum(1 for item in all_items if not item.eligible_for_evaluation),
        supported_detectors=list(SUPPORTED_EVALUATION_DETECTORS),
        independent_validation_status=_derive_registry_validation_status(registry),
    )


async def list_evaluation_datasets(
    repo_root: Path,
    *,
    eligible_only: bool = False,
) -> EvaluationDatasetRegistryResponse:
    """Return M3.9 evaluation registry entries without exposing internal filesystem paths."""
    return await anyio.to_thread.run_sync(
        lambda: _list_registry_sync(repo_root, eligible_only=eligible_only)
    )


def validate_evaluation_run_request(
    repo_root: Path,
    req: EvaluationRunRequest,
) -> ValidatedEvaluationPlan:
    """Validate detector option, evaluation configs, and selected datasets upfront."""
    http_422 = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)
    normalized_detector = req.detector.strip().lower()
    if normalized_detector in ("m3_4_1", "m3_8", "m3.4.1", "m3.8"):
        raise BackendApiError(
            status_code=http_422,
            code="UNSUPPORTED_DETECTOR_SELECTION",
            message=(
                f"Detector '{req.detector}' alone is not supported by "
                "telemetry_analysis.evaluation.evaluate_scenario_registry(); only comparative "
                "'both' (M3.4.1 + M3.8) evaluation is supported."
            ),
            details={
                "requested_detector": req.detector,
                "supported_detectors": list(SUPPORTED_EVALUATION_DETECTORS),
            },
        )
    if normalized_detector != "both":
        raise BackendApiError(
            status_code=http_422,
            code="INVALID_DETECTOR_NAME",
            message=f"Unsupported detector '{req.detector}'. Supported: both.",
            details={
                "requested_detector": req.detector,
                "supported_detectors": list(SUPPORTED_EVALUATION_DETECTORS),
            },
        )

    # Trigger dataclass __post_init__ checks immediately so invalid configs fail fast
    eval_cfg = req.eval_config.to_dataclass() if req.eval_config is not None else EvaluationConfig()
    det_cfg = req.detector_config.to_dataclass() if req.detector_config is not None else None
    nav_cfg = req.nav_config.to_dataclass() if req.nav_config is not None else None
    ms_cfg = req.multisensor_config.to_dataclass() if req.multisensor_config is not None else None
    nav_anom_cfg = (
        req.nav_anomaly_config.to_dataclass() if req.nav_anomaly_config is not None else None
    )

    selected_ids: tuple[str, ...] | None = None
    selected_registry: tuple[EvaluationDataset, ...] | None = None
    if req.dataset_ids is not None:
        if len(req.dataset_ids) == 0:
            raise BackendApiError(
                status_code=http_422,
                code="EMPTY_DATASET_SELECTION",
                message="dataset_ids cannot be empty; omit dataset_ids to run the registered suite.",
            )

        registry = build_default_dataset_registry(repo_root)
        by_id = {entry.dataset_id: entry for entry in registry}

        deduped_ids: list[str] = []
        seen: set[str] = set()
        for raw_id in req.dataset_ids:
            safe_id = validate_dataset_id(raw_id)
            if safe_id not in by_id:
                raise BackendApiError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="UNKNOWN_EVALUATION_DATASET",
                    message=f"Dataset '{safe_id}' was not found in the evaluation registry.",
                    details={"dataset_id": safe_id},
                )
            entry = by_id[safe_id]
            if not entry.eligible_for_evaluation or not entry.dataset_path.is_file():
                raise BackendApiError(
                    status_code=http_422,
                    code="EXCLUDED_EVALUATION_DATASET",
                    message=(
                        f"Dataset '{safe_id}' is excluded from evaluation: "
                        f"{entry.exclusion_reason or 'dataset unavailable on disk'}."
                    ),
                    details={
                        "dataset_id": safe_id,
                        "eligible_for_evaluation": entry.eligible_for_evaluation,
                        "available_on_disk": entry.dataset_path.is_file(),
                        "exclusion_reason": entry.exclusion_reason,
                    },
                )
            if not req.include_calibration_dev and entry.split != "held_out":
                raise BackendApiError(
                    status_code=http_422,
                    code="DATASET_NOT_IN_EVALUATION_SPLIT",
                    message=(
                        f"Dataset '{safe_id}' has split='{entry.split}' and cannot be "
                        "selected when include_calibration_dev=false."
                    ),
                    details={"dataset_id": safe_id, "split": entry.split},
                )
            if safe_id not in seen:
                seen.add(safe_id)
                deduped_ids.append(safe_id)

        selected_ids = tuple(deduped_ids)
        selected_registry = tuple(by_id[did] for did in selected_ids)

    return ValidatedEvaluationPlan(
        repo_root=repo_root,
        selected_dataset_ids=selected_ids,
        selected_registry=selected_registry,
        detector_selection="both",
        include_calibration_dev=req.include_calibration_dev,
        run_robustness=req.run_robustness,
        eval_config=eval_cfg,
        detector_config=det_cfg,
        nav_config=nav_cfg,
        multisensor_config=ms_cfg,
        nav_anomaly_config=nav_anom_cfg,
    )


def execute_evaluation_for_job(
    plan: ValidatedEvaluationPlan,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Execute M3.9 evaluation using telemetry_analysis.evaluation and redact filesystem paths."""
    _emit_progress(progress_callback, "loading_registry", 0, 3)
    registry_arg = (
        plan.selected_registry
        if plan.selected_registry is not None
        else build_default_dataset_registry(plan.repo_root)
    )

    _emit_progress(progress_callback, "evaluating_scenarios", 1, 3)
    report = evaluate_scenario_registry(
        registry=registry_arg,
        repo_root=plan.repo_root,
        detector_config=plan.detector_config,
        nav_config=plan.nav_config,
        multisensor_config=plan.multisensor_config,
        nav_anomaly_config=plan.nav_anomaly_config,
        eval_config=plan.eval_config,
        include_calibration_dev=plan.include_calibration_dev,
        run_robustness=plan.run_robustness,
    )

    _emit_progress(progress_callback, "serializing_report", 2, 3)
    raw_dict = build_evaluation_report(report)
    sanitized_registry = [
        sanitize_registry_entry(entry).model_dump() for entry in report.registry
    ]
    role_by_id = {entry.dataset_id: classify_dataset_role(entry) for entry in report.registry}

    enriched_per_dataset: list[dict[str, Any]] = []
    for item in raw_dict.get("per_dataset_results", []):
        copied = dict(item)
        copied["dataset_role"] = role_by_id.get(copied.get("dataset_id", ""), "development_fault")
        enriched_per_dataset.append(copied)

    result_payload = {
        "report_type": raw_dict["report_type"],
        "detector_selection": plan.detector_selection,
        "selected_dataset_ids": list(plan.selected_dataset_ids)
        if plan.selected_dataset_ids is not None
        else None,
        "registry": sanitized_registry,
        "m3_8_metrics": raw_dict["m3_8_metrics"],
        "m3_4_1_metrics": raw_dict["m3_4_1_metrics"],
        "comparison": raw_dict["comparison"],
        "per_dataset_results": enriched_per_dataset,
        "robustness_results": raw_dict["robustness_results"],
        "independent_validation_status": raw_dict["independent_validation_status"],
        "statistical_limitations": raw_dict["statistical_limitations"],
        "provenance": raw_dict["provenance"],
    }
    return to_json_safe(result_payload)
