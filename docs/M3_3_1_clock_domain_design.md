# NAVGUARD M3.3.1 — Clock-Domain Definitions and Timestamp Alignment Design

**Status:** Design specification (no code or schema changes in M3.3.1)  
**Branch:** `feature/telemetry-integrity`  
**Scope:** Timestamp semantics, trust hierarchy, schema/message alignment eligibility, edge-case handling, and proposed M3.3.2 interfaces for `legacy_v1`, `integrity_v2`, and `integrity_v2.1`.

---

## 1. Inspected Baseline & Ground Truth

This design is grounded strictly in the current repository implementation without assuming synchronization guarantees that the collector does not provide:

- `telemetry_collector.py`:
  - Connects via `udpin:0.0.0.0:14540` (PX4 SITL `onboard` stream mode).
  - Samples host timestamps (`received_at_utc` via `datetime.now(timezone.utc).isoformat()` and `received_mono_ns` via `time.monotonic_ns()`) immediately after `connection.recv_match()` returns a message.
  - Does **not** run MAVLink `TIMESYNC` or `SYSTEM_TIME` clock-offset estimation, and does **not** calibrate onboard-to-host clock skew or UDP transport latency.
  - Filters messages to the single vehicle `target_system` identified by `wait_for_vehicle_heartbeat()`, records `src_system` and `src_component`, and classifies `time_usec` via `UNIX_EPOCH_THRESHOLD_US = 1_000_000_000_000_000` (`1e15` µs).
- `telemetry_analysis/schema.py`:
  - Defines `LEGACY_V1_SCHEMA` (38 cols), `INTEGRITY_V2_SCHEMA` (85 cols), and `INTEGRITY_V2_1_SCHEMA` (86 cols) with explicit `timestamp_domains` metadata.
- `telemetry_analysis/loader.py`:
  - Preserves exact integer precision using Pandas nullable `UInt64` (`received_mono_ns`, `time_usec`) and `UInt32` (`time_boot_ms`), leaving missing cells as `pd.NA` and counting invalid tokens in `metadata["invalid_numeric_count"]`.
- `telemetry_analysis/applicability.py` & `telemetry_analysis/quality_analyzer.py`:
  - Separate message-specific applicability (including `HEARTBEAT` PX4 conditionals and `GPS_RAW_INT` `gps_fix_type >= 2` conditionals) and group onboard timestamps by `(src_system, src_component, message_type, time_usec_domain)` where available.

---

## 2. Clock-Domain Definitions

| Column | Clock Source & Units | Schemas | Loader Dtype | Meaning | Guarantees & Limitations |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `received_at_utc` | Host OS wall clock (`UTC`, ISO-8601 string) | `legacy_v1`, `integrity_v2`, `integrity_v2.1` | String (`str` / `<NA>`) | Human-readable UTC timestamp recorded on the host immediately after `recv_match()`. | Timezone-aware (`+00:00`) when emitted by collector. **Not monotonic**: vulnerable to NTP slews/steps, manual clock changes, and UDP/OS scheduling jitter. Intended for human-readable event indexing, **not** primary elapsed-time arithmetic. |
| `received_mono_ns` | Host OS monotonic clock (`time.monotonic_ns()`, integer ns) | `integrity_v2`, `integrity_v2.1` | Nullable `UInt64` | Monotonic nanosecond timestamp recorded on the host at the same point as `received_at_utc`. | Immune to NTP/wall-clock jumps within a single host boot session. **Not comparable** across host reboots or different capture machines. Subject to UDP queuing and Python scheduler jitter between PX4 transmit and host `recv_match()`. |
| `time_usec` | Onboard MAVLink `uint64_t` timestamp (`µs`) | `legacy_v1`, `integrity_v2`, `integrity_v2.1` | Nullable `UInt64` | Onboard microsecond timestamp on `GPS_RAW_INT`, `HIGHRES_IMU`, and `ESTIMATOR_STATUS`. | **Dual-domain in MAVLink**: may be microseconds since autopilot boot **or** microseconds since UNIX epoch (`1970-01-01T00:00:00Z`). In PX4: `HIGHRES_IMU.time_usec` is `imu.timestamp_sample` (boot), `ESTIMATOR_STATUS.time_usec` is `est.timestamp` (boot), and `GPS_RAW_INT.time_usec` is `gnss.time_utc_usec` if `> 0` (UNIX epoch) else `gnss.timestamp` (boot). `0` is preserved as `0` (`boot_us` when tagged), which can occur on PX4 `NO_GPS` fallback frames. |
| `time_usec_domain` | Collector-inferred domain tag (`"boot_us"` \| `"unix_epoch_us"`) | `integrity_v2`, `integrity_v2.1` | String (`str` / `<NA>`) | Domain label assigned by `classify_time_usec(time_usec)` (`>= 1e15` → `"unix_epoch_us"`, `0 <= t < 1e15` → `"boot_us"`). | Disambiguates `time_usec` without altering raw integer values. Absent in `legacy_v1`. Note: `GPS_RAW_INT` can transition from `"boot_us"` to `"unix_epoch_us"` mid-capture once GNSS acquires UTC time lock. |
| `time_boot_ms` | Onboard MAVLink `uint32_t` boot clock (`ms`) | `legacy_v1`, `integrity_v2`, `integrity_v2.1` | Nullable `UInt32` | Milliseconds since autopilot boot on `ATTITUDE`, `GLOBAL_POSITION_INT`, and `LOCAL_POSITION_NED`. | Always onboard boot-time domain, **1 ms quantization** (coarser than `time_usec` and `received_mono_ns`; adjacent high-rate messages such as 100 Hz `ATTITUDE` can legitimately share the same millisecond value). Wraps at `2^32` ms (~49.7 days) and resets to `0` on autopilot reboot. |

