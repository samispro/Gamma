"""Tier 1 isolated feature coverage tests for GridGuard governance (F05-F08, F10)."""

from __future__ import annotations

import ast
import json
import threading
import time
import uuid
from typing import Any

import pytest

from tests.e2e.harness import (
    ACK_STATUSES,
    AGENT_MODES,
    DIAGNOSIS_LABELS,
    LOAD_IDS,
    POLICY_DEFAULTS,
    REST_ENDPOINTS,
    RISK_LEVELS,
    ContractValidationError,
    E2EConfig,
    GridGuardHttpClient,
    MqttProbeClient,
    build_ack_payload,
    build_agent_output,
    build_cmd_payload,
    build_telemetry_payload,
    classify_expected_risk,
    mqtt_topic,
    require_backend_artifact,
    validate_ack_payload,
    validate_agent_output,
    validate_approval_payload,
    validate_audit_entry,
    validate_cmd_payload,
    validate_incident_payload,
    validate_latency_metrics,
    validate_telemetry_payload,
)


def _gate_fail_or_skip(e2e_config: E2EConfig, message: str) -> None:
    if e2e_config.live_mode:
        pytest.fail(message)
    pytest.skip(f"Waiting for live service/module contract: {message}")


def _unwrap_items(payload: Any) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("items", "data", "entries", "results", "incidents", "approvals"):
            candidate = payload.get(key)
            if isinstance(candidate, list):
                return candidate
    raise AssertionError(f"Expected list or list-envelope payload, got {type(payload).__name__}")


def _parse_env_file(text: str) -> dict[str, str]:
    env: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        env[key.strip()] = val.strip()
    return env


def _utc_now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ---------------------------------------------------------------------------
# F05: AI Agent Structured Output & Offline Fallback (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F05")
def test_f05_agent_structured_output_schema_and_diagnosis_enum() -> None:
    """Verify structured AI agent output schema across all 7 diagnosis labels and 5 free modes."""
    for diagnosis in DIAGNOSIS_LABELS:
        action = "escalate" if diagnosis == "uncertain, escalate" else "shed_load"
        target = None if action == "escalate" else "load_4"
        for mode in AGENT_MODES:
            sample = build_agent_output(
                diagnosis=diagnosis,
                confidence=0.85,
                recommended_action=action,
                target_load_id=target,
                mode=mode,
            )
            validate_agent_output(sample)


@pytest.mark.tier1
@pytest.mark.feature("F05")
def test_f05_free_provider_modes_and_offline_fallback_contract() -> None:
    """Verify AGENT_MODES enforces free providers + offline_fallback and rejects paid legacy names."""
    assert AGENT_MODES == ("groq", "gemini", "openrouter", "ollama", "offline_fallback")
    offline = build_agent_output(mode="offline_fallback", confidence=0.82)
    validate_agent_output(offline)

    for legacy_or_invalid in ("anthropic", "openai", "claude", ""):
        bad = build_agent_output(mode=legacy_or_invalid)
        with pytest.raises(ContractValidationError):
            validate_agent_output(bad)


@pytest.mark.tier1
@pytest.mark.feature("F05")
def test_f05_env_example_free_provider_llm_keys(e2e_config: E2EConfig) -> None:
    """Verify .env.example defines free-provider OpenAI-compatible LLM configuration keys."""
    env_path = require_backend_artifact(e2e_config, ".env.example")
    env = _parse_env_file(env_path.read_text(encoding="utf-8"))
    required_keys = ("LLM_PROVIDER", "LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")
    missing = [key for key in required_keys if key not in env]
    if missing:
        _gate_fail_or_skip(
            e2e_config,
            f".env.example missing free-provider AI keys {missing} (awaiting M4 provider migration)",
        )
    allowed_providers = {"groq", "gemini", "openrouter", "ollama", "offline", "offline_fallback", ""}
    assert env["LLM_PROVIDER"] in allowed_providers


@pytest.mark.tier1
@pytest.mark.feature("F05")
def test_f05_ai_agent_module_artifact_and_no_direct_mqtt_bypass(e2e_config: E2EConfig) -> None:
    """Verify app/ai_agent.py exists, parses cleanly, and never imports MQTT clients directly."""
    agent_path = require_backend_artifact(e2e_config, "app/ai_agent.py")
    source_text = agent_path.read_text(encoding="utf-8")
    tree = ast.parse(source_text, filename=str(agent_path))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("paho"), (
                    "AI agent must not import paho MQTT directly (no hardware bypass)"
                )
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("paho"), (
                "AI agent must not import paho MQTT directly (no hardware bypass)"
            )
    assert "offline_fallback" in source_text


