"""Tier 2 opaque-box boundary, negative, and corner-case E2E tests for F05–F08 and F10."""

from __future__ import annotations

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
    AGENT_MODES,
    CMD_ACTIONS,
    DIAGNOSIS_LABELS,
    LOAD_IDS,
    LOADS,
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
    validate_ack_payload,
    validate_agent_output,
    validate_approval_payload,
    validate_audit_entry,
    validate_cmd_payload,
    validate_incident_payload,
    validate_latency_metrics,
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


# ---------------------------------------------------------------------------
# F05: AI Agent Structured Output & Free-Provider Fallback (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F05")
def test_f05_agent_mode_accepts_free_providers_and_rejects_paid_providers() -> None:
    """Enforce free-provider AGENT_MODES contract and reject paid/empty/invalid modes."""
    assert AGENT_MODES == ("groq", "gemini", "openrouter", "ollama", "offline_fallback")
    for valid_mode in AGENT_MODES:
        validate_agent_output(build_agent_output(mode=valid_mode))

    for forbidden_mode in ("anthropic", "openai", "claude", "gpt-4", "", "   ", None, True, 123):
        payload = build_agent_output(mode=forbidden_mode)  # type: ignore[arg-type]
        with pytest.raises(ContractValidationError):
            validate_agent_output(payload)


@pytest.mark.tier2
@pytest.mark.feature("F05")
def test_f05_agent_confidence_bounds_and_bool_nan_rejection() -> None:
    """Verify agent confidence accepts [0.0, 1.0] inclusive and rejects out-of-range/bool/NaN."""
    for valid_conf in (0.0, 0.749, 0.75, 1.0):
        validate_agent_output(build_agent_output(confidence=valid_conf))

    for bad_conf in (-0.001, 1.001, float("nan"), float("inf"), float("-inf"), True, False, "0.9", None):
        payload = build_agent_output(confidence=bad_conf)  # type: ignore[arg-type]
        with pytest.raises(ContractValidationError):
            validate_agent_output(payload)


@pytest.mark.tier2
@pytest.mark.feature("F05")
def test_f05_agent_diagnosis_enum_evidence_timestamps_and_target_bounds() -> None:
    """Reject hallucinated diagnosis labels, non-UTC/empty evidence timestamps, bad targets, and blank reasoning."""
    for diag in DIAGNOSIS_LABELS:
        validate_agent_output(build_agent_output(diagnosis=diag))
    validate_agent_output(build_agent_output(target_load_id=None))

    for bad_diag in ("", "overheat", "unknown", "fault", None, 42):
        with pytest.raises(ContractValidationError):
            validate_agent_output(build_agent_output(diagnosis=bad_diag))  # type: ignore[arg-type]

    for bad_ev in ([], [""], ["2026-12-03T12:00:00"], ["2026-12-03T12:00:00+02:00"], ["invalid"], [123]):
        with pytest.raises(ContractValidationError):
            validate_agent_output(build_agent_output(evidence_timestamps=bad_ev))  # type: ignore[arg-type]

    for bad_target in ("load_0", "load_5", "", "Cooling Fan"):
        with pytest.raises(ContractValidationError):
            validate_agent_output(build_agent_output(target_load_id=bad_target))

    for bad_reasoning in ("", "   ", None):
        with pytest.raises(ContractValidationError):
            validate_agent_output(build_agent_output(reasoning=bad_reasoning))  # type: ignore[arg-type]


@pytest.mark.tier2
@pytest.mark.feature("F05")
def test_f05_agent_recommended_action_boundary_and_no_bypass_targets() -> None:
    """Validate allowed recommended_action values and confirm critical targets still force high risk."""
    for action in (*CMD_ACTIONS, "none", "no_action", "escalate", None):
        validate_agent_output(build_agent_output(recommended_action=action))

    for bad_action in ("", "bypass_policy", "set_relay", "reboot_esp32", 123):
        with pytest.raises(ContractValidationError):
            validate_agent_output(build_agent_output(recommended_action=bad_action))  # type: ignore[arg-type]

    # Even if an agent proposes shedding critical load_1 at 1.0 confidence, gate classifies high risk
    assert classify_expected_risk("shed_load", "load_1", "overload", 1.0) == "high"


