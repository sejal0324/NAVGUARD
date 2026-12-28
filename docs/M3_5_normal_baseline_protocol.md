# NAVGUARD M3.5 — Normal-Flight Baseline Experiment Protocol (PX4 SITL Gazebo Harmonic X500)

- **Milestone:** M3.5 — Experiment Design and Normal Baseline
- **Scope:** Reproducible collection, validation, and statistical characterization of **three independent normal-flight telemetry runs** in PX4 SITL (Gazebo Harmonic X500). Fault injection (e.g., GPS spoofing/jamming scenarios) is intentionally deferred to later milestones.
- **Prerequisites & Related Documents:**
  - Diagnostic baseline characterization: [M3_5_diagnostic_quality_and_sensor_report.md](file:///home/sejal/NAVGUARD/docs/M3_5_diagnostic_quality_and_sensor_report.md)
  - Clock-domain design rules: [M3_3_1_clock_domain_design.md](file:///home/sejal/NAVGUARD/docs/M3_3_1_clock_domain_design.md)
  - Collector implementation: [telemetry_collector.py](file:///home/sejal/NAVGUARD/telemetry_collector.py)
  - Baseline validation & statistics module: [baseline_analyzer.py](file:///home/sejal/NAVGUARD/telemetry_analysis/baseline_analyzer.py)

---

## 1. Protected Existing Files (Do Not Overwrite or Append)

[`telemetry_collector.py`](file:///home/sejal/NAVGUARD/telemetry_collector.py) opens `--output` in append mode (`"a"`) and defaults to `data/telemetry_v2.csv`. Never reuse an existing CSV path when recording a baseline flight, and never overwrite or append to:

- `data/telemetry.csv` (`legacy_v1`, 38 columns — protected inside `telemetry_collector.py`)
- `data/telemetry_v2.csv` (`integrity_v2`, 85 columns — archival reference)
- `data/telemetry_m2_1.csv` (`integrity_v2.1`, 86 columns — M3.5 static diagnostic reference)

---

## 2. File Naming & Run Metadata Convention

Each flight must be started in a **fresh PX4 SITL + Gazebo Harmonic X500 instance** (or clean rebooted vehicle session with zero residual collector file handle) and stored as an immutable per-run CSV plus an optional JSON provenance sidecar:

- Telemetry CSV: `data/baseline_normal_run0{1,2,3}_YYYYMMDD.csv`
  - Example: `data/baseline_normal_run01_20261207.csv`, `data/baseline_normal_run02_20261207.csv`, `data/baseline_normal_run03_20261207.csv`
- Sidecar provenance JSON: `data/baseline_normal_run0{1,2,3}_YYYYMMDD.meta.json`

Recommended metadata fields per run:

```json
{
  "run_id": "baseline_normal_run01_20261207",
  "condition": "normal_nominal",
  "simulator": "PX4 SITL + Gazebo Harmonic",
  "airframe": "gz_x500",
  "schema_version": "integrity_v2.1",
  "collector_command": ".venv/bin/python telemetry_collector.py --connection udpin:0.0.0.0:14540 --output data/baseline_normal_run01_20261207.csv",
  "planned_profile": "takeoff_15m_square_25m_land",
  "notes": "No fault injection; clean EKF2 convergence prior to arming"
}
```

---

## 3. Pre-Flight Starting Conditions (Identical Across All 3 Runs)

1. **Clean Simulator Launch:** Start PX4 SITL with Gazebo Harmonic X500 (`make px4_sitl gz_x500`) in default calm simulation conditions (no injected wind gusts, no synthetic GNSS faults, default sensor noise).
2. **EKF2 & GNSS Readiness:** Wait before arming until:
   - QGroundControl / PX4 console reports Ready to Fly / home position set (`ESTIMATOR_STATUS` converged, `gps_fix_type >= 3`, `satellites_visible >= 8`, typically `10` in X500 SITL).
   - No active preflight arm-check errors.
3. **Host Collector Readiness:** Ensure host NTP/system clock is undisturbed and [`telemetry_collector.py`](file:///home/sejal/NAVGUARD/telemetry_collector.py) is launched inside `.venv` on `udpin:0.0.0.0:14540` targeting a non-existent `data/baseline_normal_run0X_YYYYMMDD.csv` path:

```bash
.venv/bin/python telemetry_collector.py \
  --connection udpin:0.0.0.0:14540 \
  --output data/baseline_normal_run01_YYYYMMDD.csv
```

Verify the startup banner reports:
- `System ID: 1`
- `MAVLink wire protocol: 2.0`
- First flush completes (`Collected 50 messages | ...`) before arming.

---

## 4. Repeatable Normal Flight Profile (~180–240 s Total Capture)

To avoid conflating stationary ground captures with flight telemetry while keeping variance controlled across the three normal runs, execute the following mission / offboard / QGC waypoint sequence on every run:

| Phase | Target Duration | Vehicle Action & Targets | Purpose |
|---|---:|---|---|
| **0. Pre-arm ground settle** | `15 s` | Remain disarmed & stationary on pad while collector logs initial stream | Captures clean pre-flight EKF/sensor steady state |
| **1. Arm & takeoff climb** | `20 s` | Arm, takeoff to `15.0 m` AGL (`position_z_m ~ -15 m`), stabilize in hover `~10 s` | Exercises vertical thrust, baro/GNSS vertical channel, and hover stabilization |
| **2. Nominal horizontal box** | `100–120 s` | Fly a `30 m x 30 m` (or `25 m x 25 m`) square mission / waypoint loop at constant altitude `15.0 m` AGL and moderate cruise speed `~3.0–5.0 m/s` (`North -> East -> South -> West`), holding heading or gentle corners | Exercises horizontal GNSS/IMU/EKF coupling, velocity dynamics, attitude pitch/roll excursions, and turning rates without extreme aggressive maneuvers |
| **3. Return hover** | `20 s` | Return to home `(0, 0)` at `15.0 m` AGL and stabilize hover | Captures post-maneuver steady hover residuals |
| **4. Descent & disarm** | `25–35 s` | Descend smoothly at nominal rate to touchdown, wait for auto-disarm + `10 s` post-landing settle | Captures complete ground-flight-ground mission envelope cleanly |

- **Total planned capture window:** `>= 180 s` (minimum programmatic threshold `120.0 s` airborne+mission capture) yielding `~45,000–65,000` MAVLink records at ~267 Hz (`~5,400+` `GPS_RAW_INT` rows at 30 Hz).
- Stop [`telemetry_collector.py`](file:///home/sejal/NAVGUARD/telemetry_collector.py) cleanly with `Ctrl+C` (`SIGINT`) after disarm settle so `file.flush()` completes cleanly before exit.

---

## 5. Required MAVLink Messages & Telemetry Coverage

Every baseline run must collect all **8 MAVLink message types** required by the `integrity_v2.1` schema (`86` columns):

| Required Message Type | Expected SITL Rate | Purpose in Baseline & Future Detection |
|---|---|---|
| `HEARTBEAT` | `~1 Hz` | Mode/arm/autopilot state provenance |
| `SYS_STATUS` | `~5 Hz` | Sensor present/enabled/health bitmasks, CPU load, battery, comm drops |
| `GPS_RAW_INT` | `~30 Hz` | Raw GNSS coordinates, fix validity (`gps_position_valid`), satellites, HDOP/VDOP, accuracies, velocity |
| `GLOBAL_POSITION_INT` | `~50 Hz` | Fused global lat/lon/alt/rel_alt/velocity/heading (comparison target for M3.3.3/M3.4.1) |
| `LOCAL_POSITION_NED` | `~30 Hz` | Local NED displacement and velocity kinematics |
| `ATTITUDE` | `~100 Hz` | Euler roll/pitch/yaw and body rates |
| `HIGHRES_IMU` | `~50 Hz` | Accelerometers, gyros, magnetometers, barometric pressure, `imu_fields_updated` |
| `ESTIMATOR_STATUS` | `~1 Hz` | EKF2 innovation test ratios (`vel`, `pos_horiz`, `pos_vert`, `mag`), accuracy estimates, `est_flags` |

Note on expected `0%` optional fields in nominal X500 SITL:
- `gps_yaw_deg`, `sys_battery_current_a`, `est_hagl_ratio`, and `est_tas_ratio` are expected unpopulated (`0%` availability) in default single-GPS X500 multicopter SITL without airspeed/rangefinder/dual-GPS-yaw hardware. `evaluate_baseline_run()` marks them `available=False` without failing run acceptance.

---

## 6. Quantitative Acceptance & Rejection Criteria

Enforced programmatically via `BaselineAcceptanceCriteria` in [baseline_analyzer.py](file:///home/sejal/NAVGUARD/telemetry_analysis/baseline_analyzer.py):

### A. Mandatory Acceptance Checks (Must ALL Pass)

1. **Schema & Structural Validity:**
   - `schema_version == "integrity_v2.1"` (`column_validation_status == "VALID"`)
   - `unknown_record_count == 0`
   - `invalid_numeric_count == 0` and `invalid_boolean_count == 0`
2. **Stream Presence & Completeness:**
   - All 8 required MAVLink message types present in dataset
   - `overall_completeness_pct == 100.0%` across all applicable expected fields
   - `GPS_RAW_INT` row count `>= 300` (expected `>= 5,000` for full 180 s flight)
3. **Session & Clock Integrity:**
   - Single continuous `(src_system, src_component)` and single unbroken host capture session (no unexplained monotonic clock jump > session gap threshold)
   - `received_mono_ns` missing count `== 0` and out-of-order count `== 0`
   - Capture duration `>= 120.0 s` (`>= 180.0 s` recommended)
4. **GNSS & Alignment Quality:**
   - Valid GPS fix rate (`gps_position_valid == True`) `>= 99.0%` (`100.0%` target)
   - `excluded_invalid_gps_rows_by_alignment == 0`
   - `unmatched_gpos_rows == 0`
5. **Navigation Consistency (M3.4.1):**
   - `navigation_consistency_event_count == 0` (zero single-sample, transient, or sustained divergence or residual-rate anomalies)
6. **Airborne Flight Motion Verification:**
   - `altitude_excursion_m >= 3.0 m` (observed via `gpos_relative_altitude_m` or `-position_z_m` range)
   - `horizontal_path_span_m >= 5.0 m` (NED XY bounding span / displacement)
   - `peak_horizontal_speed_mps >= 1.0 m/s`

### B. Automatic Rejection Triggers

Any run violating any criterion above is marked **`REJECTED`** with explicit `rejection_reasons`, including:
- Wrong schema (`legacy_v1`, `integrity_v2`) or corrupted numeric/boolean rows
- Missing any required MAVLink message type or `< 100%` expected field completeness
- Any `navigation_consistency` anomaly event under M3.4.1
- Missing/invalid `received_mono_ns` ordering or multi-session discontinuity
- **Static / ground-only captures** (such as [`data/telemetry_m2_1.csv`](file:///home/sejal/NAVGUARD/data/telemetry_m2_1.csv), which fails all three airborne kinematic gates and is automatically rejected as a flight baseline)

---

## 7. Running Baseline Validation & Multi-Run Aggregation

Once `baseline_normal_run01..03_YYYYMMDD.csv` are recorded, run offline evaluation & 3-run baseline aggregation:

```python
from telemetry_analysis.baseline_analyzer import (
    aggregate_baseline_runs,
    evaluate_baseline_run,
)

runs = [
    evaluate_baseline_run("data/baseline_normal_run01_flight_20261207.csv", run_id="run01"),
    evaluate_baseline_run("data/baseline_normal_run02_YYYYMMDD.csv", run_id="run02"),
    evaluate_baseline_run("data/baseline_normal_run03_YYYYMMDD.csv", run_id="run03"),
]
aggregate = aggregate_baseline_runs(runs, expected_run_count=3)
print(aggregate.to_json())
```

---

## 8. M3.5 Baseline Collection Status (`N = 3` Target)

| Run | Status | Dataset / Artifact | Notes |
|---|---|---|---|
| **Run01** | **ACCEPTED** | [`baseline_normal_run01_flight_20261207.csv`](file:///home/sejal/NAVGUARD/data/baseline_normal_run01_flight_20261207.csv) / [`.meta.json`](file:///home/sejal/NAVGUARD/data/baseline_normal_run01_flight_20261207.meta.json) | `20/20` checks passed (`124,576` records, `466.601403 s`, `15.101 m` climb, `42.7778 m` horizontal span, `5.224 m/s` peak speed, `0` anomalies, `COMPLETED_NOMINAL`). See [M3_5_Run01_normal_flight_report.md](file:///home/sejal/NAVGUARD/docs/experiments/M3_5_Run01_normal_flight_report.md). |
| **Run02** | **PENDING** | `data/baseline_normal_run02_flight_YYYYMMDD.csv` (TBD) | Collect using [`mission_runner.py`](file:///home/sejal/NAVGUARD/mission_runner.py) and unique non-existent CSV/metadata paths under the exact same Section 3–6 protocol. |
| **Run03** | **PENDING** | `data/baseline_normal_run03_flight_YYYYMMDD.csv` (TBD) | Collect using [`mission_runner.py`](file:///home/sejal/NAVGUARD/mission_runner.py) and unique non-existent CSV/metadata paths under the exact same Section 3–6 protocol. |

Excluded static ground diagnostic capture (never aggregate with flight baselines):
- `data/baseline_normal_run01_20261207.csv` / `.meta.json`: 44.25-min disarmed ground capture (`mode = "preflight-only"`, `REJECTED` by airborne criteria).

**Protocol & Aggregation Rules:**
- Preserve all existing Section 6 acceptance criteria and thresholds unchanged; **do not weaken thresholds** to make future runs pass.
- **Do not aggregate baseline runs** (`aggregate_baseline_runs()`) until Run01, Run02, and Run03 are all independently collected and `ACCEPTED`.