### Core Clock-Domain Invariants

1. **`received_mono_ns` is the primary cross-message alignment clock** whenever it is present and valid (`integrity_v2`, `integrity_v2.1`).
2. **`received_at_utc` is for human-readable event indexing**, never the primary elapsed-time clock when `received_mono_ns` is available.
3. **Host clocks and onboard clocks belong to separate domains**: onboard `time_usec` / `time_boot_ms` must remain separate from host `received_mono_ns` / `received_at_utc` unless an explicit, validated clock-offset relationship (e.g., future `TIMESYNC` support) is established.
4. **Never silently mix `time_usec` and `time_boot_ms`**: even when `time_usec_domain == "boot_us"`, `time_usec` and `time_boot_ms` differ in resolution (1 µs vs 1 ms truncation), origin semantics (e.g., IMU sample timestamp vs. EKF publication timestamp), and potential mid-run UTC switching (`GPS_RAW_INT`).
5. **Group onboard timestamps strictly by `(src_system, src_component, message_type, time_usec_domain)`** (for `time_usec`) or `(src_system, src_component, message_type)` (for `time_boot_ms`) when source IDs are present.
6. **Never fabricate or interpolate missing or invalid timestamps**.

---

## 3. Timestamp Trust Hierarchy

### 3.1 Cross-Message Alignment (Comparing Different MAVLink Message Types)

| Tier | Clock Source | Applicable Schemas | Trust Level & Use |
| :--- | :--- | :--- | :--- |
| **Tier 1 (Primary)** | `received_mono_ns` | `integrity_v2`, `integrity_v2.1` | **Highest for cross-message alignment** within a single continuous host capture session. Monotonic, nanosecond-resolution, covers all 8 message types (including `HEARTBEAT` and `SYS_STATUS`), and immune to NTP jumps. |
| **Tier 2 (Degraded Fallback)** | `received_at_utc` | `legacy_v1` (or rows missing `received_mono_ns` in degraded files) | **Degraded fallback only**. Must emit an explicit warning/limitation flag because NTP steps or clock adjustments can distort deltas and ordering. |
| **Tier 3 (Restricted Onboard Cross-Stream)** | `time_boot_ms` across `{ATTITUDE, GLOBAL_POSITION_INT, LOCAL_POSITION_NED}` from the **same** `(src_system, src_component)` and **same** continuous boot epoch | `integrity_v2`, `integrity_v2.1` (cautiously `legacy_v1` with caveat) | **Secondary diagnostic cross-check only** (1 ms resolution). Allowed only after verifying no boot reset/wraparound and no multi-source mixing. Never valid for `HEARTBEAT`, `SYS_STATUS`, or `time_usec`-only messages. |
| **Prohibited** | Mixing `time_usec` with `time_boot_ms`, mixing `boot_us` with `unix_epoch_us`, or subtracting onboard timestamps from host timestamps | All schemas | **Invalid**. Must be rejected by alignment interfaces. |

