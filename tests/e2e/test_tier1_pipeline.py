"""Tier 1 isolated feature coverage tests for GridGuard pipeline (F01-F04)."""

from __future__ import annotations

import json
import threading
import time
import uuid
from typing import Any

import pytest

from tests.e2e.harness import (
    ACK_STATUSES,
    CMD_ACTIONS,
    DIAGNOSIS_LABELS,
    LOAD_IDS,
    LOADS,
    NODES,
    POLICY_DEFAULTS,
    REST_ENDPOINTS,
    SENSOR_SPECS,
    SITE,
    SOURCES,
    E2EConfig,
    GridGuardHttpClient,
    MqttProbeClient,
    build_ack_payload,
    build_cmd_payload,
    build_status_payload,
    build_telemetry_payload,
    mqtt_topic,
    optional_import,
    require_backend_artifact,
    validate_ack_payload,
    validate_cmd_payload,
    validate_incident_payload,
    validate_policy_dict,
    validate_source_payload,
    validate_status_payload,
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
        for key in ("items", "data", "entries", "results", "loads", "incidents"):
            candidate = payload.get(key)
            if isinstance(candidate, list):
                return candidate
    raise AssertionError(f"Expected list or list-envelope payload, got {type(payload).__name__}")


def _unwrap_policy(payload: Any) -> dict[str, Any]:
    if isinstance(payload, dict) and isinstance(payload.get("policy"), dict):
        return payload["policy"]
    assert isinstance(payload, dict), f"Expected dict policy payload, got {type(payload).__name__}"
    return payload


def _parse_env_file(text: str) -> dict[str, str]:
    env: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        env[key.strip()] = val.strip()
    return env


def _load_policy_yaml(e2e_config: E2EConfig) -> dict[str, Any]:
    policy_path = require_backend_artifact(e2e_config, "config/policy.yaml")
    yaml_mod = optional_import("yaml")
    if yaml_mod is None:
        _gate_fail_or_skip(e2e_config, "PyYAML unavailable in test environment to parse config/policy.yaml")
    loaded = yaml_mod.safe_load(policy_path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), "config/policy.yaml must parse to a YAML mapping"
    return loaded


def _publish_and_receive(
    mqtt_client: MqttProbeClient,
    topic: str,
    payload: dict[str, Any],
    *,
    qos: int = 1,
    timeout: float = 5.0,
) -> dict[str, Any]:
    received: dict[str, Any] = {}
    errors: list[BaseException] = []

    def _subscriber() -> None:
        try:
            raw = mqtt_client.subscribe_one(topic, qos=qos, timeout=timeout)
            received["raw"] = raw
        except BaseException as exc:  # pragma: no cover - surfaced by assertion
            errors.append(exc)

    thread = threading.Thread(target=_subscriber, daemon=True)
    thread.start()
    time.sleep(0.3)
    mqtt_client.publish(topic, payload, qos=qos, retain=False, timeout=timeout)
    thread.join(timeout=timeout + 1.0)
    assert not errors, f"MQTT subscriber error on {topic}: {errors!r}"
    raw = received.get("raw")
    assert raw is not None, f"Timed out waiting for MQTT message on {topic}"
    parsed = json.loads(raw)
    assert isinstance(parsed, dict), f"Expected JSON object on {topic}, got {type(parsed).__name__}"
    return parsed


# ---------------------------------------------------------------------------
# F01: MQTT Contracts & Schemas (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F01")
def test_f01_telemetry_schema_and_load_identity_contract() -> None:
    """Verify canonical telemetry schema, load IDs, priorities, and power sum for both nodes."""
    for source, node in zip(SOURCES, NODES, strict=True):
        payload = build_telemetry_payload(
            site=SITE,
            node=node,
            source=source,
            seq=42,
            bus_voltage_v=12.0,
        )
        validate_telemetry_payload(payload)
        assert mqtt_topic(SITE, node, "telemetry") == f"gridguard/{SITE}/{node}/telemetry"
        assert payload["vibration"]["sample_rate_hz"] == SENSOR_SPECS["mpu6050"]["sample_rate_hz"]
        computed_total = round(sum(item["power_w"] for item in payload["loads"]), 3)
        assert abs(payload["total_power_w"] - computed_total) <= 0.01
        for item in payload["loads"]:
            assert item["priority"] == LOADS[item["id"]]["priority"]


@pytest.mark.tier1
@pytest.mark.feature("F01")
def test_f01_status_lwt_online_and_offline_contracts() -> None:
    """Verify MQTT status online and LWT offline contracts for simulator and ESP32 nodes."""
    for node in NODES:
        assert mqtt_topic(SITE, node, "status") == f"gridguard/{SITE}/{node}/status"
        online_msg = build_status_payload(node=node, online=True, firmware_version="1.0.0")
        offline_lwt = build_status_payload(node=node, online=False, ts=0)
        validate_status_payload(online_msg)
        validate_status_payload(offline_lwt)
        assert online_msg["status"] == "online"
        assert offline_lwt == {"node": node, "status": "offline", "ts": 0}


@pytest.mark.tier1
@pytest.mark.feature("F01")
def test_f01_cmd_and_ack_schema_contracts() -> None:
    """Verify canonical cmd actions and ack statuses validate with UUID correlation."""
    for action in CMD_ACTIONS:
        target = "load_4" if action in ("shed_load", "restore_load") else None
        cmd = build_cmd_payload(action=action, target_load_id=target, ttl_ms=10000)
        validate_cmd_payload(cmd, require_unexpired=True)
        assert cmd["expires_at_ms"] - cmd["epoch_ms"] == 10000
        assert mqtt_topic(SITE, "esp32-01", "cmd") == f"gridguard/{SITE}/esp32-01/cmd"

        for ack_status in ACK_STATUSES:
            ack = build_ack_payload(
                cmd_id=cmd["cmd_id"],
                node="esp32-01",
                status=ack_status,
                relay_states={"load_1": True, "load_2": True, "load_3": True, "load_4": False},
            )
            validate_ack_payload(ack)
            assert ack["cmd_id"] == cmd["cmd_id"]
            assert mqtt_topic(SITE, "esp32-01", "ack") == f"gridguard/{SITE}/esp32-01/ack"


@pytest.mark.tier1
@pytest.mark.feature("F01")
@pytest.mark.live_mqtt
def test_f01_live_mqtt_telemetry_publish_subscribe_roundtrip(
    live_mqtt: MqttProbeClient,
    e2e_config: E2EConfig,
) -> None:
    """Publish and receive canonical telemetry over live Mosquitto and validate schema."""
    topic = mqtt_topic(e2e_config.site, "sim-01", "telemetry")
    payload = build_telemetry_payload(
        site=e2e_config.site,
        node="sim-01",
        source="simulator",
        seq=int(time.time() * 10) % 100000,
    )
    received = _publish_and_receive(live_mqtt, topic, payload, qos=1, timeout=5.0)
    validate_telemetry_payload(received)
    assert received["site"] == e2e_config.site
    assert received["node"] == "sim-01"
    assert received["seq"] == payload["seq"]


@pytest.mark.tier1
@pytest.mark.feature("F01")
@pytest.mark.live_mqtt
def test_f01_live_mqtt_status_and_ack_roundtrip(
    live_mqtt: MqttProbeClient,
    e2e_config: E2EConfig,
) -> None:
    """Publish and receive canonical status and ack payloads over live Mosquitto."""
    status_topic = mqtt_topic(e2e_config.site, "esp32-01", "status")
    status_payload = build_status_payload(node="esp32-01", online=True, firmware_version="1.0.0")
    received_status = _publish_and_receive(live_mqtt, status_topic, status_payload, qos=1, timeout=5.0)
    validate_status_payload(received_status)

    ack_topic = mqtt_topic(e2e_config.site, "esp32-01", "ack")
    cmd_id = str(uuid.uuid4())
    ack_payload = build_ack_payload(cmd_id=cmd_id, node="esp32-01", status="ok")
    received_ack = _publish_and_receive(live_mqtt, ack_topic, ack_payload, qos=1, timeout=5.0)
    validate_ack_payload(received_ack)
    assert received_ack["cmd_id"] == cmd_id


# ---------------------------------------------------------------------------
# F02: Simulator vs ESP32 Source Toggle (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F02")
def test_f02_source_and_node_contract_mapping() -> None:
    """Verify canonical simulator/esp32 source and node contracts."""
    assert SOURCES == ("simulator", "esp32")
    assert NODES == ("sim-01", "esp32-01")
    assert REST_ENDPOINTS["source"] == "/api/source"
    validate_source_payload({"source": "simulator", "node": "sim-01"})
    validate_source_payload({"source": "esp32", "node": "esp32-01"})


@pytest.mark.tier1
@pytest.mark.feature("F02")
def test_f02_env_example_defines_default_source_and_nodes(e2e_config: E2EConfig) -> None:
    """Verify .env.example declares canonical MQTT site, simulator/ESP32 nodes, and default source."""
    env_path = require_backend_artifact(e2e_config, ".env.example")
    env = _parse_env_file(env_path.read_text(encoding="utf-8"))
    assert env.get("MQTT_SITE") == SITE
    assert env.get("MQTT_SIM_NODE") == "sim-01"
    assert env.get("MQTT_ESP32_NODE") == "esp32-01"
    assert env.get("DEFAULT_ACTIVE_SOURCE") in SOURCES


@pytest.mark.tier1
@pytest.mark.feature("F02")
@pytest.mark.live_backend
def test_f02_get_active_source_endpoint(live_backend: GridGuardHttpClient) -> None:
    """Verify GET /api/source returns HTTP 200 and a valid source payload."""
    status, body = live_backend.get_json(REST_ENDPOINTS["source"])
    assert status == 200, f"GET /api/source returned {status}: {body!r}"
    validate_source_payload(body)


@pytest.mark.tier1
@pytest.mark.feature("F02")
@pytest.mark.live_backend
def test_f02_toggle_source_simulator_to_esp32_and_back(live_backend: GridGuardHttpClient) -> None:
    """Verify POST /api/source switches active telemetry source between simulator and esp32."""
    get_status, initial = live_backend.get_json(REST_ENDPOINTS["source"])
    assert get_status == 200
    validate_source_payload(initial)
    initial_source = initial["source"]

    try:
        target = "esp32" if initial_source == "simulator" else "simulator"
        post_status, updated = live_backend.post_json(REST_ENDPOINTS["source"], {"source": target})
        assert post_status in (200, 201), f"POST /api/source returned {post_status}: {updated!r}"
        validate_source_payload(updated)
        assert updated["source"] == target

        verify_status, verified = live_backend.get_json(REST_ENDPOINTS["source"])
        assert verify_status == 200
        validate_source_payload(verified)
        assert verified["source"] == target
    finally:
        live_backend.post_json(REST_ENDPOINTS["source"], {"source": initial_source})


@pytest.mark.tier1
@pytest.mark.feature("F02")
@pytest.mark.live_backend
def test_f02_source_toggle_consistent_with_loads_and_latest_telemetry(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify /api/loads and /api/telemetry/latest respond coherently after selecting simulator."""
    get_status, initial = live_backend.get_json(REST_ENDPOINTS["source"])
    assert get_status == 200
    initial_source = initial["source"]
    try:
        set_status, set_body = live_backend.post_json(REST_ENDPOINTS["source"], {"source": "simulator"})
        assert set_status in (200, 201)
        validate_source_payload(set_body)

        loads_status, loads_body = live_backend.get_json(REST_ENDPOINTS["loads"])
        assert loads_status == 200
        loads_list = _unwrap_items(loads_body)
        assert len(loads_list) == len(LOAD_IDS)

        latest_status, latest_body = live_backend.get_json(REST_ENDPOINTS["telemetry_latest"])
        assert latest_status in (200, 204, 404)
        if latest_status == 200 and latest_body is not None:
            validate_telemetry_payload(latest_body)
    finally:
        live_backend.post_json(REST_ENDPOINTS["source"], {"source": initial_source})


# ---------------------------------------------------------------------------
# F03: Rolling-Baseline Anomaly Detection (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F03")
def test_f03_canonical_fault_labels_and_threshold_contract() -> None:
    """Verify at least 3 fault diagnosis labels plus dropout/network_loss and ordered thresholds."""
    fault_types = {"overload", "rotor_imbalance", "overheating", "sensor_dropout", "network_loss"}
    assert fault_types.issubset(set(DIAGNOSIS_LABELS))
    assert "normal" in DIAGNOSIS_LABELS
    assert "uncertain, escalate" in DIAGNOSIS_LABELS

    thresholds = POLICY_DEFAULTS["thresholds"]
    assert thresholds["temperature_warn_c"] < thresholds["temperature_critical_c"]
    assert thresholds["vibration_rms_warn_g"] < thresholds["vibration_rms_critical_g"]
    assert thresholds["sensor_dropout_timeout_s"] > 0
    assert thresholds["network_loss_timeout_s"] > 0


@pytest.mark.tier1
@pytest.mark.feature("F03")
def test_f03_telemetry_fault_signatures_valid_against_contract() -> None:
    """Verify normal, overload, rotor_imbalance, overheating, and dropout frames match schema."""
    normal = build_telemetry_payload(temperature_c=32.0, rms_g=0.07, peak_g=0.14)
    overload = build_telemetry_payload(
        currents_a={"load_1": 2.0, "load_2": 3.8, "load_3": 3.4, "load_4": 1.9},
    )
    imbalance = build_telemetry_payload(rms_g=0.82, peak_g=1.85, dominant_freq_hz=45.0)
    overheat = build_telemetry_payload(temperature_c=76.5)
    dropout = build_telemetry_payload(temperature_c=None, vibration_valid=False, rms_g=0.0, peak_g=0.0)

    for sample in (normal, overload, imbalance, overheat, dropout):
        validate_telemetry_payload(sample)

    assert normal["total_power_w"] < POLICY_DEFAULTS["total_power_cap_w"]
    assert overload["total_power_w"] > POLICY_DEFAULTS["total_power_cap_w"]
    assert imbalance["vibration"]["rms_g"] > POLICY_DEFAULTS["thresholds"]["vibration_rms_critical_g"]
    assert overheat["temperature_c"] >= POLICY_DEFAULTS["thresholds"]["temperature_critical_c"]
    assert dropout["temperature_c"] is None and dropout["vibration"]["valid"] is False


@pytest.mark.tier1
@pytest.mark.feature("F03")
@pytest.mark.live_backend
@pytest.mark.live_mqtt
def test_f03_live_backend_ingests_baseline_and_overload_burst(
    live_backend: GridGuardHttpClient,
    live_mqtt: MqttProbeClient,
    e2e_config: E2EConfig,
) -> None:
    """Publish nominal baseline then overload burst via MQTT and verify live backend ingestion."""
    _, initial_src = live_backend.get_json(REST_ENDPOINTS["source"])
    live_backend.post_json(REST_ENDPOINTS["source"], {"source": "simulator"})
    topic = mqtt_topic(e2e_config.site, "sim-01", "telemetry")
    base_ms = int(time.time() * 1000)

    try:
        for seq in range(1, 13):
            frame = build_telemetry_payload(
                site=e2e_config.site,
                node="sim-01",
                source="simulator",
                seq=9000 + seq,
                epoch_ms=base_ms + seq * 100,
                currents_a={"load_1": 1.0, "load_2": 2.0, "load_3": 1.5, "load_4": 0.8},
            )
            live_mqtt.publish(topic, frame, qos=1)

        overload_frame = build_telemetry_payload(
            site=e2e_config.site,
            node="sim-01",
            source="simulator",
            seq=9020,
            epoch_ms=base_ms + 1500,
            currents_a={"load_1": 2.1, "load_2": 3.8, "load_3": 3.3, "load_4": 1.9},
        )
        live_mqtt.publish(topic, overload_frame, qos=1)
        time.sleep(0.5)

        hist_status, hist_body = live_backend.get_json(
            REST_ENDPOINTS["telemetry_history"],
            params={"limit": 20},
        )
        assert hist_status == 200
        items = _unwrap_items(hist_body)
        assert len(items) >= 1
        validate_telemetry_payload(items[-1])
    finally:
        live_backend.post_json(REST_ENDPOINTS["source"], {"source": initial_src["source"]})


@pytest.mark.tier1
@pytest.mark.feature("F03")
@pytest.mark.live_backend
@pytest.mark.live_mqtt
def test_f03_live_backend_processes_rotor_imbalance_vibration_spike(
    live_backend: GridGuardHttpClient,
    live_mqtt: MqttProbeClient,
    e2e_config: E2EConfig,
) -> None:
    """Publish vibration spike above critical RMS threshold and verify telemetry/incident endpoints."""
    _, initial_src = live_backend.get_json(REST_ENDPOINTS["source"])
    live_backend.post_json(REST_ENDPOINTS["source"], {"source": "simulator"})
    topic = mqtt_topic(e2e_config.site, "sim-01", "telemetry")
    base_ms = int(time.time() * 1000)

    try:
        for seq in range(1, 11):
            live_mqtt.publish(
                topic,
                build_telemetry_payload(
                    site=e2e_config.site,
                    node="sim-01",
                    source="simulator",
                    seq=9100 + seq,
                    epoch_ms=base_ms + seq * 100,
                    rms_g=0.08,
                    peak_g=0.16,
                ),
                qos=1,
            )
        live_mqtt.publish(
            topic,
            build_telemetry_payload(
                site=e2e_config.site,
                node="sim-01",
                source="simulator",
                seq=9120,
                epoch_ms=base_ms + 1200,
                rms_g=0.88,
                peak_g=2.10,
                dominant_freq_hz=48.0,
            ),
            qos=1,
        )
        time.sleep(0.5)

        inc_status, inc_body = live_backend.get_json(REST_ENDPOINTS["incidents"])
        assert inc_status == 200
        for inc in _unwrap_items(inc_body):
            validate_incident_payload(inc)
    finally:
        live_backend.post_json(REST_ENDPOINTS["source"], {"source": initial_src["source"]})


@pytest.mark.tier1
@pytest.mark.feature("F03")
@pytest.mark.live_backend
@pytest.mark.live_mqtt
def test_f03_live_backend_processes_overheating_and_sensor_dropout(
    live_backend: GridGuardHttpClient,
    live_mqtt: MqttProbeClient,
    e2e_config: E2EConfig,
) -> None:
    """Publish overheating and sensor dropout frames and confirm backend stability and schema validity."""
    _, initial_src = live_backend.get_json(REST_ENDPOINTS["source"])
    live_backend.post_json(REST_ENDPOINTS["source"], {"source": "simulator"})
    topic = mqtt_topic(e2e_config.site, "sim-01", "telemetry")
    base_ms = int(time.time() * 1000)

    try:
        overheat = build_telemetry_payload(
            site=e2e_config.site,
            node="sim-01",
            source="simulator",
            seq=9201,
            epoch_ms=base_ms + 100,
            temperature_c=76.0,
        )
        dropout = build_telemetry_payload(
            site=e2e_config.site,
            node="sim-01",
            source="simulator",
            seq=9202,
            epoch_ms=base_ms + 200,
            temperature_c=None,
            vibration_valid=False,
            rms_g=0.0,
            peak_g=0.0,
        )
        live_mqtt.publish(topic, overheat, qos=1)
        live_mqtt.publish(topic, dropout, qos=1)
        time.sleep(0.5)

        latest_status, latest_body = live_backend.get_json(REST_ENDPOINTS["telemetry_latest"])
        assert latest_status == 200
        validate_telemetry_payload(latest_body)
    finally:
        live_backend.post_json(REST_ENDPOINTS["source"], {"source": initial_src["source"]})


# ---------------------------------------------------------------------------
# F04: Deterministic YAML Policy Enforcement (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F04")
def test_f04_policy_yaml_exists_and_matches_schema(e2e_config: E2EConfig) -> None:
    """Verify config/policy.yaml passes the strict frozen policy schema contract."""
    policy = _load_policy_yaml(e2e_config)
    validate_policy_dict(policy)
    assert policy["total_power_cap_w"] == POLICY_DEFAULTS["total_power_cap_w"]


@pytest.mark.tier1
@pytest.mark.feature("F04")
def test_f04_policy_load_shedding_priority_and_current_limits(e2e_config: E2EConfig) -> None:
    """Verify config/policy.yaml preserves canonical priorities, sheddability, and current limits."""
    policy = _load_policy_yaml(e2e_config)
    validate_policy_dict(policy)
    by_id = {entry["id"]: entry for entry in policy["loads"]}
    assert set(by_id.keys()) == set(LOAD_IDS)
    for lid, canonical in LOADS.items():
        cfg = by_id[lid]
        assert cfg["priority"] == canonical["priority"]
        assert cfg["critical"] is canonical["critical"]
        assert cfg["sheddable"] is canonical["sheddable"]
        assert cfg["max_current_a"] == canonical["max_current_a"]
    assert by_id["load_1"]["critical"] is True and by_id["load_1"]["sheddable"] is False


@pytest.mark.tier1
@pytest.mark.feature("F04")
def test_f04_policy_quiet_hours_and_approval_defaults(e2e_config: E2EConfig) -> None:
    """Verify config/policy.yaml quiet hours and approval safe-default parameters."""
    policy = _load_policy_yaml(e2e_config)
    qh = policy["quiet_hours"]
    assert isinstance(qh["enabled"], bool)
    assert qh["power_cap_w"] < policy["total_power_cap_w"]
    assert set(qh["restricted_loads"]).issubset(set(LOAD_IDS))
    assert "load_1" not in qh["restricted_loads"]
    assert policy["approval"]["timeout_seconds"] == POLICY_DEFAULTS["approval"]["timeout_seconds"]
    assert policy["approval"]["safe_default_action"] == POLICY_DEFAULTS["approval"]["safe_default_action"]


@pytest.mark.tier1
@pytest.mark.feature("F04")
@pytest.mark.live_backend
def test_f04_live_policy_endpoint_matches_contract(live_backend: GridGuardHttpClient) -> None:
    """Verify GET /api/policy returns HTTP 200 and passes validate_policy_dict."""
    status, body = live_backend.get_json(REST_ENDPOINTS["policy"])
    assert status == 200, f"GET /api/policy returned {status}: {body!r}"
    policy = _unwrap_policy(body)
    validate_policy_dict(policy)
    assert policy["total_power_cap_w"] == POLICY_DEFAULTS["total_power_cap_w"]


@pytest.mark.tier1
@pytest.mark.feature("F04")
@pytest.mark.live_backend
def test_f04_live_loads_endpoint_reflects_policy_priorities(live_backend: GridGuardHttpClient) -> None:
    """Verify GET /api/loads exposes all 4 canonical loads with matching priority ordering."""
    status, body = live_backend.get_json(REST_ENDPOINTS["loads"])
    assert status == 200, f"GET /api/loads returned {status}: {body!r}"
    items = _unwrap_items(body)
    assert len(items) == len(LOAD_IDS)
    by_id = {item["id"]: item for item in items}
    assert set(by_id.keys()) == set(LOAD_IDS)
    for lid, spec in LOADS.items():
        assert by_id[lid]["priority"] == spec["priority"]
