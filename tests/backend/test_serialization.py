"""Tests for recursive JSON-safe serialization of scientific/telemetry types."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd

from backend.main import create_app
from backend.serialization import SafeJSONResponse, dumps_json_safe, to_json_safe


class _DummyResult:
    def to_dict(self) -> dict[str, object]:
        return {
            "count": np.int64(7),
            "ratio": np.float64(float("nan")),
            "path": Path("/tmp/dummy.csv"),
        }


def test_to_json_safe_handles_numpy_pandas_nonfinite_path_and_timestamps() -> None:
    ts = pd.Timestamp("2026-12-08T10:30:00Z")
    dt = datetime(2026, 12, 8, 10, 30, tzinfo=timezone.utc)
    payload = {
        "np_int": np.int64(42),
        "np_uint": np.uint32(12),
        "np_float": np.float64(3.25),
        "np_bool": np.bool_(True),
        "py_nan": float("nan"),
        "py_inf": float("inf"),
        "py_ninf": float("-inf"),
        "np_nan": np.float64("nan"),
        "decimal_finite": Decimal("1.5"),
        "decimal_nan": Decimal("NaN"),
        "pd_na": pd.NA,
        "pd_nat": pd.NaT,
        "np_nat": np.datetime64("NaT", "ns"),
        "np_dt": np.datetime64("2026-12-08T10:30:00"),
        "pd_ts": ts,
        "py_dt": dt,
        "py_date": date(2026, 12, 8),
        "py_time": time(10, 30, 0),
        "pd_td": pd.Timedelta(seconds=2.5),
        "py_td": timedelta(seconds=1.25),
        "np_td_nat": np.timedelta64("NaT", "ns"),
        "np_td_val": np.timedelta64(3, "s"),
        "path": Path("/home/sejal/NAVGUARD/data/sample.csv"),
        "array": np.array([1.0, np.nan, np.inf]),
        "series": pd.Series([10, pd.NA, np.nan]),
        "frame": pd.DataFrame({"a": [1, 2], "b": [float("nan"), 4.5]}),
        "to_dict_obj": _DummyResult(),
        "nested_tuple": (np.int32(1), float("inf")),
        "deterministic_set": {"b", "a"},
    }

    encoded = dumps_json_safe(payload)
    assert "NaN" not in encoded
    assert "Infinity" not in encoded

    decoded = json.loads(encoded)
    assert decoded["np_int"] == 42
    assert isinstance(decoded["np_int"], int)
    assert decoded["np_uint"] == 12
    assert decoded["np_float"] == 3.25
    assert decoded["np_bool"] is True
    assert decoded["py_nan"] is None
    assert decoded["py_inf"] is None
    assert decoded["py_ninf"] is None
    assert decoded["np_nan"] is None
    assert decoded["decimal_finite"] == 1.5
    assert decoded["decimal_nan"] is None
    assert decoded["pd_na"] is None
    assert decoded["pd_nat"] is None
    assert decoded["np_nat"] is None
    assert decoded["np_dt"].startswith("2026-12-08T10:30:00")
    assert decoded["pd_ts"] == ts.isoformat()
    assert decoded["py_dt"] == dt.isoformat()
    assert decoded["py_date"] == "2026-12-08"
    assert decoded["py_time"] == "10:30:00"
    assert decoded["pd_td"] == 2.5
    assert decoded["py_td"] == 1.25
    assert decoded["np_td_nat"] is None
    assert decoded["np_td_val"] == 3.0
    assert decoded["path"] == "/home/sejal/NAVGUARD/data/sample.csv"
    assert decoded["array"] == [1.0, None, None]
    assert decoded["series"] == [10, None, None]
    assert decoded["frame"] == [{"a": 1, "b": None}, {"a": 2, "b": 4.5}]
    assert decoded["to_dict_obj"] == {"count": 7, "ratio": None, "path": "/tmp/dummy.csv"}
    assert decoded["nested_tuple"] == [1, None]
    assert decoded["deterministic_set"] == ["a", "b"]


def test_safe_json_response_sanitizes_endpoint_outputs() -> None:
    app = create_app()

    ts = pd.Timestamp("2026-12-08T00:00:00Z")

    @app.get("/_test/unsafe-dict")
    def _unsafe_dict() -> dict[str, object]:
        return {
            "residual_m": float("nan"),
            "inf_val": float("inf"),
            "timestamp": ts,
            "file": Path("data/example.csv"),
        }

    @app.get("/_test/unsafe-direct-response")
    def _unsafe_direct_response() -> SafeJSONResponse:
        return SafeJSONResponse(
            content={
                "residual_m": np.float64("nan"),
                "count": np.int64(5),
                "series": pd.Series([1, pd.NA]),
                "timestamp": ts,
                "file": Path("data/example.csv"),
            }
        )

    client = TestClient(app)
    resp_dict = client.get("/_test/unsafe-dict")
    assert resp_dict.status_code == 200
    body_dict = resp_dict.json()
    assert body_dict["residual_m"] is None
    assert body_dict["inf_val"] is None
    assert body_dict["file"] == "data/example.csv"
    assert pd.Timestamp(body_dict["timestamp"]) == ts

    resp_direct = client.get("/_test/unsafe-direct-response")
    assert resp_direct.status_code == 200
    assert resp_direct.json() == {
        "residual_m": None,
        "count": 5,
        "series": [1, None],
        "timestamp": ts.isoformat(),
        "file": "data/example.csv",
    }
    assert to_json_safe(pd.NaT) is None