### 3.2 Intra-Stream Timing (Rate, Jitter, and Ordering Within One Stream)

| Tier | Clock Source | Grouping Key | Trust Level & Use |
| :--- | :--- | :--- | :--- |
| **Tier 1** | `time_usec` (`time_usec_domain == "boot_us"`) | `(src_system, src_component, message_type, "boot_us")` | **Highest** for intra-stream sample timing on `HIGHRES_IMU`, `ESTIMATOR_STATUS`, and `GPS_RAW_INT` (when in `boot_us`). |
| **Tier 1 (GNSS UTC)** | `time_usec` (`time_usec_domain == "unix_epoch_us"`) | `(src_system, src_component, message_type, "unix_epoch_us")` | **High** for GNSS UTC sample spacing; isolated from `boot_us` streams. |
| **Tier 2** | `time_boot_ms` | `(src_system, src_component, message_type)` | **High** for 1 ms-quantized onboard rate/ordering on `ATTITUDE`, `GLOBAL_POSITION_INT`, `LOCAL_POSITION_NED`; expect occasional equal adjacent values at >= 100 Hz. |
| **Tier 3** | `received_mono_ns` | `(src_system, src_component, message_type)` | **Primary** for arrival-rate/dropout monitoring across **all** message types (including `HEARTBEAT` and `SYS_STATUS`). |
| **Tier 4 (Ambiguous)** | `legacy_v1` `time_usec` | `message_type` only | **Low / ambiguous**. Lacks `time_usec_domain`, `src_system`, and `src_component`; cannot distinguish UNIX epoch vs boot time or separate vehicles/components. |

---

## 4. Schema-Specific Alignment Eligibility

| Capability / Property | `legacy_v1` (38 cols) | `integrity_v2` (85 cols) | `integrity_v2.1` (86 cols) |
| :--- | :--- | :--- | :--- |
| Primary cross-message host clock | `received_at_utc` (degraded fallback) | `received_mono_ns` | `received_mono_ns` |
| Monotonic host clock (`received_mono_ns`) | Absent | Present (`UInt64`) | Present (`UInt64`) |
| Source identity (`src_system`, `src_component`) | Absent | Present (`UInt8`) | Present (`UInt8`) |
| Onboard `time_usec` domain tag (`time_usec_domain`) | Absent (`ambiguous_untagged`) | Present | Present |
| Explicit GPS validity flag (`gps_position_valid`) | Absent (must derive `gps_fix_type >= 2`) | Absent (must derive `gps_fix_type >= 2`) | Present (`boolean`) |
| Raw GPS vs. fused position separation | **Shared** (`latitude_deg`, `longitude_deg`, `altitude_m`) — must filter by `message_type` | **Separated** (`gps_*` vs `gpos_*`) | **Separated** (`gps_*` vs `gpos_*`) |
| Global vs. local velocity separation | **Shared** (`velocity_x/y/z_mps`) — must filter by `message_type` | **Separated** (`gpos_*` vs `local_*`) | **Separated** (`gpos_*` vs `local_*`) |
| Supported message types | 5 (`GPS_RAW_INT`, `GLOBAL_POSITION_INT`, `ATTITUDE`, `LOCAL_POSITION_NED`, `HIGHRES_IMU`) | All 8 (adds `HEARTBEAT`, `ESTIMATOR_STATUS`, `SYS_STATUS`) | All 8 |
| Overall M3.3 alignment mode | **Degraded / Legacy Mode** (host UTC fallback, single-source assumption, mandatory limitation flags) | **Full Host-Aligned Mode** (with derived GPS fix validity caveat) | **Full Host-Aligned Mode** (recommended baseline) |

---

## 5. Message-Specific Alignment Rules

Typical PX4 `onboard` stream rates below reflect `PX4-Autopilot/src/modules/mavlink/mavlink_main.cpp` (`streams_mode_onboard`) on UDP port `14540`.

