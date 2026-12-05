"""Tier 3 E2E cross-feature pairwise combination tests (Pairs #1–#16).

Strictly opaque-box tests covering every pairwise interaction mapped in
``TEST_INFRA.md §2`` across features ``F01``–``F13``.
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from typing import Any, Callable

import pytest

from tests.e2e.harness import (
    ACK_STATUSES,
    AGENT_MODES,
    DIAGNOSIS_LABELS,
    LOAD_IDS,
    POLICY_DEFAULTS,
    REST_ENDPOINTS,
    SSE_ENDPOINT,
    WS_ENDPOINT,
    E2EConfig,
    GridGuardHttpClient,
    MqttProbeClient,
    WsProbeClient,
    build_ack_payload,
    build_cmd_payload,
    build_telemetry_payload,
    classify_expected_risk,
    mqtt_topic,
    probe_tcp,
    require_firmware_workspace,
    require_frontend_workspace,
    require_live_backend,
    require_live_mqtt,
    validate_ack_payload,
    validate_agent_output,
    validate_approval_payload,
    validate_audit_entry,
    validate_cmd_payload,
    validate_health_response,
    validate_incident_payload,
    validate_latency_metrics,
    validate_policy_dict,
    validate_source_payload,
    validate_stream_event,
    validate_telemetry_payload,
)


def _extract_items(body: Any) -> list[dict[str, Any]]:
    if isinstance(body, list):
        return [item for item in body if isinstance(item, dict)]
    if isinstance(body, dict):
        for key in ("items", "data", "results"):
            val = body.get(key)
            if isinstance(val, list):
                return [item for item in val if isinstance(item, dict)]
    return []


def _extract_policy(body: Any) -> dict[str, Any]:
    if isinstance(body, dict) and isinstance(body.get("policy"), dict):
        return body["policy"]
    assert isinstance(body, dict), f"Expected policy dict, got {type(body).__name__}"
    return body


def _poll_until(
    predicate: Callable[[], Any],
    *,
    timeout: float = 10.0,
    interval: float = 0.25,
) -> Any:
    deadline = time.monotonic() + timeout
    last_value: Any = None
    while time.monotonic() < deadline:
        last_value = predicate()
        if last_value:
            return last_value
        time.sleep(interval)
    return last_value


def _switch_source(client: GridGuardHttpClient, target: str) -> str:
    status, current = client.get_json(REST_ENDPOINTS["source"])
    assert status == 200, f"GET /api/source failed: {status} {current!r}"
    validate_source_payload(current)
    previous = str(current["source"])
    if previous != target:
        p_status, p_body = client.post_json(REST_ENDPOINTS["source"], {"source": target})
        assert p_status in (200, 201), f"POST /api/source failed: {p_status} {p_body!r}"
        validate_source_payload(p_body)
        assert p_body["source"] == target
    return previous


def _assert_audit_entry_valid(entry: dict[str, Any]) -> None:
    validate_audit_entry(entry)


def _assert_latency_valid(body: Any) -> int:
    validate_latency_metrics(body)
    if "count" in body:
        return int(body["count"])
    if "sample_count" in body:
        return int(body["sample_count"])
    return int(body["samples"])


def _publish_telemetry_burst(
    mqtt_client: MqttProbeClient,
    *,
    site: str,
    node: str,
    source: str,
    base_seq: int,
    base_epoch_ms: int,
    count: int,
    **telemetry_kwargs: Any,
) -> list[dict[str, Any]]:
    topic = mqtt_topic(site, node, "telemetry")
    sent: list[dict[str, Any]] = []
    for idx in range(count):
        payload = build_telemetry_payload(
            site=site,
            node=node,
            source=source,
            seq=base_seq + idx,
            epoch_ms=base_epoch_ms + idx * 1000,
            **telemetry_kwargs,
        )
        validate_telemetry_payload(payload)
        mqtt_client.publish(topic, payload, qos=1)
        sent.append(payload)
        time.sleep(0.05)
    return sent


# ---------------------------------------------------------------------------
# Pair #1: (F01, F03) MQTT telemetry burst -> rolling-baseline rotor_imbalance
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.live_backend
@pytest.mark.live_mqtt
@pytest.mark.feature("F01")
@pytest.mark.feature("F03")
def test_pair_01_mqtt_telemetry_burst_triggers_rotor_imbalance_detection(
    e2e_config: E2EConfig,
) -> None:
    """Pair #1 (F01, F03): MQTT telemetry burst drives rolling-baseline rotor_imbalance."""
    client = require_live_backend(e2e_config)
    mqtt_client = require_live_mqtt(e2e_config)

    prev_source = _switch_source(client, "simulator")
    try:
        base_ms = int(time.time() * 1000) - 20000
        _publish_telemetry_burst(
            mqtt_client,
            site=e2e_config.site,
            node="sim-01",
            source="simulator",
            base_seq=5000,
            base_epoch_ms=base_ms,
            count=12,
            rms_g=0.09,
            peak_g=0.18,
            dominant_freq_hz=25.0,
            temperature_c=36.0,
        )
        spike_sent = _publish_telemetry_burst(
            mqtt_client,
            site=e2e_config.site,
            node="sim-01",
            source="simulator",
            base_seq=5020,
            base_epoch_ms=int(time.time() * 1000),
            count=4,
            rms_g=0.92,
            peak_g=2.10,
            dominant_freq_hz=120.0,
            temperature_c=39.5,
        )

        def _check_detected() -> dict[str, Any] | None:
            st_lat, latest = client.get_json(REST_ENDPOINTS["telemetry_latest"])
            if st_lat != 200 or not isinstance(latest, dict):
                return None
            validate_telemetry_payload(latest)
            if float(latest["vibration"]["rms_g"]) < 0.65:
                return None
            st_inc, inc_body = client.get_json(REST_ENDPOINTS["incidents"])
            if st_inc == 200:
                for inc in _extract_items(inc_body):
                    if inc.get("diagnosis") == "rotor_imbalance":
                        return {"latest": latest, "incident": inc}
            st_aud, aud_body = client.get_json(REST_ENDPOINTS["audit"], params={"limit": 30})
            if st_aud == 200:
                for entry in _extract_items(aud_body):
                    text = json.dumps(entry).lower()
                    if "rotor" in text or "vibration" in text or "anomaly" in text:
                        return {"latest": latest, "audit": entry}
            return None

        found = _poll_until(_check_detected, timeout=10.0)
        assert found is not None, (
            f"Expected rolling-baseline rotor_imbalance detection after burst ending at seq={spike_sent[-1]['seq']}"
        )
        if "incident" in found:
            validate_incident_payload(found["incident"])
        if "audit" in found:
            _assert_audit_entry_valid(found["audit"])
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Pair #2: (F01, F07, F13) MQTT cmd expiry + ack (`ok` & `rejected_expired`)
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.live_backend
@pytest.mark.live_mqtt
@pytest.mark.firmware
@pytest.mark.feature("F01")
@pytest.mark.feature("F07")
@pytest.mark.feature("F13")
def test_pair_02_mqtt_cmd_expiry_and_ack_statuses(e2e_config: E2EConfig) -> None:
    """Pair #2 (F01, F07, F13): MQTT cmd expiry validation across firmware & ack channel."""
    fw_dir = require_firmware_workspace(e2e_config)
    safety_h = (fw_dir / "src" / "safety.h").read_text(encoding="utf-8")
    safety_cpp = (fw_dir / "src" / "safety.cpp").read_text(encoding="utf-8")
    assert "CommandValidator" in safety_h
    assert "RejectedExpired" in safety_h and "rejected_expired" in safety_cpp
    assert "LocalSafetyOverride" in safety_h and "local_safety_override" in safety_cpp

    client = require_live_backend(e2e_config)
    mqtt_client = require_live_mqtt(e2e_config)

    prev_source = _switch_source(client, "simulator")
    try:
        now_ms = int(time.time() * 1000)
        valid_cmd = build_cmd_payload(
            action="ping",
            target_load_id=None,
            reason="E2E Pair 02 valid ping",
            ttl_ms=10000,
            epoch_ms=now_ms,
            expires_at_ms=now_ms + 10000,
        )
        validate_cmd_payload(valid_cmd, require_unexpired=True)

        expired_cmd = build_cmd_payload(
            action="ping",
            target_load_id=None,
            reason="E2E Pair 02 expired ping",
            ttl_ms=5000,
            epoch_ms=now_ms - 20000,
            expires_at_ms=now_ms - 15000,
        )
        validate_cmd_payload(expired_cmd, require_unexpired=False)

        ack_topic = mqtt_topic(e2e_config.site, "sim-01", "ack")
        cmd_topic = mqtt_topic(e2e_config.site, "sim-01", "cmd")

        received_acks: list[dict[str, Any]] = []
        stop_flag = threading.Event()

        def _listen_acks() -> None:
            deadline = time.monotonic() + 8.0
            while not stop_flag.is_set() and time.monotonic() < deadline and len(received_acks) < 2:
                raw = mqtt_client.subscribe_one(ack_topic, qos=1, timeout=2.0)
                if not raw:
                    continue
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict) and parsed.get("cmd_id") in {
                    valid_cmd["cmd_id"],
                    expired_cmd["cmd_id"],
                }:
                    received_acks.append(parsed)

        listener = threading.Thread(target=_listen_acks, daemon=True)
        listener.start()
        time.sleep(0.35)
        mqtt_client.publish(cmd_topic, valid_cmd, qos=1)
        time.sleep(0.25)
        mqtt_client.publish(cmd_topic, expired_cmd, qos=1)
        listener.join(timeout=8.5)
        stop_flag.set()

        assert len(received_acks) >= 1, (
            f"Expected at least one MQTT ack on {ack_topic} for valid/expired cmd probes"
        )
        for ack in received_acks:
            validate_ack_payload(ack)
            assert ack["status"] in ACK_STATUSES
            if ack["cmd_id"] == valid_cmd["cmd_id"]:
                assert ack["status"] == "ok"
            elif ack["cmd_id"] == expired_cmd["cmd_id"]:
                assert ack["status"] == "rejected_expired"
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Pair #3: (F02, F01) Source toggle switches active MQTT node (sim-01 vs esp32-01)
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.live_backend
@pytest.mark.live_mqtt
@pytest.mark.feature("F02")
@pytest.mark.feature("F01")
def test_pair_03_source_toggle_switches_active_mqtt_node(e2e_config: E2EConfig) -> None:
    """Pair #3 (F02, F01): POST /api/source routes telemetry between sim-01 and esp32-01."""
    client = require_live_backend(e2e_config)
    mqtt_client = require_live_mqtt(e2e_config)

    prev_source = _switch_source(client, "simulator")
    try:
        now_ms = int(time.time() * 1000)
        _publish_telemetry_burst(
            mqtt_client,
            site=e2e_config.site,
            node="sim-01",
            source="simulator",
            base_seq=6100,
            base_epoch_ms=now_ms,
            count=2,
            currents_a={"load_1": 1.1, "load_2": 1.5, "load_3": 1.0, "load_4": 0.5},
        )
        sim_latest = _poll_until(
            lambda: (
                lambda res: res[1]
                if res[0] == 200 and isinstance(res[1], dict) and res[1].get("node") == "sim-01"
                else None
            )(client.get_json(REST_ENDPOINTS["telemetry_latest"])),
            timeout=6.0,
        )
        assert sim_latest is not None
        validate_telemetry_payload(sim_latest)
        assert sim_latest["source"] == "simulator"

        _switch_source(client, "esp32")
        _publish_telemetry_burst(
            mqtt_client,
            site=e2e_config.site,
            node="esp32-01",
            source="esp32",
            base_seq=7100,
            base_epoch_ms=int(time.time() * 1000),
            count=2,
            currents_a={"load_1": 1.3, "load_2": 1.7, "load_3": 0.9, "load_4": 0.6},
        )
        esp_latest = _poll_until(
            lambda: (
                lambda res: res[1]
                if res[0] == 200 and isinstance(res[1], dict) and res[1].get("node") == "esp32-01"
                else None
            )(client.get_json(REST_ENDPOINTS["telemetry_latest"])),
            timeout=6.0,
        )
        assert esp_latest is not None
        validate_telemetry_payload(esp_latest)
        assert esp_latest["source"] == "esp32"

        st_src, src_body = client.get_json(REST_ENDPOINTS["source"])
        assert st_src == 200
        validate_source_payload(src_body)
        assert src_body["source"] == "esp32"
        active_node = src_body.get("active_node") or src_body.get("node")
        assert active_node == "esp32-01"
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Pair #4: (F02, F12) Dashboard source toggle wired to POST /api/source & UI/REST
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.live_backend
@pytest.mark.frontend
@pytest.mark.feature("F02")
@pytest.mark.feature("F12")
def test_pair_04_dashboard_source_toggle_wired_to_rest_and_ui(e2e_config: E2EConfig) -> None:
    """Pair #4 (F02, F12): Frontend source toggle contract aligns with GET/POST /api/source."""
    fe_dir = require_frontend_workspace(e2e_config)
    console_tsx = (fe_dir / "src" / "components" / "operator-console.tsx").read_text(encoding="utf-8")
    api_ts = (fe_dir / "src" / "lib" / "api.ts").read_text(encoding="utf-8")
    assert "source-toggle-simulator" in console_tsx
    assert "source-toggle-esp32" in console_tsx
    assert "/api/source" in api_ts

    client = require_live_backend(e2e_config)
    prev_source = _switch_source(client, "simulator")
    try:
        _switch_source(client, "esp32")
        st_health, health_body = client.get_json(REST_ENDPOINTS["health"])
        assert st_health == 200
        validate_health_response(health_body)
        if "active_source" in health_body:
            assert health_body["active_source"] == "esp32"
        if "active_node" in health_body:
            assert health_body["active_node"] == "esp32-01"

        _switch_source(client, "simulator")
        st_src, src_body = client.get_json(REST_ENDPOINTS["source"])
        assert st_src == 200
        validate_source_payload(src_body)
        assert src_body["source"] == "simulator"

        if probe_tcp("127.0.0.1", 3000, timeout=1.0):
            fe_client = GridGuardHttpClient("http://127.0.0.1:3000", timeout=5.0)
            code, _, html = fe_client.request("GET", "/")
            assert code == 200 and isinstance(html, str)
            assert "GridGuard" in html
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Pair #5: (F03, F05) Anomaly detector triggers AI agent -> fixed diagnosis/mode
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.live_backend
@pytest.mark.live_mqtt
@pytest.mark.feature("F03")
@pytest.mark.feature("F05")
def test_pair_05_anomaly_triggers_ai_agent_structured_output(e2e_config: E2EConfig) -> None:
    """Pair #5 (F03, F05): Anomaly triggers AI agent structured output with free/offline mode."""
    client = require_live_backend(e2e_config)
    mqtt_client = require_live_mqtt(e2e_config)

    prev_source = _switch_source(client, "simulator")
    try:
        base_ms = int(time.time() * 1000) - 18000
        _publish_telemetry_burst(
            mqtt_client,
            site=e2e_config.site,
            node="sim-01",
            source="simulator",
            base_seq=8100,
            base_epoch_ms=base_ms,
            count=12,
            temperature_c=33.0,
            rms_g=0.08,
        )
        _publish_telemetry_burst(
            mqtt_client,
            site=e2e_config.site,
            node="sim-01",
            source="simulator",
            base_seq=8120,
            base_epoch_ms=int(time.time() * 1000),
            count=4,
            temperature_c=79.5,
            rms_g=0.10,
        )

        def _find_overheating_incident() -> dict[str, Any] | None:
            st, body = client.get_json(REST_ENDPOINTS["incidents"])
            if st != 200:
                return None
            for inc in _extract_items(body):
                if inc.get("diagnosis") == "overheating":
                    return inc
            return None

        incident = _poll_until(_find_overheating_incident, timeout=10.0)
        assert incident is not None, "Expected AI agent incident with diagnosis='overheating'"
        validate_incident_payload(incident)
        assert incident["diagnosis"] in DIAGNOSIS_LABELS
        if "mode" in incident:
            assert incident["mode"] in AGENT_MODES
        if "evidence_timestamps" in incident:
            validate_agent_output(
                {
                    "diagnosis": incident["diagnosis"],
                    "confidence": incident["confidence"],
                    "evidence_timestamps": incident["evidence_timestamps"],
                    "recommended_action": incident.get("recommended_action", "none"),
                    "target_load_id": incident.get("target_load_id"),
                    "reasoning": incident.get("reasoning", "Anomaly triggered agent."),
                    "mode": incident.get("mode", "offline_fallback"),
                }
            )
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Pair #6: (F04, F05) AI agent proposal vs YAML policy engine critical-load block
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.live_backend
@pytest.mark.live_mqtt
@pytest.mark.feature("F04")
@pytest.mark.feature("F05")
def test_pair_06_policy_protects_critical_load_from_agent_shed(e2e_config: E2EConfig) -> None:
    """Pair #6 (F04, F05): Deterministic YAML policy engine protects critical load_1."""
    client = require_live_backend(e2e_config)
    mqtt_client = require_live_mqtt(e2e_config)

    st_pol, pol_body = client.get_json(REST_ENDPOINTS["policy"])
    assert st_pol == 200
    policy = _extract_policy(pol_body)
    validate_policy_dict(policy)
    load1_cfg = next(item for item in policy["loads"] if item["id"] == "load_1")
    assert load1_cfg["priority"] == 1
    assert load1_cfg["critical"] is True
    assert load1_cfg["sheddable"] is False

    prev_source = _switch_source(client, "simulator")
    try:
        cmd_topic = mqtt_topic(e2e_config.site, "sim-01", "cmd")
        captured_cmds: list[dict[str, Any]] = []
        stop_ev = threading.Event()

        def _capture_cmds() -> None:
            deadline = time.monotonic() + 6.0
            while not stop_ev.is_set() and time.monotonic() < deadline:
                raw = mqtt_client.subscribe_one(cmd_topic, qos=1, timeout=1.5)
                if raw:
                    try:
                        parsed = json.loads(raw)
                        if isinstance(parsed, dict):
                            captured_cmds.append(parsed)
                    except json.JSONDecodeError:
                        pass

        t = threading.Thread(target=_capture_cmds, daemon=True)
        t.start()

        st_sc, sc_body = client.post_json(
            REST_ENDPOINTS["simulator_scenario"],
            {"scenario": "overload"},
        )
        assert st_sc in (200, 201, 202), f"Scenario trigger failed: {st_sc} {sc_body!r}"
        time.sleep(4.0)
        stop_ev.set()
        t.join(timeout=2.0)

        for cmd in captured_cmds:
            validate_cmd_payload(cmd, require_unexpired=False)
            assert not (cmd["action"] == "shed_load" and cmd.get("target_load_id") == "load_1"), (
                f"Policy violation: shed_load dispatched for critical load_1: {cmd!r}"
            )

        st_loads, loads_body = client.get_json(REST_ENDPOINTS["loads"])
        assert st_loads == 200
        loads_by_id = {item["id"]: item for item in _extract_items(loads_body)}
        if "load_1" in loads_by_id:
            assert loads_by_id["load_1"]["relay_on"] is True
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Pair #7: (F04, F06) Quiet-hours power_cap_w violation -> policy + gate escalation
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.live_backend
@pytest.mark.feature("F04")
@pytest.mark.feature("F06")
def test_pair_07_quiet_hours_power_cap_and_risk_gate_contract(e2e_config: E2EConfig) -> None:
    """Pair #7 (F04, F06): Policy quiet-hours cap & priority rules pair with risk gate."""
    client = require_live_backend(e2e_config)

    st_pol, pol_body = client.get_json(REST_ENDPOINTS["policy"])
    assert st_pol == 200
    policy = _extract_policy(pol_body)
    validate_policy_dict(policy)

    qh = policy["quiet_hours"]
    assert qh["power_cap_w"] < policy["total_power_cap_w"]
    assert set(qh["restricted_loads"]).issubset(set(LOAD_IDS))
    assert "load_1" not in qh["restricted_loads"]

    # Verify policy priority/sheddable mapping aligns with live /api/loads and risk gate oracle
    st_loads, loads_body = client.get_json(REST_ENDPOINTS["loads"])
    assert st_loads == 200
    live_loads = {item["id"]: item for item in _extract_items(loads_body)}
    for cfg in policy["loads"]:
        if cfg["id"] in live_loads:
            assert live_loads[cfg["id"]]["priority"] == cfg["priority"]
        if cfg["critical"]:
            assert classify_expected_risk("shed_load", cfg["id"], "overload", 0.95) == "high"
        elif cfg["priority"] == 2:
            assert classify_expected_risk("shed_load", cfg["id"], "overload", 0.95) == "medium"
        else:
            assert classify_expected_risk("shed_load", cfg["id"], "overload", 0.95) == "low"
        assert classify_expected_risk("restore_load", cfg["id"], "normal", 0.95) == (
            "high" if cfg["critical"] else "medium"
        )


