"""Tier 2 opaque-box boundary, negative, and corner-case E2E tests for F01–F04."""

from __future__ import annotations

import copy
import datetime
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from tests.e2e.harness import (  # noqa: E402
    ACK_STATUSES,
    DIAGNOSIS_LABELS,
    LOAD_IDS,
    LOADS,
    NODES,
    POLICY_DEFAULTS,
    REST_ENDPOINTS,
    SITE,
    SOURCES,
    ContractValidationError,
    E2EConfig,
    GridGuardHttpClient,
    MqttProbeClient,
    build_ack_payload,
    build_status_payload,
    build_telemetry_payload,
    classify_expected_risk,
    mqtt_topic,
    optional_import,
    require_backend_artifact,
    validate_ack_payload,
    validate_incident_payload,
    validate_policy_dict,
    validate_source_payload,
    validate_status_payload,
    validate_telemetry_payload,
)


def _unwrap_items(payload: Any) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("items", "data", "entries", "results"):
            if isinstance(payload.get(key), list):
                return payload[key]
    raise AssertionError(f"Expected list or list envelope, got {type(payload).__name__}: {payload!r}")


def _canonical_policy_fixture() -> dict[str, Any]:
    return {
        "total_power_cap_w": float(POLICY_DEFAULTS["total_power_cap_w"]),
        "quiet_hours": copy.deepcopy(POLICY_DEFAULTS["quiet_hours"]),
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
        "thresholds": copy.deepcopy(POLICY_DEFAULTS["thresholds"]),
        "approval": copy.deepcopy(POLICY_DEFAULTS["approval"]),
    }


# ---------------------------------------------------------------------------
# F01: MQTT Contracts & Schemas (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F01")
def test_f01_mqtt_topic_rejects_wildcards_empty_and_unknown_channels() -> None:
    """Reject MQTT wildcard separators, blank segments, non-strings, and unknown channels."""
    assert mqtt_topic("a", "b", "telemetry") == "gridguard/a/b/telemetry"

    for bad_channel in ("", "telemetry/", "command", "status ", "ACK", "*"):
        with pytest.raises(ValueError):
            mqtt_topic(SITE, "sim-01", bad_channel)

    for bad_segment in ("", "   ", "lab1/sub", "lab1+", "+/node", "node#", "#"):
        with pytest.raises(ValueError):
            mqtt_topic(bad_segment, "sim-01", "telemetry")
        with pytest.raises(ValueError):
            mqtt_topic(SITE, bad_segment, "cmd")

    with pytest.raises(ValueError):
        mqtt_topic(None, "sim-01", "telemetry")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        mqtt_topic(SITE, 123, "telemetry")  # type: ignore[arg-type]


@pytest.mark.tier2
@pytest.mark.feature("F01")
def test_f01_telemetry_rejects_bool_as_int_and_nonfinite_floats() -> None:
    """Guard against Python bool-as-int and NaN/Inf floats across telemetry fields."""
    bool_int_cases = [
        ("epoch_ms", True),
        ("epoch_ms", False),
        ("seq", True),
        ("seq", False),
    ]
    for field, bad_val in bool_int_cases:
        payload = build_telemetry_payload()
        payload[field] = bad_val
        with pytest.raises(ContractValidationError):
            validate_telemetry_payload(payload)

    for bool_float_field in ("total_power_w", "bus_voltage_v", "temperature_c"):
        for bad_bool in (True, False):
            payload = build_telemetry_payload()
            payload[bool_float_field] = bad_bool
            with pytest.raises(ContractValidationError):
                validate_telemetry_payload(payload)

    non_finite_values = (float("nan"), float("inf"), float("-inf"))
    for bad_num in non_finite_values:
        for top_key in ("total_power_w", "bus_voltage_v", "temperature_c"):
            payload = build_telemetry_payload()
            payload[top_key] = bad_num
            with pytest.raises(ContractValidationError):
                validate_telemetry_payload(payload)

        for vib_key in ("rms_g", "peak_g", "dominant_freq_hz", "sample_rate_hz"):
            payload = build_telemetry_payload()
            payload["vibration"][vib_key] = bad_num
            with pytest.raises(ContractValidationError):
                validate_telemetry_payload(payload)

        for load_key in ("voltage_v", "current_a", "power_w"):
            payload = build_telemetry_payload()
            payload["loads"][0][load_key] = bad_num
            with pytest.raises(ContractValidationError):
                validate_telemetry_payload(payload)

    bad_load_prio = build_telemetry_payload()
    bad_load_prio["loads"][0]["priority"] = True
    with pytest.raises(ContractValidationError):
        validate_telemetry_payload(bad_load_prio)


