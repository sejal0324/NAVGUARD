"""Skip tests that need the recorded flight data when it is not present."""

from pathlib import Path

import pytest

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

REQUIRED_RECORDINGS = (
    "telemetry.csv",
    "telemetry_v2.csv",
    "baseline_normal_run01_flight_20261207.csv",
)

NEEDS_RECORDINGS = {
    "test_flight_replay_matches_core_align_reference_stream_parity",
    "test_nominal_run01_run02_run03_zero_false_positives_and_immutability",
    "test_fault_injection_datasets_and_protected_hashes_preserved",
    "test_workspace_datasets_are_readonly_and_quality_matches_core",
    "test_dataset_listing_avoids_full_csv_parse_and_coalesces_concurrent_discovery",
    "test_registry_listing_eligibility_exclusions_validation_flags_and_no_paths",
    "test_evaluation_submission_validation_rejects_bad_inputs",
    "test_real_evaluation_subset_parity_and_sha256_integrity",
    "test_real_small_workspace_dataset_job_preserves_immutability",
    "test_19_and_20_dev_vs_heldout_and_reproducibility",
    "test_26_aborted_run02_classified_as_rejected_and_excluded",
    "test_input_immutability_and_determinism_on_real_dataset",
    "test_real_datasets_determinism_json_serialization_and_immutability",
    "test_real_baseline_datasets_load_read_only_and_unchanged",
    "test_legacy_v1_opt_in_immutability_and_real_datasets_determinism",
    "test_real_datasets_quality_analysis_and_immutability",
    "test_unique_paths_and_protected_dataset_immutability",
}


def pytest_collection_modifyitems(items):
    missing = [n for n in REQUIRED_RECORDINGS if not (DATA_DIR / n).is_file()]
    if not missing:
        return
    skip = pytest.mark.skip(reason=f"Flight recordings not in this clone: {', '.join(missing)}")
    for item in items:
        if getattr(item, "originalname", item.name) in NEEDS_RECORDINGS:
            item.add_marker(skip)
