# GridGuard

GridGuard combines ESP32 sensor firmware with a Python 3.11 backend, MQTT pipeline, safety policy engine, AI diagnostics, simulator, and evaluation suite. Sensor data can inform alerts, logs, and device-control actions, with deterministic policy checks and local firmware safety cutoffs.

## Backend Scope

- FastAPI service (`app/`) with REST and WebSocket/SSE live streams
- MQTT ingestion and command dispatch pipeline (`telemetry`, `ack`, `status`, `cmd`) with source switching between simulator and live ESP32 node
- SQLite persistence (upgradable to PostgreSQL via SQLModel/SQLAlchemy)
- Statistical rolling-baseline anomaly detector across multiple fault classes
- Deterministic YAML policy engine (`config/policy.yaml`) validating all proposed actions
- Free-provider OpenAI-compatible AI agent orchestrator (`groq`, `gemini`, `openrouter`, `ollama`, and `offline` deterministic/replay fallback) using `httpx` with structured JSON outputs, read-only tool calling, and `"uncertain, escalate"` guardrails
- Risk-classed action gate with approval queue, safe-default timeout, recovery verifier, incident reporter, and immutable audit log
- Multi-scenario sensor simulator (`simulator/`) and automated evaluation harness (`eval/results.md`)
- `pytest` unit, integration, and end-to-end test suite (`tests/`)

## Free-Provider AI Configuration

Configure via `.env` (see `.env.example`):

- `LLM_PROVIDER`: `groq` (default), `gemini`, `openrouter`, `ollama`, or `offline`
- `LLM_BASE_URL`: optional override (auto-resolved from provider preset when blank)
- `LLM_API_KEY`: provider API key (leave blank for automatic deterministic `offline_fallback`; not needed for `ollama` or `offline`)
- `LLM_MODEL`: optional model override (auto-resolved from provider preset when blank)
- `LLM_TIMEOUT_S`: HTTP request timeout in seconds (default `15.0`)

Default presets:

| Provider | Base URL | Default Model |
|---|---|---|
| `groq` | `https://api.groq.com/openai/v1` | `llama-3.3-70b-versatile` |
| `gemini` | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-2.5-flash` |
| `openrouter` | `https://openrouter.ai/api/v1` | `meta-llama/llama-3.3-70b-instruct:free` |
| `ollama` | `http://localhost:11434/v1` | `llama3.2` |
| `offline` | *(local deterministic fallback)* | `deterministic-offline-v1` |

## ESP32 Hardware and Firmware

PlatformIO firmware and bench hardware documentation for the autonomous electrical load governor and machine-health monitor.

### Capabilities

- **4-Channel 12 V DC Load Governance (`1 Hz`)**: Monitors voltage, current, and power across 4 INA219 sensors (`0x40, 0x41, 0x44, 0x45`) and controls 4 opto-isolated relays (`GPIO 25, 26, 27, 33`).
- **High-Rate Vibration & FFT (`800 Hz`)**: Captures 256-sample bursts from an MPU6050 (`0x68`) at `800 Hz`, computes 3-axis `rms_g` and `peak_g`, and runs `ArduinoFFT<double>` (`Hann` window + DC removal) on the dominant-variance signed axis to extract `dominant_freq_hz`.
- **Non-Blocking Temperature Sensing (`1 Hz`)**: Reads a DS18B20 probe (`GPIO 4`) using asynchronous `setWaitForConversion(false)` so 750 ms conversions never stall vibration bursts or safety checks.
- **Startup Calibration**: Forces all relays OFF, measures INA219 zero-current offsets and MPU6050 idle accelerometer bias using Welford `RunningStats`, and gracefully marks missing/faulty sensors without hanging boot.
- **Wi-Fi Failover & RAM Ring Buffering**: Non-blocking state machine fails over from primary Wi-Fi to hotspot fallback and offline backoff, buffering up to `150` telemetry snapshots in static RAM (`RingBuffer`) and flushing FIFO (`buffered: true`) on MQTT reconnect.
- **Expiring MQTT Commands & LWT**: Publishes `telemetry`, `ack`, and retained LWT `status`, validates incoming `cmd` timestamps (`int64_t` SNTP + fallback broker clock anchor), and enforces local safety overrides.
- **Autonomous Local Hard Safety Cutoffs** (independent of Wi-Fi, MQTT, and AI):
  - **Per-load Over-Current**: Trips and latches when `current_a > max_current_a * 1.15`.
  - **Total Bus Over-Current**: Sheds sheddable loads (`load_4 -> load_2`, and `load_1` if sheddables are already off) when total bus current `>= 10.0 A`.
  - **Over-Temperature**: Cuts **all 4 loads** at `temperature_c >= 75.0 °C` with `5.0 °C` hysteresis (`< 70.0 °C` to clear), safely ignoring `NaN` / disconnected (`-127 °C`) sensor faults.
  - **Communication-Loss Safe State**: After `> 30,000 ms` without broker contact, sheds `load_3` and `load_4`, keeps critical `load_1` ON (unless OC/OT/emergency-cutoff), and preserves `load_2` pre-existing state.

