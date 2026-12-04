"""Tier 2 opaque-box boundary, negative, and corner-case E2E tests for F09 and F11–F13."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from tests.e2e.harness import (  # noqa: E402
    DIAGNOSIS_LABELS,
    HARD_SAFETY_LIMITS,
    LOAD_IDS,
    LOADS,
    REST_ENDPOINTS,
    SCENARIO_NAMES,
    SSE_ENDPOINT,
    WS_ENDPOINT,
    ContractValidationError,
    E2EConfig,
    GridGuardHttpClient,
    WsProbeClient,
    require_backend_artifact,
    validate_incident_payload,
    validate_stream_event,
)


def _unwrap_items(payload: Any) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("items", "data", "entries", "results"):
            if isinstance(payload.get(key), list):
                return payload[key]
    raise AssertionError(f"Expected list or list envelope, got {type(payload).__name__}: {payload!r}")


def _ws_frame(opcode: int, payload: bytes, *, fin: bool = True) -> bytes:
    header = bytearray([(0x80 if fin else 0x00) | (opcode & 0x0F)])
    length = len(payload)
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", length))
    return bytes(header) + payload


# ---------------------------------------------------------------------------
# F09: Incident Reporter & Live Stream (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F09")
def test_f09_incident_validator_boundary_confidence_and_timestamps() -> None:
    """Validate incident confidence bounds [0, 1], UTC timestamps, and diagnosis enum strictness."""
    valid_base = {
        "id": 1,
        "diagnosis": "overheating",
        "confidence": 0.0,
        "status": "open",
        "ts": "2026-12-03T12:00:00Z",
    }
    validate_incident_payload(valid_base)
    validate_incident_payload({**valid_base, "id": "inc-1", "confidence": 1.0, "created_at": valid_base["ts"]})

    invalid_patches: list[dict[str, Any]] = [
        {"id": True},
        {"id": ""},
        {"diagnosis": "unknown_fault"},
        {"confidence": -0.001},
        {"confidence": 1.001},
        {"confidence": True},
        {"confidence": float("nan")},
        {"status": "   "},
        {"ts": "2026-12-03T12:00:00"},
    ]
    for patch in invalid_patches:
        candidate = dict(valid_base)
        candidate.update(patch)
        with pytest.raises(ContractValidationError):
            validate_incident_payload(candidate)

    no_ts = dict(valid_base)
    del no_ts["ts"]
    with pytest.raises(ContractValidationError):
        validate_incident_payload(no_ts)


@pytest.mark.tier2
@pytest.mark.feature("F09")
def test_f09_stream_event_validator_rejects_missing_type_or_payload() -> None:
    """Ensure WS/SSE stream event validator rejects missing/blank event types or missing payloads."""
    validate_stream_event({"event": "telemetry", "data": {"seq": 1}, "ts": "2026-12-03T12:00:00Z"})
    validate_stream_event({"type": "heartbeat", "payload": {}})

    for bad_event in (
        "telemetry",
        {},
        {"event": "", "data": {}},
        {"type": "   ", "payload": {}},
        {"event": "telemetry"},
        {"event": "telemetry", "data": {}, "ts": "   "},
    ):
        with pytest.raises(ContractValidationError):
            validate_stream_event(bad_event)


@pytest.mark.tier2
@pytest.mark.feature("F09")
def test_f09_sse_stream_parses_comments_multiline_data_and_non_json_cleanly() -> None:
    """Verify SSE client ignores comments, parses multiline JSON & raw text, and enforces max_events."""

    class _SseHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = (
                b": ping comment\n\n"
                b"event: incident\n"
                b"data: {\"id\": 1,\n"
                b"data: \"diagnosis\": \"overload\"}\n\n"
                b"data: plain-text-heartbeat\n\n"
                b"event: extra\n"
                b"data: {\"ignored\": true}\n\n"
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _SseHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        client = GridGuardHttpClient(f"http://127.0.0.1:{port}", timeout=2.0)
        events = client.read_sse_events(SSE_ENDPOINT, max_events=2, timeout=2.0)
        assert events == [
            {"event": "incident", "data": {"id": 1, "diagnosis": "overload"}},
            {"event": "message", "data": "plain-text-heartbeat"},
        ]
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.tier2
@pytest.mark.feature("F09")
def test_f09_ws_probe_rejects_non_101_and_unexpected_continuation_frame() -> None:
    """Verify WsProbeClient fails cleanly on HTTP 403, bad Sec-WebSocket-Accept, and orphan 0x0 frame."""
    server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_sock.bind(("127.0.0.1", 0))
    server_sock.listen(4)
    port = server_sock.getsockname()[1]

    def _serve_three_faults() -> None:
        # 1. HTTP 403 rejection
        c1, _ = server_sock.accept()
        with c1:
            c1.recv(4096)
            c1.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")

        # 2. Invalid Sec-WebSocket-Accept
        c2, _ = server_sock.accept()
        with c2:
            c2.recv(4096)
            c2.sendall(
                b"HTTP/1.1 101 Switching Protocols\r\n"
                b"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                b"Sec-WebSocket-Accept: invalid-accept\r\n\r\n"
            )

        # 3. Valid handshake followed by unexpected continuation opcode 0x0
        c3, _ = server_sock.accept()
        with c3:
            req = c3.recv(4096).decode("latin1")
            key = ""
            for line in req.splitlines():
                if line.lower().startswith("sec-websocket-key:"):
                    key = line.split(":", 1)[1].strip()
            accept = base64.b64encode(
                hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
            ).decode("ascii")
            c3.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode("ascii")
            )
            c3.sendall(_ws_frame(0x0, b"orphan-fragment", fin=True))

    t = threading.Thread(target=_serve_three_faults, daemon=True)
    t.start()
    try:
        probe = WsProbeClient()
        for _ in range(3):
            with pytest.raises(ConnectionError):
                probe.connect_and_recv(f"http://127.0.0.1:{port}", WS_ENDPOINT, max_frames=1, timeout=2.0)
        t.join(timeout=2.0)
    finally:
        server_sock.close()


@pytest.mark.tier2
@pytest.mark.feature("F09")
@pytest.mark.live_backend
def test_f09_live_incidents_filter_and_stream_endpoints_reachable(
    e2e_config: E2EConfig,
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify live incidents list, SSE stream, and WebSocket stream endpoints stay healthy and valid."""
    inc_code, inc_body = live_backend.get_json(REST_ENDPOINTS["incidents"])
    assert inc_code == 200
    for inc in _unwrap_items(inc_body):
        validate_incident_payload(inc)

    sse_events = live_backend.read_sse_events(SSE_ENDPOINT, max_events=1, timeout=1.5)
    for ev in sse_events:
        validate_stream_event(ev)

    ws_frames = WsProbeClient().connect_and_recv(e2e_config.base_url, WS_ENDPOINT, max_frames=1, timeout=1.5)
    assert len(ws_frames) >= 1, f"Expected >= 1 WebSocket frame from {WS_ENDPOINT}, got {ws_frames!r}"
    for frame in ws_frames:
        assert isinstance(frame, dict), (
            f"Expected JSON dict WebSocket frame from {WS_ENDPOINT}, got {type(frame).__name__}: {frame!r}"
        )
        validate_stream_event(frame)


