from __future__ import annotations

import logging
import math
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy.engine import Engine
from sqlmodel import select

from app.audit import record_audit_safe
from app.database import session_scope
from app.models import CommandLog
from app.policy_engine import PolicyEngine
from app.schemas import (
    AckPayload,
    CommandAction,
    CommandPayload,
    LatencyMetricsOut,
    LatencySampleOut,
    TelemetryPayload,
)
from app.stream import StreamManager, utc_now_epoch_ms, utc_now_iso

if TYPE_CHECKING:
    from app.mqtt_client import GridGuardMQTTPipeline
    from app.recovery_verifier import RecoveryVerifier

logger = logging.getLogger(__name__)


def _epoch_ms_to_iso(epoch_ms: int | None) -> str | None:
    if epoch_ms is None:
        return None
    return (
        datetime.fromtimestamp(epoch_ms / 1000.0, tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


@dataclass
class _PendingCommand:
    cmd_id: str
    node: str
    source: str
    action: str
    target_load_id: str | None
    reason: str
    incident_id: int | None
    approval_id: int | None
    ttl_ms: int
    last_sent_epoch_ms: int
    retry_count: int = 0


class CommandDispatcher:
    """Dispatches policy-validated commands, tracks ack latency, and handles retries/timeouts."""

    def __init__(
        self,
        pipeline: GridGuardMQTTPipeline,
        policy_engine: PolicyEngine,
        stream_manager: StreamManager,
        engine: Engine | None = None,
        ttl_ms: int = 10_000,
        ack_timeout_s: float = 3.0,
        max_retries: int = 2,
        recovery_verifier: RecoveryVerifier | None = None,
    ) -> None:
        self.pipeline = pipeline
        self.policy_engine = policy_engine
        self.stream_manager = stream_manager
        self._engine = engine
        self.ttl_ms = int(ttl_ms)
        self.ack_timeout_s = float(ack_timeout_s)
        self.max_retries = int(max_retries)
        self.recovery_verifier = recovery_verifier
        self._lock = threading.RLock()
        self._pending: dict[str, _PendingCommand] = {}

    def dispatch(
        self,
        *,
        node: str,
        source: str,
        action: CommandAction | str,
        target_load_id: str | None = None,
        reason: str = "",
        incident_id: int | None = None,
        approval_id: int | None = None,
        ttl_ms: int | None = None,
        telemetry: TelemetryPayload | None = None,
    ) -> CommandLog:
        cmd_action = action if isinstance(action, CommandAction) else CommandAction(action)
        decision = self.policy_engine.validate_action(
            cmd_action, target_load_id, telemetry=telemetry
        )
        if not decision.allowed:
            raise ValueError(
                f"PolicyEngine rejected command {cmd_action.value} on {target_load_id}: {decision.reason}"
            )

        cmd_id = str(uuid.uuid4())
        sent_epoch_ms = utc_now_epoch_ms()
        resolved_ttl_ms = int(ttl_ms if ttl_ms is not None else self.ttl_ms)
        expires_at_ms = sent_epoch_ms + resolved_ttl_ms
        ts = utc_now_iso()
        site = getattr(getattr(self.pipeline, "settings", None), "mqtt_site", "lab1")

        cmd_payload = CommandPayload(
            cmd_id=cmd_id,
            ts=ts,
            epoch_ms=sent_epoch_ms,
            expires_at_ms=expires_at_ms,
            ttl_ms=resolved_ttl_ms,
            action=cmd_action,
            target_load_id=target_load_id,
            reason=reason,
        )

        with session_scope(self._engine) as session:
            cmd_log = CommandLog(
                cmd_id=cmd_id,
                incident_id=incident_id,
                approval_id=approval_id,
                source=source,
                site=site,
                node=node,
                action=cmd_action.value,
                target_load_id=target_load_id,
                reason=reason[:255],
                ttl_ms=resolved_ttl_ms,
                sent_epoch_ms=sent_epoch_ms,
                expires_at_ms=expires_at_ms,
                retry_count=0,
                delivery_status="sent",
            )
            session.add(cmd_log)
            session.commit()
            session.refresh(cmd_log)
            session.expunge(cmd_log)

        published = self.pipeline.publish_command(node, cmd_payload)

        with self._lock:
            self._pending[cmd_id] = _PendingCommand(
                cmd_id=cmd_id,
                node=node,
                source=source,
                action=cmd_action.value,
                target_load_id=target_load_id,
                reason=reason,
                incident_id=incident_id,
                approval_id=approval_id,
                ttl_ms=resolved_ttl_ms,
                last_sent_epoch_ms=sent_epoch_ms,
                retry_count=0,
            )

        record_audit_safe(
            event_type="command_dispatched",
            severity="info",
            source=source,
            node=node,
            actor="command_dispatcher",
            summary=(
                f"Dispatched {cmd_action.value} to {node}"
                + (f" ({target_load_id})" if target_load_id else "")
            ),
            details={
                **cmd_payload.model_dump(mode="json"),
                "published": published,
                "incident_id": incident_id,
                "approval_id": approval_id,
            },
            stream_manager=self.stream_manager,
            engine=self._engine,
        )

        if self.recovery_verifier is not None:
            self.recovery_verifier.register_expectation(cmd_log, telemetry=telemetry)

        return cmd_log

    def handle_ack(self, ack: AckPayload) -> dict[str, Any] | None:
        with self._lock:
            self._pending.pop(ack.cmd_id, None)

        ignored_meta: tuple[str, str, str, str] | None = None
        with session_scope(self._engine) as session:
            cmd_log = session.exec(
                select(CommandLog).where(CommandLog.cmd_id == ack.cmd_id)
            ).first()
            if cmd_log is None:
                return None

            if cmd_log.delivery_status != "sent":
                ignored_meta = (
                    cmd_log.delivery_status,
                    cmd_log.source,
                    cmd_log.node,
                    cmd_log.action,
                )
            else:
                if ack.epoch_ms >= cmd_log.sent_epoch_ms:
                    latency_ms = float(ack.epoch_ms - cmd_log.sent_epoch_ms)
                else:
                    latency_ms = float(max(0, utc_now_epoch_ms() - cmd_log.sent_epoch_ms))

                cmd_log.ack_epoch_ms = ack.epoch_ms
                cmd_log.latency_ms = round(latency_ms, 2)
                cmd_log.ack_status = ack.status.value
                cmd_log.ack_detail = ack.detail[:255]
                cmd_log.delivery_status = "acked"
                session.add(cmd_log)
                session.commit()
                session.refresh(cmd_log)
                session.expunge(cmd_log)

        if ignored_meta is not None:
            prior_status, cmd_source, cmd_node, cmd_action = ignored_meta
            logger.warning(
                "Ignoring late/duplicate ack for cmd %s (delivery_status=%s, ack_status=%s)",
                ack.cmd_id,
                prior_status,
                ack.status.value,
            )
            record_audit_safe(
                event_type="cmd_ack_received",
                severity="warning",
                source=cmd_source,
                node=cmd_node,
                actor="command_dispatcher",
                summary=(
                    f"Ignored late/duplicate ack ({ack.status.value}) for {cmd_action} "
                    f"({ack.cmd_id}); delivery_status={prior_status}"
                ),
                details={
                    "cmd_id": ack.cmd_id,
                    "ignored": True,
                    "delivery_status": prior_status,
                    "ack_status": ack.status.value,
                    "ack_epoch_ms": ack.epoch_ms,
                },
                stream_manager=self.stream_manager,
                engine=self._engine,
            )
            return None

        if self.recovery_verifier is not None:
            self.recovery_verifier.on_ack(cmd_log, ack)

        metrics = self.get_latency_metrics(limit=50)
        self.stream_manager.publish_sync("latency", metrics.model_dump(mode="json"))

        return {
            "cmd_id": cmd_log.cmd_id,
            "ack_status": cmd_log.ack_status,
            "latency_ms": cmd_log.latency_ms,
            "delivery_status": cmd_log.delivery_status,
        }

    def check_retries_and_timeouts(
        self,
        now_epoch_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        now_ms = now_epoch_ms if now_epoch_ms is not None else utc_now_epoch_ms()
        timeout_ms = int(self.ack_timeout_s * 1000)

        with self._lock:
            candidates = list(self._pending.values())

        events: list[dict[str, Any]] = []
        timed_out_logs: list[CommandLog] = []

        for pending in candidates:
            if (now_ms - pending.last_sent_epoch_ms) < timeout_ms:
                continue

            with self._lock:
                if pending.cmd_id not in self._pending:
                    continue

                with session_scope(self._engine) as session:
                    cmd_log = session.exec(
                        select(CommandLog).where(CommandLog.cmd_id == pending.cmd_id)
                    ).first()
                    if cmd_log is None or cmd_log.delivery_status != "sent":
                        self._pending.pop(pending.cmd_id, None)
                        continue

                    if pending.retry_count < self.max_retries:
                        pending.retry_count += 1
                        pending.last_sent_epoch_ms = now_ms
                        new_expires_ms = now_ms + pending.ttl_ms

                        cmd_log.retry_count = pending.retry_count
                        cmd_log.sent_epoch_ms = now_ms
                        cmd_log.expires_at_ms = new_expires_ms
                        session.add(cmd_log)
                        session.commit()
                        session.refresh(cmd_log)
                        session.expunge(cmd_log)

                        retry_payload = CommandPayload(
                            cmd_id=pending.cmd_id,
                            ts=utc_now_iso(),
                            epoch_ms=now_ms,
                            expires_at_ms=new_expires_ms,
                            ttl_ms=pending.ttl_ms,
                            action=CommandAction(pending.action),
                            target_load_id=pending.target_load_id,
                            reason=pending.reason,
                        )
                        published = self.pipeline.publish_command(
                            pending.node, retry_payload
                        )
                        record_audit_safe(
                            event_type="command_retried",
                            severity="warning",
                            source=pending.source,
                            node=pending.node,
                            actor="command_dispatcher",
                            summary=(
                                f"Retried {pending.action} ({pending.cmd_id}) "
                                f"attempt {pending.retry_count}/{self.max_retries}"
                            ),
                            details={
                                "cmd_id": pending.cmd_id,
                                "retry_count": pending.retry_count,
                                "published": published,
                            },
                            stream_manager=self.stream_manager,
                            engine=self._engine,
                        )
                        events.append(
                            {
                                "cmd_id": pending.cmd_id,
                                "status": "retried",
                                "retry_count": pending.retry_count,
                            }
                        )
                    else:
                        self._pending.pop(pending.cmd_id, None)
                        cmd_log.delivery_status = "timeout"
                        cmd_log.ack_status = "timeout"
                        cmd_log.verified = False
                        cmd_log.verification_detail = (
                            f"Command timed out after {pending.retry_count} retries"
                        )
                        session.add(cmd_log)
                        session.commit()
                        session.refresh(cmd_log)
                        session.expunge(cmd_log)
                        timed_out_logs.append(cmd_log)

                        record_audit_safe(
                            event_type="command_timeout",
                            severity="warning",
                            source=pending.source,
                            node=pending.node,
                            actor="command_dispatcher",
                            summary=(
                                f"Command {pending.action} ({pending.cmd_id}) timed out "
                                f"after {pending.retry_count} retries"
                            ),
                            details={
                                "cmd_id": pending.cmd_id,
                                "retry_count": pending.retry_count,
                                "incident_id": pending.incident_id,
                            },
                            stream_manager=self.stream_manager,
                            engine=self._engine,
                        )
                        events.append(
                            {
                                "cmd_id": pending.cmd_id,
                                "status": "timeout",
                                "retry_count": pending.retry_count,
                            }
                        )

        for timed_out in timed_out_logs:
            if self.recovery_verifier is not None:
                self.recovery_verifier.on_command_timeout(timed_out)

        if timed_out_logs:
            metrics = self.get_latency_metrics(limit=50)
            self.stream_manager.publish_sync("latency", metrics.model_dump(mode="json"))

        return events

    def get_latency_metrics(
        self,
        source: str | None = None,
        limit: int = 50,
    ) -> LatencyMetricsOut:
        samples: list[LatencySampleOut] = []
        latencies: list[float] = []
        with session_scope(self._engine) as session:
            stmt = select(CommandLog)
            if source:
                stmt = stmt.where(CommandLog.source == source)
            stmt = stmt.order_by(CommandLog.sent_epoch_ms.desc(), CommandLog.id.desc()).limit(
                limit
            )
            rows = list(session.exec(stmt).all())
            for row in rows:
                if row.latency_ms is not None:
                    latencies.append(float(row.latency_ms))
                ack_status = row.ack_status or (
                    "timeout" if row.delivery_status == "timeout" else "pending"
                )
                samples.append(
                    LatencySampleOut(
                        cmd_id=row.cmd_id,
                        action=row.action,
                        target_load_id=row.target_load_id,
                        node=row.node,
                        source=row.source,
                        dispatched_at=_epoch_ms_to_iso(row.sent_epoch_ms) or utc_now_iso(),
                        acked_at=_epoch_ms_to_iso(row.ack_epoch_ms),
                        latency_ms=row.latency_ms,
                        ack_status=ack_status,
                    )
                )

        sample_count = len(latencies)
        if sample_count == 0:
            return LatencyMetricsOut(
                latest_ms=None,
                avg_ms=None,
                p95_ms=None,
                min_ms=None,
                max_ms=None,
                sample_count=0,
                samples=samples,
                updated_at=utc_now_iso(),
            )

        sorted_lat = sorted(latencies)
        p95_idx = min(sample_count - 1, max(0, math.ceil(0.95 * sample_count) - 1))
        return LatencyMetricsOut(
            latest_ms=round(latencies[0], 2),
            avg_ms=round(sum(latencies) / sample_count, 2),
            p95_ms=round(sorted_lat[p95_idx], 2),
            min_ms=round(sorted_lat[0], 2),
            max_ms=round(sorted_lat[-1], 2),
            sample_count=sample_count,
            samples=samples,
            updated_at=utc_now_iso(),
        )
