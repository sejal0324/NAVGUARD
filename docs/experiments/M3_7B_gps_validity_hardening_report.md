# NAVGUARD M3.7 Stage B Follow-Up — GPS Validity Hardening Report

- **Target Issue:** Discrepancy discovered in Stage B `sitl_gps_wrong` (`fix_type = 2`) where PX4 EKF2 rejected GNSS fusion and `SYS_STATUS` marked GPS unhealthy while NAVGUARD previously classified all `541` fault samples as `consistent` with `0` anomaly events.
- **Primary Modules Updated:**
  - [`telemetry_collector.py`](file:///home/sejal/NAVGUARD/telemetry_collector.py)
  - [`telemetry_analysis/applicability.py`](file:///home/sejal/NAVGUARD/telemetry_analysis/applicability.py)
  - [`telemetry_analysis/quality_analyzer.py`](file:///home/sejal/NAVGUARD/telemetry_analysis/quality_analyzer.py)
  - [`telemetry_analysis/alignment.py`](file:///home/sejal/NAVGUARD/telemetry_analysis/alignment.py)
  - [`telemetry_analysis/navigation_features.py`](file:///home/sejal/NAVGUARD/telemetry_analysis/navigation_features.py)
  - [`telemetry_analysis/multisensor_features.py`](file:///home/sejal/NAVGUARD/telemetry_analysis/multisensor_features.py)
  - [`telemetry_analysis/anomaly_detector.py`](file:///home/sejal/NAVGUARD/telemetry_analysis/anomaly_detector.py)
- **Regression Suite Added:** [`tests/test_gps_validity_hardening.py`](file:///home/sejal/NAVGUARD/tests/test_gps_validity_hardening.py)
- **Protected Data Guarantee:** Zero datasets regenerated, rewritten, or altered; `integrity_v2.1` 86-column CSV schema preserved cleanly.

---

## 1. Root Cause

1. [`telemetry_collector.py`](file:///home/sejal/NAVGUARD/telemetry_collector.py#L149-L157) defines `is_gps_position_valid()` as `fix_type >= GPS_FIX_TYPE_2D_FIX (2)` to reflect MAVLink's minimal geometric fix presence.
2. Downstream [`navigation_features.py`](file:///home/sejal/NAVGUARD/telemetry_analysis/navigation_features.py) treated `fix_type >= 2` / `gps_position_valid == True` as sufficient for 3D navigation consistency and did **not** align or inspect `SYS_STATUS` (`sys_sensors_health`/`present`/`enabled`) or `ESTIMATOR_STATUS` (`est_flags`).
3. Consequently, during Stage B `sitl_gps_wrong` (PX4 `SYS_FAIL_GPS_WRG = 2`), PX4 downgraded `GPS_RAW_INT.gps_fix_type` from `3` to `2`, failed `lib/gnss/gnss_checks.cpp` (`CHECK_FIX: fix_type < 3`), dropped EKF2 GNSS fusion (`est_flags`: `959 -> 933 -> 165`), and marked `SYS_STATUS` GPS health bit `32` clear—yet M3.3.3 emitted `consistent: 1372` and M3.4.1 emitted `0` events.

---

## 2. Old vs. New GPS Validity Semantics

Instead of overloading one Boolean (`gps_position_valid`) to mean geometric presence, 3D navigation usability, hardware health, and EKF acceptance simultaneously, analysis now separates **four explicit orthogonal dimensions**:

| Concept | Field(s) in `navigation_features.py` | Old Behavior | Hardened Behavior |
|---|---|---|---|
| **1. Coordinate availability** | `gps_coordinates_available`, `gpos_coordinates_available`, `coordinates_valid` | Bundled into `gps_position_valid` + pair check | Independent check that `gps_latitude_deg` and `gps_longitude_deg` are finite and within `[-90, 90] × [-180, 180]` deg (`reject_zero_origin_coordinates` optional). |
| **2. Fix usability** | `gps_fix_usable` (and aligned alias `gps_fix_valid`) | Treated `fix_type >= 2` as valid | Enforces `gps_fix_type >= min_usable_gps_fix_type` (default `3 = 3D_FIX`, matching PX4 EKF2) and `gps_position_valid is True` when present. Preserves `fix_type=2` as `insufficient_gps_fix`. |
| **3. GPS health** | `gps_health_known`, `gps_health_status`, `gps_health_detail`, `sys_status_matched`, `sys_status_age_ms` | Not inspected | Causal host-aligned `SYS_STATUS` bit `32` (`MAV_SYS_STATUS_SENSOR_GPS`): `"healthy"`, `"unhealthy"` (`health_bit_clear` or `not_present_or_disabled`), `"stale"`, or `"unknown"` when absent (`legacy_v1` or missing stream—never assumed unhealthy). |
| **4. Estimator fusion** | `gps_fusion_known`, `gps_fusion_status`, `gps_fusion_detail`, `estimator_status_matched`, `estimator_status_age_ms` | Not inspected | Causal host-aligned `ESTIMATOR_STATUS.est_flags` (`vel_horiz=2`, `pos_horiz_abs=16`, `pred_pos_horiz_abs=512`, `gps_glitch=1024`): `"active"`, `"rejected_or_unavailable"`, `"stale"`, or `"unknown"` when absent. Marked as coupled EKF2 evidence, not spoofing proof. |

### Updated `consistency_indicator` & Anomaly Rules

- `consistency_indicator` now distinguishes: `consistent`, `divergent`, `insufficient_gps_fix`, `invalid_gps_fix`, `gps_health_degraded` / `divergent_gps_health_degraded`, `gnss_fusion_unavailable` / `divergent_gnss_fusion_unavailable`, `consistent_health_or_fusion_stale`, `consistent_health_unknown`, `consistent_low_gps_quality` / `divergent_low_gps_quality`, `consistent_unverified_accuracy` / `divergent_unverified_accuracy`, `consistent_unverified_quality` / `divergent_unverified_quality`, `invalid_coordinates`, and `unmatched_fused_position`.
- [`anomaly_detector.py`](file:///home/sejal/NAVGUARD/telemetry_analysis/anomaly_detector.py) adds distinct explainable events (zero spoofing labels, causal per-source/per-session boundaries, and sustained thresholds):
  - `NAV_GPS_INSUFFICIENT_FIX` (`warning`, `data_quality`)
  - `NAV_GPS_SENSOR_UNHEALTHY` (`warning` / `high` sustained, `data_quality`)
  - `NAV_GNSS_FUSION_UNAVAILABLE` (`warning` / `high` sustained, `navigation_consistency`)
  - `NAV_GPS_HEALTH_OR_FUSION_UNKNOWN` (`info`, `data_quality` — explicit non-fault note when telemetry is missing)
  - `NAV_GPS_HEALTH_OR_FUSION_STALE` (`info`, `data_quality`)

---

## 3. Schema Compatibility Decision

- **Preserved `integrity_v2.1` (86 columns) unchanged.** No new collector CSV schema version was needed because `integrity_v2.1` already logs raw `gps_fix_type`, `gps_position_valid`, `gps_latitude_deg`, `gps_longitude_deg`, `sys_sensors_*`, and `est_flags`. Keeping `integrity_v2.1` ensures full compatibility with `Run01`, M3.7 Stage A, M3.7 Stage B, and `integrity_v2` / `legacy_v1` datasets without touching any historical CSVs.
- Clarified docstrings in [`telemetry_collector.py`](file:///home/sejal/NAVGUARD/telemetry_collector.py#L149-L157) and [`applicability.py`](file:///home/sejal/NAVGUARD/telemetry_analysis/applicability.py#L252-L280) so `gps_position_valid` is explicitly documented as raw MAVLink `fix_type >= 2` field applicability rather than 3D navigation usability or EKF health.

---

## 4. Before / After Re-Evaluation Across Existing Experiments (Read-Only)

| Dataset | Before (`consistency` / `M3.4.1 events`) | After (`consistency` / `M3.4.1 events`) |
|---|---|---|
| **Run01 normal flight** (`13,997` GPS) | `{'consistent': 13997}` / `0` events | `{'consistent': 13997}` (`healthy: 13997`, `active: 13997`) / **`0` events** (not misclassified) |
| **Stage A GPS offset** (`m3_7_A`) | `{'consistent': 13372, 'divergent': 625}` / `3` events | `{'consistent': 13372, 'divergent': 625}` / `3` events (`NAV_POS_SUSTAINED_DIVERGENCE: 625` + 2 rate spikes) |
| **Stage A GPS drift** (`m3_7_B`) | `{'consistent': 13411, 'divergent': 586}` / `2` events | `{'consistent': 13411, 'divergent': 586}` / `2` events (`NAV_POS_SUSTAINED_DIVERGENCE: 586` + 1 rate spike) |
| **Stage A GPS freeze** (`m3_7_C`) | `{'consistent': 13480, 'divergent': 517}` / `43` events | `{'consistent': 13480, 'divergent': 517}` / `43` events (`1` sustained divergence + `42` rate events) |
| **Stage A GPS missing** (`m3_7_D`) | `{'consistent': 13682}` (`315` excluded) / `1` (`NAV_GPS_INVALID_FIX_EXCLUDED`) | `{'consistent': 13682}` (`315` excluded) / `1` (`NAV_GPS_INVALID_FIX_EXCLUDED: 315`) |
| **Stage A GPS invalid coords** (`m3_7_E`) | `{'consistent': 13837, 'invalid_coordinates': 160}` / `1` (`NAV_DATA_INVALID_COORDINATES`) | `{'consistent': 13837, 'invalid_coordinates': 160}` / `1` (`NAV_DATA_INVALID_COORDINATES: 160`) |
| **Stage B `sitl_gps_loss`** (`832` aligned, `17` excluded) | `{'consistent': 832}` / `1` (`NAV_GPS_INVALID_FIX_EXCLUDED: 17`) | `{'consistent': 794, 'gps_health_degraded': 26, 'gnss_fusion_unavailable': 12}` / **`3` events** (`NAV_GPS_INVALID_FIX_EXCLUDED: 17`, `NAV_GPS_SENSOR_UNHEALTHY: 26`, `NAV_GNSS_FUSION_UNAVAILABLE: 38` capturing post-clear recovery transient) |
| **Stage B `sitl_gps_wrong`** (`1,372` aligned) | `{'consistent': 1372}` / **`0` events** | `{'consistent': 763, 'insufficient_gps_fix': 541, 'gps_health_degraded': 68}` / **`3` events** (`NAV_GPS_INSUFFICIENT_FIX: 541`, `NAV_GPS_SENSOR_UNHEALTHY: 606`, `NAV_GNSS_FUSION_UNAVAILABLE: 420`) |

Additionally checked `data/telemetry.csv` (`legacy_v1`): reports `gps_health_status = "unknown"`, `gps_fusion_status = "unknown"`, `consistency_indicator = "consistent_health_unknown"`, and emits `"info"` `NAV_GPS_HEALTH_OR_FUSION_UNKNOWN` alongside `NAV_LEGACY_UTC_CLOCK_DEGRADED` without false unhealthy faults.

---

## 5. Regression Test Coverage & Verification

- [`tests/test_gps_validity_hardening.py`](file:///home/sejal/NAVGUARD/tests/test_gps_validity_hardening.py): covers all 14 required test cases (`fix_type` `3/2/1/0`, invalid coordinates, healthy/unhealthy `SYS_STATUS`, missing/stale `SYS_STATUS`, EKF2 rejection/`gps_glitch` vs missing `ESTIMATOR_STATUS`, `legacy_v1`, mixed `30 Hz / 5 Hz / 1 Hz` rates, causal zero-future-leakage, exact `sitl_gps_wrong` synthetic transition + read-only verification on live `sitl_gps_wrong.csv`, and zero spoofing claims).
- Targeted GPS suites & full repository `pytest` suite passed cleanly after final edits (see latest command counts in milestone verification), alongside `git diff --check`, `git status --short`, and pre/post SHA-256 verification of all protected baseline and Stage A/B datasets.

---

## 6. Remaining Limitations

1. `gps_fusion_status` uses coupled EKF2 `ESTIMATOR_STATUS.est_flags`, not an independent sensor reference; rejection confirms PX4 dropped GNSS aiding, not real-world RF GPS spoofing.
2. `alignment.py` still retains raw `fix_type >= 2` (`gps_position_valid == True`) during upstream alignment filtering when `require_valid_gps_fix=True` so downstream M3.3.3/M3.4.1 can inspect `fix_type == 2` rows at full resolution (`NAV_GPS_INSUFFICIENT_FIX`), while `fix_type 0/1` continue triggering `NAV_GPS_INVALID_FIX_EXCLUDED`.
3. Sensor-level health bitmasks for non-GNSS channels (IMU/mag/baro health degradation) remain outside this GPS validity fix and belong to M3.8 multi-sensor detection design.
