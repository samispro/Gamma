from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy.engine import Engine
from sqlmodel import select

from app.audit import record_audit_safe
from app.database import session_scope
from app.models import CommandLog, Incident
from app.policy_engine import PolicyEngine
from app.schemas import (
    AckPayload,
    AckStatus,
    AnomalyResult,
    CommandAction,
    DiagnosisLabel,
    TelemetryPayload,
)
from app.stream import StreamManager, utc_now_epoch_ms

if TYPE_CHECKING:
    from app.incident_reporter import IncidentReporter


@dataclass
class _PendingVerification:
    cmd_id: str
    node: str
    source: str
    action: str
    target_load_id: str | None
    incident_id: int | None
    sent_epoch_ms: int
    deadline_epoch_ms: int
    ack_received: bool = False
    pre_power_w: float | None = None
    pre_temperature_c: float | None = None
    pre_vib_rms_g: float | None = None


class RecoveryVerifier:
    """Evaluates command acks and post-command telemetry to verify physical recovery."""

    def __init__(
        self,
        policy_engine: PolicyEngine,
        stream_manager: StreamManager,
        engine: Engine | None = None,
        incident_reporter: IncidentReporter | None = None,
        verification_window_s: float = 10.0,
    ) -> None:
        self.policy_engine = policy_engine
        self.stream_manager = stream_manager
        self._engine = engine
        self.incident_reporter = incident_reporter
        self.verification_window_s = float(verification_window_s)
        self._lock = threading.RLock()
        self._pending: dict[str, _PendingVerification] = {}

    def register_expectation(
        self,
        cmd_log: CommandLog,
        telemetry: TelemetryPayload | None = None,
    ) -> None:
        if cmd_log.action == CommandAction.PING.value:
            return
        window_ms = int(self.verification_window_s * 1000)
        sent_ms = cmd_log.sent_epoch_ms if cmd_log.sent_epoch_ms > 0 else utc_now_epoch_ms()
        with self._lock:
            existing = self._pending.get(cmd_log.cmd_id)
            if existing is None:
                self._pending[cmd_log.cmd_id] = _PendingVerification(
                    cmd_id=cmd_log.cmd_id,
                    node=cmd_log.node,
                    source=cmd_log.source,
                    action=cmd_log.action,
                    target_load_id=cmd_log.target_load_id,
                    incident_id=cmd_log.incident_id,
                    sent_epoch_ms=sent_ms,
                    deadline_epoch_ms=sent_ms + window_ms,
                    ack_received=False,
                    pre_power_w=telemetry.total_power_w if telemetry is not None else None,
                    pre_temperature_c=telemetry.temperature_c if telemetry is not None else None,
                    pre_vib_rms_g=telemetry.vibration.rms_g if telemetry is not None else None,
                )
            elif telemetry is not None:
                if existing.pre_power_w is None:
                    existing.pre_power_w = telemetry.total_power_w
                if existing.pre_temperature_c is None:
                    existing.pre_temperature_c = telemetry.temperature_c
                if existing.pre_vib_rms_g is None:
                    existing.pre_vib_rms_g = telemetry.vibration.rms_g

        if cmd_log.incident_id is not None and self.incident_reporter is not None:
            self.incident_reporter.update_incident_recovery(
                cmd_log.incident_id,
                "pending",
                f"Dispatched {cmd_log.action} ({cmd_log.cmd_id}); awaiting device ack and recovery telemetry",
                status="mitigating",
                command_log=cmd_log,
            )

    def _update_command_verification(
        self,
        cmd_id: str,
        *,
        verified: bool,
        detail: str,
    ) -> CommandLog | None:
        with session_scope(self._engine) as session:
            row = session.exec(select(CommandLog).where(CommandLog.cmd_id == cmd_id)).first()
            if row is None:
                return None
            row.verified = verified
            row.verification_detail = detail[:255]
            session.add(row)
            session.commit()
            session.refresh(row)
            session.expunge(row)
            return row

    def _fail_verification(
        self,
        *,
        cmd_id: str,
        node: str,
        source: str,
        incident_id: int | None,
        detail: str,
        severity: str = "critical",
    ) -> dict[str, Any]:
        cmd_row = self._update_command_verification(cmd_id, verified=False, detail=detail)
        if incident_id is not None:
            if self.incident_reporter is not None:
                self.incident_reporter.update_incident_recovery(
                    incident_id,
                    "failed",
                    detail,
                    status="escalated",
                    command_log=cmd_row,
                )
            else:
                with session_scope(self._engine) as session:
                    inc = session.get(Incident, incident_id)
                    if inc is not None:
                        inc.recovery_status = "failed"
                        inc.recovery_detail = detail[:512]
                        inc.status = "escalated"
                        session.add(inc)
                        session.commit()

        record_audit_safe(
            event_type="recovery_failed",
            severity=severity,
            source=source,
            node=node,
            actor="recovery_verifier",
            summary=detail,
            details={
                "cmd_id": cmd_id,
                "incident_id": incident_id,
                "detail": detail,
            },
            stream_manager=self.stream_manager,
            engine=self._engine,
        )
        return {
            "cmd_id": cmd_id,
            "incident_id": incident_id,
            "status": "failed",
            "verified": False,
            "detail": detail,
        }

    def _pass_verification(
        self,
        *,
        cmd_id: str,
        node: str,
        source: str,
        incident_id: int | None,
        detail: str,
    ) -> dict[str, Any]:
        cmd_row = self._update_command_verification(cmd_id, verified=True, detail=detail)
        if incident_id is not None:
            if self.incident_reporter is not None:
                self.incident_reporter.update_incident_recovery(
                    incident_id,
                    "verified",
                    detail,
                    status="resolved",
                    command_log=cmd_row,
                )
            else:
                with session_scope(self._engine) as session:
                    inc = session.get(Incident, incident_id)
                    if inc is not None:
                        inc.recovery_status = "verified"
                        inc.recovery_detail = detail[:512]
                        inc.status = "resolved"
                        session.add(inc)
                        session.commit()

        record_audit_safe(
            event_type="recovery_verified",
            severity="info",
            source=source,
            node=node,
            actor="recovery_verifier",
            summary=detail,
            details={
                "cmd_id": cmd_id,
                "incident_id": incident_id,
                "detail": detail,
            },
            stream_manager=self.stream_manager,
            engine=self._engine,
        )
        return {
            "cmd_id": cmd_id,
            "incident_id": incident_id,
            "status": "verified",
            "verified": True,
            "detail": detail,
        }

    def on_ack(self, cmd_log: CommandLog, ack: AckPayload) -> None:
        if cmd_log.action == CommandAction.PING.value:
            with self._lock:
                self._pending.pop(cmd_log.cmd_id, None)
            if ack.status == AckStatus.OK:
                self._update_command_verification(
                    cmd_log.cmd_id,
                    verified=True,
                    detail="Ping acknowledged",
                )
            else:
                self._update_command_verification(
                    cmd_log.cmd_id,
                    verified=False,
                    detail=f"Ping failed ({ack.status.value}): {ack.detail}",
                )
            return

        if ack.status == AckStatus.LOCAL_SAFETY_OVERRIDE:
            with self._lock:
                self._pending.pop(cmd_log.cmd_id, None)
            detail = f"local_safety_override: {ack.detail or 'device local safety cutoff active'}"
            self._fail_verification(
                cmd_id=cmd_log.cmd_id,
                node=cmd_log.node,
                source=cmd_log.source,
                incident_id=cmd_log.incident_id,
                detail=detail,
                severity="critical",
            )
            return

        if ack.status in (
            AckStatus.REJECTED_EXPIRED,
            AckStatus.REJECTED_INVALID,
            AckStatus.ERROR,
        ):
            with self._lock:
                self._pending.pop(cmd_log.cmd_id, None)
            detail = f"Command {cmd_log.action} ack failed ({ack.status.value}): {ack.detail or 'rejected'}"
            self._fail_verification(
                cmd_id=cmd_log.cmd_id,
                node=cmd_log.node,
                source=cmd_log.source,
                incident_id=cmd_log.incident_id,
                detail=detail,
                severity="critical",
            )
            return

        if ack.status == AckStatus.OK:
            window_ms = int(self.verification_window_s * 1000)
            ack_ms = ack.epoch_ms if ack.epoch_ms > 0 else utc_now_epoch_ms()
            with self._lock:
                entry = self._pending.get(cmd_log.cmd_id)
                if entry is None:
                    entry = _PendingVerification(
                        cmd_id=cmd_log.cmd_id,
                        node=cmd_log.node,
                        source=cmd_log.source,
                        action=cmd_log.action,
                        target_load_id=cmd_log.target_load_id,
                        incident_id=cmd_log.incident_id,
                        sent_epoch_ms=cmd_log.sent_epoch_ms,
                        deadline_epoch_ms=ack_ms + window_ms,
                        ack_received=True,
                    )
                    self._pending[cmd_log.cmd_id] = entry
                else:
                    entry.ack_received = True
                    entry.deadline_epoch_ms = ack_ms + window_ms

    def on_command_timeout(self, cmd_log: CommandLog) -> None:
        with self._lock:
            self._pending.pop(cmd_log.cmd_id, None)
        detail = f"Command {cmd_log.action} ({cmd_log.cmd_id}) timed out awaiting ack"
        self._fail_verification(
            cmd_id=cmd_log.cmd_id,
            node=cmd_log.node,
            source=cmd_log.source,
            incident_id=cmd_log.incident_id,
            detail=detail,
            severity="critical",
        )

    def _get_incident_diagnosis(self, incident_id: int | None) -> str | None:
        if incident_id is None:
            return None
        with session_scope(self._engine) as session:
            inc = session.get(Incident, incident_id)
            return inc.diagnosis if inc is not None else None

    def evaluate_telemetry(
        self,
        payload: TelemetryPayload,
        anomaly: AnomalyResult,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        with self._lock:
            candidates = [
                entry
                for entry in self._pending.values()
                if entry.node == payload.node
                and entry.source == payload.source.value
                and payload.epoch_ms >= entry.sent_epoch_ms
            ]

        if not candidates:
            return results

        eff_cap = self.policy_engine.effective_power_cap_w()
        thresholds = self.policy_engine.config.thresholds

        for entry in candidates:
            if payload.local_safety.tripped:
                with self._lock:
                    if entry.cmd_id not in self._pending:
                        continue
                    self._pending.pop(entry.cmd_id, None)
                detail = (
                    f"Local safety tripped during recovery verification: "
                    f"{payload.local_safety.reason or 'unspecified'}"
                )
                results.append(
                    self._fail_verification(
                        cmd_id=entry.cmd_id,
                        node=entry.node,
                        source=entry.source,
                        incident_id=entry.incident_id,
                        detail=detail,
                        severity="critical",
                    )
                )
                continue

            verified = False
            detail = ""
            inc_diag = self._get_incident_diagnosis(entry.incident_id)
            loads_by_id = {load.id: load for load in payload.loads}

            if entry.action == CommandAction.SHED_LOAD.value:
                target = loads_by_id.get(entry.target_load_id or "")
                target_off = target is not None and not target.relay_on
                power_ok = payload.total_power_w <= eff_cap
                if target_off and power_ok:
                    if inc_diag == DiagnosisLabel.ROTOR_IMBALANCE.value:
                        if not payload.vibration.valid or payload.vibration.rms_g < thresholds.vibration_rms_warn_g:
                            verified = True
                            detail = (
                                f"Verified shed_load on {entry.target_load_id}: relay OFF, "
                                f"vibration_rms={payload.vibration.rms_g:.3f}g < {thresholds.vibration_rms_warn_g:.3f}g, "
                                f"power={payload.total_power_w:.1f}W"
                            )
                    elif inc_diag == DiagnosisLabel.OVERHEATING.value:
                        temp_ok = payload.temperature_c is None or (
                            payload.temperature_c < thresholds.temperature_critical_c
                            and (
                                payload.temperature_c < thresholds.temperature_warn_c
                                or (
                                    entry.pre_temperature_c is not None
                                    and payload.temperature_c < entry.pre_temperature_c
                                )
                            )
                        )
                        if temp_ok:
                            verified = True
                            detail = (
                                f"Verified shed_load on {entry.target_load_id}: relay OFF, "
                                f"temperature={payload.temperature_c}C, power={payload.total_power_w:.1f}W"
                            )
                    else:
                        verified = True
                        detail = (
                            f"Verified shed_load on {entry.target_load_id}: relay OFF and "
                            f"total_power={payload.total_power_w:.1f}W <= cap {eff_cap:.1f}W"
                        )

            elif entry.action == CommandAction.EMERGENCY_CUTOFF.value:
                sheddable_still_on = [
                    load.id
                    for load in payload.loads
                    if load.relay_on
                    and (cfg := self.policy_engine.get_load_config(load.id)) is not None
                    and cfg.sheddable
                    and not cfg.critical
                ]
                power_ok = payload.total_power_w <= eff_cap
                temp_ok = (
                    inc_diag != DiagnosisLabel.OVERHEATING.value
                    or payload.temperature_c is None
                    or payload.temperature_c < thresholds.temperature_critical_c
                )
                if not sheddable_still_on and power_ok and temp_ok:
                    verified = True
                    detail = (
                        f"Verified emergency_cutoff: all sheddable loads OFF, "
                        f"total_power={payload.total_power_w:.1f}W <= {eff_cap:.1f}W"
                    )

            elif entry.action == CommandAction.RESTORE_LOAD.value:
                target = loads_by_id.get(entry.target_load_id or "")
                target_on = target is not None and target.relay_on
                power_ok = payload.total_power_w <= eff_cap
                if target_on and power_ok and not anomaly.detected:
                    verified = True
                    detail = (
                        f"Verified restore_load on {entry.target_load_id}: relay ON, "
                        f"total_power={payload.total_power_w:.1f}W <= {eff_cap:.1f}W"
                    )

            if verified:
                with self._lock:
                    if entry.cmd_id not in self._pending:
                        continue
                    self._pending.pop(entry.cmd_id, None)
                results.append(
                    self._pass_verification(
                        cmd_id=entry.cmd_id,
                        node=entry.node,
                        source=entry.source,
                        incident_id=entry.incident_id,
                        detail=detail,
                    )
                )
            elif payload.epoch_ms > entry.deadline_epoch_ms:
                with self._lock:
                    if entry.cmd_id not in self._pending:
                        continue
                    self._pending.pop(entry.cmd_id, None)
                timeout_detail = (
                    f"Recovery verification timed out for {entry.action} "
                    f"({entry.target_load_id or 'all'}): post-command telemetry did not recover within {self.verification_window_s:.1f}s"
                )
                results.append(
                    self._fail_verification(
                        cmd_id=entry.cmd_id,
                        node=entry.node,
                        source=entry.source,
                        incident_id=entry.incident_id,
                        detail=timeout_detail,
                        severity="warning",
                    )
                )

        return results

    def check_expired_verifications(
        self,
        now_epoch_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        now_ms = now_epoch_ms if now_epoch_ms is not None else utc_now_epoch_ms()
        expired: list[_PendingVerification] = []
        with self._lock:
            for cmd_id, entry in list(self._pending.items()):
                if now_ms >= entry.deadline_epoch_ms:
                    expired.append(entry)
                    self._pending.pop(cmd_id, None)

        results: list[dict[str, Any]] = []
        for entry in expired:
            detail = (
                f"Recovery verification window ({self.verification_window_s:.1f}s) expired "
                f"for {entry.action} ({entry.target_load_id or 'all'})"
            )
            results.append(
                self._fail_verification(
                    cmd_id=entry.cmd_id,
                    node=entry.node,
                    source=entry.source,
                    incident_id=entry.incident_id,
                    detail=detail,
                    severity="warning",
                )
            )
        return results
