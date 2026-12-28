"""Pydantic v2 request and response schemas for Phase 3B M3.9 evaluation APIs."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.schemas.analysis import (
    AnomalyConfigModel,
    MultiSensorDetectorConfigModel,
    MultiSensorFeatureConfigModel,
    NavigationFeatureConfigModel,
)
from telemetry_analysis.evaluation import (
    DatasetSplit,
    EvaluationConfig,
    FlightStatus,
    LabelKind,
)

_EVAL_DEFAULTS = EvaluationConfig()

EvaluationDatasetRole = Literal[
    "calibration_normal",
    "heldout_normal",
    "development_fault",
    "heldout_known_replication",
    "heldout_unseen_fault",
    "excluded_control",
    "archival_rejected",
]


class EvaluationDatasetItem(BaseModel):
    """Sanitized evaluation registry entry (omits internal filesystem paths)."""

    dataset_id: str
    scenario_id: str
    dataset_filename: str
    metadata_filename: str | None = None
    dataset_profile: str
    split: DatasetSplit
    evaluation_group: str
    dataset_role: EvaluationDatasetRole
    label_kind: LabelKind
    flight_status: FlightStatus
    available_on_disk: bool
    eligible_for_evaluation: bool
    exclusion_reason: str | None = None
    has_ground_truth: bool
    has_injection_metadata: bool
    ground_truth_event_count: int
    expected_sha256: str | None = None
    actual_sha256: str | None = None
    sha256_verified: bool | None = None
    notes: list[str] = Field(default_factory=list)


class EvaluationDatasetRegistryResponse(BaseModel):
    """Response model for GET /api/v1/evaluation/datasets."""

    datasets: list[EvaluationDatasetItem]
    total_count: int
    eligible_count: int
    excluded_count: int
    supported_detectors: list[str]
    independent_validation_status: dict[str, Any]


class EvaluationConfigModel(BaseModel):
    """Configurable overrides mirroring telemetry_analysis.evaluation.EvaluationConfig."""

    model_config = ConfigDict(extra="forbid")

    onset_tolerance_ns: int = _EVAL_DEFAULTS.onset_tolerance_ns
    end_tolerance_ns: int = _EVAL_DEFAULTS.end_tolerance_ns
    min_overlap_ns: int = _EVAL_DEFAULTS.min_overlap_ns
    require_category_match: bool = _EVAL_DEFAULTS.require_category_match
    require_source_session_match: bool = _EVAL_DEFAULTS.require_source_session_match
    verify_dataset_sha256: bool = _EVAL_DEFAULTS.verify_dataset_sha256
    confidence_level: float = _EVAL_DEFAULTS.confidence_level
    min_p95_samples: int = _EVAL_DEFAULTS.min_p95_samples
    detector_version: str = _EVAL_DEFAULTS.detector_version

    def to_dataclass(self) -> EvaluationConfig:
        return EvaluationConfig(**self.model_dump())


class EvaluationRunRequest(BaseModel):
    """Request body for POST /api/v1/evaluation/run."""

    model_config = ConfigDict(extra="forbid")

    dataset_ids: list[str] | None = None
    detector: str = "both"
    include_calibration_dev: bool = True
    run_robustness: bool = True
    eval_config: EvaluationConfigModel | None = None
    detector_config: MultiSensorDetectorConfigModel | None = None
    nav_config: NavigationFeatureConfigModel | None = None
    multisensor_config: MultiSensorFeatureConfigModel | None = None
    nav_anomaly_config: AnomalyConfigModel | None = None