| Message Type | Onboard Timestamp Field | Typical PX4 Rate | Host-Clock Alignment Eligible | Onboard-Clock Intra-Stream Eligible | Preconditions & Join Semantics |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `GPS_RAW_INT` | `time_usec` (`boot_us` or `unix_epoch_us`) | Sensor-driven (`unlimited_rate`) | Yes | Yes, grouped by `(src_sys, src_comp, "GPS_RAW_INT", time_usec_domain)` | Position/velocity/DOP comparisons require `gps_position_valid == True` (v2.1) or `gps_fix_type >= 2` (v1/v2). Note `time_usec == 0` can appear on PX4 `NO_GPS` fallback frames. |
| `GLOBAL_POSITION_INT` | `time_boot_ms` | 50 Hz | Yes | Yes, grouped by `(src_sys, src_comp, "GLOBAL_POSITION_INT")` | Fused global EKF estimate; do **not** treat missing `gpos_heading_deg` (`hdg == 65535`) as invalid position. |
| `ATTITUDE` | `time_boot_ms` | 100 Hz | Yes | Yes, grouped by `(src_sys, src_comp, "ATTITUDE")` | At 100 Hz (`10 ms` nominal, `8–12 ms` observed), adjacent messages can share `time_boot_ms` if sub-ms rounded; preserve arrival order via `received_mono_ns`. |
| `LOCAL_POSITION_NED` | `time_boot_ms` | 30 Hz | Yes | Yes, grouped by `(src_sys, src_comp, "LOCAL_POSITION_NED")` | Fused local NED frame. Do not linearly interpolate across large gaps (> tolerance). |
| `HIGHRES_IMU` | `time_usec` (`boot_us`) | 50 Hz | Yes (macro windowing only) | Yes, grouped by `(src_sys, src_comp, "HIGHRES_IMU", "boot_us")` | Check `imu_fields_updated` bitmask (v2/v2.1) before treating mag/baro/temperature fields as fresh samples (PX4 repeats cached mag/baro values on faster accel/gyro ticks). |
| `ESTIMATOR_STATUS` | `time_usec` (`boot_us`) | 1 Hz | Yes (nearest-prior state context) | Yes, grouped by `(src_sys, src_comp, "ESTIMATOR_STATUS", "boot_us")` | Innovation ratios (`NaN` when inactive) and `est_flags` represent estimator state; use backward/asof state lookup within bounded tolerance, **never** linear interpolation on `est_flags`. |
| `SYS_STATUS` | **None** | 5 Hz (on update) | Yes (state context only) | **No** (no onboard timestamp) | Align strictly by `received_mono_ns` (or `received_at_utc` in `legacy_v1`? N/A, absent in v1) using backward/nearest-prior lookup; never linearly interpolate bitmasks (`sys_sensors_*`). |
| `HEARTBEAT` | **None** | 1 Hz | Yes (mode/arming context only) | **No** (no onboard timestamp) | Align strictly by `received_mono_ns` using backward step-function lookup (`asof` backward) to attach vehicle mode (`hb_base_mode`, `hb_custom_mode`, `hb_system_status`); never interpolate enum/bitmask fields. |

---

## 6. Handling Duplicate, Out-of-Order, Reset, Gap, and Multi-Source Events

### 6.1 Missing or Invalid Timestamps
- Rows with `<NA>` or invalid alignment timestamps (e.g., negative `received_mono_ns`, unparseable/naive `received_at_utc`) **must be excluded** from time-indexed alignment and delta calculations, counted in alignment diagnostics, and **never fabricated or interpolated**.
- Rows with missing `src_system` or `src_component` in `integrity_v2`/`integrity_v2.1` must not be merged into a known `(src_system, src_component)` group; they are isolated under an explicit `(None, None)` bucket or rejected depending on strictness policy.

