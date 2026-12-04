"""Opaque-box E2E contracts, strict validators, protocol probes, and gatekeepers.

This module deliberately uses only Python 3.11 standard library modules and
``pytest`` at import time. Optional third-party clients (such as
``paho.mqtt.client`` or ``websockets``) are imported lazily inside protocol
helpers with stdlib or native CLI fallbacks.
"""

from __future__ import annotations

import base64
import dataclasses
import datetime
import hashlib
import importlib
import json
import math
import os
import shutil
import socket
import struct
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import pytest

# ---------------------------------------------------------------------------
# Frozen Canonical Contracts (PROJECT.md §§1–3 & SCOPE.md)
# ---------------------------------------------------------------------------

SITE: str = "lab1"
NODES: tuple[str, ...] = ("sim-01", "esp32-01")
SOURCES: tuple[str, ...] = ("simulator", "esp32")
LOAD_IDS: tuple[str, ...] = ("load_1", "load_2", "load_3", "load_4")

LOADS: dict[str, dict[str, Any]] = {
    "load_1": {
        "id": "load_1",
        "name": "Cooling Fan",
        "priority": 1,
        "critical": True,
        "sheddable": False,
        "max_current_a": 2.5,
        "relay_gpio": 25,
        "ina219_addr": 0x40,
    },
    "load_2": {
        "id": "load_2",
        "name": "Primary Motor",
        "priority": 2,
        "critical": False,
        "sheddable": True,
        "max_current_a": 4.0,
        "relay_gpio": 26,
        "ina219_addr": 0x41,
    },
    "load_3": {
        "id": "load_3",
        "name": "Aux Heater",
        "priority": 3,
        "critical": False,
        "sheddable": True,
        "max_current_a": 3.5,
        "relay_gpio": 27,
        "ina219_addr": 0x44,
    },
    "load_4": {
        "id": "load_4",
        "name": "Workshop Lamp",
        "priority": 4,
        "critical": False,
        "sheddable": True,
        "max_current_a": 2.0,
        "relay_gpio": 33,
        "ina219_addr": 0x45,
    },
}

SENSOR_SPECS: dict[str, dict[str, Any]] = {
    "mpu6050": {
        "i2c_addr": 0x68,
        "sda_gpio": 21,
        "scl_gpio": 22,
        "sample_rate_hz": 800,
        "fft_samples": 256,
        "metrics": ("rms_g", "peak_g", "dominant_freq_hz"),
    },
    "ds18b20": {
        "onewire_gpio": 4,
        "sample_rate_hz": 1,
        "metric": "temperature_c",
    },
    "ina219": {
        "addresses": (0x40, 0x41, 0x44, 0x45),
        "sample_rate_hz": 1,
        "bus_voltage_v": 12.0,
    },
}

HARD_SAFETY_LIMITS: dict[str, float | int] = {
    "overcurrent_multiplier": 1.15,
    "total_current_max_a": 10.0,
    "overtemp_c": 75.0,
    "temp_hysteresis_c": 5.0,
    "comm_loss_ms": 30000,
    "ring_buffer_capacity": 150,
}

MQTT_TOPIC_TEMPLATES: dict[str, str] = {
    "telemetry": "gridguard/{site}/{node}/telemetry",
    "status": "gridguard/{site}/{node}/status",
    "cmd": "gridguard/{site}/{node}/cmd",
    "ack": "gridguard/{site}/{node}/ack",
}
MQTT_TOPICS: dict[str, str] = MQTT_TOPIC_TEMPLATES

DIAGNOSIS_LABELS: tuple[str, ...] = (
    "normal",
    "overload",
    "rotor_imbalance",
    "overheating",
    "sensor_dropout",
    "network_loss",
    "uncertain, escalate",
)

AGENT_MODES: tuple[str, ...] = (
    "groq",
    "gemini",
    "openrouter",
    "ollama",
    "offline_fallback",
)

RISK_LEVELS: tuple[str, ...] = ("low", "medium", "high")

CMD_ACTIONS: tuple[str, ...] = (
    "shed_load",
    "restore_load",
    "emergency_cutoff",
    "ping",
)

ACK_STATUSES: tuple[str, ...] = (
    "ok",
    "rejected_expired",
    "rejected_invalid",
    "local_safety_override",
    "error",
)

SCENARIO_NAMES: tuple[str, ...] = (
    "normal",
    "overload",
    "rotor_imbalance",
    "overheating",
    "sensor_dropout",
    "network_loss",
    "ambiguous_escalation",
)

POLICY_DEFAULTS: dict[str, Any] = {
    "total_power_cap_w": 100.0,
    "quiet_hours": {
        "enabled": True,
        "start": "22:00",
        "end": "06:00",
        "timezone": "UTC",
        "power_cap_w": 60.0,
        "restricted_loads": ["load_3", "load_4"],
    },
    "approval": {
        "timeout_seconds": 15,
        "safe_default_action": "shed_lowest_priority",
    },
    "thresholds": {
        "temperature_warn_c": 60.0,
        "temperature_critical_c": 75.0,
        "vibration_rms_warn_g": 0.35,
        "vibration_rms_critical_g": 0.65,
        "sensor_dropout_timeout_s": 10,
        "network_loss_timeout_s": 30,
    },
    "confidence_threshold": 0.75,
}
THRESHOLDS: dict[str, float | int] = POLICY_DEFAULTS["thresholds"]

REST_ENDPOINTS: dict[str, str] = {
    "health": "/api/health",
    "telemetry_latest": "/api/telemetry/latest",
    "telemetry_history": "/api/telemetry/history",
    "loads": "/api/loads",
    "incidents": "/api/incidents",
    "incident_detail": "/api/incidents/{id}",
    "approvals": "/api/approvals",
    "approval_approve": "/api/approvals/{id}/approve",
    "approval_deny": "/api/approvals/{id}/deny",
    "audit": "/api/audit",
    "metrics_latency": "/api/metrics/latency",
    "policy": "/api/policy",
    "source": "/api/source",
    "simulator_scenario": "/api/simulator/scenario",
}

WS_ENDPOINT: str = "/ws/stream"
WS_ENDPOINTS: tuple[str, ...] = (WS_ENDPOINT,)
SSE_ENDPOINT: str = "/api/stream"
FEATURE_IDS: tuple[str, ...] = tuple(f"F{i:02d}" for i in range(1, 14))


def mqtt_topic(site: str, node: str, channel: str) -> str:
    """Build a canonical MQTT topic for ``site``, ``node``, and ``channel``."""
    if channel not in MQTT_TOPIC_TEMPLATES:
        raise ValueError(
            f"Unknown MQTT channel {channel!r}; expected one of {tuple(MQTT_TOPIC_TEMPLATES)}"
        )
    for part_name, part_val in (("site", site), ("node", node)):
        if not isinstance(part_val, str) or not part_val.strip():
            raise ValueError(f"{part_name} must be a non-empty string")
        if any(ch in part_val for ch in ("/", "+", "#")):
            raise ValueError(f"{part_name} contains invalid MQTT wildcard/separator: {part_val!r}")
    return MQTT_TOPIC_TEMPLATES[channel].format(site=site, node=node)


# ---------------------------------------------------------------------------
# Strict Type & Schema Validators
# ---------------------------------------------------------------------------


class ContractValidationError(AssertionError):
    """Raised when a payload violates a frozen GridGuard interface contract."""


def _is_int(value: Any) -> bool:
    """Return True strictly for integer values (excluding booleans)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_num(value: Any) -> bool:
    """Return True strictly for finite int/float values (excluding booleans/NaN/Inf)."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_iso8601_utc(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    if "T" not in value and " " not in value:
        return False
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.datetime.fromisoformat(normalized)
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() == datetime.timedelta(0)


