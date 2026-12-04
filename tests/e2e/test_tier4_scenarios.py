"""Tier 4 E2E real-world application scenarios and baseline evaluation tests (Scenarios 1–8).

Strictly opaque-box tests matching ``TEST_INFRA.md §4`` across normal operation,
all 6 fault/degradation scenarios, and automated evaluation vs threshold baseline.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable

import pytest

from tests.e2e.harness import (
    AGENT_MODES,
    DIAGNOSIS_LABELS,
    HARD_SAFETY_LIMITS,
    POLICY_DEFAULTS,
    REST_ENDPOINTS,
    E2EConfig,
    GridGuardHttpClient,
    build_status_payload,
    build_telemetry_payload,
    classify_expected_risk,
    mqtt_topic,
    probe_tcp,
    require_backend_artifact,
    require_firmware_workspace,
    require_frontend_workspace,
    require_live_backend,
    require_live_mqtt,
    validate_approval_payload,
    validate_audit_entry,
    validate_cmd_payload,
    validate_incident_payload,
    validate_latency_metrics,
    validate_source_payload,
    validate_status_payload,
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


def _poll_until(
    predicate: Callable[[], Any],
    *,
    timeout: float = 12.0,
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


# ---------------------------------------------------------------------------
# Scenario 1: Normal Operation
# ---------------------------------------------------------------------------


@pytest.mark.tier4
@pytest.mark.live_backend
@pytest.mark.live_mqtt
@pytest.mark.feature("F01")
@pytest.mark.feature("F03")
@pytest.mark.feature("F11")
def test_scenario_normal_operation(e2e_config: E2EConfig) -> None:
    """Scenario 1: Normal operation stays <100 W with 0 false alarms and 0 shed commands."""
    client = require_live_backend(e2e_config)
    mqtt_client = require_live_mqtt(e2e_config)

    prev_source = _switch_source(client, "simulator")
    try:
        _, inc_before_body = client.get_json(REST_ENDPOINTS["incidents"])
        before_ids = {str(x.get("id")) for x in _extract_items(inc_before_body)}

        cmd_topic = mqtt_topic(e2e_config.site, "sim-01", "cmd")
        shed_cmds: list[dict[str, Any]] = []
        stop_ev = threading.Event()

        def _watch_cmds() -> None:
            deadline = time.monotonic() + 4.0
            while not stop_ev.is_set() and time.monotonic() < deadline:
                raw = mqtt_client.subscribe_one(cmd_topic, qos=1, timeout=1.0)
                if raw:
                    try:
                        parsed = json.loads(raw)
                        if isinstance(parsed, dict) and parsed.get("action") in (
                            "shed_load",
                            "emergency_cutoff",
                        ):
                            shed_cmds.append(parsed)
                    except json.JSONDecodeError:
                        pass

        watcher = threading.Thread(target=_watch_cmds, daemon=True)
        watcher.start()

        st_sc, sc_body = client.post_json(
            REST_ENDPOINTS["simulator_scenario"],
            {"scenario": "normal"},
        )
        assert st_sc in (200, 201, 202), f"Scenario normal failed: {st_sc} {sc_body!r}"
        time.sleep(3.5)
        stop_ev.set()
        watcher.join(timeout=2.0)

        assert shed_cmds == [], f"Unexpected shed commands during normal scenario: {shed_cmds!r}"

        st_lat, latest = client.get_json(REST_ENDPOINTS["telemetry_latest"])
        assert st_lat == 200
        validate_telemetry_payload(latest)
        assert float(latest["total_power_w"]) <= float(POLICY_DEFAULTS["total_power_cap_w"])
        assert all(load["relay_on"] is True for load in latest["loads"])

        st_inc, inc_after_body = client.get_json(REST_ENDPOINTS["incidents"])
        assert st_inc == 200
        new_faults = [
            inc
            for inc in _extract_items(inc_after_body)
            if str(inc.get("id")) not in before_ids and inc.get("diagnosis") != "normal"
        ]
        assert new_faults == [], f"False-alarm incidents created during normal scenario: {new_faults!r}"
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Scenario 2: Overload & Priority Load Shedding
# ---------------------------------------------------------------------------


@pytest.mark.tier4
@pytest.mark.live_backend
@pytest.mark.live_mqtt
@pytest.mark.feature("F01")
@pytest.mark.feature("F03")
@pytest.mark.feature("F04")
@pytest.mark.feature("F06")
@pytest.mark.feature("F07")
@pytest.mark.feature("F08")
@pytest.mark.feature("F09")
@pytest.mark.feature("F11")
def test_scenario_overload_load_shedding(e2e_config: E2EConfig) -> None:
    """Scenario 2: Overload >100 W sheds load_4/load_3 first, preserves load_1, verifies recovery."""
    client = require_live_backend(e2e_config)
    mqtt_client = require_live_mqtt(e2e_config)

    prev_source = _switch_source(client, "simulator")
    try:
        cmd_topic = mqtt_topic(e2e_config.site, "sim-01", "cmd")
        captured_cmds: list[dict[str, Any]] = []
        stop_ev = threading.Event()

        def _capture_shed() -> None:
            deadline = time.monotonic() + 8.0
            while not stop_ev.is_set() and time.monotonic() < deadline:
                raw = mqtt_client.subscribe_one(cmd_topic, qos=1, timeout=1.5)
                if raw:
                    try:
                        parsed = json.loads(raw)
                        if isinstance(parsed, dict):
                            captured_cmds.append(parsed)
                    except json.JSONDecodeError:
                        pass

        watcher = threading.Thread(target=_capture_shed, daemon=True)
        watcher.start()

        st_sc, sc_body = client.post_json(
            REST_ENDPOINTS["simulator_scenario"],
            {"scenario": "overload"},
        )
        assert st_sc in (200, 201, 202), f"Scenario overload failed: {st_sc} {sc_body!r}"

        def _check_overload_mitigated() -> dict[str, Any] | None:
            st_lat, latest = client.get_json(REST_ENDPOINTS["telemetry_latest"])
            if st_lat != 200 or not isinstance(latest, dict):
                return None
            validate_telemetry_payload(latest)
            by_id = {item["id"]: item for item in latest["loads"]}
            low_shed = (not by_id["load_4"]["relay_on"]) or (not by_id["load_3"]["relay_on"])
            if not low_shed:
                return None
            if float(latest["total_power_w"]) > float(POLICY_DEFAULTS["total_power_cap_w"]):
                return None
            return latest

        mitigated = _poll_until(_check_overload_mitigated, timeout=15.0)
        stop_ev.set()
        watcher.join(timeout=2.0)

        assert mitigated is not None, "Expected overload shedding of load_4/load_3 and power <= 100 W"
        loads_by_id = {item["id"]: item for item in mitigated["loads"]}
        assert loads_by_id["load_1"]["relay_on"] is True, "Critical load_1 must remain ON"
        for cmd in captured_cmds:
            validate_cmd_payload(cmd, require_unexpired=False)
            assert cmd.get("target_load_id") != "load_1"

        st_inc, inc_body = client.get_json(REST_ENDPOINTS["incidents"])
        assert st_inc == 200
        overload_incs = [x for x in _extract_items(inc_body) if x.get("diagnosis") == "overload"]
        assert overload_incs, "Expected overload incident recorded"
        validate_incident_payload(overload_incs[0])

        st_lat_m, lat_body = client.get_json(REST_ENDPOINTS["metrics_latency"])
        assert st_lat_m == 200
        assert _assert_latency_valid(lat_body) >= 1
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Scenario 3: Rotor Imbalance
# ---------------------------------------------------------------------------


@pytest.mark.tier4
@pytest.mark.live_backend
@pytest.mark.live_mqtt
@pytest.mark.feature("F03")
@pytest.mark.feature("F05")
@pytest.mark.feature("F06")
@pytest.mark.feature("F07")
@pytest.mark.feature("F08")
@pytest.mark.feature("F11")
def test_scenario_rotor_imbalance(e2e_config: E2EConfig) -> None:
    """Scenario 3: 800 Hz FFT vibration spike -> rotor_imbalance -> medium approval -> recovery."""
    client = require_live_backend(e2e_config)
    require_live_mqtt(e2e_config)

    prev_source = _switch_source(client, "simulator")
    try:
        st_sc, sc_body = client.post_json(
            REST_ENDPOINTS["simulator_scenario"],
            {"scenario": "rotor_imbalance"},
        )
        assert st_sc in (200, 201, 202), f"Scenario rotor_imbalance failed: {st_sc} {sc_body!r}"

        inc = _poll_until(
            lambda: next(
                (
                    x
                    for x in _extract_items(client.get_json(REST_ENDPOINTS["incidents"])[1])
                    if x.get("diagnosis") == "rotor_imbalance"
                ),
                None,
            ),
            timeout=12.0,
        )
        assert inc is not None, "Expected rotor_imbalance incident"
        validate_incident_payload(inc)
        if "mode" in inc:
            assert inc["mode"] in AGENT_MODES

        approval = _poll_until(
            lambda: next(
                (
                    x
                    for x in _extract_items(client.get_json(REST_ENDPOINTS["approvals"])[1])
                    if x.get("status") == "pending" and x.get("risk_level") == "medium"
                ),
                None,
            ),
            timeout=10.0,
        )
        assert approval is not None, "Expected medium-risk approval queued for Primary Motor (load_2)"
        validate_approval_payload(approval)
        assert classify_expected_risk("shed_load", "load_2", "rotor_imbalance", 0.88) == "medium"

        st_app, _ = client.post_json(
            REST_ENDPOINTS["approval_approve"].format(id=approval["id"]),
            {},
        )
        assert st_app in (200, 201)

        recovered = _poll_until(
            lambda: (
                lambda res: res[1]
                if res[0] == 200
                and isinstance(res[1], dict)
                and any(
                    l["id"] == "load_2" and l["relay_on"] is False
                    for l in res[1].get("loads", [])
                )
                else None
            )(client.get_json(REST_ENDPOINTS["telemetry_latest"])),
            timeout=10.0,
        )
        assert recovered is not None, "Expected load_2 shed after medium-risk operator approval"
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Scenario 4: Overheating Protection & ESP32 Hysteresis Alignment
# ---------------------------------------------------------------------------


@pytest.mark.tier4
@pytest.mark.live_backend
@pytest.mark.live_mqtt
@pytest.mark.firmware
@pytest.mark.feature("F03")
@pytest.mark.feature("F04")
@pytest.mark.feature("F09")
@pytest.mark.feature("F11")
@pytest.mark.feature("F13")
def test_scenario_overheating_protection(e2e_config: E2EConfig) -> None:
    """Scenario 4: DS18B20 >=75 C triggers overheating protection aligned with 5 C hysteresis."""
    fw_dir = require_firmware_workspace(e2e_config)
    config_h = (fw_dir / "include" / "config.h").read_text(encoding="utf-8")
    safety_cpp = (fw_dir / "src" / "safety.cpp").read_text(encoding="utf-8")
    assert "75.0f" in config_h and "5.0f" in config_h
    assert "temp_hysteresis_c" in safety_cpp
    assert HARD_SAFETY_LIMITS["overtemp_c"] == 75.0
    assert HARD_SAFETY_LIMITS["temp_hysteresis_c"] == 5.0

    client = require_live_backend(e2e_config)
    require_live_mqtt(e2e_config)

    prev_source = _switch_source(client, "simulator")
    try:
        st_sc, sc_body = client.post_json(
            REST_ENDPOINTS["simulator_scenario"],
            {"scenario": "overheating"},
        )
        assert st_sc in (200, 201, 202), f"Scenario overheating failed: {st_sc} {sc_body!r}"

        inc = _poll_until(
            lambda: next(
                (
                    x
                    for x in _extract_items(client.get_json(REST_ENDPOINTS["incidents"])[1])
                    if x.get("diagnosis") == "overheating"
                ),
                None,
            ),
            timeout=12.0,
        )
        assert inc is not None, "Expected overheating diagnosis incident"
        validate_incident_payload(inc)

        st_loads, loads_body = client.get_json(REST_ENDPOINTS["loads"])
        assert st_loads == 200
        by_id = {item["id"]: item for item in _extract_items(loads_body)}
        if "load_1" in by_id:
            assert by_id["load_1"]["relay_on"] is True, "Cooling Fan (load_1) must stay ON"
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Scenario 5: Sensor Dropout (No False Physical Load Shedding)
# ---------------------------------------------------------------------------


@pytest.mark.tier4
@pytest.mark.live_backend
@pytest.mark.live_mqtt
@pytest.mark.feature("F03")
@pytest.mark.feature("F05")
@pytest.mark.feature("F09")
@pytest.mark.feature("F10")
@pytest.mark.feature("F11")
def test_scenario_sensor_dropout(e2e_config: E2EConfig) -> None:
    """Scenario 5: temperature_c=null / vibration.valid=false -> sensor_dropout without false shedding."""
    client = require_live_backend(e2e_config)
    mqtt_client = require_live_mqtt(e2e_config)

    prev_source = _switch_source(client, "simulator")
    try:
        cmd_topic = mqtt_topic(e2e_config.site, "sim-01", "cmd")
        false_sheds: list[dict[str, Any]] = []
        stop_ev = threading.Event()

        def _watch_false_sheds() -> None:
            deadline = time.monotonic() + 6.0
            while not stop_ev.is_set() and time.monotonic() < deadline:
                raw = mqtt_client.subscribe_one(cmd_topic, qos=1, timeout=1.0)
                if raw:
                    try:
                        parsed = json.loads(raw)
                        if isinstance(parsed, dict) and parsed.get("action") in (
                            "shed_load",
                            "emergency_cutoff",
                        ):
                            false_sheds.append(parsed)
                    except json.JSONDecodeError:
                        pass

        watcher = threading.Thread(target=_watch_false_sheds, daemon=True)
        watcher.start()

        st_sc, sc_body = client.post_json(
            REST_ENDPOINTS["simulator_scenario"],
            {"scenario": "sensor_dropout"},
        )
        assert st_sc in (200, 201, 202), f"Scenario sensor_dropout failed: {st_sc} {sc_body!r}"

        inc = _poll_until(
            lambda: next(
                (
                    x
                    for x in _extract_items(client.get_json(REST_ENDPOINTS["incidents"])[1])
                    if x.get("diagnosis") == "sensor_dropout"
                ),
                None,
            ),
            timeout=12.0,
        )
        stop_ev.set()
        watcher.join(timeout=2.0)

        assert inc is not None, "Expected sensor_dropout incident"
        validate_incident_payload(inc)
        assert false_sheds == [], f"Sensor dropout must not trigger false load shedding: {false_sheds!r}"

        st_aud, aud_body = client.get_json(REST_ENDPOINTS["audit"], params={"limit": 20})
        assert st_aud == 200
        entries = _extract_items(aud_body)
        assert entries
        for entry in entries:
            _assert_audit_entry_valid(entry)
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Scenario 6: Network Loss, Safe State & Ring Buffer Replay
# ---------------------------------------------------------------------------


@pytest.mark.tier4
@pytest.mark.live_backend
@pytest.mark.live_mqtt
@pytest.mark.firmware
@pytest.mark.feature("F01")
@pytest.mark.feature("F07")
@pytest.mark.feature("F09")
@pytest.mark.feature("F11")
@pytest.mark.feature("F13")
def test_scenario_network_loss_and_ring_buffer_replay(e2e_config: E2EConfig) -> None:
    """Scenario 6: LWT offline + comm-loss safe state + buffered=True ring-buffer flush."""
    fw_dir = require_firmware_workspace(e2e_config)
    config_h = (fw_dir / "include" / "config.h").read_text(encoding="utf-8")
    safety_cpp = (fw_dir / "src" / "safety.cpp").read_text(encoding="utf-8")
    assert "kRingBufferCapacity = 150U" in config_h
    assert "kCommLossTimeoutMs = 30000U" in config_h
    assert "CommLossShed" in safety_cpp
    assert HARD_SAFETY_LIMITS["ring_buffer_capacity"] == 150
    assert HARD_SAFETY_LIMITS["comm_loss_ms"] == 30000

    client = require_live_backend(e2e_config)
    mqtt_client = require_live_mqtt(e2e_config)

    prev_source = _switch_source(client, "simulator")
    try:
        st_sc, sc_body = client.post_json(
            REST_ENDPOINTS["simulator_scenario"],
            {"scenario": "network_loss"},
        )
        assert st_sc in (200, 201, 202), f"Scenario network_loss failed: {st_sc} {sc_body!r}"

        offline_lwt = build_status_payload(node="sim-01", online=False, ts=0)
        validate_status_payload(offline_lwt)
        mqtt_client.publish(mqtt_topic(e2e_config.site, "sim-01", "status"), offline_lwt, qos=1)
        time.sleep(0.5)

        online_status = build_status_payload(node="sim-01", online=True, firmware_version="1.0.0")
        validate_status_payload(online_status)
        mqtt_client.publish(mqtt_topic(e2e_config.site, "sim-01", "status"), online_status, qos=1)

        base_ms = int(time.time() * 1000) - 5000
        for idx in range(3):
            buffered_frame = build_telemetry_payload(
                site=e2e_config.site,
                node="sim-01",
                source="simulator",
                seq=9700 + idx,
                epoch_ms=base_ms + idx * 1000,
                buffered=True,
                relay_states={"load_1": True, "load_2": True, "load_3": False, "load_4": False},
            )
            validate_telemetry_payload(buffered_frame)
            mqtt_client.publish(
                mqtt_topic(e2e_config.site, "sim-01", "telemetry"),
                buffered_frame,
                qos=1,
            )
            time.sleep(0.05)

        replayed = _poll_until(
            lambda: any(
                item.get("buffered") is True
                for item in _extract_items(
                    client.get_json(REST_ENDPOINTS["telemetry_history"], params={"limit": 50})[1]
                )
            ),
            timeout=8.0,
        )
        assert replayed is True, "Expected buffered=True telemetry replay persisted in history"

        inc = _poll_until(
            lambda: next(
                (
                    x
                    for x in _extract_items(client.get_json(REST_ENDPOINTS["incidents"])[1])
                    if x.get("diagnosis") == "network_loss"
                ),
                None,
            ),
            timeout=10.0,
        )
        assert inc is not None, "Expected network_loss incident recorded"
        validate_incident_payload(inc)
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Scenario 7: Ambiguous Escalation & Safe-Default Timeout
# ---------------------------------------------------------------------------


@pytest.mark.tier4
@pytest.mark.live_backend
@pytest.mark.feature("F04")
@pytest.mark.feature("F05")
@pytest.mark.feature("F06")
@pytest.mark.feature("F10")
@pytest.mark.feature("F11")
def test_scenario_ambiguous_escalation_and_safe_default(e2e_config: E2EConfig) -> None:
    """Scenario 7: Ambiguous escalation queues high-risk approval and fires safe-default on 15s timeout."""
    client = require_live_backend(e2e_config)

    prev_source = _switch_source(client, "simulator")
    try:
        st_sc, sc_body = client.post_json(
            REST_ENDPOINTS["simulator_scenario"],
            {"scenario": "ambiguous_escalation"},
        )
        assert st_sc in (200, 201, 202), f"Scenario ambiguous_escalation failed: {st_sc} {sc_body!r}"

        inc = _poll_until(
            lambda: next(
                (
                    x
                    for x in _extract_items(client.get_json(REST_ENDPOINTS["incidents"])[1])
                    if x.get("diagnosis") == "uncertain, escalate" or float(x.get("confidence", 1.0)) < 0.75
                ),
                None,
            ),
            timeout=10.0,
        )
        assert inc is not None, "Expected uncertain/low-confidence escalation incident"
        validate_incident_payload(inc)
        assert inc["diagnosis"] in DIAGNOSIS_LABELS

        pending = _poll_until(
            lambda: next(
                (
                    x
                    for x in _extract_items(client.get_json(REST_ENDPOINTS["approvals"])[1])
                    if x.get("status") == "pending" and x.get("risk_level") == "high"
                ),
                None,
            ),
            timeout=8.0,
        )
        assert pending is not None, "Expected pending high-risk approval item"
        validate_approval_payload(pending)
        timeout_s = float(pending.get("timeout_seconds") or POLICY_DEFAULTS["approval"]["timeout_seconds"])

        # Do NOT approve — wait for safe-default timeout to trigger shed_lowest_priority
        resolved_item = _poll_until(
            lambda: next(
                (
                    x
                    for x in _extract_items(client.get_json(REST_ENDPOINTS["approvals"])[1])
                    if str(x.get("id")) == str(pending["id"]) and x.get("status") != "pending"
                ),
                None,
            ),
            timeout=timeout_s + 8.0,
            interval=0.5,
        )
        assert resolved_item is not None, (
            f"Approval {pending['id']} remained pending past {timeout_s}s safe-default timeout"
        )

        st_aud, aud_body = client.get_json(REST_ENDPOINTS["audit"], params={"limit": 30})
        assert st_aud == 200
        aud_items = _extract_items(aud_body)
        assert aud_items
        for entry in aud_items:
            _assert_audit_entry_valid(entry)
    finally:
        _switch_source(client, prev_source)


# ---------------------------------------------------------------------------
# Scenario 8: Automated Eval Harness vs Threshold Baseline, Switchover & Judge Mode
# ---------------------------------------------------------------------------


@pytest.mark.tier4
@pytest.mark.live_backend
@pytest.mark.frontend
@pytest.mark.feature("F02")
@pytest.mark.feature("F11")
@pytest.mark.feature("F12")
def test_eval_harness_vs_threshold_baseline_and_source_switchover(
    e2e_config: E2EConfig,
) -> None:
    """Scenario 8: Eval harness vs threshold baseline (`eval/results.md`), source toggle, Judge Mode."""
    eval_script = require_backend_artifact(e2e_config, "eval/run_eval.py")
    results_path = require_backend_artifact(e2e_config, "eval/results.md")
    fe_dir = require_frontend_workspace(e2e_config)
    client = require_live_backend(e2e_config)

    # 1. Execute automated evaluation harness as opaque-box CLI subprocess
    proc = subprocess.run(
        [sys.executable, str(eval_script)],
        cwd=str(e2e_config.backend_dir),
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert proc.returncode == 0, f"eval/run_eval.py failed:\n{proc.stdout}\n{proc.stderr}"
    assert results_path.is_file()
    md = results_path.read_text(encoding="utf-8")
    md_lower = md.lower()

    for expected_term in (
        "detection",
        "accuracy",
        "false",
        "peak",
        "verification",
        "baseline",
    ):
        assert expected_term in md_lower, f"eval/results.md missing metric section for {expected_term!r}"

    for scenario_fragment in ("normal", "overload", "rotor", "overheat", "dropout", "network"):
        assert scenario_fragment in md_lower, (
            f"eval/results.md missing scenario coverage for {scenario_fragment!r}"
        )

    # 2. Verify live simulator <-> esp32 source toggle
    prev_source = _switch_source(client, "simulator")
    try:
        _switch_source(client, "esp32")
        st_esp, esp_body = client.get_json(REST_ENDPOINTS["source"])
        assert st_esp == 200
        validate_source_payload(esp_body)
        assert esp_body["source"] == "esp32"

        _switch_source(client, "simulator")
        st_sim, sim_body = client.get_json(REST_ENDPOINTS["source"])
        assert st_sim == 200
        validate_source_payload(sim_body)
        assert sim_body["source"] == "simulator"
    finally:
        _switch_source(client, prev_source)

    # 3. Verify Judge Mode removes all control buttons (live /judge HTML + Vitest DOM check)
    if probe_tcp("127.0.0.1", 3000, timeout=1.0):
        fe_client = GridGuardHttpClient("http://127.0.0.1:3000", timeout=5.0)
        code, _, html = fe_client.request("GET", "/judge")
        assert code == 200 and isinstance(html, str)
        assert not re.search(r"<button\b", html, re.IGNORECASE)
    else:
        npx_exe = shutil.which("npx.cmd") or shutil.which("npx")
        if npx_exe is not None and (fe_dir / "node_modules").is_dir():
            fe_proc = subprocess.run(
                [npx_exe, "vitest", "run", "src/__tests__/judge-mode.test.tsx"],
                cwd=str(fe_dir),
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
            assert fe_proc.returncode == 0, (
                f"Judge Mode Vitest suite failed:\n{fe_proc.stdout}\n{fe_proc.stderr}"
            )
        else:
            judge_page = fe_dir / "src" / "app" / "judge" / "page.tsx"
            assert judge_page.is_file()
            assert "lockedJudgeRoute={true}" in judge_page.read_text(encoding="utf-8")