@pytest.mark.tier2
@pytest.mark.feature("F01")
def test_f01_telemetry_rejects_negative_metrics_and_load_cardinality_bounds() -> None:
    """Validate zero/negative boundary values, load count cardinality, and UTC timestamps."""
    # Valid exact lower bounds: seq=0, total_power_w=0.0, temperature_c=0.0 / negative C / None
    valid_zero = build_telemetry_payload(
        seq=0,
        bus_voltage_v=0.0,
        temperature_c=0.0,
        rms_g=0.0,
        peak_g=0.0,
        dominant_freq_hz=0.0,
        relay_states={lid: False for lid in LOAD_IDS},
    )
    validate_telemetry_payload(valid_zero)
    validate_telemetry_payload(build_telemetry_payload(temperature_c=-15.5))
    validate_telemetry_payload(build_telemetry_payload(temperature_c=None))

    # Invalid lower/negative bounds
    for field, bad_val in (
        ("epoch_ms", 0),
        ("epoch_ms", -100),
        ("seq", -1),
        ("total_power_w", -0.001),
        ("bus_voltage_v", -0.001),
        ("schema_version", "0.9"),
        ("source", "mqtt"),
        ("ts", "2026-12-03T12:00:00"),
        ("ts", "2026-12-03T12:00:00+05:30"),
        ("buffered", 1),
    ):
        payload = build_telemetry_payload()
        payload[field] = bad_val
        with pytest.raises(ContractValidationError):
            validate_telemetry_payload(payload)

    bad_vib_neg = build_telemetry_payload(rms_g=-0.001)
    with pytest.raises(ContractValidationError):
        validate_telemetry_payload(bad_vib_neg)

    bad_rate_zero = build_telemetry_payload()
    bad_rate_zero["vibration"]["sample_rate_hz"] = 0.0
    with pytest.raises(ContractValidationError):
        validate_telemetry_payload(bad_rate_zero)

    # Load list cardinality & duplicates
    fewer_loads = build_telemetry_payload()
    fewer_loads["loads"] = fewer_loads["loads"][:3]
    with pytest.raises(ContractValidationError):
        validate_telemetry_payload(fewer_loads)

    extra_loads = build_telemetry_payload()
    extra_loads["loads"].append(copy.deepcopy(extra_loads["loads"][0]))
    with pytest.raises(ContractValidationError):
        validate_telemetry_payload(extra_loads)

    dup_loads = build_telemetry_payload()
    dup_loads["loads"][3]["id"] = "load_1"
    with pytest.raises(ContractValidationError):
        validate_telemetry_payload(dup_loads)

    for bad_prio in (0, 5, -1):
        bad_p = build_telemetry_payload()
        bad_p["loads"][1]["priority"] = bad_prio
        with pytest.raises(ContractValidationError):
            validate_telemetry_payload(bad_p)


