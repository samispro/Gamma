# GridGuard

Autonomous electrical load governor and machine-health engineer for small facilities.

ESP32 sensor nodes monitor per-load power, vibration, and temperature over MQTT. A deterministic policy engine enforces power caps, load priorities, quiet hours, and hard safety limits. An AI agent diagnoses faults from telemetry windows and past incidents, proposes risk-classed actions through an approval gate, verifies recovery, and records full incident reports and audit logs.

## Repository Layout

| Directory | Branch | Description |
|---|---|---|
| [`hardware-integration/`](hardware-integration/) | `hardware-integration` | PlatformIO/Arduino ESP32 firmware (800 Hz MPU6050 FFT, 4× INA219, DS18B20, Wi-Fi failover, RAM ring buffer, autonomous over-current/over-temp/comm-loss cutoffs) + pin sheet, wiring notes, and safety guide. |
| [`backend/`](backend/) | `backend` | FastAPI backend, Mosquitto MQTT pipeline, SQLModel/SQLite storage, rolling-baseline anomaly detector, deterministic YAML policy engine, AI agent orchestrator (with offline fallback), action gate & approval queue, multi-scenario simulator, and evaluation harness (`eval/results.md`). |
| [`frontend/`](frontend/) | `front-end` | Next.js 15 dashboard (Tailwind CSS, shadcn/ui, Recharts) with live power-vs-cap chart, load cards, machine-health trends, incident feed, approval queue with countdown, audit log, simulator-vs-ESP32 operator console, and read-only Judge Mode (`/judge`). |

## Quick Start

### Start Everything Together (Windows)
```powershell
.\start-gridguard.ps1
```
Or from Command Prompt:
```cmd
start-gridguard
```
This launches the MQTT broker (Mosquitto), FastAPI backend (`http://localhost:8000`), sensor simulator, and Next.js dashboard (`http://localhost:3000` & `http://localhost:3000/judge`) together and stops all services cleanly on `Ctrl+C`. Use `-NoSimulator` when running with live ESP32 hardware only, or `-Prod` to run the built Next.js server (`npm run start`).

### 1. Backend & MQTT Broker
```bash
cd backend
cp .env.example .env
docker compose up --build
```
Or locally with Python 3.11:
```bash
cd backend
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
python -m simulator.sensor_simulator
```

### 2. Web Dashboard
```bash
cd frontend
cp .env.example .env.local
npm install
npm run build
npm run start
```
- Operator console (with Simulator / Live ESP32 toggle): `http://localhost:3000/`
- Read-only Judge Mode (no control buttons): `http://localhost:3000/judge`

### 3. ESP32 Firmware 
```bash
cd hardware-integration
# Configure Wi-Fi, hotspot fallback, and MQTT broker in include/config.h
pio run
pio run -t upload
```

## Evaluation Summary (`backend/eval/results.md`)

| Metric | GridGuard | Threshold-Only Baseline |
|---|---|---|
| Fault Detection Rate | 100.0% | 83.33% |
| Diagnosis Accuracy | 100.0% | 71.43% |
| False Alarms (Normal) | 0 | 0 |
| Overload Peak Demand | 98.4 W | 108.0 W |
| Recovery Verification | 100.0% | 0.0% |
