import hashlib
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from telemetry_analysis.alignment import (
    AlignmentConfig,
    AlignmentError,
    align_reference_stream,
    segment_host_sessions,
    select_alignment_clock,
    validate_clock_compatibility,
)
from telemetry_analysis.loader import TelemetryDataset, load_telemetry_csv
from telemetry_analysis.schema import (
    INTEGRITY_V2_1_SCHEMA,
    INTEGRITY_V2_SCHEMA,
    LEGACY_V1_SCHEMA,
)


def _make_dataset(profile, rows: list[dict[str, object]]) -> TelemetryDataset:
    data: dict[str, list[object]] = {col: [] for col in profile.columns}
    for row in rows:
        for col in profile.columns:
            if col in row and row[col] is not None:
                data[col].append(row[col])
            elif col in profile.string_columns or col in profile.boolean_columns:
                data[col].append(pd.NA)
            else:
                data[col].append(np.nan)

    df = pd.DataFrame(data, columns=list(profile.columns))
    for col in profile.boolean_columns:
        df[col] = df[col].astype("boolean")

    int_dtypes = {
        "received_mono_ns": "UInt64",
        "time_usec": "UInt64",
        "time_boot_ms": "UInt32",
        "src_system": "UInt8",
        "src_component": "UInt8",
        "gps_fix_type": "UInt8",
        "satellites_visible": "UInt8",
        "imu_fields_updated": "UInt16",
        "hb_type": "UInt8",
        "hb_autopilot": "UInt8",
        "hb_base_mode": "UInt8",
        "hb_custom_mode": "UInt32",
        "hb_px4_main_mode": "UInt8",
        "hb_px4_sub_mode": "UInt8",
        "hb_system_status": "UInt8",
        "hb_mavlink_version": "UInt8",
        "est_flags": "UInt16",
        "sys_sensors_present": "UInt32",
        "sys_sensors_enabled": "UInt32",
        "sys_sensors_health": "UInt32",
        "sys_sensors_present_extended": "UInt32",
        "sys_sensors_enabled_extended": "UInt32",
        "sys_sensors_health_extended": "UInt32",
        "sys_battery_remaining_pct": "Int8",
        "sys_errors_comm": "UInt16",
    }
    for col, dt in int_dtypes.items():
        if col in df.columns:
            df[col] = df[col].astype(dt)

    return TelemetryDataset(
        dataframe=df,
        schema_version=profile.version,
        schema_profile=profile,
        source_path=Path("synthetic.csv"),
        metadata={
            "num_records": len(df),
            "num_columns": len(df.columns),
            "schema_version": profile.version,
            "schema_description": profile.description,
            "column_validation_status": "VALID",
            "missing_value_count": int(df.isna().sum().sum()),
            "invalid_numeric_count": 0,
            "invalid_boolean_count": 0,
            "columns": profile.columns,
            "timestamp_domains": dict(profile.timestamp_domains),
        },
    )


def test_supported_schemas_clock_selection_and_legacy_rejection():
    v1_ds = _make_dataset(
        LEGACY_V1_SCHEMA,
        [
            {
                "received_at_utc": "2026-12-07T00:00:00+00:00",
                "message_type": "GPS_RAW_INT",
                "time_usec": 1000,
                "gps_fix_type": 3,
            },
            {
                "received_at_utc": "2026-12-07T00:00:00.010000+00:00",
                "message_type": "GLOBAL_POSITION_INT",
                "time_boot_ms": 100,
            },
        ],
    )
    # Rejected by default
    with pytest.raises(AlignmentError, match="allow_legacy_utc_fallback=True"):
        select_alignment_clock(v1_ds, AlignmentConfig())
    with pytest.raises(AlignmentError, match="allow_legacy_utc_fallback=True"):
        align_reference_stream(v1_ds, "GPS_RAW_INT", ("GLOBAL_POSITION_INT",))

    # Permitted explicitly as degraded
    clock, degraded = select_alignment_clock(
        v1_ds, AlignmentConfig(allow_legacy_utc_fallback=True)
    )
    assert clock == "received_at_utc"
    assert degraded is True

    v2_ds = _make_dataset(INTEGRITY_V2_SCHEMA, [])
    v21_ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, [])
    assert select_alignment_clock(v2_ds, AlignmentConfig()) == ("received_mono_ns", False)
    assert select_alignment_clock(v21_ds, AlignmentConfig()) == ("received_mono_ns", False)

    # All received_mono_ns missing in v2.1 follows same default-reject / fallback rule
    v21_no_mono = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            {
                "received_at_utc": "2026-12-07T00:00:00+00:00",
                "message_type": "ATTITUDE",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 100,
            }
        ],
    )
    with pytest.raises(AlignmentError, match="no valid timestamps"):
        select_alignment_clock(v21_no_mono, AlignmentConfig())
    assert select_alignment_clock(
        v21_no_mono, AlignmentConfig(allow_legacy_utc_fallback=True)
    ) == ("received_at_utc", True)


