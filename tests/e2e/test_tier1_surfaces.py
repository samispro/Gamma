"""Tier 1 isolated feature coverage tests for GridGuard surfaces (F09, F11-F13)."""

from __future__ import annotations

import ast
import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.harness import (
    HARD_SAFETY_LIMITS,
    REST_ENDPOINTS,
    SCENARIO_NAMES,
    SENSOR_SPECS,
    SSE_ENDPOINT,
    WS_ENDPOINT,
    E2EConfig,
    GridGuardHttpClient,
    WsProbeClient,
    build_telemetry_payload,
    optional_import,
    probe_tcp,
    require_backend_artifact,
    validate_incident_payload,
    validate_stream_event,
)


def _gate_fail_or_skip(e2e_config: E2EConfig, message: str) -> None:
    if e2e_config.live_mode:
        pytest.fail(message)
    pytest.skip(f"Waiting for live service/module contract: {message}")


def _unwrap_items(payload: Any) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("items", "data", "entries", "results", "incidents"):
            candidate = payload.get(key)
            if isinstance(candidate, list):
                return candidate
    raise AssertionError(f"Expected list or list-envelope payload, got {type(payload).__name__}")


# ---------------------------------------------------------------------------
# F09: Incident Reporter & Live Stream (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F09")
def test_f09_incident_and_stream_event_schema_contracts() -> None:
    """Verify incident payloads and WebSocket/SSE stream event envelopes pass contract validators."""
    telemetry = build_telemetry_payload()
    ts = telemetry["ts"]
    validate_incident_payload(
        {
            "id": 1,
            "diagnosis": "rotor_imbalance",
            "confidence": 0.92,
            "status": "open",
            "ts": ts,
            "report": "Vibration RMS spike detected on load_2 Primary Motor.",
        }
    )
    for ev_type in ("telemetry", "incident", "approval", "latency"):
        validate_stream_event({"event": ev_type, "data": {"ts": ts}, "ts": ts})
        validate_stream_event({"type": ev_type, "payload": {"ts": ts}, "ts": ts})


@pytest.mark.tier1
@pytest.mark.feature("F09")
def test_f09_incident_reporter_module_artifact_exists(e2e_config: E2EConfig) -> None:
    """Verify app/incident_reporter.py exists and parses cleanly without syntax errors."""
    reporter_path = require_backend_artifact(e2e_config, "app/incident_reporter.py")
    ast.parse(reporter_path.read_text(encoding="utf-8"), filename=str(reporter_path))


@pytest.mark.tier1
@pytest.mark.feature("F09")
@pytest.mark.live_backend
def test_f09_live_incidents_and_detail_endpoints(live_backend: GridGuardHttpClient) -> None:
    """Verify GET /api/incidents returns valid items and unknown incident detail returns 404."""
    status, body = live_backend.get_json(REST_ENDPOINTS["incidents"])
    assert status == 200, f"GET /api/incidents returned {status}: {body!r}"
    for item in _unwrap_items(body):
        validate_incident_payload(item)

    missing_status, _ = live_backend.get_json(
        REST_ENDPOINTS["incident_detail"].format(id="nonexistent-incident-999999")
    )
    assert missing_status in (404, 422)


@pytest.mark.tier1
@pytest.mark.feature("F09")
@pytest.mark.live_backend
def test_f09_live_ws_stream_connects_and_streams_valid_events(
    live_backend: GridGuardHttpClient,
    e2e_config: E2EConfig,
) -> None:
    """Verify WS /ws/stream completes RFC 6455 handshake and emits valid stream envelopes."""
    del live_backend  # gatekeeper ensures backend is reachable
    frames = WsProbeClient().connect_and_recv(
        e2e_config.base_url,
        WS_ENDPOINT,
        max_frames=2,
        timeout=3.0,
    )
    assert len(frames) >= 1, f"Expected >= 1 WebSocket frame from {WS_ENDPOINT}, got {frames!r}"
    for frame in frames:
        assert isinstance(frame, dict), (
            f"Expected JSON dict WebSocket frame from {WS_ENDPOINT}, got {type(frame).__name__}: {frame!r}"
        )
        validate_stream_event(frame)


@pytest.mark.tier1
@pytest.mark.feature("F09")
@pytest.mark.live_backend
def test_f09_live_sse_stream_connects_and_parses_events(live_backend: GridGuardHttpClient) -> None:
    """Verify GET /api/stream opens text/event-stream and yields valid JSON event payloads."""
    events = live_backend.read_sse_events(SSE_ENDPOINT, max_events=2, timeout=3.0)
    for ev in events:
        validate_stream_event(ev)


