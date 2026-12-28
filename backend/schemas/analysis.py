"""Pydantic v2 request and response models for M3.3, M3.4.1, M3.6, and M3.8 analysis endpoints."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.schemas.datasets import DatasetSourceKind
from telemetry_analysis.alignment import AlignmentConfig
from telemetry_analysis.anomaly_detector import AnomalyConfig
from telemetry_analysis.multisensor_detector import (
    CorrelationType,
    EvidenceStrength,
    MultiSensorDetectorConfig,
    UnifiedSeverity,
)
from telemetry_analysis.multisensor_features import MultiSensorFeatureConfig
from telemetry_analysis.navigation_features import NavigationFeatureConfig

_ALIGN_DEFAULTS = AlignmentConfig()
_NAV_DEFAULTS = NavigationFeatureConfig()
_ANOM_DEFAULTS = AnomalyConfig()
_MS_FEAT_DEFAULTS = MultiSensorFeatureConfig()
_MS_DET_DEFAULTS = MultiSensorDetectorConfig()


class AlignmentConfigModel(BaseModel):
    """Configurable overrides mirroring telemetry_analysis.alignment.AlignmentConfig."""

    model_config = ConfigDict(extra="forbid")

    allow_legacy_utc_fallback: bool = _ALIGN_DEFAULTS.allow_legacy_utc_fallback
    default_tolerance_ns: int = _ALIGN_DEFAULTS.default_tolerance_ns
    state_context_tolerance_ns: int = _ALIGN_DEFAULTS.state_context_tolerance_ns
    session_gap_threshold_ns: int = _ALIGN_DEFAULTS.session_gap_threshold_ns
    require_valid_gps_fix: bool = _ALIGN_DEFAULTS.require_valid_gps_fix
    per_message_tolerances_ns: dict[str, int] = Field(default_factory=dict)

    def to_dataclass(self) -> AlignmentConfig:
        return AlignmentConfig(
            allow_legacy_utc_fallback=self.allow_legacy_utc_fallback,
            default_tolerance_ns=self.default_tolerance_ns,
            state_context_tolerance_ns=self.state_context_tolerance_ns,
            session_gap_threshold_ns=self.session_gap_threshold_ns,
            require_valid_gps_fix=self.require_valid_gps_fix,
            per_message_tolerances_ns=dict(self.per_message_tolerances_ns),
        )


class NavigationFeatureConfigModel(BaseModel):
    """Configurable overrides mirroring telemetry_analysis.navigation_features.NavigationFeatureConfig."""

    model_config = ConfigDict(extra="forbid")

    alignment_config: AlignmentConfigModel = Field(default_factory=AlignmentConfigModel)
    residual_consistency_threshold_m: float = _NAV_DEFAULTS.residual_consistency_threshold_m
    min_usable_gps_fix_type: int = _NAV_DEFAULTS.min_usable_gps_fix_type
    min_satellites: int = _NAV_DEFAULTS.min_satellites
    max_hdop: float = _NAV_DEFAULTS.max_hdop
    max_h_acc_m: float = _NAV_DEFAULTS.max_h_acc_m
    min_residual_rate_dt_ns: int = _NAV_DEFAULTS.min_residual_rate_dt_ns
    max_residual_rate_gap_ns: int = _NAV_DEFAULTS.max_residual_rate_gap_ns
    state_context_max_age_ns: int | None = _NAV_DEFAULTS.state_context_max_age_ns
    allow_rate_across_missing_samples: bool = _NAV_DEFAULTS.allow_rate_across_missing_samples
    reject_zero_origin_coordinates: bool = _NAV_DEFAULTS.reject_zero_origin_coordinates
    require_quality_metric_for_qualification: bool = (
        _NAV_DEFAULTS.require_quality_metric_for_qualification
    )

    def to_dataclass(self) -> NavigationFeatureConfig:
        return NavigationFeatureConfig(
            alignment_config=self.alignment_config.to_dataclass(),
            residual_consistency_threshold_m=self.residual_consistency_threshold_m,
            min_usable_gps_fix_type=self.min_usable_gps_fix_type,
            min_satellites=self.min_satellites,
            max_hdop=self.max_hdop,
            max_h_acc_m=self.max_h_acc_m,
            min_residual_rate_dt_ns=self.min_residual_rate_dt_ns,
            max_residual_rate_gap_ns=self.max_residual_rate_gap_ns,
            state_context_max_age_ns=self.state_context_max_age_ns,
            allow_rate_across_missing_samples=self.allow_rate_across_missing_samples,
            reject_zero_origin_coordinates=self.reject_zero_origin_coordinates,
            require_quality_metric_for_qualification=self.require_quality_metric_for_qualification,
        )


class AnomalyConfigModel(BaseModel):
    """Configurable overrides mirroring telemetry_analysis.anomaly_detector.AnomalyConfig."""

    model_config = ConfigDict(extra="forbid")

    horizontal_residual_threshold_m: float | None = (
        _ANOM_DEFAULTS.horizontal_residual_threshold_m
    )
    min_sustained_divergence_samples: int = _ANOM_DEFAULTS.min_sustained_divergence_samples
    min_sustained_divergence_duration_s: float = (
        _ANOM_DEFAULTS.min_sustained_divergence_duration_s
    )
    max_divergence_gap_s: float = _ANOM_DEFAULTS.max_divergence_gap_s
    max_abs_host_residual_rate_mps: float = _ANOM_DEFAULTS.max_abs_host_residual_rate_mps
    min_sustained_rate_samples: int = _ANOM_DEFAULTS.min_sustained_rate_samples
    stale_match_age_ms: float | None = _ANOM_DEFAULTS.stale_match_age_ms
    min_sustained_health_fault_samples: int = (
        _ANOM_DEFAULTS.min_sustained_health_fault_samples
    )
    emit_unverified_quality_events: bool = _ANOM_DEFAULTS.emit_unverified_quality_events
    emit_unknown_health_or_fusion_events: bool = (
        _ANOM_DEFAULTS.emit_unknown_health_or_fusion_events
    )
    emit_legacy_clock_warning: bool = _ANOM_DEFAULTS.emit_legacy_clock_warning

    def to_dataclass(self) -> AnomalyConfig:
        return AnomalyConfig(
            horizontal_residual_threshold_m=self.horizontal_residual_threshold_m,
            min_sustained_divergence_samples=self.min_sustained_divergence_samples,
            min_sustained_divergence_duration_s=self.min_sustained_divergence_duration_s,
            max_divergence_gap_s=self.max_divergence_gap_s,
            max_abs_host_residual_rate_mps=self.max_abs_host_residual_rate_mps,
            min_sustained_rate_samples=self.min_sustained_rate_samples,
            stale_match_age_ms=self.stale_match_age_ms,
            min_sustained_health_fault_samples=self.min_sustained_health_fault_samples,
            emit_unverified_quality_events=self.emit_unverified_quality_events,
            emit_unknown_health_or_fusion_events=self.emit_unknown_health_or_fusion_events,
            emit_legacy_clock_warning=self.emit_legacy_clock_warning,
        )


class MultiSensorFeatureConfigModel(BaseModel):
    """Configurable overrides mirroring telemetry_analysis.multisensor_features.MultiSensorFeatureConfig."""

    model_config = ConfigDict(extra="forbid")

    alignment_config: AlignmentConfigModel = Field(default_factory=AlignmentConfigModel)
    min_moving_speed_mps: float = _MS_FEAT_DEFAULTS.min_moving_speed_mps
    min_satellites: int = _MS_FEAT_DEFAULTS.min_satellites
    max_hdop: float = _MS_FEAT_DEFAULTS.max_hdop
    max_h_acc_m: float = _MS_FEAT_DEFAULTS.max_h_acc_m
    require_quality_metric_for_qualification: bool = (
        _MS_FEAT_DEFAULTS.require_quality_metric_for_qualification
    )
    min_baro_delta_dt_ns: int = _MS_FEAT_DEFAULTS.min_baro_delta_dt_ns
    max_baro_delta_gap_ns: int = _MS_FEAT_DEFAULTS.max_baro_delta_gap_ns
    max_estimator_age_ns: int | None = _MS_FEAT_DEFAULTS.max_estimator_age_ns
    enable_mag_heading_comparison: bool = _MS_FEAT_DEFAULTS.enable_mag_heading_comparison
    min_mag_horiz_gauss: float = _MS_FEAT_DEFAULTS.min_mag_horiz_gauss

    def to_dataclass(self) -> MultiSensorFeatureConfig:
        return MultiSensorFeatureConfig(
            alignment_config=self.alignment_config.to_dataclass(),
            min_moving_speed_mps=self.min_moving_speed_mps,
            min_satellites=self.min_satellites,
            max_hdop=self.max_hdop,
            max_h_acc_m=self.max_h_acc_m,
            require_quality_metric_for_qualification=self.require_quality_metric_for_qualification,
            min_baro_delta_dt_ns=self.min_baro_delta_dt_ns,
            max_baro_delta_gap_ns=self.max_baro_delta_gap_ns,
            max_estimator_age_ns=self.max_estimator_age_ns,
            enable_mag_heading_comparison=self.enable_mag_heading_comparison,
            min_mag_horiz_gauss=self.min_mag_horiz_gauss,
        )


class MultiSensorDetectorConfigModel(BaseModel):
    """Configurable overrides mirroring telemetry_analysis.multisensor_detector.MultiSensorDetectorConfig."""

    model_config = ConfigDict(extra="forbid")

    correlation_window_ns: int = _MS_DET_DEFAULTS.correlation_window_ns
    cluster_gap_ns: int = _MS_DET_DEFAULTS.cluster_gap_ns
    gps_speed_diff_threshold_mps: float = _MS_DET_DEFAULTS.gps_speed_diff_threshold_mps
    gps_course_diff_threshold_deg: float = _MS_DET_DEFAULTS.gps_course_diff_threshold_deg
    min_nav_diff_samples: int = _MS_DET_DEFAULTS.min_nav_diff_samples
    accel_norm_min_mps2: float = _MS_DET_DEFAULTS.accel_norm_min_mps2
    accel_norm_max_mps2: float = _MS_DET_DEFAULTS.accel_norm_max_mps2
    accel_vert_residual_spike_mps2: float = _MS_DET_DEFAULTS.accel_vert_residual_spike_mps2
    accel_vert_residual_sustained_mps2: float = (
        _MS_DET_DEFAULTS.accel_vert_residual_sustained_mps2
    )
    min_sustained_accel_samples: int = _MS_DET_DEFAULTS.min_sustained_accel_samples
    disarmed_accel_residual_mps2: float = _MS_DET_DEFAULTS.disarmed_accel_residual_mps2
    min_disarmed_imu_samples: int = _MS_DET_DEFAULTS.min_disarmed_imu_samples
    gyro_norm_max_rad_s: float = _MS_DET_DEFAULTS.gyro_norm_max_rad_s
    gyro_att_rate_diff_warn_rad_s: float = _MS_DET_DEFAULTS.gyro_att_rate_diff_warn_rad_s
    gyro_att_rate_diff_high_rad_s: float = _MS_DET_DEFAULTS.gyro_att_rate_diff_high_rad_s
    min_gyro_diff_samples: int = _MS_DET_DEFAULTS.min_gyro_diff_samples
    min_sustained_gyro_samples: int = _MS_DET_DEFAULTS.min_sustained_gyro_samples
    mag_norm_min_gauss: float = _MS_DET_DEFAULTS.mag_norm_min_gauss
    mag_norm_max_gauss: float = _MS_DET_DEFAULTS.mag_norm_max_gauss
    enable_mag_heading_check: bool = _MS_DET_DEFAULTS.enable_mag_heading_check
    mag_heading_diff_threshold_deg: float = _MS_DET_DEFAULTS.mag_heading_diff_threshold_deg
    min_mag_anomaly_samples: int = _MS_DET_DEFAULTS.min_mag_anomaly_samples
    baro_alt_step_diff_threshold_m: float = _MS_DET_DEFAULTS.baro_alt_step_diff_threshold_m
    baro_session_alt_diff_threshold_m: float = (
        _MS_DET_DEFAULTS.baro_session_alt_diff_threshold_m
    )
    min_baro_anomaly_samples: int = _MS_DET_DEFAULTS.min_baro_anomaly_samples
    min_baro_session_drift_samples: int = _MS_DET_DEFAULTS.min_baro_session_drift_samples
    est_innovation_warn_ratio: float = _MS_DET_DEFAULTS.est_innovation_warn_ratio
    est_innovation_high_ratio: float = _MS_DET_DEFAULTS.est_innovation_high_ratio
    min_est_anomaly_samples: int = _MS_DET_DEFAULTS.min_est_anomaly_samples
    min_est_flag_samples: int = _MS_DET_DEFAULTS.min_est_flag_samples
    max_comm_drop_rate_pct: float = _MS_DET_DEFAULTS.max_comm_drop_rate_pct
    min_sys_health_fault_samples: int = _MS_DET_DEFAULTS.min_sys_health_fault_samples
    max_imu_stream_gap_s: float = _MS_DET_DEFAULTS.max_imu_stream_gap_s
    max_mag_baro_stale_gap_s: float = _MS_DET_DEFAULTS.max_mag_baro_stale_gap_s
    max_gps_stream_gap_s: float = _MS_DET_DEFAULTS.max_gps_stream_gap_s
    emit_quality_advisories: bool = _MS_DET_DEFAULTS.emit_quality_advisories

    def to_dataclass(self) -> MultiSensorDetectorConfig:
        return MultiSensorDetectorConfig(**self.model_dump())


class NavigationAnalysisRequest(BaseModel):
    """Request body for POST /api/v1/datasets/{dataset_id}/navigation."""

    model_config = ConfigDict(extra="forbid")

    config: NavigationFeatureConfigModel | None = None
    include_series_preview: bool = False
    series_offset: int = Field(default=0, ge=0)
    series_limit: int = Field(default=200, ge=1, le=2000)


class AnomalyAnalysisRequest(BaseModel):
    """Request body for POST /api/v1/datasets/{dataset_id}/anomalies."""

    model_config = ConfigDict(extra="forbid")

    feature_config: NavigationFeatureConfigModel | None = None
    anomaly_config: AnomalyConfigModel | None = None


class MultiSensorAnalysisRequest(BaseModel):
    """Request body for POST /api/v1/datasets/{dataset_id}/multisensor and /diagnostics."""

    model_config = ConfigDict(extra="forbid")

    nav_config: NavigationFeatureConfigModel | None = None
    multisensor_config: MultiSensorFeatureConfigModel | None = None
    nav_anomaly_config: AnomalyConfigModel | None = None
    detector_config: MultiSensorDetectorConfigModel | None = None


class NavigationAnalysisResponse(BaseModel):
    """Response model for POST /api/v1/datasets/{dataset_id}/navigation."""

    dataset_id: str
    source_kind: DatasetSourceKind
    sha256: str
    rule_based_only: bool = True
    schema_version: str
    alignment_clock: str
    is_degraded_clock: bool
    session_count: int
    source_groups: list[list[int | None]]
    alignment_diagnostics: dict[str, Any]
    summary: dict[str, Any]
    provenance: dict[str, Any]
    limitations: list[str]
    series_total_rows: int
    series_rows: list[dict[str, Any]] | None = None


class M341AnomalyEventModel(BaseModel):
    """JSON representation of telemetry_analysis.anomaly_detector.AnomalyEvent."""

    rule_id: str
    severity: Literal["info", "warning", "high"]
    category: str
    event_class: Literal["navigation_consistency", "data_quality"]
    src_system: int | None
    src_component: int | None
    alignment_session_id: int | None
    alignment_clock: str
    start_clock_ns: int | None
    end_clock_ns: int | None
    first_ref_row_index: int | None
    last_ref_row_index: int | None
    sample_count: int
    comparison_qualified: bool
    gps_quality_qualified: bool
    evidence: dict[str, Any]
    thresholds: dict[str, Any]
    explanation: str


class AnomalyAnalysisResponse(BaseModel):
    """Response model for POST /api/v1/datasets/{dataset_id}/anomalies."""

    dataset_id: str
    source_kind: DatasetSourceKind
    sha256: str
    detector_version: str = "M3.4.1-v1"
    rule_based_only: bool = True
    schema_version: str
    alignment_clock: str
    is_degraded_clock: bool
    events: list[M341AnomalyEventModel]
    summary: dict[str, Any]
    navigation_feature_summary: dict[str, Any]
    provenance: dict[str, Any]
    limitations: list[str]


class UnifiedAnomalyEventModel(BaseModel):
    """JSON representation of telemetry_analysis.multisensor_detector.UnifiedAnomalyEvent."""

    event_id: str
    event_code: str
    category: str
    severity: UnifiedSeverity
    start_time: int | None
    end_time: int | None
    duration: float | None
    sample_count: int
    source_system: int | None
    source_component: int | None
    session_id: int | None
    evidence: dict[str, Any]
    contributing_signals: list[str]
    explanation: str
    limitations: list[str]
    related_event_ids: list[str]


class CorrelatedDiagnosticModel(BaseModel):
    """JSON representation of telemetry_analysis.multisensor_detector.CorrelatedDiagnostic."""

    diagnostic_id: str
    correlation_type: CorrelationType
    severity: UnifiedSeverity
    evidence_strength: EvidenceStrength
    start_time: int | None
    end_time: int | None
    duration: float | None
    source_system: int | None
    source_component: int | None
    session_id: int | None
    event_ids: list[str]
    event_codes: list[str]
    contributing_signals: list[str]
    independent_physical_sensor_count: int
    includes_estimator_evidence: bool
    summary: str
    what_was_observed: list[str]
    why_classified: str
    alternative_explanations: list[str]
    missing_telemetry: list[str]
    cannot_conclude: list[str]
    limitations: list[str]


class MultiSensorAnalysisResponse(BaseModel):
    """Response model for POST /api/v1/datasets/{dataset_id}/multisensor."""

    dataset_id: str
    source_kind: DatasetSourceKind
    sha256: str
    detector_version: str
    rule_based_only: bool = True
    schema_version: str
    alignment_clock: str
    is_degraded_clock: bool
    events: list[UnifiedAnomalyEventModel]
    correlated_diagnostics: list[CorrelatedDiagnosticModel]
    summary: dict[str, Any]
    multisensor_feature_summary: dict[str, Any]
    sensor_availability: dict[str, Any]
    missing_message_streams: list[str]
    provenance: dict[str, Any]
    limitations: list[str]


class DiagnosticReportCounts(BaseModel):
    """Counts breakdown matching build_diagnostic_report()['counts']."""

    events: int
    correlated_diagnostics: int
    non_quality_diagnostics: int
    events_by_severity: dict[str, int]
    diagnostics_by_correlation_type: dict[str, int]
    diagnostics_by_evidence_strength: dict[str, int]


class DiagnosticReportResponse(BaseModel):
    """Response model for POST /api/v1/datasets/{dataset_id}/diagnostics."""

    dataset_id: str
    source_kind: DatasetSourceKind
    sha256: str
    detector_version: str
    rule_based_only: bool = True
    report_type: Literal["NAVGUARD_M3_8_DIAGNOSTIC_REPORT"]
    overall_status: str
    highest_severity: UnifiedSeverity
    schema_version: str
    alignment_clock: str
    is_degraded_clock: bool
    counts: DiagnosticReportCounts
    diagnostics: list[CorrelatedDiagnosticModel]
    events: list[UnifiedAnomalyEventModel]
    telemetry_quality: dict[str, Any] | None
    multisensor_feature_summary: dict[str, Any] | None = None
    sensor_availability: dict[str, Any]
    missing_message_streams: list[str]
    provenance: dict[str, Any]
    limitations: list[str]
