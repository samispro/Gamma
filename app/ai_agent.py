from __future__ import annotations

import json
import logging
import math
import re
from typing import Any, Literal

import httpx
from pydantic import Field
from sqlalchemy import Engine
from sqlmodel import Session, select

from app.anomaly_detector import RollingBaselineAnomalyDetector
from app.config import Settings
from app.models import LoadState, NodeStatus, TelemetryRecord
from app.policy_engine import PolicyEngine
from app.schemas import (
    AnomalyResult,
    CommandAction,
    DiagnosisLabel,
    FiniteFloat,
    Severity,
    StrictBaseModel,
    TelemetryPayload,
)
from app.stream import utc_now_iso

logger = logging.getLogger(__name__)

ALLOWED_ACTIONS: tuple[str, ...] = (
    "shed_load",
    "restore_load",
    "emergency_cutoff",
    "ping",
    "none",
)

ALLOWED_MODES: tuple[str, ...] = (
    "groq",
    "gemini",
    "openrouter",
    "ollama",
    "offline_fallback",
)


class AgentDiagnosisOutput(StrictBaseModel):
    diagnosis: DiagnosisLabel
    confidence: FiniteFloat = Field(ge=0.0, le=1.0)
    evidence_timestamps: list[str] = Field(default_factory=list)
    recommended_action: Literal[
        "shed_load",
        "restore_load",
        "emergency_cutoff",
        "ping",
        "none",
    ]
    target_load_id: str | None = None
    reasoning: str
    mode: Literal[
        "groq",
        "gemini",
        "openrouter",
        "ollama",
        "offline_fallback",
    ] = "offline_fallback"


