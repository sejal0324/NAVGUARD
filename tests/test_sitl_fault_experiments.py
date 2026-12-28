"""Tests for M3.7 Stage B PX4 SITL fault-injection safety, metadata, and real results."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from telemetry_analysis.loader import load_telemetry_csv
from telemetry_analysis.quality_analyzer import analyze_telemetry_quality
from telemetry_analysis.sitl_fault_experiments import (
    DEFAULT_OUTPUT_DIR,
    REPO_ROOT,
    SitlExperimentSafetyError,
    SitlExperimentSpec,
    SitlFaultExperimentError,
    build_disarmed_m37b_specs,
    compute_file_sha256,
    snapshot_protected_hashes,
    validate_experiment_paths,
    verify_protected_hashes,
)

EXPECTED_STAGE_B_REQUIRED_META_KEYS = {
    "experiment_id",
    "milestone",
    "execution_mode",
    "verification_only",
    "require_disarmed",
    "vehicle_ever_armed",
    "fault_unit",
    "fault_type",
    "injection_interface",
    "clear_interface",
    "expected_effect",
    "environment",
    "dataset_path",
    "dataset_sha256",
    "metadata_path",
    "started_utc",
    "completed_utc",
    "fault_activated_utc",
    "fault_activated_mono_ns",
    "fault_cleared_utc",
    "fault_cleared_mono_ns",
    "inject_command_ack",
    "clear_command_ack",
    "statustext_events",
    "recovery_outcome",
    "analysis_summary",
    "mavlink_streams_collected",
    "source_ids",
    "actual_observed_effect",
    "missing_or_unavailable_telemetry",
    "protected_hashes_verified",
}


def test_supported_matrix_and_safety_guards() -> None:
    """Reject unsupported PX4 fault combinations and unsafe single-IMU armed faults."""
    with pytest.raises(SitlFaultExperimentError):
        SitlExperimentSpec(
            experiment_id="bad_gps_drift",
            fault_unit_name="gps",
            fault_type_name="drift",
            description="GPS drift is unsupported by PX4 FailureTable.",
            expected_effect="N/A",
        )
    with pytest.raises(SitlFaultExperimentError):
        SitlExperimentSpec(
            experiment_id="bad_gps_garbage",
            fault_unit_name="gps",
            fault_type_name="garbage",
            description="GPS garbage is unsupported by PX4 FailureTable.",
            expected_effect="N/A",
        )
    with pytest.raises(SitlFaultExperimentError):
        SitlExperimentSpec(
            experiment_id="bad_ok",
            fault_unit_name="gps",
            fault_type_name="ok",
            description="ok cannot be an experiment fault.",
            expected_effect="N/A",
        )
    with pytest.raises(SitlExperimentSafetyError):
        SitlExperimentSpec(
            experiment_id="unsafe_armed_imu_off",
            fault_unit_name="imu" if False else "accel",
            fault_type_name="off",
            description="Single-IMU off while armed must be blocked.",
            expected_effect="Crash risk",
            require_disarmed=False,
        )
    with pytest.raises(SitlExperimentSafetyError):
        SitlExperimentSpec(
            experiment_id="unsafe_armed_gyro_stuck",
            fault_unit_name="gyro",
            fault_type_name="stuck",
            description="Single-IMU stuck while armed must be blocked.",
            expected_effect="Crash risk",
            require_disarmed=False,
        )

    specs = build_disarmed_m37b_specs()
    ids = [s.experiment_id for s in specs]
    assert ids == [
        "sitl_gps_loss",
        "sitl_gps_wrong",
        "sitl_imu_accel_garbage",
        "sitl_imu_gyro_garbage",
        "sitl_gps_stuck_handshake",
    ]
    assert all(s.require_disarmed for s in specs)
    stuck_spec = next(s for s in specs if s.experiment_id == "sitl_gps_stuck_handshake")
    assert stuck_spec.verification_only is True


def test_unique_paths_and_protected_dataset_immutability(tmp_path: Path) -> None:
    """Enforce protected baseline / Stage A path blocks and no-overwrite semantics."""
    with pytest.raises(SitlExperimentSafetyError):
        validate_experiment_paths(
            REPO_ROOT / "data" / "baseline_normal_run01_flight_20261207.csv",
            tmp_path / "m.meta.json",
            overwrite=True,
        )
    with pytest.raises(SitlExperimentSafetyError):
        validate_experiment_paths(
            REPO_ROOT / "data" / "experiments" / "m3_7" / "m3_7_A_gps_constant_offset.csv",
            tmp_path / "m.meta.json",
            overwrite=True,
        )
    with pytest.raises(SitlExperimentSafetyError):
        validate_experiment_paths(
            tmp_path / "same.csv",
            tmp_path / "same.csv",
            overwrite=True,
        )

    csv_p = tmp_path / "exp.csv"
    meta_p = tmp_path / "exp.meta.json"
    csv_p.write_text("existing", encoding="utf-8")
    with pytest.raises(FileExistsError):
        validate_experiment_paths(csv_p, meta_p, overwrite=False)

    snap = snapshot_protected_hashes()
    assert "data/baseline_normal_run01_flight_20261207.csv" in snap
    verify_protected_hashes(snap)


def test_real_stage_b_disarmed_artifacts_complete_verified_and_immutable() -> None:
    """Validate all collected live Stage B disarmed CSVs, metadata, provenance, and responses."""
    specs = build_disarmed_m37b_specs()
    missing = [
        s.experiment_id
        for s in specs
        if not (DEFAULT_OUTPUT_DIR / f"{s.experiment_id}.csv").exists()
    ]
    if missing:
        pytest.skip(f"Live Stage B disarmed datasets not yet collected: {missing}")

    protected_before = snapshot_protected_hashes()

    for spec in specs:
        csv_path = DEFAULT_OUTPUT_DIR / f"{spec.experiment_id}.csv"
        meta_path = DEFAULT_OUTPUT_DIR / f"{spec.experiment_id}.meta.json"
        assert csv_path.exists()
        assert meta_path.exists()

        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        assert EXPECTED_STAGE_B_REQUIRED_META_KEYS.issubset(meta.keys())
        assert meta["experiment_id"] == spec.experiment_id
        assert meta["require_disarmed"] is True
        assert meta["vehicle_ever_armed"] is False
        assert meta["fault_unit"] == spec.fault_unit_name
        assert meta["fault_type"] == spec.fault_type_name
        assert meta["verification_only"] == spec.verification_only

        # Verify CSV hash, PX4/Gazebo provenance, and command ACKs
        assert meta["dataset_sha256"] == compute_file_sha256(csv_path)
        env = meta["environment"]
        assert env.get("px4_commit")
        assert env.get("gazebo_version")
        assert env.get("vehicle_model") == "gz_x500"
        assert meta["inject_command_ack"]["result"] == 0
        assert meta["clear_command_ack"]["result"] == 0
        assert meta["recovery_outcome"]["recovery_verified"] is True

        # Verify STATUSTEXT observed for both injection and clear
        st_texts = [ev.get("text", "") for ev in meta["statustext_events"]]
        assert any("Injected:" in txt for txt in st_texts)
        assert any("Cleared:" in txt for txt in st_texts)

        # Reload CSV with real NAVGUARD loader & quality analyzer
        ds = load_telemetry_csv(csv_path)
        assert ds.schema_version == "integrity_v2.1"
        row_count = len(ds.dataframe)
        assert row_count == meta["analysis_summary"]["record_count"]
        assert row_count > 0
        quality = analyze_telemetry_quality(ds)
        assert set(meta["mavlink_streams_collected"].keys()) == {
            "HEARTBEAT",
            "SYS_STATUS",
            "GPS_RAW_INT",
            "GLOBAL_POSITION_INT",
            "ATTITUDE",
            "LOCAL_POSITION_NED",
            "HIGHRES_IMU",
            "ESTIMATOR_STATUS",
        }
        assert quality["dataset_summary"]["total_records"] == row_count

        # Verify zero armed heartbeats across the entire telemetry capture
        phases = meta["analysis_summary"]["phases"]
        for phase_name in ("pre_fault", "fault_active", "post_recovery"):
            assert phases[phase_name]["row_count"] > 0
            assert phases[phase_name]["system"]["armed_heartbeat_count"] == 0

        # Scenario-specific physical telemetry assertions on real collected data
        pre = phases["pre_fault"]
        flt = phases["fault_active"]
        post = phases["post_recovery"]

        if spec.experiment_id == "sitl_gps_loss":
            assert pre["gps"]["fix_type_counts"].get("3", 0) > 0
            assert flt["gps"]["fix_type_counts"].get("0", 0) > 0
            assert flt["gps"]["gps_rate_hz"] < 3.0
            assert post["gps"]["fix_type_counts"].get("3", 0) > 0
            assert post["gps"]["gps_rate_hz"] > 20.0
            assert flt["system"]["sys_status_present_bits"]["gps"]["unhealthy"] > 0
            assert flt["system"]["sys_status_health_bits"]["xy_pos_ctrl"]["unhealthy"] > 0
            assert flt["estimator"]["est_flag_bit_counts"]["pos_horiz_abs_good"]["false"] > 0
            assert flt["estimator"]["est_flag_bit_counts"]["pred_pos_horiz_abs"]["false"] > 0
        elif spec.experiment_id == "sitl_gps_wrong":
            assert pre["gps"]["fix_type_counts"].get("3", 0) > 0
            assert flt["gps"]["fix_type_counts"].get("2", 0) > 0
            assert post["gps"]["fix_type_counts"].get("3", 0) > 0
        elif spec.experiment_id == "sitl_imu_accel_garbage":
            assert flt["imu"]["ned_specific_force_vert_residual_mps2"]["p95"] > (
                pre["imu"]["ned_specific_force_vert_residual_mps2"]["p95"] + 0.5
            )
            assert post["imu"]["ned_specific_force_vert_residual_mps2"]["p95"] < 0.25
        elif spec.experiment_id == "sitl_imu_gyro_garbage":
            assert flt["imu"]["gyro_vs_att_rate_vector_diff_rad_s"]["p95"] > (
                pre["imu"]["gyro_vs_att_rate_vector_diff_rad_s"]["p95"] + 0.02
            )
            assert post["imu"]["gyro_vs_att_rate_vector_diff_rad_s"]["p95"] < 0.02
        elif spec.experiment_id == "sitl_gps_stuck_handshake":
            assert flt["gps"]["fix_type_counts"].get("3", 0) > 0
            assert post["gps"]["fix_type_counts"].get("3", 0) > 0

    verify_protected_hashes(protected_before)
