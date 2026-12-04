from __future__ import annotations

import logging
import math
import threading
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy.engine import Engine
from sqlmodel import select

from app.audit import record_audit_safe
from app.database import session_scope
from app.models import ApprovalRequest, CommandLog, LoadState, utcnow
from app.policy_engine import PolicyEngine
from app.schemas import (
    ApprovalDecisionResponse,
    ApprovalOut,
    CommandAction,
    DiagnosisLabel,
    RiskLevel,
    TelemetryPayload,
)
from app.stream import StreamManager, utc_now_epoch_ms, utc_now_iso

if TYPE_CHECKING:
    from app.command_dispatcher import CommandDispatcher
    from app.incident_reporter import IncidentReporter
    from app.recovery_verifier import RecoveryVerifier

logger = logging.getLogger(__name__)


class ApprovalNotFoundError(LookupError):
    """Raised when an approval request ID does not exist."""


class ApprovalConflictError(ValueError):
    """Raised when an approval request is no longer pending or has expired."""


class ApprovalPolicyError(ValueError):
    """Raised when PolicyEngine blocks execution of an approved action."""


def _dt_to_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    resolved = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    return resolved.isoformat().replace("+00:00", "Z")


def _epoch_ms_to_iso(epoch_ms: int) -> str:
    return (
        datetime.fromtimestamp(epoch_ms / 1000.0, tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


class ActionGate:
    """Risk-classed action gate with approval queue, policy checks, and safe-default timeout."""

    def __init__(
        self,
        policy_engine: PolicyEngine,
        command_dispatcher: CommandDispatcher,
        stream_manager: StreamManager,
        engine: Engine | None = None,
        incident_reporter: IncidentReporter | None = None,
        recovery_verifier: RecoveryVerifier | None = None,
    ) -> None:
        self.policy_engine = policy_engine
        self.command_dispatcher = command_dispatcher
        self.stream_manager = stream_manager
        self._engine = engine
        self.incident_reporter = incident_reporter
        self.recovery_verifier = recovery_verifier
        self._lock = threading.RLock()
        self._timers: dict[int, threading.Timer] = {}

    def shutdown(self) -> None:
        with self._lock:
            timers = list(self._timers.values())
            self._timers.clear()
        for timer in timers:
            timer.cancel()

    def _cancel_timer(self, approval_id: int) -> None:
        with self._lock:
            timer = self._timers.pop(approval_id, None)
        if timer is not None:
            timer.cancel()

    def _schedule_timer(self, approval_id: int, timeout_seconds: int) -> None:
        self._cancel_timer(approval_id)
        delay = max(float(timeout_seconds), 0.1)
        timer = threading.Timer(delay, self._on_timer_expired, args=(approval_id,))
        timer.daemon = True
        with self._lock:
            self._timers[approval_id] = timer
        timer.start()

    def _on_timer_expired(self, approval_id: int) -> None:
        with self._lock:
            self._timers.pop(approval_id, None)
        try:
            self.check_expired_approvals()
        except Exception:
            logger.debug("Timer expiry check skipped or failed for approval %s", approval_id)

    def _register_recovery_expectation(
        self,
        cmd_log: Any,
        telemetry: TelemetryPayload | None,
    ) -> None:
        if (
            self.recovery_verifier is not None
            and getattr(self.command_dispatcher, "recovery_verifier", None) is None
        ):
            self.recovery_verifier.register_expectation(cmd_log, telemetry=telemetry)

    def serialize_approval(
        self,
        row: ApprovalRequest,
        *,
        now_epoch_ms: int | None = None,
    ) -> ApprovalOut:
        now_ms = now_epoch_ms if now_epoch_ms is not None else utc_now_epoch_ms()
        remaining_s = (
            max(0, math.ceil((row.expires_at_epoch_ms - now_ms) / 1000.0))
            if row.status == "pending"
            else 0
        )
        load_cfg = (
            self.policy_engine.get_load_config(row.target_load_id)
            if row.target_load_id
            else None
        )
        return ApprovalOut(
            id=int(row.id or 0),
            incident_id=row.incident_id,
            source=row.source,
            node=row.node,
            created_at=_dt_to_iso(row.created_at) or utc_now_iso(),
            expires_at=_epoch_ms_to_iso(row.expires_at_epoch_ms),
            expires_at_epoch_ms=row.expires_at_epoch_ms,
            remaining_seconds=remaining_s,
            risk_level=row.risk_level,
            action=row.action,
            target_load_id=row.target_load_id,
            target_load_name=load_cfg.name if load_cfg is not None else None,
            reason=row.reason,
            diagnosis=row.diagnosis,
            confidence=float(row.confidence),
            safe_default_action=row.safe_default_action,
            timeout_seconds=row.timeout_seconds,
            status=row.status,
            decided_at=_dt_to_iso(row.decided_at),
            decided_by=row.decided_by,
            decision_note=row.decision_note,
            policy_validated=bool(row.policy_validated),
            policy_note=row.policy_note,
        )

    def classify_risk(
        self,
        action: CommandAction | str,
        target_load_id: str | None,
        diagnosis: DiagnosisLabel | str,
        confidence: float,
    ) -> RiskLevel:
        cmd_action = action if isinstance(action, CommandAction) else CommandAction(action)
        diag = (
            diagnosis
            if isinstance(diagnosis, DiagnosisLabel)
            else DiagnosisLabel(diagnosis)
        )
        load_cfg = (
            self.policy_engine.get_load_config(target_load_id)
            if target_load_id
            else None
        )

        if (
            cmd_action == CommandAction.EMERGENCY_CUTOFF
            or (load_cfg is not None and (load_cfg.critical or load_cfg.priority == 1))
            or diag == DiagnosisLabel.UNCERTAIN_ESCALATE
            or confidence < 0.75
        ):
            return RiskLevel.HIGH

        if cmd_action == CommandAction.PING:
            return RiskLevel.LOW

        if (
            cmd_action == CommandAction.SHED_LOAD
            and load_cfg is not None
            and load_cfg.sheddable
            and not load_cfg.critical
            and load_cfg.priority >= 3
        ):
            return RiskLevel.LOW

        if cmd_action == CommandAction.RESTORE_LOAD or (
            cmd_action == CommandAction.SHED_LOAD
            and load_cfg is not None
            and load_cfg.priority == 2
        ):
            return RiskLevel.MEDIUM

        return RiskLevel.MEDIUM

    def evaluate_and_gate(
        self,
        *,
        source: str,
        node: str,
        action: CommandAction | str,
        target_load_id: str | None,
        reason: str,
        diagnosis: DiagnosisLabel | str,
        confidence: float,
        telemetry: TelemetryPayload | None = None,
        incident_id: int | None = None,
    ) -> dict[str, Any]:
        diag_str = diagnosis.value if isinstance(diagnosis, DiagnosisLabel) else str(diagnosis)
        action_str = action.value if isinstance(action, CommandAction) else str(action)

        decision = self.policy_engine.validate_action(
            action_str, target_load_id, telemetry=telemetry
        )
        if not decision.allowed:
            record_audit_safe(
                event_type="policy_violation",
                severity="warning",
                source=source,
                node=node,
                actor="action_gate",
                summary=f"Blocked proposed {action_str} ({target_load_id}): {decision.reason}",
                details={
                    "action": action_str,
                    "target_load_id": target_load_id,
                    "violated_rules": decision.violated_rules,
                    "incident_id": incident_id,
                },
                stream_manager=self.stream_manager,
                engine=self._engine,
            )
            return {
                "allowed": False,
                "status": "rejected_policy",
                "violated_rules": decision.violated_rules,
                "reason": decision.reason,
                "command_dispatched": False,
                "cmd_id": None,
            }

        cmd_action = decision.action
        risk = self.classify_risk(cmd_action, target_load_id, diag_str, confidence)
        approval_cfg = self.policy_engine.config.approval
        now_ms = utc_now_epoch_ms()
        now_dt = utcnow()

        if risk == RiskLevel.LOW:
            with self._lock:
                with session_scope(self._engine) as session:
                    in_flight_stmt = (
                        select(CommandLog)
                        .where(
                            CommandLog.source == source,
                            CommandLog.node == node,
                            CommandLog.action == cmd_action.value,
                            CommandLog.delivery_status == "sent",
                        )
                        .order_by(CommandLog.id.desc())
                    )
                    in_flight_rows = list(session.exec(in_flight_stmt).all())
                    existing_cmd = next(
                        (
                            item
                            for item in in_flight_rows
                            if item.target_load_id == target_load_id
                            and (item.expires_at_ms is None or item.expires_at_ms > now_ms)
                        ),
                        None,
                    )
                    if existing_cmd is not None:
                        existing_approval_dict: dict[str, Any] | None = None
                        if existing_cmd.approval_id is not None:
                            existing_app = session.get(
                                ApprovalRequest, existing_cmd.approval_id
                            )
                            if existing_app is not None:
                                existing_approval_dict = self.serialize_approval(
                                    existing_app, now_epoch_ms=now_ms
                                ).model_dump(mode="json")
                        return {
                            "allowed": True,
                            "status": "deduplicated_in_flight",
                            "deduplicated": True,
                            "risk_level": risk.value,
                            "approval": existing_approval_dict,
                            "command_dispatched": False,
                            "cmd_id": existing_cmd.cmd_id,
                        }

                    req = ApprovalRequest(
                        incident_id=incident_id,
                        source=source,
                        node=node,
                        action=cmd_action.value,
                        target_load_id=target_load_id,
                        risk_level=risk.value,
                        status="auto_approved",
                        reason=reason,
                        diagnosis=diag_str,
                        confidence=float(confidence),
                        safe_default_action=approval_cfg.safe_default_action,
                        timeout_seconds=approval_cfg.timeout_seconds,
                        expires_at_epoch_ms=now_ms,
                        decided_by="action_gate",
                        decision_note="Low-risk action auto-approved after deterministic policy validation",
                        policy_validated=True,
                        policy_note=decision.reason[:255],
                        created_at=now_dt,
                        decided_at=now_dt,
                    )
                    session.add(req)
                    session.commit()
                    session.refresh(req)
                    out_model = self.serialize_approval(req, now_epoch_ms=now_ms)
                    approval_id = req.id

                record_audit_safe(
                    event_type="approval_auto_approved",
                    severity="info",
                    source=source,
                    node=node,
                    actor="action_gate",
                    summary=(
                        f"Auto-approved low-risk {cmd_action.value} "
                        f"({target_load_id or 'all'})"
                    ),
                    details={
                        "approval_id": approval_id,
                        "incident_id": incident_id,
                        "risk_level": risk.value,
                        "diagnosis": diag_str,
                        "confidence": float(confidence),
                    },
                    stream_manager=self.stream_manager,
                    engine=self._engine,
                )

                cmd_log = self.command_dispatcher.dispatch(
                    node=node,
                    source=source,
                    action=cmd_action,
                    target_load_id=target_load_id,
                    reason=reason,
                    incident_id=incident_id,
                    approval_id=approval_id,
                    telemetry=telemetry,
                )
                self._register_recovery_expectation(cmd_log, telemetry)

            out_dict = out_model.model_dump(mode="json")
            self.stream_manager.publish_sync("approval", out_dict)
            return {
                "allowed": True,
                "status": "auto_approved",
                "risk_level": risk.value,
                "approval": out_dict,
                "command_dispatched": True,
                "cmd_id": cmd_log.cmd_id,
            }

        with self._lock:
            with session_scope(self._engine) as session:
                stmt = (
                    select(ApprovalRequest)
                    .where(
                        ApprovalRequest.source == source,
                        ApprovalRequest.node == node,
                        ApprovalRequest.action == cmd_action.value,
                        ApprovalRequest.status == "pending",
                    )
                    .order_by(ApprovalRequest.id.desc())
                )
                existing_rows = list(session.exec(stmt).all())
                existing = next(
                    (
                        item
                        for item in existing_rows
                        if item.target_load_id == target_load_id
                        and item.expires_at_epoch_ms > now_ms
                    ),
                    None,
                )
                if existing is not None:
                    out_dict = self.serialize_approval(
                        existing, now_epoch_ms=now_ms
                    ).model_dump(mode="json")
                    return {
                        "allowed": True,
                        "status": "pending",
                        "deduplicated": True,
                        "risk_level": existing.risk_level,
                        "approval": out_dict,
                        "command_dispatched": False,
                        "cmd_id": None,
                    }

                expires_ms = now_ms + int(approval_cfg.timeout_seconds) * 1000
                req = ApprovalRequest(
                    incident_id=incident_id,
                    source=source,
                    node=node,
                    action=cmd_action.value,
                    target_load_id=target_load_id,
                    risk_level=risk.value,
                    status="pending",
                    reason=reason,
                    diagnosis=diag_str,
                    confidence=float(confidence),
                    safe_default_action=approval_cfg.safe_default_action,
                    timeout_seconds=approval_cfg.timeout_seconds,
                    expires_at_epoch_ms=expires_ms,
                    policy_validated=True,
                    policy_note=decision.reason[:255],
                    created_at=now_dt,
                )
                session.add(req)
                session.commit()
                session.refresh(req)
                out_model = self.serialize_approval(req, now_epoch_ms=now_ms)
                approval_id = int(req.id or 0)

        self._schedule_timer(approval_id, approval_cfg.timeout_seconds)

        record_audit_safe(
            event_type="approval_requested",
            severity="warning" if risk == RiskLevel.HIGH else "info",
            source=source,
            node=node,
            actor="action_gate",
            summary=(
                f"Approval #{approval_id} requested ({risk.value} risk): "
                f"{cmd_action.value} ({target_load_id or 'all'})"
            ),
            details={
                "approval_id": approval_id,
                "incident_id": incident_id,
                "risk_level": risk.value,
                "timeout_seconds": approval_cfg.timeout_seconds,
                "safe_default_action": approval_cfg.safe_default_action,
            },
            stream_manager=self.stream_manager,
            engine=self._engine,
        )

        out_dict = out_model.model_dump(mode="json")
        self.stream_manager.publish_sync("approval", out_dict)
        return {
            "allowed": True,
            "status": "pending",
            "deduplicated": False,
            "risk_level": risk.value,
            "approval": out_dict,
            "command_dispatched": False,
            "cmd_id": None,
        }

    def approve(
        self,
        approval_id: int,
        *,
        actor: str = "operator",
        note: str | None = None,
        telemetry: TelemetryPayload | None = None,
    ) -> ApprovalDecisionResponse:
        self._cancel_timer(approval_id)
        now_ms = utc_now_epoch_ms()
        now_dt = utcnow()

        with self._lock:
            with session_scope(self._engine) as session:
                req = session.get(ApprovalRequest, approval_id)
                if req is None:
                    raise ApprovalNotFoundError(
                        f"Approval request {approval_id} not found"
                    )
                if req.status != "pending":
                    raise ApprovalConflictError(
                        f"Approval request {approval_id} is already '{req.status}'"
                    )
                if req.expires_at_epoch_ms <= now_ms:
                    raise ApprovalConflictError(
                        f"Approval request {approval_id} has expired"
                    )

                decision = self.policy_engine.validate_action(
                    req.action, req.target_load_id, telemetry=telemetry
                )
                if not decision.allowed:
                    req.policy_validated = False
                    req.policy_note = decision.reason[:255]
                    session.add(req)
                    session.commit()
                    record_audit_safe(
                        event_type="policy_violation",
                        severity="warning",
                        source=req.source,
                        node=req.node,
                        actor=actor,
                        summary=f"Approved action #{approval_id} blocked by policy: {decision.reason}",
                        details={
                            "approval_id": approval_id,
                            "violated_rules": decision.violated_rules,
                        },
                        stream_manager=self.stream_manager,
                        engine=self._engine,
                    )
                    raise ApprovalPolicyError(decision.reason)

                req.status = "approved"
                req.decided_by = actor[:64]
                req.decision_note = note[:255] if note else None
                req.decided_at = now_dt
                req.policy_validated = True
                req.policy_note = decision.reason[:255]
                session.add(req)
                session.commit()
                session.refresh(req)

                req_node = req.node
                req_source = req.source
                req_action = req.action
                req_target = req.target_load_id
                req_reason = req.reason or f"Approved by {actor}"
                req_incident_id = req.incident_id

            cmd_log = self.command_dispatcher.dispatch(
                node=req_node,
                source=req_source,
                action=req_action,
                target_load_id=req_target,
                reason=req_reason,
                incident_id=req_incident_id,
                approval_id=approval_id,
                telemetry=telemetry,
            )
            self._register_recovery_expectation(cmd_log, telemetry)

            with session_scope(self._engine) as session:
                req = session.get(ApprovalRequest, approval_id)
                assert req is not None
                req.status = "executed"
                session.add(req)
                session.commit()
                session.refresh(req)
                out_model = self.serialize_approval(req, now_epoch_ms=now_ms)

        record_audit_safe(
            event_type="approval_approved",
            severity="info",
            source=req_source,
            node=req_node,
            actor=actor,
            summary=f"Approval #{approval_id} approved by {actor} -> {req_action}",
            details={
                "approval_id": approval_id,
                "cmd_id": cmd_log.cmd_id,
                "note": note,
            },
            stream_manager=self.stream_manager,
            engine=self._engine,
        )
        self.stream_manager.publish_sync("approval", out_model.model_dump(mode="json"))
        return ApprovalDecisionResponse(
            approval=out_model,
            command_dispatched=True,
            cmd_id=cmd_log.cmd_id,
            message=f"Approval {approval_id} approved and command {cmd_log.cmd_id} dispatched",
        )

    def deny(
        self,
        approval_id: int,
        *,
        actor: str = "operator",
        note: str | None = None,
    ) -> ApprovalDecisionResponse:
        now_ms = utc_now_epoch_ms()
        now_dt = utcnow()

        with self._lock:
            with session_scope(self._engine) as session:
                req = session.get(ApprovalRequest, approval_id)
                if req is None:
                    raise ApprovalNotFoundError(
                        f"Approval request {approval_id} not found"
                    )
                if req.status != "pending":
                    raise ApprovalConflictError(
                        f"Approval request {approval_id} is already '{req.status}'"
                    )
                if (
                    req.expires_at_epoch_ms is not None
                    and req.expires_at_epoch_ms <= now_ms
                ):
                    raise ApprovalConflictError(
                        f"Approval request {approval_id} has expired"
                    )

                self._cancel_timer(approval_id)
                req.status = "denied"
                req.decided_by = actor[:64]
                req.decision_note = note[:255] if note else None
                req.decided_at = now_dt
                session.add(req)
                session.commit()
                session.refresh(req)
                out_model = self.serialize_approval(req, now_epoch_ms=now_ms)
                req_source = req.source
                req_node = req.node
                req_action = req.action

        record_audit_safe(
            event_type="approval_denied",
            severity="info",
            source=req_source,
            node=req_node,
            actor=actor,
            summary=f"Approval #{approval_id} denied by {actor} ({req_action})",
            details={"approval_id": approval_id, "note": note},
            stream_manager=self.stream_manager,
            engine=self._engine,
        )
        self.stream_manager.publish_sync("approval", out_model.model_dump(mode="json"))
        return ApprovalDecisionResponse(
            approval=out_model,
            command_dispatched=False,
            cmd_id=None,
            message=f"Approval {approval_id} denied by {actor}",
        )

    def _select_lowest_priority_shed_target(
        self,
        *,
        source: str,
        node: str,
        telemetry: TelemetryPayload | None,
    ) -> str | None:
        if (
            telemetry is not None
            and telemetry.node == node
            and telemetry.source.value == source
        ):
            candidates: list[tuple[int, float, str]] = []
            for load in telemetry.loads:
                if not load.relay_on:
                    continue
                cfg = self.policy_engine.get_load_config(load.id)
                if cfg is None or cfg.critical or not cfg.sheddable:
                    continue
                candidates.append((cfg.priority, load.power_w, load.id))
            if candidates:
                candidates.sort(key=lambda item: (-item[0], -item[1], item[2]))
                return candidates[0][2]
            return None

        with session_scope(self._engine) as session:
            all_rows = list(
                session.exec(
                    select(LoadState).where(LoadState.source == source)
                ).all()
            )
            if all_rows:
                active_candidates = [
                    row
                    for row in all_rows
                    if row.relay_on and row.sheddable and not row.critical
                ]
                if not active_candidates:
                    return None
                active_candidates.sort(
                    key=lambda row: (-row.priority, -row.power_w, row.load_id)
                )
                return active_candidates[0].load_id

        policy_candidates = [
            cfg
            for cfg in self.policy_engine.config.loads
            if cfg.sheddable and not cfg.critical
        ]
        if policy_candidates:
            policy_candidates.sort(key=lambda cfg: (-cfg.priority, cfg.id))
            return policy_candidates[0].id
        return None

    def check_expired_approvals(
        self,
        now_epoch_ms: int | None = None,
        telemetry: TelemetryPayload | None = None,
    ) -> list[dict[str, Any]]:
        now_ms = now_epoch_ms if now_epoch_ms is not None else utc_now_epoch_ms()
        now_dt = utcnow()
        results: list[dict[str, Any]] = []

        with self._lock:
            with session_scope(self._engine) as session:
                stmt = (
                    select(ApprovalRequest)
                    .where(
                        ApprovalRequest.status == "pending",
                        ApprovalRequest.expires_at_epoch_ms <= now_ms,
                    )
                    .order_by(ApprovalRequest.id.asc())
                )
                expired_rows = list(session.exec(stmt).all())
                expired_ids = [int(r.id) for r in expired_rows if r.id is not None]

            for approval_id in expired_ids:
                self._cancel_timer(approval_id)
                with session_scope(self._engine) as session:
                    req = session.get(ApprovalRequest, approval_id)
                    if req is None or req.status != "pending":
                        continue

                    req.status = "expired"
                    req.decided_by = "timeout_safe_default"
                    req.decided_at = now_dt
                    req.decision_note = (
                        f"Approval timed out; triggering safe default '{req.safe_default_action}'"
                    )[:255]
                    session.add(req)
                    session.commit()
                    session.refresh(req)

                    req_source = req.source
                    req_node = req.node
                    req_safe_default = req.safe_default_action
                    req_incident_id = req.incident_id
                    out_model = self.serialize_approval(req, now_epoch_ms=now_ms)

                dispatched = False
                cmd_id: str | None = None
                target_id: str | None = None
                safe_action: CommandAction | None = None

                if req_safe_default == "shed_lowest_priority":
                    target_id = self._select_lowest_priority_shed_target(
                        source=req_source,
                        node=req_node,
                        telemetry=telemetry,
                    )
                    if target_id is not None:
                        safe_action = CommandAction.SHED_LOAD
                elif req_safe_default == "emergency_cutoff":
                    safe_action = CommandAction.EMERGENCY_CUTOFF

                if safe_action is not None:
                    decision = self.policy_engine.validate_action(
                        safe_action, target_id, telemetry=telemetry
                    )
                    if decision.allowed:
                        cmd_log = self.command_dispatcher.dispatch(
                            node=req_node,
                            source=req_source,
                            action=safe_action,
                            target_load_id=target_id,
                            reason=f"Safe-default timeout for approval #{approval_id}",
                            incident_id=req_incident_id,
                            approval_id=approval_id,
                            telemetry=telemetry,
                        )
                        self._register_recovery_expectation(cmd_log, telemetry)
                        dispatched = True
                        cmd_id = cmd_log.cmd_id
                    else:
                        record_audit_safe(
                            event_type="policy_violation",
                            severity="warning",
                            source=req_source,
                            node=req_node,
                            actor="action_gate",
                            summary=f"Safe default for approval #{approval_id} blocked by policy: {decision.reason}",
                            details={
                                "approval_id": approval_id,
                                "violated_rules": decision.violated_rules,
                            },
                            stream_manager=self.stream_manager,
                            engine=self._engine,
                        )

                record_audit_safe(
                    event_type="approval_timeout_safe_default",
                    severity="warning",
                    source=req_source,
                    node=req_node,
                    actor="action_gate",
                    summary=(
                        f"Approval #{approval_id} expired; safe default '{req_safe_default}' "
                        + (f"dispatched on {target_id}" if dispatched else "did not dispatch")
                    ),
                    details={
                        "approval_id": approval_id,
                        "incident_id": req_incident_id,
                        "safe_default_action": req_safe_default,
                        "target_load_id": target_id,
                        "command_dispatched": dispatched,
                        "cmd_id": cmd_id,
                    },
                    stream_manager=self.stream_manager,
                    engine=self._engine,
                )
                self.stream_manager.publish_sync(
                    "approval", out_model.model_dump(mode="json")
                )
                results.append(
                    {
                        "approval_id": approval_id,
                        "status": "expired",
                        "safe_default_action": req_safe_default,
                        "target_load_id": target_id,
                        "command_dispatched": dispatched,
                        "cmd_id": cmd_id,
                    }
                )

        return results

    def list_approvals(
        self,
        status: str | None = None,
        source: str | None = None,
        limit: int = 100,
    ) -> list[ApprovalOut]:
        now_ms = utc_now_epoch_ms()
        with session_scope(self._engine) as session:
            stmt = select(ApprovalRequest)
            if status:
                stmt = stmt.where(ApprovalRequest.status == status)
            if source:
                stmt = stmt.where(ApprovalRequest.source == source)
            stmt = stmt.order_by(ApprovalRequest.id.desc()).limit(limit)
            rows = list(session.exec(stmt).all())
            return [self.serialize_approval(r, now_epoch_ms=now_ms) for r in rows]