OPENAI_TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_recent_telemetry",
            "description": "Read-only lookup of recent telemetry records for a GridGuard node.",
            "parameters": {
                "type": "object",
                "properties": {
                    "node": {
                        "type": "string",
                        "description": "Node identifier (e.g. 'sim-01' or 'esp32-01').",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of recent records to return (1-50).",
                        "default": 10,
                    },
                },
                "required": ["node"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_rolling_stats",
            "description": "Read-only lookup of Python-computed rolling baseline stats, z-scores, and rates of change for a node.",
            "parameters": {
                "type": "object",
                "properties": {
                    "node": {
                        "type": "string",
                        "description": "Node identifier (e.g. 'sim-01' or 'esp32-01').",
                    },
                },
                "required": ["node"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_policy_constraints",
            "description": "Read-only lookup of deterministic YAML safety policy caps, quiet hours, thresholds, and load priorities.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_load_states",
            "description": "Read-only lookup of current electrical load relay states, power, current, and priority.",
            "parameters": {
                "type": "object",
                "properties": {
                    "source": {
                        "type": "string",
                        "description": "Optional source filter ('simulator' or 'esp32').",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_node_status",
            "description": "Read-only lookup of node online/offline connectivity status and last-seen timestamp.",
            "parameters": {
                "type": "object",
                "properties": {
                    "node": {
                        "type": "string",
                        "description": "Node identifier (e.g. 'sim-01' or 'esp32-01').",
                    },
                },
                "required": ["node"],
            },
        },
    },
]


def _reject_non_finite_json_constant(const: str) -> Any:
    raise ValueError(f"Non-finite JSON constant not allowed: {const}")


class AgentToolExecutor:
    """Strictly read-only diagnostic tool executor for the AI agent."""

    def __init__(
        self,
        policy_engine: PolicyEngine,
        anomaly_detector: RollingBaselineAnomalyDetector,
        engine: Engine | None = None,
        latest_telemetry: TelemetryPayload | None = None,
        latest_anomaly: AnomalyResult | None = None,
    ) -> None:
        self._policy_engine = policy_engine
        self._anomaly_detector = anomaly_detector
        self._engine = engine
        self._latest_telemetry = latest_telemetry
        self._latest_anomaly = latest_anomaly

    def get_recent_telemetry(self, node: str, limit: int = 10) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or (isinstance(limit, float) and not math.isfinite(limit)):
            raise ValueError(f"Invalid non-finite or boolean limit: {limit!r}")
        clamped_limit = max(1, min(int(limit), 50))
        records: list[dict[str, Any]] = []

        if self._engine is not None:
            with Session(self._engine) as session:
                stmt = (
                    select(TelemetryRecord)
                    .where(TelemetryRecord.node == node)
                    .order_by(TelemetryRecord.epoch_ms.desc())
                    .limit(clamped_limit)
                )
                rows = session.exec(stmt).all()
                for row in rows:
                    try:
                        loads = json.loads(row.loads_json or "[]")
                    except json.JSONDecodeError:
                        loads = []
                    records.append(
                        {
                            "ts": row.ts,
                            "epoch_ms": row.epoch_ms,
                            "source": row.source,
                            "node": row.node,
                            "total_power_w": row.total_power_w,
                            "bus_voltage_v": row.bus_voltage_v,
                            "temperature_c": row.temperature_c,
                            "vib_rms_g": row.vib_rms_g,
                            "vib_peak_g": row.vib_peak_g,
                            "vib_dominant_freq_hz": row.vib_dominant_freq_hz,
                            "vib_valid": row.vib_valid,
                            "local_safety_tripped": row.local_safety_tripped,
                            "local_safety_reason": row.local_safety_reason,
                            "anomaly_diagnosis": row.anomaly_diagnosis,
                            "anomaly_severity": row.anomaly_severity,
                            "loads": loads,
                        }
                    )

        if not records and self._latest_telemetry is not None and self._latest_telemetry.node == node:
            t = self._latest_telemetry
            records.append(
                {
                    "ts": t.ts,
                    "epoch_ms": t.epoch_ms,
                    "source": t.source.value,
                    "node": t.node,
                    "total_power_w": t.total_power_w,
                    "bus_voltage_v": t.bus_voltage_v,
                    "temperature_c": t.temperature_c,
                    "vib_rms_g": t.vibration.rms_g,
                    "vib_peak_g": t.vibration.peak_g,
                    "vib_dominant_freq_hz": t.vibration.dominant_freq_hz,
                    "vib_valid": t.vibration.valid,
                    "local_safety_tripped": t.local_safety.tripped,
                    "local_safety_reason": t.local_safety.reason,
                    "anomaly_diagnosis": (
                        self._latest_anomaly.diagnosis.value
                        if self._latest_anomaly is not None
                        else "normal"
                    ),
                    "anomaly_severity": (
                        self._latest_anomaly.severity.value
                        if self._latest_anomaly is not None
                        else "info"
                    ),
                    "loads": [load.model_dump() for load in t.loads],
                }
            )

        return records

    def get_rolling_stats(self, node: str) -> dict[str, Any]:
        baseline_stats = self._anomaly_detector.get_baseline_snapshot(node)
        anomaly = self._latest_anomaly
        return {
            "node": node,
            "baseline_stats": baseline_stats,
            "z_scores": dict(anomaly.z_scores) if anomaly is not None else {},
            "rate_of_change": dict(anomaly.rate_of_change) if anomaly is not None else {},
            "findings": list(anomaly.findings) if anomaly is not None else [],
            "is_ambiguous": anomaly.is_ambiguous if anomaly is not None else False,
            "warmup_complete": anomaly.warmup_complete if anomaly is not None else False,
        }

    def get_policy_constraints(self) -> dict[str, Any]:
        cfg = self._policy_engine.config
        return {
            "total_power_cap_w": cfg.total_power_cap_w,
            "effective_power_cap_w": self._policy_engine.effective_power_cap_w(),
            "quiet_hours_active": self._policy_engine.is_quiet_hours(),
            "quiet_hours": cfg.quiet_hours.model_dump(),
            "thresholds": cfg.thresholds.model_dump(),
            "approval": cfg.approval.model_dump(),
            "loads": [load.model_dump() for load in cfg.loads],
        }

    def get_load_states(self, source: str | None = None) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        if self._engine is not None:
            with Session(self._engine) as session:
                stmt = select(LoadState)
                if source:
                    stmt = stmt.where(LoadState.source == source)
                stmt = stmt.order_by(LoadState.priority, LoadState.load_id)
                rows = session.exec(stmt).all()
                for row in rows:
                    results.append(
                        {
                            "load_id": row.load_id,
                            "source": row.source,
                            "node": row.node,
                            "name": row.name,
                            "priority": row.priority,
                            "critical": row.critical,
                            "sheddable": row.sheddable,
                            "max_current_a": row.max_current_a,
                            "voltage_v": row.voltage_v,
                            "current_a": row.current_a,
                            "power_w": row.power_w,
                            "relay_on": row.relay_on,
                            "status": row.status,
                        }
                    )

        if not results and self._latest_telemetry is not None:
            t = self._latest_telemetry
            if source is None or t.source.value == source:
                for load in t.loads:
                    cfg = self._policy_engine.get_load_config(load.id)
                    results.append(
                        {
                            "load_id": load.id,
                            "source": t.source.value,
                            "node": t.node,
                            "name": load.name,
                            "priority": cfg.priority if cfg is not None else load.priority,
                            "critical": cfg.critical if cfg is not None else False,
                            "sheddable": cfg.sheddable if cfg is not None else True,
                            "max_current_a": cfg.max_current_a if cfg is not None else 0.0,
                            "voltage_v": load.voltage_v,
                            "current_a": load.current_a,
                            "power_w": load.power_w,
                            "relay_on": load.relay_on,
                            "status": load.status,
                        }
                    )

        return results

    def get_node_status(self, node: str) -> dict[str, Any]:
        if self._engine is not None:
            with Session(self._engine) as session:
                row = session.get(NodeStatus, node)
                if row is not None:
                    return {
                        "node": row.node,
                        "source": row.source,
                        "status": row.status,
                        "firmware_version": row.firmware_version,
                        "last_seen_epoch_ms": row.last_seen_epoch_ms,
                        "updated_at": row.updated_at.isoformat(),
                    }
        if self._latest_telemetry is not None and self._latest_telemetry.node == node:
            return {
                "node": node,
                "source": self._latest_telemetry.source.value,
                "status": "online",
                "firmware_version": None,
                "last_seen_epoch_ms": self._latest_telemetry.epoch_ms,
            }
        return {
            "node": node,
            "source": None,
            "status": "unknown",
            "firmware_version": None,
            "last_seen_epoch_ms": 0,
        }

    def execute_tool(self, name: str, arguments: dict[str, Any] | str | None = None) -> str:
        parsed_args: dict[str, Any]
        if isinstance(arguments, str):
            raw = arguments.strip()
            if raw:
                try:
                    loaded = json.loads(raw, parse_constant=_reject_non_finite_json_constant)
                    parsed_args = loaded if isinstance(loaded, dict) else {}
                except (json.JSONDecodeError, ValueError):
                    return json.dumps({"error": f"Invalid JSON arguments for tool {name}"})
            else:
                parsed_args = {}
        elif isinstance(arguments, dict):
            parsed_args = arguments
        else:
            parsed_args = {}

        if name == "get_recent_telemetry":
            node = str(parsed_args.get("node", "")).strip()
            if not node:
                return json.dumps({"error": "Missing required argument 'node'"})
            limit_raw = parsed_args.get("limit", 10)
            if limit_raw is None:
                limit = 10
            elif isinstance(limit_raw, bool):
                return json.dumps(
                    {"error": f"Invalid boolean 'limit' argument for tool {name}"}
                )
            elif isinstance(limit_raw, float) and not math.isfinite(limit_raw):
                return json.dumps(
                    {"error": f"Non-finite 'limit' argument for tool {name}"}
                )
            else:
                try:
                    if isinstance(limit_raw, str):
                        limit_float = float(limit_raw)
                        if not math.isfinite(limit_float):
                            return json.dumps(
                                {"error": f"Non-finite 'limit' argument for tool {name}"}
                            )
                    limit = int(limit_raw)
                except (TypeError, ValueError, OverflowError):
                    return json.dumps(
                        {"error": f"Invalid 'limit' argument for tool {name}: {limit_raw!r}"}
                    )
            return json.dumps(self.get_recent_telemetry(node=node, limit=limit))

        if name == "get_rolling_stats":
            node = str(parsed_args.get("node", "")).strip()
            if not node:
                return json.dumps({"error": "Missing required argument 'node'"})
            return json.dumps(self.get_rolling_stats(node=node))

        if name == "get_policy_constraints":
            return json.dumps(self.get_policy_constraints())

        if name == "get_load_states":
            src = parsed_args.get("source")
            source_val = str(src).strip() if src is not None and str(src).strip() else None
            return json.dumps(self.get_load_states(source=source_val))

        if name == "get_node_status":
            node = str(parsed_args.get("node", "")).strip()
            if not node:
                return json.dumps({"error": "Missing required argument 'node'"})
            return json.dumps(self.get_node_status(node=node))

        return json.dumps({"error": f"Unknown or disallowed read-only tool: {name}"})


def _extract_json_dict(raw_text: str) -> dict[str, Any] | None:
    text = raw_text.strip()
    if not text:
        return None

    # Strip fenced markdown code blocks if present
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidate = text[start : end + 1]
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return None
    return None


class AIAgentOrchestrator:
    """Free-provider OpenAI-compatible AI diagnostic agent with deterministic offline fallback."""

    def __init__(
        self,
        settings: Settings,
        policy_engine: PolicyEngine,
        anomaly_detector: RollingBaselineAnomalyDetector,
        engine: Engine | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self.policy_engine = policy_engine
        self.anomaly_detector = anomaly_detector
        self.engine = engine
        self._http_client = http_client

    def investigate(
        self,
        anomaly: AnomalyResult,
        telemetry: TelemetryPayload | None,
        source: str,
        node: str,
    ) -> AgentDiagnosisOutput:
        provider = self.settings.llm_provider
        if provider == "offline":
            return self._offline_diagnose(anomaly, telemetry, source, node)

        has_key = bool(self.settings.llm_api_key.strip())
        if provider in ("groq", "gemini", "openrouter") and not has_key:
            return self._offline_diagnose(anomaly, telemetry, source, node)

        base_url = self.settings.resolved_llm_base_url
        if not base_url:
            return self._offline_diagnose(anomaly, telemetry, source, node)

        try:
            return self._run_openai_compatible_loop(
                provider=provider,
                base_url=base_url,
                anomaly=anomaly,
                telemetry=telemetry,
                source=source,
                node=node,
            )
        except (httpx.HTTPError, ValueError, RuntimeError, OverflowError, TypeError) as exc:
            logger.warning(
                "LLM provider %s unavailable or failed (%s); falling back to offline_fallback",
                provider,
                exc,
            )
            return self._offline_diagnose(anomaly, telemetry, source, node)

    def _run_openai_compatible_loop(
        self,
        *,
        provider: Literal["groq", "gemini", "openrouter", "ollama"],
        base_url: str,
        anomaly: AnomalyResult,
        telemetry: TelemetryPayload | None,
        source: str,
        node: str,
    ) -> AgentDiagnosisOutput:
        tool_executor = AgentToolExecutor(
            policy_engine=self.policy_engine,
            anomaly_detector=self.anomaly_detector,
            engine=self.engine,
            latest_telemetry=telemetry,
            latest_anomaly=anomaly,
        )

        url = f"{base_url.rstrip('/')}/chat/completions"
        headers: dict[str, str] = {"Content-Type": "application/json"}
        api_key = self.settings.llm_api_key.strip()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        system_prompt = (
            "You are the GridGuard AI electrical load governor and machine-health diagnostic agent.\n"
            "STRICT RULES:\n"
            "1. You only have READ-ONLY diagnostic tools. Never invent hardware commands outside the schema.\n"
            "2. NEVER perform arithmetic yourself. Always rely on Python-computed metrics from tool outputs.\n"
            "3. Choose diagnosis from the EXACT enum: "
            "\"normal\", \"overload\", \"rotor_imbalance\", \"overheating\", "
            "\"sensor_dropout\", \"network_loss\", \"uncertain, escalate\".\n"
            "4. Choose recommended_action from: "
            "\"shed_load\", \"restore_load\", \"emergency_cutoff\", \"ping\", \"none\".\n"
            "5. If evidence conflicts, is ambiguous, or your confidence is below 0.75, "
            "you MUST return diagnosis \"uncertain, escalate\".\n"
            "6. Respond ONLY with a valid JSON object containing keys: "
            "diagnosis, confidence, evidence_timestamps, recommended_action, target_load_id, reasoning."
        )

        telemetry_summary: dict[str, Any] | None = None
        if telemetry is not None:
            telemetry_summary = {
                "ts": telemetry.ts,
                "total_power_w": telemetry.total_power_w,
                "bus_voltage_v": telemetry.bus_voltage_v,
                "temperature_c": telemetry.temperature_c,
                "vibration": telemetry.vibration.model_dump(),
                "local_safety": telemetry.local_safety.model_dump(),
                "loads": [load.model_dump() for load in telemetry.loads],
            }

        user_prompt = json.dumps(
            {
                "task": "Diagnose the GridGuard anomaly and propose a policy-compliant action.",
                "source": source,
                "node": node,
                "anomaly": {
                    "detected": anomaly.detected,
                    "diagnosis": anomaly.diagnosis.value,
                    "confidence": anomaly.confidence,
                    "severity": anomaly.severity.value,
                    "summary": anomaly.summary,
                    "is_ambiguous": anomaly.is_ambiguous,
                    "evidence_timestamps": anomaly.evidence_timestamps,
                    "z_scores": anomaly.z_scores,
                    "rate_of_change": anomaly.rate_of_change,
                    "findings": anomaly.findings,
                },
                "latest_telemetry": telemetry_summary,
            }
        )

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        max_rounds = max(1, int(self.settings.llm_max_tool_rounds))
        use_response_format = True

        def _post_completion(
            client: httpx.Client,
            include_tools: bool,
        ) -> dict[str, Any]:
            nonlocal use_response_format
            body: dict[str, Any] = {
                "model": self.settings.resolved_llm_model,
                "messages": messages,
                "temperature": self.settings.llm_temperature,
            }
            if include_tools:
                body["tools"] = OPENAI_TOOLS_SCHEMA
                body["tool_choice"] = "auto"
            if use_response_format:
                body["response_format"] = {"type": "json_object"}

            resp = client.post(url, headers=headers, json=body)
            if resp.status_code == 400 and use_response_format:
                use_response_format = False
                body.pop("response_format", None)
                resp = client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict) or not data.get("choices"):
                raise ValueError("Invalid /chat/completions response: missing choices")
            return data

        def _execute_rounds(client: httpx.Client) -> AgentDiagnosisOutput:
            for _ in range(max_rounds):
                data = _post_completion(client, include_tools=True)
                choice = data["choices"][0]
                message = choice.get("message") or {}
                messages.append(message)

                tool_calls = message.get("tool_calls") or []
                if tool_calls:
                    for tc in tool_calls:
                        if not isinstance(tc, dict):
                            continue
                        call_id = str(tc.get("id", ""))
                        func = tc.get("function") or {}
                        if not isinstance(func, dict):
                            func = {}
                        tool_name = str(func.get("name", ""))
                        raw_args = func.get("arguments", "{}")
                        try:
                            tool_output = tool_executor.execute_tool(tool_name, raw_args)
                        except (ValueError, TypeError, OverflowError) as exc:
                            tool_output = json.dumps(
                                {"error": f"Tool execution error for {tool_name}: {exc}"}
                            )
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call_id,
                                "name": tool_name,
                                "content": tool_output,
                            }
                        )
                    continue

                content = message.get("content") or ""
                return self._parse_and_validate_llm_response(
                    content=content,
                    mode=provider,
                    anomaly=anomaly,
                    telemetry=telemetry,
                )

            # Max tool rounds exhausted: force one final completion without tools
            final_data = _post_completion(client, include_tools=False)
            final_msg = final_data["choices"][0].get("message") or {}
            final_content = final_msg.get("content") or ""
            return self._parse_and_validate_llm_response(
                content=final_content,
                mode=provider,
                anomaly=anomaly,
                telemetry=telemetry,
            )

        if self._http_client is not None:
            return _execute_rounds(self._http_client)

        with httpx.Client(timeout=self.settings.llm_timeout_s) as client:
            return _execute_rounds(client)

    def _parse_and_validate_llm_response(
        self,
        *,
        content: str,
        mode: Literal["groq", "gemini", "openrouter", "ollama", "offline_fallback"],
        anomaly: AnomalyResult,
        telemetry: TelemetryPayload | None,
    ) -> AgentDiagnosisOutput:
        fallback_ts = list(anomaly.evidence_timestamps)
        if not fallback_ts and telemetry is not None:
            fallback_ts = [telemetry.ts]
        if not fallback_ts:
            fallback_ts = [utc_now_iso()]

        parsed = _extract_json_dict(content)
        if parsed is None:
            return AgentDiagnosisOutput(
                diagnosis=DiagnosisLabel.UNCERTAIN_ESCALATE,
                confidence=0.3,
                evidence_timestamps=fallback_ts,
                recommended_action="none",
                target_load_id=None,
                reasoning="LLM returned invalid or unparseable JSON; escalating to operator.",
                mode=mode,
            )

        raw_diag = parsed.get("diagnosis")
        try:
            diagnosis = DiagnosisLabel(str(raw_diag).strip())
        except ValueError:
            return AgentDiagnosisOutput(
                diagnosis=DiagnosisLabel.UNCERTAIN_ESCALATE,
                confidence=0.3,
                evidence_timestamps=fallback_ts,
                recommended_action="none",
                target_load_id=None,
                reasoning=(
                    f"LLM returned unrecognized diagnosis label {raw_diag!r}; "
                    "escalating to operator."
                ),
                mode=mode,
            )

        raw_conf = parsed.get("confidence", 0.5)
        try:
            confidence = float(raw_conf)
            if not math.isfinite(confidence):
                raise ValueError("non-finite confidence")
        except (TypeError, ValueError):
            confidence = 0.4
        confidence = max(0.0, min(1.0, round(confidence, 4)))

        raw_action = str(parsed.get("recommended_action", "none")).strip()
        recommended_action: Literal[
            "shed_load",
            "restore_load",
            "emergency_cutoff",
            "ping",
            "none",
        ] = raw_action if raw_action in ALLOWED_ACTIONS else "none"  # type: ignore[assignment]

        raw_target = parsed.get("target_load_id")
        target_load_id = str(raw_target).strip() if raw_target not in (None, "") else None
        if recommended_action in ("none", "ping", "emergency_cutoff"):
            target_load_id = None

        raw_ts = parsed.get("evidence_timestamps")
        evidence_timestamps = (
            [str(item) for item in raw_ts if str(item).strip()]
            if isinstance(raw_ts, list)
            else []
        )
        if not evidence_timestamps:
            evidence_timestamps = fallback_ts

        reasoning = str(parsed.get("reasoning") or "").strip()
        if not reasoning:
            reasoning = anomaly.summary or f"LLM diagnosis {diagnosis.value}"

        # Guardrail: low-confidence (< 0.75) non-normal or action-proposing outcomes must escalate
        if confidence < 0.75 and (
            diagnosis != DiagnosisLabel.NORMAL or recommended_action != "none"
        ):
            return AgentDiagnosisOutput(
                diagnosis=DiagnosisLabel.UNCERTAIN_ESCALATE,
                confidence=min(confidence, 0.74),
                evidence_timestamps=evidence_timestamps,
                recommended_action="none",
                target_load_id=None,
                reasoning=(
                    f"Guardrail escalated low-confidence/contradictory diagnosis "
                    f"({diagnosis.value}, action={recommended_action}, confidence={confidence:.2f}): {reasoning}"
                ),
                mode=mode,
            )

        if anomaly.is_ambiguous and diagnosis != DiagnosisLabel.UNCERTAIN_ESCALATE:
            return AgentDiagnosisOutput(
                diagnosis=DiagnosisLabel.UNCERTAIN_ESCALATE,
                confidence=min(confidence, 0.74),
                evidence_timestamps=evidence_timestamps,
                recommended_action="none",
                target_load_id=None,
                reasoning=(
                    f"Guardrail escalated conflicting multi-fault anomaly "
                    f"(detector is_ambiguous=True, LLM proposed {diagnosis.value}): {reasoning}"
                ),
                mode=mode,
            )

        if diagnosis == DiagnosisLabel.NORMAL:
            if recommended_action != "none":
                reasoning = (
                    f"Guardrail cleared contradictory action '{recommended_action}' "
                    f"for normal diagnosis: {reasoning}"
                )
            recommended_action = "none"
            target_load_id = None

        return AgentDiagnosisOutput(
            diagnosis=diagnosis,
            confidence=confidence,
            evidence_timestamps=evidence_timestamps,
            recommended_action=recommended_action,
            target_load_id=target_load_id,
            reasoning=reasoning,
            mode=mode,
        )

    def _select_lowest_priority_sheddable_load(
        self,
        telemetry: TelemetryPayload | None,
    ) -> str | None:
        if telemetry is None:
            return None
        candidates: list[tuple[int, float, str]] = []
        for load in telemetry.loads:
            if not load.relay_on:
                continue
            cfg = self.policy_engine.get_load_config(load.id)
            if cfg is None or cfg.critical or not cfg.sheddable:
                continue
            decision = self.policy_engine.validate_action(
                CommandAction.SHED_LOAD,
                load.id,
                telemetry=telemetry,
            )
            if decision.allowed:
                candidates.append((cfg.priority, load.power_w, load.id))
        if not candidates:
            return None
        candidates.sort(key=lambda item: (-item[0], -item[1], item[2]))
        return candidates[0][2]

    def _offline_diagnose(
        self,
        anomaly: AnomalyResult,
        telemetry: TelemetryPayload | None,
        source: str,
        node: str,
    ) -> AgentDiagnosisOutput:
        evidence_ts = list(anomaly.evidence_timestamps)
        if not evidence_ts and telemetry is not None:
            evidence_ts = [telemetry.ts]
        if not evidence_ts:
            evidence_ts = [utc_now_iso()]

        # 1. Normal operation
        if not anomaly.detected or anomaly.diagnosis == DiagnosisLabel.NORMAL:
            return AgentDiagnosisOutput(
                diagnosis=DiagnosisLabel.NORMAL,
                confidence=max(0.0, min(1.0, round(anomaly.confidence, 4))),
                evidence_timestamps=evidence_ts,
                recommended_action="none",
                target_load_id=None,
                reasoning=(
                    f"Offline deterministic evaluation for {node} ({source}): "
                    f"{anomaly.summary or 'all metrics nominal.'}"
                ),
                mode="offline_fallback",
            )

        # 2. Ambiguous or low-confidence anomaly -> uncertain, escalate
        if (
            anomaly.diagnosis == DiagnosisLabel.UNCERTAIN_ESCALATE
            or anomaly.is_ambiguous
            or anomaly.confidence < 0.75
        ):
            target_id: str | None = None
            action: Literal[
                "shed_load",
                "restore_load",
                "emergency_cutoff",
                "ping",
                "none",
            ] = "none"
            if telemetry is not None and not telemetry.local_safety.tripped:
                has_power_or_thermal_fault = any(
                    f.get("diagnosis")
                    in (
                        DiagnosisLabel.OVERLOAD.value,
                        DiagnosisLabel.OVERHEATING.value,
                        DiagnosisLabel.ROTOR_IMBALANCE.value,
                    )
                    for f in anomaly.findings
                )
                if has_power_or_thermal_fault:
                    candidate = self._select_lowest_priority_sheddable_load(telemetry)
                    if candidate is not None:
                        action = "shed_load"
                        target_id = candidate

            return AgentDiagnosisOutput(
                diagnosis=DiagnosisLabel.UNCERTAIN_ESCALATE,
                confidence=round(min(max(anomaly.confidence, 0.0), 0.74), 4),
                evidence_timestamps=evidence_ts,
                recommended_action=action,
                target_load_id=target_id,
                reasoning=(
                    f"Offline deterministic escalation for {node} ({source}): "
                    f"conflicting or low-confidence telemetry ({anomaly.summary}). "
                    "Operator confirmation required."
                ),
                mode="offline_fallback",
            )

        conf = max(0.0, min(1.0, round(anomaly.confidence, 4)))

        # 3. Network loss -> hold commands
        if anomaly.diagnosis == DiagnosisLabel.NETWORK_LOSS:
            return AgentDiagnosisOutput(
                diagnosis=DiagnosisLabel.NETWORK_LOSS,
                confidence=conf,
                evidence_timestamps=evidence_ts,
                recommended_action="none",
                target_load_id=None,
                reasoning=(
                    f"Offline deterministic check for {node} ({source}): "
                    f"network loss detected ({anomaly.summary}). Holding outbound commands."
                ),
                mode="offline_fallback",
            )

        # 4. Sensor dropout -> do not blindly actuate
        if anomaly.diagnosis == DiagnosisLabel.SENSOR_DROPOUT:
            return AgentDiagnosisOutput(
                diagnosis=DiagnosisLabel.SENSOR_DROPOUT,
                confidence=conf,
                evidence_timestamps=evidence_ts,
                recommended_action="none",
                target_load_id=None,
                reasoning=(
                    f"Offline deterministic check for {node} ({source}): "
                    f"sensor dropout detected ({anomaly.summary}). "
                    "Avoiding blind load actuation until sensor integrity recovers."
                ),
                mode="offline_fallback",
            )

        # 5. Overload -> policy-validated load shedding (or emergency cutoff if nothing sheddable)
        if anomaly.diagnosis == DiagnosisLabel.OVERLOAD:
            if telemetry is not None:
                policy_eval = self.policy_engine.evaluate_telemetry(telemetry)
                for prop in policy_eval.recommended_actions:
                    decision = self.policy_engine.validate_action(
                        prop.action,
                        prop.target_load_id,
                        telemetry=telemetry,
                    )
                    if decision.allowed:
                        return AgentDiagnosisOutput(
                            diagnosis=DiagnosisLabel.OVERLOAD,
                            confidence=conf,
                            evidence_timestamps=evidence_ts,
                            recommended_action=prop.action.value,  # type: ignore[arg-type]
                            target_load_id=prop.target_load_id,
                            reasoning=(
                                f"Offline deterministic check for {node} ({source}): "
                                f"{anomaly.summary}. Policy recommends {prop.action.value} on "
                                f"{prop.target_load_id}."
                            ),
                            mode="offline_fallback",
                        )

                candidate = self._select_lowest_priority_sheddable_load(telemetry)
                if candidate is not None:
                    return AgentDiagnosisOutput(
                        diagnosis=DiagnosisLabel.OVERLOAD,
                        confidence=conf,
                        evidence_timestamps=evidence_ts,
                        recommended_action="shed_load",
                        target_load_id=candidate,
                        reasoning=(
                            f"Offline deterministic check for {node} ({source}): "
                            f"{anomaly.summary}. Shedding lowest-priority active load {candidate}."
                        ),
                        mode="offline_fallback",
                    )

                if anomaly.severity == Severity.CRITICAL:
                    return AgentDiagnosisOutput(
                        diagnosis=DiagnosisLabel.OVERLOAD,
                        confidence=conf,
                        evidence_timestamps=evidence_ts,
                        recommended_action="emergency_cutoff",
                        target_load_id=None,
                        reasoning=(
                            f"Offline deterministic check for {node} ({source}): "
                            f"critical overload with no single sheddable relief ({anomaly.summary}). "
                            "Proposing emergency_cutoff."
                        ),
                        mode="offline_fallback",
                    )

            return AgentDiagnosisOutput(
                diagnosis=DiagnosisLabel.OVERLOAD,
                confidence=conf,
                evidence_timestamps=evidence_ts,
                recommended_action="none",
                target_load_id=None,
                reasoning=(
                    f"Offline deterministic check for {node} ({source}): "
                    f"overload detected ({anomaly.summary}) with no sheddable load available."
                ),
                mode="offline_fallback",
            )

        # 6. Rotor imbalance -> shed load_2 only if policy allows; else lowest-priority sheddable load or emergency_cutoff if critical
        if anomaly.diagnosis == DiagnosisLabel.ROTOR_IMBALANCE:
            if telemetry is not None:
                motor_active = any(
                    load.id == "load_2" and load.relay_on for load in telemetry.loads
                )
                if motor_active:
                    motor_decision = self.policy_engine.validate_action(
                        CommandAction.SHED_LOAD,
                        "load_2",
                        telemetry=telemetry,
                    )
                    if motor_decision.allowed:
                        return AgentDiagnosisOutput(
                            diagnosis=DiagnosisLabel.ROTOR_IMBALANCE,
                            confidence=conf,
                            evidence_timestamps=evidence_ts,
                            recommended_action="shed_load",
                            target_load_id="load_2",
                            reasoning=(
                                f"Offline deterministic check for {node} ({source}): "
                                f"rotor imbalance detected ({anomaly.summary}). "
                                "Policy permits shedding Primary Motor (load_2)."
                            ),
                            mode="offline_fallback",
                        )

                if anomaly.severity == Severity.CRITICAL:
                    cutoff_decision = self.policy_engine.validate_action(
                        CommandAction.EMERGENCY_CUTOFF,
                        None,
                        telemetry=telemetry,
                    )
                    if cutoff_decision.allowed:
                        return AgentDiagnosisOutput(
                            diagnosis=DiagnosisLabel.ROTOR_IMBALANCE,
                            confidence=conf,
                            evidence_timestamps=evidence_ts,
                            recommended_action="emergency_cutoff",
                            target_load_id=None,
                            reasoning=(
                                f"Offline deterministic check for {node} ({source}): "
                                f"critical rotor imbalance ({anomaly.summary}); "
                                "proposing emergency_cutoff to protect motor hardware."
                            ),
                            mode="offline_fallback",
                        )

                candidate = self._select_lowest_priority_sheddable_load(telemetry)
                if candidate is not None:
                    return AgentDiagnosisOutput(
                        diagnosis=DiagnosisLabel.ROTOR_IMBALANCE,
                        confidence=conf,
                        evidence_timestamps=evidence_ts,
                        recommended_action="shed_load",
                        target_load_id=candidate,
                        reasoning=(
                            f"Offline deterministic check for {node} ({source}): "
                            f"rotor imbalance ({anomaly.summary}); stepping down "
                            f"lowest-priority load {candidate} per priority policy."
                        ),
                        mode="offline_fallback",
                    )

            return AgentDiagnosisOutput(
                diagnosis=DiagnosisLabel.ROTOR_IMBALANCE,
                confidence=conf,
                evidence_timestamps=evidence_ts,
                recommended_action="none",
                target_load_id=None,
                reasoning=(
                    f"Offline deterministic check for {node} ({source}): "
                    f"rotor imbalance detected ({anomaly.summary})."
                ),
                mode="offline_fallback",
            )

        # 7. Overheating -> critical emergency_cutoff or warning policy-compliant load shedding
        if anomaly.diagnosis == DiagnosisLabel.OVERHEATING:
            thresholds = self.policy_engine.config.thresholds
            is_critical_temp = anomaly.severity == Severity.CRITICAL or (
                telemetry is not None
                and telemetry.temperature_c is not None
                and telemetry.temperature_c >= thresholds.temperature_critical_c
            )
            if is_critical_temp:
                return AgentDiagnosisOutput(
                    diagnosis=DiagnosisLabel.OVERHEATING,
                    confidence=conf,
                    evidence_timestamps=evidence_ts,
                    recommended_action="emergency_cutoff",
                    target_load_id=None,
                    reasoning=(
                        f"Offline deterministic check for {node} ({source}): "
                        f"critical overheating ({anomaly.summary}). Proposing emergency_cutoff."
                    ),
                    mode="offline_fallback",
                )

            if telemetry is not None:
                heater_active = any(
                    load.id == "load_3" and load.relay_on for load in telemetry.loads
                )
                if heater_active:
                    heater_decision = self.policy_engine.validate_action(
                        CommandAction.SHED_LOAD,
                        "load_3",
                        telemetry=telemetry,
                    )
                    if heater_decision.allowed:
                        return AgentDiagnosisOutput(
                            diagnosis=DiagnosisLabel.OVERHEATING,
                            confidence=conf,
                            evidence_timestamps=evidence_ts,
                            recommended_action="shed_load",
                            target_load_id="load_3",
                            reasoning=(
                                f"Offline deterministic check for {node} ({source}): "
                                f"overheating warning ({anomaly.summary}). "
                                "Policy permits shedding Aux Heater (load_3)."
                            ),
                            mode="offline_fallback",
                        )

                candidate = self._select_lowest_priority_sheddable_load(telemetry)
                if candidate is not None:
                    return AgentDiagnosisOutput(
                        diagnosis=DiagnosisLabel.OVERHEATING,
                        confidence=conf,
                        evidence_timestamps=evidence_ts,
                        recommended_action="shed_load",
                        target_load_id=candidate,
                        reasoning=(
                            f"Offline deterministic check for {node} ({source}): "
                            f"overheating warning ({anomaly.summary}). "
                            f"Shedding lowest-priority load {candidate} per priority policy."
                        ),
                        mode="offline_fallback",
                    )

            return AgentDiagnosisOutput(
                diagnosis=DiagnosisLabel.OVERHEATING,
                confidence=conf,
                evidence_timestamps=evidence_ts,
                recommended_action="none",
                target_load_id=None,
                reasoning=(
                    f"Offline deterministic check for {node} ({source}): "
                    f"overheating detected ({anomaly.summary})."
                ),
                mode="offline_fallback",
            )

        return AgentDiagnosisOutput(
            diagnosis=DiagnosisLabel.UNCERTAIN_ESCALATE,
            confidence=0.4,
            evidence_timestamps=evidence_ts,
            recommended_action="none",
            target_load_id=None,
            reasoning=f"Offline fallback escalation for {node} ({source}): {anomaly.summary}",
            mode="offline_fallback",
        )
