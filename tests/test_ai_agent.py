from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.ai_agent import (
    AIAgentOrchestrator,
    AgentDiagnosisOutput,
    AgentToolExecutor,
)
from app.anomaly_detector import RollingBaselineAnomalyDetector
from app.config import LLM_PROVIDER_PRESETS, Settings
from app.database import configure_database, init_db
from app.policy_engine import PolicyEngine
from app.schemas import (
    AnomalyResult,
    DiagnosisLabel,
    LoadTelemetryPayload,
    LocalSafetyPayload,
    Severity,
    TelemetryPayload,
    VibrationPayload,
)

POLICY_PATH = Path(__file__).resolve().parents[1] / "config" / "policy.yaml"


def _make_telemetry(
    *,
    total_power_w: float = 64.8,
    temperature_c: float | None = 29.0,
    rms_g: float = 0.055,
    vib_valid: bool = True,
    tripped: bool = False,
    load_states: dict[str, tuple[float, bool, str]] | None = None,
) -> TelemetryPayload:
    defaults = {
        "load_1": (1.0, True, "on"),
        "load_2": (2.0, True, "on"),
        "load_3": (1.5, True, "on"),
        "load_4": (0.9, True, "on"),
    }
    if load_states:
        defaults.update(load_states)

    specs = [
        ("load_1", "Cooling Fan", 1),
        ("load_2", "Primary Motor", 2),
        ("load_3", "Aux Heater", 3),
        ("load_4", "Workshop Lamp", 4),
    ]
    loads = []
    for lid, name, prio in specs:
        curr, on, status = defaults[lid]
        loads.append(
            LoadTelemetryPayload(
                id=lid,
                name=name,
                priority=prio,
                voltage_v=12.0 if on else 0.0,
                current_a=curr if on else 0.0,
                power_w=round(12.0 * curr, 2) if on else 0.0,
                relay_on=on,
                status=status,
            )
        )

    return TelemetryPayload(
        site="lab1",
        node="sim-01",
        source="simulator",
        ts="2026-12-03T12:00:00Z",
        epoch_ms=1_700_000_000_000,
        seq=15,
        total_power_w=total_power_w,
        bus_voltage_v=12.0,
        temperature_c=temperature_c,
        vibration=VibrationPayload(
            rms_g=rms_g,
            peak_g=round(rms_g * 2.1, 4),
            dominant_freq_hz=100.0 if rms_g > 0.15 else 50.0,
            sample_rate_hz=800.0,
            valid=vib_valid,
        ),
        loads=loads,
        local_safety=LocalSafetyPayload(tripped=tripped, reason="over_temp" if tripped else ""),
    )


def _make_anomaly(
    *,
    detected: bool = True,
    diagnosis: DiagnosisLabel = DiagnosisLabel.OVERLOAD,
    confidence: float = 0.91,
    severity: Severity = Severity.WARNING,
    is_ambiguous: bool = False,
    findings: list[dict[str, Any]] | None = None,
) -> AnomalyResult:
    return AnomalyResult(
        detected=detected,
        diagnosis=diagnosis,
        confidence=confidence,
        severity=severity,
        summary=f"Synthetic {diagnosis.value} anomaly",
        evidence_timestamps=["2026-12-03T12:00:00Z"],
        z_scores={"total_power_w": 4.2},
        baseline_stats={"total_power_w": {"mean": 64.8, "std": 1.5, "count": 12.0}},
        rate_of_change={"total_power_w_per_s": 12.0},
        findings=findings
        if findings is not None
        else [
            {
                "diagnosis": diagnosis.value,
                "severity": severity.value,
                "confidence": confidence,
                "reason": "test",
            }
        ],
        is_ambiguous=is_ambiguous,
        warmup_complete=True,
    )


def test_settings_presets_and_overrides() -> None:
    for provider, preset in LLM_PROVIDER_PRESETS.items():
        s = Settings(llm_provider=f"  {provider.upper()}  ", policy_path=str(POLICY_PATH))
        assert s.llm_provider == provider
        assert s.resolved_llm_base_url == preset["base_url"]
        assert s.resolved_llm_model == preset["model"]

    custom = Settings(
        llm_provider="groq",
        llm_base_url="https://custom.example.com/v1/",
        llm_model="custom-model",
        policy_path=str(POLICY_PATH),
    )
    assert custom.resolved_llm_base_url == "https://custom.example.com/v1"
    assert custom.resolved_llm_model == "custom-model"


