"""Recursive JSON-safe serialization utilities for NAVGUARD backend responses."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
import json
import math
import os
from collections.abc import Mapping
from typing import Any

from fastapi.responses import JSONResponse
import numpy as np
import pandas as pd


def _float_to_json_safe(value: float) -> float | None:
    if math.isnan(value) or math.isinf(value):
        return None
    return float(value)


def to_json_safe(value: Any) -> Any:
    """Recursively convert NumPy, Pandas, Path, timestamp, and non-finite floats to JSON-safe primitives."""
    if value is None or value is pd.NA or value is pd.NaT:
        return None

    if isinstance(value, bool):
        return value
    if isinstance(value, np.bool_):
        return bool(value)

    if isinstance(value, os.PathLike):
        return os.fspath(value)

    if isinstance(value, np.datetime64):
        if np.isnat(value):
            return None
        return pd.Timestamp(value).isoformat()

    if isinstance(value, pd.Timestamp):
        return None if pd.isna(value) else value.isoformat()

    if isinstance(value, np.timedelta64):
        if np.isnat(value):
            return None
        return _float_to_json_safe(pd.Timedelta(value).total_seconds())

    if isinstance(value, (pd.Timedelta, timedelta)):
        if pd.isna(value):
            return None
        return _float_to_json_safe(value.total_seconds())

    if isinstance(value, (datetime, date, time)):
        return value.isoformat()

    if isinstance(value, (int, np.integer)):
        return int(value)

    if isinstance(value, (float, np.floating)):
        return _float_to_json_safe(float(value))

    if isinstance(value, Decimal):
        return None if not value.is_finite() else float(value)

    if isinstance(value, str):
        return value

    if isinstance(value, np.ndarray):
        return [to_json_safe(item) for item in value.tolist()]

    if isinstance(value, (pd.Series, pd.Index)):
        return [to_json_safe(item) for item in value.tolist()]

    if isinstance(value, pd.DataFrame):
        return [
            {str(k): to_json_safe(v) for k, v in record.items()}
            for record in value.to_dict(orient="records")
        ]

    if isinstance(value, Mapping):
        return {str(k): to_json_safe(v) for k, v in value.items()}

    if isinstance(value, (list, tuple)):
        return [to_json_safe(item) for item in value]

    if isinstance(value, (set, frozenset)):
        converted = [to_json_safe(item) for item in value]
        return sorted(converted, key=lambda item: (item is not None, str(item)))

    if hasattr(value, "to_dict") and callable(value.to_dict):
        return to_json_safe(value.to_dict())

    if hasattr(value, "item") and callable(value.item):
        try:
            return to_json_safe(value.item())
        except Exception:
            pass

    if pd.isna(value):
        return None

    return value


def dumps_json_safe(value: Any, *, indent: int | None = None) -> str:
    """Serialize any supported structure to strict RFC 8259 JSON (disallowing NaN/Infinity)."""
    return json.dumps(
        to_json_safe(value),
        ensure_ascii=False,
        allow_nan=False,
        indent=indent,
    )


class SafeJSONResponse(JSONResponse):
    """JSONResponse that recursively sanitizes NumPy/Pandas/Path/non-finite floats before rendering."""

    def render(self, content: Any) -> bytes:
        return json.dumps(
            to_json_safe(content),
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