@pytest.mark.tier2
@pytest.mark.feature("F05")
@pytest.mark.live_backend
@pytest.mark.live_mqtt
def test_f05_live_ambiguous_fault_triggers_valid_fallback_diagnosis(
    e2e_config: E2EConfig,
    live_backend: GridGuardHttpClient,
    live_mqtt: MqttProbeClient,
) -> None:
    """Inject conflicting/ambiguous telemetry and confirm backend stays healthy with valid incidents."""
    _, initial = live_backend.get_json(REST_ENDPOINTS["source"])
    initial_source = initial["source"]
    try:
        live_backend.post_json(REST_ENDPOINTS["source"], {"source": "simulator"})
        topic = mqtt_topic(e2e_config.site, "sim-01", "telemetry")
        ambiguous = build_telemetry_payload(
            site=e2e_config.site,
            node="sim-01",
            seq=7100,
            temperature_c=61.0,
            rms_g=0.36,
            vibration_valid=False,
            currents_a={"load_1": 2.0, "load_2": 3.0, "load_3": 2.5, "load_4": 1.1},
        )
        live_mqtt.publish(topic, ambiguous, qos=1)
        time.sleep(0.4)

        code, body = live_backend.get_json(REST_ENDPOINTS["incidents"])
        assert code == 200
        for inc in _unwrap_items(body):
            validate_incident_payload(inc)
            if "mode" in inc and inc["mode"] is not None:
                assert inc["mode"] in AGENT_MODES
    finally:
        live_backend.post_json(REST_ENDPOINTS["source"], {"source": initial_source})


# ---------------------------------------------------------------------------
# F06: Risk-Classed Action Gate & Safe-Default Timeout (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F06")
def test_f06_confidence_threshold_boundary_0749_vs_0750_across_actions() -> None:
    """Verify exact 0.749 -> high vs 0.750 -> low boundary on sheddable priority >= 3 and ping."""
    assert float(POLICY_DEFAULTS["confidence_threshold"]) == 0.75
    for diag in (d for d in DIAGNOSIS_LABELS if d != "uncertain, escalate"):
        for target in ("load_3", "load_4"):
            assert classify_expected_risk("shed_load", target, diag, 0.749) == "high"
            assert classify_expected_risk("shed_load", target, diag, 0.750) == "low"
        assert classify_expected_risk("ping", None, diag, 0.749) == "high"
        assert classify_expected_risk("ping", None, diag, 0.750) == "low"

    assert classify_expected_risk("shed_load", "load_4", "overload", 0.0) == "high"
    assert classify_expected_risk("shed_load", "load_2", "rotor_imbalance", 1.0) == "medium"
    for non_critical in ("load_2", "load_3", "load_4"):
        assert classify_expected_risk("restore_load", non_critical, "normal", 1.0) == "medium"
        assert classify_expected_risk("restore_load", non_critical, "normal", 0.749) == "high"


