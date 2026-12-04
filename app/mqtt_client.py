from __future__ import annotations

import json
import logging
import math
import threading
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

import paho.mqtt.client as mqtt
from pydantic import ValidationError
from sqlalchemy.engine import Engine
from sqlmodel import select

from app.anomaly_detector import RollingBaselineAnomalyDetector
from app.audit import log_audit_event, record_audit_safe
from app.config import Settings
from app.database import session_scope
from app.models import LoadState, NodeStatus, SystemState, TelemetryRecord
from app.policy_engine import PolicyEngine
from app.schemas import (
    AckPayload,
    AckStatus,
    AnomalyResult,
    CommandPayload,
    NodeStatusPayload,
    SourceType,
    TelemetryPayload,
)
from app.stream import StreamManager, utc_now_epoch_ms, utc_now_iso

logger = logging.getLogger(__name__)


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"Non-standard JSON constant {token!r} is not allowed")


def _validate_finite_numbers(obj: Any) -> None:
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError(f"Non-finite float value {obj!r} is not allowed")
    elif isinstance(obj, dict):
        for v in obj.values():
            _validate_finite_numbers(v)
    elif isinstance(obj, list):
        for item in obj:
            _validate_finite_numbers(item)


def strict_json_loads(raw: str | bytes | bytearray | dict[str, Any]) -> dict[str, Any]:
    if isinstance(raw, dict):
        _validate_finite_numbers(raw)
        return raw
    if isinstance(raw, (bytes, bytearray)):
        text = raw.decode("utf-8", errors="strict")
    elif isinstance(raw, str):
        text = raw
    else:
        raise ValueError(f"Unsupported payload type: {type(raw).__name__}")

    parsed = json.loads(text, parse_constant=_reject_json_constant)
    if not isinstance(parsed, dict):
        raise ValueError("MQTT JSON payload must be a JSON object")
    _validate_finite_numbers(parsed)
    return parsed


class SourceManager:
    """Thread-safe manager toggling active telemetry/control between simulator and ESP32."""

    def __init__(
        self,
        default_source: str | SourceType = "simulator",
        *,
        sim_node: str = "sim-01",
        esp32_node: str = "esp32-01",
        mqtt_site: str = "lab1",
        engine: Engine | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._source_to_node: dict[str, str] = {
            SourceType.SIMULATOR.value: sim_node,
            SourceType.ESP32.value: esp32_node,
        }
        initial = (
            default_source.value
            if isinstance(default_source, SourceType)
            else str(default_source)
        )
        if initial not in self._source_to_node:
            raise ValueError(f"Invalid default source: {initial!r}")
        self._active_source: str = initial
        self._mqtt_site: str = mqtt_site
        self._updated_at: str = utc_now_iso()
        self._engine = engine

    @property
    def active_source(self) -> str:
        with self._lock:
            return self._active_source

    @property
    def active_node(self) -> str:
        with self._lock:
            return self._source_to_node[self._active_source]

    def node_for_source(self, source: str) -> str:
        with self._lock:
            if source not in self._source_to_node:
                raise ValueError(f"Unknown source: {source!r}")
            return self._source_to_node[source]

    def source_for_node(self, node: str) -> str | None:
        with self._lock:
            for src, mapped_node in self._source_to_node.items():
                if mapped_node == node:
                    return src
            return None

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "source": self._active_source,
                "node": self._source_to_node[self._active_source],
                "available_sources": list(self._source_to_node.keys()),
                "mqtt_site": self._mqtt_site,
                "updated_at": self._updated_at,
            }

    def set_source(
        self,
        source: str | SourceType,
        *,
        actor: str = "operator",
        stream_manager: StreamManager | None = None,
        persist: bool = True,
    ) -> dict[str, Any]:
        target = source.value if isinstance(source, SourceType) else str(source)
        with self._lock:
            if target not in self._source_to_node:
                raise ValueError(
                    f"Invalid source {target!r}; expected one of {list(self._source_to_node)}"
                )
            previous = self._active_source
            self._active_source = target
            self._updated_at = utc_now_iso()
            state = self.get_state()

        if persist:
            try:
                with session_scope(self._engine) as session:
                    existing = session.get(SystemState, "active_source")
                    now_dt = datetime.now(timezone.utc)
                    if existing is None:
                        session.add(
                            SystemState(
                                key="active_source",
                                value=target,
                                updated_at=now_dt,
                            )
                        )
                    else:
                        existing.value = target
                        existing.updated_at = now_dt
                        session.add(existing)

                    log_audit_event(
                        session,
                        event_type="source_switch",
                        severity="info",
                        source=target,
                        node=state["node"],
                        actor=actor,
                        summary=f"Active telemetry source switched from {previous} to {target}",
                        details={
                            "previous_source": previous,
                            "new_source": target,
                            "node": state["node"],
                        },
                        commit=True,
                        stream_manager=stream_manager,
                    )
            except Exception:
                logger.exception("Failed to persist source_switch state/audit")

        if stream_manager is not None:
            stream_manager.publish_sync("source_changed", state)

        return state

    def is_active_message(self, source: str | None, node: str) -> bool:
        with self._lock:
            if node != self._source_to_node[self._active_source]:
                return False
            if source is not None:
                src_val = source.value if isinstance(source, SourceType) else str(source)
                return src_val == self._active_source
            return True


