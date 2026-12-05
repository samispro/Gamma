"""Standalone opaque-box contract smoke tests for GridGuard E2E harness."""

from __future__ import annotations

import ast
import base64
import hashlib
import io
import json
import socket
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from tests.e2e import harness  # noqa: E402
from tests.e2e.harness import (  # noqa: E402
    ACK_STATUSES,
    AGENT_MODES,
    CMD_ACTIONS,
    DIAGNOSIS_LABELS,
    FEATURE_IDS,
    HARD_SAFETY_LIMITS,
    LOAD_IDS,
    LOADS,
    NODES,
    POLICY_DEFAULTS,
    REST_ENDPOINTS,
    RISK_LEVELS,
    SCENARIO_NAMES,
    SENSOR_SPECS,
    SITE,
    SOURCES,
    SSE_ENDPOINT,
    WS_ENDPOINT,
    ContractValidationError,
    GridGuardHttpClient,
    WsProbeClient,
    build_ack_payload,
    build_agent_output,
    build_cmd_payload,
    build_status_payload,
    build_telemetry_payload,
    classify_expected_risk,
    mqtt_topic,
    probe_tcp,
    probe_workspace_artifacts,
    require_firmware_workspace,
)


@pytest.mark.tier1
@pytest.mark.feature("F01")
@pytest.mark.feature("F04")
@pytest.mark.feature("F05")
@pytest.mark.feature("F11")
@pytest.mark.feature("F13")
def test_canonical_contract_constants_complete() -> None:
    """Verify frozen PROJECT.md §§1–3 constants match canonical GridGuard specifications."""
    assert SITE == "lab1"
    assert NODES == ("sim-01", "esp32-01")
    assert SOURCES == ("simulator", "esp32")
    assert LOAD_IDS == ("load_1", "load_2", "load_3", "load_4")
    assert tuple(LOADS.keys()) == LOAD_IDS

    assert LOADS["load_1"]["name"] == "Cooling Fan"
    assert LOADS["load_1"]["priority"] == 1
    assert LOADS["load_1"]["critical"] is True
    assert LOADS["load_1"]["sheddable"] is False
    assert LOADS["load_1"]["max_current_a"] == 2.5
    assert LOADS["load_1"]["relay_gpio"] == 25
    assert LOADS["load_1"]["ina219_addr"] == 0x40

    assert LOADS["load_2"]["priority"] == 2
    assert LOADS["load_2"]["sheddable"] is True
    assert LOADS["load_2"]["max_current_a"] == 4.0
    assert LOADS["load_2"]["relay_gpio"] == 26
    assert LOADS["load_2"]["ina219_addr"] == 0x41

    assert LOADS["load_3"]["priority"] == 3
    assert LOADS["load_3"]["max_current_a"] == 3.5
    assert LOADS["load_3"]["relay_gpio"] == 27
    assert LOADS["load_3"]["ina219_addr"] == 0x44

    assert LOADS["load_4"]["priority"] == 4
    assert LOADS["load_4"]["max_current_a"] == 2.0
    assert LOADS["load_4"]["relay_gpio"] == 33
    assert LOADS["load_4"]["ina219_addr"] == 0x45

    assert SENSOR_SPECS["mpu6050"]["i2c_addr"] == 0x68
    assert SENSOR_SPECS["mpu6050"]["sda_gpio"] == 21
    assert SENSOR_SPECS["mpu6050"]["scl_gpio"] == 22
    assert SENSOR_SPECS["mpu6050"]["sample_rate_hz"] == 800
    assert SENSOR_SPECS["mpu6050"]["fft_samples"] == 256
    assert SENSOR_SPECS["ds18b20"]["onewire_gpio"] == 4
    assert SENSOR_SPECS["ds18b20"]["sample_rate_hz"] == 1

    assert HARD_SAFETY_LIMITS["overcurrent_multiplier"] == 1.15
    assert HARD_SAFETY_LIMITS["total_current_max_a"] == 10.0
    assert HARD_SAFETY_LIMITS["overtemp_c"] == 75.0
    assert HARD_SAFETY_LIMITS["temp_hysteresis_c"] == 5.0
    assert HARD_SAFETY_LIMITS["comm_loss_ms"] == 30000
    assert HARD_SAFETY_LIMITS["ring_buffer_capacity"] == 150

    assert len(DIAGNOSIS_LABELS) == 7
    assert "uncertain, escalate" in DIAGNOSIS_LABELS
    assert AGENT_MODES == ("groq", "gemini", "openrouter", "ollama", "offline_fallback")
    assert RISK_LEVELS == ("low", "medium", "high")
    assert CMD_ACTIONS == ("shed_load", "restore_load", "emergency_cutoff", "ping")
    assert ACK_STATUSES == (
        "ok",
        "rejected_expired",
        "rejected_invalid",
        "local_safety_override",
        "error",
    )
    assert len(SCENARIO_NAMES) == 7
    assert "ambiguous_escalation" in SCENARIO_NAMES
    assert FEATURE_IDS == tuple(f"F{i:02d}" for i in range(1, 14))
    assert POLICY_DEFAULTS["total_power_cap_w"] == 100.0
    assert POLICY_DEFAULTS["approval"]["timeout_seconds"] == 15
    assert POLICY_DEFAULTS["approval"]["safe_default_action"] == "shed_lowest_priority"
    assert WS_ENDPOINT == "/ws/stream"
    assert SSE_ENDPOINT == "/api/stream"
    assert REST_ENDPOINTS["health"] == "/api/health"
    assert REST_ENDPOINTS["source"] == "/api/source"