@pytest.mark.parametrize(
    ("provider", "api_key"),
    [
        ("groq", "test-groq-key"),
        ("gemini", "test-gemini-key"),
        ("openrouter", "test-openrouter-key"),
        ("ollama", ""),
    ],
)
def test_openai_compatible_providers_with_tool_calling_loop(
    provider: str,
    api_key: str,
    tmp_path: Path,
) -> None:
    db_file = tmp_path / f"{provider}.db"
    engine = configure_database(f"sqlite:///{db_file}")
    init_db(engine)
    policy_engine = PolicyEngine(POLICY_PATH)
    detector = RollingBaselineAnomalyDetector()
    telem = _make_telemetry(total_power_w=112.0)
    anomaly = _make_anomaly(diagnosis=DiagnosisLabel.OVERLOAD, confidence=0.92)

    seen_requests: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_requests.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("Authorization"),
                "body": body,
            }
        )
        if len(seen_requests) == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "get_policy_constraints",
                                            "arguments": "{}",
                                        },
                                    },
                                    {
                                        "id": "call_2",
                                        "type": "function",
                                        "function": {
                                            "name": "get_rolling_stats",
                                            "arguments": json.dumps({"node": "sim-01"}),
                                        },
                                    },
                                ],
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "diagnosis": "overload",
                                    "confidence": 0.93,
                                    "evidence_timestamps": ["2026-12-03T12:00:00Z"],
                                    "recommended_action": "shed_load",
                                    "target_load_id": "load_4",
                                    "reasoning": "Power exceeds cap; shedding lowest-priority load_4.",
                                }
                            ),
                        }
                    }
                ]
            },
        )

    settings = Settings(
        database_url=f"sqlite:///{db_file}",
        llm_provider=provider,  # type: ignore[arg-type]
        llm_api_key=api_key,
        policy_path=str(POLICY_PATH),
    )
    client = httpx.Client(transport=httpx.MockTransport(_handler))
    orchestrator = AIAgentOrchestrator(
        settings=settings,
        policy_engine=policy_engine,
        anomaly_detector=detector,
        engine=engine,
        http_client=client,
    )

    out = orchestrator.investigate(anomaly, telem, source="simulator", node="sim-01")
    assert isinstance(out, AgentDiagnosisOutput)
    assert out.mode == provider
    assert out.diagnosis == DiagnosisLabel.OVERLOAD
    assert out.confidence == pytest.approx(0.93)
    assert out.recommended_action == "shed_load"
    assert out.target_load_id == "load_4"
    assert len(seen_requests) == 2
    assert seen_requests[0]["url"].startswith(LLM_PROVIDER_PRESETS[provider]["base_url"])
    assert seen_requests[0]["body"]["model"] == LLM_PROVIDER_PRESETS[provider]["model"]
    if api_key:
        assert seen_requests[0]["auth"] == f"Bearer {api_key}"
    # Confirm second round contains tool outputs from read-only AgentToolExecutor
    tool_msgs = [m for m in seen_requests[1]["body"]["messages"] if m.get("role") == "tool"]
    assert len(tool_msgs) == 2
    assert "total_power_cap_w" in tool_msgs[0]["content"]
    engine.dispose()


def _daytime_policy_path(tmp_path: Path) -> Path:
    raw = POLICY_PATH.read_text(encoding="utf-8")
    # Ensure deterministic non-quiet-hours policy independent of UTC clock
    patched = raw.replace("enabled: true", "enabled: false", 1)
    p = tmp_path / "policy_daytime.yaml"
    p.write_text(patched, encoding="utf-8")
    return p