### 6.2 Duplicate Timestamps
- **Host clock duplicates**: Two different messages arriving in the same host microsecond/nanosecond (`received_mono_ns` tie) are possible under bursty UDP reads. Preserve original capture row order as deterministic tie-breaker; never drop distinct `message_type` rows.
- **Onboard `time_boot_ms` duplicates**: Valid at high rates or integer millisecond truncation (observed once on `ATTITUDE` in `data/telemetry.csv`). For intra-stream sample deduplication, only identical `(src_system, src_component, message_type, time_boot_ms)` **and** identical payload/or explicit policy are duplicates; for alignment on `received_mono_ns`, millisecond onboard ties do not interfere.
- **Repeated timestamps across different `message_type`s**: Completely normal (e.g., `ATTITUDE` and `GLOBAL_POSITION_INT` both stamped at `time_boot_ms = 2481180` in `data/telemetry.csv`). Never treat cross-message timestamp equality as a duplicate row.

### 6.3 Out-of-Order Timestamps
- **Host `received_mono_ns` inversion** (`t[i] < t[i-1]`): Indicates concatenated captures from different host boots or external CSV tampering. **Action**: halt monotonic alignment across the inversion boundary (segment into contiguous monotonic epochs or raise `AlignmentError` in strict mode).
- **Host `received_at_utc` inversion**: Can occur due to NTP backward steps. Flag in diagnostics; do not mutate/sort original DataFrame in place.
- **Onboard timestamp inversion** (`time_boot_ms` or `time_usec` decreasing within the same `(src_system, src_component, message_type, domain)` stream): Indicates UDP packet reordering, autopilot reboot/reset, or `uint32_t` rollover (`time_boot_ms`). **Action**: do not silently sort across a reset; split into monotonic onboard segments or exclude inverted samples per policy, and record segment/inversion counts.

### 6.4 Clock Resets, Rollovers, and Domain Transitions
- **`time_boot_ms` reset or 49.7-day rollover**: Detected when `time_boot_ms` drops significantly (e.g., `t[i] < t[i-1]`). Split the onboard stream into distinct `boot_epoch_id` segments rather than subtracting post-reset from pre-reset timestamps.
- **`GPS_RAW_INT` domain transition (`boot_us` → `unix_epoch_us`)**: When GNSS acquires UTC time lock mid-flight, `time_usec` jumps from ~`10^9` (`boot_us`) to ~`1.7e15` (`unix_epoch_us`). Because grouping includes `time_usec_domain`, `boot_us` and `unix_epoch_us` are segmented separately and never compared directly.
- **Multiple host sessions appended to one CSV**: `telemetry_collector.py` opens `OUTPUT_FILE` in append mode (`"a"`). If two runs separated by a host reboot or autopilot restart are appended to the same CSV, `received_mono_ns` and `time_boot_ms` will reset/jump backward or forward discontinuously. M3.3.2 must segment sessions at any negative monotonic delta (`received_mono_ns[i] < received_mono_ns[i-1]`) or large configurable session gap.

### 6.5 Large Receive-Time Gaps
- Never silently match telemetry across multi-second gaps as if measurements were contemporaneous.
- Every cross-message alignment query (e.g., `merge_asof` / nearest-neighbor / window aggregation) must enforce an explicit, domain-appropriate `max_tolerance` (e.g., `<= 250 ms` for GPS-to-EFK position pairing, `<= 2000 ms` for 1 Hz `HEARTBEAT`/`ESTIMATOR_STATUS` state attachment). Matches exceeding `max_tolerance` must remain `pd.NA` / unmatched and be counted in alignment coverage metrics.

### 6.6 Multiple MAVLink Sources
- Even though `telemetry_collector.py` filters incoming packets to `target_system` from the initial vehicle heartbeat, a vehicle can contain multiple components (`src_component`, e.g., autopilot `1`, companion/GPS/gimbal), or historical/merged CSVs could contain multiple `src_system` IDs.
- All alignment and stream segmentation in `integrity_v2` and `integrity_v2.1` **must partition by `(src_system, src_component)`** before aligning messages or computing deltas.
- In `legacy_v1`, where source IDs are absent, treat the dataset as a single unverified source and emit an explicit limitation.

### 6.7 Messages Without Onboard Timestamps (`HEARTBEAT`, `SYS_STATUS`)
- `HEARTBEAT` and `SYS_STATUS` contain **no** onboard timestamp field (`time_usec` and `time_boot_ms` are always `pd.NA`).
- They are eligible **only** for host receive-time (`received_mono_ns`) backward/asof state attachment (e.g., determining whether the vehicle was armed, in `AUTO`/`OFFBOARD` mode, or reporting healthy GPS/IMU flags at the arrival time of a navigation message).
- They must **never** have synthetic `time_usec` or `time_boot_ms` values backfilled onto them.