@pytest.mark.tier1
@pytest.mark.feature("F01")
def test_mqtt_topic_builder_and_invalid_inputs() -> None:
    """Verify MQTT topic construction and rejection of unknown channels or wildcards."""
    for node in NODES:
        assert mqtt_topic(SITE, node, "telemetry") == f"gridguard/lab1/{node}/telemetry"
        assert mqtt_topic(SITE, node, "status") == f"gridguard/lab1/{node}/status"
        assert mqtt_topic(SITE, node, "cmd") == f"gridguard/lab1/{node}/cmd"
        assert mqtt_topic(SITE, node, "ack") == f"gridguard/lab1/{node}/ack"

    with pytest.raises(ValueError):
        mqtt_topic(SITE, "sim-01", "invalid_channel")
    with pytest.raises(ValueError):
        mqtt_topic("lab1/+", "sim-01", "telemetry")
    with pytest.raises(ValueError):
        mqtt_topic(SITE, "sim-01/#", "cmd")
    with pytest.raises(ValueError):
        mqtt_topic("", "sim-01", "telemetry")


@pytest.mark.tier1
@pytest.mark.feature("F01")
@pytest.mark.feature("F04")
@pytest.mark.feature("F05")
@pytest.mark.feature("F06")
@pytest.mark.feature("F07")
@pytest.mark.feature("F09")
@pytest.mark.feature("F10")
def test_schema_validators_positive_and_adversarial_negative() -> None:
    """Verify strict contract validators accept valid payloads and catch subtle violations."""
    telemetry = build_telemetry_payload()
    harness.validate_telemetry_payload(telemetry)
    harness.validate_status_payload(build_status_payload(online=True))
    harness.validate_status_payload(build_status_payload(online=False, ts=0))
    cmd = build_cmd_payload()
    harness.validate_cmd_payload(cmd)
    harness.validate_ack_payload(build_ack_payload(cmd_id=cmd["cmd_id"]))
    for valid_mode in AGENT_MODES:
        harness.validate_agent_output(build_agent_output(mode=valid_mode))

    policy_sample = {
        "total_power_cap_w": POLICY_DEFAULTS["total_power_cap_w"],
        "quiet_hours": POLICY_DEFAULTS["quiet_hours"],
        "loads": [
            {
                "id": lid,
                "name": spec["name"],
                "priority": spec["priority"],
                "max_current_a": spec["max_current_a"],
                "sheddable": spec["sheddable"],
                "critical": spec["critical"],
            }
            for lid, spec in LOADS.items()
        ],
        "thresholds": POLICY_DEFAULTS["thresholds"],
        "approval": POLICY_DEFAULTS["approval"],
    }
    harness.validate_policy_dict(policy_sample)
    harness.validate_health_response({"status": "ok"})
    harness.validate_incident_payload(
        {
            "id": 1,
            "diagnosis": "overload",
            "confidence": 0.91,
            "status": "open",
            "ts": telemetry["ts"],
        }
    )
    harness.validate_approval_payload(
        {
            "id": 7,
            "action": "shed_load",
            "risk_level": "medium",
            "status": "pending",
            "timeout_seconds": 15,
        }
    )
    harness.validate_audit_entry(
        {
            "id": 12,
            "event_type": "cmd_dispatched",
            "severity": "info",
            "source": "simulator",
            "ts": telemetry["ts"],
            "detail": "Dispatched shed_load for load_4",
        }
    )
    harness.validate_audit_entry(
        {
            "id": 14,
            "event_type": "cmd_dispatched",
            "severity": "info",
            "source": "simulator",
            "ts": telemetry["ts"],
            "detail": "Dispatched shed_load for load_4",
            "message": None,
        }
    )
    harness.validate_audit_entry(
        {
            "id": 15,
            "event_type": "cmd_dispatched",
            "severity": "info",
            "source": "simulator",
            "ts": telemetry["ts"],
            "detail": None,
            "message": "Dispatched shed_load for load_4",
        }
    )
    harness.validate_audit_entry(
        {
            "id": 16,
            "ts": telemetry["ts"],
            "epoch_ms": telemetry["epoch_ms"],
            "event_type": "command_dispatched",
            "severity": "info",
            "source": "simulator",
            "node": "sim-01",
            "actor": "action_gate",
            "summary": "Dispatched shed_load for load_4",
            "details": {"target_load_id": "load_4", "cmd_id": cmd["cmd_id"]},
        }
    )
    harness.validate_audit_entry(
        {
            "id": 17,
            "event_type": "source_switch",
            "severity": "info",
            "source": "operator",
            "ts": telemetry["ts"],
            "detail": None,
            "message": None,
            "summary": "Switched active source to simulator",
            "details": {},
        }
    )
    harness.validate_latency_metrics({"count": 3, "avg_ms": 14.2, "last_ms": 11.5})
    harness.validate_latency_metrics(
        {
            "sample_count": 0,
            "samples": [],
            "latest_ms": None,
            "avg_ms": None,
            "p95_ms": None,
            "min_ms": None,
            "max_ms": None,
            "updated_at": telemetry["ts"],
        }
    )
    harness.validate_latency_metrics(
        {
            "sample_count": 1,
            "samples": [
                {
                    "cmd_id": cmd["cmd_id"],
                    "action": "shed_load",
                    "target_load_id": "load_4",
                    "node": "sim-01",
                    "source": "simulator",
                    "dispatched_at": telemetry["ts"],
                    "acked_at": telemetry["ts"],
                    "latency_ms": 42.5,
                    "ack_status": "ok",
                }
            ],
            "latest_ms": 42.5,
            "avg_ms": 42.5,
            "p95_ms": 42.5,
            "min_ms": 42.5,
            "max_ms": 42.5,
            "updated_at": telemetry["ts"],
        }
    )
    harness.validate_source_payload({"source": "simulator", "node": "sim-01"})
    harness.validate_stream_event({"event": "telemetry", "data": telemetry, "ts": telemetry["ts"]})

    # bool-is-int & NaN traps in telemetry
    bad_bool_epoch = build_telemetry_payload()
    bad_bool_epoch["epoch_ms"] = True
    with pytest.raises(ContractValidationError):
        harness.validate_telemetry_payload(bad_bool_epoch)

    bad_bool_temp = build_telemetry_payload()
    bad_bool_temp["temperature_c"] = False
    with pytest.raises(ContractValidationError):
        harness.validate_telemetry_payload(bad_bool_temp)

    bad_nan = build_telemetry_payload()
    bad_nan["total_power_w"] = float("nan")
    with pytest.raises(ContractValidationError):
        harness.validate_telemetry_payload(bad_nan)

    bad_version = build_telemetry_payload()
    bad_version["schema_version"] = "2.0"
    with pytest.raises(ContractValidationError):
        harness.validate_telemetry_payload(bad_version)

    bad_naive_ts = build_telemetry_payload()
    bad_naive_ts["ts"] = "2026-12-03T07:00:00"
    with pytest.raises(ContractValidationError):
        harness.validate_telemetry_payload(bad_naive_ts)

    # Expired cmd rejected by default
    expired_cmd = build_cmd_payload(epoch_ms=2000, expires_at_ms=2000)
    with pytest.raises(ContractValidationError):
        harness.validate_cmd_payload(expired_cmd, require_unexpired=True)
    harness.validate_cmd_payload(expired_cmd, require_unexpired=False)

    # Invalid ack status & agent diagnosis
    bad_ack = build_ack_payload(status="unknown_status")
    with pytest.raises(ContractValidationError):
        harness.validate_ack_payload(bad_ack)

    bad_agent = build_agent_output(diagnosis="hallucinated_fault")
    with pytest.raises(ContractValidationError):
        harness.validate_agent_output(bad_agent)

    for invalid_mode in ("anthropic", "openai", "", None, 123):
        bad_mode_payload = build_agent_output(mode=invalid_mode)  # type: ignore[arg-type]
        with pytest.raises(ContractValidationError):
            harness.validate_agent_output(bad_mode_payload)

    bad_agent_conf_bool = build_agent_output()
    bad_agent_conf_bool["confidence"] = True
    with pytest.raises(ContractValidationError):
        harness.validate_agent_output(bad_agent_conf_bool)

    # Tightened validator edge cases
    bad_ack_uuid = build_ack_payload()
    bad_ack_uuid["cmd_id"] = "not-a-uuid"
    with pytest.raises(ContractValidationError):
        harness.validate_ack_payload(bad_ack_uuid)

    bad_agent_empty_ev = build_agent_output(evidence_timestamps=[])
    with pytest.raises(ContractValidationError):
        harness.validate_agent_output(bad_agent_empty_ev)

    bad_agent_non_iso_ev = build_agent_output(evidence_timestamps=["yesterday"])
    with pytest.raises(ContractValidationError):
        harness.validate_agent_output(bad_agent_non_iso_ev)

    with pytest.raises(ContractValidationError):
        harness.validate_incident_payload(
            {
                "id": 1,
                "diagnosis": "overload",
                "confidence": 0.91,
                "status": "open",
                "ts": "not-iso",
            }
        )

    with pytest.raises(ContractValidationError):
        harness.validate_audit_entry(
            {
                "id": 12,
                "event_type": "cmd_dispatched",
                "severity": "info",
                "source": "simulator",
                "ts": telemetry["ts"],
                "detail": None,
            }
        )

    with pytest.raises(ContractValidationError):
        harness.validate_audit_entry(
            {
                "id": 13,
                "event_type": "cmd_dispatched",
                "severity": "info",
                "source": "simulator",
                "ts": telemetry["ts"],
                "detail": "   ",
            }
        )

    for invalid_audit_fields in (
        {},
        {"detail": None, "message": None},
        {"detail": None, "message": None, "summary": None},
        {"detail": "", "message": None},
        {"detail": "valid detail", "message": "   "},
        {"detail": "   ", "message": "valid message"},
        {"detail": "valid detail", "message": 123},
        {"detail": 123, "message": "valid message"},
        {"summary": ""},
        {"summary": "   "},
        {"summary": None},
        {"summary": 123},
        {"summary": True},
        {"detail": "valid detail", "summary": "   "},
        {"summary": "valid summary", "details": "not-a-dict"},
    ):
        with pytest.raises(ContractValidationError):
            harness.validate_audit_entry(
                {
                    "id": 16,
                    "event_type": "cmd_dispatched",
                    "severity": "info",
                    "source": "simulator",
                    "ts": telemetry["ts"],
                    **invalid_audit_fields,
                }
            )

    for invalid_latency in (
        {"sample_count": -1, "samples": [], "latest_ms": None},
        {"sample_count": True, "samples": [], "latest_ms": 1.0},
        {"sample_count": 1, "samples": [], "latest_ms": -5.0},
        {"sample_count": 1, "samples": [], "latest_ms": float("nan")},
        {"sample_count": 0, "samples": "bad", "latest_ms": None},
        {"samples": "bad", "latest_ms": None},
        {"samples": [], "latest_ms": None},
        {"sample_count": 0, "samples": ["not-a-dict"], "latest_ms": None},
    ):
        with pytest.raises(ContractValidationError):
            harness.validate_latency_metrics(invalid_latency)


