# NAVGUARD 🚁

### Explainable Multi-Sensor Navigation Integrity and Flight Diagnostics Platform for UAVs

NAVGUARD is a Python-based UAV telemetry analysis platform that monitors navigation integrity using multi-sensor consistency analysis and explainable anomaly detection.

Built around PX4 SITL, Gazebo and MAVLink telemetry, it analyzes GPS, IMU, magnetometer, barometer and estimator data to identify potentially degraded or inconsistent navigation behavior.

The goal is not just to detect anomalies, but to explain **what happened, which sensor evidence supports the diagnosis, and what the system cannot confidently conclude.**

---

## 🔍 Research Question

Can explainable multi-sensor consistency analysis identify navigation anomalies that are not apparent from GPS-versus-fused-position comparison alone?

## 🏗️ System Architecture

```text
             PX4 SITL + Gazebo
                     |
                     v
               MAVLink
                     |
                     v
          Python Telemetry Collector
                     |
                     v
           Dataset Loader & Validation
                     |
                     v
          Time Alignment & Segmentation
                     |
                     v
             Feature Extraction
                     |
          +----------+-----------+
          |                      |
          v                      v
   GPS Consistency          Multi-Sensor
      Features               Features
          |                      |
          +----------+-----------+
                     |
                     v
         Explainable Anomaly Detection
                     |
                     v
          Event Correlation & Diagnosis
                     |
                     v
          Evaluation & Diagnostic Reports
```

## ⚙️ Core Capabilities

- **MAVLink telemetry collection:** Continuous collection of navigation, attitude, IMU, GPS, estimator and system-status telemetry.
- **Data integrity validation:** Schema validation, timestamp checks, sensor applicability, invalid-value handling and data-quality analysis.
- **Time alignment:** Host-monotonic clock alignment, session segmentation, bounded backward matching and stale-data detection.
- **Navigation consistency:** GPS-versus-fused-position residuals, GPS quality checks and navigation kinematics.
- **Multi-sensor analysis:** Accelerometer, gyroscope, magnetometer, barometer, GPS and EKF2 estimator diagnostics.
- **Explainable detection:** Evidence-based anomaly events with severity, evidence strength, alternative explanations and limitations.
- **Fault injection:** Controlled offline telemetry fault injection for repeatable experiments.
- **Evaluation:** Event-level detection metrics, latency analysis, robustness testing and independent held-out evaluation.

## 🧠 Multi-Sensor Anomaly Detection

NAVGUARD uses two detection approaches:

| Detector | Purpose |
|---|---|
| M3.4.1 | Rule-based GPS and navigation anomaly detection |
| M3.8 | Unified explainable multi-sensor anomaly detection |

The unified detector analyzes six evidence groups:

1. GPS and navigation kinematics
2. Accelerometer behavior
3. Gyroscope behavior
4. Magnetometer behavior
5. Barometer behavior
6. EKF2 estimator state and telemetry quality

Events are correlated using source and session information with bounded temporal windows.

Severity levels range from INFO to CRITICAL. Critical severity requires corroboration from at least two independent physical sensor groups; estimator outputs are not treated as independent physical sensors.

## 🧪 Experimental Validation

NAVGUARD has been evaluated using PX4 SITL flight telemetry and controlled software-injected faults.

### M3.9.2 — Independent Held-Out Fault Validation

Fourteen fault experiments were generated from two independently collected normal-flight datasets:

- **Group A:** Six experiments involving previously unseen fault types, including barometer and magnetometer disturbances and combined faults.
- **Group B:** Eight independent-source replications of previously evaluated GPS and IMU fault types.

### Frozen detector results

| Evaluation category | M3.8 F1 | M3.4.1 F1 |
|---|---:|---:|
| Development fault benchmark (12 scenarios) | 1.0000 | 0.7368 |
| Held-out unseen fault types (6 scenarios) | 1.0000 | 0.5000 |
| Held-out known-fault replications (8 scenarios) | 1.0000 | 0.7692 |