---

## 7. Feature Compatibility Assessment (Host Receive-Time vs. Additional Assumptions)

### 7.1 Features Safe Using Host Receive-Time Alignment (`received_mono_ns`, Bounded Tolerance)
Provided `received_mono_ns` is continuous (no host reboot discontinuity) and tolerance windows match message rates:
1. **Macro GPS vs. Fused Position Consistency** (`GPS_RAW_INT` vs. `GLOBAL_POSITION_INT` horizontal/vertical position residual & ground-speed delta, with `gps_fix_type >= 2` / `gps_position_valid == True`). At 5–50 Hz over local UDP (`< 10 ms` typical host arrival spacing), 50–250 ms alignment windows are well within vehicle dynamics for multi-meter drift/jump checks.
2. **Estimator Health & Innovation Context** (`ESTIMATOR_STATUS` `est_*_ratio`, `est_pos_*_accuracy_m`, `est_flags` paired with `GPS_RAW_INT` / `GLOBAL_POSITION_INT`).
3. **Vehicle Mode, Arming, and Sensor Health Context** (`HEARTBEAT` modes/armed state and `SYS_STATUS` sensor masks/load/battery attached to navigation samples via backward `asof` within 1.5–2.0 s).
4. **Telemetry Stream Rate, Dropout, and Arrival-Jitter Features** (message rates, inter-arrival gaps, missing-packet periods per `(src_system, src_component, message_type)`).

### 7.2 Features Requiring Additional Timing Assumptions or Synchronization
These features **cannot** rely safely on uncalibrated host `received_mono_ns` alone:
1. **High-Rate IMU-to-Attitude / IMU-to-Velocity Integration** (`HIGHRES_IMU` 50+ Hz vs. `ATTITUDE` 100 Hz / `LOCAL_POSITION_NED` 30 Hz): Requires sub-millisecond to few-millisecond sample synchronization and calibrated clock offset/jitter bounds; UDP receive jitter and variable OS scheduling can introduce artificial phase lag.
2. **Sub-10 ms Filter Transport-Delay / Phase-Lag Estimation**: Comparing exact onboard sensor measurement instant (`HIGHRES_IMU.time_usec`) to EKF output instant (`ATTITUDE.time_boot_ms`) requires MAVLink `TIMESYNC` or shared onboard clock origin validation.
3. **Cross-Host or Multi-Vehicle Distributed Correlation**: Requires synchronized wall clocks (NTP/PTP/GNSS PPS), as `received_mono_ns` is local to a single host boot.

---

## 8. Known Limitations

1. **No host-to-autopilot clock offset calibration**: `telemetry_collector.py` does not exchange `TIMESYNC` or `SYSTEM_TIME`, so the offset and drift between host `received_mono_ns` and PX4 `time_boot_ms` / `time_usec` are unknown.
2. **Appended multi-session CSVs**: `telemetry_collector.py` appends to `OUTPUT_FILE`; if a file spans host or PX4 reboots, `received_mono_ns` and `time_boot_ms` will exhibit discontinuities that require session segmentation.
3. **`legacy_v1` structural gaps**: No `received_mono_ns`, no `src_system`/`src_component`, untagged `time_usec`, shared `GPS_RAW_INT`/`GLOBAL_POSITION_INT` position columns, shared `GLOBAL_POSITION_INT`/`LOCAL_POSITION_NED` velocity columns, and no `HEARTBEAT`/`ESTIMATOR_STATUS`/`SYS_STATUS`.
4. **`integrity_v2` GPS validity flag**: `data/telemetry_v2.csv` (85 columns) lacks `gps_position_valid`; M3.3.2 must fall back to `gps_fix_type >= 2` on `integrity_v2` and `legacy_v1`.
5. **UDP receive-time jitter**: Real-world RF telemetry links (unlike loopback SITL) introduce variable radio latency and packet batching, widening the gap between onboard emission time and `received_mono_ns`.
6. **Zero `time_usec` on `NO_GPS`**: PX4's `GPS_RAW_INT` 1 Hz no-GPS fallback emits `time_usec = 0`, which M2.1 tags as `(0, "boot_us")` alongside `gps_position_valid = False`; onboard-clock analysis must gate on `gps_position_valid` / `fix_type` or exclude `time_usec == 0` on `NO_GPS` rows.