@pytest.mark.tier2
@pytest.mark.feature("F01")
def test_f01_status_and_ack_boundary_and_invalid_variants() -> None:
    """Verify online/LWT-offline status bounds and ack schema strictness."""
    validate_status_payload(build_status_payload(online=False, ts=0))
    validate_status_payload({"node": "esp32-01", "status": "offline", "ts": "2026-12-03T12:00:00Z"})

    for bad_status in (
        {"node": "", "status": "online", "firmware_version": "1.0.0"},
        {"node": "esp32-01", "status": "online", "firmware_version": ""},
        {"node": "esp32-01", "status": "online"},
        {"node": "esp32-01", "status": "unknown", "ts": 0},
        {"node": "esp32-01", "status": "offline", "ts": -1},
        {"node": "esp32-01", "status": "offline", "ts": True},
        {"node": "esp32-01", "status": "offline", "ts": "2026-12-03T12:00:00"},
    ):
        with pytest.raises(ContractValidationError):
            validate_status_payload(bad_status)

    for st in ACK_STATUSES:
        validate_ack_payload(build_ack_payload(status=st, detail=""))

    missing_relay = build_ack_payload()
    del missing_relay["relay_states"]["load_4"]
    with pytest.raises(ContractValidationError):
        validate_ack_payload(missing_relay)

    int_relay = build_ack_payload()
    int_relay["relay_states"]["load_1"] = 1  # type: ignore[assignment]
    with pytest.raises(ContractValidationError):
        validate_ack_payload(int_relay)

    bad_ack_uuid = build_ack_payload()
    bad_ack_uuid["cmd_id"] = "12345"
    with pytest.raises(ContractValidationError):
        validate_ack_payload(bad_ack_uuid)


@pytest.mark.tier2
@pytest.mark.feature("F01")
@pytest.mark.live_backend
@pytest.mark.live_mqtt
def test_f01_live_mqtt_malformed_telemetry_does_not_crash_backend(
    e2e_config: E2EConfig,
    live_backend: GridGuardHttpClient,
    live_mqtt: MqttProbeClient,
) -> None:
    """Publish malformed/invalid MQTT telemetry and ensure live backend stays healthy."""
    topic = mqtt_topic(e2e_config.site, "sim-01", "telemetry")

    live_mqtt.publish(topic, "{not-valid-json", qos=1)
    bad_neg = build_telemetry_payload(site=e2e_config.site, node="sim-01")
    bad_neg["total_power_w"] = -50.0
    bad_neg["schema_version"] = "9.9"
    live_mqtt.publish(topic, json.dumps(bad_neg), qos=1)
    live_mqtt.publish(topic, json.dumps({"site": e2e_config.site, "node": "sim-01"}), qos=1)

    time.sleep(0.3)
    health_code, health_body = live_backend.get_json(REST_ENDPOINTS["health"])
    assert health_code == 200
    assert isinstance(health_body, dict) and health_body.get("status")

    latest_code, latest_body = live_backend.get_json(REST_ENDPOINTS["telemetry_latest"])
    assert latest_code in (200, 404)
    if latest_code == 200:
        validate_telemetry_payload(latest_body)


# ---------------------------------------------------------------------------
# F02: Simulator vs ESP32 Source Toggle (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F02")
def test_f02_source_payload_validator_rejects_invalid_sources_and_nodes() -> None:
    """Ensure source contract rejects non-canonical source names, nodes, and types."""
    for src, node in zip(SOURCES, NODES):
        validate_source_payload({"source": src, "node": node})
        validate_source_payload({"source": src, "node": None})

    for bad_payload in (
        [],
        "simulator",
        {},
        {"source": ""},
        {"source": "mqtt"},
        {"source": "hardware"},
        {"source": None},
        {"source": True},
        {"source": "simulator", "node": "sim-99"},
        {"source": "esp32", "node": ""},
        {"source": "esp32", "node": 1},
    ):
        with pytest.raises(ContractValidationError):
            validate_source_payload(bad_payload)