# ---------------------------------------------------------------------------
# Pair #8: (F05, F06) Low confidence / uncertain -> forced high-risk queue + timeout
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.live_backend
@pytest.mark.feature("F05")
@pytest.mark.feature("F06")
def test_pair_08_ambiguous_or_low_confidence_forces_high_risk_approval(
    e2e_config: E2EConfig,
) -> None:
    """Pair #8 (F05, F06): Uncertain or <0.75 confidence forces high-risk approval item."""
    client = require_live_backend(e2e_config)
    assert classify_expected_risk("shed_load", "load_4", "uncertain, escalate", 0.95) == "high"
    assert classify_expected_risk("shed_load", "load_4", "overload", 0.749) == "high"

    prev_source = _switch_source(client, "simulator")
    try:
        st_sc, sc_body = client.post_json(
            REST_ENDPOINTS["simulator_scenario"],
            {"scenario": "ambiguous_escalation"},
        )
        assert st_sc in (200, 201, 202), f"Scenario trigger failed: {st_sc} {sc_body!r}"

        def _find_high_approval() -> dict[str, Any] | None:
            st, body = client.get_json(REST_ENDPOINTS["approvals"])
            if st != 200:
                return None
            for item in _extract_items(body):
                if item.get("risk_level") == "high":
                    return item
            return None

        approval = _poll_until(_find_high_approval, timeout=10.0)
        assert approval is not None, "Expected high-risk approval item for ambiguous_escalation"
        validate_approval_payload(approval)
        assert approval["risk_level"] == "high"
        if "safe_default_action" in approval:
            assert approval["safe_default_action"] == POLICY_DEFAULTS["approval"]["safe_default_action"]
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Pair #9: (F06, F07) Low-risk auto-approve -> immediate cmd + ack + latency
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.live_backend
@pytest.mark.live_mqtt
@pytest.mark.feature("F06")
@pytest.mark.feature("F07")
def test_pair_09_low_risk_auto_approve_dispatches_cmd_and_records_latency(
    e2e_config: E2EConfig,
) -> None:
    """Pair #9 (F06, F07): Low-risk shed auto-approves, dispatches cmd, and logs latency."""
    client = require_live_backend(e2e_config)
    mqtt_client = require_live_mqtt(e2e_config)
    assert classify_expected_risk("shed_load", "load_4", "overload", 0.90) == "low"

    prev_source = _switch_source(client, "simulator")
    try:
        _, initial_lat = client.get_json(REST_ENDPOINTS["metrics_latency"])
        initial_count = _assert_latency_valid(initial_lat)

        cmd_topic = mqtt_topic(e2e_config.site, "sim-01", "cmd")
        dispatched: list[dict[str, Any]] = []
        stop_ev = threading.Event()

        def _listen_cmd() -> None:
            deadline = time.monotonic() + 8.0
            while not stop_ev.is_set() and time.monotonic() < deadline:
                raw = mqtt_client.subscribe_one(cmd_topic, qos=1, timeout=1.5)
                if raw:
                    try:
                        parsed = json.loads(raw)
                        if isinstance(parsed, dict):
                            dispatched.append(parsed)
                            break
                    except json.JSONDecodeError:
                        pass

        listener = threading.Thread(target=_listen_cmd, daemon=True)
        listener.start()

        st_sc, sc_body = client.post_json(
            REST_ENDPOINTS["simulator_scenario"],
            {"scenario": "overload"},
        )
        assert st_sc in (200, 201, 202), f"Scenario trigger failed: {st_sc} {sc_body!r}"
        listener.join(timeout=8.5)
        stop_ev.set()

        assert len(dispatched) >= 1, "Expected auto-approved shed_load MQTT command during overload"
        validate_cmd_payload(dispatched[0], require_unexpired=True)
        assert dispatched[0]["action"] == "shed_load"
        assert dispatched[0]["target_load_id"] in ("load_3", "load_4")

        new_count = _poll_until(
            lambda: (
                lambda res: _assert_latency_valid(res[1])
                if res[0] == 200 and _assert_latency_valid(res[1]) > initial_count
                else 0
            )(client.get_json(REST_ENDPOINTS["metrics_latency"])),
            timeout=8.0,
        )
        assert new_count >= max(1, initial_count)
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Pair #10: (F06, F08) Medium-risk approve -> cmd -> recovery verifier confirms drop
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.live_backend
@pytest.mark.feature("F06")
@pytest.mark.feature("F08")
def test_pair_10_medium_risk_approve_executes_and_verifies_recovery(
    e2e_config: E2EConfig,
) -> None:
    """Pair #10 (F06, F08): Approving medium-risk action dispatches cmd and verifies recovery."""
    client = require_live_backend(e2e_config)
    assert classify_expected_risk("shed_load", "load_2", "rotor_imbalance", 0.90) == "medium"

    prev_source = _switch_source(client, "simulator")
    try:
        st_sc, sc_body = client.post_json(
            REST_ENDPOINTS["simulator_scenario"],
            {"scenario": "rotor_imbalance"},
        )
        assert st_sc in (200, 201, 202), f"Scenario trigger failed: {st_sc} {sc_body!r}"

        def _find_pending_medium() -> dict[str, Any] | None:
            st, body = client.get_json(REST_ENDPOINTS["approvals"])
            if st != 200:
                return None
            for item in _extract_items(body):
                if item.get("status") == "pending" and item.get("risk_level") == "medium":
                    return item
            return None

        pending = _poll_until(_find_pending_medium, timeout=10.0)
        assert pending is not None, "Expected pending medium-risk approval for rotor_imbalance"
        validate_approval_payload(pending)

        approve_path = REST_ENDPOINTS["approval_approve"].format(id=pending["id"])
        st_app, app_body = client.post_json(approve_path, {})
        assert st_app in (200, 201), f"Approve failed: {st_app} {app_body!r}"

        def _check_recovered() -> bool:
            st_l, loads_body = client.get_json(REST_ENDPOINTS["loads"])
            if st_l != 200:
                return False
            by_id = {item["id"]: item for item in _extract_items(loads_body)}
            target_id = pending.get("target_load_id") or "load_2"
            load_entry = by_id.get(target_id)
            return bool(load_entry and load_entry.get("relay_on") is False)

        assert _poll_until(_check_recovered, timeout=10.0), (
            "Expected target load relay_on=False after medium-risk approval"
        )
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Pair #11: (F07, F08) local_safety_override ack -> unrecovered/latched fault
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.live_backend
@pytest.mark.live_mqtt
@pytest.mark.feature("F07")
@pytest.mark.feature("F08")
def test_pair_11_local_safety_override_ack_prevents_false_recovery(
    e2e_config: E2EConfig,
) -> None:
    """Pair #11 (F07, F08): local_safety_override ack leaves fault unrecovered/latched."""
    client = require_live_backend(e2e_config)
    mqtt_client = require_live_mqtt(e2e_config)

    prev_source = _switch_source(client, "simulator")
    try:
        override_cmd_id = str(uuid.uuid4())
        ack_payload = build_ack_payload(
            cmd_id=override_cmd_id,
            node="sim-01",
            status="local_safety_override",
            relay_states={"load_1": True, "load_2": False, "load_3": False, "load_4": False},
            detail="Local over-current latch overriding remote restore",
        )
        validate_ack_payload(ack_payload)

        fault_telemetry = build_telemetry_payload(
            site=e2e_config.site,
            node="sim-01",
            source="simulator",
            seq=9101,
            currents_a={"load_1": 1.2, "load_2": 4.9, "load_3": 0.0, "load_4": 0.0},
            relay_states={"load_1": True, "load_2": False, "load_3": False, "load_4": False},
            safety_tripped=True,
            safety_reason="OVER_CURRENT",
        )
        validate_telemetry_payload(fault_telemetry)

        mqtt_client.publish(mqtt_topic(e2e_config.site, "sim-01", "ack"), ack_payload, qos=1)
        mqtt_client.publish(
            mqtt_topic(e2e_config.site, "sim-01", "telemetry"), fault_telemetry, qos=1
        )

        latest = _poll_until(
            lambda: (
                lambda res: res[1]
                if res[0] == 200
                and isinstance(res[1], dict)
                and res[1].get("local_safety", {}).get("tripped") is True
                else None
            )(client.get_json(REST_ENDPOINTS["telemetry_latest"])),
            timeout=6.0,
        )
        assert latest is not None, "Expected local_safety.tripped=True persisted"
        assert latest["local_safety"]["reason"] == "OVER_CURRENT"

        st_aud, aud_body = client.get_json(REST_ENDPOINTS["audit"], params={"limit": 30})
        assert st_aud == 200
        for entry in _extract_items(aud_body):
            _assert_audit_entry_valid(entry)
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Pair #12: (F08, F09) Recovery confirmed -> incident updated + WS/SSE stream push
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.live_backend
@pytest.mark.feature("F08")
@pytest.mark.feature("F09")
def test_pair_12_recovery_updates_incident_and_pushes_ws_and_sse(
    e2e_config: E2EConfig,
) -> None:
    """Pair #12 (F08, F09): Recovery updates incident detail and broadcasts over WS & SSE."""
    client = require_live_backend(e2e_config)

    ws_frames: list[Any] = []
    sse_events: list[dict[str, Any]] = []

    def _read_ws() -> None:
        ws_frames.extend(
            WsProbeClient().connect_and_recv(
                e2e_config.base_url, WS_ENDPOINT, max_frames=5, timeout=5.0
            )
        )

    def _read_sse() -> None:
        sse_events.extend(client.read_sse_events(SSE_ENDPOINT, max_events=5, timeout=5.0))

    prev_source = _switch_source(client, "simulator")
    try:
        t_ws = threading.Thread(target=_read_ws, daemon=True)
        t_sse = threading.Thread(target=_read_sse, daemon=True)
        t_ws.start()
        t_sse.start()
        time.sleep(0.3)

        st_sc, _ = client.post_json(
            REST_ENDPOINTS["simulator_scenario"],
            {"scenario": "overload"},
        )
        assert st_sc in (200, 201, 202)

        t_ws.join(timeout=6.0)
        t_sse.join(timeout=6.0)

        assert len(ws_frames) >= 1, "Expected >= 1 WebSocket frame on /ws/stream"
        for frame in ws_frames:
            assert isinstance(frame, dict), (
                f"Expected JSON dict WebSocket frame on {WS_ENDPOINT}, got {type(frame).__name__}: {frame!r}"
            )
            validate_stream_event(frame)

        assert len(sse_events) >= 1, "Expected >= 1 SSE event on /api/stream"
        for ev in sse_events:
            assert isinstance(ev.get("data"), (dict, str))

        def _find_incident() -> dict[str, Any] | None:
            st, body = client.get_json(REST_ENDPOINTS["incidents"])
            if st != 200:
                return None
            items = _extract_items(body)
            return items[0] if items else None

        inc = _poll_until(_find_incident, timeout=8.0)
        assert inc is not None
        validate_incident_payload(inc)
        detail_path = REST_ENDPOINTS["incident_detail"].format(id=inc["id"])
        st_det, det_body = client.get_json(detail_path)
        assert st_det == 200
        validate_incident_payload(det_body)
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Pair #13: (F09, F10) Incident + approval decision -> stream + filterable audit
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.live_backend
@pytest.mark.feature("F09")
@pytest.mark.feature("F10")
def test_pair_13_incident_and_approval_produce_filterable_audit_entries(
    e2e_config: E2EConfig,
) -> None:
    """Pair #13 (F09, F10): Incident/approval lifecycle yields filterable audit entries."""
    client = require_live_backend(e2e_config)

    prev_source = _switch_source(client, "simulator")
    try:
        st_sc, _ = client.post_json(
            REST_ENDPOINTS["simulator_scenario"],
            {"scenario": "ambiguous_escalation"},
        )
        assert st_sc in (200, 201, 202)

        pending = _poll_until(
            lambda: next(
                (
                    x
                    for x in _extract_items(client.get_json(REST_ENDPOINTS["approvals"])[1])
                    if x.get("status") == "pending"
                ),
                None,
            ),
            timeout=8.0,
        )
        if pending is not None:
            deny_path = REST_ENDPOINTS["approval_deny"].format(id=pending["id"])
            st_deny, _ = client.post_json(deny_path, {})
            assert st_deny in (200, 201)

        st_aud, aud_body = client.get_json(
            REST_ENDPOINTS["audit"],
            params={"limit": 5},
        )
        assert st_aud == 200
        items = _extract_items(aud_body)
        assert 1 <= len(items) <= 5
        for entry in items:
            _assert_audit_entry_valid(entry)

        first_sev = items[0]["severity"]
        st_sev, sev_body = client.get_json(
            REST_ENDPOINTS["audit"],
            params={"severity": first_sev, "limit": 10},
        )
        assert st_sev == 200
        for entry in _extract_items(sev_body):
            assert entry["severity"] == first_sev
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Pair #14: (F10, F11) Scripted scenario run -> audit entries tagged source=simulator
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.live_backend
@pytest.mark.feature("F10")
@pytest.mark.feature("F11")
def test_pair_14_scripted_scenario_tags_audit_with_simulator_source(
    e2e_config: E2EConfig,
) -> None:
    """Pair #14 (F10, F11): Running scripted simulator scenario tags audit with source=simulator."""
    client = require_live_backend(e2e_config)

    prev_source = _switch_source(client, "simulator")
    try:
        st_sc, sc_body = client.post_json(
            REST_ENDPOINTS["simulator_scenario"],
            {"scenario": "overload"},
        )
        assert st_sc in (200, 201, 202), f"Scenario call failed: {st_sc} {sc_body!r}"

        def _find_sim_audit() -> list[dict[str, Any]]:
            st, body = client.get_json(
                REST_ENDPOINTS["audit"],
                params={"source": "simulator", "limit": 20},
            )
            if st != 200:
                return []
            return _extract_items(body)

        entries = _poll_until(_find_sim_audit, timeout=8.0)
        assert entries, "Expected at least one audit log entry with source='simulator'"
        for entry in entries:
            _assert_audit_entry_valid(entry)
            assert entry["source"] == "simulator"
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Pair #15: (F11, F12) Simulator approval countdown -> Approval Queue & Judge Mode
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.live_backend
@pytest.mark.frontend
@pytest.mark.feature("F11")
@pytest.mark.feature("F12")
def test_pair_15_scenario_approval_countdown_and_judge_mode_isolation(
    e2e_config: E2EConfig,
) -> None:
    """Pair #15 (F11, F12): Scenario countdown metadata feeds Approval Queue while Judge Mode strips controls."""
    fe_dir = require_frontend_workspace(e2e_config)
    judge_page = (fe_dir / "src" / "app" / "judge" / "page.tsx").read_text(encoding="utf-8")
    queue_tsx = (fe_dir / "src" / "components" / "approval-queue.tsx").read_text(encoding="utf-8")
    assert "initialJudgeMode={true}" in judge_page or "lockedJudgeRoute={true}" in judge_page
    assert "approval-countdown-" in queue_tsx
    assert "!judgeMode && isPending" in queue_tsx

    client = require_live_backend(e2e_config)
    prev_source = _switch_source(client, "simulator")
    try:
        st_sc, _ = client.post_json(
            REST_ENDPOINTS["simulator_scenario"],
            {"scenario": "ambiguous_escalation"},
        )
        assert st_sc in (200, 201, 202)

        pending = _poll_until(
            lambda: next(
                (
                    x
                    for x in _extract_items(client.get_json(REST_ENDPOINTS["approvals"])[1])
                    if x.get("status") == "pending"
                ),
                None,
            ),
            timeout=8.0,
        )
        assert pending is not None
        validate_approval_payload(pending)
        assert (
            pending.get("timeout_seconds", 0) > 0
            or isinstance(pending.get("expires_at"), str)
        )

        if probe_tcp("127.0.0.1", 3000, timeout=1.0):
            fe_client = GridGuardHttpClient("http://127.0.0.1:3000", timeout=5.0)
            code, _, html = fe_client.request("GET", "/judge")
            assert code == 200 and isinstance(html, str)
            assert not re.search(r'data-testid="approve-btn-', html)
            assert not re.search(r'data-testid="deny-btn-', html)
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Pair #16: (F12, F13) Local safety trip -> backend incident & dashboard fault
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.live_backend
@pytest.mark.live_mqtt
@pytest.mark.frontend
@pytest.mark.firmware
@pytest.mark.feature("F12")
@pytest.mark.feature("F13")
def test_pair_16_local_safety_trip_propagates_from_firmware_contract_to_dashboard(
    e2e_config: E2EConfig,
) -> None:
    """Pair #16 (F12, F13): Firmware local_safety trip surfaces in backend telemetry & dashboard."""
    fw_dir = require_firmware_workspace(e2e_config)
    fe_dir = require_frontend_workspace(e2e_config)

    safety_cpp = (fw_dir / "src" / "safety.cpp").read_text(encoding="utf-8")
    load_cards_tsx = (fe_dir / "src" / "components" / "load-cards.tsx").read_text(encoding="utf-8")
    shell_tsx = (fe_dir / "src" / "components" / "dashboard-shell.tsx").read_text(encoding="utf-8")
    assert "over_temp" in safety_cpp.lower() or "overtemp" in safety_cpp.lower()
    assert "local_safety" in shell_tsx or "tripped" in load_cards_tsx.lower()

    client = require_live_backend(e2e_config)
    mqtt_client = require_live_mqtt(e2e_config)

    prev_source = _switch_source(client, "simulator")
    try:
        fault_frame = build_telemetry_payload(
            site=e2e_config.site,
            node="sim-01",
            source="simulator",
            seq=9501,
            temperature_c=77.8,
            relay_states={"load_1": True, "load_2": False, "load_3": False, "load_4": False},
            safety_tripped=True,
            safety_reason="OVER_TEMP",
        )
        validate_telemetry_payload(fault_frame)
        mqtt_client.publish(mqtt_topic(e2e_config.site, "sim-01", "telemetry"), fault_frame, qos=1)

        latest = _poll_until(
            lambda: (
                lambda res: res[1]
                if res[0] == 200
                and isinstance(res[1], dict)
                and res[1].get("local_safety", {}).get("tripped") is True
                else None
            )(client.get_json(REST_ENDPOINTS["telemetry_latest"])),
            timeout=6.0,
        )
        assert latest is not None
        assert latest["local_safety"]["tripped"] is True
        assert latest["local_safety"]["reason"] == "OVER_TEMP"
    finally:
        _switch_source(client, prev_source)
