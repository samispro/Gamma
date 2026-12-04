# GridGuard Opaque-Box E2E Test Suite

This package contains the contract-locked, opaque-box end-to-end (E2E) test harness and multi-tier test suite for GridGuard (`PROJECT.md` §§1–3).

## Design Principles

- **Opaque-box isolation**: Tests interact exclusively through HTTP REST, WebSocket (`/ws/stream`), SSE (`/api/stream`), MQTT (`gridguard/<site>/<node>/{telemetry,status,cmd,ack}`), CLI subprocesses, and workspace build artifacts. Zero imports from `app.*`, `simulator.*`, or `eval.*` are permitted.
- **Zero third-party import baseline**: The backend `.venv` is managed via `uv` (`Python 3.11.16` + `pytest >= 8.3.0, < 10.0.0`, verified on `pytest 8.4.2`; `pip` is not installed inside `.venv`). All modules under `tests/e2e/` import only Python 3.11 stdlib + `pytest` at module load time; optional clients (`paho.mqtt.client`, `websockets`) are loaded lazily with stdlib/CLI fallbacks.
- **Dual-mode execution**:
  - **Standalone contract mode (default)**: Runs contract smoke checks, strict schema validators, risk-matrix oracle assertions, and ready workspace checks (`hardware-integration`). Tests requiring unstarted services or pending branch files skip cleanly with `Waiting for live service/module contract: ...`.
  - **Live integration mode (`GRIDGUARD_E2E_LIVE=1` or `--gridguard-live`)**: Fails immediately (`pytest.fail`) if any required live backend, Mosquitto broker, or branch workspace is unavailable.

## Running Tests

From `f:\HomingoHackdays\.wt\backend`:

```powershell
# Verify strict marker collection
.\.venv\Scripts\pytest.exe tests/e2e --collect-only --strict-markers

# Run standalone contract smoke suite
.\.venv\Scripts\pytest.exe tests/e2e/test_contract_smoke.py -v --strict-markers

# Run full E2E suite in standalone mode (unready services skip cleanly)
.\.venv\Scripts\pytest.exe tests/e2e -v --strict-markers

# Run full E2E suite in live integration mode
$env:GRIDGUARD_E2E_LIVE = "1"
.\.venv\Scripts\pytest.exe tests/e2e -v --strict-markers --gridguard-live
```

## CLI Options & Environment Variables

| CLI Flag | Environment Variable | Default |
|---|---|---|
| `--gridguard-live` | `GRIDGUARD_E2E_LIVE=1` | `False` |
| `--gridguard-base-url` | `GRIDGUARD_BASE_URL` | `http://127.0.0.1:8000` |
| `--gridguard-mqtt-host` | `GRIDGUARD_MQTT_HOST` | `127.0.0.1` |
| `--gridguard-mqtt-port` | `GRIDGUARD_MQTT_PORT` | `1883` |
| `--gridguard-site` | `GRIDGUARD_SITE` | `lab1` |
| `--gridguard-backend-dir` | `GRIDGUARD_BACKEND_DIR` | `.wt/backend` |
| `--gridguard-frontend-dir` | `GRIDGUARD_FRONTEND_DIR` | `.wt/front-end` |
| `--gridguard-firmware-dir` | `GRIDGUARD_FIRMWARE_DIR` | `.wt/hardware-integration` |

## Adding Packages to `.venv` (via `uv`)

Because `.venv` was bootstrapped without `pip`, install any future backend dependencies using `uv`:

```powershell
uv pip install --python .\.venv\Scripts\python.exe <package>
```