---

## 9. Proposed Interfaces for M3.3.2

All M3.3.2 components should live in a new read-only module `telemetry_analysis/alignment.py`, consuming `TelemetryDataset` from `telemetry_analysis.loader` without mutating `dataset.dataframe` or breaking M3.1/M3.2 contracts.

```python
from dataclasses import dataclass
from typing import Any, Literal
import pandas as pd

from telemetry_analysis.loader import TelemetryDataset

AlignmentClock = Literal["received_mono_ns", "received_at_utc"]


@dataclass(frozen=True)
class AlignmentConfig:
    """Configuration for read-only cross-message telemetry alignment."""

    allow_legacy_utc_fallback: bool = False
    default_tolerance_ns: int = 250_000_000          # 250 ms for dynamic nav signals
    state_context_tolerance_ns: int = 2_000_000_000  # 2.0 s for 1 Hz HEARTBEAT/ESTIMATOR_STATUS
    session_gap_threshold_ns: int = 5_000_000_000    # 5.0 s gap marks a session break
    require_valid_gps_fix: bool = True               # Gate GPS_RAW_INT on valid fix


@dataclass(frozen=True)
class AlignmentResult:
    """Aligned read-only DataFrame and alignment provenance metadata."""

    aligned_frame: pd.DataFrame
    schema_version: str
    alignment_clock: AlignmentClock
    is_degraded_clock: bool
    source_groups: tuple[tuple[int | None, int | None], ...]
    session_count: int
    diagnostics: dict[str, Any]
    limitations: tuple[str, ...]


def select_alignment_clock(
    dataset: TelemetryDataset,
    config: AlignmentConfig,
) -> tuple[AlignmentClock, bool]:
    """Select primary host alignment clock; raise ValueError if legacy fallback disallowed."""


def segment_host_sessions(
    df: pd.DataFrame,
    clock: AlignmentClock,
    gap_threshold_ns: int,
) -> pd.Series:
    """Return integer session_id Series splitting on clock inversions or large gaps."""


def align_reference_stream(
    dataset: TelemetryDataset,
    reference_message_type: str,
    target_message_types: tuple[str, ...],
    config: AlignmentConfig | None = None,
) -> AlignmentResult:
    """Align target streams onto a reference message stream within (source, session, tolerance)."""
```

Key behavioral guarantees for M3.3.2:
- `align_reference_stream()` operates on copies/views only (`dataset.dataframe` is never sorted or mutated in place).
- Missing timestamps are excluded from `merge_asof` matching and reported in `diagnostics["excluded_missing_timestamp_rows"]`.
- `HEARTBEAT`, `SYS_STATUS`, and `ESTIMATOR_STATUS` use backward-only (`direction="backward"`) state attachment within `state_context_tolerance_ns`.
- `GPS_RAW_INT` rows with `gps_position_valid == False` (or `gps_fix_type < 2`) are excluded from position-pairing by default when `config.require_valid_gps_fix=True`.

---

## 10. Concrete Examples of Valid and Invalid Timestamp Comparisons

### Example 1 — VALID: Cross-message pairing via `received_mono_ns` in `integrity_v2` / `integrity_v2.1`
- **Comparison**: Pairing a `GPS_RAW_INT` row (`src_system=1, src_component=1, received_mono_ns=30_726_505_991_204`) with the nearest `GLOBAL_POSITION_INT` row (`src_system=1, src_component=1, received_mono_ns=30_726_489_256_689`).
- **Delta**: `16_734_515` ns (`~16.73 ms`, well within `250 ms` tolerance).
- **Why valid**: Both rows come from the same host capture session, share the monotonic `received_mono_ns` clock domain, and belong to the same `(src_system, src_component)`.