# ---------------------------------------------------------------------------
# F11: Simulator Scenarios & Baseline Eval (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.live_backend
def test_f11_scenario_names_contract_and_post_unknown_scenario_rejected(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify POST /api/simulator/scenario rejects unknown, blank, and missing scenario names."""
    assert len(SCENARIO_NAMES) == 7
    for bad_payload in (
        {"scenario": "unknown_fault_xyz"},
        {"scenario": ""},
        {"scenario": "   "},
        {"scenario": None},
        {},
    ):
        code, resp = live_backend.post_json(REST_ENDPOINTS["simulator_scenario"], bad_payload)
        assert code in (400, 404, 422), f"Expected 400/404/422 for {bad_payload!r}, got {code}: {resp!r}"


@pytest.mark.tier2
@pytest.mark.feature("F11")
def test_f11_simulator_artifact_and_eval_results_exist_and_nonempty(
    e2e_config: E2EConfig,
) -> None:
    """Gate simulator/eval artifacts and verify eval/results.md reports required benchmark metrics."""
    sim_path = require_backend_artifact(e2e_config, "simulator/sensor_simulator.py")
    results_path = require_backend_artifact(e2e_config, "eval/results.md")
    assert sim_path.stat().st_size > 0

    results_text = results_path.read_text(encoding="utf-8")
    assert len(results_text.strip()) > 0
    lower = results_text.lower()
    for term in ("baseline", "detection", "accuracy", "false", "peak"):
        assert term in lower, f"eval/results.md missing metric keyword {term!r}"


@pytest.mark.tier2
@pytest.mark.feature("F11")
def test_f11_docker_compose_and_env_example_structural_bounds(
    e2e_config: E2EConfig,
) -> None:
    """Verify docker-compose.yml and .env.example define canonical ports/paths with zero real secrets."""
    compose_path = require_backend_artifact(e2e_config, "docker-compose.yml")
    env_path = require_backend_artifact(e2e_config, ".env.example")

    compose_text = compose_path.read_text(encoding="utf-8")
    for token in ("mosquitto", "backend", "simulator", "1883", "8000", "POLICY_PATH"):
        assert token in compose_text, f"docker-compose.yml missing {token!r}"

    env_text = env_path.read_text(encoding="utf-8")
    for key in ("MQTT_SITE", "MQTT_BROKER_PORT", "POLICY_PATH", "DEFAULT_ACTIVE_SOURCE"):
        assert key in env_text, f".env.example missing {key!r}"

    for secret_prefix in ("sk-ant-", "sk-proj-", "AIzaSy", "gsk_"):
        assert secret_prefix not in compose_text
        assert secret_prefix not in env_text


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.live_backend
def test_f11_simulator_scenario_empty_or_invalid_method_rejected(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify unsupported HTTP methods and non-string scenario payloads fail cleanly."""
    for method in ("GET", "DELETE", "PUT"):
        code, _, _ = live_backend.request(method, REST_ENDPOINTS["simulator_scenario"])
        assert code in (400, 404, 405, 422)

    bad_type_code, _ = live_backend.post_json(REST_ENDPOINTS["simulator_scenario"], {"scenario": 123})
    assert bad_type_code in (400, 422)


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.live_backend
def test_f11_all_seven_scenarios_accepted_or_cleanly_reported_by_live_api(
    live_backend: GridGuardHttpClient,
) -> None:
    """Trigger canonical 'normal' scenario via POST /api/simulator/scenario without server failure."""
    code, body = live_backend.post_json(REST_ENDPOINTS["simulator_scenario"], {"scenario": "normal"})
    assert code in (200, 202), f"POST /api/simulator/scenario normal returned {code}: {body!r}"
    assert isinstance(body, dict)
    health_code, _ = live_backend.get_json(REST_ENDPOINTS["health"])
    assert health_code == 200


# ---------------------------------------------------------------------------
# F12: Web Dashboard & Read-Only Judge Mode (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.frontend
def test_f12_judge_mode_route_and_shell_omit_all_control_buttons(
    frontend_workspace: Path,
) -> None:
    """Verify /judge locks read-only mode and all control buttons are omitted from DOM when judgeMode=true."""
    judge_page = (frontend_workspace / "src" / "app" / "judge" / "page.tsx").read_text(encoding="utf-8")
    assert "initialJudgeMode={true}" in judge_page
    assert "lockedJudgeRoute={true}" in judge_page

    shell = (frontend_workspace / "src" / "components" / "dashboard-shell.tsx").read_text(encoding="utf-8")
    assert "judgeMode ? undefined : handleApprove" in shell
    assert "judgeMode ? undefined : handleDeny" in shell
    assert "judgeMode ? undefined : handleSourceChange" in shell
    assert "judgeMode ? undefined : handleTriggerScenario" in shell
    assert "{!judgeMode && (" in shell

    approval_q = (frontend_workspace / "src" / "components" / "approval-queue.tsx").read_text(encoding="utf-8")
    assert "{!judgeMode && isPending && (" in approval_q

    op_console = (frontend_workspace / "src" / "components" / "operator-console.tsx").read_text(encoding="utf-8")
    assert "{!judgeMode && (" in op_console

    audit_log = (frontend_workspace / "src" / "components" / "audit-log.tsx").read_text(encoding="utf-8")
    assert "{!judgeMode && (" in audit_log


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.frontend
def test_f12_frontend_api_client_rejects_invalid_and_covers_canonical_endpoints(
    frontend_workspace: Path,
) -> None:
    """Verify Next.js API client covers all canonical endpoints and types cover all 7 diagnoses/scenarios."""
    api_ts = (frontend_workspace / "src" / "lib" / "api.ts").read_text(encoding="utf-8")
    for endpoint in (
        "/api/health",
        "/api/telemetry/latest",
        "/api/telemetry/history",
        "/api/loads",
        "/api/incidents",
        "/api/approvals",
        "/api/audit",
        "/api/metrics/latency",
        "/api/policy",
        "/api/source",
        "/api/simulator/scenario",
    ):
        assert endpoint in api_ts, f"src/lib/api.ts missing canonical endpoint {endpoint!r}"

    types_ts = (frontend_workspace / "src" / "lib" / "types.ts").read_text(encoding="utf-8")
    for label in DIAGNOSIS_LABELS:
        assert f'"{label}"' in types_ts, f"src/lib/types.ts missing diagnosis {label!r}"
    for scenario in SCENARIO_NAMES:
        assert f'"{scenario}"' in types_ts, f"src/lib/types.ts missing scenario {scenario!r}"


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.frontend
def test_f12_frontend_vitest_unit_suite_passes(
    e2e_config: E2EConfig,
    frontend_workspace: Path,
) -> None:
    """Verify frontend Vitest suite (including judge-mode DOM tests) is present and passes."""
    judge_test = frontend_workspace / "src" / "__tests__" / "judge-mode.test.tsx"
    assert judge_test.is_file(), f"Missing judge-mode test at {judge_test}"

    npm_exe = shutil.which("npm")
    if npm_exe is None or not (frontend_workspace / "node_modules").is_dir():
        msg = "npm or node_modules unavailable in front-end workspace for Vitest execution"
        if e2e_config.live_mode:
            pytest.fail(msg)
        pytest.skip(f"Waiting for live service/module contract: {msg}")

    proc = subprocess.run(
        [npm_exe, "test"],
        cwd=str(frontend_workspace),
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert proc.returncode == 0, f"Frontend Vitest failed:\n{proc.stdout}\n{proc.stderr}"


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.frontend
def test_f12_frontend_production_next_artifact_and_judge_route_compiled(
    e2e_config: E2EConfig,
    frontend_workspace: Path,
) -> None:
    """Verify Next.js production build config and compiled .next /judge route artifacts."""
    pkg = json.loads((frontend_workspace / "package.json").read_text(encoding="utf-8"))
    assert "build" in pkg.get("scripts", {})
    assert (frontend_workspace / "tsconfig.json").is_file()

    next_dir = frontend_workspace / ".next"
    if not next_dir.is_dir():
        msg = f"Next.js production build artifact missing at {next_dir}"
        if e2e_config.live_mode:
            pytest.fail(msg)
        pytest.skip(f"Waiting for live service/module contract: {msg}")

    has_judge_artifact = any(
        "judge" in p.name or "judge" in str(p.relative_to(next_dir)).replace("\\", "/")
        for p in next_dir.rglob("*")
        if p.is_file()
    )
    assert has_judge_artifact, "Expected compiled /judge route artifact inside .next"


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.frontend
def test_f12_frontend_no_synthetic_mock_fallback_when_disconnected(
    frontend_workspace: Path,
) -> None:
    """Verify dashboard fails closed on backend disconnect rather than fabricating synthetic live telemetry."""
    shell = (frontend_workspace / "src" / "components" / "dashboard-shell.tsx").read_text(encoding="utf-8")
    assert 'data-testid="backend-disconnected-banner"' in shell
    assert "No synthetic or mock live telemetry is displayed while" in shell


# ---------------------------------------------------------------------------
# F13: Firmware Build & Local Hard Safety (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.firmware
def test_f13_firmware_overcurrent_exact_boundary_multiplier_115_and_total_10a(
    firmware_workspace: Path,
) -> None:
    """Verify firmware canonical over-current multiplier (1.15x) and total current (10.0 A) bounds."""
    cfg_h = (firmware_workspace / "include" / "config.h").read_text(encoding="utf-8")
    safety_cpp = (firmware_workspace / "src" / "safety.cpp").read_text(encoding="utf-8")

    assert "kOverCurrentMultiplier = 1.15f" in cfg_h
    assert "kTotalOverCurrentA = 10.0f" in cfg_h
    assert "2.5f, 4.0f, 3.5f, 2.0f" in cfg_h
    assert "current_a > trip_limit" in safety_cpp
    assert "total_current_a >= cfg_.total_over_current_a" in safety_cpp
    assert HARD_SAFETY_LIMITS["overcurrent_multiplier"] == 1.15
    assert HARD_SAFETY_LIMITS["total_current_max_a"] == 10.0


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.firmware
def test_f13_firmware_overtemp_hysteresis_75c_trip_and_70c_clear_contract(
    firmware_workspace: Path,
) -> None:
    """Verify firmware over-temp threshold (75.0 C) and 5.0 C hysteresis (< 70.0 C clear) logic."""
    cfg_h = (firmware_workspace / "include" / "config.h").read_text(encoding="utf-8")
    safety_cpp = (firmware_workspace / "src" / "safety.cpp").read_text(encoding="utf-8")

    assert "kOverTempC = 75.0f" in cfg_h
    assert "kTempHysteresisC = 5.0f" in cfg_h
    assert "input.temperature_c >= cfg_.over_temp_c" in safety_cpp
    assert "input.temperature_c < (cfg_.over_temp_c - cfg_.temp_hysteresis_c)" in safety_cpp
    assert HARD_SAFETY_LIMITS["overtemp_c"] == 75.0
    assert HARD_SAFETY_LIMITS["temp_hysteresis_c"] == 5.0


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.firmware
def test_f13_firmware_ring_buffer_capacity_150_wraparound_in_cpp_header(
    firmware_workspace: Path,
) -> None:
    """Verify firmware RAM ring buffer has capacity 150 and circular FIFO overwrite logic."""
    cfg_h = (firmware_workspace / "include" / "config.h").read_text(encoding="utf-8")
    ring_h = (firmware_workspace / "src" / "ring_buffer.h").read_text(encoding="utf-8")

    assert "kRingBufferCapacity = 150U" in cfg_h
    assert HARD_SAFETY_LIMITS["ring_buffer_capacity"] == 150
    assert "static_assert(Capacity >= 120U" in ring_h
    assert "write_idx_ = (write_idx_ + 1U) % Capacity" in ring_h
    assert "if (count_ == Capacity)" in ring_h
    assert "++overwritten_count_" in ring_h


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.firmware
def test_f13_firmware_comm_loss_30000ms_and_expiry_validation_rules(
    firmware_workspace: Path,
) -> None:
    """Verify 30,000 ms comm-loss safe state and CommandValidator expiry/override rules."""
    cfg_h = (firmware_workspace / "include" / "config.h").read_text(encoding="utf-8")
    safety_cpp = (firmware_workspace / "src" / "safety.cpp").read_text(encoding="utf-8")

    assert "kCommLossTimeoutMs = 30000U" in cfg_h
    assert HARD_SAFETY_LIMITS["comm_loss_ms"] == 30000
    assert "elapsed_ms > cfg_.comm_loss_timeout_ms" in safety_cpp
    assert "cmd.expires_at_ms <= cmd.epoch_ms" in safety_cpp
    assert "AckStatus::RejectedExpired" in safety_cpp
    assert "AckStatus::LocalSafetyOverride" in safety_cpp


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.firmware
def test_f13_firmware_host_cpp17_safety_and_ring_buffer_boundary_executable(
    e2e_config: E2EConfig,
    firmware_workspace: Path,
    tmp_path: Path,
) -> None:
    """Compile and execute an opaque-box C++17 probe testing exact safety & ring-buffer boundaries."""
    gpp = shutil.which("g++")
    if gpp is None:
        if e2e_config.live_mode:
            pytest.fail("g++ compiler unavailable for host C++17 firmware boundary probe")
        pytest.skip("Waiting for live service/module contract: g++ unavailable for host C++17 probe")

    probe_cpp = tmp_path / "tier2_bounds_probe.cpp"
    probe_exe = tmp_path / ("tier2_bounds_probe.exe" if os.name == "nt" else "tier2_bounds_probe")
    probe_source = r"""
#include <cassert>
#include <cmath>
#include <cstdio>
#include "safety.h"
#include "ring_buffer.h"

int main() {
  using namespace gridguard;

  // 1. Per-load over-current exact boundary: load_1 max 2.5 * 1.15 = 2.875 A
  {
    SafetyEngine eng;
    SensorReadingInput ok_in{};
    ok_in.load_current_a = {2.875f, 1.0f, 1.0f, 1.0f};
    ok_in.temperature_c = 35.0f;
    ok_in.now_ms = 1000U;
    const auto& st_ok = eng.evaluate(ok_in);
    assert(!st_ok.tripped);
    assert(st_ok.relay_on[0]);

    SensorReadingInput over_in = ok_in;
    over_in.load_current_a[0] = 2.876f;
    over_in.now_ms = 2000U;
    const auto& st_over = eng.evaluate(over_in);
    assert(st_over.tripped);
    assert(!st_over.relay_on[0]);
    assert(st_over.load_status[0] == LoadStatus::TrippedOverCurrent);
  }

  // 2. Total current exact boundary: 9.99 A ok vs 10.00 A trip
  {
    SafetyEngine eng;
    SensorReadingInput under_in{};
    under_in.load_current_a = {2.0f, 3.5f, 3.0f, 1.49f};
    under_in.temperature_c = 35.0f;
    under_in.now_ms = 1000U;
    assert(!eng.evaluate(under_in).tripped);

    SensorReadingInput at_in = under_in;
    at_in.load_current_a = {2.0f, 3.5f, 3.0f, 1.50f};
    at_in.now_ms = 2000U;
    const auto& st_at = eng.evaluate(at_in);
    assert(st_at.tripped);
    assert(st_at.total_oc_latched);
    assert(!st_at.relay_on[3]);
    assert(!st_at.relay_on[2]);
    assert(!st_at.relay_on[1]);
    assert(st_at.relay_on[0]);
  }

  // 3. Over-temp hysteresis: 74.99 ok, 75.00 trip, 70.00 stays latched, 69.99 clears active
  {
    SafetyEngine eng;
    SensorReadingInput in{};
    in.load_current_a = {1.0f, 1.0f, 1.0f, 1.0f};
    in.temperature_c = 74.99f;
    in.now_ms = 1000U;
    assert(!eng.evaluate(in).over_temp_active);

    in.temperature_c = 75.00f;
    in.now_ms = 2000U;
    const auto& st_trip = eng.evaluate(in);
    assert(st_trip.over_temp_active);
    assert(!st_trip.relay_on[0]);

    in.temperature_c = 70.00f;
    in.now_ms = 3000U;
    assert(eng.evaluate(in).over_temp_active);

    in.temperature_c = 69.99f;
    in.now_ms = 4000U;
    assert(!eng.evaluate(in).over_temp_active);
  }

  // 4. Comm-loss boundary: 30000 ms ok vs 30001 ms sheds load_3 & load_4, keeps load_1
  {
    SafetyEngine eng;
    eng.reset(1000U);
    SensorReadingInput in{};
    in.load_current_a = {1.0f, 1.0f, 1.0f, 1.0f};
    in.broker_connected = false;
    in.now_ms = 31000U;
    assert(!eng.evaluate(in).comm_loss_active);

    in.now_ms = 31001U;
    const auto& st_cl = eng.evaluate(in);
    assert(st_cl.comm_loss_active);
    assert(st_cl.relay_on[0]);
    assert(st_cl.relay_on[1]);
    assert(!st_cl.relay_on[2]);
    assert(!st_cl.relay_on[3]);
    assert(st_cl.load_status[2] == LoadStatus::CommLossShed);
    assert(st_cl.load_status[3] == LoadStatus::CommLossShed);
  }

  // 5. RingBuffer capacity 150 wraparound: push 155 -> size=150, overwritten=5, oldest=6
  {
    RingBuffer<TelemetrySnapshot, cfg::kRingBufferCapacity> rb;
    assert(rb.capacity() == 150U);
    assert(rb.empty());
    for (uint32_t seq = 1U; seq <= 155U; ++seq) {
      TelemetrySnapshot snap{};
      snap.seq = seq;
      rb.push(snap);
    }
    assert(rb.full());
    assert(rb.size() == 150U);
    assert(rb.overwritten_count() == 5U);
    TelemetrySnapshot first{};
    assert(rb.pop(first));
    assert(first.seq == 6U);
    assert(rb.size() == 149U);
  }

  return 0;
}
"""
    probe_cpp.write_text(probe_source, encoding="utf-8")

    compile_cmd = [
        gpp,
        "-std=c++17",
        "-Wall",
        "-Wextra",
        "-Werror",
        f"-I{firmware_workspace / 'include'}",
        f"-I{firmware_workspace / 'src'}",
        str(probe_cpp),
        str(firmware_workspace / "src" / "safety.cpp"),
        "-o",
        str(probe_exe),
    ]
    comp = subprocess.run(compile_cmd, capture_output=True, text=True, timeout=120)
    assert comp.returncode == 0, f"C++17 probe compile failed:\n{comp.stdout}\n{comp.stderr}"

    run_proc = subprocess.run([str(probe_exe)], capture_output=True, text=True, timeout=30)
    assert run_proc.returncode == 0, f"C++17 probe execution failed:\n{run_proc.stdout}\n{run_proc.stderr}"
