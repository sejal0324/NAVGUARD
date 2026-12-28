"""Comprehensive unit & integration tests for M3.9 Experimental Evaluation Framework."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from telemetry_analysis.evaluation import (
    EvaluationConfig,
    EvaluationDataset,
    EvaluationError,
    GroundTruthEvent,
    NormalizedDetection,
    build_default_dataset_registry,
    build_evaluation_report,
    calculate_detection_latency,
    calculate_event_metrics,
    evaluate_dataset,
    evaluate_robustness_suite,
    evaluate_scenario_registry,
    load_ground_truth_for_dataset,
    match_detected_events,
    normalize_detector_records,
    wilson_confidence_interval,
)
from telemetry_analysis.fault_injection import (
    FaultScenarioConfig,
    inject_fault_scenario,
    inject_fault_scenarios,
)
from telemetry_analysis.loader import load_telemetry_csv
from telemetry_analysis.schema import INTEGRITY_V2_1_SCHEMA


def _gt(
    gt_id: str = "GT-1",
    *,
    scenario_id: str = "S1",
    fault_category: str = "gps_position_fault",
    fault_type: str = "gps_constant_offset",
    start_ns: int = 10_000_000_000,
    end_ns: int = 30_000_000_000,
    src_system: int | None = 1,
    src_component: int | None = 1,
    session_id: int | None = 0,
) -> GroundTruthEvent:
    return GroundTruthEvent(
        gt_id=gt_id,
        scenario_id=scenario_id,
        dataset_id="DS1",
        fault_category=fault_category,
        fault_type=fault_type,
        source_system=src_system,
        source_component=src_component,
        session_id=session_id,
        start_time_ns=start_ns,
        end_time_ns=end_ns,
    )


def _det(
    rid: str = "DIAG-0001",
    *,
    source_detector: str = "M3.8",
    correlation_type: str = "navigation_inconsistency",
    severity: str = "HIGH",
    strength: str = "MODERATE",
    start_ns: int | None = 10_500_000_000,
    end_ns: int | None = 30_000_000_000,
    src_system: int | None = 1,
    src_component: int | None = 1,
    session_id: int | None = 0,
    codes: tuple[str, ...] = ("NAV_POS_SUSTAINED_DIVERGENCE",),
    signals: tuple[str, ...] = ("gps", "estimator"),
    is_aggregate: bool = False,
) -> NormalizedDetection:
    return NormalizedDetection(
        record_id=rid,
        source_detector=source_detector,
        correlation_type=correlation_type,
        severity=severity,
        evidence_strength=strength,
        start_time_ns=start_ns,
        end_time_ns=end_ns,
        source_system=src_system,
        source_component=src_component,
        session_id=session_id,
        event_codes=codes,
        contributing_signals=signals,
        is_aggregate=is_aggregate,
        is_non_quality=True,
    )


def _write_synthetic_fault_csv(
    tmp_path: Path, name: str, *, inject_offset: bool = False, empty: bool = False, n_steps: int = 60
) -> Path:
    cols = INTEGRITY_V2_1_SCHEMA.columns
    if empty:
        df = pd.DataFrame(columns=cols)
        p = tmp_path / name
        df.to_csv(p, index=False)
        return p

    rows: list[dict[str, object]] = []
    lat0, lon0, alt0 = 47.397742, 8.545594, 500.0
    dt_ns = 50_000_000
    t0 = 1_000_000_000_000
    for i in range(n_steps):
        t_ns = t0 + i * dt_ns
        north = 4.0 * i * 0.05
        lat = lat0 + north / 111_132.0
        t_usec = t_ns // 1000
        t_ms = t_ns // 1_000_000

        def row(m: str, off: int) -> dict[str, object]:
            r = {c: np.nan for c in cols}
            ts = t_ns + off
            r["received_at_utc"] = f"2026-12-07T10:00:{(ts // 1_000_000_000) % 60:02d}.{(ts % 1_000_000_000) // 1000:06d}+00:00"
            r["received_mono_ns"] = ts
            r["message_type"] = m
            r["src_system"] = 1
            r["src_component"] = 1
            return r

        if i % 10 == 0:
            r = row("HEARTBEAT", 100_000)
            r.update({"hb_type": 2, "hb_autopilot": 12, "hb_base_mode": 157, "hb_system_status": 4})
            rows.append(r)
        if i % 4 == 0:
            r = row("SYS_STATUS", 200_000)
            r.update({"sys_sensors_present": 47, "sys_sensors_enabled": 47, "sys_sensors_health": 47, "sys_drop_rate_comm_pct": 0.0, "sys_errors_comm": 0})
            rows.append(r)
        r = row("ATTITUDE", 300_000)
        r.update({"time_boot_ms": t_ms, "roll_rad": 0.0, "pitch_rad": 0.0, "yaw_rad": 0.0, "roll_speed_rad_s": 0.0, "pitch_speed_rad_s": 0.0, "yaw_speed_rad_s": 0.0})
        rows.append(r)
        r = row("GLOBAL_POSITION_INT", 400_000)
        r.update({"time_boot_ms": t_ms, "gpos_latitude_deg": lat, "gpos_longitude_deg": lon0, "gpos_altitude_m": alt0, "gpos_relative_altitude_m": 10.0, "gpos_velocity_x_mps": 4.0, "gpos_velocity_y_mps": 0.0, "gpos_velocity_z_mps": 0.0, "gpos_heading_deg": 0.0})
        rows.append(r)
        r = row("LOCAL_POSITION_NED", 500_000)
        r.update({"time_boot_ms": t_ms, "position_x_m": north, "position_y_m": 0.0, "position_z_m": -10.0, "local_velocity_x_mps": 4.0, "local_velocity_y_mps": 0.0, "local_velocity_z_mps": 0.0})
        rows.append(r)
        if i % 2 == 0:
            r = row("ESTIMATOR_STATUS", 600_000)
            r.update({"time_usec": t_usec, "time_usec_domain": "boot_us", "est_flags": 831, "est_vel_ratio": 0.01, "est_pos_horiz_ratio": 0.01, "est_pos_vert_ratio": 0.01, "est_mag_ratio": 0.01, "est_hagl_ratio": 0.0, "est_tas_ratio": 0.0, "est_pos_horiz_accuracy_m": 0.15, "est_pos_vert_accuracy_m": 0.25})
            rows.append(r)
        r = row("HIGHRES_IMU", 700_000)
        upd = 63 | (448 if i % 4 == 0 else 0) | (6656 if i % 2 == 0 else 0)
        r.update({"time_usec": t_usec, "time_usec_domain": "boot_us", "accel_x_mps2": 0.0, "accel_y_mps2": 0.0, "accel_z_mps2": -9.80665, "gyro_x_rad_s": 0.0, "gyro_y_rad_s": 0.0, "gyro_z_rad_s": 0.0, "mag_x_gauss": 0.28, "mag_y_gauss": 0.0, "mag_z_gauss": 0.39, "abs_pressure_hpa": 954.6, "pressure_alt_m": alt0, "temperature_c": 20.0, "imu_fields_updated": upd})
        rows.append(r)
        r = row("GPS_RAW_INT", 800_000)
        gps_lat = lat + (30.0 / 111_132.0 if (inject_offset and 20 <= i < 40) else 0.0)
        r.update({"time_usec": t_usec, "time_usec_domain": "boot_us", "gps_fix_type": 3, "gps_latitude_deg": gps_lat, "gps_longitude_deg": lon0, "gps_altitude_m": alt0, "gps_velocity_mps": 4.0, "gps_course_deg": 0.0, "satellites_visible": 10, "gps_hdop": 0.8, "gps_vdop": 1.0, "gps_h_acc_m": 0.5, "gps_v_acc_m": 0.8, "gps_position_valid": True})
        rows.append(r)

    df = pd.DataFrame(rows, columns=cols)
    for col in (
        "received_mono_ns", "src_system", "src_component", "time_usec", "time_boot_ms",
        "gps_fix_type", "satellites_visible", "imu_fields_updated", "hb_type", "hb_autopilot",
        "hb_base_mode", "hb_system_status", "est_flags", "sys_sensors_present",
        "sys_sensors_enabled", "sys_sensors_health", "sys_errors_comm",
    ):
        df[col] = pd.to_numeric(df[col], errors="coerce").astype("Int64")
    df = df.sort_values("received_mono_ns", kind="mergesort").reset_index(drop=True)
    p = tmp_path / name
    df.to_csv(p, index=False)
    return p


# 1. Perfect event matching
def test_01_perfect_event_matching():
    gt = [_gt(start_ns=10_000_000_000, end_ns=30_000_000_000)]
    det = [_det(start_ns=10_000_000_000, end_ns=30_000_000_000)]
    m = match_detected_events(gt, det)
    assert len(m) == 1
    assert m[0].outcome == "TP"
    assert m[0].latency_s == 0.0
    assert m[0].overlap_ns == 20_000_000_000


# 2. Missed event
def test_02_missed_event():
    gt = [_gt()]
    m = match_detected_events(gt, [])
    assert len(m) == 1
    assert m[0].outcome == "FN"
    assert m[0].primary_record_id is None


# 3. False-positive event
def test_03_false_positive_event():
    det = [_det(start_ns=50_000_000_000, end_ns=55_000_000_000)]
    m = match_detected_events([], det)
    assert len(m) == 1
    assert m[0].outcome == "FP"
    assert m[0].gt_id is None


# 4. Duplicate detection suppression
def test_04_duplicate_detection_suppression():
    gt = [_gt(start_ns=10_000_000_000, end_ns=30_000_000_000)]
    d1 = _det("D1", start_ns=10_500_000_000, end_ns=29_500_000_000, codes=("NAV_POS_SUSTAINED_DIVERGENCE",))
    d2 = _det("D2", start_ns=11_000_000_000, end_ns=11_200_000_000, codes=("NAV_HOST_RESIDUAL_RATE_SINGLE_SPIKE",))
    d3 = _det("D3", start_ns=15_000_000_000, end_ns=15_500_000_000, codes=("NAV_HOST_RESIDUAL_RATE_SUSTAINED",))
    m = match_detected_events(gt, [d2, d1, d3])
    assert [x.outcome for x in m] == ["TP"]
    assert m[0].primary_record_id == "D1"
    assert set(m[0].duplicate_record_ids) == {"D2", "D3"}


# 5. Multiple diagnostic events for one fault (timed primary + companion aggregate)
def test_05_multiple_diagnostics_for_one_fault():
    gt = [_gt(fault_category="gps_data_quality", fault_type="gps_missing_data")]
    timed = _det(
        "DIAG-0002", correlation_type="telemetry_quality_issue",
        codes=("MS_QUAL_GPS_STREAM_GAP",), signals=("telemetry_quality",),
    )
    agg = _det(
        "DIAG-0001", correlation_type="telemetry_quality_issue",
        start_ns=None, end_ns=None, codes=("NAV_GPS_INVALID_FIX_EXCLUDED",),
        signals=("telemetry_quality",), is_aggregate=True,
    )
    m = match_detected_events(gt, [agg, timed])
    assert [x.outcome for x in m] == ["TP"]
    assert m[0].primary_record_id == "DIAG-0002"
    assert m[0].secondary_record_ids == ("DIAG-0001",)


# 6. Incompatible event categories
def test_06_incompatible_event_categories():
    gt = [_gt(fault_category="imu_accel", fault_type="imu_accel_bias")]
    mag_det = _det(
        "DIAG-MAG", correlation_type="single_sensor_anomaly",
        codes=("MS_MAG_NORM_ANOMALY",), signals=("magnetometer",),
    )
    m = match_detected_events(gt, [mag_det])
    outcomes = Counter_outcomes = {x.outcome for x in m}
    assert outcomes == {"FN", "FP"}


# 7. Temporal overlap (no overlap -> FN + FP)
def test_07_temporal_overlap_required():
    gt = [_gt(start_ns=10_000_000_000, end_ns=20_000_000_000)]
    far_det = _det(start_ns=30_000_000_000, end_ns=35_000_000_000)
    m = match_detected_events(gt, [far_det], config=EvaluationConfig(onset_tolerance_ns=1_000_000_000, end_tolerance_ns=1_000_000_000))
    assert {x.outcome for x in m} == {"FN", "FP"}


# 8. Onset tolerance boundary
def test_08_onset_tolerance_controls_matching():
    gt = [_gt(start_ns=10_000_000_000, end_ns=20_000_000_000)]
    # Starts 1.5 s after GT end: matches with 2.0s end_tolerance, misses with 1.0s
    edge = _det(start_ns=21_500_000_000, end_ns=25_000_000_000)
    m_pass = match_detected_events(gt, [edge], config=EvaluationConfig(end_tolerance_ns=2_000_000_000))
    m_fail = match_detected_events(gt, [edge], config=EvaluationConfig(end_tolerance_ns=1_000_000_000))
    assert m_pass[0].outcome == "TP"
    assert {x.outcome for x in m_fail} == {"FN", "FP"}


# 9 & 10. Source and session isolation
def test_09_and_10_source_and_session_isolation():
    gt = [_gt(src_system=1, src_component=1, session_id=0)]
    diff_src = _det("D-SYS2", src_system=2, src_component=1, session_id=0)
    diff_sess = _det("D-SESS1", src_system=1, src_component=1, session_id=1)
    m = match_detected_events(gt, [diff_src, diff_sess])
    assert [x.outcome for x in m] == ["FN", "FP", "FP"]


# 11. Negative detection latency preserved without clamping
def test_11_negative_detection_latency_preserved():
    gt = [_gt(fault_category="gps_data_quality", start_ns=10_000_000_000, end_ns=20_000_000_000)]
    gap = _det(
        "D-GAP", correlation_type="telemetry_quality_issue",
        start_ns=9_964_000_000, end_ns=20_050_000_000,
        codes=("MS_QUAL_GPS_STREAM_GAP",), signals=("telemetry_quality",),
    )
    lat = calculate_detection_latency(gt[0], gap)
    assert lat is not None and lat == pytest.approx(-0.036, abs=1e-6)
    m = match_detected_events(gt, [gap])
    assert m[0].outcome == "TP"
    assert m[0].latency_s is not None and m[0].latency_s < 0.0


# 12 & 13. Undefined precision/recall denominators & zero false positives
def test_12_and_13_undefined_denominators_and_zero_fp():
    m_empty = calculate_event_metrics(
        [], [], [],
        detector_name="M3.8", detector_version="M3.8-v1",
        datasets_evaluated=0, normal_flights_evaluated=0, fault_scenarios_evaluated=0,
        fault_scenarios_detected=0, normal_flight_fp_count=0, total_normal_flight_hours=0.0,
    )
    assert m_empty.precision is None
    assert m_empty.recall is None
    assert m_empty.f1 is None
    assert m_empty.precision_ci_95 is None
    assert m_empty.false_positive_metrics["fp_per_normal_flight"] is None

    # Only FNs -> tp+fp=0 -> precision undefined, recall=0.0
    m_fn = calculate_event_metrics(
        match_detected_events([_gt()], []), [_gt()], [],
        detector_name="M3.8", detector_version="M3.8-v1",
        datasets_evaluated=2, normal_flights_evaluated=1, fault_scenarios_evaluated=1,
        fault_scenarios_detected=0, normal_flight_fp_count=0, total_normal_flight_hours=0.1,
    )
    assert m_fn.precision is None
    assert m_fn.recall == 0.0
    assert m_fn.false_positive_metrics["fp_per_normal_flight"] == 0.0


# 14 & 15. Multiple fault episodes & overlapping fault intervals
def test_14_and_15_multiple_and_overlapping_fault_intervals():
    g_gps = _gt("GT-GPS", fault_category="gps_position_fault", start_ns=10_000_000_000, end_ns=30_000_000_000)
    g_imu = _gt("GT-IMU", fault_category="imu_accel", fault_type="imu_accel_bias", start_ns=15_000_000_000, end_ns=25_000_000_000)
    g_later = _gt("GT-GYRO", fault_category="imu_gyro", fault_type="imu_gyro_bias", start_ns=50_000_000_000, end_ns=70_000_000_000)

    d_gps = _det("D-GPS", start_ns=10_200_000_000, end_ns=30_000_000_000, codes=("NAV_POS_SUSTAINED_DIVERGENCE",), signals=("gps", "estimator"))
    d_imu = _det("D-IMU", start_ns=15_000_000_000, end_ns=25_000_000_000, codes=("MS_IMU_ACCEL_SUSTAINED_RESIDUAL",), signals=("imu_accel",))
    d_gyro = _det("D-GYRO", start_ns=50_000_000_000, end_ns=70_000_000_000, codes=("MS_IMU_GYRO_ATT_RATE_INCONSISTENCY",), signals=("imu_gyro", "estimator"))

    matches = match_detected_events([g_gps, g_imu, g_later], [d_gps, d_imu, d_gyro])
    assert [m.outcome for m in matches] == ["TP", "TP", "TP"]
    by_gt = {m.gt_id: m.primary_record_id for m in matches}
    assert by_gt == {"GT-GPS": "D-GPS", "GT-IMU": "D-IMU", "GT-GYRO": "D-GYRO"}


# 16. Missing ground truth raises explicit error
def test_16_missing_ground_truth_raises(tmp_path: Path):
    entry = EvaluationDataset(
        dataset_id="missing_gt", scenario_id="S_miss",
        dataset_path=tmp_path / "x.csv", dataset_profile="integrity_v2.1",
        split="development", label_kind="injected_fault", flight_status="airborne_flight",
        has_ground_truth=True, has_injection_metadata=False, metadata_path=tmp_path / "missing.manifest.json",
        eligible_for_evaluation=True,
    )
    with pytest.raises(EvaluationError):
        load_ground_truth_for_dataset(entry)


# 17. Malformed metadata raises explicit error
def test_17_malformed_metadata_raises(tmp_path: Path):
    bad_meta = tmp_path / "bad.manifest.json"
    bad_meta.write_text('{"fault_type": "gps_constant_offset"}')  # missing timestamps
    entry = EvaluationDataset(
        dataset_id="bad_meta", scenario_id="S_bad",
        dataset_path=tmp_path / "x.csv", dataset_profile="integrity_v2.1",
        split="development", label_kind="injected_fault", flight_status="airborne_flight",
        has_ground_truth=True, has_injection_metadata=True, metadata_path=bad_meta,
        eligible_for_evaluation=True,
    )
    with pytest.raises(EvaluationError):
        load_ground_truth_for_dataset(entry)


# 18. Dataset hash mismatch caught
def test_18_dataset_hash_mismatch_rejected(tmp_path: Path):
    p = _write_synthetic_fault_csv(tmp_path, "h.csv")
    entry = EvaluationDataset(
        dataset_id="hash_bad", scenario_id="S_hash",
        dataset_path=p, expected_sha256="0" * 64, dataset_profile="integrity_v2.1",
        split="development", label_kind="normal_flight", flight_status="airborne_flight",
        has_ground_truth=False, has_injection_metadata=False, eligible_for_evaluation=True,
    )
    with pytest.raises(EvaluationError, match="SHA-256 mismatch"):
        evaluate_dataset(entry)


# 19 & 20. Development vs held-out separation + reproducibility
def test_19_and_20_dev_vs_heldout_and_reproducibility(tmp_path: Path):
    reg = build_default_dataset_registry(".")
    by_id = {d.dataset_id: d for d in reg}
    assert by_id["run01_normal_flight"].split == "calibration"
    assert by_id["stage_a_A"].split == "development"
    assert by_id["run02_heldout_flight"].split == "held_out"
    assert by_id["run02_heldout_flight"].eligible_for_evaluation is True
    assert by_id["run03_heldout_flight"].split == "held_out"
    assert by_id["run03_heldout_flight"].eligible_for_evaluation is True
    assert by_id["m3_9_2_A1_run02_baro_bias"].split == "held_out"
    assert by_id["m3_9_2_A1_run02_baro_bias"].evaluation_group == "heldout_unseen_fault"
    assert by_id["m3_9_2_B1_run02_gps_constant_offset"].split == "held_out"
    assert by_id["m3_9_2_B1_run02_gps_constant_offset"].evaluation_group == "heldout_known_replication"
    assert by_id["stage_b_gps_stuck_handshake"].eligible_for_evaluation is False

    # Held-out evaluation across real held-out subset preserves category separation & m3_9_fully_validated=False
    rep_heldout = evaluate_scenario_registry(
        [
            by_id["run02_heldout_flight"],
            by_id["m3_9_2_A1_run02_baro_bias"],
            by_id["m3_9_2_A5_run02_gps_plus_baro"],
            by_id["m3_9_2_B1_run02_gps_constant_offset"],
        ],
        run_robustness=False,
    )
    assert rep_heldout.m3_8_metrics.datasets_evaluated == 4
    assert rep_heldout.m3_8_metrics.normal_flights_evaluated == 1
    assert rep_heldout.m3_8_metrics.tp == 3
    assert rep_heldout.m3_8_metrics.false_positive_metrics["fp_on_normal_flights"] == 0
    assert rep_heldout.m3_4_1_metrics.tp == 2
    assert set(rep_heldout.comparison["category_breakdown"].keys()) == {
        "heldout_known_replication",
        "heldout_normal",
        "heldout_unseen_fault",
    }
    assert rep_heldout.independent_validation_status["m3_9_fully_validated"] is False

    # Synthetic deterministic reproducibility check
    csv_p = _write_synthetic_fault_csv(tmp_path, "syn_fault.csv", inject_offset=True)
    sha = hashlib.sha256(csv_p.read_bytes()).hexdigest()
    gt = GroundTruthEvent(
        gt_id="GT-SYN", scenario_id="SYN_1", dataset_id="syn1",
        fault_category="gps_position_fault", fault_type="gps_constant_offset",
        source_system=1, source_component=1, session_id=0,
        start_time_ns=1_001_000_000_000, end_time_ns=1_002_000_000_000,
    )
    syn_entry = EvaluationDataset(
        dataset_id="syn1", scenario_id="SYN_1", dataset_path=csv_p, expected_sha256=sha,
        dataset_profile="integrity_v2.1", split="held_out", label_kind="injected_fault",
        flight_status="airborne_flight", has_ground_truth=True, has_injection_metadata=False,
        eligible_for_evaluation=True, ground_truth_events=(gt,),
    )
    r1 = evaluate_scenario_registry([syn_entry], run_robustness=False)
    r2 = evaluate_scenario_registry([syn_entry], run_robustness=False)
    assert build_evaluation_report(r1)["m3_8_metrics"] == build_evaluation_report(r2)["m3_8_metrics"]
    assert r1.m3_8_metrics.tp == 1


# 21 & 22. Missing telemetry & stale telemetry robustness
def test_21_and_22_robustness_missing_and_stale_telemetry():
    rob = evaluate_robustness_suite()
    assert rob["all_passed"] is True
    by_id = {c["check_id"]: c for c in rob["checks"]}
    assert by_id["missing_streams"]["passed"] is True
    assert by_id["missing_streams"]["overall_status"] == "insufficient_evidence"
    assert by_id["stale_telemetry_gap"]["passed"] is True
    assert by_id["stale_telemetry_gap"]["overall_status"] == "quality_advisory"


# 23. Empty dataset handled cleanly without crashing
def test_23_empty_dataset(tmp_path: Path):
    empty_p = _write_synthetic_fault_csv(tmp_path, "empty.csv", empty=True)
    entry = EvaluationDataset(
        dataset_id="empty", scenario_id="EMPTY", dataset_path=empty_p,
        dataset_profile="integrity_v2.1", split="development", label_kind="archival",
        flight_status="unknown", has_ground_truth=False, has_injection_metadata=False,
        eligible_for_evaluation=True,
    )
    res = evaluate_dataset(entry)
    assert res["row_count"] == 0
    assert res["m3_8_status"] == "insufficient_evidence"
    assert any("MS_QUAL_MISSING_REQUIRED_STREAMS" in r.event_codes for r in res["m3_8_records"])


# 24. Insufficient sample size for P95 latency
def test_24_insufficient_sample_size_for_p95():
    gts = [_gt(f"G-{i}", start_ns=i * 10_000_000_000, end_ns=i * 10_000_000_000 + 5_000_000_000) for i in range(1, 6)]
    dets = [_det(f"D-{i}", start_ns=i * 10_000_000_000 + 100_000_000, end_ns=i * 10_000_000_000 + 4_000_000_000) for i in range(1, 6)]
    matches = match_detected_events(gts, dets)
    m = calculate_event_metrics(
        matches, gts, dets,
        detector_name="M3.8", detector_version="M3.8-v1",
        datasets_evaluated=5, normal_flights_evaluated=0, fault_scenarios_evaluated=5,
        fault_scenarios_detected=5, normal_flight_fp_count=0, total_normal_flight_hours=0.0,
        config=EvaluationConfig(min_p95_samples=20),
    )
    assert m.latency_stats_s["count"] == 5
    assert m.latency_stats_s["p95"] is None
    assert "Undefined" in m.latency_stats_s["p95_note"]
    assert wilson_confidence_interval(5, 5) == (0.5655, 1.0)


# 25. Direct comparison between M3.4.1 and M3.8 on identical dataset/GT population
def test_25_m341_vs_m38_identical_population_comparison(tmp_path: Path):
    # Dataset with IMU accel spike where M3.4.1 is blind (FN) and M3.8 succeeds (TP)
    p = _write_synthetic_fault_csv(tmp_path, "imu_spike.csv", inject_offset=False)
    df = pd.read_csv(p)
    imu_idx = df.index[df["message_type"] == "HIGHRES_IMU"]
    df.loc[imu_idx[25:30], "accel_z_mps2"] = -9.80665 + 12.0
    for col in (
        "received_mono_ns", "src_system", "src_component", "time_usec", "time_boot_ms",
        "gps_fix_type", "satellites_visible", "imu_fields_updated", "hb_type", "hb_autopilot",
        "hb_base_mode", "hb_system_status", "est_flags", "sys_sensors_present",
        "sys_sensors_enabled", "sys_sensors_health", "sys_errors_comm",
    ):
        df[col] = pd.to_numeric(df[col], errors="coerce").astype("Int64")
    df.to_csv(p, index=False)

    t0 = int(df.loc[imu_idx[25], "received_mono_ns"])
    t1 = int(df.loc[imu_idx[29], "received_mono_ns"])
    gt = GroundTruthEvent(
        gt_id="GT-SPIKE", scenario_id="SYN_SPIKE", dataset_id="syn_spike",
        fault_category="imu_accel", fault_type="imu_accel_spike",
        source_system=1, source_component=1, session_id=0,
        start_time_ns=t0, end_time_ns=t1,
    )
    entry = EvaluationDataset(
        dataset_id="syn_spike", scenario_id="SYN_SPIKE", dataset_path=p,
        dataset_profile="integrity_v2.1", split="development", label_kind="injected_fault",
        flight_status="airborne_flight", has_ground_truth=True, has_injection_metadata=False,
        eligible_for_evaluation=True, ground_truth_events=(gt,),
    )
    rep = evaluate_scenario_registry([entry], run_robustness=False)
    assert rep.comparison["evaluation_population_identical"] is True
    assert rep.comparison["m3_4_1_tp"] == 0
    assert rep.comparison["m3_4_1_fn"] == 1
    assert rep.comparison["m3_8_tp"] == 1
    assert rep.comparison["m3_8_fn"] == 0
    assert rep.comparison["m3_4_1_missed_scenarios"] == ["SYN_SPIKE"]


def test_26_aborted_run02_classified_as_rejected_and_excluded(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    aborted_csv = data_dir / "baseline_normal_run02_flight_20261207.csv"
    aborted_csv.write_text("col\n1\n")
    (data_dir / "baseline_normal_run02_flight_20261207.meta.json").write_text(
        json.dumps({"status": "PREFLIGHT_FAILED", "abort_reason": "No fresh PX4 autopilot HEARTBEAT received."})
    )
    unprovenanced_csv = data_dir / "baseline_normal_run03_flight_fake.csv"
    unprovenanced_csv.write_text("col\n1\n")

    reg = build_default_dataset_registry(tmp_path)
    by_id = {d.dataset_id: d for d in reg}
    assert "rejected_baseline_normal_run02_flight_20261207" in by_id
    rej = by_id["rejected_baseline_normal_run02_flight_20261207"]
    assert rej.eligible_for_evaluation is False
    assert rej.label_kind == "archival"
    assert rej.flight_status == "stationary_ground"
    assert "PREFLIGHT_FAILED" in (rej.exclusion_reason or "")
    assert "rejected_baseline_normal_run03_flight_fake" in by_id
    assert by_id["rejected_baseline_normal_run03_flight_fake"].eligible_for_evaluation is False
    assert by_id["run02_heldout_flight"].eligible_for_evaluation is False
    assert by_id["run03_heldout_flight"].eligible_for_evaluation is False

    # Verify real repository registry keeps aborted Run02 excluded and admits validated nominal Run02 & Run03
    real_reg = build_default_dataset_registry(".")
    real_by_id = {d.dataset_id: d for d in real_reg}
    assert real_by_id["rejected_baseline_normal_run02_flight_20261207"].eligible_for_evaluation is False
    run02 = real_by_id["run02_heldout_flight"]
    assert run02.eligible_for_evaluation is True
    assert run02.split == "held_out"
    assert run02.flight_status == "airborne_flight"
    assert run02.dataset_path.name == "baseline_normal_run02_flight_20261207_final_retry.csv"
    assert run02.expected_sha256 == "c08aac310edda89b66ba12ed09ea0f1d5ed046c41875653840c8f0fca28295a1"
    run03 = real_by_id["run03_heldout_flight"]
    assert run03.eligible_for_evaluation is True
    assert run03.split == "held_out"
    assert run03.flight_status == "airborne_flight"
    assert run03.dataset_path.name == "baseline_normal_run03_flight_20261207.csv"
    assert run03.expected_sha256 == "10178225d76e4baba1a77549ab4910ed661b80a51cce34a7cbdd3b7f698132fb"


def test_27_m392_leakage_guard_category_separation_and_combined_independence(tmp_path: Path):
    # 1. Anti-leakage registry guard rejects M3.9.2 manifests sourced from Run01 calibration SHA-256
    m392_dir = tmp_path / "data/experiments/m3_9_2"
    m392_dir.mkdir(parents=True)
    leaked_csv = _write_synthetic_fault_csv(m392_dir, "leaked_run01.csv", inject_offset=True)
    leaked_sha = hashlib.sha256(leaked_csv.read_bytes()).hexdigest()
    (m392_dir / "leaked_run01.manifest.json").write_text(
        json.dumps(
            {
                "fault_type": "gps_constant_offset",
                "evaluation_group": "heldout_unseen_fault",
                "source_dataset_sha256": "9f0800f9a0bced54f13daad37535b7278b2324092f222c74eee736ea4071a730",
                "generated_dataset_sha256": leaked_sha,
                "start_timestamp_mono_ns": 1_001_000_000_000,
                "end_timestamp_mono_ns": 1_002_000_000_000,
            }
        )
    )
    reg = build_default_dataset_registry(tmp_path)
    by_id = {d.dataset_id: d for d in reg}
    assert by_id["leaked_run01"].eligible_for_evaluation is False
    assert by_id["leaked_run01"].split == "development"
    assert "data-leakage guard" in (by_id["leaked_run01"].exclusion_reason or "")

    # 2. Combined-fault causal independence vs off-window separation on synthetic telemetry
    base_csv = _write_synthetic_fault_csv(tmp_path, "base_syn.csv", n_steps=160, inject_offset=False)
    ds_base = load_telemetry_csv(base_csv)
    df = ds_base.dataframe
    gps_idx = [int(i) for i in df.index[df["message_type"] == "GPS_RAW_INT"]]
    imu_idx = [int(i) for i in df.index[df["message_type"] == "HIGHRES_IMU"]]

    concurrent = inject_fault_scenarios(
        ds_base,
        (
            FaultScenarioConfig(
                scenario_id="g_conc",
                scenario_name="GPS",
                description="GPS offset",
                fault_type="gps_constant_offset",
                start_row=gps_idx[20],
                end_row=gps_idx[50],
                params={"offset_north_m": 0.0, "offset_east_m": -20.0},
            ),
            FaultScenarioConfig(
                scenario_id="b_conc",
                scenario_name="Baro",
                description="Baro bias",
                fault_type="baro_bias",
                start_row=imu_idx[20],
                end_row=imu_idx[50],
                params={"bias_m": 7.5},
            ),
        ),
        allow_overlaps=False,
        combined_scenario_id="syn_conc",
        combined_fault_type="gps_plus_baro",
        evaluation_group="heldout_unseen_fault",
    )
    separated = inject_fault_scenarios(
        ds_base,
        (
            FaultScenarioConfig(
                scenario_id="g_sep",
                scenario_name="GPS early",
                description="GPS offset early",
                fault_type="gps_constant_offset",
                start_row=gps_idx[10],
                end_row=gps_idx[35],
                params={"offset_north_m": 0.0, "offset_east_m": -20.0},
            ),
            FaultScenarioConfig(
                scenario_id="b_sep",
                scenario_name="Baro late (>10 s apart)",
                description="Baro bias later",
                fault_type="baro_bias",
                start_row=imu_idx[110],
                end_row=imu_idx[145],
                params={"bias_m": 7.5},
            ),
        ),
        allow_overlaps=False,
        combined_scenario_id="syn_sep",
        combined_fault_type="gps_plus_baro",
        evaluation_group="heldout_unseen_fault",
    )

    from telemetry_analysis.multisensor_detector import analyze_multisensor_navigation

    det_conc = analyze_multisensor_navigation(concurrent.dataset)
    det_sep = analyze_multisensor_navigation(separated.dataset)
    assert any(d.correlation_type == "multi_sensor_corroborated_anomaly" and d.severity == "CRITICAL" for d in det_conc.correlated_diagnostics)
    assert not any(d.correlation_type == "multi_sensor_corroborated_anomaly" for d in det_sep.correlated_diagnostics)

    # 3. Four-category separation keeps undefined denominators as None
    entries = []
    for did, split, lk, grp, has_off in (
        ("c_dev", "development", "injected_fault", "development_fault_benchmark", True),
        ("c_rep", "held_out", "injected_fault", "heldout_known_replication", True),
        ("c_uns", "held_out", "injected_fault", "heldout_unseen_fault", True),
        ("c_norm", "held_out", "normal_flight", "heldout_normal", False),
    ):
        cp = _write_synthetic_fault_csv(tmp_path, f"{did}.csv", inject_offset=has_off)
        gt = (
            (_gt(f"GT-{did}", scenario_id=did, start_ns=1_001_000_000_000, end_ns=1_002_000_000_000),)
            if has_off
            else ()
        )
        entries.append(
            EvaluationDataset(
                dataset_id=did, scenario_id=did, dataset_path=cp, dataset_profile="integrity_v2.1",
                split=split, label_kind=lk, flight_status="airborne_flight", evaluation_group=grp,
                has_ground_truth=has_off, has_injection_metadata=False, eligible_for_evaluation=True,
                ground_truth_events=gt,
            )
        )
    rep = evaluate_scenario_registry(entries, run_robustness=False)
    brk = rep.comparison["category_breakdown"]
    assert set(brk.keys()) == {"development_fault_benchmark", "heldout_known_replication", "heldout_unseen_fault", "heldout_normal"}
    assert brk["heldout_normal"]["m3_8"]["precision"] is None
    assert brk["heldout_normal"]["m3_8"]["recall"] is None
    assert brk["heldout_unseen_fault"]["m3_8"]["false_positive_metrics"]["fp_per_normal_flight"] is None