def test_legacy_v1_and_v2_alignment_end_to_end():
    v1_ds = _make_dataset(
        LEGACY_V1_SCHEMA,
        [
            {
                "received_at_utc": "2026-12-07T00:00:00.000000+00:00",
                "message_type": "GLOBAL_POSITION_INT",
                "time_boot_ms": 1000,
                "latitude_deg": 47.0,
                "longitude_deg": 8.0,
                "altitude_m": 488.0,
            },
            {
                "received_at_utc": "2026-12-07T00:00:00.025000+00:00",
                "message_type": "GPS_RAW_INT",
                "time_usec": 1_000_000,
                "latitude_deg": 47.0001,
                "longitude_deg": 8.0001,
                "altitude_m": 489.0,
                "gps_fix_type": 3,
            },
        ],
    )
    v1_res = align_reference_stream(
        v1_ds,
        "GPS_RAW_INT",
        ("GLOBAL_POSITION_INT",),
        AlignmentConfig(allow_legacy_utc_fallback=True),
    )
    assert v1_res.is_degraded_clock is True
    assert v1_res.alignment_clock == "received_at_utc"
    assert len(v1_res.aligned_frame) == 1
    assert bool(v1_res.aligned_frame.loc[0, "global_position_int__matched"]) is True
    assert int(v1_res.aligned_frame.loc[0, "global_position_int__age_ns"]) == 25_000_000
    assert v1_res.aligned_frame.loc[0, "ref_latitude_deg"] == pytest.approx(47.0001)
    assert v1_res.aligned_frame.loc[0, "global_position_int__latitude_deg"] == pytest.approx(47.0)

    v2_ds = _make_dataset(
        INTEGRITY_V2_SCHEMA,
        [
            {
                "received_at_utc": "2026-12-07T00:00:00+00:00",
                "received_mono_ns": 1_000_000_000,
                "message_type": "GLOBAL_POSITION_INT",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 1000,
                "gpos_latitude_deg": 47.5,
            },
            {
                "received_at_utc": "2026-12-07T00:00:00.010000+00:00",
                "received_mono_ns": 1_010_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_000_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_latitude_deg": 47.5001,
            },
        ],
    )
    v2_res = align_reference_stream(v2_ds, "GPS_RAW_INT", ("GLOBAL_POSITION_INT",))
    assert v2_res.is_degraded_clock is False
    assert v2_res.alignment_clock == "received_mono_ns"
    assert bool(v2_res.aligned_frame.loc[0, "global_position_int__matched"]) is True
    assert int(v2_res.aligned_frame.loc[0, "global_position_int__age_ns"]) == 10_000_000


def test_backward_asof_no_future_leak_and_no_interpolation():
    base_ns = (1 << 53) + 1000  # > 2^53 to verify exact int age precision
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            # First GPS arrives BEFORE any HEARTBEAT -> must stay unmatched (no future leak)
            {
                "received_mono_ns": base_ns,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "gps_latitude_deg": 47.0,
            },
            {
                "received_mono_ns": base_ns + 50_000_000,
                "message_type": "HEARTBEAT",
                "src_system": 1,
                "src_component": 1,
                "hb_autopilot": 12,
                "hb_px4_main_mode": 4,
            },
            # Second GPS arrives after HEARTBEAT -> matches backward with exact age
            {
                "received_mono_ns": base_ns + 123_456_789,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 2000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
                "gps_latitude_deg": 47.1,
            },
        ],
    )

    res = align_reference_stream(ds, "GPS_RAW_INT", ("HEARTBEAT",))
    af = res.aligned_frame

    assert bool(af.loc[0, "heartbeat__matched"]) is False
    assert pd.isna(af.loc[0, "heartbeat__hb_px4_main_mode"])
    assert pd.isna(af.loc[0, "heartbeat__age_ns"])
    assert bool(af.loc[1, "heartbeat__matched"]) is True
    assert int(af.loc[1, "heartbeat__hb_px4_main_mode"]) == 4
    assert int(af.loc[1, "heartbeat__age_ns"]) == 73_456_789