## Project Structure

```text
├── platformio.ini                # ESP32 Arduino PlatformIO config & pinned dependencies
├── include/
│   └── config.h                  # Wi-Fi, MQTT, GPIO pins, I2C addrs, safety thresholds
├── src/
│   ├── main.cpp                  # Setup/loop, Wi-Fi/MQTT state machine, 800 Hz FFT, telemetry
│   ├── safety.h / safety.cpp     # Pure C++17 SafetyEngine & CommandValidator
│   ├── ring_buffer.h             # Fixed-capacity static RAM RingBuffer<TelemetrySnapshot, 150>
│   └── calibration.h / .cpp      # RunningStats + non-hanging startup sensor calibration
├── test/
│   └── test_safety_and_buffer.cpp # Host C++17 unit tests for safety, expiry, buffer, stats
└── hardware/
    ├── pin_sheet.md              # GPIO, I2C map, strapping-pin safety, relay polarity
    ├── wiring_notes.md           # Dual-rail 12V/3.3V, JD-VCC isolation, 0.05Ω shunt sizing
    └── fault_rig_safety.md       # E-stop, fusing, shroud/thermal rules, test procedures
```

## Configuration

Edit credentials, broker host, and optional shunt scaling in `include/config.h` (or override via `-D` build flags in `platformio.ini`):

- `WIFI_PRIMARY_SSID` / `WIFI_PRIMARY_PASS`
- `WIFI_FALLBACK_SSID` / `WIFI_FALLBACK_PASS`
- `MQTT_BROKER_HOST` / `MQTT_BROKER_PORT` (`1883`)
- `GRIDGUARD_SITE` (`"lab1"`) / `GRIDGUARD_NODE` (`"esp32-01"`)
- `RELAY_ACTIVE_LOW` (`1` default)
- `INA219_SCALE_LOAD_1..4` (`1.0f` for `0.1 Ω` shunt, `2.0f` for `0.05 Ω` shunt)

## Build, Flash & Test

### Build Firmware (PlatformIO)

```powershell
pio run -e esp32dev
```

### Flash & Monitor Serial Console (`115200` baud)

```powershell
pio run -e esp32dev -t upload
pio device monitor -b 115200
```

Serial bench shortcuts:
- `s`: print safety trip state, ring buffer occupancy, Wi-Fi/MQTT status
- `c`: clear latched local safety faults after resolving the physical fault

### Run Host C++17 Unit Tests

```powershell
g++ -std=c++17 -Wall -Wextra -Werror -Iinclude -Isrc test/test_safety_and_buffer.cpp src/safety.cpp -o build_test.exe
.\build_test.exe
```

## MQTT Topics & Notes

- `gridguard/<site>/<node>/telemetry` — `1 Hz` JSON telemetry (`schema_version: "1.0"`, `source: "esp32"`, `buffered`, `loads`, `vibration`, `local_safety`). `PubSubClient` packet buffer is configured to `2048` bytes (`setBufferSize(2048)`). Note: `PubSubClient::publish()` transmits QoS 0 on wire while `subscribe()` and retained LWT `connect()` use QoS 1.
- `gridguard/<site>/<node>/status` — Retained LWT offline (`{"node":"esp32-01","status":"offline","ts":0}`) and online (`{"node":"esp32-01","status":"online","firmware_version":"1.0.0"}`).
- `gridguard/<site>/<node>/cmd` — Expiring commands (`shed_load`, `restore_load`, `emergency_cutoff`, `ping`).
- `gridguard/<site>/<node>/ack` — Command acknowledgments (`ok`, `rejected_expired`, `rejected_invalid`, `local_safety_override`, `error`).

## Hardware Documentation

Review all three guides in `hardware/` before energizing the `12 V DC` rig:
- [`hardware/pin_sheet.md`](hardware/pin_sheet.md)
- [`hardware/wiring_notes.md`](hardware/wiring_notes.md)
- [`hardware/fault_rig_safety.md`](hardware/fault_rig_safety.md)