class GridGuardMQTTPipeline:
    """MQTT client, strict schema validator, DB persistence, and M4 hook dispatcher."""

    def __init__(
        self,
        settings: Settings,
        policy_engine: PolicyEngine,
        anomaly_detector: RollingBaselineAnomalyDetector,
        source_manager: SourceManager,
        stream_manager: StreamManager,
        engine: Engine | None = None,
    ) -> None:
        self.settings = settings
        self.policy_engine = policy_engine
        self.anomaly_detector = anomaly_detector
        self.source_manager = source_manager
        self.stream_manager = stream_manager
        self._engine = engine

        self._lock = threading.RLock()
        self._ready_event = threading.Event()
        self._client: mqtt.Client | None = None
        self._connected: bool = False
        self._connack_received: bool = False
        self._subscribed: bool = False
        self._pending_subscribe_mid: int | None = None
        self._latest_telemetry: dict[str, dict[str, Any]] = {}
        self._latest_epoch_ms: dict[str, int] = {}
        self._node_statuses: dict[str, dict[str, Any]] = {}

        # Extension hooks for M4 components (AI Agent, Action Gate, Recovery Verifier)
        self.on_telemetry_hooks: list[
            Callable[[TelemetryPayload, AnomalyResult], None]
        ] = []
        self.on_anomaly_hooks: list[
            Callable[[AnomalyResult, TelemetryPayload | None], None]
        ] = []
        self.on_ack_hooks: list[Callable[[AckPayload], None]] = []
        self.on_status_hooks: list[Callable[[NodeStatusPayload], None]] = []

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._connected and self._subscribed

    @property
    def is_connected(self) -> bool:
        return self.connected

    @property
    def subscribed(self) -> bool:
        with self._lock:
            return self._subscribed

    def wait_connected(self, timeout: float = 5.0) -> bool:
        return self._ready_event.wait(timeout=timeout)

    def get_latest_telemetry(self, source: str | None = None) -> dict[str, Any] | None:
        target_source = source or self.source_manager.active_source
        with self._lock:
            cached = self._latest_telemetry.get(target_source)
            if cached is not None:
                return dict(cached)

        try:
            with session_scope(self._engine) as session:
                stmt = (
                    select(TelemetryRecord)
                    .where(TelemetryRecord.source == target_source)
                    .order_by(TelemetryRecord.epoch_ms.desc(), TelemetryRecord.id.desc())
                    .limit(1)
                )
                row = session.exec(stmt).first()
                if row is None:
                    return None
                return self.telemetry_record_to_dict(row)
        except Exception:
            logger.exception("Failed querying latest telemetry from DB")
            return None

    def get_node_status(self, node: str) -> dict[str, Any] | None:
        with self._lock:
            if node in self._node_statuses:
                return dict(self._node_statuses[node])
        return None

    @staticmethod
    def telemetry_record_to_dict(row: TelemetryRecord) -> dict[str, Any]:
        try:
            loads = json.loads(row.loads_json) if row.loads_json else []
        except (TypeError, ValueError):
            loads = []
        return {
            "id": row.id,
            "schema_version": row.schema_version,
            "site": row.site,
            "node": row.node,
            "source": row.source,
            "ts": row.ts,
            "epoch_ms": row.epoch_ms,
            "seq": row.seq,
            "buffered": row.buffered,
            "total_power_w": row.total_power_w,
            "bus_voltage_v": row.bus_voltage_v,
            "temperature_c": row.temperature_c,
            "vibration": {
                "rms_g": row.vib_rms_g,
                "peak_g": row.vib_peak_g,
                "dominant_freq_hz": row.vib_dominant_freq_hz,
                "sample_rate_hz": row.vib_sample_rate_hz,
                "valid": row.vib_valid,
            },
            "loads": loads,
            "local_safety": {
                "tripped": row.local_safety_tripped,
                "reason": row.local_safety_reason,
            },
            "anomaly_diagnosis": row.anomaly_diagnosis,
            "anomaly_severity": row.anomaly_severity,
        }

    def _serialize_telemetry_payload(
        self,
        payload: TelemetryPayload,
        *,
        record_id: int | None = None,
        anomaly: AnomalyResult | None = None,
    ) -> dict[str, Any]:
        data = {
            "id": record_id,
            "schema_version": payload.schema_version,
            "site": payload.site,
            "node": payload.node,
            "source": payload.source.value,
            "ts": payload.ts,
            "epoch_ms": payload.epoch_ms,
            "seq": payload.seq,
            "buffered": payload.buffered,
            "total_power_w": payload.total_power_w,
            "bus_voltage_v": payload.bus_voltage_v,
            "temperature_c": payload.temperature_c,
            "vibration": payload.vibration.model_dump(mode="json"),
            "loads": [load.model_dump(mode="json") for load in payload.loads],
            "local_safety": payload.local_safety.model_dump(mode="json"),
            "anomaly_diagnosis": anomaly.diagnosis.value if anomaly else "normal",
            "anomaly_severity": anomaly.severity.value if anomaly else "info",
        }
        if anomaly is not None:
            data["anomaly"] = anomaly.model_dump(mode="json")
        return data

    def _persist_telemetry(
        self,
        payload: TelemetryPayload,
        *,
        diagnosis: str,
        severity: str,
        update_load_states: bool,
    ) -> int | None:
        loads_list = [load.model_dump(mode="json") for load in payload.loads]
        loads_json = json.dumps(loads_list, allow_nan=False, separators=(",", ":"))
        now_dt = datetime.now(timezone.utc)

        with session_scope(self._engine) as session:
            record = TelemetryRecord(
                schema_version=payload.schema_version,
                site=payload.site,
                node=payload.node,
                source=payload.source.value,
                ts=payload.ts,
                epoch_ms=payload.epoch_ms,
                seq=payload.seq,
                buffered=payload.buffered,
                total_power_w=payload.total_power_w,
                bus_voltage_v=payload.bus_voltage_v,
                temperature_c=payload.temperature_c,
                vib_rms_g=payload.vibration.rms_g,
                vib_peak_g=payload.vibration.peak_g,
                vib_dominant_freq_hz=payload.vibration.dominant_freq_hz,
                vib_sample_rate_hz=payload.vibration.sample_rate_hz,
                vib_valid=payload.vibration.valid,
                local_safety_tripped=payload.local_safety.tripped,
                local_safety_reason=payload.local_safety.reason,
                loads_json=loads_json,
                anomaly_diagnosis=diagnosis,
                anomaly_severity=severity,
                created_at=now_dt,
            )
            session.add(record)

            if update_load_states:
                for load in payload.loads:
                    load_cfg = self.policy_engine.get_load_config(load.id)
                    existing_load = session.exec(
                        select(LoadState).where(
                            LoadState.source == payload.source.value,
                            LoadState.load_id == load.id,
                        )
                    ).first()
                    if existing_load is None:
                        existing_load = LoadState(
                            source=payload.source.value,
                            node=payload.node,
                            load_id=load.id,
                            name=load_cfg.name if load_cfg else load.name,
                            priority=load_cfg.priority if load_cfg else load.priority,
                            critical=load_cfg.critical if load_cfg else False,
                            sheddable=load_cfg.sheddable if load_cfg else True,
                            max_current_a=load_cfg.max_current_a if load_cfg else 4.0,
                            voltage_v=load.voltage_v,
                            current_a=load.current_a,
                            power_w=load.power_w,
                            relay_on=load.relay_on,
                            status=load.status,
                            updated_at=now_dt,
                        )
                    else:
                        existing_load.node = payload.node
                        existing_load.name = load_cfg.name if load_cfg else load.name
                        existing_load.priority = (
                            load_cfg.priority if load_cfg else load.priority
                        )
                        existing_load.voltage_v = load.voltage_v
                        existing_load.current_a = load.current_a
                        existing_load.power_w = load.power_w
                        existing_load.relay_on = load.relay_on
                        existing_load.status = load.status
                        existing_load.updated_at = now_dt
                    session.add(existing_load)

                node_row = session.get(NodeStatus, payload.node)
                if node_row is None:
                    node_row = NodeStatus(
                        node=payload.node,
                        source=payload.source.value,
                        status="online",
                        last_seen_epoch_ms=payload.epoch_ms,
                        updated_at=now_dt,
                    )
                else:
                    node_row.source = payload.source.value
                    node_row.status = "online"
                    node_row.last_seen_epoch_ms = max(
                        node_row.last_seen_epoch_ms or 0, payload.epoch_ms
                    )
                    node_row.updated_at = now_dt
                session.add(node_row)

            session.commit()
            session.refresh(record)
            return record.id

    def _invoke_hooks(self, hooks: list[Callable[..., None]], *args: Any) -> None:
        for hook in list(hooks):
            try:
                hook(*args)
            except Exception:
                logger.exception("Pipeline hook %r raised an error", hook)

    def handle_message(
        self, topic: str, payload: str | bytes | bytearray | dict[str, Any]
    ) -> dict[str, Any]:
        parts = topic.split("/")
        if (
            len(parts) != 4
            or parts[0] != "gridguard"
            or not parts[1]
            or not parts[2]
            or not parts[3]
        ):
            return {"accepted": False, "reason": "ignored_topic"}

        _, site, node, channel = parts
        if site != self.settings.mqtt_site:
            return {"accepted": False, "reason": "site_mismatch"}
        if channel not in {"telemetry", "status", "ack"}:
            return {"accepted": False, "reason": "ignored_channel"}

        inferred_source = self.source_manager.source_for_node(node)

        try:
            data = strict_json_loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            logger.warning("Malformed MQTT payload on %s: %s", topic, exc)
            record_audit_safe(
                event_type="mqtt_malformed",
                severity="warning",
                source=inferred_source,
                node=node,
                actor="mqtt_pipeline",
                summary=f"Rejected malformed JSON on {topic}: {exc}",
                details={"topic": topic, "error": str(exc)},
                stream_manager=self.stream_manager,
                engine=self._engine,
            )
            return {"accepted": False, "reason": "malformed_json", "error": str(exc)}

        if channel == "telemetry":
            return self._handle_telemetry(topic, node, inferred_source, data)
        if channel == "status":
            return self._handle_status(topic, node, inferred_source, data)
        return self._handle_ack(topic, node, inferred_source, data)

    def _handle_telemetry(
        self,
        topic: str,
        node: str,
        inferred_source: str | None,
        data: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            parsed = TelemetryPayload.model_validate(data)
            if parsed.schema_version != "1.0":
                raise ValueError(f"Unsupported schema_version: {parsed.schema_version!r}")
            if parsed.site != self.settings.mqtt_site:
                raise ValueError(
                    f"Payload site {parsed.site!r} does not match configured site {self.settings.mqtt_site!r}"
                )
            if parsed.node != node:
                raise ValueError(
                    f"Payload node {parsed.node!r} does not match topic node {node!r}"
                )
            if inferred_source is not None and parsed.source.value != inferred_source:
                raise ValueError(
                    f"Payload source {parsed.source.value!r} does not match expected source "
                    f"{inferred_source!r} for topic node {node!r}"
                )
        except (ValidationError, ValueError) as exc:
            raw_source = data.get("source")
            err_source = raw_source if isinstance(raw_source, str) else inferred_source
            logger.warning("Schema error on %s: %s", topic, exc)
            record_audit_safe(
                event_type="mqtt_schema_error",
                severity="warning",
                source=err_source,
                node=node,
                actor="mqtt_pipeline",
                summary=f"Schema validation failed on {topic}",
                details={"topic": topic, "error": str(exc)},
                stream_manager=self.stream_manager,
                engine=self._engine,
            )
            return {"accepted": False, "reason": "schema_error", "error": str(exc)}

        is_active = self.source_manager.is_active_message(parsed.source.value, parsed.node)
        with self._lock:
            prev_epoch_before = self._latest_epoch_ms.get(parsed.source.value, -1)
        is_newest_live = (not parsed.buffered) and (parsed.epoch_ms >= prev_epoch_before)

        if not is_active:
            record_id = self._persist_telemetry(
                parsed,
                diagnosis="normal",
                severity="info",
                update_load_states=is_newest_live,
            )
            serialized = self._serialize_telemetry_payload(
                parsed, record_id=record_id, anomaly=None
            )
            with self._lock:
                prev_epoch = self._latest_epoch_ms.get(parsed.source.value, -1)
                should_update = (
                    parsed.epoch_ms >= prev_epoch
                    if not parsed.buffered
                    else parsed.epoch_ms > prev_epoch
                )
                if should_update:
                    self._latest_epoch_ms[parsed.source.value] = parsed.epoch_ms
                    self._latest_telemetry[parsed.source.value] = serialized
            return {
                "accepted": True,
                "active": False,
                "buffered": parsed.buffered,
                "channel": "telemetry",
                "record_id": record_id,
                "source": parsed.source.value,
                "node": parsed.node,
            }

        if parsed.buffered:
            record_id = self._persist_telemetry(
                parsed,
                diagnosis="normal",
                severity="info",
                update_load_states=False,
            )
            serialized = self._serialize_telemetry_payload(
                parsed, record_id=record_id, anomaly=None
            )
            with self._lock:
                prev_epoch = self._latest_epoch_ms.get(parsed.source.value, -1)
                if parsed.epoch_ms > prev_epoch:
                    self._latest_epoch_ms[parsed.source.value] = parsed.epoch_ms
                    self._latest_telemetry[parsed.source.value] = serialized
            return {
                "accepted": True,
                "active": True,
                "buffered": True,
                "channel": "telemetry",
                "record_id": record_id,
            }

        anomaly = self.anomaly_detector.evaluate_telemetry(parsed, self.policy_engine)
        record_id = self._persist_telemetry(
            parsed,
            diagnosis=anomaly.diagnosis.value,
            severity=anomaly.severity.value,
            update_load_states=is_newest_live,
        )
        serialized = self._serialize_telemetry_payload(
            parsed, record_id=record_id, anomaly=anomaly
        )
        with self._lock:
            prev_epoch = self._latest_epoch_ms.get(parsed.source.value, -1)
            if parsed.epoch_ms >= prev_epoch:
                self._latest_epoch_ms[parsed.source.value] = parsed.epoch_ms
                self._latest_telemetry[parsed.source.value] = serialized

        self.stream_manager.publish_sync("telemetry", serialized)

        if anomaly.detected:
            record_audit_safe(
                event_type="anomaly_detected",
                severity=anomaly.severity.value,
                source=parsed.source.value,
                node=parsed.node,
                actor="anomaly_detector",
                summary=anomaly.summary,
                details={
                    "diagnosis": anomaly.diagnosis.value,
                    "confidence": anomaly.confidence,
                    "z_scores": anomaly.z_scores,
                    "evidence_timestamps": anomaly.evidence_timestamps,
                    "findings": anomaly.findings,
                    "is_ambiguous": anomaly.is_ambiguous,
                },
                stream_manager=self.stream_manager,
                engine=self._engine,
            )
            self.stream_manager.publish_sync(
                "anomaly",
                {
                    "source": parsed.source.value,
                    "node": parsed.node,
                    **anomaly.model_dump(mode="json"),
                },
            )

        self._invoke_hooks(self.on_telemetry_hooks, parsed, anomaly)
        if anomaly.detected:
            self._invoke_hooks(self.on_anomaly_hooks, anomaly, parsed)

        return {
            "accepted": True,
            "active": True,
            "buffered": False,
            "channel": "telemetry",
            "record_id": record_id,
            "anomaly": anomaly.diagnosis.value,
        }

    def _handle_status(
        self,
        topic: str,
        node: str,
        inferred_source: str | None,
        data: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            parsed = NodeStatusPayload.model_validate(data)
            if parsed.node != node:
                raise ValueError(
                    f"Status payload node {parsed.node!r} does not match topic node {node!r}"
                )
        except (ValidationError, ValueError) as exc:
            logger.warning("Status schema error on %s: %s", topic, exc)
            record_audit_safe(
                event_type="mqtt_schema_error",
                severity="warning",
                source=inferred_source,
                node=node,
                actor="mqtt_pipeline",
                summary=f"Status schema validation failed on {topic}",
                details={"topic": topic, "error": str(exc)},
                stream_manager=self.stream_manager,
                engine=self._engine,
            )
            return {"accepted": False, "reason": "schema_error", "error": str(exc)}

        now_dt = datetime.now(timezone.utc)
        now_ms = utc_now_epoch_ms()
        status_snapshot = {
            "node": parsed.node,
            "source": inferred_source,
            "status": parsed.status,
            "firmware_version": parsed.firmware_version,
            "ts": parsed.ts,
            "updated_at": utc_now_iso(),
        }
        with self._lock:
            self._node_statuses[parsed.node] = status_snapshot

        try:
            with session_scope(self._engine) as session:
                row = session.get(NodeStatus, parsed.node)
                if row is None:
                    row = NodeStatus(
                        node=parsed.node,
                        source=inferred_source or "unknown",
                        status=parsed.status,
                        firmware_version=parsed.firmware_version,
                        last_seen_epoch_ms=now_ms,
                        updated_at=now_dt,
                    )
                else:
                    row.status = parsed.status
                    if parsed.firmware_version is not None:
                        row.firmware_version = parsed.firmware_version
                    if parsed.status == "online":
                        row.last_seen_epoch_ms = now_ms
                    row.updated_at = now_dt
                session.add(row)
                session.commit()
        except Exception:
            logger.exception("Failed persisting NodeStatus for %s", parsed.node)

        record_audit_safe(
            event_type="node_status_change",
            severity="warning" if parsed.status == "offline" else "info",
            source=inferred_source,
            node=parsed.node,
            actor="mqtt_pipeline",
            summary=f"Node {parsed.node} status -> {parsed.status}",
            details=status_snapshot,
            stream_manager=self.stream_manager,
            engine=self._engine,
        )
        self.stream_manager.publish_sync("node_status", status_snapshot)
        self._invoke_hooks(self.on_status_hooks, parsed)

        is_active = self.source_manager.is_active_message(inferred_source, parsed.node)
        if parsed.status == "offline":
            if is_active:
                anomaly = self.anomaly_detector.evaluate_status(parsed.node, parsed)
                if anomaly is not None and anomaly.detected:
                    record_audit_safe(
                        event_type="anomaly_detected",
                        severity=anomaly.severity.value,
                        source=inferred_source,
                        node=parsed.node,
                        actor="anomaly_detector",
                        summary=anomaly.summary,
                        details=anomaly.model_dump(mode="json"),
                        stream_manager=self.stream_manager,
                        engine=self._engine,
                    )
                    self.stream_manager.publish_sync(
                        "anomaly",
                        {
                            "source": inferred_source,
                            "node": parsed.node,
                            **anomaly.model_dump(mode="json"),
                        },
                    )
                    self._invoke_hooks(self.on_anomaly_hooks, anomaly, None)
        else:
            self.anomaly_detector.evaluate_status(parsed.node, parsed)

        return {
            "accepted": True,
            "channel": "status",
            "node": parsed.node,
            "status": parsed.status,
        }

    def _handle_ack(
        self,
        topic: str,
        node: str,
        inferred_source: str | None,
        data: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            parsed = AckPayload.model_validate(data)
            if parsed.node != node:
                raise ValueError(
                    f"Ack payload node {parsed.node!r} does not match topic node {node!r}"
                )
        except (ValidationError, ValueError) as exc:
            logger.warning("Ack schema error on %s: %s", topic, exc)
            record_audit_safe(
                event_type="mqtt_schema_error",
                severity="warning",
                source=inferred_source,
                node=node,
                actor="mqtt_pipeline",
                summary=f"Ack schema validation failed on {topic}",
                details={"topic": topic, "error": str(exc)},
                stream_manager=self.stream_manager,
                engine=self._engine,
            )
            return {"accepted": False, "reason": "schema_error", "error": str(exc)}

        ack_dict = parsed.model_dump(mode="json")
        record_audit_safe(
            event_type="cmd_ack_received",
            severity="info" if parsed.status == AckStatus.OK else "warning",
            source=inferred_source,
            node=parsed.node,
            actor="mqtt_pipeline",
            summary=f"Command {parsed.cmd_id} ack: {parsed.status.value}",
            details=ack_dict,
            stream_manager=self.stream_manager,
            engine=self._engine,
        )
        self.stream_manager.publish_sync("ack", ack_dict)
        self._invoke_hooks(self.on_ack_hooks, parsed)

        return {
            "accepted": True,
            "channel": "ack",
            "cmd_id": parsed.cmd_id,
            "status": parsed.status.value,
        }

    def _on_connect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags: Any,
        reason_code: Any,
        properties: Any = None,
    ) -> None:
        if reason_code == 0 or getattr(reason_code, "value", None) == 0:
            site = self.settings.mqtt_site
            topics = [
                (f"gridguard/{site}/+/telemetry", 1),
                (f"gridguard/{site}/+/ack", 1),
                (f"gridguard/{site}/+/status", 1),
            ]
            with self._lock:
                self._ready_event.clear()
                self._connack_received = True
                self._subscribed = False
                self._connected = False
                self._pending_subscribe_mid = None

            rc, mid = client.subscribe(topics)
            if rc == mqtt.MQTT_ERR_SUCCESS and mid is not None:
                with self._lock:
                    if self._connack_received:
                        self._pending_subscribe_mid = mid
            else:
                logger.warning("MQTT batch subscribe failed: rc=%s mid=%s", rc, mid)
        else:
            with self._lock:
                self._ready_event.clear()
                self._connected = False
                self._connack_received = False
                self._subscribed = False
                self._pending_subscribe_mid = None
            logger.warning("MQTT connection rejected: %s", reason_code)

    def _on_subscribe(
        self,
        client: mqtt.Client,
        userdata: Any,
        mid: int,
        reason_code_list: Any,
        properties: Any = None,
    ) -> None:
        codes = list(reason_code_list) if reason_code_list is not None else []
        all_granted = len(codes) >= 3 and all(
            not getattr(rc, "is_failure", False)
            and (getattr(rc, "value", rc) if not isinstance(rc, int) else rc) < 128
            for rc in codes
        )
        if not all_granted:
            logger.warning("MQTT subscription rejected or incomplete: mid=%s codes=%s", mid, codes)
            return

        became_ready = False
        with self._lock:
            if self._connack_received and self._pending_subscribe_mid == mid:
                self._subscribed = True
                self._connected = True
                self._pending_subscribe_mid = None
                self._ready_event.set()
                became_ready = True

        if became_ready:
            record_audit_safe(
                event_type="mqtt_connected",
                severity="info",
                actor="mqtt_pipeline",
                summary=(
                    f"Connected to MQTT broker {self.settings.mqtt_broker_host}:"
                    f"{self.settings.mqtt_broker_port}"
                ),
                details={"site": self.settings.mqtt_site, "subscriptions": 3},
                stream_manager=self.stream_manager,
                engine=self._engine,
            )

    def _on_disconnect(
        self,
        client: mqtt.Client,
        userdata: Any,
        disconnect_flags: Any,
        reason_code: Any,
        properties: Any = None,
    ) -> None:
        with self._lock:
            was_connected = self._connected
            self._ready_event.clear()
            self._connected = False
            self._connack_received = False
            self._subscribed = False
            self._pending_subscribe_mid = None
        if was_connected:
            record_audit_safe(
                event_type="mqtt_disconnected",
                severity="warning",
                actor="mqtt_pipeline",
                summary=f"Disconnected from MQTT broker (reason={reason_code})",
                details={"reason_code": str(reason_code)},
                stream_manager=self.stream_manager,
                engine=self._engine,
            )

    def _on_message(
        self,
        client: mqtt.Client,
        userdata: Any,
        message: mqtt.MQTTMessage,
    ) -> None:
        try:
            self.handle_message(message.topic, message.payload)
        except Exception:
            logger.exception("Unhandled error processing MQTT message on %s", message.topic)

    def start(self) -> None:
        with self._lock:
            if self._client is not None:
                return
            self._ready_event.clear()
            self._connected = False
            self._connack_received = False
            self._subscribed = False
            self._pending_subscribe_mid = None
            client = mqtt.Client(
                mqtt.CallbackAPIVersion.VERSION2,
                client_id=f"gridguard-backend-{uuid.uuid4().hex[:8]}",
            )
            if self.settings.mqtt_username:
                client.username_pw_set(
                    self.settings.mqtt_username,
                    self.settings.mqtt_password or None,
                )
            client.on_connect = self._on_connect
            client.on_subscribe = self._on_subscribe
            client.on_disconnect = self._on_disconnect
            client.on_message = self._on_message
            client.reconnect_delay_set(min_delay=1, max_delay=30)

            try:
                client.connect(
                    self.settings.mqtt_broker_host,
                    self.settings.mqtt_broker_port,
                    keepalive=30,
                )
            except OSError as exc:
                logger.warning(
                    "MQTT broker %s:%s unreachable at startup (%s); continuing with async reconnect",
                    self.settings.mqtt_broker_host,
                    self.settings.mqtt_broker_port,
                    exc,
                )
                client.connect_async(
                    self.settings.mqtt_broker_host,
                    self.settings.mqtt_broker_port,
                    keepalive=30,
                )

            client.loop_start()
            self._client = client

    def stop(self) -> None:
        with self._lock:
            client = self._client
            self._client = None
            self._ready_event.clear()
            self._connected = False
            self._connack_received = False
            self._subscribed = False
            self._pending_subscribe_mid = None
        if client is not None:
            try:
                client.disconnect()
            except Exception:
                pass
            try:
                client.loop_stop()
            except Exception:
                pass

    def publish_command(
        self,
        node: str,
        cmd_payload: dict[str, Any] | CommandPayload,
    ) -> bool:
        with self._lock:
            client = self._client
            connected = self._connected
        if client is None or not connected:
            return False

        if isinstance(cmd_payload, CommandPayload):
            raw_dict = cmd_payload.model_dump(mode="json")
        else:
            raw_dict = cmd_payload

        encoded = json.dumps(raw_dict, allow_nan=False, separators=(",", ":"))
        topic = f"gridguard/{self.settings.mqtt_site}/{node}/cmd"
        info = client.publish(topic, encoded, qos=1)
        return info.rc == mqtt.MQTT_ERR_SUCCESS

    def publish_sim_control(
        self,
        node: str,
        payload: dict[str, Any],
    ) -> bool:
        with self._lock:
            client = self._client
            connected = self._connected
        if client is None or not connected:
            return False

        encoded = json.dumps(payload, allow_nan=False, separators=(",", ":"))
        topic = f"gridguard/{self.settings.mqtt_site}/{node}/sim_control"
        info = client.publish(topic, encoded, qos=1)
        return info.rc == mqtt.MQTT_ERR_SUCCESS