# ---------------------------------------------------------------------------
# F11: Simulator Scenarios & Baseline Eval (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F11")
def test_f11_canonical_seven_scenarios_contract() -> None:
    """Verify frozen 7 canonical simulator scenario names and endpoint contract."""
    assert SCENARIO_NAMES == (
        "normal",
        "overload",
        "rotor_imbalance",
        "overheating",
        "sensor_dropout",
        "network_loss",
        "ambiguous_escalation",
    )
    assert REST_ENDPOINTS["simulator_scenario"] == "/api/simulator/scenario"


@pytest.mark.tier1
@pytest.mark.feature("F11")
def test_f11_simulator_and_baseline_artifacts_exist(e2e_config: E2EConfig) -> None:
    """Verify simulator and evaluation scripts exist and parse cleanly as Python 3.11."""
    required = (
        "simulator/sensor_simulator.py",
        "simulator/scenarios.py",
        "eval/baseline.py",
        "eval/run_eval.py",
    )
    for rel_path in required:
        artifact = require_backend_artifact(e2e_config, rel_path)
        ast.parse(artifact.read_text(encoding="utf-8"), filename=str(artifact))


@pytest.mark.tier1
@pytest.mark.feature("F11")
def test_f11_eval_results_md_metrics_contract(e2e_config: E2EConfig) -> None:
    """Verify eval/results.md covers all 7 scenarios, baseline comparison, and required metrics."""
    results_path = require_backend_artifact(e2e_config, "eval/results.md")
    text = results_path.read_text(encoding="utf-8")
    lowered = text.lower()
    for scenario in SCENARIO_NAMES:
        assert scenario in lowered, f"eval/results.md missing scenario {scenario!r}"
    for metric_term in ("detection", "accuracy", "false", "peak", "verification", "baseline"):
        assert metric_term in lowered, f"eval/results.md missing metric keyword {metric_term!r}"


@pytest.mark.tier1
@pytest.mark.feature("F11")
def test_f11_docker_compose_defines_mosquitto_backend_simulator(e2e_config: E2EConfig) -> None:
    """Verify docker-compose.yml defines mosquitto, backend, and simulator services cleanly."""
    compose_path = require_backend_artifact(e2e_config, "docker-compose.yml")
    raw_text = compose_path.read_text(encoding="utf-8")
    yaml_mod = optional_import("yaml")
    if yaml_mod is not None:
        doc = yaml_mod.safe_load(raw_text)
        services = doc.get("services", {})
        assert {"mosquitto", "backend", "simulator"}.issubset(set(services.keys()))
        assert "simulator.sensor_simulator" in " ".join(services["simulator"].get("command", []))
    else:
        for token in ("mosquitto:", "backend:", "simulator:", "1883", "8000", "simulator.sensor_simulator"):
            assert token in raw_text