### Example 2 — INVALID: Subtracting `time_usec` (`GPS_RAW_INT`) from `time_boot_ms` (`GLOBAL_POSITION_INT`)
- **Comparison**: `GPS_RAW_INT.time_usec * 1e-3` vs `GLOBAL_POSITION_INT.time_boot_ms`.
- **Why invalid**:
  1. In `GPS_RAW_INT`, `time_usec` can be `unix_epoch_us` (`~1.79e15` µs), whereas `time_boot_ms` is milliseconds since boot (`~1.79e7` ms), producing a nonsensical ~56-year offset.
  2. Even when `time_usec_domain == "boot_us"`, `time_boot_ms` is quantized to 1 ms and `GPS_RAW_INT` can switch domains mid-flight once GNSS UTC lock arrives.

### Example 3 — INVALID: Comparing `time_usec` across `boot_us` and `unix_epoch_us` within `GPS_RAW_INT`
- **Comparison**: Row A (`GPS_RAW_INT`, `time_usec=2_481_200_000`, `time_usec_domain="boot_us"`) vs Row B (`GPS_RAW_INT`, `time_usec=1_796_570_000_000_000`, `time_usec_domain="unix_epoch_us"`).
- **Why invalid**: Row A uses autopilot boot microseconds (~41 min uptime) while Row B uses UNIX epoch microseconds (year 2026). Comparing them directly creates a bogus `~1.79e15` µs jump.

### Example 4 — INVALID: Subtracting onboard `time_usec` from host `received_mono_ns`
- **Comparison**: `received_mono_ns - (time_usec * 1000)` (e.g., `30_726_487_046_440 - 17_900_180_000_000`).
- **Why invalid**: `received_mono_ns` originates from the Linux host's `CLOCK_MONOTONIC` (~30,726 s host uptime), whereas `HIGHRES_IMU.time_usec` originates from PX4's `hrt_abstime` (~17,900 s autopilot uptime). Their zero points and clock oscillators differ with no `TIMESYNC` offset calibration.

### Example 5 — VALID: Intra-stream delta on `HIGHRES_IMU.time_usec` within `(sys=1, comp=1, "HIGHRES_IMU", "boot_us")`
- **Comparison**: Two consecutive `HIGHRES_IMU` rows in `data/telemetry_v2.csv` (`time_usec=17_900_180_000` and `17_900_200_000`, both `time_usec_domain="boot_us"`, `src_system=1, src_component=1`).
- **Delta**: `20_000` µs (`20.0 ms`, matching PX4's 50 Hz `HIGHRES_IMU` stream rate).
- **Why valid**: Same source `(1, 1)`, same `message_type`, same `"boot_us"` domain, continuous boot session.

### Example 6 — INVALID: Treating `legacy_v1` `time_usec` values as known boot time without qualification
- **Comparison**: `data/telemetry.csv` `GPS_RAW_INT.time_usec` (`2_481_200_000`) compared against an external UNIX-epoch log or merged with another capture.
- **Why invalid**: `legacy_v1` has no `time_usec_domain`, `src_system`, or `src_component`. While `2.48e9` happens to be small enough to look like boot time (~2481 s), the schema itself does not tag the clock domain or guarantee single-source origin.

### Example 7 — VALID: State attachment of `HEARTBEAT` to `GLOBAL_POSITION_INT` via `received_mono_ns`
- **Comparison**: `HEARTBEAT` (`received_mono_ns=30_727_486_362_841`, `hb_px4_main_mode=4`, no onboard timestamp) attached backward onto a subsequent `GLOBAL_POSITION_INT` (`received_mono_ns=30_727_506_000_000`) within `state_context_tolerance_ns=2_000_000_000` (`2.0 s`).
- **Why valid**: Both share the host `received_mono_ns` timeline and `(src_system=1, src_component=1)`, the gap (`~19.6 ms`) is well within the `2.0 s` tolerance, and backward step-function lookup avoids interpolating discrete mode enums.

### Example 8 — INVALID: Comparing `time_boot_ms` across two different vehicles (`src_system=1` vs `src_system=2`)
- **Comparison**: Vehicle 1 `ATTITUDE` (`src_system=1, time_boot_ms=5000`) followed by Vehicle 2 `ATTITUDE` (`src_system=2, time_boot_ms=100`).
- **Why invalid**: Each autopilot has an independent boot clock; `5000 -> 100` is not an out-of-order reset, and their `time_boot_ms` values cannot be aligned without grouping by `(src_system, src_component)` and aligning on host `received_mono_ns`.
