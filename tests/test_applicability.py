import pandas as pd
import pytest

from telemetry_analysis.applicability import (
    APPLICABILITY_BY_SCHEMA,
    INTEGRITY_MESSAGE_TYPES,
    LEGACY_MESSAGE_TYPES,
    PX4_AUTOPILOT_ID,
    _build_profile_mapping,
    get_conditional_applicability_mask,
    get_message_applicability,
    get_schema_applicability,
)
from telemetry_analysis.schema import (
    INTEGRITY_V2_1_SCHEMA,
    INTEGRITY_V2_SCHEMA,
    LEGACY_V1_SCHEMA,
    SCHEMA_PROFILES,
)


def test_every_schema_has_expected_message_types():
    assert set(get_schema_applicability(LEGACY_V1_SCHEMA.version).keys()) == set(
        LEGACY_MESSAGE_TYPES
    )
    assert set(get_schema_applicability(INTEGRITY_V2_SCHEMA.version).keys()) == set(
        INTEGRITY_MESSAGE_TYPES
    )
    assert set(get_schema_applicability(INTEGRITY_V2_1_SCHEMA.version).keys()) == set(
        INTEGRITY_MESSAGE_TYPES
    )


@pytest.mark.parametrize("profile", SCHEMA_PROFILES)
def test_applicability_partitions_schema_columns_disjointly(profile):
    mapping = APPLICABILITY_BY_SCHEMA[profile.version]
    for msg_type, app in mapping.items():
        expected = set(app.expected_fields)
        optional = set(app.optional_fields)
        conditional = set(app.conditional_fields.keys())
        non_applicable = set(app.non_applicable_fields)

        assert expected.isdisjoint(optional)
        assert expected.isdisjoint(conditional)
        assert expected.isdisjoint(non_applicable)
        assert optional.isdisjoint(conditional)
        assert optional.isdisjoint(non_applicable)
        assert conditional.isdisjoint(non_applicable)

        union = expected | optional | conditional | non_applicable
        assert union == set(profile.columns), f"Mismatch for {profile.version}/{msg_type}"


def test_gps_extension_fields_are_optional_and_schema_specific():
    v1_gps = get_message_applicability("legacy_v1", "GPS_RAW_INT")
    v2_gps = get_message_applicability("integrity_v2", "GPS_RAW_INT")
    v21_gps = get_message_applicability("integrity_v2.1", "GPS_RAW_INT")

    assert v1_gps is not None and v2_gps is not None and v21_gps is not None
    assert "latitude_deg" in v1_gps.conditional_fields
    assert "gps_fix_type" in v1_gps.expected_fields
    assert "gps_position_valid" not in v2_gps.expected_fields
    assert "gps_position_valid" in v21_gps.expected_fields
    assert "gps_latitude_deg" in v21_gps.conditional_fields
    assert "gps_hdop" in v21_gps.conditional_fields

    for ext_col in (
        "gps_alt_ellipsoid_m",
        "gps_h_acc_m",
        "gps_v_acc_m",
        "gps_vel_acc_mps",
        "gps_yaw_deg",
    ):
        assert ext_col in v21_gps.optional_fields
        assert ext_col not in v21_gps.expected_fields
        assert ext_col not in v21_gps.conditional_fields


def test_gps_conditional_applicability_mask():
    df = pd.DataFrame(
        {"gps_fix_type": pd.Series([0, 1, 2, 3, pd.NA], dtype="UInt8")}
    )
    mask = get_conditional_applicability_mask(df, "gps_latitude_deg", "GPS_RAW_INT")
    assert mask.tolist() == [False, False, True, True, False]

    # Non-conditional field returns False mask
    non_cond = get_conditional_applicability_mask(df, "gps_fix_type", "GPS_RAW_INT")
    assert non_cond.tolist() == [False, False, False, False, False]


