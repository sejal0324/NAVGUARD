"""Isolated filesystem storage and workspace registry access for NAVGUARD datasets."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import threading
from typing import Any, Callable, Literal
import uuid

import anyio
from fastapi import UploadFile, status

from backend.config import BackendSettings
from backend.errors import BackendApiError
from backend.serialization import to_json_safe
from telemetry_analysis.evaluation import (
    PROTECTED_DATASET_SHA256,
    EvaluationDataset,
    _validate_heldout_normal_candidate,
)
from telemetry_analysis.loader import TelemetryDataset, load_telemetry_csv
from telemetry_analysis.schema import SchemaValidationError, validate_csv_header

DatasetSourceKind = Literal["upload", "workspace_readonly"]

_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,250}$")
_SAFE_DATASET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def validate_upload_filename(raw_filename: str | None) -> str:
    """Validate and reject unsafe or path-traversal filenames for uploaded CSVs."""
    if raw_filename is None or not raw_filename.strip():
        raise BackendApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_FILENAME",
            message="Uploaded file must provide a non-empty .csv filename.",
        )

    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_filename):
        raise BackendApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_FILENAME",
            message="Uploaded filename contains invalid control characters.",
        )

    if "/" in raw_filename or "\\" in raw_filename or ".." in raw_filename:
        raise BackendApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_FILENAME",
            message="Uploaded filename must not contain path separators or traversal segments.",
            details={"filename": raw_filename},
        )

    candidate = raw_filename.strip()
    if candidate.startswith(".") or not candidate.lower().endswith(".csv"):
        raise BackendApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_FILENAME",
            message="Uploaded file must be a visible .csv file.",
            details={"filename": candidate},
        )

    if len(candidate) <= 4 or not _SAFE_FILENAME_RE.fullmatch(candidate):
        raise BackendApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_FILENAME",
            message="Uploaded filename contains unsupported characters.",
            details={"filename": candidate},
        )

    return candidate


def validate_dataset_id(dataset_id: str) -> str:
    """Validate dataset_id format and block any path-traversal characters."""
    if (
        not dataset_id
        or "/" in dataset_id
        or "\\" in dataset_id
        or ".." in dataset_id
        or "\x00" in dataset_id
        or not _SAFE_DATASET_ID_RE.fullmatch(dataset_id)
    ):
        raise BackendApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_DATASET_ID",
            message="Invalid dataset_id format.",
            details={"dataset_id": dataset_id},
        )
    return dataset_id


def _ensure_contained(base_dir: Path, target_path: Path) -> Path:
    resolved_base = base_dir.resolve()
    resolved_target = target_path.resolve()
    if not resolved_target.is_relative_to(resolved_base):
        raise BackendApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_RESOURCE_PATH",
            message="Resolved dataset path escapes allowed storage directory.",
        )
    return resolved_target


def compute_file_sha256(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Compute SHA-256 hex digest without modifying the underlying file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class StoredDatasetRecord:
    """Descriptor for either an isolated uploaded dataset or a read-only workspace dataset."""

    dataset_id: str
    source_kind: DatasetSourceKind
    deletable: bool
    filename: str
    csv_path: Path
    sha256: str | None
    byte_size: int | None
    schema_version: str | None
    created_at_utc: str | None
    load_metadata: dict[str, Any] | None = None
    workspace_info: dict[str, Any] | None = None


class DatasetStorage:
    """Manages isolated temporary CSV uploads and read-only workspace dataset discovery."""

    def __init__(self, settings: BackendSettings) -> None:
        self._settings = settings
        self._upload_root = settings.upload_dir.resolve()
        self._staging_dir = (self._upload_root / ".staging").resolve()
        self._datasets_dir = (self._upload_root / "datasets").resolve()
        self._cache_dir = (self._upload_root / ".cache").resolve()
        self._staging_dir.mkdir(parents=True, exist_ok=True)
        self._datasets_dir.mkdir(parents=True, exist_ok=True)
        self._cache_dir.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
        self._workspace_build_lock = threading.Lock()
        self._dataset_cache: OrderedDict[tuple[str, str], TelemetryDataset] = OrderedDict()
        self._flight_replay_cache: OrderedDict[tuple[str, str], Any] = OrderedDict()
        self._sha256_cache: dict[tuple[str, int, int], str] = {}
        self._manifest_summary_cache: dict[tuple[str, int, int], dict[str, Any]] = {}
        self._workspace_registry_cache: dict[str, EvaluationDataset] | None = None
        self._load_disk_caches()

    @property
    def upload_root(self) -> Path:
        return self._upload_root

    def _upload_entry_dir(self, dataset_id: str) -> Path:
        safe_id = validate_dataset_id(dataset_id)
        return _ensure_contained(self._datasets_dir, self._datasets_dir / safe_id)

    def _load_disk_caches(self) -> None:
        sha_file = self._cache_dir / "sha256_cache.json"
        if sha_file.is_file():
            try:
                raw = json.loads(sha_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for key_str, val in raw.items():
                        parts = str(key_str).rsplit("|", 2)
                        if len(parts) == 3 and isinstance(val, str):
                            self._sha256_cache[(parts[0], int(parts[1]), int(parts[2]))] = val
            except (OSError, ValueError, json.JSONDecodeError):
                pass

        man_file = self._cache_dir / "m392_manifest_cache.json"
        if man_file.is_file():
            try:
                raw = json.loads(man_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for key_str, val in raw.items():
                        parts = str(key_str).rsplit("|", 2)
                        if len(parts) == 3 and isinstance(val, dict):
                            self._manifest_summary_cache[(parts[0], int(parts[1]), int(parts[2]))] = val
            except (OSError, ValueError, json.JSONDecodeError):
                pass

    def _save_disk_caches(self) -> None:
        with self._lock:
            sha_payload = {
                f"{p}|{mtime}|{size}": digest
                for (p, mtime, size), digest in self._sha256_cache.items()
            }
            man_payload = {
                f"{p}|{mtime}|{size}": summary
                for (p, mtime, size), summary in self._manifest_summary_cache.items()
            }
        try:
            sha_tmp = self._cache_dir / f"sha256_cache.{uuid.uuid4().hex}.tmp"
            sha_tmp.write_text(json.dumps(sha_payload), encoding="utf-8")
            os.replace(sha_tmp, self._cache_dir / "sha256_cache.json")
        except OSError:
            pass
        try:
            man_tmp = self._cache_dir / f"m392_manifest_cache.{uuid.uuid4().hex}.tmp"
            man_tmp.write_text(json.dumps(man_payload), encoding="utf-8")
            os.replace(man_tmp, self._cache_dir / "m392_manifest_cache.json")
        except OSError:
            pass

    def cached_file_sha256(self, path: Path) -> str:
        """Return SHA-256 digest cached by (resolved_path, mtime_ns, size)."""
        resolved = path.resolve()
        st = resolved.stat()
        key = (str(resolved), int(st.st_mtime_ns), int(st.st_size))
        with self._lock:
            cached = self._sha256_cache.get(key)
        if cached is not None:
            return cached
        digest = compute_file_sha256(resolved)
        with self._lock:
            self._sha256_cache[key] = digest
        return digest

    def _read_manifest_summary(self, manifest_p: Path) -> dict[str, Any]:
        resolved = manifest_p.resolve()
        st = resolved.stat()
        key = (str(resolved), int(st.st_mtime_ns), int(st.st_size))
        with self._lock:
            cached = self._manifest_summary_cache.get(key)
        if cached is not None:
            return cached
        raw = json.loads(resolved.read_text(encoding="utf-8"))
        summary = {
            "evaluation_group": raw.get("evaluation_group"),
            "source_dataset_sha256": raw.get("source_dataset_sha256"),
            "generated_dataset_sha256": raw.get("generated_dataset_sha256"),
            "start_timestamp_mono_ns": raw.get("start_timestamp_mono_ns"),
            "end_timestamp_mono_ns": raw.get("end_timestamp_mono_ns"),
        }
        with self._lock:
            self._manifest_summary_cache[key] = summary
        return summary

    def _discover_workspace_datasets_fast(self) -> dict[str, EvaluationDataset]:
        """Discover read-only workspace datasets without loading entire CSVs into memory."""
        root = self._settings.repo_root
        entries: list[EvaluationDataset] = []
        cache_dirty = False

        # 1. Calibration + Development Normal Flight (Run01)
        run01_csv = root / "data/baseline_normal_run01_flight_20261207.csv"
        run01_meta = root / "data/baseline_normal_run01_flight_20261207.meta.json"
        entries.append(
            EvaluationDataset(
                dataset_id="run01_normal_flight",
                scenario_id="Run01_normal",
                dataset_path=run01_csv,
                expected_sha256=PROTECTED_DATASET_SHA256["data/baseline_normal_run01_flight_20261207.csv"],
                dataset_profile="integrity_v2.1",
                split="calibration",
                label_kind="normal_flight",
                flight_status="airborne_flight",
                evaluation_group="calibration_normal",
                has_ground_truth=False,
                has_injection_metadata=run01_meta.is_file(),
                metadata_path=run01_meta if run01_meta.is_file() else None,
                eligible_for_evaluation=run01_csv.is_file(),
                exclusion_reason=None if run01_csv.is_file() else "Dataset file missing.",
            )
        )

        # 2. M3.7 Stage A Development Fault Scenarios
        stage_a_specs = (
            ("stage_a_A", "StageA_A_gps_constant_offset", "m3_7_A_gps_constant_offset"),
            ("stage_a_B", "StageA_B_gps_gradual_drift", "m3_7_B_gps_gradual_drift"),
            ("stage_a_C", "StageA_C_gps_position_freeze", "m3_7_C_gps_position_freeze"),
            ("stage_a_D", "StageA_D_gps_missing_data", "m3_7_D_gps_missing_data"),
            ("stage_a_E", "StageA_E_gps_invalid_measurement", "m3_7_E_gps_invalid_measurement"),
            ("stage_a_F", "StageA_F_imu_accel_bias", "m3_7_F_imu_accel_bias"),
            ("stage_a_G", "StageA_G_imu_accel_spike", "m3_7_G_imu_accel_spike"),
            ("stage_a_H", "StageA_H_imu_gyro_bias", "m3_7_H_imu_gyro_bias"),
        )
        for did, sid, stem in stage_a_specs:
            rel_csv = f"data/experiments/m3_7/{stem}.csv"
            csv_p = root / rel_csv
            manifest_p = root / f"data/experiments/m3_7/{stem}.manifest.json"
            entries.append(
                EvaluationDataset(
                    dataset_id=did,
                    scenario_id=sid,
                    dataset_path=csv_p,
                    expected_sha256=PROTECTED_DATASET_SHA256.get(rel_csv),
                    dataset_profile="integrity_v2.1",
                    split="development",
                    label_kind="injected_fault",
                    flight_status="airborne_flight",
                    evaluation_group="development_fault_benchmark",
                    has_ground_truth=manifest_p.is_file(),
                    has_injection_metadata=manifest_p.is_file(),
                    metadata_path=manifest_p if manifest_p.is_file() else None,
                    eligible_for_evaluation=csv_p.is_file() and manifest_p.is_file(),
                    exclusion_reason=None if (csv_p.is_file() and manifest_p.is_file()) else "Missing CSV or manifest.",
                )
            )

        # 3. M3.7 Stage B Disarmed SITL Experiments
        stage_b_specs = (
            ("stage_b_gps_loss", "StageB_sitl_gps_loss", "sitl_gps_loss", True),
            ("stage_b_gps_wrong", "StageB_sitl_gps_wrong", "sitl_gps_wrong", True),
            ("stage_b_imu_accel_garbage", "StageB_sitl_imu_accel_garbage", "sitl_imu_accel_garbage", True),
            ("stage_b_imu_gyro_garbage", "StageB_sitl_imu_gyro_garbage", "sitl_imu_gyro_garbage", True),
            ("stage_b_gps_stuck_handshake", "StageB_sitl_gps_stuck_handshake", "sitl_gps_stuck_handshake", False),
        )
        for did, sid, stem, active_fault_eligible in stage_b_specs:
            rel_csv = f"data/experiments/m3_7b/{stem}.csv"
            csv_p = root / rel_csv
            meta_p = root / f"data/experiments/m3_7b/{stem}.meta.json"
            entries.append(
                EvaluationDataset(
                    dataset_id=did,
                    scenario_id=sid,
                    dataset_path=csv_p,
                    expected_sha256=PROTECTED_DATASET_SHA256.get(rel_csv),
                    dataset_profile="integrity_v2.1",
                    split="development",
                    label_kind="injected_fault" if active_fault_eligible else "stationary_control",
                    flight_status="disarmed_ground",
                    evaluation_group="development_fault_benchmark" if active_fault_eligible else "excluded_control",
                    has_ground_truth=meta_p.is_file(),
                    has_injection_metadata=meta_p.is_file(),
                    metadata_path=meta_p if meta_p.is_file() else None,
                    eligible_for_evaluation=(csv_p.is_file() and meta_p.is_file() and active_fault_eligible),
                    exclusion_reason=(
                        None
                        if active_fault_eligible
                        else "Stationary disarmed GPS-stuck handshake control: true vehicle does not move, so frozen GPS cannot diverge; excluded from fault-recall benchmark (FP safety check only)."
                    ),
                )
            )

        # 4. Archival / Rejected Non-Flight Captures
        archival_specs = (
            (
                "archival_run01_preflight",
                "Archival_run01_preflight",
                "data/baseline_normal_run01_20261207.csv",
                "integrity_v2.1",
                "stationary_ground",
                "Excluded by M3.5 baseline checks (alt_exc=0.133 m < 3.0 m, horizontal_span=0.170 m < 5.0 m): preflight stationary capture, not airborne flight.",
            ),
            (
                "archival_telemetry_m2_1",
                "Archival_telemetry_m2_1",
                "data/telemetry_m2_1.csv",
                "integrity_v2.1",
                "stationary_ground",
                "Excluded: M2.1/M3.5 static ground diagnostic dataset (alt_exc=0.093 m), not a flight baseline.",
            ),
            (
                "archival_telemetry_v2",
                "Archival_telemetry_v2",
                "data/telemetry_v2.csv",
                "integrity_v2",
                "stationary_ground",
                "Excluded: short 600-row integrity_v2 schema archival capture without baseline mission metadata.",
            ),
            (
                "archival_telemetry_v1",
                "Archival_telemetry_v1",
                "data/telemetry.csv",
                "legacy_v1",
                "stationary_ground",
                "Excluded: legacy_v1 38-column static capture lacking monotonic clock and required telemetry streams.",
            ),
        )
        for did, sid, rel_path, prof, fstatus, reason in archival_specs:
            entries.append(
                EvaluationDataset(
                    dataset_id=did,
                    scenario_id=sid,
                    dataset_path=root / rel_path,
                    dataset_profile=prof,
                    split="development",
                    label_kind="archival",
                    flight_status=fstatus,
                    has_ground_truth=False,
                    has_injection_metadata=False,
                    eligible_for_evaluation=False,
                    exclusion_reason=reason,
                )
            )

        # 5. Held-out Run02 / Run03 check without full CSV parsing for known protected baselines
        for idx, did, sid in ((2, "run02_heldout_flight", "Run02_heldout"), (3, "run03_heldout_flight", "Run03_heldout")):
            candidates = sorted((root / "data").glob(f"baseline_normal_run0{idx}*.csv"))
            valid_candidates: list[tuple[Path, Path, str | None]] = []
            for p in candidates:
                meta_p = p.with_suffix(".meta.json")
                rel_csv = f"data/{p.name}"
                protected_sha = PROTECTED_DATASET_SHA256.get(rel_csv)

                meta_obj: dict[str, Any] | None = None
                if meta_p.is_file():
                    try:
                        meta_obj = json.loads(meta_p.read_text(encoding="utf-8"))
                    except Exception:
                        meta_obj = None

                nominal_meta = (
                    meta_obj is not None
                    and meta_obj.get("status") == "COMPLETED_NOMINAL"
                    and meta_obj.get("condition") == "normal_nominal"
                    and meta_obj.get("recovery_verified") is True
                    and meta_obj.get("abort_reason") is None
                )

                if not meta_p.is_file():
                    is_valid = False
                    fstatus = "unknown"
                    excl_reason = (
                        "Missing companion .meta.json mission metadata; excluded from held-out flight evaluation."
                    )
                elif meta_obj is None:
                    is_valid = False
                    fstatus = "unknown"
                    excl_reason = (
                        "Malformed companion .meta.json mission metadata; excluded from held-out flight evaluation."
                    )
                elif not nominal_meta:
                    meta_status = meta_obj.get("status")
                    abort_reason = meta_obj.get("abort_reason")
                    condition = meta_obj.get("condition")
                    recovery_verified = meta_obj.get("recovery_verified")
                    is_valid = False
                    if meta_status != "COMPLETED_NOMINAL":
                        fstatus = "stationary_ground"
                        excl_reason = (
                            f"Rejected aborted ground capture (meta status={meta_status}; "
                            f"abort_reason={abort_reason}); excluded from held-out flight evaluation."
                        )
                    else:
                        fstatus = "unknown"
                        excl_reason = (
                            f"Incomplete/non-nominal held-out metadata (condition={condition}, "
                            f"recovery_verified={recovery_verified}, abort_reason={abort_reason}); excluded."
                        )
                elif protected_sha is not None:
                    try:
                        profile = validate_csv_header(p)
                        actual_sha = self.cached_file_sha256(p)
                        cache_dirty = True
                        if profile.version == "integrity_v2.1" and actual_sha == protected_sha:
                            valid_candidates.append((p, meta_p, protected_sha))
                            continue
                        excl_reason = (
                            f"Rejected held-out candidate: protected SHA-256 mismatch or schema {profile.version!r}."
                        )
                        fstatus = "unknown"
                        is_valid = False
                    except SchemaValidationError as err:
                        is_valid = False
                        fstatus = "unknown"
                        excl_reason = f"Telemetry CSV failed schema header validation ({err}); excluded."
                else:
                    is_valid, fstatus, excl_reason, _ = _validate_heldout_normal_candidate(p, meta_p)

                if not is_valid:
                    entries.append(
                        EvaluationDataset(
                            dataset_id=f"rejected_{p.stem}",
                            scenario_id=f"Rejected_{p.stem}",
                            dataset_path=p,
                            dataset_profile="integrity_v2.1",
                            split="development",
                            label_kind="archival",
                            flight_status=fstatus,
                            has_ground_truth=False,
                            has_injection_metadata=meta_p.is_file(),
                            metadata_path=meta_p if meta_p.is_file() else None,
                            eligible_for_evaluation=False,
                            exclusion_reason=excl_reason,
                        )
                    )
                else:
                    actual_sha = self.cached_file_sha256(p)
                    cache_dirty = True
                    valid_candidates.append((p, meta_p, actual_sha))

            if valid_candidates:
                p, mp, verified_sha = valid_candidates[0]
                entries.append(
                    EvaluationDataset(
                        dataset_id=did,
                        scenario_id=sid,
                        dataset_path=p,
                        expected_sha256=verified_sha,
                        dataset_profile="integrity_v2.1",
                        split="held_out",
                        label_kind="normal_flight",
                        flight_status="airborne_flight",
                        evaluation_group="heldout_normal",
                        has_ground_truth=False,
                        has_injection_metadata=True,
                        metadata_path=mp,
                        eligible_for_evaluation=True,
                    )
                )

        # 6. M3.9.2 Independent Held-Out Fault Experiments (fast stat-cached verification)
        valid_heldout_src_hashes = {
            self.cached_file_sha256(e.dataset_path)
            for e in entries
            if e.split == "held_out"
            and e.label_kind == "normal_flight"
            and e.eligible_for_evaluation
            and e.dataset_path.is_file()
        }
        m392_dir = root / "data/experiments/m3_9_2"
        if m392_dir.is_dir():
            for manifest_p in sorted(m392_dir.glob("*.manifest.json")):
                stem = manifest_p.name[: -len(".manifest.json")]
                csv_p = manifest_p.with_name(f"{stem}.csv")
                excl_reason_m392: str | None = None
                eval_group = "heldout_unseen_fault"
                src_hash_ok = False
                exp_csv_hash: str | None = None
                try:
                    m_obj = self._read_manifest_summary(manifest_p)
                    cache_dirty = True
                    eval_group = str(m_obj.get("evaluation_group") or "")
                    src_sha = m_obj.get("source_dataset_sha256")
                    exp_csv_hash = m_obj.get("generated_dataset_sha256")
                    st_ns = m_obj.get("start_timestamp_mono_ns")
                    en_ns = m_obj.get("end_timestamp_mono_ns")
                    if not csv_p.is_file():
                        excl_reason_m392 = f"Missing CSV file for M3.9.2 manifest {manifest_p.name}."
                    elif eval_group not in ("heldout_unseen_fault", "heldout_known_replication"):
                        excl_reason_m392 = (
                            f"Invalid evaluation_group={eval_group!r}; must explicitly distinguish unseen fault vs replication."
                        )
                    elif src_sha not in valid_heldout_src_hashes:
                        excl_reason_m392 = (
                            f"Source dataset hash {src_sha!r} is not an eligible held-out Run02/Run03 flight (data-leakage guard)."
                        )
                    elif exp_csv_hash and self.cached_file_sha256(csv_p) != exp_csv_hash:
                        excl_reason_m392 = f"Generated CSV SHA-256 mismatch vs manifest {manifest_p.name}."
                    elif st_ns is None or en_ns is None or int(en_ns) < int(st_ns):
                        excl_reason_m392 = f"Invalid injection timestamp interval in {manifest_p.name}."
                    else:
                        src_hash_ok = True
                except Exception as exc:
                    excl_reason_m392 = f"Malformed M3.9.2 manifest {manifest_p.name}: {exc}"

                entries.append(
                    EvaluationDataset(
                        dataset_id=stem,
                        scenario_id=stem,
                        dataset_path=csv_p,
                        expected_sha256=exp_csv_hash,
                        dataset_profile="integrity_v2.1",
                        split="held_out" if src_hash_ok else "development",
                        label_kind="injected_fault" if src_hash_ok else "archival",
                        flight_status="airborne_flight",
                        evaluation_group=eval_group if src_hash_ok else "excluded_invalid_m392",
                        has_ground_truth=src_hash_ok,
                        has_injection_metadata=True,
                        metadata_path=manifest_p,
                        eligible_for_evaluation=src_hash_ok,
                        exclusion_reason=excl_reason_m392,
                    )
                )

        if cache_dirty:
            self._save_disk_caches()

        return {
            entry.dataset_id: entry
            for entry in entries
            if entry.dataset_path.is_file()
        }

    def _workspace_registry_map(self) -> dict[str, EvaluationDataset]:
        if not self._settings.include_workspace_datasets:
            return {}
        with self._workspace_build_lock:
            with self._lock:
                if self._workspace_registry_cache is not None:
                    return self._workspace_registry_cache
            mapped = self._discover_workspace_datasets_fast()
            with self._lock:
                self._workspace_registry_cache = mapped
                return mapped

    def _workspace_entry_to_record(self, entry: EvaluationDataset) -> StoredDatasetRecord:
        stat = entry.dataset_path.stat()
        workspace_info = {
            "scenario_id": entry.scenario_id,
            "split": entry.split,
            "evaluation_group": entry.evaluation_group,
            "label_kind": entry.label_kind,
            "flight_status": entry.flight_status,
            "eligible_for_evaluation": entry.eligible_for_evaluation,
            "exclusion_reason": entry.exclusion_reason,
            "has_ground_truth": entry.has_ground_truth,
        }
        return StoredDatasetRecord(
            dataset_id=entry.dataset_id,
            source_kind="workspace_readonly",
            deletable=False,
            filename=entry.dataset_path.name,
            csv_path=entry.dataset_path,
            sha256=entry.expected_sha256,
            byte_size=int(stat.st_size),
            schema_version=entry.dataset_profile,
            created_at_utc=None,
            load_metadata=None,
            workspace_info=workspace_info,
        )

    def _read_upload_record(self, entry_dir: Path) -> StoredDatasetRecord | None:
        meta_path = entry_dir / "metadata.json"
        csv_path = entry_dir / "source.csv"
        if not meta_path.is_file() or not csv_path.is_file():
            return None
        try:
            payload = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        load_meta = payload.get("load_metadata") or {}
        return StoredDatasetRecord(
            dataset_id=str(payload["dataset_id"]),
            source_kind="upload",
            deletable=True,
            filename=str(payload["filename"]),
            csv_path=csv_path,
            sha256=str(payload["sha256"]),
            byte_size=int(payload["byte_size"]),
            schema_version=load_meta.get("schema_version"),
            created_at_utc=str(payload["created_at_utc"]),
            load_metadata=load_meta,
            workspace_info=None,
        )

    async def store_uploaded_csv(
        self,
        upload_file: UploadFile,
        validate_and_load: Callable[[Path], TelemetryDataset],
    ) -> tuple[StoredDatasetRecord, TelemetryDataset]:
        """Stream an UploadFile to staging, validate/load via core APIs, and commit atomically."""
        safe_filename = validate_upload_filename(upload_file.filename)
        max_bytes = self._settings.max_upload_bytes
        chunk_size = self._settings.upload_chunk_bytes

        content_length_raw = (
            upload_file.headers.get("content-length") if upload_file.headers else None
        )
        if content_length_raw is not None:
            try:
                declared_len = int(content_length_raw)
            except ValueError:
                declared_len = None
            if declared_len is not None and declared_len > max_bytes:
                raise BackendApiError(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    code="PAYLOAD_TOO_LARGE",
                    message=(
                        f"Uploaded file exceeds maximum allowed size of {max_bytes} bytes."
                    ),
                    details={"max_upload_bytes": max_bytes, "declared_bytes": declared_len},
                )

        staging_path = _ensure_contained(
            self._staging_dir, self._staging_dir / f"{uuid.uuid4().hex}.part"
        )
        hasher = hashlib.sha256()
        total_bytes = 0
        target_dir: Path | None = None
        committed = False

        try:
            with staging_path.open("wb") as out_handle:
                while True:
                    chunk = await upload_file.read(chunk_size)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > max_bytes:
                        raise BackendApiError(
                            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                            code="PAYLOAD_TOO_LARGE",
                            message=(
                                f"Uploaded file exceeds maximum allowed size of {max_bytes} bytes."
                            ),
                            details={"max_upload_bytes": max_bytes, "received_bytes": total_bytes},
                        )
                    hasher.update(chunk)
                    out_handle.write(chunk)

            if total_bytes == 0:
                raise BackendApiError(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    code="EMPTY_CSV_FILE",
                    message="Uploaded CSV file is empty (0 bytes).",
                )

            dataset = await anyio.to_thread.run_sync(validate_and_load, staging_path)
            sha256_hex = hasher.hexdigest()
            dataset_id = str(uuid.uuid4())
            target_dir = self._upload_entry_dir(dataset_id)
            target_dir.mkdir(parents=True, exist_ok=False)

            final_csv_path = _ensure_contained(target_dir, target_dir / "source.csv")
            os.replace(staging_path, final_csv_path)

            created_at = datetime.now(timezone.utc).isoformat()
            serialized_load_meta = to_json_safe(dataset.metadata)
            meta_payload = {
                "dataset_id": dataset_id,
                "source_kind": "upload",
                "filename": safe_filename,
                "sha256": sha256_hex,
                "byte_size": total_bytes,
                "created_at_utc": created_at,
                "load_metadata": serialized_load_meta,
            }
            meta_path = _ensure_contained(target_dir, target_dir / "metadata.json")
            meta_path.write_text(json.dumps(meta_payload, indent=2), encoding="utf-8")

            final_dataset = TelemetryDataset(
                dataframe=dataset.dataframe,
                schema_version=dataset.schema_version,
                schema_profile=dataset.schema_profile,
                source_path=final_csv_path,
                metadata=dataset.metadata,
            )
            self._put_cache(dataset_id, sha256_hex, final_dataset)
            committed = True

            record = StoredDatasetRecord(
                dataset_id=dataset_id,
                source_kind="upload",
                deletable=True,
                filename=safe_filename,
                csv_path=final_csv_path,
                sha256=sha256_hex,
                byte_size=total_bytes,
                schema_version=dataset.schema_version,
                created_at_utc=created_at,
                load_metadata=serialized_load_meta,
                workspace_info=None,
            )
            return record, final_dataset
        finally:
            if staging_path.exists():
                staging_path.unlink(missing_ok=True)
            if not committed and target_dir is not None and target_dir.exists():
                shutil.rmtree(target_dir, ignore_errors=True)

    def list_datasets(self) -> list[StoredDatasetRecord]:
        """List all uploaded datasets and available read-only workspace datasets."""
        records: list[StoredDatasetRecord] = []

        if self._datasets_dir.is_dir():
            for entry_dir in sorted(self._datasets_dir.iterdir()):
                if entry_dir.is_dir():
                    rec = self._read_upload_record(entry_dir)
                    if rec is not None:
                        records.append(rec)

        for entry in self._workspace_registry_map().values():
            records.append(self._workspace_entry_to_record(entry))

        return records

    def get_record(self, dataset_id: str) -> StoredDatasetRecord:
        """Resolve an uploaded or workspace dataset by dataset_id."""
        safe_id = validate_dataset_id(dataset_id)

        upload_dir = self._upload_entry_dir(safe_id)
        if upload_dir.is_dir():
            rec = self._read_upload_record(upload_dir)
            if rec is not None:
                return rec

        workspace_map = self._workspace_registry_map()
        if safe_id in workspace_map:
            return self._workspace_entry_to_record(workspace_map[safe_id])

        raise BackendApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="DATASET_NOT_FOUND",
            message=f"Dataset '{safe_id}' was not found.",
            details={"dataset_id": safe_id},
        )

    def resolve_sha256(self, record: StoredDatasetRecord) -> str:
        """Return existing SHA-256 or compute it read-only from disk using stat cache."""
        if record.sha256 is not None:
            return record.sha256
        return self.cached_file_sha256(record.csv_path)

    def get_cached_flight_replay(self, dataset_id: str, sha256_hex: str) -> Any | None:
        """Return cached aligned flight replay bundle if available."""
        cache_key = (dataset_id, sha256_hex)
        with self._lock:
            cached = self._flight_replay_cache.get(cache_key)
            if cached is not None:
                self._flight_replay_cache.move_to_end(cache_key)
                return cached
        return None

    def put_cached_flight_replay(self, dataset_id: str, sha256_hex: str, replay_obj: Any) -> None:
        """Cache aligned flight replay bundle bounded by dataset_cache_max_entries."""
        max_entries = self._settings.dataset_cache_max_entries
        if max_entries <= 0:
            return
        cache_key = (dataset_id, sha256_hex)
        with self._lock:
            self._flight_replay_cache[cache_key] = replay_obj
            self._flight_replay_cache.move_to_end(cache_key)
            while len(self._flight_replay_cache) > max_entries:
                self._flight_replay_cache.popitem(last=False)

    def load_dataset(self, record: StoredDatasetRecord) -> tuple[TelemetryDataset, str]:
        """Load a TelemetryDataset using telemetry_analysis.loader with read-only caching."""
        sha256_hex = self.resolve_sha256(record)
        cache_key = (record.dataset_id, sha256_hex)
        with self._lock:
            cached = self._dataset_cache.get(cache_key)
            if cached is not None:
                self._dataset_cache.move_to_end(cache_key)
                return cached, sha256_hex

        loaded = load_telemetry_csv(record.csv_path)
        self._put_cache(record.dataset_id, sha256_hex, loaded)
        return loaded, sha256_hex

    def _put_cache(self, dataset_id: str, sha256_hex: str, dataset: TelemetryDataset) -> None:
        max_entries = self._settings.dataset_cache_max_entries
        if max_entries <= 0:
            return
        cache_key = (dataset_id, sha256_hex)
        with self._lock:
            self._dataset_cache[cache_key] = dataset
            self._dataset_cache.move_to_end(cache_key)
            while len(self._dataset_cache) > max_entries:
                self._dataset_cache.popitem(last=False)

    def _evict_dataset_cache(self, dataset_id: str) -> None:
        with self._lock:
            keys_to_drop = [k for k in self._dataset_cache if k[0] == dataset_id]
            for key in keys_to_drop:
                del self._dataset_cache[key]
            replay_keys_to_drop = [k for k in self._flight_replay_cache if k[0] == dataset_id]
            for key in replay_keys_to_drop:
                del self._flight_replay_cache[key]

    def delete_uploaded_dataset(self, dataset_id: str) -> None:
        """Delete an uploaded dataset; forbid deleting read-only workspace datasets."""
        record = self.get_record(dataset_id)
        if record.source_kind != "upload" or not record.deletable:
            raise BackendApiError(
                status_code=status.HTTP_403_FORBIDDEN,
                code="WORKSPACE_DATASET_READ_ONLY",
                message=(
                    f"Workspace dataset '{record.dataset_id}' is read-only and cannot be deleted."
                ),
                details={"dataset_id": record.dataset_id, "source_kind": record.source_kind},
            )

        target_dir = self._upload_entry_dir(record.dataset_id)
        shutil.rmtree(target_dir)
        self._evict_dataset_cache(record.dataset_id)