def test_tolerance_boundaries_and_per_message_tolerances():
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            {
                "received_mono_ns": 1_000_000_000,
                "message_type": "GLOBAL_POSITION_INT",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 1000,
                "gpos_latitude_deg": 47.0,
            },
            {
                "received_mono_ns": 1_000_000_000,
                "message_type": "ESTIMATOR_STATUS",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_000_000,
                "time_usec_domain": "boot_us",
                "est_flags": 319,
            },
            # Exact boundary for default_tolerance_ns=100ms, stale at +1ns on next GPS
            {
                "received_mono_ns": 1_100_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_100_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
            },
            {
                "received_mono_ns": 1_100_000_001,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1_200_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
            },
        ],
    )

    cfg = AlignmentConfig(
        default_tolerance_ns=100_000_000,
        state_context_tolerance_ns=500_000_000,
        per_message_tolerances_ns={"ESTIMATOR_STATUS": 250_000_000},
    )
    res = align_reference_stream(
        ds, "GPS_RAW_INT", ("GLOBAL_POSITION_INT", "ESTIMATOR_STATUS"), cfg
    )
    af = res.aligned_frame

    # Row 0: age == 100_000_000 (exact boundary) -> matched for both
    assert bool(af.loc[0, "global_position_int__matched"]) is True
    assert bool(af.loc[0, "estimator_status__matched"]) is True
    # Row 1: age == 100_000_001 -> stale for GPS->GPOS (100ms tol), still valid for EKF (250ms tol)
    assert bool(af.loc[1, "global_position_int__matched"]) is False
    assert bool(af.loc[1, "estimator_status__matched"]) is True
    assert res.diagnostics["per_target"]["GLOBAL_POSITION_INT"]["stale_excluded_count"] == 1
    assert res.diagnostics["per_target"]["ESTIMATOR_STATUS"]["stale_excluded_count"] == 0


def test_duplicate_timestamps_out_of_order_and_session_boundaries():
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            # Duplicate timestamp on ATTITUDE -> latest arrival at t=100ms wins
            {
                "received_mono_ns": 100_000_000,
                "message_type": "ATTITUDE",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 100,
                "roll_rad": 0.1,
            },
            {
                "received_mono_ns": 100_000_000,
                "message_type": "ATTITUDE",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 101,
                "roll_rad": 0.2,
            },
            {
                "received_mono_ns": 100_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 100_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
            },
            # Large gap > 5s triggers new session (must not match prior ATTITUDE)
            {
                "received_mono_ns": 6_000_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 6_000_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
            },
            # Out-of-order inversion (< 6s) triggers another new session
            {
                "received_mono_ns": 500_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 500_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
            },
        ],
    )

    cfg = AlignmentConfig(
        default_tolerance_ns=10_000_000_000,
        session_gap_threshold_ns=5_000_000_000,
    )
    res = align_reference_stream(ds, "GPS_RAW_INT", ("ATTITUDE",), cfg)
    af = res.aligned_frame

    assert res.session_count == 3
    assert res.diagnostics["session_splits_by_gap"] == 1
    assert res.diagnostics["session_splits_by_inversion"] == 1
    assert res.diagnostics["duplicate_host_timestamp_count"] == 2
    assert res.diagnostics["per_target"]["ATTITUDE"]["duplicate_host_timestamp_count"] == 1

    # Session 0 matches latest duplicate ATTITUDE (roll=0.2, age=0)
    assert bool(af.loc[0, "attitude__matched"]) is True
    assert af.loc[0, "attitude__roll_rad"] == pytest.approx(0.2)
    assert int(af.loc[0, "attitude__age_ns"]) == 0
    # Session 1 and Session 2 must NOT match Session 0 ATTITUDE despite large tolerance
    assert bool(af.loc[1, "attitude__matched"]) is False
    assert bool(af.loc[2, "attitude__matched"]) is False