def test_cloud_provider_without_key_and_http_error_fall_back_to_offline(tmp_path: Path) -> None:
    policy_path = _daytime_policy_path(tmp_path)
    policy_engine = PolicyEngine(policy_path)
    detector = RollingBaselineAnomalyDetector()
    telem = _make_telemetry(total_power_w=115.0)
    anomaly = _make_anomaly(diagnosis=DiagnosisLabel.OVERLOAD, confidence=0.9)

    # Cloud provider with no API key skips network and runs offline_fallback
    no_key_settings = Settings(llm_provider="groq", llm_api_key="", policy_path=str(policy_path))
    orch_no_key = AIAgentOrchestrator(no_key_settings, policy_engine, detector)
    res_no_key = orch_no_key.investigate(anomaly, telem, source="simulator", node="sim-01")
    assert res_no_key.mode == "offline_fallback"
    assert res_no_key.diagnosis == DiagnosisLabel.OVERLOAD
    assert res_no_key.recommended_action == "shed_load"
    assert res_no_key.target_load_id == "load_4"

    # Keyed provider encountering HTTP 503 falls back cleanly to offline_fallback
    def _error_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "service unavailable"})

    keyed_settings = Settings(
        llm_provider="openrouter",
        llm_api_key="test-key",
        policy_path=str(policy_path),
    )
    orch_err = AIAgentOrchestrator(
        keyed_settings,
        policy_engine,
        detector,
        http_client=httpx.Client(transport=httpx.MockTransport(_error_handler)),
    )
    res_err = orch_err.investigate(anomaly, telem, source="simulator", node="sim-01")
    assert res_err.mode == "offline_fallback"
    assert res_err.diagnosis == DiagnosisLabel.OVERLOAD
    assert res_err.recommended_action == "shed_load"


@pytest.mark.parametrize(
    "bad_content",
    [
        "not json at all!!!",
        json.dumps({"diagnosis": "made_up_fault", "confidence": 0.95, "recommended_action": "none"}),
        json.dumps(
            {
                "diagnosis": "overload",
                "confidence": 0.62,
                "recommended_action": "shed_load",
                "target_load_id": "load_4",
                "reasoning": "low confidence",
            }
        ),
    ],
)
def test_llm_guardrails_escalate_invalid_or_low_confidence_responses(bad_content: str) -> None:
    policy_engine = PolicyEngine(POLICY_PATH)
    detector = RollingBaselineAnomalyDetector()
    telem = _make_telemetry(total_power_w=105.0)
    anomaly = _make_anomaly(diagnosis=DiagnosisLabel.OVERLOAD, confidence=0.88)

    def _handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": bad_content}}]},
        )

    settings = Settings(llm_provider="groq", llm_api_key="k", policy_path=str(POLICY_PATH))
    orch = AIAgentOrchestrator(
        settings,
        policy_engine,
        detector,
        http_client=httpx.Client(transport=httpx.MockTransport(_handler)),
    )
    out = orch.investigate(anomaly, telem, source="simulator", node="sim-01")
    assert out.diagnosis == DiagnosisLabel.UNCERTAIN_ESCALATE
    assert out.recommended_action == "none"
    assert out.target_load_id is None
    assert out.confidence < 0.75


def test_tool_executor_is_read_only_and_rejects_unknown_tools(tmp_path: Path) -> None:
    db_file = tmp_path / "tools.db"
    engine = configure_database(f"sqlite:///{db_file}")
    init_db(engine)
    policy_engine = PolicyEngine(POLICY_PATH)
    detector = RollingBaselineAnomalyDetector()
    telem = _make_telemetry(total_power_w=65.0)
    anomaly = _make_anomaly(detected=False, diagnosis=DiagnosisLabel.NORMAL, confidence=0.95)

    executor = AgentToolExecutor(
        policy_engine=policy_engine,
        anomaly_detector=detector,
        engine=engine,
        latest_telemetry=telem,
        latest_anomaly=anomaly,
    )
    assert len(json.loads(executor.execute_tool("get_recent_telemetry", {"node": "sim-01"}))) == 1
    assert json.loads(executor.execute_tool("get_policy_constraints", {}))["total_power_cap_w"] == 100.0
    assert len(json.loads(executor.execute_tool("get_load_states", {}))) == 4
    assert json.loads(executor.execute_tool("get_node_status", {"node": "sim-01"}))["status"] == "online"

    disallowed = json.loads(executor.execute_tool("publish_mqtt_command", {"action": "shed_load"}))
    assert "error" in disallowed
    engine.dispose()