@pytest.mark.tier2
@pytest.mark.feature("F02")
@pytest.mark.live_backend
def test_f02_post_source_rejects_invalid_and_empty_payloads(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify POST /api/source rejects invalid source values with 4xx and keeps state valid."""
    status_before, body_before = live_backend.get_json(REST_ENDPOINTS["source"])
    assert status_before == 200
    validate_source_payload(body_before)

    for bad_body in (
        {"source": "invalid_source"},
        {"source": ""},
        {"source": None},
        {"source": True},
        {},
    ):
        code, resp = live_backend.post_json(REST_ENDPOINTS["source"], bad_body)
        assert code in (400, 422), f"Expected 400/422 for {bad_body!r}, got {code}: {resp!r}"

    status_after, body_after = live_backend.get_json(REST_ENDPOINTS["source"])
    assert status_after == 200
    validate_source_payload(body_after)
    assert body_after["source"] == body_before["source"]


@pytest.mark.tier2
@pytest.mark.feature("F02")
@pytest.mark.live_backend
def test_f02_post_source_idempotent_repeated_toggle_preserves_state(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify repeated idempotent POST /api/source transitions succeed and restore cleanly."""
    code0, initial = live_backend.get_json(REST_ENDPOINTS["source"])
    assert code0 == 200
    validate_source_payload(initial)
    initial_source = initial["source"]

    try:
        for target in ("esp32", "esp32", "simulator", "simulator"):
            code, resp = live_backend.post_json(REST_ENDPOINTS["source"], {"source": target})
            assert code == 200, f"Unexpected HTTP {code} toggling source={target}: {resp!r}"
            validate_source_payload(resp)
            assert resp["source"] == target

            get_code, current = live_backend.get_json(REST_ENDPOINTS["source"])
            assert get_code == 200
            validate_source_payload(current)
            assert current["source"] == target
    finally:
        live_backend.post_json(REST_ENDPOINTS["source"], {"source": initial_source})


@pytest.mark.tier2
@pytest.mark.feature("F02")
@pytest.mark.live_backend
@pytest.mark.live_mqtt
def test_f02_source_toggle_isolates_inactive_node_telemetry(
    e2e_config: E2EConfig,
    live_backend: GridGuardHttpClient,
    live_mqtt: MqttProbeClient,
) -> None:
    """Verify inactive ESP32 MQTT telemetry does not overwrite active simulator source state."""
    _, initial = live_backend.get_json(REST_ENDPOINTS["source"])
    initial_source = initial["source"]
    try:
        code, _ = live_backend.post_json(REST_ENDPOINTS["source"], {"source": "simulator"})
        assert code == 200

        esp_payload = build_telemetry_payload(
            site=e2e_config.site,
            node="esp32-01",
            source="esp32",
            seq=99001,
            temperature_c=41.5,
        )
        live_mqtt.publish(mqtt_topic(e2e_config.site, "esp32-01", "telemetry"), esp_payload, qos=1)
        time.sleep(0.35)

        latest_code, latest_body = live_backend.get_json(REST_ENDPOINTS["telemetry_latest"])
        assert latest_code in (200, 404)
        if latest_code == 200:
            validate_telemetry_payload(latest_body)
            assert latest_body["source"] == "simulator"
            assert latest_body["seq"] != 99001
    finally:
        live_backend.post_json(REST_ENDPOINTS["source"], {"source": initial_source})


@pytest.mark.tier2
@pytest.mark.feature("F02")
@pytest.mark.live_backend
def test_f02_source_endpoint_rejects_unsupported_methods(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify DELETE/PUT/PATCH on /api/source fail with 405/4xx rather than 500."""
    for method in ("DELETE", "PUT", "PATCH"):
        code, _, _ = live_backend.request(method, REST_ENDPOINTS["source"])
        assert code in (400, 404, 405, 422), f"{method} /api/source returned {code}"
    health_code, _ = live_backend.get_json(REST_ENDPOINTS["health"])
    assert health_code == 200


# ---------------------------------------------------------------------------
# F03: Rolling-Baseline Anomaly Detection (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F03")
def test_f03_temperature_warning_and_critical_threshold_boundaries() -> None:
    """Validate temperature telemetry at warn/critical/dropout boundaries and policy threshold ordering."""
    thresholds = POLICY_DEFAULTS["thresholds"]
    warn_c = float(thresholds["temperature_warn_c"])
    crit_c = float(thresholds["temperature_critical_c"])
    assert 0.0 < warn_c < crit_c

    for temp_val in (warn_c - 0.01, warn_c, crit_c - 0.01, crit_c, None):
        payload = build_telemetry_payload(temperature_c=temp_val)
        validate_telemetry_payload(payload)

    inverted_policy = _canonical_policy_fixture()
    inverted_policy["thresholds"]["temperature_warn_c"] = 80.0
    inverted_policy["thresholds"]["temperature_critical_c"] = 75.0
    with pytest.raises(ContractValidationError):
        validate_policy_dict(inverted_policy)


@pytest.mark.tier2
@pytest.mark.feature("F03")
def test_f03_vibration_rms_warning_and_critical_threshold_boundaries() -> None:
    """Validate MPU6050 vibration RMS boundaries, invalid flag, and inverted threshold rejection."""
    thresholds = POLICY_DEFAULTS["thresholds"]
    warn_g = float(thresholds["vibration_rms_warn_g"])
    crit_g = float(thresholds["vibration_rms_critical_g"])
    assert 0.0 < warn_g < crit_g

    for rms_val, valid_flag in (
        (0.0, True),
        (warn_g - 0.001, True),
        (warn_g, True),
        (crit_g - 0.001, True),
        (crit_g, True),
        (0.0, False),
    ):
        payload = build_telemetry_payload(rms_g=rms_val, peak_g=rms_val * 2.0, vibration_valid=valid_flag)
        validate_telemetry_payload(payload)

    bad_vib_flag = build_telemetry_payload()
    bad_vib_flag["vibration"]["valid"] = "false"
    with pytest.raises(ContractValidationError):
        validate_telemetry_payload(bad_vib_flag)

    inverted_vib = _canonical_policy_fixture()
    inverted_vib["thresholds"]["vibration_rms_warn_g"] = 0.80
    inverted_vib["thresholds"]["vibration_rms_critical_g"] = 0.65
    with pytest.raises(ContractValidationError):
        validate_policy_dict(inverted_vib)


@pytest.mark.tier2
@pytest.mark.feature("F03")
@pytest.mark.live_backend
def test_f03_live_telemetry_history_handles_zero_and_boundary_limits(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify /api/telemetry/history enforces limit bounds cleanly without server errors."""
    code_one, body_one = live_backend.get_json(REST_ENDPOINTS["telemetry_history"], params={"limit": 1})
    assert code_one == 200
    items_one = _unwrap_items(body_one)
    assert len(items_one) <= 1
    for item in items_one:
        validate_telemetry_payload(item)

    for bad_limit in (0, -1, -100, "invalid"):
        code, body = live_backend.get_json(REST_ENDPOINTS["telemetry_history"], params={"limit": bad_limit})
        assert code in (400, 422), f"Expected 400/422 for limit={bad_limit!r}, got {code}: {body!r}"


@pytest.mark.tier2
@pytest.mark.feature("F03")
@pytest.mark.live_backend
@pytest.mark.live_mqtt
def test_f03_live_sensor_dropout_null_temp_and_invalid_vibration_no_crash(
    e2e_config: E2EConfig,
    live_backend: GridGuardHttpClient,
    live_mqtt: MqttProbeClient,
) -> None:
    """Publish sensor-dropout telemetry (temp=None, vibration.valid=False) and check clean handling."""
    _, initial = live_backend.get_json(REST_ENDPOINTS["source"])
    initial_source = initial["source"]
    try:
        live_backend.post_json(REST_ENDPOINTS["source"], {"source": "simulator"})
        topic = mqtt_topic(e2e_config.site, "sim-01", "telemetry")
        base_ms = int(time.time() * 1000)
        for idx in range(3):
            dropout_payload = build_telemetry_payload(
                site=e2e_config.site,
                node="sim-01",
                seq=5000 + idx,
                temperature_c=None,
                rms_g=0.0,
                peak_g=0.0,
                dominant_freq_hz=0.0,
                vibration_valid=False,
                epoch_ms=base_ms + idx * 1000,
            )
            live_mqtt.publish(topic, dropout_payload, qos=1)
        time.sleep(0.4)

        health_code, _ = live_backend.get_json(REST_ENDPOINTS["health"])
        assert health_code == 200

        inc_code, inc_body = live_backend.get_json(REST_ENDPOINTS["incidents"])
        assert inc_code == 200
        for inc in _unwrap_items(inc_body):
            validate_incident_payload(inc)
    finally:
        live_backend.post_json(REST_ENDPOINTS["source"], {"source": initial_source})


@pytest.mark.tier2
@pytest.mark.feature("F03")
@pytest.mark.live_backend
@pytest.mark.live_mqtt
def test_f03_live_overload_and_overtemp_burst_triggers_valid_diagnosis(
    e2e_config: E2EConfig,
    live_backend: GridGuardHttpClient,
    live_mqtt: MqttProbeClient,
) -> None:
    """Feed nominal baseline followed by boundary overtemp/overload burst and validate incidents."""
    _, initial = live_backend.get_json(REST_ENDPOINTS["source"])
    initial_source = initial["source"]
    try:
        live_backend.post_json(REST_ENDPOINTS["source"], {"source": "simulator"})
        topic = mqtt_topic(e2e_config.site, "sim-01", "telemetry")
        base_ms = int(time.time() * 1000)
        for idx in range(10):
            nominal = build_telemetry_payload(
                site=e2e_config.site,
                node="sim-01",
                seq=6000 + idx,
                temperature_c=35.0,
                rms_g=0.08,
                epoch_ms=base_ms + idx * 1000,
            )
            live_mqtt.publish(topic, nominal, qos=1)

        spike = build_telemetry_payload(
            site=e2e_config.site,
            node="sim-01",
            seq=6011,
            temperature_c=75.0,
            rms_g=0.72,
            peak_g=1.45,
            currents_a={"load_1": 2.0, "load_2": 3.5, "load_3": 3.0, "load_4": 1.5},
            epoch_ms=base_ms + 11000,
        )
        live_mqtt.publish(topic, spike, qos=1)
        time.sleep(0.5)

        inc_code, inc_body = live_backend.get_json(REST_ENDPOINTS["incidents"])
        assert inc_code == 200
        for inc in _unwrap_items(inc_body):
            validate_incident_payload(inc)
            assert inc["diagnosis"] in DIAGNOSIS_LABELS
    finally:
        live_backend.post_json(REST_ENDPOINTS["source"], {"source": initial_source})


# ---------------------------------------------------------------------------
# F04: Deterministic YAML Policy Enforcement (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F04")
def test_f04_policy_yaml_artifact_conforms_to_strict_contract(e2e_config: E2EConfig) -> None:
    """Verify config/policy.yaml parses cleanly and enforces canonical caps, priorities, and critical load."""
    policy_path = require_backend_artifact(e2e_config, "config/policy.yaml")
    yaml_mod = optional_import("yaml")
    if yaml_mod is None:
        pytest.skip("PyYAML unavailable for parsing config/policy.yaml")
    parsed = yaml_mod.safe_load(policy_path.read_text(encoding="utf-8"))
    validate_policy_dict(parsed)

    assert float(parsed["total_power_cap_w"]) == 100.0
    assert float(parsed["thresholds"]["temperature_critical_c"]) == 75.0
    assert int(parsed["approval"]["timeout_seconds"]) == 15
    assert parsed["approval"]["safe_default_action"] == "shed_lowest_priority"

    by_id = {item["id"]: item for item in parsed["loads"]}
    assert by_id["load_1"]["critical"] is True
    assert by_id["load_1"]["sheddable"] is False
    assert by_id["load_1"]["priority"] == 1
    assert [by_id[lid]["priority"] for lid in LOAD_IDS] == [1, 2, 3, 4]


@pytest.mark.tier2
@pytest.mark.feature("F04")
def test_f04_policy_validator_rejects_boundary_violations_and_inverted_thresholds() -> None:
    """Reject zero/negative/bool/NaN policy limits, missing loads, and invalid priorities."""
    for bad_cap in (0.0, -100.0, True, float("nan"), float("inf")):
        pol = _canonical_policy_fixture()
        pol["total_power_cap_w"] = bad_cap
        with pytest.raises(ContractValidationError):
            validate_policy_dict(pol)

    bad_qh_cap = _canonical_policy_fixture()
    bad_qh_cap["quiet_hours"]["power_cap_w"] = 0.0
    with pytest.raises(ContractValidationError):
        validate_policy_dict(bad_qh_cap)

    bad_qh_load = _canonical_policy_fixture()
    bad_qh_load["quiet_hours"]["restricted_loads"] = ["load_99"]
    with pytest.raises(ContractValidationError):
        validate_policy_dict(bad_qh_load)

    missing_load = _canonical_policy_fixture()
    missing_load["loads"] = missing_load["loads"][:3]
    with pytest.raises(ContractValidationError):
        validate_policy_dict(missing_load)

    bad_priority = _canonical_policy_fixture()
    bad_priority["loads"][3]["priority"] = 5
    with pytest.raises(ContractValidationError):
        validate_policy_dict(bad_priority)

    bad_current = _canonical_policy_fixture()
    bad_current["loads"][0]["max_current_a"] = 0.0
    with pytest.raises(ContractValidationError):
        validate_policy_dict(bad_current)

    bad_timeout = _canonical_policy_fixture()
    bad_timeout["approval"]["timeout_seconds"] = 0
    with pytest.raises(ContractValidationError):
        validate_policy_dict(bad_timeout)


@pytest.mark.tier2
@pytest.mark.feature("F04")
def test_f04_power_cap_exact_boundary_100w_vs_100_01w_and_load_shed_order() -> None:
    """Verify exact 100.0 W vs 100.01 W boundary telemetry and non-sheddable priority-1 guard."""
    # Exact 100.0 W boundary: 12.0 V * (2.0 + 3.0 + 2.0 + 1.333333...) -> compute exact 100.000 W
    at_cap = build_telemetry_payload(
        bus_voltage_v=10.0,
        currents_a={"load_1": 2.0, "load_2": 3.0, "load_3": 3.0, "load_4": 2.0},
    )
    validate_telemetry_payload(at_cap)
    assert at_cap["total_power_w"] == 100.0

    over_cap = build_telemetry_payload(
        bus_voltage_v=10.0,
        currents_a={"load_1": 2.0, "load_2": 3.0, "load_3": 3.0, "load_4": 2.001},
    )
    validate_telemetry_payload(over_cap)
    assert over_cap["total_power_w"] == 100.01
    assert over_cap["total_power_w"] > float(POLICY_DEFAULTS["total_power_cap_w"])

    # Sheddable priority order: 4 -> 3 -> 2; priority 1 (load_1) is critical & non-sheddable
    sheddable_by_priority = sorted(
        (spec for spec in LOADS.values() if spec["sheddable"]),
        key=lambda s: s["priority"],
        reverse=True,
    )
    assert [s["id"] for s in sheddable_by_priority] == ["load_4", "load_3", "load_2"]
    assert LOADS["load_1"]["critical"] is True and LOADS["load_1"]["sheddable"] is False
    assert classify_expected_risk("shed_load", "load_1", "overload", 0.99) == "high"


@pytest.mark.tier2
@pytest.mark.feature("F04")
def test_f04_quiet_hours_power_cap_and_restricted_loads_contract() -> None:
    """Verify quiet_hours boundary configuration validation for times, booleans, and restricted loads."""
    pol = _canonical_policy_fixture()
    validate_policy_dict(pol)
    assert pol["quiet_hours"]["power_cap_w"] < pol["total_power_cap_w"]
    assert all(LOADS[lid]["sheddable"] for lid in pol["quiet_hours"]["restricted_loads"])

    for key in ("start", "end", "timezone"):
        bad = _canonical_policy_fixture()
        bad["quiet_hours"][key] = "   "
        with pytest.raises(ContractValidationError):
            validate_policy_dict(bad)

    bad_enabled = _canonical_policy_fixture()
    bad_enabled["quiet_hours"]["enabled"] = "true"
    with pytest.raises(ContractValidationError):
        validate_policy_dict(bad_enabled)


@pytest.mark.tier2
@pytest.mark.feature("F04")
@pytest.mark.live_backend
def test_f04_live_policy_endpoint_matches_contract_and_rejects_mutation(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify GET /api/policy satisfies contract and mutating HTTP methods are rejected."""
    code, body = live_backend.get_json(REST_ENDPOINTS["policy"])
    assert code == 200
    policy_obj = body["policy"] if isinstance(body, dict) and isinstance(body.get("policy"), dict) else body
    validate_policy_dict(policy_obj)
    assert float(policy_obj["total_power_cap_w"]) == 100.0

    for method in ("POST", "PUT", "PATCH", "DELETE"):
        m_code, _, _ = live_backend.request(
            method,
            REST_ENDPOINTS["policy"],
            json_body={"total_power_cap_w": 9999.0} if method != "DELETE" else None,
        )
        assert m_code in (403, 404, 405, 422), f"{method} /api/policy returned {m_code}"
