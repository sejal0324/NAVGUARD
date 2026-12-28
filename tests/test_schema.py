import ast
from pathlib import Path

import pytest

from telemetry_analysis.schema import (
    INTEGRITY_V2_1_SCHEMA,
    INTEGRITY_V2_SCHEMA,
    LEGACY_V1_SCHEMA,
    SCHEMA_PROFILES,
    SchemaValidationError,
    detect_schema,
    validate_csv_header,
)


def _read_collector_columns() -> tuple[str, ...]:
    collector_path = Path(__file__).resolve().parent.parent / "telemetry_collector.py"
    tree = ast.parse(collector_path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "COLUMNS":
                    return tuple(ast.literal_eval(node.value))
    raise AssertionError("COLUMNS not found in telemetry_collector.py")


def test_supported_schema_profiles_and_collector_truth():
    assert LEGACY_V1_SCHEMA.column_count == 38
    assert INTEGRITY_V2_SCHEMA.column_count == 85
    assert INTEGRITY_V2_1_SCHEMA.column_count == 86
    assert len(SCHEMA_PROFILES) == 3

    collector_columns = _read_collector_columns()
    assert INTEGRITY_V2_1_SCHEMA.columns == collector_columns
    assert tuple(
        c for c in INTEGRITY_V2_1_SCHEMA.columns if c != "gps_position_valid"
    ) == INTEGRITY_V2_SCHEMA.columns


@pytest.mark.parametrize("profile", SCHEMA_PROFILES)
def test_detect_schema_exact_match(profile):
    detected = detect_schema(list(profile.columns))
    assert detected == profile
    assert detected.version == profile.version


def test_detect_schema_rejects_reordered_columns():
    reordered = list(LEGACY_V1_SCHEMA.columns)
    reordered[0], reordered[1] = reordered[1], reordered[0]

    with pytest.raises(SchemaValidationError, match="invalid order") as exc_info:
        detect_schema(reordered)

    assert exc_info.value.missing_columns == []
    assert exc_info.value.unexpected_columns == []


def test_detect_schema_rejects_same_count_with_wrong_name():
    same_count_wrong_name = list(LEGACY_V1_SCHEMA.columns)
    same_count_wrong_name[-1] = "wrong_column_name"

    with pytest.raises(SchemaValidationError) as exc_info:
        detect_schema(same_count_wrong_name)

    assert exc_info.value.missing_columns == ["temperature_c"]
    assert exc_info.value.unexpected_columns == ["wrong_column_name"]


def test_detect_schema_rejects_missing_column():
    missing_col = list(INTEGRITY_V2_1_SCHEMA.columns[:-1])

    with pytest.raises(SchemaValidationError) as exc_info:
        detect_schema(missing_col)

    assert exc_info.value.missing_columns == ["sys_errors_comm"]
    assert exc_info.value.unexpected_columns == []


def test_detect_schema_rejects_unexpected_column():
    extra_col = [*LEGACY_V1_SCHEMA.columns, "extra_field"]

    with pytest.raises(SchemaValidationError) as exc_info:
        detect_schema(extra_col)

    assert exc_info.value.unexpected_columns == ["extra_field"]


def test_detect_schema_rejects_unknown_schema():
    with pytest.raises(SchemaValidationError):
        detect_schema(["foo", "bar", "baz"])


def test_detect_schema_rejects_duplicate_columns():
    dup_header = [*LEGACY_V1_SCHEMA.columns[:-1], "received_at_utc"]

    with pytest.raises(SchemaValidationError, match="Duplicate column") as exc_info:
        detect_schema(dup_header)

    assert exc_info.value.duplicate_columns == ["received_at_utc"]


def test_validate_csv_header_rejects_empty_file(tmp_path):
    empty_csv = tmp_path / "empty.csv"
    empty_csv.write_text("", encoding="utf-8")

    with pytest.raises(SchemaValidationError, match="empty"):
        validate_csv_header(empty_csv)
