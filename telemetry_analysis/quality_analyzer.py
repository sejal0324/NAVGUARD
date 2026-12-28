"""Deterministic, message-aware data quality analyzer for NAVGUARD datasets."""

from __future__ import annotations

import statistics
from datetime import datetime, timezone
from typing import Any

import pandas as pd

from telemetry_analysis.applicability import (
    PX4_AUTOPILOT_ID,
    get_conditional_applicability_mask,
    get_schema_applicability,
)
from telemetry_analysis.loader import TelemetryDataset

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=timezone.utc)
_USEC_MESSAGE_TYPES = ("GPS_RAW_INT", "HIGHRES_IMU", "ESTIMATOR_STATUS")
_BOOT_MS_MESSAGE_TYPES = ("ATTITUDE", "GLOBAL_POSITION_INT", "LOCAL_POSITION_NED")


def _pct(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round((numerator / denominator) * 100.0, 4)


def _positive_gap_stats(values: list[int], scale_to_seconds: float | None = None) -> dict[str, Any]:
    gaps = [values[i] - values[i - 1] for i in range(1, len(values)) if values[i] > values[i - 1]]
    if not gaps:
        return {"count": 0, "min": None, "median": None, "max": None}

    if scale_to_seconds is not None:
        scaled = [g * scale_to_seconds for g in gaps]
        return {
            "count": len(scaled),
            "min": float(min(scaled)),
            "median": float(statistics.median(scaled)),
            "max": float(max(scaled)),
        }

    return {
        "count": len(gaps),
        "min": int(min(gaps)),
        "median": float(statistics.median(gaps)),
        "max": int(max(gaps)),
    }


def _sequence_quality(values: list[int], *, scale_to_seconds: float | None = None) -> dict[str, Any]:
    count = len(values)
    duplicate_count = count - len(set(values))
    out_of_order_count = sum(
        1 for i in range(1, count) if values[i] < values[i - 1]
    )
    return {
        "count": count,
        "duplicate_count": duplicate_count,
        "out_of_order_count": out_of_order_count,
        "positive_gap_stats": _positive_gap_stats(
            values, scale_to_seconds=scale_to_seconds
        ),
    }


def _parse_utc_microseconds(raw_value: Any) -> tuple[int | None, str]:
    """Parse an ISO-8601 timestamp requiring timezone awareness, returning UTC us."""
    if pd.isna(raw_value):
        return None, "missing"
    text = str(raw_value).strip()
    if text == "":
        return None, "missing"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None, "invalid"
    if dt.tzinfo is None:
        return None, "naive"
    delta = dt.astimezone(timezone.utc) - _EPOCH_UTC
    usec = (
        (delta.days * 86_400 + delta.seconds) * 1_000_000
        + delta.microseconds
    )
    return usec, "valid"


def _analyze_received_at_utc(df: pd.DataFrame) -> dict[str, Any]:
    series = df["received_at_utc"]
    total = len(series)
    missing_count = 0
    invalid_count = 0
    naive_count = 0
    valid_usec: list[int] = []

    for raw in series:
        parsed_us, status = _parse_utc_microseconds(raw)
        if status == "missing":
            missing_count += 1
        elif status == "invalid":
            invalid_count += 1
        elif status == "naive":
            invalid_count += 1
            naive_count += 1
        else:
            assert parsed_us is not None
            valid_usec.append(parsed_us)

    seq = _sequence_quality(valid_usec, scale_to_seconds=1e-6)
    return {
        "present_in_schema": True,
        "clock_domain": "host_utc_iso8601",
        "gap_unit": "seconds",
        "total_records": total,
        "missing_count": missing_count,
        "invalid_count": invalid_count,
        "naive_timestamp_count": naive_count,
        "valid_count": seq["count"],
        "duplicate_count": seq["duplicate_count"],
        "out_of_order_count": seq["out_of_order_count"],
        "positive_gap_stats": seq["positive_gap_stats"],
    }


def _analyze_received_mono_ns(df: pd.DataFrame) -> dict[str, Any]:
    if "received_mono_ns" not in df.columns:
        return {
            "present_in_schema": False,
            "clock_domain": "host_monotonic_ns",
            "limitation": "received_mono_ns is not present in legacy_v1 schema.",
        }

    series = df["received_mono_ns"]
    total = len(series)
    missing_count = int(series.isna().sum())
    valid_values: list[int] = []
    invalid_count = 0

    for val in series.dropna():
        int_val = int(val)
        if int_val < 0:
            invalid_count += 1
        else:
            valid_values.append(int_val)

    seq = _sequence_quality(valid_values)
    return {
        "present_in_schema": True,
        "clock_domain": "host_monotonic_ns",
        "gap_unit": "nanoseconds",
        "total_records": total,
        "missing_count": missing_count,
        "invalid_count": invalid_count,
        "valid_count": seq["count"],
        "duplicate_count": seq["duplicate_count"],
        "out_of_order_count": seq["out_of_order_count"],
        "positive_gap_stats": seq["positive_gap_stats"],
    }


def _source_key(row_sys: Any, row_comp: Any) -> tuple[int | None, int | None]:
    sys_id = None if pd.isna(row_sys) else int(row_sys)
    comp_id = None if pd.isna(row_comp) else int(row_comp)
    return sys_id, comp_id


def _analyze_time_usec(df: pd.DataFrame, schema_version: str) -> dict[str, Any]:
    applicable_types = tuple(
        t for t in _USEC_MESSAGE_TYPES if t in get_schema_applicability(schema_version)
    )
    subset = df[df["message_type"].isin(applicable_types)]
    applicable_count = len(subset)
    missing_count = int(subset["time_usec"].isna().sum())
    has_domain = "time_usec_domain" in df.columns
    has_source = "src_system" in df.columns and "src_component" in df.columns

    streams: dict[tuple[Any, ...], list[int]] = {}
    domains_observed: dict[str, int] = {}
    missing_domain_count = 0
    invalid_count = 0

    for idx in subset.index:
        raw_usec = subset.at[idx, "time_usec"]
        if pd.isna(raw_usec):
            continue
        usec_val = int(raw_usec)
        if usec_val < 0:
            invalid_count += 1
            continue

        msg_type = str(subset.at[idx, "message_type"])
        if has_domain:
            raw_dom = subset.at[idx, "time_usec_domain"]
            if pd.isna(raw_dom) or str(raw_dom).strip() == "":
                missing_domain_count += 1
                domain = "missing_domain"
            else:
                domain = str(raw_dom)
                domains_observed[domain] = domains_observed.get(domain, 0) + 1
        else:
            domain = "ambiguous_untagged"

        if has_source:
            sys_id, comp_id = _source_key(
                subset.at[idx, "src_system"], subset.at[idx, "src_component"]
            )
            key: tuple[Any, ...] = (sys_id, comp_id, msg_type, domain)
        else:
            key = (msg_type, domain)

        streams.setdefault(key, []).append(usec_val)

    by_stream: dict[str, dict[str, Any]] = {}
    total_duplicates = 0
    total_out_of_order = 0
    total_valid = 0

    for key in sorted(streams.keys(), key=lambda k: tuple("" if x is None else str(x) for x in k)):
        seq = _sequence_quality(streams[key])
        total_valid += seq["count"]
        total_duplicates += seq["duplicate_count"]
        total_out_of_order += seq["out_of_order_count"]
        if has_source:
            sys_id, comp_id, msg_type, domain = key
            stream_label = (
                f"sys={sys_id if sys_id is not None else 'unknown'}"
                f"/comp={comp_id if comp_id is not None else 'unknown'}"
                f"/{msg_type}/{domain}"
            )
            entry = {
                "src_system": sys_id,
                "src_component": comp_id,
                "message_type": msg_type,
                "time_usec_domain": domain,
                **seq,
            }
        else:
            msg_type, domain = key
            stream_label = f"{msg_type}/{domain}"
            entry = {
                "message_type": msg_type,
                "time_usec_domain": domain,
                **seq,
            }
        by_stream[stream_label] = entry

    return {
        "present_in_schema": True,
        "clock_domain_status": "tagged" if has_domain else "ambiguous_untagged",
        "gap_unit": "microseconds",
        "applicable_message_types": list(applicable_types),
        "applicable_record_count": applicable_count,
        "missing_count": missing_count,
        "invalid_count": invalid_count,
        "missing_domain_count": missing_domain_count if has_domain else None,
        "domains_observed": dict(sorted(domains_observed.items())) if has_domain else {},
        "valid_count": total_valid,
        "duplicate_count": total_duplicates,
        "out_of_order_count": total_out_of_order,
        "by_stream": by_stream,
        "limitation": (
            None
            if has_domain
            else (
                "legacy_v1 time_usec has no time_usec_domain or src_system/src_component; "
                "clock domain (UNIX epoch vs boot time) is ambiguous and streams are grouped by message_type only."
            )
        ),
    }


def _analyze_time_boot_ms(df: pd.DataFrame, schema_version: str) -> dict[str, Any]:
    applicable_types = tuple(
        t for t in _BOOT_MS_MESSAGE_TYPES if t in get_schema_applicability(schema_version)
    )
    subset = df[df["message_type"].isin(applicable_types)]
    applicable_count = len(subset)
    missing_count = int(subset["time_boot_ms"].isna().sum())
    has_source = "src_system" in df.columns and "src_component" in df.columns

    streams: dict[tuple[Any, ...], list[int]] = {}
    invalid_count = 0

    for idx in subset.index:
        raw_ms = subset.at[idx, "time_boot_ms"]
        if pd.isna(raw_ms):
            continue
        ms_val = int(raw_ms)
        if ms_val < 0:
            invalid_count += 1
            continue
        msg_type = str(subset.at[idx, "message_type"])
        if has_source:
            sys_id, comp_id = _source_key(
                subset.at[idx, "src_system"], subset.at[idx, "src_component"]
            )
            key: tuple[Any, ...] = (sys_id, comp_id, msg_type)
        else:
            key = (msg_type,)
        streams.setdefault(key, []).append(ms_val)

    by_stream: dict[str, dict[str, Any]] = {}
    total_valid = 0
    total_duplicates = 0
    total_out_of_order = 0

    for key in sorted(streams.keys(), key=lambda k: tuple("" if x is None else str(x) for x in k)):
        seq = _sequence_quality(streams[key])
        total_valid += seq["count"]
        total_duplicates += seq["duplicate_count"]
        total_out_of_order += seq["out_of_order_count"]
        if has_source:
            sys_id, comp_id, msg_type = key
            stream_label = (
                f"sys={sys_id if sys_id is not None else 'unknown'}"
                f"/comp={comp_id if comp_id is not None else 'unknown'}"
                f"/{msg_type}"
            )
            entry = {
                "src_system": sys_id,
                "src_component": comp_id,
                "message_type": msg_type,
                **seq,
            }
        else:
            (msg_type,) = key
            stream_label = msg_type
            entry = {
                "message_type": msg_type,
                **seq,
            }
        by_stream[stream_label] = entry

    return {
        "present_in_schema": True,
        "clock_domain": "onboard_boot_ms",
        "gap_unit": "milliseconds",
        "applicable_message_types": list(applicable_types),
        "applicable_record_count": applicable_count,
        "missing_count": missing_count,
        "invalid_count": invalid_count,
        "valid_count": total_valid,
        "duplicate_count": total_duplicates,
        "out_of_order_count": total_out_of_order,
        "by_stream": by_stream,
        "limitation": (
            None
            if has_source
            else "legacy_v1 lacks src_system/src_component; streams are grouped by message_type only."
        ),
    }


def _field_availability(subset: pd.DataFrame, col: str) -> dict[str, Any]:
    total = len(subset)
    if col not in subset.columns:
        return {
            "in_schema": False,
            "populated": 0,
            "missing": total,
            "availability_pct": None,
        }
    populated = int(subset[col].notna().sum())
    missing = total - populated
    return {
        "in_schema": True,
        "populated": populated,
        "missing": missing,
        "availability_pct": _pct(populated, total),
    }


def _analyze_field_completeness(
    df: pd.DataFrame, schema_version: str
) -> dict[str, Any]:
    applicability_map = get_schema_applicability(schema_version)
    by_message_type: dict[str, dict[str, Any]] = {}

    overall_applicable = 0
    overall_populated = 0

    observed_types = sorted(
        str(v) for v in df["message_type"].dropna().unique()
    )
    for msg_type in observed_types:
        app = applicability_map.get(msg_type)
        if app is None:
            continue

        subset = df[df["message_type"] == msg_type]
        n_rows = len(subset)
        per_expected: dict[str, dict[str, Any]] = {}
        msg_applicable = 0
        msg_populated = 0

        for col in app.expected_fields:
            populated = int(subset[col].notna().sum())
            missing = n_rows - populated
            msg_applicable += n_rows
            msg_populated += populated
            per_expected[col] = {
                "applicable": n_rows,
                "populated": populated,
                "missing": missing,
                "completeness_pct": _pct(populated, n_rows),
            }

        per_conditional: dict[str, dict[str, Any]] = {}
        for col, condition_desc in app.conditional_fields.items():
            mask = get_conditional_applicability_mask(subset, col, msg_type)
            applicable_rows = int(mask.sum())
            populated = int((mask & subset[col].notna()).sum())
            missing = applicable_rows - populated
            msg_applicable += applicable_rows
            msg_populated += populated
            per_conditional[col] = {
                "condition": condition_desc,
                "applicable": applicable_rows,
                "populated": populated,
                "missing": missing,
                "completeness_pct": _pct(populated, applicable_rows),
            }

        per_optional: dict[str, dict[str, Any]] = {}
        for col in app.optional_fields:
            populated = int(subset[col].notna().sum())
            missing = n_rows - populated
            per_optional[col] = {
                "populated": populated,
                "missing": missing,
                "population_pct": _pct(populated, n_rows),
            }

        overall_applicable += msg_applicable
        overall_populated += msg_populated

        entry: dict[str, Any] = {
            "record_count": n_rows,
            "expected_field_count": len(app.expected_fields),
            "optional_field_count": len(app.optional_fields),
            "conditional_field_count": len(app.conditional_fields),
            "non_applicable_field_count": len(app.non_applicable_fields),
            "applicable_expected_cells": msg_applicable,
            "populated_expected_cells": msg_populated,
            "missing_expected_cells": msg_applicable - msg_populated,
            "completeness_pct": _pct(msg_populated, msg_applicable),
            "expected_fields": per_expected,
            "conditional_fields": per_conditional,
            "optional_fields": per_optional,
        }
        if app.notes:
            entry["notes"] = app.notes
        by_message_type[msg_type] = entry

    unknown_mask = df["message_type"].isna() | ~df["message_type"].isin(
        list(applicability_map.keys())
    )
    return {
        "overall_applicable_expected_cells": overall_applicable,
        "overall_populated_expected_cells": overall_populated,
        "overall_missing_expected_cells": overall_applicable - overall_populated,
        "overall_completeness_pct": _pct(overall_populated, overall_applicable),
        "unassessed_record_count": int(unknown_mask.sum()),
        "by_message_type": by_message_type,
    }


def _analyze_gps_quality(df: pd.DataFrame, schema_version: str) -> dict[str, Any]:
    gps_df = df[df["message_type"] == "GPS_RAW_INT"]
    gpos_count = int((df["message_type"] == "GLOBAL_POSITION_INT").sum())
    n_gps = len(gps_df)

    fix_counts: dict[str, int] = {}
    missing_fix_count = int(gps_df["gps_fix_type"].isna().sum())
    if n_gps > 0:
        vc = gps_df["gps_fix_type"].dropna().astype(int).value_counts()
        for fix_val in sorted(vc.index):
            fix_counts[str(int(fix_val))] = int(vc[fix_val])

    fix_series = gps_df["gps_fix_type"].dropna().astype(int) if n_gps > 0 else pd.Series([], dtype="int64")
    fix_3d_count = int((fix_series >= 3).sum())
    fix_2d_count = int((fix_series == 2).sum())
    fix_none_count = int((fix_series < 2).sum())

    if "gps_position_valid" in df.columns:
        valid_col = gps_df["gps_position_valid"]
        valid_count = int((valid_col == True).sum())  # noqa: E712
        invalid_count = int((valid_col == False).sum())  # noqa: E712
        missing_valid_count = int(valid_col.isna().sum())
        validity_summary = {
            "gps_position_valid_column_present": True,
            "valid_position_count": valid_count,
            "invalid_or_no_fix_count": invalid_count,
            "missing_validity_count": missing_valid_count,
            "valid_position_pct": _pct(valid_count, n_gps),
            "fix_3d_or_better_count": fix_3d_count,
            "fix_2d_only_count": fix_2d_count,
            "fix_no_gps_or_no_fix_count": fix_none_count,
            "fix_3d_usable_pct": _pct(fix_3d_count, n_gps),
        }
    else:
        valid_fix_series = gps_df["gps_fix_type"]
        valid_count = int((valid_fix_series >= 2).fillna(False).sum())
        invalid_count = int((valid_fix_series < 2).fillna(False).sum())
        validity_summary = {
            "gps_position_valid_column_present": False,
            "derived_from_fix_type": True,
            "valid_position_count": valid_count,
            "invalid_or_no_fix_count": invalid_count,
            "missing_validity_count": missing_fix_count,
            "valid_position_pct": _pct(valid_count, n_gps),
            "fix_3d_or_better_count": fix_3d_count,
            "fix_2d_only_count": fix_2d_count,
            "fix_no_gps_or_no_fix_count": fix_none_count,
            "fix_3d_usable_pct": _pct(fix_3d_count, n_gps),
        }

    sats = gps_df["satellites_visible"].dropna()
    raw_sats_list = [int(v) for v in sats]

    if schema_version == "legacy_v1":
        sentinel_255_count = sum(1 for v in raw_sats_list if v == 255)
        valid_sats_list = [v for v in raw_sats_list if v != 255]
        satellites_summary: dict[str, Any] = {
            "populated_count": len(raw_sats_list),
            "valid_count": len(valid_sats_list),
            "missing_count": n_gps - len(raw_sats_list),
            "unfiltered_sentinel_255_count": sentinel_255_count,
            "min": min(valid_sats_list) if valid_sats_list else None,
            "median": float(statistics.median(valid_sats_list)) if valid_sats_list else None,
            "max": max(valid_sats_list) if valid_sats_list else None,
        }
        accuracy_fields = {
            col: _field_availability(gps_df, col)
            for col in ("gps_eph_m", "gps_epv_m")
        }
        shared_cols_note = True
    else:
        satellites_summary = {
            "populated_count": len(raw_sats_list),
            "missing_count": n_gps - len(raw_sats_list),
            "min": min(raw_sats_list) if raw_sats_list else None,
            "median": float(statistics.median(raw_sats_list)) if raw_sats_list else None,
            "max": max(raw_sats_list) if raw_sats_list else None,
        }
        accuracy_fields = {
            col: _field_availability(gps_df, col)
            for col in (
                "gps_hdop",
                "gps_vdop",
                "gps_h_acc_m",
                "gps_v_acc_m",
                "gps_vel_acc_mps",
                "gps_yaw_deg",
            )
        }
        shared_cols_note = False

    return {
        "gps_raw_int_count": n_gps,
        "global_position_int_count": gpos_count,
        "fix_type_distribution": fix_counts,
        "missing_fix_type_count": missing_fix_count,
        "validity": validity_summary,
        "satellites_visible": satellites_summary,
        "accuracy_fields": accuracy_fields,
        "shared_position_columns_with_global_position_int": shared_cols_note,
        "note": (
            "Evaluates GPS_RAW_INT availability and fix quality separately from "
            "GLOBAL_POSITION_INT; does not perform GPS anomaly or spoofing detection."
        ),
    }


def _analyze_sensor_availability(
    df: pd.DataFrame, schema_version: str
) -> dict[str, Any]:
    imu_df = df[df["message_type"] == "HIGHRES_IMU"]
    if schema_version == "legacy_v1":
        imu_cols = (
            "accel_x_mps2",
            "accel_y_mps2",
            "accel_z_mps2",
            "gyro_x_rad_s",
            "gyro_y_rad_s",
            "gyro_z_rad_s",
            "mag_x",
            "mag_y",
            "mag_z",
            "pressure_hpa",
            "temperature_c",
        )
    else:
        imu_cols = (
            "accel_x_mps2",
            "accel_y_mps2",
            "accel_z_mps2",
            "gyro_x_rad_s",
            "gyro_y_rad_s",
            "gyro_z_rad_s",
            "mag_x_gauss",
            "mag_y_gauss",
            "mag_z_gauss",
            "abs_pressure_hpa",
            "diff_pressure_hpa",
            "pressure_alt_m",
            "temperature_c",
            "imu_fields_updated",
        )

    imu_report: dict[str, Any] = {
        "record_count": len(imu_df),
        "fields": {col: _field_availability(imu_df, col) for col in imu_cols},
    }
    if "imu_fields_updated" in df.columns:
        masks = sorted(
            {int(v) for v in imu_df["imu_fields_updated"].dropna()}
        )
        imu_report["observed_fields_updated_masks"] = masks

    if schema_version == "legacy_v1":
        sys_report: dict[str, Any] = {
            "available_in_schema": False,
            "record_count": 0,
        }
        est_report: dict[str, Any] = {
            "available_in_schema": False,
            "record_count": 0,
        }
    else:
        sys_df = df[df["message_type"] == "SYS_STATUS"]
        sys_cols = (
            "sys_sensors_present",
            "sys_sensors_enabled",
            "sys_sensors_health",
            "sys_sensors_present_extended",
            "sys_sensors_enabled_extended",
            "sys_sensors_health_extended",
            "sys_cpu_load_pct",
            "sys_battery_voltage_v",
            "sys_battery_current_a",
            "sys_battery_remaining_pct",
            "sys_drop_rate_comm_pct",
            "sys_errors_comm",
        )
        sys_report = {
            "available_in_schema": True,
            "record_count": len(sys_df),
            "fields": {col: _field_availability(sys_df, col) for col in sys_cols},
            "observed_masks": {
                col: sorted({int(v) for v in sys_df[col].dropna()})
                for col in (
                    "sys_sensors_present",
                    "sys_sensors_enabled",
                    "sys_sensors_health",
                    "sys_sensors_present_extended",
                    "sys_sensors_enabled_extended",
                    "sys_sensors_health_extended",
                )
            },
            "note": (
                "SYS_STATUS bitmasks reflect reported MAVLink sensor status masks "
                "and are not a complete physical hardware inventory."
            ),
        }

        est_df = df[df["message_type"] == "ESTIMATOR_STATUS"]
        est_cols = (
            "est_flags",
            "est_vel_ratio",
            "est_pos_horiz_ratio",
            "est_pos_vert_ratio",
            "est_mag_ratio",
            "est_hagl_ratio",
            "est_tas_ratio",
            "est_pos_horiz_accuracy_m",
            "est_pos_vert_accuracy_m",
        )
        est_report = {
            "available_in_schema": True,
            "record_count": len(est_df),
            "fields": {col: _field_availability(est_df, col) for col in est_cols},
            "observed_flags": sorted(
                {int(v) for v in est_df["est_flags"].dropna()}
            ),
        }

    return {
        "HIGHRES_IMU": imu_report,
        "SYS_STATUS": sys_report,
        "ESTIMATOR_STATUS": est_report,
    }


def _analyze_duplicates(df: pd.DataFrame, schema_version: str) -> dict[str, Any]:
    total = len(df)
    exact_dups = int(df.duplicated(keep="first").sum()) if total > 0 else 0

    has_source = "src_system" in df.columns and "src_component" in df.columns
    has_domain = "time_usec_domain" in df.columns

    usec_subset = df[df["time_usec"].notna()]
    if has_domain:
        usec_subset = usec_subset[usec_subset["time_usec_domain"].notna()]
    usec_keys = (
        ["src_system", "src_component", "message_type", "time_usec_domain", "time_usec"]
        if has_source and has_domain
        else ["message_type", "time_usec"]
    )
    usec_dups = (
        int(usec_subset.duplicated(subset=usec_keys, keep="first").sum())
        if len(usec_subset) > 0
        else 0
    )

    boot_subset = df[df["time_boot_ms"].notna()]
    boot_keys = (
        ["src_system", "src_component", "message_type", "time_boot_ms"]
        if has_source
        else ["message_type", "time_boot_ms"]
    )
    boot_dups = (
        int(boot_subset.duplicated(subset=boot_keys, keep="first").sum())
        if len(boot_subset) > 0
        else 0
    )

    # Rows with neither onboard timestamp (e.g. HEARTBEAT, SYS_STATUS)
    no_onboard_ts_count = int(
        (df["time_usec"].isna() & df["time_boot_ms"].isna()).sum()
    )

    return {
        "total_records": total,
        "exact_duplicate_rows": exact_dups,
        "exact_duplicate_pct": _pct(exact_dups, total),
        "identifiable_sample_duplicates": {
            "usec_stream_duplicates": usec_dups,
            "boot_ms_stream_duplicates": boot_dups,
            "total": usec_dups + boot_dups,
            "usec_identity_keys": usec_keys,
            "boot_ms_identity_keys": boot_keys,
            "source_identity_available": has_source,
            "rows_without_onboard_timestamp": no_onboard_ts_count,
        },
        "note": (
            "Repeated timestamps across distinct message types or rows without "
            "identical source+message_type+onboard_timestamp are not counted as duplicate samples."
        ),
    }


def _collect_limitations(
    dataset: TelemetryDataset,
    summary: dict[str, Any],
    msg_dist: dict[str, Any],
    ts_quality: dict[str, Any],
) -> list[str]:
    limitations: list[str] = []
    schema_version = dataset.schema_version

    if summary["is_empty_dataset"]:
        limitations.append("Dataset contains zero telemetry records.")

    if schema_version == "legacy_v1":
        limitations.extend(
            [
                "legacy_v1 lacks src_system and src_component; multi-vehicle/component stream separation is unavailable.",
                "legacy_v1 time_usec has no time_usec_domain tag; whether values represent UNIX epoch or boot time is ambiguous.",
                "legacy_v1 lacks received_mono_ns monotonic host timestamps.",
                "legacy_v1 shares latitude_deg, longitude_deg, and altitude_m between GPS_RAW_INT and GLOBAL_POSITION_INT, and velocity_x/y/z_mps between GLOBAL_POSITION_INT and LOCAL_POSITION_NED.",
                "legacy_v1 gps_eph_m and gps_epv_m columns contain unitless HDOP/VDOP values rather than meters, and GPS_RAW_INT invalid sentinels (255 / 65535) were not filtered at capture time.",
                "legacy_v1 does not capture HEARTBEAT, ESTIMATOR_STATUS, or SYS_STATUS messages.",
            ]
        )
    elif schema_version == "integrity_v2":
        limitations.append(
            "integrity_v2 omits the gps_position_valid column; GPS position validity is derived from gps_fix_type >= 2."
        )

    if msg_dist["unknown_record_count"] > 0:
        limitations.append(
            f"Observed {msg_dist['unknown_record_count']} records with unknown or unsupported message_type values."
        )

    if ts_quality["received_at_utc"]["invalid_count"] > 0:
        limitations.append(
            f"Observed {ts_quality['received_at_utc']['invalid_count']} invalid or timezone-naive received_at_utc values."
        )

    return limitations


def analyze_telemetry_quality(dataset: TelemetryDataset) -> dict[str, Any]:
    """Run deterministic, message-aware quality analysis on a loaded TelemetryDataset."""
    if not isinstance(dataset, TelemetryDataset):
        raise TypeError(
            f"Expected TelemetryDataset, got {type(dataset).__name__}"
        )

    df = dataset.dataframe
    schema_version = dataset.schema_version
    applicability_map = get_schema_applicability(schema_version)

    total_records = int(len(df))
    total_columns = int(len(df.columns))
    empty_records = int(df.isna().all(axis=1).sum()) if total_records > 0 else 0
    missing_cells_total = int(df.isna().sum().sum())

    msg_series = df["message_type"]
    missing_msg_type_count = int(msg_series.isna().sum())
    vc = msg_series.dropna().astype(str).value_counts()

    by_message_type: dict[str, dict[str, Any]] = {}
    unknown_types: dict[str, dict[str, Any]] = {}
    supported_observed: list[str] = []
    unknown_observed: list[str] = []
    unknown_record_count = missing_msg_type_count

    for msg_type in sorted(vc.index):
        count = int(vc[msg_type])
        is_supported = msg_type in applicability_map
        pct = _pct(count, total_records)
        by_message_type[msg_type] = {
            "count": count,
            "percentage": pct,
            "supported": is_supported,
        }
        if is_supported:
            supported_observed.append(msg_type)
        else:
            unknown_observed.append(msg_type)
            unknown_types[msg_type] = {"count": count, "percentage": pct}
            unknown_record_count += count

    dataset_summary = {
        "source_path": str(dataset.source_path),
        "schema_version": schema_version,
        "schema_description": dataset.schema_profile.description,
        "total_records": total_records,
        "total_columns": total_columns,
        "is_empty_dataset": total_records == 0,
        "empty_records": empty_records,
        "missing_cells_total": missing_cells_total,
        "supported_message_types_observed": supported_observed,
        "unknown_message_types_observed": unknown_observed,
    }

    message_distribution = {
        "total_records": total_records,
        "missing_message_type_count": missing_msg_type_count,
        "by_message_type": by_message_type,
        "unknown_message_types": unknown_types,
        "unknown_record_count": unknown_record_count,
        "unknown_record_percentage": _pct(unknown_record_count, total_records),
    }

    field_completeness = _analyze_field_completeness(df, schema_version)

    timestamp_quality = {
        "received_at_utc": _analyze_received_at_utc(df),
        "received_mono_ns": _analyze_received_mono_ns(df),
        "time_usec": _analyze_time_usec(df, schema_version),
        "time_boot_ms": _analyze_time_boot_ms(df, schema_version),
    }

    gps_quality = _analyze_gps_quality(df, schema_version)
    sensor_availability = _analyze_sensor_availability(df, schema_version)
    duplicate_analysis = _analyze_duplicates(df, schema_version)

    total_cells = total_records * total_columns
    numeric_validity = {
        "invalid_numeric_count": int(dataset.metadata.get("invalid_numeric_count", 0)),
        "invalid_boolean_count": int(dataset.metadata.get("invalid_boolean_count", 0)),
        "missing_value_count": int(dataset.metadata.get("missing_value_count", missing_cells_total)),
        "total_cells": total_cells,
        "missing_cell_pct": _pct(
            int(dataset.metadata.get("missing_value_count", missing_cells_total)),
            total_cells,
        ),
    }

    limitations = _collect_limitations(
        dataset, dataset_summary, message_distribution, timestamp_quality
    )

    return {
        "dataset_summary": dataset_summary,
        "message_distribution": message_distribution,
        "field_completeness": field_completeness,
        "timestamp_quality": timestamp_quality,
        "gps_quality": gps_quality,
        "sensor_availability": sensor_availability,
        "duplicate_analysis": duplicate_analysis,
        "numeric_validity": numeric_validity,
        "limitations": limitations,
    }