@pytest.mark.tier1
@pytest.mark.feature("F04")
@pytest.mark.feature("F05")
@pytest.mark.feature("F06")
def test_risk_classification_matrix_oracle_boundaries() -> None:
    """Verify PROJECT.md §3 risk matrix oracle across confidence and priority boundaries."""
    # Threshold boundary: 0.749 -> high vs 0.750 -> low (priority >= 3 sheddable)
    assert classify_expected_risk("shed_load", "load_3", "overload", 0.749) == "high"
    assert classify_expected_risk("shed_load", "load_3", "overload", 0.750) == "low"
    assert classify_expected_risk("shed_load", "load_4", "overload", 0.92) == "low"

    # Uncertain escalation always forces high risk even for low-impact actions
    assert classify_expected_risk("shed_load", "load_4", "uncertain, escalate", 0.99) == "high"
    assert classify_expected_risk("ping", None, "uncertain, escalate", 0.95) == "high"
    assert classify_expected_risk("ping", None, "normal", 0.95) == "low"
    assert classify_expected_risk("ping", None, "normal", 0.749) == "high"

    # Critical priority 1 load always high
    assert classify_expected_risk("shed_load", "load_1", "overheating", 0.99) == "high"
    assert classify_expected_risk("restore_load", "load_1", "normal", 0.99) == "high"

    # Priority 2 shed and non-critical restore -> medium
    assert classify_expected_risk("shed_load", "load_2", "rotor_imbalance", 0.90) == "medium"
    assert classify_expected_risk("restore_load", "load_3", "normal", 0.90) == "medium"

    # Emergency cutoff always high
    assert classify_expected_risk("emergency_cutoff", None, "overheating", 0.99) == "high"

    # Invalid arguments rejected
    with pytest.raises(ValueError):
        classify_expected_risk("shed_load", "load_4", "overload", True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        classify_expected_risk("shed_load", None, "overload", 0.9)
    with pytest.raises(ValueError):
        classify_expected_risk("unknown_action", None, "normal", 0.9)


@pytest.mark.tier1
@pytest.mark.feature("F01")
@pytest.mark.feature("F05")
def test_e2e_suite_is_strictly_opaque_box() -> None:
    """AST guard ensuring zero internal backend/simulator/eval imports in tests/e2e/*.py."""
    e2e_dir = Path(__file__).resolve().parent
    forbidden_roots = {"app", "simulator", "eval"}
    allowed_top_level_third_party = {"pytest"}

    py_files = sorted(e2e_dir.glob("*.py"))
    assert py_files, "Expected Python modules in tests/e2e"

    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root not in forbidden_roots, (
                        f"Opaque-box violation in {py_file.name}: imports {alias.name!r}"
                    )
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    root = node.module.split(".")[0]
                    assert root not in forbidden_roots, (
                        f"Opaque-box violation in {py_file.name}: imports from {node.module!r}"
                    )

        # Verify module-level imports in harness/conftest/smoke stay stdlib + pytest + tests.e2e
        for stmt in tree.body:
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    root = alias.name.split(".")[0]
                    assert (
                        root in sys.stdlib_module_names
                        or root in allowed_top_level_third_party
                        or root == "tests"
                    ), f"Unexpected top-level dependency {alias.name!r} in {py_file.name}"
            elif isinstance(stmt, ast.ImportFrom) and stmt.level == 0 and stmt.module:
                root = stmt.module.split(".")[0]
                assert (
                    root in sys.stdlib_module_names
                    or root in allowed_top_level_third_party
                    or root == "tests"
                ), f"Unexpected top-level dependency {stmt.module!r} in {py_file.name}"


@pytest.mark.tier1
@pytest.mark.feature("F11")
@pytest.mark.feature("F12")
@pytest.mark.feature("F13")
def test_workspace_artifact_probe_and_firmware_readiness(e2e_config: harness.E2EConfig) -> None:
    """Verify workspace probe handles unready branches cleanly and detects M2 firmware."""
    report = probe_workspace_artifacts(
        e2e_config.backend_dir,
        e2e_config.frontend_dir,
        e2e_config.firmware_dir,
    )
    assert isinstance(report["backend"]["ready"], bool)
    assert isinstance(report["frontend"]["ready"], bool)
    assert isinstance(report["firmware"]["ready"], bool)
    assert report["firmware"]["exists"] is True
    assert report["firmware"]["ready"] is True
    assert report["firmware"]["artifacts"]["platformio_ini"] is True
    assert report["firmware"]["artifacts"]["config_h"] is True
    assert report["firmware"]["artifacts"]["hardware_pin_sheet"] is True

    fw_path = require_firmware_workspace(e2e_config)
    assert fw_path == e2e_config.firmware_dir


@pytest.mark.tier1
@pytest.mark.feature("F01")
@pytest.mark.feature("F09")
def test_connection_refused_resilience() -> None:
    """Verify probe_tcp and GridGuardHttpClient.health_check fail closed without raising."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe_sock:
        probe_sock.bind(("127.0.0.1", 0))
        closed_port = probe_sock.getsockname()[1]

    assert probe_tcp("127.0.0.1", closed_port, timeout=0.5) is False
    client = GridGuardHttpClient(f"http://127.0.0.1:{closed_port}", timeout=0.5)
    ok, detail = client.health_check(timeout=0.5)
    assert ok is False
    assert isinstance(detail, str) and len(detail) > 0


@pytest.mark.tier1
@pytest.mark.feature("F02")
@pytest.mark.feature("F09")
def test_http_client_loopback_bypasses_proxy_and_reads_sse(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify loopback REST and SSE calls bypass HTTP_PROXY even when NO_PROXY is unset."""
    proxy_hits = 0

    class _RejectProxyHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            nonlocal proxy_hits
            proxy_hits += 1
            body = b"Direct IP access is not allowed\n"
            self.send_response(400)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            self.do_GET()

        def log_message(self, format: str, *args: Any) -> None:
            return

    class _BackendHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/api/health":
                payload = json.dumps({"status": "ok"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            if self.path == "/api/source":
                payload = json.dumps({"source": "simulator", "node": "sim-01"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            if self.path == "/api/stream":
                sse_body = (
                    b": keepalive\r\n\r\n"
                    b"event: telemetry\r\n"
                    b'data: {"seq": 1}\r\n\r\n'
                    b'data:{"seq": 2}\r\n\r\n'
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(sse_body)))
                self.end_headers()
                self.wfile.write(sse_body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            if self.path == "/api/source":
                length = int(self.headers.get("Content-Length", "0"))
                req_data = json.loads(self.rfile.read(length).decode("utf-8"))
                payload = json.dumps({"source": req_data["source"], "updated": True}).encode("utf-8")
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    proxy_server = ThreadingHTTPServer(("127.0.0.1", 0), _RejectProxyHandler)
    backend_server = ThreadingHTTPServer(("127.0.0.1", 0), _BackendHandler)
    proxy_thread = threading.Thread(target=proxy_server.serve_forever, daemon=True)
    backend_thread = threading.Thread(target=backend_server.serve_forever, daemon=True)
    proxy_thread.start()
    backend_thread.start()

    try:
        proxy_port = proxy_server.server_address[1]
        backend_port = backend_server.server_address[1]
        monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{proxy_port}")
        monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{proxy_port}")
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)

        client = GridGuardHttpClient(f"http://127.0.0.1:{backend_port}", timeout=2.0)
        ok, detail = client.health_check(timeout=2.0)
        assert ok is True
        assert detail == "ok"

        get_status, get_body = client.get_json("/api/source", timeout=2.0)
        assert get_status == 200
        assert get_body == {"source": "simulator", "node": "sim-01"}

        post_status, post_body = client.post_json("/api/source", {"source": "esp32"}, timeout=2.0)
        assert post_status == 201
        assert post_body == {"source": "esp32", "updated": True}

        sse_events = client.read_sse_events("/api/stream", max_events=2, timeout=2.0)
        assert sse_events == [
            {"event": "telemetry", "data": {"seq": 1}},
            {"event": "message", "data": {"seq": 2}},
        ]
        assert proxy_hits == 0
    finally:
        backend_server.shutdown()
        backend_server.server_close()
        proxy_server.shutdown()
        proxy_server.server_close()


@pytest.mark.tier1
@pytest.mark.feature("F09")
def test_read_sse_events_deadline_starts_after_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify SSE read deadline starts after _open succeeds (absorbs ::1 failover delay)."""

    class _FakeSseResponse(io.BytesIO):
        def __enter__(self) -> "_FakeSseResponse":
            return self

        def __exit__(self, *args: object) -> None:
            self.close()

    client = GridGuardHttpClient("http://localhost:8000", timeout=0.15)

    def _slow_open(req: Any, *, timeout: float) -> _FakeSseResponse:
        del req, timeout
        time.sleep(0.25)
        return _FakeSseResponse(b'event: heartbeat\r\ndata: {"ok": true}\r\n\r\n')

    monkeypatch.setattr(client, "_open", _slow_open)
    events = client.read_sse_events("/api/stream", max_events=1, timeout=0.15)
    assert events == [{"event": "heartbeat", "data": {"ok": True}}]


def _ws_server_frame(opcode: int, payload: bytes, *, fin: bool = True) -> bytes:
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


def _read_masked_client_frame(conn: socket.socket) -> tuple[bool, int, bytes]:
    def _recv_n(n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                raise EOFError("Client closed before sending expected WS frame")
            buf.extend(chunk)
        return bytes(buf)

    b1, b2 = _recv_n(2)
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    assert masked is True, "RFC 6455 client frames must be masked"
    length = b2 & 0x7F
    if length == 126:
        (length,) = struct.unpack("!H", _recv_n(2))
    elif length == 127:
        (length,) = struct.unpack("!Q", _recv_n(8))
    mask = _recv_n(4)
    raw_payload = _recv_n(length)
    unmasked = bytes(b ^ mask[i % 4] for i, b in enumerate(raw_payload))
    return fin, opcode, unmasked


@pytest.mark.tier1
@pytest.mark.feature("F09")
def test_ws_probe_client_ping_pong_and_fragmented_reassembly() -> None:
    """Verify WsProbeClient answers Ping with masked Pong and reassembles fragmented JSON frames."""
    pong_results: dict[str, Any] = {"ok": False, "error": None}
    ext_payload = json.dumps({"event": "heartbeat", "pad": "x" * 200}).encode("utf-8")

    server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_sock.bind(("127.0.0.1", 0))
    server_sock.listen(2)
    port = server_sock.getsockname()[1]

    def _serve_fragmented_and_ping() -> None:
        try:
            conn, _ = server_sock.accept()
            with conn:
                conn.settimeout(3.0)
                req = b""
                while b"\r\n\r\n" not in req:
                    req += conn.recv(4096)
                ws_key = ""
                for line in req.decode("latin1").splitlines():
                    if line.lower().startswith("sec-websocket-key:"):
                        ws_key = line.split(":", 1)[1].strip()
                accept = base64.b64encode(
                    hashlib.sha1((ws_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
                ).decode("ascii")
                conn.sendall(
                    (
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                    ).encode("ascii")
                )

                # Fragment 1 (FIN=0, text 0x1), interleaved Ping (0x9), Fragment 2 (FIN=1, cont 0x0)
                conn.sendall(_ws_server_frame(0x1, b'{"event":"telemetry","data":', fin=False))
                conn.sendall(_ws_server_frame(0x9, b"hb-ping", fin=True))

                fin, opcode, pong_payload = _read_masked_client_frame(conn)
                assert fin is True and opcode == 0xA and pong_payload == b"hb-ping"
                pong_results["ok"] = True

                conn.sendall(_ws_server_frame(0x0, b'{"seq":7}}', fin=True))
                conn.sendall(_ws_server_frame(0x1, ext_payload, fin=True))
                conn.sendall(_ws_server_frame(0x8, b"", fin=True))
        except Exception as exc:  # pragma: no cover - surfaced by assertion below
            pong_results["error"] = repr(exc)

    def _serve_timeout_with_partial_fragment() -> None:
        conn, _ = server_sock.accept()
        with conn:
            conn.settimeout(2.0)
            req = b""
            while b"\r\n\r\n" not in req:
                req += conn.recv(4096)
            ws_key = ""
            for line in req.decode("latin1").splitlines():
                if line.lower().startswith("sec-websocket-key:"):
                    ws_key = line.split(":", 1)[1].strip()
            accept = base64.b64encode(
                hashlib.sha1((ws_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
            ).decode("ascii")
            conn.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode("ascii")
            )
            conn.sendall(_ws_server_frame(0x1, b'{"complete":true}', fin=True))
            conn.sendall(_ws_server_frame(0x1, b'{"incomplete":', fin=False))
            # Wait briefly until client times out cleanly without emitting partial fragment
            conn.recv(1024)

    try:
        t1 = threading.Thread(target=_serve_fragmented_and_ping, daemon=True)
        t1.start()
        frames = WsProbeClient().connect_and_recv(
            f"http://127.0.0.1:{port}",
            "/ws/stream",
            max_frames=3,
            timeout=3.0,
        )
        t1.join(timeout=2.0)
        assert pong_results["error"] is None
        assert pong_results["ok"] is True
        assert frames == [
            {"event": "telemetry", "data": {"seq": 7}},
            {"event": "heartbeat", "pad": "x" * 200},
        ]

        t2 = threading.Thread(target=_serve_timeout_with_partial_fragment, daemon=True)
        t2.start()
        partial_timeout_frames = WsProbeClient().connect_and_recv(
            f"http://127.0.0.1:{port}",
            "/ws/stream",
            max_frames=2,
            timeout=0.25,
        )
        t2.join(timeout=1.0)
        assert partial_timeout_frames == [{"complete": True}]
    finally:
        server_sock.close()