def test_multiple_mavlink_sources_isolated():
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            # Only sys=1, comp=1 has GLOBAL_POSITION_INT
            {
                "received_mono_ns": 100_000_000,
                "message_type": "GLOBAL_POSITION_INT",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 100,
                "gpos_latitude_deg": 47.0,
            },
            # sys=2, comp=1 GPS must NOT match sys=1, comp=1 GLOBAL_POSITION_INT
            {
                "received_mono_ns": 110_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 2,
                "src_component": 1,
                "time_usec": 110_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
            },
            # sys=1, comp=2 GPS must NOT match sys=1, comp=1 GLOBAL_POSITION_INT
            {
                "received_mono_ns": 115_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 2,
                "time_usec": 115_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
            },
            # sys=1, comp=1 GPS matches sys=1, comp=1 GLOBAL_POSITION_INT
            {
                "received_mono_ns": 120_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 120_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
            },
        ],
    )

    res = align_reference_stream(ds, "GPS_RAW_INT", ("GLOBAL_POSITION_INT",))
    af = res.aligned_frame

    assert res.source_groups == ((1, 1), (1, 2), (2, 1))
    assert bool(af.loc[0, "global_position_int__matched"]) is False
    assert bool(af.loc[1, "global_position_int__matched"]) is False
    assert bool(af.loc[2, "global_position_int__matched"]) is True
    assert int(af.loc[2, "global_position_int__age_ns"]) == 20_000_000


def test_missing_timestamps_invalid_domains_and_gps_fix_filtering():
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            # Missing received_mono_ns -> excluded
            {
                "received_at_utc": "2026-12-07T00:00:00+00:00",
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 1000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
            },
            # Invalid time_usec_domain -> excluded
            {
                "received_mono_ns": 100_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 2000,
                "time_usec_domain": "bogus_domain",
                "gps_fix_type": 3,
                "gps_position_valid": True,
            },
            # Invalid GPS fix -> excluded when require_valid_gps_fix=True
            {
                "received_mono_ns": 200_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 3000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 1,
                "gps_position_valid": False,
            },
        ],
    )

    sessions = segment_host_sessions(ds.dataframe, "received_mono_ns", 5_000_000_000)
    assert pd.isna(sessions.iloc[0])
    assert int(sessions.iloc[1]) == 0
    assert int(sessions.iloc[2]) == 0

    res = align_reference_stream(ds, "GPS_RAW_INT", ("GLOBAL_POSITION_INT",))
    assert len(res.aligned_frame) == 0
    assert res.diagnostics["excluded_missing_timestamp_rows"] == 1
    assert res.diagnostics["excluded_invalid_domain_rows"] == 1
    assert res.diagnostics["excluded_invalid_gps_rows"] == 1
    assert res.diagnostics["excluded_reference_row_indices"] == (0, 1, 2)
    assert res.diagnostics["excluded_reference_row_context"] == {
        0: (1, 1, None),
        1: (1, 1, 0),
        2: (1, 1, 0),
    }


def test_empty_streams_and_invalid_clock_combinations():
    empty_ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, [])
    empty_res = align_reference_stream(
        empty_ds, "GPS_RAW_INT", ("GLOBAL_POSITION_INT", "HEARTBEAT")
    )
    assert len(empty_res.aligned_frame) == 0
    assert empty_res.session_count == 0
    assert empty_res.diagnostics["per_target"]["GLOBAL_POSITION_INT"]["match_rate_pct"] is None

    with pytest.raises(AlignmentError, match="Cannot mix host clock"):
        validate_clock_compatibility("received_mono_ns", "time_usec")
    with pytest.raises(AlignmentError, match="Cannot silently mix"):
        validate_clock_compatibility("time_usec", "time_boot_ms")
    with pytest.raises(AlignmentError, match="Cannot compare 'boot_us' and 'unix_epoch_us'"):
        validate_clock_compatibility("boot_us", "unix_epoch_us")
    with pytest.raises(AlignmentError, match="without grouping by time_usec_domain"):
        validate_clock_compatibility("time_usec", "time_usec")

    with pytest.raises(AlignmentError, match="Unsupported reference"):
        align_reference_stream(empty_ds, "NONEXISTENT", ("ATTITUDE",))
    with pytest.raises(AlignmentError, match="cannot equal reference_message_type"):
        align_reference_stream(empty_ds, "ATTITUDE", ("ATTITUDE",))
    with pytest.raises(AlignmentError, match="must be >= 0"):
        AlignmentConfig(default_tolerance_ns=-1)