def _is_uuid(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def _require_dict(payload: Any, context: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ContractValidationError(f"{context}: expected dict, got {type(payload).__name__}")
    return payload


def _require_keys(obj: dict[str, Any], keys: tuple[str, ...], context: str) -> None:
    missing = [key for key in keys if key not in obj]
    if missing:
        raise ContractValidationError(f"{context}: missing required keys {missing}")


def validate_telemetry_payload(payload: Any) -> None:
    """Validate an MQTT/REST telemetry payload against PROJECT.md §2."""
    obj = _require_dict(payload, "telemetry")
    required = (
        "schema_version",
        "site",
        "node",
        "source",
        "ts",
        "epoch_ms",
        "seq",
        "buffered",
        "total_power_w",
        "bus_voltage_v",
        "temperature_c",
        "vibration",
        "loads",
        "local_safety",
    )
    _require_keys(obj, required, "telemetry")

    if obj["schema_version"] != "1.0":
        raise ContractValidationError(
            f"telemetry.schema_version: expected '1.0', got {obj['schema_version']!r}"
        )
    if not _is_non_empty_str(obj["site"]):
        raise ContractValidationError("telemetry.site must be a non-empty string")
    if not _is_non_empty_str(obj["node"]):
        raise ContractValidationError("telemetry.node must be a non-empty string")
    if obj["source"] not in SOURCES:
        raise ContractValidationError(
            f"telemetry.source: expected one of {SOURCES}, got {obj['source']!r}"
        )
    if not _is_iso8601_utc(obj["ts"]):
        raise ContractValidationError(f"telemetry.ts must be ISO-8601 UTC, got {obj['ts']!r}")
    if not (_is_int(obj["epoch_ms"]) and obj["epoch_ms"] > 0):
        raise ContractValidationError(f"telemetry.epoch_ms must be positive int, got {obj['epoch_ms']!r}")
    if not (_is_int(obj["seq"]) and obj["seq"] >= 0):
        raise ContractValidationError(f"telemetry.seq must be non-negative int, got {obj['seq']!r}")
    if not isinstance(obj["buffered"], bool):
        raise ContractValidationError(f"telemetry.buffered must be bool, got {obj['buffered']!r}")
    if not (_is_num(obj["total_power_w"]) and obj["total_power_w"] >= 0.0):
        raise ContractValidationError(
            f"telemetry.total_power_w must be finite >= 0, got {obj['total_power_w']!r}"
        )
    if not (_is_num(obj["bus_voltage_v"]) and obj["bus_voltage_v"] >= 0.0):
        raise ContractValidationError(
            f"telemetry.bus_voltage_v must be finite >= 0, got {obj['bus_voltage_v']!r}"
        )
    if obj["temperature_c"] is not None and not _is_num(obj["temperature_c"]):
        raise ContractValidationError(
            f"telemetry.temperature_c must be finite number or None, got {obj['temperature_c']!r}"
        )

    vib = _require_dict(obj["vibration"], "telemetry.vibration")
    _require_keys(
        vib,
        ("rms_g", "peak_g", "dominant_freq_hz", "sample_rate_hz", "valid"),
        "telemetry.vibration",
    )
    for num_key in ("rms_g", "peak_g", "dominant_freq_hz"):
        if not (_is_num(vib[num_key]) and vib[num_key] >= 0.0):
            raise ContractValidationError(
                f"telemetry.vibration.{num_key} must be finite >= 0, got {vib[num_key]!r}"
            )
    if not (_is_num(vib["sample_rate_hz"]) and vib["sample_rate_hz"] > 0.0):
        raise ContractValidationError(
            f"telemetry.vibration.sample_rate_hz must be finite > 0, got {vib['sample_rate_hz']!r}"
        )
    if not isinstance(vib["valid"], bool):
        raise ContractValidationError(
            f"telemetry.vibration.valid must be bool, got {vib['valid']!r}"
        )

    loads = obj["loads"]
    if not isinstance(loads, list) or len(loads) != len(LOAD_IDS):
        raise ContractValidationError(
            f"telemetry.loads must be list of {len(LOAD_IDS)} items, got {type(loads).__name__}"
        )
    seen_ids: set[str] = set()
    for idx, item in enumerate(loads):
        load_obj = _require_dict(item, f"telemetry.loads[{idx}]")
        _require_keys(
            load_obj,
            ("id", "name", "priority", "voltage_v", "current_a", "power_w", "relay_on", "status"),
            f"telemetry.loads[{idx}]",
        )
        load_id = load_obj["id"]
        if load_id not in LOADS:
            raise ContractValidationError(f"telemetry.loads[{idx}].id unknown: {load_id!r}")
        if load_id in seen_ids:
            raise ContractValidationError(f"telemetry.loads duplicate id: {load_id!r}")
        seen_ids.add(load_id)
        if not _is_non_empty_str(load_obj["name"]):
            raise ContractValidationError(f"telemetry.loads[{idx}].name must be non-empty str")
        if not (_is_int(load_obj["priority"]) and 1 <= load_obj["priority"] <= 4):
            raise ContractValidationError(
                f"telemetry.loads[{idx}].priority must be int in 1..4, got {load_obj['priority']!r}"
            )
        for metric_key in ("voltage_v", "current_a", "power_w"):
            if not (_is_num(load_obj[metric_key]) and load_obj[metric_key] >= 0.0):
                raise ContractValidationError(
                    f"telemetry.loads[{idx}].{metric_key} must be finite >= 0, got {load_obj[metric_key]!r}"
                )
        if not isinstance(load_obj["relay_on"], bool):
            raise ContractValidationError(
                f"telemetry.loads[{idx}].relay_on must be bool, got {load_obj['relay_on']!r}"
            )
        if not _is_non_empty_str(load_obj["status"]):
            raise ContractValidationError(f"telemetry.loads[{idx}].status must be non-empty str")

    if seen_ids != set(LOAD_IDS):
        raise ContractValidationError(f"telemetry.loads missing canonical ids: {set(LOAD_IDS) - seen_ids}")

    safety = _require_dict(obj["local_safety"], "telemetry.local_safety")
    _require_keys(safety, ("tripped", "reason"), "telemetry.local_safety")
    if not isinstance(safety["tripped"], bool):
        raise ContractValidationError("telemetry.local_safety.tripped must be bool")
    if not isinstance(safety["reason"], str):
        raise ContractValidationError("telemetry.local_safety.reason must be str")


def validate_status_payload(payload: Any) -> None:
    """Validate an MQTT node online/LWT-offline status payload against PROJECT.md §2."""
    obj = _require_dict(payload, "status")
    _require_keys(obj, ("node", "status"), "status")
    if not _is_non_empty_str(obj["node"]):
        raise ContractValidationError("status.node must be a non-empty string")
    status = obj["status"]
    if status not in ("online", "offline"):
        raise ContractValidationError(f"status.status must be 'online' or 'offline', got {status!r}")
    if status == "online":
        _require_keys(obj, ("firmware_version",), "status(online)")
        if not _is_non_empty_str(obj["firmware_version"]):
            raise ContractValidationError("status.firmware_version must be non-empty string")
    else:
        _require_keys(obj, ("ts",), "status(offline)")
        ts_val = obj["ts"]
        if not ((_is_int(ts_val) and ts_val >= 0) or _is_iso8601_utc(ts_val)):
            raise ContractValidationError(
                f"status(offline).ts must be non-negative int (0 for LWT) or ISO-8601 UTC, got {ts_val!r}"
            )


def validate_cmd_payload(payload: Any, *, require_unexpired: bool = True) -> None:
    """Validate an MQTT command payload against PROJECT.md §2."""
    obj = _require_dict(payload, "cmd")
    _require_keys(
        obj,
        ("cmd_id", "ts", "epoch_ms", "expires_at_ms", "ttl_ms", "action", "target_load_id", "reason"),
        "cmd",
    )
    if not _is_uuid(obj["cmd_id"]):
        raise ContractValidationError(f"cmd.cmd_id must be a valid UUID string, got {obj['cmd_id']!r}")
    if not _is_iso8601_utc(obj["ts"]):
        raise ContractValidationError(f"cmd.ts must be ISO-8601 UTC, got {obj['ts']!r}")
    if not (_is_int(obj["epoch_ms"]) and obj["epoch_ms"] > 0):
        raise ContractValidationError(f"cmd.epoch_ms must be positive int, got {obj['epoch_ms']!r}")
    if not (_is_int(obj["expires_at_ms"]) and obj["expires_at_ms"] > 0):
        raise ContractValidationError(
            f"cmd.expires_at_ms must be positive int, got {obj['expires_at_ms']!r}"
        )
    if require_unexpired and obj["expires_at_ms"] <= obj["epoch_ms"]:
        raise ContractValidationError(
            f"cmd.expires_at_ms ({obj['expires_at_ms']}) must be > epoch_ms ({obj['epoch_ms']})"
        )
    if not (_is_int(obj["ttl_ms"]) and obj["ttl_ms"] > 0):
        raise ContractValidationError(f"cmd.ttl_ms must be positive int, got {obj['ttl_ms']!r}")
    action = obj["action"]
    if action not in CMD_ACTIONS:
        raise ContractValidationError(f"cmd.action must be one of {CMD_ACTIONS}, got {action!r}")
    target = obj["target_load_id"]
    if action in ("shed_load", "restore_load"):
        if target not in LOADS:
            raise ContractValidationError(
                f"cmd.target_load_id required in {LOAD_IDS} for {action}, got {target!r}"
            )
    elif target is not None and target not in LOADS:
        raise ContractValidationError(
            f"cmd.target_load_id must be None or in {LOAD_IDS}, got {target!r}"
        )
    if not _is_non_empty_str(obj["reason"]):
        raise ContractValidationError("cmd.reason must be a non-empty string")


def validate_ack_payload(payload: Any) -> None:
    """Validate an MQTT command acknowledgement payload against PROJECT.md §2."""
    obj = _require_dict(payload, "ack")
    _require_keys(obj, ("cmd_id", "node", "ts", "epoch_ms", "status", "relay_states", "detail"), "ack")
    if not _is_uuid(obj["cmd_id"]):
        raise ContractValidationError(f"ack.cmd_id must be a valid UUID string, got {obj['cmd_id']!r}")
    if not _is_non_empty_str(obj["node"]):
        raise ContractValidationError("ack.node must be a non-empty string")
    if not _is_iso8601_utc(obj["ts"]):
        raise ContractValidationError(f"ack.ts must be ISO-8601 UTC, got {obj['ts']!r}")
    if not (_is_int(obj["epoch_ms"]) and obj["epoch_ms"] > 0):
        raise ContractValidationError(f"ack.epoch_ms must be positive int, got {obj['epoch_ms']!r}")
    if obj["status"] not in ACK_STATUSES:
        raise ContractValidationError(
            f"ack.status must be one of {ACK_STATUSES}, got {obj['status']!r}"
        )
    relay_states = _require_dict(obj["relay_states"], "ack.relay_states")
    for load_id in LOAD_IDS:
        if load_id not in relay_states:
            raise ContractValidationError(f"ack.relay_states missing {load_id!r}")
        if not isinstance(relay_states[load_id], bool):
            raise ContractValidationError(
                f"ack.relay_states[{load_id!r}] must be bool, got {relay_states[load_id]!r}"
            )
    if not isinstance(obj["detail"], str):
        raise ContractValidationError("ack.detail must be a string")


def validate_policy_dict(policy: Any) -> None:
    """Validate YAML/REST policy configuration against PROJECT.md §3."""
    obj = _require_dict(policy, "policy")
    _require_keys(obj, ("total_power_cap_w", "quiet_hours", "loads", "thresholds", "approval"), "policy")
    if not (_is_num(obj["total_power_cap_w"]) and obj["total_power_cap_w"] > 0.0):
        raise ContractValidationError("policy.total_power_cap_w must be finite > 0")

    qh = _require_dict(obj["quiet_hours"], "policy.quiet_hours")
    _require_keys(
        qh,
        ("enabled", "start", "end", "timezone", "power_cap_w", "restricted_loads"),
        "policy.quiet_hours",
    )
    if not isinstance(qh["enabled"], bool):
        raise ContractValidationError("policy.quiet_hours.enabled must be bool")
    for key in ("start", "end", "timezone"):
        if not _is_non_empty_str(qh[key]):
            raise ContractValidationError(f"policy.quiet_hours.{key} must be non-empty string")
    if not (_is_num(qh["power_cap_w"]) and qh["power_cap_w"] > 0.0):
        raise ContractValidationError("policy.quiet_hours.power_cap_w must be finite > 0")
    if not isinstance(qh["restricted_loads"], list) or not all(
        isinstance(x, str) and x in LOADS for x in qh["restricted_loads"]
    ):
        raise ContractValidationError("policy.quiet_hours.restricted_loads must list canonical load IDs")

    loads = obj["loads"]
    if not isinstance(loads, list) or len(loads) != len(LOAD_IDS):
        raise ContractValidationError(f"policy.loads must list {len(LOAD_IDS)} loads")
    seen: set[str] = set()
    for idx, item in enumerate(loads):
        load_cfg = _require_dict(item, f"policy.loads[{idx}]")
        _require_keys(
            load_cfg,
            ("id", "name", "priority", "max_current_a", "sheddable", "critical"),
            f"policy.loads[{idx}]",
        )
        lid = load_cfg["id"]
        if lid not in LOADS or lid in seen:
            raise ContractValidationError(f"policy.loads[{idx}].id invalid or duplicate: {lid!r}")
        seen.add(lid)
        if not _is_non_empty_str(load_cfg["name"]):
            raise ContractValidationError(f"policy.loads[{idx}].name must be non-empty string")
        if not (_is_int(load_cfg["priority"]) and 1 <= load_cfg["priority"] <= 4):
            raise ContractValidationError(f"policy.loads[{idx}].priority must be int in 1..4")
        if not (_is_num(load_cfg["max_current_a"]) and load_cfg["max_current_a"] > 0.0):
            raise ContractValidationError(f"policy.loads[{idx}].max_current_a must be finite > 0")
        if not isinstance(load_cfg["sheddable"], bool) or not isinstance(load_cfg["critical"], bool):
            raise ContractValidationError(
                f"policy.loads[{idx}] sheddable/critical must be booleans"
            )

    th = _require_dict(obj["thresholds"], "policy.thresholds")
    th_keys = (
        "temperature_warn_c",
        "temperature_critical_c",
        "vibration_rms_warn_g",
        "vibration_rms_critical_g",
        "sensor_dropout_timeout_s",
        "network_loss_timeout_s",
    )
    _require_keys(th, th_keys, "policy.thresholds")
    for k in th_keys:
        if not (_is_num(th[k]) and th[k] > 0.0):
            raise ContractValidationError(f"policy.thresholds.{k} must be finite > 0")
    if th["temperature_critical_c"] < th["temperature_warn_c"]:
        raise ContractValidationError("policy.thresholds.temperature_critical_c < temperature_warn_c")
    if th["vibration_rms_critical_g"] < th["vibration_rms_warn_g"]:
        raise ContractValidationError(
            "policy.thresholds.vibration_rms_critical_g < vibration_rms_warn_g"
        )

    ap = _require_dict(obj["approval"], "policy.approval")
    _require_keys(ap, ("timeout_seconds", "safe_default_action"), "policy.approval")
    if not (_is_num(ap["timeout_seconds"]) and ap["timeout_seconds"] > 0.0):
        raise ContractValidationError("policy.approval.timeout_seconds must be finite > 0")
    if not _is_non_empty_str(ap["safe_default_action"]):
        raise ContractValidationError("policy.approval.safe_default_action must be non-empty string")


def validate_agent_output(payload: Any) -> None:
    """Validate structured AI agent output against PROJECT.md §3."""
    obj = _require_dict(payload, "agent_output")
    _require_keys(
        obj,
        (
            "diagnosis",
            "confidence",
            "evidence_timestamps",
            "recommended_action",
            "target_load_id",
            "reasoning",
            "mode",
        ),
        "agent_output",
    )
    if obj["diagnosis"] not in DIAGNOSIS_LABELS:
        raise ContractValidationError(
            f"agent_output.diagnosis must be one of {DIAGNOSIS_LABELS}, got {obj['diagnosis']!r}"
        )
    if not (_is_num(obj["confidence"]) and 0.0 <= float(obj["confidence"]) <= 1.0):
        raise ContractValidationError(
            f"agent_output.confidence must be finite in [0, 1], got {obj['confidence']!r}"
        )
    ev = obj["evidence_timestamps"]
    if not isinstance(ev, list) or len(ev) < 1 or not all(_is_iso8601_utc(item) for item in ev):
        raise ContractValidationError(
            "agent_output.evidence_timestamps must be a non-empty list of ISO-8601 UTC timestamps"
        )
    rec = obj["recommended_action"]
    valid_actions = (*CMD_ACTIONS, "none", "no_action", "escalate")
    if rec is not None and rec not in valid_actions:
        raise ContractValidationError(
            f"agent_output.recommended_action invalid: {rec!r} (expected None or {valid_actions})"
        )
    target = obj["target_load_id"]
    if target is not None and target not in LOADS:
        raise ContractValidationError(
            f"agent_output.target_load_id must be None or in {LOAD_IDS}, got {target!r}"
        )
    if not _is_non_empty_str(obj["reasoning"]):
        raise ContractValidationError("agent_output.reasoning must be non-empty string")
    if obj["mode"] not in AGENT_MODES:
        raise ContractValidationError(
            f"agent_output.mode must be one of {AGENT_MODES}, got {obj['mode']!r}"
        )


def validate_health_response(payload: Any) -> None:
    """Validate GET /api/health response."""
    obj = _require_dict(payload, "health")
    _require_keys(obj, ("status",), "health")
    if not _is_non_empty_str(obj["status"]):
        raise ContractValidationError("health.status must be a non-empty string")


def validate_incident_payload(payload: Any) -> None:
    """Validate an incident item from GET /api/incidents[/{id}]."""
    obj = _require_dict(payload, "incident")
    _require_keys(obj, ("id", "diagnosis", "confidence", "status"), "incident")
    if not (_is_int(obj["id"]) or _is_non_empty_str(obj["id"])):
        raise ContractValidationError(f"incident.id must be int or non-empty str, got {obj['id']!r}")
    if obj["diagnosis"] not in DIAGNOSIS_LABELS:
        raise ContractValidationError(
            f"incident.diagnosis must be in {DIAGNOSIS_LABELS}, got {obj['diagnosis']!r}"
        )
    if not (_is_num(obj["confidence"]) and 0.0 <= float(obj["confidence"]) <= 1.0):
        raise ContractValidationError("incident.confidence must be finite in [0, 1]")
    if not _is_non_empty_str(obj["status"]):
        raise ContractValidationError("incident.status must be non-empty string")
    has_ts = "ts" in obj and obj["ts"] is not None
    has_created_at = "created_at" in obj and obj["created_at"] is not None
    if not (has_ts or has_created_at):
        raise ContractValidationError("incident must contain ISO-8601 UTC 'ts' or 'created_at'")
    if has_ts and not _is_iso8601_utc(obj["ts"]):
        raise ContractValidationError(f"incident.ts must be ISO-8601 UTC, got {obj['ts']!r}")
    if has_created_at and not _is_iso8601_utc(obj["created_at"]):
        raise ContractValidationError(
            f"incident.created_at must be ISO-8601 UTC, got {obj['created_at']!r}"
        )


def validate_approval_payload(payload: Any) -> None:
    """Validate an approval queue item from GET /api/approvals."""
    obj = _require_dict(payload, "approval")
    _require_keys(obj, ("id", "action", "risk_level", "status"), "approval")
    if not (_is_int(obj["id"]) or _is_non_empty_str(obj["id"])):
        raise ContractValidationError(f"approval.id must be int or non-empty str, got {obj['id']!r}")
    if obj["action"] not in CMD_ACTIONS:
        raise ContractValidationError(f"approval.action must be in {CMD_ACTIONS}, got {obj['action']!r}")
    if obj["risk_level"] not in RISK_LEVELS:
        raise ContractValidationError(
            f"approval.risk_level must be in {RISK_LEVELS}, got {obj['risk_level']!r}"
        )
    if not _is_non_empty_str(obj["status"]):
        raise ContractValidationError("approval.status must be non-empty string")
    has_timeout = "timeout_seconds" in obj and _is_num(obj["timeout_seconds"]) and obj["timeout_seconds"] > 0
    has_expires = _is_non_empty_str(obj.get("expires_at"))
    if not (has_timeout or has_expires):
        raise ContractValidationError("approval must contain positive 'timeout_seconds' or 'expires_at'")


def validate_audit_entry(payload: Any) -> None:
    """Validate an immutable audit log entry from GET /api/audit."""
    obj = _require_dict(payload, "audit_entry")
    _require_keys(obj, ("id", "event_type", "severity", "source"), "audit_entry")
    if not (_is_int(obj["id"]) or _is_non_empty_str(obj["id"])):
        raise ContractValidationError(f"audit_entry.id must be int or non-empty str, got {obj['id']!r}")
    for key in ("event_type", "severity", "source"):
        if not _is_non_empty_str(obj[key]):
            raise ContractValidationError(f"audit_entry.{key} must be non-empty string")
    if not (_is_non_empty_str(obj.get("ts")) or _is_non_empty_str(obj.get("created_at"))):
        raise ContractValidationError("audit_entry must contain non-empty 'ts' or 'created_at'")
    has_text = False
    for field in ("detail", "message", "summary"):
        val = obj.get(field)
        if val is not None:
            if not _is_non_empty_str(val):
                raise ContractValidationError(
                    f"audit_entry.{field} must be a non-empty string when provided"
                )
            has_text = True
    if not has_text:
        raise ContractValidationError(
            "audit_entry must contain non-empty 'detail', 'message', or 'summary'"
        )
    if "details" in obj and obj["details"] is not None and not isinstance(obj["details"], dict):
        raise ContractValidationError("audit_entry.details must be a dict or None when provided")


def validate_latency_metrics(payload: Any) -> None:
    """Validate GET /api/metrics/latency response."""
    obj = _require_dict(payload, "latency_metrics")
    if "count" in obj:
        count_val = obj["count"]
        if not (_is_int(count_val) and count_val >= 0):
            raise ContractValidationError(
                f"latency_metrics.count must be a non-negative integer, got {count_val!r}"
            )
    elif "sample_count" in obj:
        count_val = obj["sample_count"]
        if not (_is_int(count_val) and count_val >= 0):
            raise ContractValidationError(
                f"latency_metrics.sample_count must be a non-negative integer, got {count_val!r}"
            )
    elif "samples" in obj:
        if isinstance(obj["samples"], list):
            raise ContractValidationError(
                "latency_metrics with list 'samples' must also provide non-negative integer 'sample_count' or 'count'"
            )
        count_val = obj["samples"]
        if not (_is_int(count_val) and count_val >= 0):
            raise ContractValidationError(
                f"latency_metrics.samples must be a list (with sample_count/count) or non-negative integer, got {count_val!r}"
            )
    else:
        raise ContractValidationError(
            "latency_metrics must contain non-negative integer 'count', 'sample_count', or 'samples'"
        )

    if "samples" in obj and ("count" in obj or "sample_count" in obj):
        if not isinstance(obj["samples"], list):
            raise ContractValidationError(
                f"latency_metrics.samples must be a list when count/sample_count is provided, got {obj['samples']!r}"
            )
        for idx, sample in enumerate(obj["samples"]):
            if not isinstance(sample, dict):
                raise ContractValidationError(
                    f"latency_metrics.samples[{idx}] must be a dict, got {type(sample).__name__}"
                )
            if "latency_ms" in sample and sample["latency_ms"] is not None:
                if not (_is_num(sample["latency_ms"]) and float(sample["latency_ms"]) >= 0.0):
                    raise ContractValidationError(
                        f"latency_metrics.samples[{idx}].latency_ms must be finite >= 0 or None, got {sample['latency_ms']!r}"
                    )

    metric_keys = (
        "latest_ms",
        "last_ms",
        "avg_ms",
        "mean_ms",
        "p50_ms",
        "p95_ms",
        "min_ms",
        "max_ms",
    )
    present = [k for k in metric_keys if k in obj]
    if not present:
        raise ContractValidationError(
            f"latency_metrics must contain at least one numeric metric from {metric_keys}"
        )
    for k in present:
        val = obj[k]
        if val is None and count_val == 0:
            continue
        if not (_is_num(val) and float(val) >= 0.0):
            raise ContractValidationError(f"latency_metrics.{k} must be finite >= 0, got {val!r}")


def validate_source_payload(payload: Any) -> None:
    """Validate GET/POST /api/source payload."""
    obj = _require_dict(payload, "source")
    _require_keys(obj, ("source",), "source")
    if obj["source"] not in SOURCES:
        raise ContractValidationError(
            f"source.source must be one of {SOURCES}, got {obj['source']!r}"
        )
    if "node" in obj and obj["node"] is not None:
        if obj["node"] not in NODES:
            raise ContractValidationError(f"source.node must be in {NODES}, got {obj['node']!r}")


def validate_stream_event(payload: Any) -> None:
    """Validate a WebSocket or SSE event envelope."""
    obj = _require_dict(payload, "stream_event")
    ev_type = obj.get("event") if "event" in obj else obj.get("type")
    if not _is_non_empty_str(ev_type):
        raise ContractValidationError("stream_event must contain non-empty 'event' or 'type'")
    if "data" not in obj and "payload" not in obj:
        raise ContractValidationError("stream_event must contain 'data' or 'payload'")
    if "ts" in obj and obj["ts"] is not None and not _is_non_empty_str(obj["ts"]):
        raise ContractValidationError("stream_event.ts must be non-empty string when present")


# ---------------------------------------------------------------------------
# Reference Risk Classification Oracle (PROJECT.md §3)
# ---------------------------------------------------------------------------


def classify_expected_risk(
    action: str,
    target_load_id: str | None,
    diagnosis: str,
    confidence: float,
) -> str:
    """Pure reference oracle implementing PROJECT.md §3 risk classification."""
    if action not in CMD_ACTIONS:
        raise ValueError(f"Unknown action {action!r}; expected one of {CMD_ACTIONS}")
    if diagnosis not in DIAGNOSIS_LABELS:
        raise ValueError(f"Unknown diagnosis {diagnosis!r}; expected one of {DIAGNOSIS_LABELS}")
    if not (_is_num(confidence) and 0.0 <= float(confidence) <= 1.0):
        raise ValueError(f"confidence must be finite in [0.0, 1.0], got {confidence!r}")
    if action in ("shed_load", "restore_load") and target_load_id not in LOADS:
        raise ValueError(f"action {action!r} requires canonical target_load_id, got {target_load_id!r}")
    if target_load_id is not None and target_load_id not in LOADS:
        raise ValueError(f"Unknown target_load_id {target_load_id!r}")

    conf = float(confidence)
    threshold = float(POLICY_DEFAULTS["confidence_threshold"])

    # High-risk overrides (fail-safe precedence)
    if action == "emergency_cutoff":
        return "high"
    if target_load_id is not None and (
        LOADS[target_load_id]["critical"] or LOADS[target_load_id]["priority"] == 1
    ):
        return "high"
    if diagnosis == "uncertain, escalate" or conf < threshold:
        return "high"

    # Low-risk actions
    if action == "ping":
        return "low"
    if action == "shed_load" and target_load_id is not None:
        spec = LOADS[target_load_id]
        if spec["sheddable"] and spec["priority"] >= 3:
            return "low"
        if spec["priority"] == 2:
            return "medium"

    # Medium-risk actions
    if action == "restore_load":
        return "medium"

    return "high"


# ---------------------------------------------------------------------------
# Synthetic Payload Builders (for Opaque-Box Injection & Self-Checks)
# ---------------------------------------------------------------------------


def _utc_now(epoch_ms: int | None = None) -> tuple[str, int]:
    if epoch_ms is None:
        epoch_ms = int(time.time() * 1000)
    dt = datetime.datetime.fromtimestamp(epoch_ms / 1000.0, tz=datetime.timezone.utc)
    return dt.isoformat().replace("+00:00", "Z"), epoch_ms


def build_telemetry_payload(
    *,
    site: str = SITE,
    node: str = "sim-01",
    source: str = "simulator",
    seq: int = 1,
    buffered: bool = False,
    bus_voltage_v: float = 12.0,
    temperature_c: float | None = 34.5,
    rms_g: float = 0.08,
    peak_g: float = 0.16,
    dominant_freq_hz: float = 25.0,
    vibration_valid: bool = True,
    currents_a: dict[str, float] | None = None,
    relay_states: dict[str, bool] | None = None,
    safety_tripped: bool = False,
    safety_reason: str = "",
    epoch_ms: int | None = None,
) -> dict[str, Any]:
    """Build a valid canonical telemetry payload conforming to PROJECT.md §2."""
    ts, ms = _utc_now(epoch_ms)
    default_currents = {"load_1": 1.2, "load_2": 2.4, "load_3": 1.8, "load_4": 0.9}
    if currents_a:
        default_currents.update(currents_a)
    default_relays = {lid: True for lid in LOAD_IDS}
    if relay_states:
        default_relays.update(relay_states)

    load_items: list[dict[str, Any]] = []
    total_power = 0.0
    for lid in LOAD_IDS:
        spec = LOADS[lid]
        relay_on = bool(default_relays[lid])
        current = float(default_currents[lid]) if relay_on else 0.0
        power = round(bus_voltage_v * current, 3)
        total_power += power
        load_items.append(
            {
                "id": lid,
                "name": spec["name"],
                "priority": spec["priority"],
                "voltage_v": round(bus_voltage_v, 3),
                "current_a": round(current, 3),
                "power_w": power,
                "relay_on": relay_on,
                "status": "on" if relay_on else "shed",
            }
        )

    return {
        "schema_version": "1.0",
        "site": site,
        "node": node,
        "source": source,
        "ts": ts,
        "epoch_ms": ms,
        "seq": seq,
        "buffered": buffered,
        "total_power_w": round(total_power, 3),
        "bus_voltage_v": round(bus_voltage_v, 3),
        "temperature_c": temperature_c,
        "vibration": {
            "rms_g": rms_g,
            "peak_g": peak_g,
            "dominant_freq_hz": dominant_freq_hz,
            "sample_rate_hz": 800,
            "valid": vibration_valid,
        },
        "loads": load_items,
        "local_safety": {
            "tripped": safety_tripped,
            "reason": safety_reason,
        },
    }


def build_status_payload(
    *,
    node: str = "sim-01",
    online: bool = True,
    firmware_version: str = "1.0.0",
    ts: int = 0,
) -> dict[str, Any]:
    """Build a canonical MQTT status payload (online or LWT offline)."""
    if online:
        return {
            "node": node,
            "status": "online",
            "firmware_version": firmware_version,
        }
    return {
        "node": node,
        "status": "offline",
        "ts": ts,
    }


def build_cmd_payload(
    *,
    action: str = "shed_load",
    target_load_id: str | None = "load_4",
    reason: str = "Total power exceeded policy cap",
    ttl_ms: int = 10000,
    cmd_id: str | None = None,
    epoch_ms: int | None = None,
    expires_at_ms: int | None = None,
) -> dict[str, Any]:
    """Build a canonical MQTT command payload."""
    ts, ms = _utc_now(epoch_ms)
    return {
        "cmd_id": cmd_id or str(uuid.uuid4()),
        "ts": ts,
        "epoch_ms": ms,
        "expires_at_ms": expires_at_ms if expires_at_ms is not None else ms + ttl_ms,
        "ttl_ms": ttl_ms,
        "action": action,
        "target_load_id": target_load_id,
        "reason": reason,
    }


def build_ack_payload(
    *,
    cmd_id: str | None = None,
    node: str = "sim-01",
    status: str = "ok",
    relay_states: dict[str, bool] | None = None,
    detail: str = "Command executed",
    epoch_ms: int | None = None,
) -> dict[str, Any]:
    """Build a canonical MQTT ack payload."""
    ts, ms = _utc_now(epoch_ms)
    states = {lid: True for lid in LOAD_IDS}
    if relay_states:
        states.update(relay_states)
    return {
        "cmd_id": cmd_id or str(uuid.uuid4()),
        "node": node,
        "ts": ts,
        "epoch_ms": ms,
        "status": status,
        "relay_states": states,
        "detail": detail,
    }


def build_agent_output(
    *,
    diagnosis: str = "overload",
    confidence: float = 0.88,
    evidence_timestamps: list[str] | None = None,
    recommended_action: str | None = "shed_load",
    target_load_id: str | None = "load_4",
    reasoning: str = "Total load demand exceeds 100 W cap while priority-4 load is active.",
    mode: str = "offline_fallback",
) -> dict[str, Any]:
    """Build a canonical AI agent structured output payload."""
    ts, _ = _utc_now()
    return {
        "diagnosis": diagnosis,
        "confidence": confidence,
        "evidence_timestamps": evidence_timestamps if evidence_timestamps is not None else [ts],
        "recommended_action": recommended_action,
        "target_load_id": target_load_id,
        "reasoning": reasoning,
        "mode": mode,
    }


# ---------------------------------------------------------------------------
# Opaque-Box Protocol Clients & Network/Workspace Probes
# ---------------------------------------------------------------------------


def optional_import(module_name: str) -> Any | None:
    """Import an optional third-party module lazily, returning None if absent."""
    try:
        return importlib.import_module(module_name)
    except ImportError:
        return None


def probe_tcp(host: str, port: int, timeout: float = 1.5) -> bool:
    """Return True if a TCP connection succeeds within ``timeout`` seconds."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1", "0.0.0.0"})


class GridGuardHttpClient:
    """Stdlib HTTP/JSON/SSE client for opaque-box FastAPI testing."""

    def __init__(self, base_url: str, timeout: float = 5.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        hostname = (urllib.parse.urlparse(self.base_url).hostname or "").lower()
        self._is_loopback = hostname in _LOOPBACK_HOSTS or hostname.startswith("127.")
        self._opener: urllib.request.OpenerDirector = (
            urllib.request.build_opener(urllib.request.ProxyHandler({}))
            if self._is_loopback
            else urllib.request.build_opener()
        )

    def _open(self, req: urllib.request.Request, *, timeout: float) -> Any:
        return self._opener.open(req, timeout=timeout)

    def _build_url(self, path: str, params: dict[str, Any] | None = None) -> str:
        rel = path if path.startswith("/") else f"/{path}"
        url = f"{self.base_url}{rel}"
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                url = f"{url}?{urllib.parse.urlencode(clean)}"
        return url

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, dict[str, str], Any]:
        url = self._build_url(path, params=params)
        req_headers = {"Accept": "application/json"}
        if headers:
            req_headers.update(headers)
        data: bytes | None = None
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")

        req = urllib.request.Request(url, data=data, headers=req_headers, method=method.upper())
        effective_timeout = self.timeout if timeout is None else timeout
        try:
            with self._open(req, timeout=effective_timeout) as resp:
                raw = resp.read()
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, resp_headers, self._decode_body(raw)
        except urllib.error.HTTPError as err:
            raw = err.read()
            err_headers = {k.lower(): v for k, v in err.headers.items()} if err.headers else {}
            return err.code, err_headers, self._decode_body(raw)

    @staticmethod
    def _decode_body(raw: bytes) -> Any:
        if not raw:
            return None
        text = raw.decode("utf-8", errors="replace")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text

    def get_json(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, Any]:
        status, _, body = self.request("GET", path, params=params, timeout=timeout)
        return status, body

    def post_json(
        self,
        path: str,
        payload: Any = None,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, Any]:
        status, _, body = self.request("POST", path, json_body=payload, params=params, timeout=timeout)
        return status, body

    def health_check(self, timeout: float = 1.5) -> tuple[bool, str]:
        """Probe GET /api/health without raising on connection errors."""
        try:
            status, body = self.get_json(REST_ENDPOINTS["health"], timeout=timeout)
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            return False, str(exc)
        if status != 200:
            return False, f"HTTP {status}: {body!r}"
        if not isinstance(body, dict):
            return False, f"Expected JSON object from /api/health, got {type(body).__name__}"
        return True, "ok"

    def read_sse_events(
        self,
        path: str = SSE_ENDPOINT,
        *,
        max_events: int = 5,
        timeout: float = 3.0,
    ) -> list[dict[str, Any]]:
        """Read up to ``max_events`` Server-Sent Events using stdlib urllib.

        Bypasses ``HTTP_PROXY``/``HTTPS_PROXY`` automatically for loopback targets.
        Raises ``urllib.error.HTTPError`` or ``urllib.error.URLError`` if the
        stream endpoint returns an HTTP error or cannot be reached. Once open,
        returns events collected so far on EOF, ``max_events``, or socket timeout.
        """
        url = self._build_url(path)
        req = urllib.request.Request(
            url,
            headers={"Accept": "text/event-stream", "Cache-Control": "no-cache"},
            method="GET",
        )
        events: list[dict[str, Any]] = []
        current_event = "message"
        data_lines: list[str] = []

        with self._open(req, timeout=timeout) as resp:
            deadline = time.monotonic() + timeout
            while len(events) < max_events and time.monotonic() < deadline:
                try:
                    raw_line = resp.readline()
                except TimeoutError:
                    break
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                if line == "":
                    if data_lines:
                        raw_data = "\n".join(data_lines)
                        try:
                            parsed: Any = json.loads(raw_data)
                        except json.JSONDecodeError:
                            parsed = raw_data
                        events.append({"event": current_event, "data": parsed})
                        current_event = "message"
                        data_lines = []
                    continue
                if line.startswith(":"):
                    continue
                if line.startswith("event:"):
                    current_event = line[6:].strip() or "message"
                elif line.startswith("data:"):
                    data_lines.append(line[5:].lstrip())
        return events


class WsProbeClient:
    """Opaque-box WebSocket client using optional ``websockets`` or stdlib RFC 6455."""

    @staticmethod
    def _ws_url(base_url: str, path: str = WS_ENDPOINT) -> str:
        parsed = urllib.parse.urlparse(base_url)
        scheme = "wss" if parsed.scheme == "https" else "ws"
        rel = path if path.startswith("/") else f"/{path}"
        return f"{scheme}://{parsed.netloc}{rel}"

    def connect_and_recv(
        self,
        base_url_or_ws_url: str,
        path: str = WS_ENDPOINT,
        *,
        max_frames: int = 3,
        timeout: float = 3.0,
    ) -> list[Any]:
        """Connect to WS endpoint and read up to ``max_frames`` text/JSON messages.

        Reassembles RFC 6455 fragmented data messages (``FIN=0`` followed by
        ``opcode=0x0`` continuation frames until ``FIN=1``) while replying to
        interleaved ``0x9`` Ping control frames with masked ``0xA`` Pongs.
        If the read deadline/socket timeout expires after collecting zero or
        more complete messages, returns the complete messages collected so far
        (discarding any incomplete trailing fragment).
        """
        ws_url = (
            base_url_or_ws_url
            if base_url_or_ws_url.startswith(("ws://", "wss://"))
            else self._ws_url(base_url_or_ws_url, path)
        )
        parsed = urllib.parse.urlparse(ws_url)
        if parsed.scheme != "ws":
            ws_mod = optional_import("websockets.sync.client")
            if ws_mod is None:
                raise RuntimeError("wss:// requires the optional 'websockets' package")
            frames: list[Any] = []
            with ws_mod.connect(ws_url, open_timeout=timeout, close_timeout=1.0) as sock:
                deadline = time.monotonic() + timeout
                while len(frames) < max_frames and time.monotonic() < deadline:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    try:
                        raw = sock.recv(timeout=remaining)
                    except TimeoutError:
                        break
                    frames.append(self._try_json(raw))
            return frames

        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        req_path = parsed.path or "/"
        if parsed.query:
            req_path = f"{req_path}?{parsed.query}"

        nonce = base64.b64encode(os.urandom(16)).decode("ascii")
        expected_accept = base64.b64encode(
            hashlib.sha1(
                (nonce + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
            ).digest()
        ).decode("ascii")

        handshake = (
            f"GET {req_path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {nonce}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")

        frames = []
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(handshake)
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    raise ConnectionError("WebSocket server closed before completing handshake")
                buf += chunk
            header_bytes, leftover = buf.split(b"\r\n\r\n", 1)
            header_text = header_bytes.decode("latin1")
            if "101" not in header_text.splitlines()[0]:
                raise ConnectionError(f"WebSocket handshake failed: {header_text.splitlines()[0]}")
            if f"sec-websocket-accept: {expected_accept}".lower() not in header_text.lower():
                raise ConnectionError("Invalid Sec-WebSocket-Accept header from server")

            reader = bytearray(leftover)
            deadline = time.monotonic() + timeout
            fragment_opcode: int | None = None
            fragment_chunks: list[bytes] = []

            while len(frames) < max_frames and time.monotonic() < deadline:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                sock.settimeout(remaining)
                try:
                    fin, opcode, payload = self._read_frame(sock, reader)
                except TimeoutError:
                    break

                if opcode == 0x8:  # Close
                    break
                if opcode == 0x9:  # Ping -> send masked Pong
                    self._send_masked_frame(sock, 0xA, payload)
                    continue
                if opcode == 0xA:  # Pong -> ignore
                    continue

                if opcode in (0x1, 0x2):
                    if fragment_opcode is not None:
                        raise ConnectionError(
                            "Received new WebSocket data frame before previous fragmented message completed"
                        )
                    if fin:
                        text = payload.decode("utf-8", errors="replace")
                        frames.append(self._try_json(text))
                    else:
                        fragment_opcode = opcode
                        fragment_chunks = [payload]
                    continue

                if opcode == 0x0:  # Continuation frame
                    if fragment_opcode is None:
                        raise ConnectionError("Received unexpected WebSocket continuation frame")
                    fragment_chunks.append(payload)
                    if fin:
                        full_payload = b"".join(fragment_chunks)
                        fragment_opcode = None
                        fragment_chunks = []
                        text = full_payload.decode("utf-8", errors="replace")
                        frames.append(self._try_json(text))
        return frames

    @staticmethod
    def _try_json(raw: Any) -> Any:
        if isinstance(raw, str):
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return raw
        return raw

    @staticmethod
    def _recv_exact(sock: socket.socket, reader: bytearray, count: int) -> bytes:
        while len(reader) < count:
            chunk = sock.recv(max(4096, count - len(reader)))
            if not chunk:
                raise EOFError("Unexpected EOF reading WebSocket frame")
            reader.extend(chunk)
        out = bytes(reader[:count])
        del reader[:count]
        return out

    @classmethod
    def _read_frame(cls, sock: socket.socket, reader: bytearray) -> tuple[bool, int, bytes]:
        b1, b2 = cls._recv_exact(sock, reader, 2)
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            (length,) = struct.unpack("!H", cls._recv_exact(sock, reader, 2))
        elif length == 127:
            (length,) = struct.unpack("!Q", cls._recv_exact(sock, reader, 8))
        mask_key = cls._recv_exact(sock, reader, 4) if masked else b""
        payload = cls._recv_exact(sock, reader, length)
        if masked:
            payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
        return fin, opcode, payload

    @staticmethod
    def _send_masked_frame(sock: socket.socket, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | (opcode & 0x0F)])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked_payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        sock.sendall(bytes(header) + masked_payload)


class MqttProbeClient:
    """Opaque-box MQTT client using lazy ``paho.mqtt.client`` or Mosquitto CLI fallback."""

    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port

    @staticmethod
    def has_paho() -> bool:
        return optional_import("paho.mqtt.client") is not None

    @staticmethod
    def has_cli() -> bool:
        return shutil.which("mosquitto_pub") is not None and shutil.which("mosquitto_sub") is not None

    def is_client_available(self) -> bool:
        return self.has_paho() or self.has_cli()

    def publish(
        self,
        topic: str,
        payload: dict[str, Any] | str | bytes,
        *,
        qos: int = 1,
        retain: bool = False,
        timeout: float = 3.0,
    ) -> None:
        raw = json.dumps(payload) if isinstance(payload, dict) else (
            payload.decode("utf-8") if isinstance(payload, bytes) else str(payload)
        )
        paho_mqtt = optional_import("paho.mqtt.client")
        if paho_mqtt is not None:
            callback_api = getattr(paho_mqtt, "CallbackAPIVersion", None)
            if callback_api is not None:
                client = paho_mqtt.Client(callback_api.VERSION2)
            else:
                client = paho_mqtt.Client()
            client.connect(self.host, self.port, keepalive=10)
            client.loop_start()
            try:
                info = client.publish(topic, raw, qos=qos, retain=retain)
                info.wait_for_publish(timeout=timeout)
            finally:
                client.loop_stop()
                client.disconnect()
            return

        pub_exe = shutil.which("mosquitto_pub")
        if pub_exe is None:
            raise RuntimeError("Neither paho-mqtt nor mosquitto_pub is available")
        cmd = [
            pub_exe,
            "-h",
            self.host,
            "-p",
            str(self.port),
            "-t",
            topic,
            "-q",
            str(qos),
            "-m",
            raw,
        ]
        if retain:
            cmd.append("-r")
        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=timeout)

    def subscribe_one(
        self,
        topic: str,
        *,
        qos: int = 1,
        timeout: float = 5.0,
    ) -> str | None:
        """Subscribe at ``qos`` (receives QoS 0 and QoS 1) and return first payload."""
        paho_mqtt = optional_import("paho.mqtt.client")
        if paho_mqtt is not None:
            received: list[str] = []
            callback_api = getattr(paho_mqtt, "CallbackAPIVersion", None)
            client = (
                paho_mqtt.Client(callback_api.VERSION2)
                if callback_api is not None
                else paho_mqtt.Client()
            )

            def _on_message(_c: Any, _u: Any, msg: Any) -> None:
                if not received:
                    received.append(msg.payload.decode("utf-8", errors="replace"))

            client.on_message = _on_message
            client.connect(self.host, self.port, keepalive=10)
            client.subscribe(topic, qos=qos)
            client.loop_start()
            try:
                deadline = time.monotonic() + timeout
                while not received and time.monotonic() < deadline:
                    time.sleep(0.05)
            finally:
                client.loop_stop()
                client.disconnect()
            return received[0] if received else None

        sub_exe = shutil.which("mosquitto_sub")
        if sub_exe is None:
            raise RuntimeError("Neither paho-mqtt nor mosquitto_sub is available")
        cmd = [
            sub_exe,
            "-h",
            self.host,
            "-p",
            str(self.port),
            "-t",
            topic,
            "-q",
            str(qos),
            "-C",
            "1",
            "-W",
            str(max(1, int(math.ceil(timeout)))),
        ]
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=timeout + 2.0)
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        return proc.stdout.splitlines()[0]


def probe_workspace_artifacts(
    backend_dir: Path,
    frontend_dir: Path,
    firmware_dir: Path,
) -> dict[str, Any]:
    """Inspect backend, frontend, and firmware worktree readiness without raising."""
    backend_files = {
        "pyproject": (backend_dir / "pyproject.toml").is_file(),
        "policy_yaml": (backend_dir / "config" / "policy.yaml").is_file(),
        "app_main": (backend_dir / "app" / "main.py").is_file(),
        "simulator": (backend_dir / "simulator" / "sensor_simulator.py").is_file(),
        "eval_results": (backend_dir / "eval" / "results.md").is_file(),
        "docker_compose": (backend_dir / "docker-compose.yml").is_file(),
        "env_example": (backend_dir / ".env.example").is_file(),
    }
    frontend_files = {
        "package_json": (frontend_dir / "package.json").is_file(),
        "src_dir": (frontend_dir / "src").is_dir(),
        "next_config": any(
            (frontend_dir / name).is_file()
            for name in ("next.config.ts", "next.config.mjs", "next.config.js")
        ),
    }
    firmware_files = {
        "platformio_ini": (firmware_dir / "platformio.ini").is_file(),
        "config_h": (firmware_dir / "include" / "config.h").is_file(),
        "main_cpp": (firmware_dir / "src" / "main.cpp").is_file(),
        "safety_h": (firmware_dir / "src" / "safety.h").is_file(),
        "hardware_pin_sheet": (firmware_dir / "hardware" / "pin_sheet.md").is_file(),
        "hardware_wiring_notes": (firmware_dir / "hardware" / "wiring_notes.md").is_file(),
        "hardware_fault_rig": (firmware_dir / "hardware" / "fault_rig_safety.md").is_file(),
    }
    return {
        "paths": {
            "backend_dir": str(backend_dir),
            "frontend_dir": str(frontend_dir),
            "firmware_dir": str(firmware_dir),
        },
        "backend": {
            "exists": backend_dir.is_dir(),
            "ready": backend_files["app_main"] and backend_files["policy_yaml"],
            "artifacts": backend_files,
        },
        "frontend": {
            "exists": frontend_dir.is_dir(),
            "ready": frontend_files["package_json"] and frontend_files["src_dir"],
            "artifacts": frontend_files,
        },
        "firmware": {
            "exists": firmware_dir.is_dir(),
            "ready": all(firmware_files.values()),
            "artifacts": firmware_files,
        },
    }


# ---------------------------------------------------------------------------
# Diagnostic Gatekeepers & Configuration
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class E2EConfig:
    """Frozen runtime configuration for dual-mode E2E execution."""

    live_mode: bool
    base_url: str
    mqtt_host: str
    mqtt_port: int
    site: str
    backend_dir: Path
    frontend_dir: Path
    firmware_dir: Path


def _gate_fail_or_skip(cfg: E2EConfig, message: str) -> None:
    if cfg.live_mode:
        pytest.fail(message)
    pytest.skip(f"Waiting for live service/module contract: {message}")


def require_live_backend(cfg: E2EConfig, timeout: float = 1.5) -> GridGuardHttpClient:
    """Return a connected ``GridGuardHttpClient`` or skip/fail with diagnostics."""
    client = GridGuardHttpClient(cfg.base_url, timeout=max(timeout, 5.0))
    ok, detail = client.health_check(timeout=timeout)
    if not ok:
        _gate_fail_or_skip(
            cfg,
            f"backend unreachable at {cfg.base_url}{REST_ENDPOINTS['health']} ({detail})",
        )
    return client


def require_live_mqtt(cfg: E2EConfig, timeout: float = 1.5) -> MqttProbeClient:
    """Return a ready ``MqttProbeClient`` or skip/fail with diagnostics."""
    client = MqttProbeClient(cfg.mqtt_host, cfg.mqtt_port)
    if not probe_tcp(cfg.mqtt_host, cfg.mqtt_port, timeout=timeout):
        _gate_fail_or_skip(
            cfg,
            f"MQTT broker unreachable at {cfg.mqtt_host}:{cfg.mqtt_port}",
        )
    if not client.is_client_available():
        _gate_fail_or_skip(
            cfg,
            "neither paho-mqtt nor mosquitto_pub/mosquitto_sub is available in this environment",
        )
    return client


def require_frontend_workspace(cfg: E2EConfig) -> Path:
    """Verify the Next.js front-end worktree has its required skeleton or skip/fail."""
    required = ("package.json", "src")
    missing = [name for name in required if not (cfg.frontend_dir / name).exists()]
    if missing:
        _gate_fail_or_skip(
            cfg,
            f"front-end Next.js workspace incomplete at {cfg.frontend_dir} (missing: {missing})",
        )
    return cfg.frontend_dir


def require_firmware_workspace(cfg: E2EConfig) -> Path:
    """Verify the ESP32 PlatformIO firmware worktree artifacts exist or skip/fail."""
    required = (
        "platformio.ini",
        "include/config.h",
        "src/main.cpp",
        "src/safety.h",
        "hardware/pin_sheet.md",
        "hardware/wiring_notes.md",
        "hardware/fault_rig_safety.md",
    )
    missing = [rel for rel in required if not (cfg.firmware_dir / rel).exists()]
    if missing:
        _gate_fail_or_skip(
            cfg,
            f"firmware workspace incomplete at {cfg.firmware_dir} (missing: {missing})",
        )
    return cfg.firmware_dir


def require_backend_artifact(cfg: E2EConfig, rel_path: str) -> Path:
    """Verify a backend file/artifact exists or skip/fail with contract diagnostics."""
    target = cfg.backend_dir / rel_path
    if not target.exists():
        _gate_fail_or_skip(
            cfg,
            f"backend artifact missing at {target}",
        )
    return target