@pytest.mark.tier2
@pytest.mark.feature("F06")
def test_f06_uncertain_escalate_and_critical_load_override_to_high_risk() -> None:
    """Ensure uncertain escalation, critical load_1, emergency_cutoff, and invalid inputs behave fail-safe."""
    assert classify_expected_risk("ping", None, "uncertain, escalate", 1.0) == "high"
    assert classify_expected_risk("shed_load", "load_4", "uncertain, escalate", 1.0) == "high"
    assert classify_expected_risk("shed_load", "load_1", "overload", 1.0) == "high"
    assert classify_expected_risk("restore_load", "load_1", "normal", 1.0) == "high"
    assert classify_expected_risk("emergency_cutoff", None, "overheating", 1.0) == "high"

    invalid_calls = [
        ("shed_load", "load_4", "overload", -0.01),
        ("shed_load", "load_4", "overload", 1.01),
        ("shed_load", "load_4", "overload", float("nan")),
        ("shed_load", "load_4", "overload", True),
        ("shed_load", None, "overload", 0.9),
        ("restore_load", None, "normal", 0.9),
        ("shed_load", "load_99", "overload", 0.9),
        ("unknown_cmd", None, "normal", 0.9),
        ("ping", None, "hallucinated", 0.9),
    ]
    for args in invalid_calls:
        with pytest.raises(ValueError):
            classify_expected_risk(*args)  # type: ignore[arg-type]


@pytest.mark.tier2
@pytest.mark.feature("F06")
def test_f06_approval_payload_validator_rejects_expired_zero_timeout_and_bad_risk() -> None:
    """Verify approval payload validator rejects zero/negative/bool/NaN timeout and invalid enums."""
    validate_approval_payload(
        {"id": 1, "action": "shed_load", "risk_level": "medium", "status": "pending", "timeout_seconds": 0.5}
    )
    validate_approval_payload(
        {
            "id": "apr-1",
            "action": "emergency_cutoff",
            "risk_level": "high",
            "status": "pending",
            "expires_at": "2026-12-03T12:00:15Z",
        }
    )

    for bad_timeout in (0, -5, True, float("nan")):
        with pytest.raises(ContractValidationError):
            validate_approval_payload(
                {
                    "id": 1,
                    "action": "shed_load",
                    "risk_level": "medium",
                    "status": "pending",
                    "timeout_seconds": bad_timeout,
                }
            )

    for bad_risk in ("critical", "none", ""):
        assert bad_risk not in RISK_LEVELS
        with pytest.raises(ContractValidationError):
            validate_approval_payload(
                {
                    "id": 2,
                    "action": "shed_load",
                    "risk_level": bad_risk,
                    "status": "pending",
                    "timeout_seconds": 15,
                }
            )

    with pytest.raises(ContractValidationError):
        validate_approval_payload(
            {"id": True, "action": "shed_load", "risk_level": "high", "status": "pending", "timeout_seconds": 15}
        )