def test_input_immutability_and_determinism_on_real_dataset():
    root = Path(__file__).resolve().parent.parent
    v2_path = root / "data" / "telemetry_v2.csv"
    before_hash = hashlib.sha256(v2_path.read_bytes()).hexdigest()

    ds = load_telemetry_csv(v2_path)
    df_copy = ds.dataframe.copy(deep=True)

    res1 = align_reference_stream(
        ds,
        "GPS_RAW_INT",
        ("GLOBAL_POSITION_INT", "ESTIMATOR_STATUS", "HEARTBEAT", "SYS_STATUS"),
    )
    res2 = align_reference_stream(
        ds,
        "GPS_RAW_INT",
        ("GLOBAL_POSITION_INT", "ESTIMATOR_STATUS", "HEARTBEAT", "SYS_STATUS"),
    )

    pd.testing.assert_frame_equal(ds.dataframe, df_copy)
    pd.testing.assert_frame_equal(res1.aligned_frame, res2.aligned_frame)
    assert res1.diagnostics == res2.diagnostics
    assert res1.limitations == res2.limitations
    assert hashlib.sha256(v2_path.read_bytes()).hexdigest() == before_hash


def test_negative_only_monotonic_timestamps_rejected_and_strict_gap_boundary():
    neg_ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            {
                "received_at_utc": "2026-12-07T00:00:00+00:00",
                "message_type": "ATTITUDE",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 100,
            }
        ],
    )
    neg_df = neg_ds.dataframe.copy()
    neg_df["received_mono_ns"] = pd.Series([-100], dtype="Int64")
    neg_ds = TelemetryDataset(
        dataframe=neg_df,
        schema_version=neg_ds.schema_version,
        schema_profile=neg_ds.schema_profile,
        source_path=neg_ds.source_path,
        metadata=neg_ds.metadata,
    )

    with pytest.raises(AlignmentError, match="no valid timestamps"):
        select_alignment_clock(neg_ds, AlignmentConfig())
    assert select_alignment_clock(
        neg_ds, AlignmentConfig(allow_legacy_utc_fallback=True)
    ) == ("received_at_utc", True)

    gap_df = pd.DataFrame(
        {
            "received_mono_ns": pd.Series(
                [1_000_000_000, 6_000_000_000, 11_000_000_001], dtype="UInt64"
            )
        }
    )
    sessions = segment_host_sessions(gap_df, "received_mono_ns", 5_000_000_000)
    assert [int(s) for s in sessions] == [0, 0, 1]


def test_excluded_reference_row_indices_ignores_non_reference_messages():
    ds = _make_dataset(
        INTEGRITY_V2_1_SCHEMA,
        [
            # Row 0: ATTITUDE missing received_mono_ns (target/unrelated, NOT reference)
            {
                "received_at_utc": "2026-12-07T00:00:00+00:00",
                "message_type": "ATTITUDE",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 100,
            },
            # Row 1: ESTIMATOR_STATUS invalid time_usec_domain (target/unrelated, NOT reference)
            {
                "received_mono_ns": 100_000_000,
                "message_type": "ESTIMATOR_STATUS",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 100_000,
                "time_usec_domain": "bad",
            },
            # Row 2: Valid GLOBAL_POSITION_INT
            {
                "received_mono_ns": 100_000_000,
                "message_type": "GLOBAL_POSITION_INT",
                "src_system": 1,
                "src_component": 1,
                "time_boot_ms": 100,
            },
            # Row 3: GPS_RAW_INT valid fix
            {
                "received_mono_ns": 110_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 110_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 3,
                "gps_position_valid": True,
            },
            # Row 4: GPS_RAW_INT invalid fix -> MUST appear in excluded_reference_row_indices
            {
                "received_mono_ns": 120_000_000,
                "message_type": "GPS_RAW_INT",
                "src_system": 1,
                "src_component": 1,
                "time_usec": 120_000,
                "time_usec_domain": "boot_us",
                "gps_fix_type": 1,
                "gps_position_valid": False,
            },
        ],
    )

    res = align_reference_stream(
        ds, "GPS_RAW_INT", ("GLOBAL_POSITION_INT", "ESTIMATOR_STATUS")
    )
    assert res.diagnostics["excluded_missing_timestamp_rows"] == 1
    assert res.diagnostics["excluded_invalid_domain_rows"] == 1
    assert res.diagnostics["excluded_invalid_gps_rows"] == 1
    assert res.diagnostics["excluded_reference_row_indices"] == (4,)
    assert res.diagnostics["excluded_reference_row_context"] == {4: (1, 1, 0)}