def test_offline_diagnose_policy_aware_across_all_scenarios(tmp_path: Path) -> None:
    policy_path = _daytime_policy_path(tmp_path)
    policy_engine = PolicyEngine(policy_path)
    detector = RollingBaselineAnomalyDetector()
    settings = Settings(llm_provider="offline", policy_path=str(policy_path))
    orch = AIAgentOrchestrator(settings, policy_engine, detector)

    # 1. Normal
    out_normal = orch.investigate(
        _make_anomaly(detected=False, diagnosis=DiagnosisLabel.NORMAL, confidence=0.95),
        _make_telemetry(),
        "simulator",
        "sim-01",
    )
    assert out_normal.diagnosis == DiagnosisLabel.NORMAL
    assert out_normal.recommended_action == "none"

    # 2. Rotor imbalance while load_3 & load_4 are ON -> policy blocks direct load_2 shed, steps down load_4
    telem_all_on = _make_telemetry(rms_g=0.44)
    out_rotor_blocked = orch.investigate(
        _make_anomaly(diagnosis=DiagnosisLabel.ROTOR_IMBALANCE, confidence=0.88),
        telem_all_on,
        "simulator",
        "sim-01",
    )
    assert out_rotor_blocked.diagnosis == DiagnosisLabel.ROTOR_IMBALANCE
    assert out_rotor_blocked.recommended_action == "shed_load"
    assert out_rotor_blocked.target_load_id == "load_4"

    # Rotor imbalance once load_3 & load_4 are OFF -> sheds load_2 directly
    telem_lower_off = _make_telemetry(
        rms_g=0.44,
        load_states={"load_3": (0.0, False, "shed"), "load_4": (0.0, False, "shed")},
    )
    out_rotor_motor = orch.investigate(
        _make_anomaly(diagnosis=DiagnosisLabel.ROTOR_IMBALANCE, confidence=0.88),
        telem_lower_off,
        "simulator",
        "sim-01",
    )
    assert out_rotor_motor.recommended_action == "shed_load"
    assert out_rotor_motor.target_load_id == "load_2"

    # 3. Overheating warning vs critical
    out_heat_warn = orch.investigate(
        _make_anomaly(diagnosis=DiagnosisLabel.OVERHEATING, confidence=0.88, severity=Severity.WARNING),
        _make_telemetry(temperature_c=64.0),
        "simulator",
        "sim-01",
    )
    assert out_heat_warn.recommended_action == "shed_load"
    assert out_heat_warn.target_load_id == "load_4"

    out_heat_crit = orch.investigate(
        _make_anomaly(diagnosis=DiagnosisLabel.OVERHEATING, confidence=0.96, severity=Severity.CRITICAL),
        _make_telemetry(temperature_c=76.0),
        "simulator",
        "sim-01",
    )
    assert out_heat_crit.recommended_action == "emergency_cutoff"

    # 4. Sensor dropout & network loss -> no blind actuation
    out_drop = orch.investigate(
        _make_anomaly(diagnosis=DiagnosisLabel.SENSOR_DROPOUT, confidence=0.94),
        _make_telemetry(temperature_c=None, vib_valid=False),
        "simulator",
        "sim-01",
    )
    assert out_drop.recommended_action == "none"

    out_net = orch.investigate(
        _make_anomaly(diagnosis=DiagnosisLabel.NETWORK_LOSS, confidence=0.98, severity=Severity.CRITICAL),
        None,
        "simulator",
        "sim-01",
    )
    assert out_net.recommended_action == "none"

    # 5. Ambiguous escalation -> uncertain, escalate
    out_amb = orch.investigate(
        _make_anomaly(
            diagnosis=DiagnosisLabel.OVERHEATING,
            confidence=0.68,
            severity=Severity.CRITICAL,
            is_ambiguous=True,
            findings=[
                {"diagnosis": "overheating", "severity": "critical", "confidence": 0.9, "reason": "hot"},
                {"diagnosis": "rotor_imbalance", "severity": "warning", "confidence": 0.88, "reason": "vib"},
            ],
        ),
        _make_telemetry(temperature_c=68.0, rms_g=0.52),
        "simulator",
        "sim-01",
    )
    assert out_amb.diagnosis == DiagnosisLabel.UNCERTAIN_ESCALATE
    assert out_amb.confidence < 0.75