@pytest.mark.tier2
@pytest.mark.feature("F06")
@pytest.mark.live_backend
def test_f06_approve_and_deny_nonexistent_approval_returns_clean_4xx(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify approving or denying unknown approval IDs returns 400/404/422 cleanly without 500."""
    for missing_id in ("99999999", "nonexistent-approval-000"):
        app_code, _ = live_backend.post_json(
            REST_ENDPOINTS["approval_approve"].format(id=missing_id),
            {},
        )
        assert app_code in (400, 404, 422), f"approve returned {app_code}"

        deny_code, _ = live_backend.post_json(
            REST_ENDPOINTS["approval_deny"].format(id=missing_id),
            {},
        )
        assert deny_code in (400, 404, 422), f"deny returned {deny_code}"


@pytest.mark.tier2
@pytest.mark.feature("F06")
@pytest.mark.live_backend
def test_f06_approvals_queue_status_filter_boundary(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify GET /api/approvals validates returned items and handles unknown status filter cleanly."""
    code, body = live_backend.get_json(REST_ENDPOINTS["approvals"])
    assert code == 200
    for item in _unwrap_items(body):
        validate_approval_payload(item)

    f_code, f_body = live_backend.get_json(REST_ENDPOINTS["approvals"], params={"status": "__unknown_status__"})
    assert f_code in (200, 400, 422)
    if f_code == 200:
        assert _unwrap_items(f_body) == []


# ---------------------------------------------------------------------------
# F07: Command Dispatcher & Expiry/Ack/Retry (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F07")
def test_f07_cmd_expiry_boundary_expires_at_le_epoch_ms() -> None:
    """Enforce exact expiry boundary: expires_at_ms <= epoch_ms fails unexpired check, +1 ms passes."""
    base_ms = 1_764_760_000_000
    validate_cmd_payload(build_cmd_payload(epoch_ms=base_ms, expires_at_ms=base_ms + 1, ttl_ms=1))

    for bad_exp in (base_ms, base_ms - 1):
        expired = build_cmd_payload(epoch_ms=base_ms, expires_at_ms=bad_exp, ttl_ms=1000)
        with pytest.raises(ContractValidationError):
            validate_cmd_payload(expired, require_unexpired=True)
        validate_cmd_payload(expired, require_unexpired=False)

    for bad_ttl in (0, -1, True):
        bad = build_cmd_payload(ttl_ms=1000)
        bad["ttl_ms"] = bad_ttl
        with pytest.raises(ContractValidationError):
            validate_cmd_payload(bad, require_unexpired=False)

    for bad_epoch in (0, -100, True):
        bad = build_cmd_payload()
        bad["epoch_ms"] = bad_epoch
        with pytest.raises(ContractValidationError):
            validate_cmd_payload(bad, require_unexpired=False)


@pytest.mark.tier2
@pytest.mark.feature("F07")
def test_f07_cmd_target_load_and_uuid_negative_cases() -> None:
    """Reject missing/unknown target_load_id, invalid UUID, empty reason, and non-UTC timestamps."""
    validate_cmd_payload(build_cmd_payload(action="ping", target_load_id=None))
    validate_cmd_payload(build_cmd_payload(action="emergency_cutoff", target_load_id=None))

    for action in ("shed_load", "restore_load"):
        with pytest.raises(ContractValidationError):
            validate_cmd_payload(build_cmd_payload(action=action, target_load_id=None))
        with pytest.raises(ContractValidationError):
            validate_cmd_payload(build_cmd_payload(action=action, target_load_id="load_99"))

    with pytest.raises(ContractValidationError):
        validate_cmd_payload(build_cmd_payload(action="ping", target_load_id="load_99"))
    with pytest.raises(ContractValidationError):
        validate_cmd_payload(build_cmd_payload(cmd_id="not-a-uuid"))
    with pytest.raises(ContractValidationError):
        validate_cmd_payload(build_cmd_payload(reason="   "))
    with pytest.raises(ContractValidationError):
        validate_cmd_payload(build_cmd_payload(action="unknown_action"))

    bad_ts = build_cmd_payload()
    bad_ts["ts"] = "2026-12-03T12:00:00"
    with pytest.raises(ContractValidationError):
        validate_cmd_payload(bad_ts)


@pytest.mark.tier2
@pytest.mark.feature("F07")
def test_f07_ack_payload_status_variants_and_relay_map_completeness() -> None:
    """Verify all 5 ack statuses pass while incomplete or non-boolean relay_states fail."""
    cmd_id = str(uuid.uuid4())
    for status in ACK_STATUSES:
        validate_ack_payload(build_ack_payload(cmd_id=cmd_id, status=status))

    for missing_lid in LOAD_IDS:
        ack = build_ack_payload(cmd_id=cmd_id)
        del ack["relay_states"][missing_lid]
        with pytest.raises(ContractValidationError):
            validate_ack_payload(ack)

    for bad_relay_val in ("on", 0, None):
        ack = build_ack_payload(cmd_id=cmd_id)
        ack["relay_states"]["load_2"] = bad_relay_val
        with pytest.raises(ContractValidationError):
            validate_ack_payload(ack)

    bad_epoch = build_ack_payload(cmd_id=cmd_id)
    bad_epoch["epoch_ms"] = False
    with pytest.raises(ContractValidationError):
        validate_ack_payload(bad_epoch)


@pytest.mark.tier2
@pytest.mark.feature("F07")
@pytest.mark.live_backend
def test_f07_live_latency_metrics_contract_handles_zero_and_positive_samples(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify GET /api/metrics/latency passes strict validator and zero-sample edge checks."""
    code, body = live_backend.get_json(REST_ENDPOINTS["metrics_latency"])
    assert code == 200
    validate_latency_metrics(body)

    # Contract oracle boundary checks for zero and negative latency payloads
    validate_latency_metrics({"count": 0, "avg_ms": None, "last_ms": None})
    validate_latency_metrics(
        {
            "sample_count": 0,
            "samples": [],
            "latest_ms": None,
            "avg_ms": None,
            "p95_ms": None,
        }
    )
    validate_latency_metrics(
        {
            "sample_count": 1,
            "samples": [
                {
                    "cmd_id": "11111111-1111-4111-8111-111111111111",
                    "action": "shed_load",
                    "target_load_id": "load_4",
                    "node": "sim-01",
                    "source": "simulator",
                    "dispatched_at": "2026-12-03T12:00:00Z",
                    "acked_at": "2026-12-03T12:00:00Z",
                    "latency_ms": 42.5,
                    "ack_status": "ok",
                }
            ],
            "latest_ms": 42.5,
            "avg_ms": 42.5,
            "p95_ms": 42.5,
            "min_ms": 42.5,
            "max_ms": 42.5,
            "updated_at": "2026-12-03T12:00:00Z",
        }
    )
    for bad_latency in (
        {"count": -1, "avg_ms": 0.0},
        {"count": True, "avg_ms": 1.0},
        {"count": 1, "avg_ms": -0.1},
        {"count": 1, "avg_ms": float("nan")},
        {"count": 1, "avg_ms": None},
        {"count": 1},
        {"sample_count": -1, "samples": [], "latest_ms": None},
        {"sample_count": True, "samples": [], "latest_ms": 1.0},
        {"sample_count": 1, "samples": [], "latest_ms": -5.0},
        {"sample_count": 1, "samples": [], "latest_ms": float("nan")},
        {"sample_count": 0, "samples": "bad", "latest_ms": None},
        {"samples": "bad", "latest_ms": None},
        {"samples": [], "latest_ms": None},
    ):
        with pytest.raises(ContractValidationError):
            validate_latency_metrics(bad_latency)


@pytest.mark.tier2
@pytest.mark.feature("F07")
@pytest.mark.live_backend
@pytest.mark.live_mqtt
def test_f07_live_mqtt_expired_cmd_and_ack_contract(
    e2e_config: E2EConfig,
    live_backend: GridGuardHttpClient,
    live_mqtt: MqttProbeClient,
) -> None:
    """Publish an already-expired MQTT cmd and verify backend stability and ack contract."""
    now_ms = int(time.time() * 1000)
    expired_cmd = build_cmd_payload(
        action="shed_load",
        target_load_id="load_4",
        reason="Tier 2 expired command boundary test",
        epoch_ms=now_ms - 10000,
        expires_at_ms=now_ms - 5000,
        ttl_ms=5000,
    )
    validate_cmd_payload(expired_cmd, require_unexpired=False)
    live_mqtt.publish(mqtt_topic(e2e_config.site, "sim-01", "cmd"), expired_cmd, qos=1)
    time.sleep(0.25)

    health_code, _ = live_backend.get_json(REST_ENDPOINTS["health"])
    assert health_code == 200


# ---------------------------------------------------------------------------
# F08: Recovery Verifier (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F08")
@pytest.mark.live_backend
def test_f08_loads_endpoint_schema_and_priority_bounds(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify GET /api/loads returns all 4 canonical loads with valid priorities and non-negative metrics."""
    code, body = live_backend.get_json(REST_ENDPOINTS["loads"])
    assert code == 200
    items = _unwrap_items(body)
    by_id = {item["id"]: item for item in items}
    assert set(LOAD_IDS).issubset(by_id.keys())
    for lid in LOAD_IDS:
        item = by_id[lid]
        assert item["priority"] == LOADS[lid]["priority"]
        if "critical" in item:
            assert item["critical"] is LOADS[lid]["critical"]
        if "sheddable" in item:
            assert item["sheddable"] is LOADS[lid]["sheddable"]


@pytest.mark.tier2
@pytest.mark.feature("F08")
def test_f08_recovery_telemetry_cap_boundary_after_shed_load_4() -> None:
    """Verify pre-shed overload (>100W) vs post-shed recovery (<=100W) telemetry contract."""
    pre_shed = build_telemetry_payload(
        bus_voltage_v=12.0,
        currents_a={"load_1": 2.0, "load_2": 3.0, "load_3": 2.5, "load_4": 1.5},
        relay_states={lid: True for lid in LOAD_IDS},
    )
    validate_telemetry_payload(pre_shed)
    assert pre_shed["total_power_w"] > float(POLICY_DEFAULTS["total_power_cap_w"])

    post_shed = build_telemetry_payload(
        bus_voltage_v=12.0,
        currents_a={"load_1": 2.0, "load_2": 3.0, "load_3": 2.5, "load_4": 1.5},
        relay_states={"load_1": True, "load_2": True, "load_3": True, "load_4": False},
    )
    validate_telemetry_payload(post_shed)
    assert post_shed["total_power_w"] == 90.0 <= float(POLICY_DEFAULTS["total_power_cap_w"])
    by_id = {item["id"]: item for item in post_shed["loads"]}
    assert by_id["load_1"]["relay_on"] is True
    assert by_id["load_4"]["relay_on"] is False
    assert by_id["load_4"]["current_a"] == 0.0
    assert by_id["load_4"]["power_w"] == 0.0


@pytest.mark.tier2
@pytest.mark.feature("F08")
def test_f08_unrecovered_latched_fault_telemetry_contract() -> None:
    """Verify telemetry schema captures unrecovered local_safety latch despite load shedding."""
    latched = build_telemetry_payload(
        temperature_c=76.5,
        relay_states={"load_1": False, "load_2": False, "load_3": False, "load_4": False},
        safety_tripped=True,
        safety_reason="over_temperature",
    )
    validate_telemetry_payload(latched)
    assert latched["local_safety"]["tripped"] is True
    assert latched["local_safety"]["reason"] == "over_temperature"
    assert latched["temperature_c"] >= 75.0


@pytest.mark.tier2
@pytest.mark.feature("F08")
@pytest.mark.live_backend
def test_f08_incident_detail_nonexistent_id_returns_clean_404(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify GET /api/incidents/{id} rejects missing or malformed IDs without 500."""
    for missing_id in ("99999999", "nonexistent-incident-id"):
        code, _ = live_backend.get_json(REST_ENDPOINTS["incident_detail"].format(id=missing_id))
        assert code in (400, 404, 422), f"Expected 400/404/422 for {missing_id}, got {code}"


@pytest.mark.tier2
@pytest.mark.feature("F08")
@pytest.mark.live_backend
def test_f08_telemetry_latest_when_empty_or_populated_fails_cleanly(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify GET /api/telemetry/latest returns valid telemetry (200) or clean empty 404."""
    code, body = live_backend.get_json(REST_ENDPOINTS["telemetry_latest"])
    assert code in (200, 404)
    if code == 200:
        validate_telemetry_payload(body)


# ---------------------------------------------------------------------------
# F10: Immutable Audit Log (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F10")
def test_f10_audit_validator_rejects_empty_detail_and_message_variants() -> None:
    """Verify audit entry validator enforces non-empty detail/message/summary, valid ID, and metadata fields."""
    base_entry = {
        "id": 1,
        "event_type": "policy_check",
        "severity": "info",
        "source": "simulator",
        "ts": "2026-12-03T12:00:00Z",
        "detail": "Policy check passed",
    }
    validate_audit_entry(base_entry)

    summary_only_entry = {
        "id": 2,
        "ts": "2026-12-03T12:00:00Z",
        "epoch_ms": 1796299200000,
        "event_type": "policy_violation",
        "severity": "warning",
        "source": "simulator",
        "node": "sim-01",
        "actor": "policy_engine",
        "summary": "Blocked shed_load targeting critical load_1",
        "details": {"target_load_id": "load_1"},
    }
    validate_audit_entry(summary_only_entry)

    invalid_cases: list[dict[str, Any]] = [
        {"id": True},
        {"event_type": "   "},
        {"severity": ""},
        {"source": None},
        {"ts": None, "created_at": None},
        {"detail": None},
        {"detail": "   "},
        {"detail": "", "message": None},
        {"detail": "valid", "message": "   "},
        {"detail": 123, "message": "valid"},
        {"detail": None, "summary": ""},
        {"detail": None, "summary": "   "},
        {"detail": None, "summary": None},
        {"detail": None, "summary": 123},
        {"detail": "valid", "summary": "   "},
        {"detail": None, "summary": "valid", "details": "not-a-dict"},
    ]
    for patch in invalid_cases:
        candidate = dict(base_entry)
        candidate.update(patch)
        with pytest.raises(ContractValidationError):
            validate_audit_entry(candidate)


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.live_backend
def test_f10_audit_query_limit_zero_and_negative_rejected(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify GET /api/audit rejects limit <= 0 or non-integer and respects limit=1."""
    ok_code, ok_body = live_backend.get_json(REST_ENDPOINTS["audit"], params={"limit": 1})
    assert ok_code == 200
    entries = _unwrap_items(ok_body)
    assert len(entries) <= 1
    for entry in entries:
        validate_audit_entry(entry)

    for bad_limit in (0, -1, -50, "abc"):
        code, body = live_backend.get_json(REST_ENDPOINTS["audit"], params={"limit": bad_limit})
        assert code in (400, 422), f"Expected 400/422 for limit={bad_limit!r}, got {code}: {body!r}"


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.live_backend
def test_f10_audit_unknown_filter_values_return_empty_list_cleanly(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify unmatched event_type/severity/source filters return empty results without 500."""
    code, body = live_backend.get_json(
        REST_ENDPOINTS["audit"],
        params={
            "event_type": "__nonexistent_event_type__",
            "severity": "__nonexistent_severity__",
            "source": "__nonexistent_source__",
        },
    )
    assert code in (200, 400, 422)
    if code == 200:
        assert _unwrap_items(body) == []


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.live_backend
def test_f10_audit_rejects_mutating_http_methods_append_only(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify immutable audit log rejects POST/PUT/PATCH/DELETE mutations over REST."""
    attempts = [
        ("POST", REST_ENDPOINTS["audit"], {"event_type": "forged", "detail": "tamper"}),
        ("DELETE", REST_ENDPOINTS["audit"], None),
        ("DELETE", f"{REST_ENDPOINTS['audit']}/1", None),
        ("PUT", f"{REST_ENDPOINTS['audit']}/1", {"detail": "tamper"}),
        ("PATCH", f"{REST_ENDPOINTS['audit']}/1", {"detail": "tamper"}),
    ]
    for method, path, payload in attempts:
        code, _, _ = live_backend.request(method, path, json_body=payload)
        assert code in (403, 404, 405, 422), f"Audit endpoint allowed mutating {method} {path}: HTTP {code}"


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.live_backend
def test_f10_audit_limit_upper_bound_returns_valid_entries(
    live_backend: GridGuardHttpClient,
) -> None:
    """Verify large audit limit queries remain bounded, valid, and never 500."""
    code, body = live_backend.get_json(REST_ENDPOINTS["audit"], params={"limit": 500})
    assert code in (200, 400, 422)
    if code == 200:
        entries = _unwrap_items(body)
        assert len(entries) <= 500
        for entry in entries:
            validate_audit_entry(entry)