def test_positional_row_identities_invariant_across_arbitrary_dataframe_indices():
    rows = [
        {
            "received_mono_ns": 1_000_000_000,
            "message_type": "GLOBAL_POSITION_INT",
            "src_system": 1,
            "src_component": 1,
            "time_boot_ms": 1000,
            "gpos_latitude_deg": 47.0,
        },
        {
            "received_mono_ns": 1_010_000_000,
            "message_type": "GPS_RAW_INT",
            "src_system": 1,
            "src_component": 1,
            "time_usec": 1_010_000,
            "time_usec_domain": "boot_us",
            "gps_fix_type": 3,
            "gps_position_valid": True,
        },
        # Two excluded GPS rows from different sources that share duplicate label 5 below
        {
            "received_mono_ns": 1_020_000_000,
            "message_type": "GPS_RAW_INT",
            "src_system": 1,
            "src_component": 1,
            "time_usec": 1_020_000,
            "time_usec_domain": "boot_us",
            "gps_fix_type": 1,
            "gps_position_valid": False,
        },
        {
            "received_mono_ns": 1_030_000_000,
            "message_type": "GPS_RAW_INT",
            "src_system": 2,
            "src_component": 1,
            "time_usec": 1_030_000,
            "time_usec_domain": "boot_us",
            "gps_fix_type": 1,
            "gps_position_valid": False,
        },
        {
            "received_mono_ns": 1_040_000_000,
            "message_type": "GPS_RAW_INT",
            "src_system": 1,
            "src_component": 1,
            "time_usec": 1_040_000,
            "time_usec_domain": "boot_us",
            "gps_fix_type": 3,
            "gps_position_valid": True,
        },
    ]

    index_variants = [
        pd.RangeIndex(0, 5),
        pd.Index([10, 25, 37, 42, 99]),
        pd.Index([50, 40, 30, 20, 10]),
        pd.Index(["r0", "r1", "r2", "r3", "r4"]),
        pd.Index([0, 5, 5, 5, 8]),
    ]

    baseline = align_reference_stream(
        _make_dataset(INTEGRITY_V2_1_SCHEMA, rows),
        "GPS_RAW_INT",
        ("GLOBAL_POSITION_INT",),
    )
    assert [int(x) for x in baseline.aligned_frame["ref_row_index"]] == [1, 4]
    assert [int(x) for x in baseline.aligned_frame["global_position_int__row_index"]] == [0, 0]
    assert baseline.diagnostics["excluded_reference_row_indices"] == (2, 3)
    assert baseline.diagnostics["excluded_reference_row_context"] == {
        2: (1, 1, 0),
        3: (2, 1, 0),
    }

    for custom_idx in index_variants[1:]:
        ds = _make_dataset(INTEGRITY_V2_1_SCHEMA, rows)
        ds_custom = TelemetryDataset(
            dataframe=ds.dataframe.set_axis(custom_idx, axis=0),
            schema_version=ds.schema_version,
            schema_profile=ds.schema_profile,
            source_path=ds.source_path,
            metadata=ds.metadata,
        )
        res = align_reference_stream(
            ds_custom, "GPS_RAW_INT", ("GLOBAL_POSITION_INT",)
        )
        pd.testing.assert_frame_equal(res.aligned_frame, baseline.aligned_frame)
        assert res.diagnostics == baseline.diagnostics
