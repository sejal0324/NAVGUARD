# NAVGUARD 🚁

### Intelligent Navigation Integrity & Resilience System for Autonomous Drones

NAVGUARD is a drone navigation monitoring system designed to identify
GPS anomalies, signal degradation and inconsistencies between navigation
measurements and estimated vehicle states.

## 🎯 Problem Statement

Autonomous drones depend on reliable navigation data. GPS errors,
signal loss and sensor inconsistencies can affect navigation accuracy
and flight safety.

NAVGUARD aims to monitor navigation integrity and detect suspicious
or degraded navigation conditions.

## 🏗️ System Architecture

PX4 SITL + Gazebo
        |
        v
    MAVLink
        |
        v
 Python Telemetry Collector
        |
        v
 Feature Extraction
        |
        v
 Rule-Based Detection + ML
        |
        v
    FastAPI Backend
        |
        v
 React Dashboard

## 🛠️ Technology Stack

- PX4 Autopilot
- Gazebo Harmonic
- Python
- MAVLink / pymavlink
- NumPy and Pandas
- Scikit-learn
- FastAPI
- React

## ✅ Development Progress

### Milestone 1: Simulation & Telemetry Integration

- Successfully launched PX4 SITL with Gazebo Harmonic.
- Established MAVLink communication using pymavlink.
- Verified PX4 heartbeat reception.
- Received raw GPS telemetry (`GPS_RAW_INT`).
- Received estimated position (`GLOBAL_POSITION_INT`).
- Received attitude data (`ATTITUDE`).
- Received local position and velocity (`LOCAL_POSITION_NED`).
- Received IMU data (`HIGHRES_IMU`).

### Upcoming Milestones

- [ ] Continuous telemetry collection and CSV logging
- [ ] GPS anomaly and signal-loss simulation
- [ ] Navigation consistency monitoring
- [ ] Machine learning anomaly detection
- [ ] FastAPI backend
- [ ] React monitoring dashboard
- [ ] Performance evaluation

## ⚠️ Project Scope

GPS anomaly scenarios will initially be simulated through software
fault injection. This project does not claim to perform real-world
RF-level GPS spoofing detection.

## 👩‍💻 Author

Sejal

Electronics and Telecommunication Engineering