def test_tool_executor_rejects_non_finite_limit_and_constants(tmp_path: Path) -> None:
    db_file = tmp_path / "tools_nf.db"
    engine = configure_database(f"sqlite:///{db_file}")
    init_db(engine)
    policy_engine = PolicyEngine(POLICY_PATH)
    detector = RollingBaselineAnomalyDetector()
    telem = _make_telemetry(total_power_w=108.0)
    anomaly = _make_anomaly(diagnosis=DiagnosisLabel.OVERLOAD, confidence=0.9)

    executor = AgentToolExecutor(
        policy_engine=policy_engine,
        anomaly_detector=detector,
        engine=engine,
        latest_telemetry=telem,
        latest_anomaly=anomaly,
    )

    for bad_args in (
        '{"node": "sim-01", "limit": 1e309}',
        '{"node": "sim-01", "limit": Infinity}',
        '{"node": "sim-01", "limit": -Infinity}',
        '{"node": "sim-01", "limit": NaN}',
        '{"node": "sim-01", "limit": "inf"}',
        '{"node": "sim-01", "limit": true}',
        '{"node": "sim-01", "limit": "not_a_number"}',
        {"node": "sim-01", "limit": float("inf")},
    ):
        res = json.loads(executor.execute_tool("get_recent_telemetry", bad_args))
        assert "error" in res

    # Also verify orchestrator tool-calling loop handles 1e309 cleanly without crashing
    calls = 0

    def _handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_inf",
                                        "type": "function",
                                        "function": {
                                            "name": "get_recent_telemetry",
                                            "arguments": '{"node": "sim-01", "limit": 1e309}',
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "diagnosis": "overload",
                                    "confidence": 0.91,
                                    "evidence_timestamps": ["2026-12-03T12:00:00Z"],
                                    "recommended_action": "shed_load",
                                    "target_load_id": "load_4",
                                    "reasoning": "Recovered cleanly after tool error.",
                                }
                            ),
                        }
                    }
                ]
            },
        )

    settings = Settings(
        database_url=f"sqlite:///{db_file}",
        llm_provider="groq",
        llm_api_key="test-key",
        policy_path=str(POLICY_PATH),
    )
    orch = AIAgentOrchestrator(
        settings,
        policy_engine,
        detector,
        engine=engine,
        http_client=httpx.Client(transport=httpx.MockTransport(_handler)),
    )
    out = orch.investigate(anomaly, telem, source="simulator", node="sim-01")
    assert out.diagnosis == DiagnosisLabel.OVERLOAD
    assert out.recommended_action == "shed_load"
    engine.dispose()


def test_llm_guardrail_escalates_normal_low_confidence_and_clears_contradictory_action() -> None:
    policy_engine = PolicyEngine(POLICY_PATH)
    detector = RollingBaselineAnomalyDetector()
    telem = _make_telemetry(total_power_w=105.0)
    anomaly = _make_anomaly(diagnosis=DiagnosisLabel.OVERLOAD, confidence=0.88)

    # Case 1: diagnosis="normal", confidence=0.2, recommended_action="emergency_cutoff" -> must escalate
    def _low_conf_normal(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "diagnosis": "normal",
                                    "confidence": 0.2,
                                    "evidence_timestamps": ["2026-12-03T12:00:00Z"],
                                    "recommended_action": "emergency_cutoff",
                                    "target_load_id": None,
                                    "reasoning": "Contradictory low-confidence response",
                                }
                            ),
                        }
                    }
                ]
            },
        )

    settings = Settings(llm_provider="groq", llm_api_key="k", policy_path=str(POLICY_PATH))
    orch1 = AIAgentOrchestrator(
        settings,
        policy_engine,
        detector,
        http_client=httpx.Client(transport=httpx.MockTransport(_low_conf_normal)),
    )
    out1 = orch1.investigate(anomaly, telem, source="simulator", node="sim-01")
    assert out1.diagnosis == DiagnosisLabel.UNCERTAIN_ESCALATE
    assert out1.confidence < 0.75
    assert out1.recommended_action == "none"
    assert out1.target_load_id is None

    # Case 2: diagnosis="normal", confidence=0.92, recommended_action="shed_load" -> forces action="none"
    def _high_conf_normal_with_action(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "diagnosis": "normal",
                                    "confidence": 0.92,
                                    "evidence_timestamps": ["2026-12-03T12:00:00Z"],
                                    "recommended_action": "shed_load",
                                    "target_load_id": "load_4",
                                    "reasoning": "Everything looks normal but shed anyway",
                                }
                            ),
                        }
                    }
                ]
            },
        )

    orch2 = AIAgentOrchestrator(
        settings,
        policy_engine,
        detector,
        http_client=httpx.Client(transport=httpx.MockTransport(_high_conf_normal_with_action)),
    )
    out2 = orch2.investigate(anomaly, telem, source="simulator", node="sim-01")
    assert out2.diagnosis == DiagnosisLabel.NORMAL
    assert out2.recommended_action == "none"
    assert out2.target_load_id is None