### Held-out normal-flight evaluation

- Two independent normal flights evaluated.
- Total duration: approximately 0.1986 hours.
- Zero false-positive events observed for both detectors.

**Important:** These are controlled offline fault-injection results, not real-world spoofing detection accuracy. The held-out fault experiments modify recorded telemetry and do not reproduce the complete closed-loop response of an armed PX4 vehicle.

### Engineering verification

- 229 automated tests passed in the recorded full-suite run.
- 14 M3.9.2 experiment artifacts verified against their manifests.
- 16 protected original datasets verified unchanged.
- Evaluation includes robustness checks for missing streams, stale telemetry, invalid coordinates, altered message rates, session boundaries and degraded timestamp ordering.

## 🛠️ Technology Stack

| Area | Technologies |
|---|---|
| Autopilot | PX4 SITL |
| Simulation | Gazebo Sim 8 |
| Communication | MAVLink, pymavlink |
| Programming | Python 3.12 |
| Data analysis | Pandas, NumPy |
| Backend | FastAPI, WebSockets |
| Frontend | React, TypeScript, Three.js, Recharts |
| Testing | pytest, Vitest |
| Data storage | CSV, JSON |
| Development environment | Ubuntu 24.04 |

## 📁 Repository Structure

```text
NAVGUARD/
├── telemetry_analysis/
│   ├── alignment.py
│   ├── anomaly_detector.py
│   ├── applicability.py
│   ├── baseline_analyzer.py
│   ├── evaluation.py
│   ├── fault_injection.py
│   ├── loader.py
│   ├── multisensor_detector.py
│   ├── multisensor_features.py
│   ├── navigation_features.py
│   ├── quality_analyzer.py
│   ├── schema.py
│   └── sitl_fault_experiments.py
├── backend/            FastAPI service: datasets, analysis jobs, live telemetry
├── frontend/           React and TypeScript app: replay, live view, diagnostics
├── tests/
├── docs/
│   ├── experiments/
│   └── milestone documentation
├── data/               Flight recordings (local only, not in Git)
├── mission_runner.py
├── telemetry_collector.py
└── README.md
```

## 🚀 Getting Started

### 1. Clone the repository

```bash
git clone https://github.com/sejal0324/NAVGUARD.git
cd NAVGUARD
```

### 2. Create a virtual environment

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt -r requirements-backend.txt -r requirements-dev.txt
```

### 4. Run the test suite

```bash
python -m pytest -q
```

The recorded flights are not stored in Git. Tests that need them are skipped in a fresh clone; all other tests use synthetic data.

### 5. Run the web app

Start the API from the project root:

```bash
uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Then start the frontend in a second terminal:

```bash
cd frontend
npm ci
npm run dev
```

Open http://127.0.0.1:5173.

### 6. Run the PX4 SITL simulation

After installing and configuring PX4 and Gazebo:

```bash
cd ~/PX4-Autopilot
make px4_sitl gz_x500
```

The telemetry collector and analysis modules can then be used with compatible MAVLink telemetry datasets.

## ⚠️ Scope and Limitations

NAVGUARD is an experimental navigation-integrity and diagnostic platform.

- It does not perform RF-level GPS spoofing detection or process raw RF/IQ signals.
- It does not prevent spoofing or control the aircraft.
- GPS-versus-fused-position divergence is not sufficient proof of spoofing.
- Offline fault injection is not equivalent to physical sensor faults or closed-loop flight experiments.
- Detection thresholds and reported performance require further validation across additional flights and conditions.
- Closed-loop armed SITL fault-flight validation remains outstanding.

The current offline held-out validation milestone is complete, but full validation remains pending.

## 🔭 Future Work

- Closed-loop armed PX4 SITL fault experiments.
- Additional independent flight datasets.
- Further validation under different flight conditions.

## 👩‍💻 Author

**Sejal**  
Electronics and Telecommunication Engineering

Interested in UAV systems, embedded engineering, autonomous navigation and multi-sensor diagnostics.