@pytest.mark.tier1
@pytest.mark.feature("F11")
@pytest.mark.live_backend
def test_f11_live_simulator_scenario_trigger_normal_and_overload(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify POST /api/simulator/scenario accepts canonical scenarios and restores normal."""
    try:
        status, body = live_backend.post_json(
            REST_ENDPOINTS["simulator_scenario"],
            {"scenario": "overload"},
        )
        assert status in (200, 201, 202), f"POST /api/simulator/scenario returned {status}: {body!r}"
    finally:
        live_backend.post_json(REST_ENDPOINTS["simulator_scenario"], {"scenario": "normal"})


# ---------------------------------------------------------------------------
# F12: Web Dashboard & Read-Only Judge Mode (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.frontend
def test_f12_frontend_workspace_and_dependencies_contract(frontend_workspace: Path) -> None:
    """Verify Next.js package.json declares Tailwind, Recharts, React/Next, and build/test scripts."""
    pkg = json.loads((frontend_workspace / "package.json").read_text(encoding="utf-8"))
    deps = pkg.get("dependencies", {})
    for required_dep in ("next", "react", "react-dom", "recharts", "lucide-react"):
        assert required_dep in deps, f"Missing frontend dependency {required_dep!r}"
    scripts = pkg.get("scripts", {})
    for script_name in ("build", "lint", "typecheck", "test"):
        assert script_name in scripts, f"Missing frontend npm script {script_name!r}"


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.frontend
def test_f12_frontend_dashboard_components_and_judge_route_exist(frontend_workspace: Path) -> None:
    """Verify all required dashboard components and dedicated /judge read-only route exist."""
    expected_files = (
        "src/app/page.tsx",
        "src/app/judge/page.tsx",
        "src/components/dashboard-shell.tsx",
        "src/components/power-cap-chart.tsx",
        "src/components/load-cards.tsx",
        "src/components/machine-health-charts.tsx",
        "src/components/incident-feed.tsx",
        "src/components/approval-queue.tsx",
        "src/components/audit-log.tsx",
        "src/components/policy-view.tsx",
        "src/components/operator-console.tsx",
    )
    for rel in expected_files:
        assert (frontend_workspace / rel).is_file(), f"Missing frontend artifact: {rel}"

    judge_page = (frontend_workspace / "src" / "app" / "judge" / "page.tsx").read_text(encoding="utf-8")
    assert "initialJudgeMode={true}" in judge_page
    assert "lockedJudgeRoute={true}" in judge_page


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.frontend
def test_f12_frontend_judge_mode_hides_operator_controls_in_components(
    frontend_workspace: Path,
) -> None:
    """Verify approval-queue and operator-console gate out control buttons when judgeMode is true."""
    approval_tsx = (frontend_workspace / "src" / "components" / "approval-queue.tsx").read_text(
        encoding="utf-8"
    )
    console_tsx = (frontend_workspace / "src" / "components" / "operator-console.tsx").read_text(
        encoding="utf-8"
    )
    shell_tsx = (frontend_workspace / "src" / "components" / "dashboard-shell.tsx").read_text(
        encoding="utf-8"
    )
    assert "!judgeMode" in approval_tsx
    assert "!judgeMode" in console_tsx
    assert "lockedJudgeRoute" in shell_tsx


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.frontend
def test_f12_frontend_api_client_covers_backend_contracts(frontend_workspace: Path) -> None:
    """Verify frontend api.ts and ws.ts target all canonical backend REST/WS/SSE routes."""
    api_ts = (frontend_workspace / "src" / "lib" / "api.ts").read_text(encoding="utf-8")
    ws_ts = (frontend_workspace / "src" / "lib" / "ws.ts").read_text(encoding="utf-8")
    for key, endpoint in REST_ENDPOINTS.items():
        if "{id}" in endpoint:
            prefix = endpoint.split("{id}", 1)[0]
            assert prefix in api_ts, f"api.ts missing {key} prefix {prefix!r}"
        else:
            assert endpoint in api_ts, f"api.ts missing {key} endpoint {endpoint!r}"
    assert WS_ENDPOINT in ws_ts
    assert SSE_ENDPOINT in ws_ts


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.frontend
def test_f12_live_frontend_serves_dashboard_and_judge_route(
    frontend_workspace: Path,
    e2e_config: E2EConfig,
) -> None:
    """Verify running Next.js server serves / and /judge routes cleanly with HTTP 200."""
    del frontend_workspace
    if not probe_tcp("127.0.0.1", 3000, timeout=1.0):
        _gate_fail_or_skip(e2e_config, "Next.js frontend server unreachable at 127.0.0.1:3000")

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for path in ("/", "/judge"):
        try:
            with opener.open(f"http://127.0.0.1:3000{path}", timeout=3.0) as resp:
                assert resp.status == 200
                html = resp.read().decode("utf-8", errors="replace")
                assert "GridGuard" in html
        except urllib.error.URLError as exc:
            pytest.fail(f"Failed fetching frontend route {path}: {exc}")


# ---------------------------------------------------------------------------
# F13: Firmware Build & Local Hard Safety (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.firmware
def test_f13_platformio_ini_and_libraries_contract(firmware_workspace: Path) -> None:
    """Verify platformio.ini targets esp32dev C++17 with required MQTT/JSON/FFT/sensor libraries."""
    ini_text = (firmware_workspace / "platformio.ini").read_text(encoding="utf-8")
    for required in (
        "esp32dev",
        "-std=gnu++17",
        "MQTT_MAX_PACKET_SIZE=2048",
        "PubSubClient",
        "ArduinoJson",
        "arduinoFFT",
        "Adafruit INA219",
        "Adafruit MPU6050",
        "OneWire",
        "DallasTemperature",
    ):
        assert required in ini_text, f"platformio.ini missing {required!r}"


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.firmware
def test_f13_config_h_wifi_fallback_pins_and_topics_contract(firmware_workspace: Path) -> None:
    """Verify include/config.h defines primary/fallback Wi-Fi, pins, I2C addresses, and MQTT topics."""
    cfg_text = (firmware_workspace / "include" / "config.h").read_text(encoding="utf-8")
    for token in (
        "WIFI_PRIMARY_SSID",
        "WIFI_FALLBACK_SSID",
        "{25U, 26U, 27U, 33U}",
        "{0x40U, 0x41U, 0x44U, 0x45U}",
        "kMpu6050Addr = 0x68U",
        "kI2cSdaPin = 21U",
        "kI2cSclPin = 22U",
        "kOneWirePin = 4U",
        f"kVibSampleRateHz = {SENSOR_SPECS['mpu6050']['sample_rate_hz']}U",
        f"kVibFftSamples = {SENSOR_SPECS['mpu6050']['fft_samples']}U",
        "/telemetry",
        "/ack",
        "/status",
        "/cmd",
    ):
        assert token in cfg_text, f"include/config.h missing canonical setting {token!r}"


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.firmware
def test_f13_local_hard_safety_thresholds_and_ring_buffer_contract(firmware_workspace: Path) -> None:
    """Verify firmware safety thresholds and ring buffer capacity match HARD_SAFETY_LIMITS."""
    cfg_text = (firmware_workspace / "include" / "config.h").read_text(encoding="utf-8")
    safety_h = (firmware_workspace / "src" / "safety.h").read_text(encoding="utf-8")
    safety_cpp = (firmware_workspace / "src" / "safety.cpp").read_text(encoding="utf-8")
    ring_h = (firmware_workspace / "src" / "ring_buffer.h").read_text(encoding="utf-8")

    assert f"kOverCurrentMultiplier = {HARD_SAFETY_LIMITS['overcurrent_multiplier']}f" in cfg_text
    assert f"kTotalOverCurrentA = {HARD_SAFETY_LIMITS['total_current_max_a']}f" in cfg_text
    assert f"kOverTempC = {HARD_SAFETY_LIMITS['overtemp_c']}f" in cfg_text
    assert f"kTempHysteresisC = {HARD_SAFETY_LIMITS['temp_hysteresis_c']}f" in cfg_text
    assert f"kCommLossTimeoutMs = {HARD_SAFETY_LIMITS['comm_loss_ms']}U" in cfg_text
    assert f"kRingBufferCapacity = {HARD_SAFETY_LIMITS['ring_buffer_capacity']}U" in cfg_text

    assert "TrippedOverCurrent" in safety_h and "TrippedOverTemp" in safety_h and "CommLossShed" in safety_h
    assert "local_safety_override" in safety_cpp or "LocalSafetyOverride" in safety_cpp
    assert "RingBuffer" in ring_h


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.firmware
def test_f13_hardware_docs_pin_sheet_wiring_and_fault_rig_safety(firmware_workspace: Path) -> None:
    """Verify hardware/ documentation covers pins, 3.3V/12V wiring, flyback diodes, and E-stop."""
    pin_sheet = (firmware_workspace / "hardware" / "pin_sheet.md").read_text(encoding="utf-8")
    wiring = (firmware_workspace / "hardware" / "wiring_notes.md").read_text(encoding="utf-8")
    fault_rig = (firmware_workspace / "hardware" / "fault_rig_safety.md").read_text(encoding="utf-8")

    for gpio in ("GPIO 25", "GPIO 26", "GPIO 27", "GPIO 33", "GPIO 21", "GPIO 22", "GPIO 4"):
        assert gpio in pin_sheet
    for addr in ("0x40", "0x41", "0x44", "0x45", "0x68"):
        assert addr in pin_sheet
    assert "3.3 V" in wiring and "12 V" in wiring and "flyback" in wiring.lower()
    assert "E-stop" in fault_rig and "75.0" in fault_rig and "30,000" in fault_rig


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.firmware
def test_f13_firmware_platformio_build_exists_or_compiles(firmware_workspace: Path) -> None:
    """Verify ESP32 PlatformIO build artifacts and host safety unit test suite exist."""
    elf_path = firmware_workspace / ".pio" / "build" / "esp32dev" / "firmware.elf"
    bin_path = firmware_workspace / ".pio" / "build" / "esp32dev" / "firmware.bin"
    if not (elf_path.is_file() and bin_path.is_file()):
        proc = subprocess.run(
            ["pio", "run", "-e", "esp32dev"],
            cwd=str(firmware_workspace),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert proc.returncode == 0, f"pio run failed:\n{proc.stdout}\n{proc.stderr}"
    assert elf_path.is_file() and elf_path.stat().st_size > 0
    assert bin_path.is_file() and bin_path.stat().st_size > 0

    host_test = firmware_workspace / "test" / "test_safety_and_buffer.cpp"
    assert host_test.is_file()
    test_text = host_test.read_text(encoding="utf-8")
    assert "over_current" in test_text.lower() or "overcurrent" in test_text.lower()
    assert "over_temp" in test_text.lower() or "overtemp" in test_text.lower()
    assert "comm_loss" in test_text.lower()
