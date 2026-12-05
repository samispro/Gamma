from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, or_
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from app.database import session_scope
from app.models import AuditLog
from app.stream import StreamManager, utc_now_epoch_ms, utc_now_iso

logger = logging.getLogger(__name__)

CANONICAL_AUDIT_EVENT_TYPES = (
    "system_startup",
    "source_switch",
    "mqtt_connected",
    "mqtt_disconnected",
    "mqtt_malformed",
    "mqtt_schema_error",
    "anomaly_detected",
    "node_status_change",
    "cmd_ack_received",
    "policy_violation",
    "ai_diagnosis",
    "approval_requested",
    "approval_auto_approved",
    "approval_approved",
    "approval_denied",
    "approval_timeout_safe_default",
    "command_dispatched",
    "command_retried",
    "command_timeout",
    "recovery_verified",
    "recovery_failed",
    "incident_created",
    "incident_resolved",
    "simulator_scenario_triggered",
    "topology_updated",
)


def _unwrap_str(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "value"):
        return str(value.value)
    return str(value)


def _truncate(value: str | None, max_len: int) -> str | None:
    if value is None:
        return None
    if len(value) <= max_len:
        return value
    return value[:max_len]


def serialize_audit_log(record: AuditLog) -> dict[str, Any]:
    try:
        details = json.loads(record.details_json) if record.details_json else {}
    except (TypeError, ValueError):
        details = {"raw": record.details_json}
    return {
        "id": record.id,
        "ts": record.ts,
        "epoch_ms": record.epoch_ms,
        "event_type": record.event_type,
        "severity": record.severity,
        "source": record.source or "system",
        "node": record.node,
        "actor": record.actor,
        "summary": record.summary,
        "details": details,
    }


def log_audit_event(
    session: Session,
    *,
    event_type: str,
    severity: str = "info",
    source: str | None = None,
    node: str | None = None,
    actor: str = "system",
    summary: str,
    details: dict[str, Any] | None = None,
    ts: str | None = None,
    epoch_ms: int | None = None,
    commit: bool = True,
    stream_manager: StreamManager | None = None,
) -> AuditLog:
    """Append an immutable audit log record and optionally broadcast it."""
    now = datetime.now(timezone.utc)
    resolved_ts = ts or now.isoformat().replace("+00:00", "Z")
    resolved_epoch_ms = (
        epoch_ms if epoch_ms is not None else int(now.timestamp() * 1000)
    )
    details_json = json.dumps(details or {}, allow_nan=False, separators=(",", ":"))

    resolved_source = _truncate(_unwrap_str(source), 32) or "system"
    resolved_node = _truncate(node, 64)
    resolved_summary = _truncate(summary, 512) or ""

    record = AuditLog(
        ts=resolved_ts,
        epoch_ms=resolved_epoch_ms,
        event_type=event_type,
        severity=_unwrap_str(severity) or "info",
        source=resolved_source,
        node=resolved_node,
        actor=actor,
        summary=resolved_summary,
        details_json=details_json,
    )
    session.add(record)
    if commit:
        session.commit()
        session.refresh(record)
        if stream_manager is not None:
            stream_manager.publish_sync("audit", serialize_audit_log(record))
    else:
        session.flush()

    return record


def record_audit_safe(
    *,
    event_type: str,
    severity: str = "info",
    source: str | None = None,
    node: str | None = None,
    actor: str = "system",
    summary: str,
    details: dict[str, Any] | None = None,
    stream_manager: StreamManager | None = None,
    engine: Engine | None = None,
) -> dict[str, Any] | None:
    """Thread-safe best-effort audit writer for background MQTT/watchdog tasks."""
    try:
        with session_scope(engine) as session:
            record = log_audit_event(
                session,
                event_type=event_type,
                severity=severity,
                source=source,
                node=node,
                actor=actor,
                summary=summary,
                details=details,
                ts=utc_now_iso(),
                epoch_ms=utc_now_epoch_ms(),
                commit=True,
                stream_manager=stream_manager,
            )
            return serialize_audit_log(record)
    except Exception:
        logger.exception("Failed to record audit event '%s'", event_type)
        return None


def query_audit_events(
    session: Session,
    *,
    event_type: str | None = None,
    severity: str | None = None,
    source: str | None = None,
    search: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[AuditLog]:
    stmt = select(AuditLog)
    if event_type:
        stmt = stmt.where(AuditLog.event_type == event_type)
    if severity:
        stmt = stmt.where(AuditLog.severity == _unwrap_str(severity))
    if source:
        stmt = stmt.where(AuditLog.source == _unwrap_str(source))
    if search and search.strip():
        needle = search.strip().lower()
        stmt = stmt.where(
            or_(
                func.lower(AuditLog.event_type).contains(needle, autoescape=True),
                func.lower(AuditLog.actor).contains(needle, autoescape=True),
                func.lower(AuditLog.summary).contains(needle, autoescape=True),
                func.lower(AuditLog.details_json).contains(needle, autoescape=True),
            )
        )

    stmt = stmt.order_by(AuditLog.id.desc()).offset(offset).limit(limit)
    return list(session.exec(stmt).all())