def test_heartbeat_px4_conditional_fields():
    hb = get_message_applicability("integrity_v2.1", "HEARTBEAT")
    assert hb is not None
    assert "hb_px4_main_mode" in hb.conditional_fields
    assert "hb_px4_sub_mode" in hb.conditional_fields
    assert "hb_px4_main_mode" not in hb.expected_fields

    df = pd.DataFrame(
        {
            "hb_autopilot": pd.Series(
                [PX4_AUTOPILOT_ID, 3, pd.NA], dtype="UInt8"
            )
        }
    )
    mask = get_conditional_applicability_mask(df, "hb_px4_main_mode", "HEARTBEAT")
    assert mask.tolist() == [True, False, False]


def test_unknown_schema_or_message_type():
    with pytest.raises(ValueError, match="Unsupported schema version"):
        get_schema_applicability("nonexistent_v99")

    assert get_message_applicability("legacy_v1", "HEARTBEAT") is None
    assert get_message_applicability("integrity_v2.1", "UNKNOWN_MSG") is None


def test_build_profile_mapping_rejects_unknown_fields():
    bad_specs = {
        "ATTITUDE": {
            "expected": ("received_at_utc", "message_type", "nonexistent_field"),
            "optional": (),
        }
    }
    with pytest.raises(ValueError, match="unknown field"):
        _build_profile_mapping(LEGACY_V1_SCHEMA, bad_specs)

    bad_cond = {
        "ATTITUDE": {
            "expected": ("received_at_utc", "message_type"),
            "conditional": {"ghost_col": "never"},
        }
    }
    with pytest.raises(ValueError, match="unknown field"):
        _build_profile_mapping(LEGACY_V1_SCHEMA, bad_cond)


def test_build_profile_mapping_rejects_duplicate_and_overlapping_classifications():
    dup_expected = {
        "ATTITUDE": {
            "expected": ("received_at_utc", "received_at_utc", "message_type"),
            "optional": (),
        }
    }
    with pytest.raises(ValueError, match="duplicate field"):
        _build_profile_mapping(LEGACY_V1_SCHEMA, dup_expected)

    dup_optional = {
        "ATTITUDE": {
            "expected": ("received_at_utc", "message_type"),
            "optional": ("roll_rad", "roll_rad"),
        }
    }
    with pytest.raises(ValueError, match="duplicate field"):
        _build_profile_mapping(LEGACY_V1_SCHEMA, dup_optional)

    overlap_exp_opt = {
        "ATTITUDE": {
            "expected": ("received_at_utc", "message_type", "roll_rad"),
            "optional": ("roll_rad",),
        }
    }
    with pytest.raises(ValueError, match="multiple categories"):
        _build_profile_mapping(LEGACY_V1_SCHEMA, overlap_exp_opt)

    overlap_opt_cond = {
        "ATTITUDE": {
            "expected": ("received_at_utc", "message_type"),
            "optional": ("roll_rad",),
            "conditional": {"roll_rad": "cond"},
        }
    }
    with pytest.raises(ValueError, match="multiple categories"):
        _build_profile_mapping(LEGACY_V1_SCHEMA, overlap_opt_cond)


def test_build_profile_mapping_accepts_valid_partition():
    valid_specs = {
        "ATTITUDE": {
            "expected": ("received_at_utc", "message_type", "time_boot_ms"),
            "optional": ("roll_rad",),
            "conditional": {"pitch_rad": "test condition"},
        }
    }
    mapping = _build_profile_mapping(LEGACY_V1_SCHEMA, valid_specs)
    app = mapping["ATTITUDE"]

    assert set(app.expected_fields) == {"received_at_utc", "message_type", "time_boot_ms"}
    assert set(app.optional_fields) == {"roll_rad"}
    assert set(app.conditional_fields.keys()) == {"pitch_rad"}
    assert (
        set(app.expected_fields)
        | set(app.optional_fields)
        | set(app.conditional_fields.keys())
        | set(app.non_applicable_fields)
    ) == set(LEGACY_V1_SCHEMA.columns)