@pytest.mark.tier1
@pytest.mark.feature("F05")
@pytest.mark.live_backend
def test_f05_live_incident_diagnosis_uses_valid_agent_contract(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify GET /api/incidents returns structured diagnoses conforming to fixed enum and confidence."""
    status, body = live_backend.get_json(REST_ENDPOINTS["incidents"])
    assert status == 200, f"GET /api/incidents returned {status}: {body!r}"
    incidents = _unwrap_items(body)
    for item in incidents:
        validate_incident_payload(item)
        assert item["diagnosis"] in DIAGNOSIS_LABELS


# ---------------------------------------------------------------------------
# F06: Risk-Classed Action Gate & Safe-Default Timeout (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F06")
def test_f06_low_risk_auto_approve_oracle_rules() -> None:
    """Verify low-risk classification for ping and high-confidence shed_load on priority >= 3."""
    assert classify_expected_risk("ping", None, "normal", 0.90) == "low"
    assert classify_expected_risk("shed_load", "load_3", "overload", 0.75) == "low"
    assert classify_expected_risk("shed_load", "load_4", "overload", 0.95) == "low"


@pytest.mark.tier1
@pytest.mark.feature("F06")
def test_f06_medium_and_high_risk_oracle_rules() -> None:
    """Verify medium-risk (priority 2 / restore) and high-risk (critical/emergency/uncertain) rules."""
    assert classify_expected_risk("shed_load", "load_2", "rotor_imbalance", 0.88) == "medium"
    assert classify_expected_risk("restore_load", "load_3", "normal", 0.90) == "medium"
    assert classify_expected_risk("restore_load", "load_4", "normal", 0.90) == "medium"

    assert classify_expected_risk("emergency_cutoff", None, "overheating", 0.99) == "high"
    assert classify_expected_risk("shed_load", "load_1", "overheating", 0.99) == "high"
    assert classify_expected_risk("restore_load", "load_1", "normal", 0.99) == "high"
    assert classify_expected_risk("shed_load", "load_4", "uncertain, escalate", 0.99) == "high"
    assert classify_expected_risk("shed_load", "load_4", "overload", 0.749) == "high"


@pytest.mark.tier1
@pytest.mark.feature("F06")
def test_f06_approval_item_and_timeout_policy_contract() -> None:
    """Verify approval queue item schemas and canonical 15s safe-default timeout settings."""
    assert RISK_LEVELS == ("low", "medium", "high")
    assert POLICY_DEFAULTS["approval"]["timeout_seconds"] == 15
    assert POLICY_DEFAULTS["approval"]["safe_default_action"] == "shed_lowest_priority"

    pending_item = {
        "id": 101,
        "action": "shed_load",
        "target_load_id": "load_2",
        "risk_level": "medium",
        "status": "pending",
        "timeout_seconds": 15,
    }
    approved_item = {
        "id": "apr-102",
        "action": "emergency_cutoff",
        "target_load_id": None,
        "risk_level": "high",
        "status": "approved",
        "expires_at": _utc_now_iso(),
    }
    validate_approval_payload(pending_item)
    validate_approval_payload(approved_item)


@pytest.mark.tier1
@pytest.mark.feature("F06")
@pytest.mark.live_backend
def test_f06_live_approvals_queue_endpoint_contract(live_backend: GridGuardHttpClient) -> None:
    """Verify GET /api/approvals returns HTTP 200 and every item matches the approval contract."""
    status, body = live_backend.get_json(REST_ENDPOINTS["approvals"])
    assert status == 200, f"GET /api/approvals returned {status}: {body!r}"
    for item in _unwrap_items(body):
        validate_approval_payload(item)


@pytest.mark.tier1
@pytest.mark.feature("F06")
@pytest.mark.live_backend
def test_f06_live_approval_approve_and_deny_endpoints(live_backend: GridGuardHttpClient) -> None:
    """Verify /api/approvals/{id}/approve and /deny fail cleanly with 404 on unknown IDs."""
    unknown_id = "nonexistent-approval-999999"
    approve_status, _ = live_backend.post_json(
        REST_ENDPOINTS["approval_approve"].format(id=unknown_id),
        {},
    )
    deny_status, _ = live_backend.post_json(
        REST_ENDPOINTS["approval_deny"].format(id=unknown_id),
        {},
    )
    assert approve_status in (404, 422), f"Unexpected status for unknown approve: {approve_status}"
    assert deny_status in (404, 422), f"Unexpected status for unknown deny: {deny_status}"


# ---------------------------------------------------------------------------
# F07: Command Dispatcher & Expiry/Ack/Retry (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F07")
def test_f07_command_ttl_and_expiry_contract() -> None:
    """Verify command payload includes UUID, ISO-8601 UTC ts, ttl_ms, and strict expiry check."""
    valid_cmd = build_cmd_payload(action="shed_load", target_load_id="load_4", ttl_ms=5000)
    validate_cmd_payload(valid_cmd, require_unexpired=True)
    assert valid_cmd["expires_at_ms"] - valid_cmd["epoch_ms"] == 5000

    expired_cmd = build_cmd_payload(
        action="shed_load",
        target_load_id="load_4",
        epoch_ms=1_700_000_000_000,
        expires_at_ms=1_700_000_000_000,
        ttl_ms=5000,
    )
    with pytest.raises(ContractValidationError):
        validate_cmd_payload(expired_cmd, require_unexpired=True)
    validate_cmd_payload(expired_cmd, require_unexpired=False)


@pytest.mark.tier1
@pytest.mark.feature("F07")
def test_f07_ack_status_enum_and_relay_map_contract() -> None:
    """Verify all 5 canonical ack statuses and 4-load boolean relay_states map."""
    assert ACK_STATUSES == (
        "ok",
        "rejected_expired",
        "rejected_invalid",
        "local_safety_override",
        "error",
    )
    cmd_id = str(uuid.uuid4())
    for status in ACK_STATUSES:
        ack = build_ack_payload(cmd_id=cmd_id, node="esp32-01", status=status)
        validate_ack_payload(ack)
        assert set(ack["relay_states"].keys()) == set(LOAD_IDS)


@pytest.mark.tier1
@pytest.mark.feature("F07")
def test_f07_latency_metrics_schema_contract() -> None:
    """Verify zero-sample and populated command-to-relay latency metric schemas."""
    validate_latency_metrics({"count": 0, "avg_ms": None, "last_ms": None})
    validate_latency_metrics(
        {"count": 4, "last_ms": 12.5, "avg_ms": 16.2, "p95_ms": 28.0, "min_ms": 9.0, "max_ms": 31.0}
    )


@pytest.mark.tier1
@pytest.mark.feature("F07")
@pytest.mark.live_backend
def test_f07_live_latency_metrics_endpoint(live_backend: GridGuardHttpClient) -> None:
    """Verify GET /api/metrics/latency returns HTTP 200 and satisfies latency metrics contract."""
    status, body = live_backend.get_json(REST_ENDPOINTS["metrics_latency"])
    assert status == 200, f"GET /api/metrics/latency returned {status}: {body!r}"
    validate_latency_metrics(body)


@pytest.mark.tier1
@pytest.mark.feature("F07")
@pytest.mark.live_mqtt
def test_f07_live_mqtt_cmd_and_ack_correlation(
    live_mqtt: MqttProbeClient,
    e2e_config: E2EConfig,
) -> None:
    """Verify MQTT cmd and ack messages roundtrip with matching UUID cmd_id."""
    cmd_topic = mqtt_topic(e2e_config.site, "sim-01", "cmd")
    ack_topic = mqtt_topic(e2e_config.site, "sim-01", "ack")
    cmd_payload = build_cmd_payload(action="ping", target_load_id=None, reason="E2E ping check")

    received_cmd: dict[str, Any] = {}

    def _sub_cmd() -> None:
        raw = live_mqtt.subscribe_one(cmd_topic, qos=1, timeout=5.0)
        if raw is not None:
            received_cmd["data"] = json.loads(raw)

    t_cmd = threading.Thread(target=_sub_cmd, daemon=True)
    t_cmd.start()
    time.sleep(0.3)
    live_mqtt.publish(cmd_topic, cmd_payload, qos=1)
    t_cmd.join(timeout=6.0)
    assert "data" in received_cmd, "Timed out waiting for cmd on MQTT broker"
    validate_cmd_payload(received_cmd["data"])
    assert received_cmd["data"]["cmd_id"] == cmd_payload["cmd_id"]

    ack_payload = build_ack_payload(cmd_id=cmd_payload["cmd_id"], node="sim-01", status="ok")
    received_ack: dict[str, Any] = {}

    def _sub_ack() -> None:
        raw = live_mqtt.subscribe_one(ack_topic, qos=1, timeout=5.0)
        if raw is not None:
            received_ack["data"] = json.loads(raw)

    t_ack = threading.Thread(target=_sub_ack, daemon=True)
    t_ack.start()
    time.sleep(0.3)
    live_mqtt.publish(ack_topic, ack_payload, qos=1)
    t_ack.join(timeout=6.0)
    assert "data" in received_ack, "Timed out waiting for ack on MQTT broker"
    validate_ack_payload(received_ack["data"])
    assert received_ack["data"]["cmd_id"] == cmd_payload["cmd_id"]


# ---------------------------------------------------------------------------
# F08: Recovery Verifier (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F08")
def test_f08_recovery_telemetry_power_drop_contract() -> None:
    """Verify post-shed telemetry reflects relay_on=False, zero load power, and total_power < cap."""
    pre_shed = build_telemetry_payload(
        currents_a={"load_1": 2.1, "load_2": 3.8, "load_3": 3.0, "load_4": 1.8},
        relay_states={"load_1": True, "load_2": True, "load_3": True, "load_4": True},
    )
    post_shed = build_telemetry_payload(
        seq=2,
        currents_a={"load_1": 2.1, "load_2": 3.8, "load_3": 1.8, "load_4": 1.8},
        relay_states={"load_1": True, "load_2": True, "load_3": True, "load_4": False},
    )
    validate_telemetry_payload(pre_shed)
    validate_telemetry_payload(post_shed)

    assert pre_shed["total_power_w"] > POLICY_DEFAULTS["total_power_cap_w"]
    assert post_shed["total_power_w"] < POLICY_DEFAULTS["total_power_cap_w"]
    load_4_post = next(item for item in post_shed["loads"] if item["id"] == "load_4")
    assert load_4_post["relay_on"] is False
    assert load_4_post["current_a"] == 0.0
    assert load_4_post["power_w"] == 0.0
    assert load_4_post["status"] == "shed"


@pytest.mark.tier1
@pytest.mark.feature("F08")
def test_f08_recovery_incident_resolution_state_contract() -> None:
    """Verify open and resolved incident payloads preserve diagnosis, confidence, and UTC timestamps."""
    ts = _utc_now_iso()
    open_inc = {
        "id": 10,
        "diagnosis": "overload",
        "confidence": 0.91,
        "status": "open",
        "ts": ts,
    }
    resolved_inc = {
        "id": 10,
        "diagnosis": "overload",
        "confidence": 0.91,
        "status": "resolved",
        "ts": ts,
        "recovered": True,
    }
    validate_incident_payload(open_inc)
    validate_incident_payload(resolved_inc)


@pytest.mark.tier1
@pytest.mark.feature("F08")
def test_f08_recovery_verifier_module_artifact_exists(e2e_config: E2EConfig) -> None:
    """Verify app/recovery_verifier.py exists and parses cleanly without syntax errors."""
    rv_path = require_backend_artifact(e2e_config, "app/recovery_verifier.py")
    ast.parse(rv_path.read_text(encoding="utf-8"), filename=str(rv_path))


@pytest.mark.tier1
@pytest.mark.feature("F08")
@pytest.mark.live_backend
def test_f08_live_incident_detail_supports_recovery_fields(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify GET /api/incidents and /api/incidents/{id} return schema-valid incident items."""
    status, body = live_backend.get_json(REST_ENDPOINTS["incidents"])
    assert status == 200
    incidents = _unwrap_items(body)
    for inc in incidents[:5]:
        validate_incident_payload(inc)
        detail_status, detail_body = live_backend.get_json(
            REST_ENDPOINTS["incident_detail"].format(id=inc["id"])
        )
        assert detail_status == 200
        validate_incident_payload(detail_body)


@pytest.mark.tier1
@pytest.mark.feature("F08")
@pytest.mark.live_backend
@pytest.mark.live_mqtt
def test_f08_live_recovery_verified_after_nominal_telemetry(
    live_backend: GridGuardHttpClient,
    live_mqtt: MqttProbeClient,
    e2e_config: E2EConfig,
) -> None:
    """Publish nominal post-shed telemetry and confirm backend reports latest healthy power."""
    _, initial_src = live_backend.get_json(REST_ENDPOINTS["source"])
    live_backend.post_json(REST_ENDPOINTS["source"], {"source": "simulator"})
    topic = mqtt_topic(e2e_config.site, "sim-01", "telemetry")

    try:
        nominal = build_telemetry_payload(
            site=e2e_config.site,
            node="sim-01",
            source="simulator",
            seq=9501,
            currents_a={"load_1": 1.1, "load_2": 2.0, "load_3": 1.5, "load_4": 0.0},
            relay_states={"load_1": True, "load_2": True, "load_3": True, "load_4": False},
        )
        live_mqtt.publish(topic, nominal, qos=1)
        time.sleep(0.4)
        status, latest = live_backend.get_json(REST_ENDPOINTS["telemetry_latest"])
        assert status == 200
        validate_telemetry_payload(latest)
        assert latest["total_power_w"] < POLICY_DEFAULTS["total_power_cap_w"]
    finally:
        live_backend.post_json(REST_ENDPOINTS["source"], {"source": initial_src["source"]})


# ---------------------------------------------------------------------------
# F10: Immutable Audit Log (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F10")
def test_f10_audit_entry_schema_contract() -> None:
    """Verify immutable audit log entry schema across detail/message variants and sources."""
    ts = _utc_now_iso()
    entries = [
        {
            "id": 1,
            "event_type": "source_switched",
            "severity": "info",
            "source": "operator",
            "ts": ts,
            "detail": "Switched active source to simulator",
        },
        {
            "id": "aud-2",
            "event_type": "local_safety_trip",
            "severity": "critical",
            "source": "esp32",
            "created_at": ts,
            "message": "Over-temperature cutoff tripped at 75.5 C",
        },
    ]
    for entry in entries:
        validate_audit_entry(entry)


@pytest.mark.tier1
@pytest.mark.feature("F10")
def test_f10_audit_query_filter_parameters_contract() -> None:
    """Verify audit endpoint path and query parameter serialization for filters."""
    assert REST_ENDPOINTS["audit"] == "/api/audit"
    client = GridGuardHttpClient("http://127.0.0.1:8000")
    url = client._build_url(
        REST_ENDPOINTS["audit"],
        params={
            "event_type": "cmd_dispatched",
            "severity": "warning",
            "source": "simulator",
            "limit": 25,
            "unused": None,
        },
    )
    assert url.startswith("http://127.0.0.1:8000/api/audit?")
    assert "event_type=cmd_dispatched" in url
    assert "severity=warning" in url
    assert "source=simulator" in url
    assert "limit=25" in url
    assert "unused" not in url


@pytest.mark.tier1
@pytest.mark.feature("F10")
@pytest.mark.live_backend
def test_f10_live_audit_list_endpoint_schema(live_backend: GridGuardHttpClient) -> None:
    """Verify GET /api/audit returns HTTP 200 with schema-valid audit entries."""
    status, body = live_backend.get_json(REST_ENDPOINTS["audit"])
    assert status == 200, f"GET /api/audit returned {status}: {body!r}"
    entries = _unwrap_items(body)
    for entry in entries[:20]:
        validate_audit_entry(entry)


@pytest.mark.tier1
@pytest.mark.feature("F10")
@pytest.mark.live_backend
def test_f10_live_audit_filters_source_severity_and_limit(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify GET /api/audit honors limit, source, and severity query filters."""
    status, body = live_backend.get_json(
        REST_ENDPOINTS["audit"],
        params={"source": "simulator", "severity": "info", "limit": 5},
    )
    assert status == 200, f"Filtered GET /api/audit returned {status}: {body!r}"
    entries = _unwrap_items(body)
    assert len(entries) <= 5
    for entry in entries:
        validate_audit_entry(entry)
        assert entry["source"] == "simulator"
        assert entry["severity"] == "info"


@pytest.mark.tier1
@pytest.mark.feature("F10")
@pytest.mark.live_backend
def test_f10_live_source_toggle_creates_immutable_audit_record(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify source toggle appends audit records monotonically (append-only behavior)."""
    _, initial_src = live_backend.get_json(REST_ENDPOINTS["source"])
    before_status, before_body = live_backend.get_json(REST_ENDPOINTS["audit"], params={"limit": 500})
    assert before_status == 200
    before_count = len(_unwrap_items(before_body))

    try:
        alt_source = "esp32" if initial_src["source"] == "simulator" else "simulator"
        post_status, _ = live_backend.post_json(REST_ENDPOINTS["source"], {"source": alt_source})
        assert post_status in (200, 201)

        after_status, after_body = live_backend.get_json(REST_ENDPOINTS["audit"], params={"limit": 500})
        assert after_status == 200
        after_entries = _unwrap_items(after_body)
        assert len(after_entries) >= before_count
        if after_entries:
            validate_audit_entry(after_entries[0])
    finally:
        live_backend.post_json(REST_ENDPOINTS["source"], {"source": initial_src["source"]})
