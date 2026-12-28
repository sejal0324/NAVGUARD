"""Service layer adapters bridging FastAPI endpoints to telemetry_analysis."""

from backend.services.analysis_service import (
    run_anomaly_analysis,
    run_diagnostic_report,
    run_multisensor_analysis,
    run_navigation_analysis,
)
from backend.services.dataset_service import (
    delete_dataset,
    get_dataset_details,
    list_all_datasets,
    run_dataset_quality_analysis,
    upload_and_validate_csv,
)
from backend.services.evaluation_service import (
    execute_evaluation_for_job,
    list_evaluation_datasets,
    validate_evaluation_run_request,
)
from backend.services.flight_service import (
    get_flight_sessions,
    get_flight_summary,
    get_flight_telemetry,
)

__all__ = [
    "delete_dataset",
    "execute_evaluation_for_job",
    "get_dataset_details",
    "list_all_datasets",
    "list_evaluation_datasets",
    "run_anomaly_analysis",
    "run_dataset_quality_analysis",
    "run_diagnostic_report",
    "run_multisensor_analysis",
    "run_navigation_analysis",
    "upload_and_validate_csv",
    "validate_evaluation_run_request",
]
