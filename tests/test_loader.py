import csv
import hashlib
from pathlib import Path

import pandas as pd
import pytest

from telemetry_analysis.loader import load_telemetry_csv, main as loader_main
from telemetry_analysis.schema import (
    INTEGRITY_V2_1_SCHEMA,
    INTEGRITY_V2_SCHEMA,
    LEGACY_V1_SCHEMA,
    SCHEMA_PROFILES,
    SchemaValidationError,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_csv(path: Path, header, rows) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def _row_for_profile(profile, overrides: dict[str, str]) -> list[str]:
    return [overrides.get(col, "") for col in profile.columns]


@pytest.mark.parametrize("profile", SCHEMA_PROFILES)
def test_load_all_supported_schemas(tmp_path, profile):
    sample = _row_for_profile(
        profile,
        {
            "received_at_utc": "2026-12-06T16:00:00+00:00",
            "message_type": "ATTITUDE",
            "time_boot_ms": "1000",
            "roll_rad": "0.0",
        },
    )
    csv_path = _write_csv(tmp_path / f"{profile.version}.csv", profile.columns, [sample])

    dataset = load_telemetry_csv(csv_path)

    assert dataset.schema_version == profile.version
    assert dataset.schema_profile == profile
    assert dataset.source_path == csv_path
    assert tuple(dataset.dataframe.columns) == profile.columns
    assert dataset.metadata["num_records"] == 1
    assert dataset.metadata["num_columns"] == profile.column_count
    assert dataset.metadata["column_validation_status"] == "VALID"
    assert dataset.dataframe.loc[0, "roll_rad"] == 0.0


def test_header_only_csv_loads_zero_records(tmp_path):
    csv_path = _write_csv(tmp_path / "header_only.csv", LEGACY_V1_SCHEMA.columns, [])
    dataset = load_telemetry_csv(csv_path)

    assert dataset.schema_version == "legacy_v1"
    assert len(dataset.dataframe) == 0
    assert tuple(dataset.dataframe.columns) == LEGACY_V1_SCHEMA.columns
    assert dataset.metadata["num_records"] == 0
    assert dataset.metadata["missing_value_count"] == 0


def test_empty_file_rejected_before_loading(tmp_path):
    empty_csv = tmp_path / "empty.csv"
    empty_csv.write_text("", encoding="utf-8")

    with pytest.raises(SchemaValidationError):
        load_telemetry_csv(empty_csv)


@pytest.mark.parametrize(
    "bad_header",
    [
        ["unknown_a", "unknown_b"],
        list(LEGACY_V1_SCHEMA.columns[:-1]),
        [*LEGACY_V1_SCHEMA.columns, "unexpected_col"],
        [*LEGACY_V1_SCHEMA.columns[:-1], "message_type"],
    ],
)
def test_loader_rejects_invalid_headers(tmp_path, bad_header):
    csv_path = _write_csv(tmp_path / "bad.csv", bad_header, [])
    with pytest.raises(SchemaValidationError):
        load_telemetry_csv(csv_path)


def test_missing_values_remain_missing_never_zero(tmp_path):
    row1 = _row_for_profile(
        INTEGRITY_V2_1_SCHEMA,
        {
            "received_at_utc": "2026-12-06T16:00:00+00:00",
            "message_type": "GPS_RAW_INT",
            "gps_fix_type": "0",
            "gps_position_valid": "False",
            "gps_latitude_deg": "0.0",
            "gps_hdop": "",
        },
    )
    row2 = _row_for_profile(
        INTEGRITY_V2_1_SCHEMA,
        {
            "received_at_utc": "2026-12-06T16:00:01+00:00",
            "message_type": "HEARTBEAT",
            "hb_type": "2",
        },
    )
    csv_path = _write_csv(
        tmp_path / "missing.csv", INTEGRITY_V2_1_SCHEMA.columns, [row1, row2]
    )

    dataset = load_telemetry_csv(csv_path)
    df = dataset.dataframe

    assert df.loc[0, "gps_fix_type"] == 0
    assert str(df["gps_fix_type"].dtype) == "UInt8"
    assert df.loc[0, "gps_latitude_deg"] == 0.0
    assert str(df["gps_latitude_deg"].dtype) == "float64"
    assert bool(df.loc[0, "gps_position_valid"]) is False
    assert pd.isna(df.loc[0, "gps_hdop"])
    assert pd.isna(df.loc[0, "time_boot_ms"])
    assert str(df["time_boot_ms"].dtype) == "UInt32"
    assert pd.isna(df.loc[1, "gps_position_valid"])
    assert pd.isna(df.loc[1, "time_usec"])
    assert str(df["time_usec"].dtype) == "UInt64"
    assert dataset.metadata["missing_value_count"] > 0
    assert dataset.metadata["invalid_numeric_count"] == 0


def test_integer_precision_preserved_above_2_pow_53_and_dtypes(tmp_path):
    big_usec_1 = (1 << 53) + 1  # 9007199254740993 (rounds in float64)
    big_mono_1 = (1 << 53) + 3
    big_usec_2 = (1 << 64) - 1  # max uint64

    row1 = _row_for_profile(
        INTEGRITY_V2_1_SCHEMA,
        {
            "received_at_utc": "2026-12-06T16:00:00+00:00",
            "received_mono_ns": str(big_mono_1),
            "message_type": "HIGHRES_IMU",
            "src_system": "1",
            "src_component": "1",
            "time_usec": str(big_usec_1),
            "time_usec_domain": "boot_us",
            "imu_fields_updated": "8191",
            "accel_z_mps2": "-9.80665",
        },
    )
    row2 = _row_for_profile(
        INTEGRITY_V2_1_SCHEMA,
        {
            "received_at_utc": "2026-12-06T16:00:01+00:00",
            "received_mono_ns": str(big_mono_1 + 2),
            "message_type": "SYS_STATUS",
            "src_system": "1",
            "src_component": "1",
            "time_usec": str(big_usec_2),
            "time_usec_domain": "unix_epoch_us",
            "sys_sensors_present": str((1 << 31) + 63),
            "sys_battery_remaining_pct": "100",
            "sys_cpu_load_pct": "25.4",
            "sys_errors_comm": "7",
        },
    )
    row3 = _row_for_profile(
        INTEGRITY_V2_1_SCHEMA,
        {
            "received_at_utc": "2026-12-06T16:00:02+00:00",
            "received_mono_ns": str(big_mono_1 + 4),
            "message_type": "ATTITUDE",
            "time_boot_ms": "4294967295",
            "roll_rad": "0.123456",
        },
    )
    csv_path = _write_csv(
        tmp_path / "int_precision.csv",
        INTEGRITY_V2_1_SCHEMA.columns,
        [row1, row2, row3],
    )

    dataset = load_telemetry_csv(csv_path)
    df = dataset.dataframe

    # Exact > 2^53 integer preservation without float64 rounding
    assert str(df["time_usec"].dtype) == "UInt64"
    assert str(df["received_mono_ns"].dtype) == "UInt64"
    assert str(df["time_boot_ms"].dtype) == "UInt32"
    assert str(df["src_system"].dtype) == "UInt8"
    assert str(df["imu_fields_updated"].dtype) == "UInt16"
    assert str(df["sys_sensors_present"].dtype) == "UInt32"
    assert str(df["sys_battery_remaining_pct"].dtype) == "Int8"
    assert str(df["sys_errors_comm"].dtype) == "UInt16"

    assert int(df.loc[0, "time_usec"]) == big_usec_1
    assert int(df.loc[0, "received_mono_ns"]) == big_mono_1
    assert int(df.loc[1, "time_usec"]) == big_usec_2
    assert int(df.loc[1, "sys_sensors_present"]) == (1 << 31) + 63
    assert int(df.loc[2, "time_boot_ms"]) == 4294967295

    # Missing values preserved in nullable integer columns (never 0)
    assert pd.isna(df.loc[2, "time_usec"])
    assert pd.isna(df.loc[0, "time_boot_ms"])
    assert pd.isna(df.loc[0, "sys_battery_remaining_pct"])

    # Floating-point telemetry columns remain float64
    assert str(df["accel_z_mps2"].dtype) == "float64"
    assert str(df["sys_cpu_load_pct"].dtype) == "float64"
    assert str(df["roll_rad"].dtype) == "float64"
    assert df.loc[0, "accel_z_mps2"] == pytest.approx(-9.80665)
    assert df.loc[1, "sys_cpu_load_pct"] == pytest.approx(25.4)
    assert dataset.metadata["invalid_numeric_count"] == 0


def test_invalid_integer_tokens_counted_and_nullified(tmp_path):
    row = _row_for_profile(
        INTEGRITY_V2_1_SCHEMA,
        {
            "received_at_utc": "2026-12-06T16:00:00+00:00",
            "received_mono_ns": "-5",  # out of UInt64 range
            "message_type": "GPS_RAW_INT",
            "src_system": "256",  # out of UInt8 range
            "time_usec": "12.5",  # non-integer float string in UInt64 column
            "time_boot_ms": "bad_boot",
            "gps_fix_type": "",  # legitimately missing, not invalid
        },
    )
    csv_path = _write_csv(
        tmp_path / "bad_ints.csv", INTEGRITY_V2_1_SCHEMA.columns, [row]
    )

    dataset = load_telemetry_csv(csv_path)
    df = dataset.dataframe

    assert pd.isna(df.loc[0, "received_mono_ns"])
    assert pd.isna(df.loc[0, "src_system"])
    assert pd.isna(df.loc[0, "time_usec"])
    assert pd.isna(df.loc[0, "time_boot_ms"])
    assert pd.isna(df.loc[0, "gps_fix_type"])
    assert dataset.metadata["invalid_numeric_count"] == 4


def test_real_baseline_datasets_load_read_only_and_unchanged():
    repo_root = Path(__file__).resolve().parent.parent
    v1_path = repo_root / "data" / "telemetry.csv"
    v2_path = repo_root / "data" / "telemetry_v2.csv"

    v1_before = _sha256(v1_path)
    v2_before = _sha256(v2_path)

    ds_v1 = load_telemetry_csv(v1_path)
    ds_v2 = load_telemetry_csv(v2_path)

    assert ds_v1.schema_version == "legacy_v1"
    assert ds_v1.metadata["invalid_numeric_count"] == 0
    assert str(ds_v1.dataframe["time_usec"].dtype) == "UInt64"
    assert str(ds_v1.dataframe["time_boot_ms"].dtype) == "UInt32"

    assert ds_v2.schema_version == "integrity_v2"
    assert ds_v2.metadata["invalid_numeric_count"] == 0
    assert str(ds_v2.dataframe["time_usec"].dtype) == "UInt64"
    assert str(ds_v2.dataframe["received_mono_ns"].dtype) == "UInt64"
    assert str(ds_v2.dataframe["time_boot_ms"].dtype) == "UInt32"

    assert _sha256(v1_path) == v1_before
    assert _sha256(v2_path) == v2_before


def test_invalid_numeric_and_boolean_values_handled_safely(tmp_path):
    row = _row_for_profile(
        INTEGRITY_V2_1_SCHEMA,
        {
            "received_at_utc": "2026-12-06T16:00:00+00:00",
            "message_type": "ESTIMATOR_STATUS",
            "time_usec": "not_an_int",
            "time_usec_domain": "boot_us",
            "est_vel_ratio": "inf",
            "est_pos_horiz_ratio": "-inf",
            "est_pos_vert_ratio": "0.25",
            "gps_position_valid": "maybe",
        },
    )
    csv_path = _write_csv(
        tmp_path / "invalid_vals.csv", INTEGRITY_V2_1_SCHEMA.columns, [row]
    )

    dataset = load_telemetry_csv(csv_path)
    df = dataset.dataframe

    assert pd.isna(df.loc[0, "time_usec"])
    assert pd.isna(df.loc[0, "est_vel_ratio"])
    assert pd.isna(df.loc[0, "est_pos_horiz_ratio"])
    assert df.loc[0, "est_pos_vert_ratio"] == pytest.approx(0.25)
    assert pd.isna(df.loc[0, "gps_position_valid"])
    assert dataset.metadata["invalid_numeric_count"] == 3
    assert dataset.metadata["invalid_boolean_count"] == 1


def test_source_file_unchanged_after_loading(tmp_path):
    row = _row_for_profile(
        INTEGRITY_V2_SCHEMA,
        {
            "received_at_utc": "2026-12-06T16:00:00+00:00",
            "message_type": "ATTITUDE",
            "time_boot_ms": "1234",
            "roll_rad": "0.1",
        },
    )
    csv_path = _write_csv(
        tmp_path / "immutable.csv", INTEGRITY_V2_SCHEMA.columns, [row]
    )
    before_hash = _sha256(csv_path)
    before_bytes = csv_path.read_bytes()

    _ = load_telemetry_csv(csv_path)

    assert _sha256(csv_path) == before_hash
    assert csv_path.read_bytes() == before_bytes


def test_cli_reports_metadata_and_rejects_unsupported(tmp_path, capsys):
    valid_csv = _write_csv(
        tmp_path / "cli_ok.csv",
        LEGACY_V1_SCHEMA.columns,
        [
            _row_for_profile(
                LEGACY_V1_SCHEMA,
                {
                    "received_at_utc": "2026-12-06T16:00:00+00:00",
                    "message_type": "ATTITUDE",
                    "time_boot_ms": "500",
                },
            )
        ],
    )
    exit_code = loader_main([str(valid_csv)])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert "Detected schema version: legacy_v1" in captured.out
    assert "Number of records: 1" in captured.out
    assert "Number of columns: 38" in captured.out
    assert "Column validation status: VALID" in captured.out
    assert "Missing-value count:" in captured.out

    bad_csv = _write_csv(tmp_path / "cli_bad.csv", ["bad_col"], [["1"]])
    bad_exit = loader_main([str(bad_csv)])
    bad_captured = capsys.readouterr()

    assert bad_exit == 1
    assert "ERROR:" in bad_captured.err
