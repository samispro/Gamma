from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlmodel import Session, select

from app.action_gate import (
    ActionGate,
    ApprovalConflictError,
    ApprovalNotFoundError,
    ApprovalPolicyError,
)
from app.anomaly_detector import RollingBaselineAnomalyDetector
from app.audit import query_audit_events
from app.command_dispatcher import CommandDispatcher
from app.config import Settings
from app.database import configure_database, init_db
from app.incident_reporter import IncidentReporter
from app.models import ApprovalRequest, CommandLog
from app.mqtt_client import GridGuardMQTTPipeline, SourceManager
from app.policy_engine import PolicyEngine
from app.recovery_verifier import RecoveryVerifier
from app.schemas import (
    AckPayload,
    AckStatus,
    CommandAction,
    CommandPayload,
    DiagnosisLabel,
    LoadTelemetryPayload,
    LocalSafetyPayload,
    RiskLevel,
    TelemetryPayload,
    VibrationPayload,
)
from app.stream import StreamManager, utc_now_epoch_ms, utc_now_iso

POLICY_PATH = Path(__file__).resolve().parents[1] / "config" / "policy.yaml"


class _FakePipeline(GridGuardMQTTPipeline):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.published_commands: list[tuple[str, CommandPayload]] = []

    def publish_command(
        self,
        node: str,
        cmd_payload: dict[str, Any] | CommandPayload,
    ) -> bool:
        parsed = (
            cmd_payload
            if isinstance(cmd_payload, CommandPayload)
            else CommandPayload.model_validate(cmd_payload)
        )
        self.published_commands.append((node, parsed))
        return True


def _make_telemetry(
    *,
    total_power_w: float = 110.0,
    tripped: bool = False,
    load_states: dict[str, tuple[float, bool, str]] | None = None,
) -> TelemetryPayload:
    defaults = {
        "load_1": (1.0, True, "on"),
        "load_2": (3.2, True, "on"),
        "load_3": (2.8, True, "on"),
        "load_4": (2.1, True, "on"),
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
        ts=utc_now_iso(),
        epoch_ms=utc_now_epoch_ms(),
        seq=20,
        total_power_w=total_power_w,
        bus_voltage_v=12.0,
        temperature_c=33.0,
        vibration=VibrationPayload(
            rms_g=0.06,
            peak_g=0.14,
            dominant_freq_hz=50.0,
            sample_rate_hz=800.0,
            valid=True,
        ),
        loads=loads,
        local_safety=LocalSafetyPayload(tripped=tripped, reason="over_temp" if tripped else ""),
    )


def _setup_stack(tmp_path: Path, *, ack_timeout_s: float = 1.0, max_retries: int = 2):
    db_file = tmp_path / "gate_disp.db"
    engine = configure_database(f"sqlite:///{db_file}")
    init_db(engine)
    settings = Settings(
        database_url=f"sqlite:///{db_file}",
        mqtt_enabled=False,
        policy_path=str(POLICY_PATH),
    )
    policy_engine = PolicyEngine(POLICY_PATH)
    stream_manager = StreamManager()
    detector = RollingBaselineAnomalyDetector()
    source_mgr = SourceManager(engine=engine)
    pipeline = _FakePipeline(
        settings=settings,
        policy_engine=policy_engine,
        anomaly_detector=detector,
        source_manager=source_mgr,
        stream_manager=stream_manager,
        engine=engine,
    )
    reporter = IncidentReporter(stream_manager=stream_manager, engine=engine)
    verifier = RecoveryVerifier(
        policy_engine=policy_engine,
        stream_manager=stream_manager,
        engine=engine,
        incident_reporter=reporter,
        verification_window_s=10.0,
    )
    dispatcher = CommandDispatcher(
        pipeline=pipeline,
        policy_engine=policy_engine,
        stream_manager=stream_manager,
        engine=engine,
        ttl_ms=10_000,
        ack_timeout_s=ack_timeout_s,
        max_retries=max_retries,
        recovery_verifier=verifier,
    )
    gate = ActionGate(
        policy_engine=policy_engine,
        command_dispatcher=dispatcher,
        stream_manager=stream_manager,
        engine=engine,
        incident_reporter=reporter,
        recovery_verifier=verifier,
    )
    return engine, pipeline, gate, dispatcher, verifier, stream_manager


def test_risk_classification_matrix(tmp_path: Path) -> None:
    engine, _, gate, _, _, _ = _setup_stack(tmp_path)
    try:
        assert gate.classify_risk(CommandAction.PING, None, DiagnosisLabel.NORMAL, 0.9) == RiskLevel.LOW
        assert (
            gate.classify_risk(CommandAction.SHED_LOAD, "load_4", DiagnosisLabel.OVERLOAD, 0.90)
            == RiskLevel.LOW
        )
        assert (
            gate.classify_risk(CommandAction.SHED_LOAD, "load_3", DiagnosisLabel.OVERHEATING, 0.85)
            == RiskLevel.LOW
        )
        assert (
            gate.classify_risk(
                CommandAction.SHED_LOAD, "load_2", DiagnosisLabel.ROTOR_IMBALANCE, 0.88
            )
            == RiskLevel.MEDIUM
        )
        assert (
            gate.classify_risk(CommandAction.RESTORE_LOAD, "load_4", DiagnosisLabel.NORMAL, 0.95)
            == RiskLevel.MEDIUM
        )
        assert (
            gate.classify_risk(
                CommandAction.EMERGENCY_CUTOFF, None, DiagnosisLabel.OVERHEATING, 0.96
            )
            == RiskLevel.HIGH
        )
        assert (
            gate.classify_risk(CommandAction.SHED_LOAD, "load_1", DiagnosisLabel.OVERLOAD, 0.95)
            == RiskLevel.HIGH
        )
        assert (
            gate.classify_risk(
                CommandAction.SHED_LOAD, "load_4", DiagnosisLabel.UNCERTAIN_ESCALATE, 0.85
            )
            == RiskLevel.HIGH
        )
        assert (
            gate.classify_risk(CommandAction.SHED_LOAD, "load_4", DiagnosisLabel.OVERLOAD, 0.70)
            == RiskLevel.HIGH
        )
    finally:
        gate.shutdown()
        engine.dispose()


def test_evaluate_and_gate_policy_rejection_and_low_risk_auto_approve(tmp_path: Path) -> None:
    engine, pipeline, gate, _, _, stream_mgr = _setup_stack(tmp_path)
    q = stream_mgr.subscribe()
    try:
        telem = _make_telemetry(total_power_w=112.0)

        # Critical load_1 shed blocked by deterministic PolicyEngine
        blocked = gate.evaluate_and_gate(
            source="simulator",
            node="sim-01",
            action=CommandAction.SHED_LOAD,
            target_load_id="load_1",
            reason="Attempted critical shed",
            diagnosis=DiagnosisLabel.OVERLOAD,
            confidence=0.95,
            telemetry=telem,
        )
        assert blocked["allowed"] is False
        assert blocked["status"] == "rejected_policy"
        assert blocked["command_dispatched"] is False
        assert "CRITICAL_LOAD_PROTECTED" in blocked["violated_rules"]
        assert len(pipeline.published_commands) == 0

        # Low-risk shed on load_4 is auto-approved and dispatched immediately
        ok = gate.evaluate_and_gate(
            source="simulator",
            node="sim-01",
            action=CommandAction.SHED_LOAD,
            target_load_id="load_4",
            reason="Shed lowest priority lamp",
            diagnosis=DiagnosisLabel.OVERLOAD,
            confidence=0.91,
            telemetry=telem,
        )
        assert ok["allowed"] is True
        assert ok["status"] == "auto_approved"
        assert ok["risk_level"] == "low"
        assert ok["command_dispatched"] is True
        assert ok["cmd_id"] is not None
        assert len(pipeline.published_commands) == 1
        assert pipeline.published_commands[0][1].target_load_id == "load_4"

        events = []
        while not q.empty():
            events.append(q.get_nowait())
        assert any(e["type"] == "approval" and e["data"]["status"] == "auto_approved" for e in events)
        assert any(e["type"] == "audit" for e in events)
    finally:
        stream_mgr.unsubscribe(q)
        gate.shutdown()
        engine.dispose()


def test_approval_queue_approve_deny_conflicts_and_policy_error(tmp_path: Path) -> None:
    engine, pipeline, gate, _, _, _ = _setup_stack(tmp_path)
    try:
        telem_lower_off = _make_telemetry(
            total_power_w=60.0,
            load_states={"load_3": (0.0, False, "shed"), "load_4": (0.0, False, "shed")},
        )
        # Medium-risk shed on load_2 -> pending approval
        res = gate.evaluate_and_gate(
            source="simulator",
            node="sim-01",
            action=CommandAction.SHED_LOAD,
            target_load_id="load_2",
            reason="Shed motor on imbalance",
            diagnosis=DiagnosisLabel.ROTOR_IMBALANCE,
            confidence=0.88,
            telemetry=telem_lower_off,
        )
        assert res["status"] == "pending"
        approval_id = res["approval"]["id"]

        # Deduplicates identical pending request
        dup = gate.evaluate_and_gate(
            source="simulator",
            node="sim-01",
            action=CommandAction.SHED_LOAD,
            target_load_id="load_2",
            reason="Duplicate",
            diagnosis=DiagnosisLabel.ROTOR_IMBALANCE,
            confidence=0.88,
            telemetry=telem_lower_off,
        )
        assert dup["deduplicated"] is True
        assert dup["approval"]["id"] == approval_id

        # Approve executes command
        decision = gate.approve(approval_id, actor="alice", note="confirmed", telemetry=telem_lower_off)
        assert decision.command_dispatched is True
        assert decision.approval.status == "executed"
        assert decision.approval.decided_by == "alice"
        assert len(pipeline.published_commands) == 1

        # Re-approving or denying already-executed request raises 409 conflict
        with pytest.raises(ApprovalConflictError):
            gate.approve(approval_id)
        with pytest.raises(ApprovalConflictError):
            gate.deny(approval_id)

        # Missing ID raises 404
        with pytest.raises(ApprovalNotFoundError):
            gate.approve(99999)
        with pytest.raises(ApprovalNotFoundError):
            gate.deny(99999)

        # Deny flow
        res_deny = gate.evaluate_and_gate(
            source="simulator",
            node="sim-01",
            action=CommandAction.EMERGENCY_CUTOFF,
            target_load_id=None,
            reason="High risk cutoff",
            diagnosis=DiagnosisLabel.OVERHEATING,
            confidence=0.95,
            telemetry=telem_lower_off,
        )
        deny_id = res_deny["approval"]["id"]
        denied = gate.deny(deny_id, actor="bob", note="false positive")
        assert denied.command_dispatched is False
        assert denied.approval.status == "denied"

        # Policy block on approve (422): restore_load on load_2 queued when safe, then tripped at approve time
        safe_telem = _make_telemetry(
            total_power_w=20.0,
            tripped=False,
            load_states={
                "load_2": (0.0, False, "shed"),
                "load_3": (0.0, False, "shed"),
                "load_4": (0.0, False, "shed"),
            },
        )
        res_restore = gate.evaluate_and_gate(
            source="simulator",
            node="sim-01",
            action=CommandAction.RESTORE_LOAD,
            target_load_id="load_2",
            reason="Restore motor",
            diagnosis=DiagnosisLabel.NORMAL,
            confidence=0.95,
            telemetry=safe_telem,
        )
        restore_id = res_restore["approval"]["id"]
        tripped_telem = _make_telemetry(
            total_power_w=20.0,
            tripped=True,
            load_states={
                "load_2": (0.0, False, "shed"),
                "load_3": (0.0, False, "shed"),
                "load_4": (0.0, False, "shed"),
            },
        )
        with pytest.raises(ApprovalPolicyError):
            gate.approve(restore_id, actor="alice", telemetry=tripped_telem)
    finally:
        gate.shutdown()
        engine.dispose()


def test_approval_timeout_triggers_safe_default_shed_lowest_priority(tmp_path: Path) -> None:
    engine, pipeline, gate, _, _, _ = _setup_stack(tmp_path)
    try:
        telem = _make_telemetry(total_power_w=95.0)
        res = gate.evaluate_and_gate(
            source="simulator",
            node="sim-01",
            action=CommandAction.EMERGENCY_CUTOFF,
            target_load_id=None,
            reason="Ambiguous overheating/vibration",
            diagnosis=DiagnosisLabel.UNCERTAIN_ESCALATE,
            confidence=0.68,
            telemetry=telem,
        )
        assert res["status"] == "pending"
        assert res["risk_level"] == "high"
        expires_ms = res["approval"]["expires_at_epoch_ms"]

        expired = gate.check_expired_approvals(now_epoch_ms=expires_ms + 100, telemetry=telem)
        assert len(expired) == 1
        assert expired[0]["status"] == "expired"
        assert expired[0]["safe_default_action"] == "shed_lowest_priority"
        assert expired[0]["target_load_id"] == "load_4"
        assert expired[0]["command_dispatched"] is True
        assert len(pipeline.published_commands) == 1
        assert pipeline.published_commands[0][1].action == CommandAction.SHED_LOAD
        assert pipeline.published_commands[0][1].target_load_id == "load_4"

        with Session(engine) as session:
            audit_rows = query_audit_events(session, event_type="approval_timeout_safe_default")
            assert len(audit_rows) == 1
    finally:
        gate.shutdown()
        engine.dispose()


def test_command_dispatcher_ack_latency_retries_and_timeouts(tmp_path: Path) -> None:
    engine, pipeline, gate, dispatcher, _, stream_mgr = _setup_stack(
        tmp_path, ack_timeout_s=1.0, max_retries=2
    )
    q = stream_mgr.subscribe()
    try:
        # 1. Ack & latency calculation
        cmd1 = dispatcher.dispatch(
            node="sim-01",
            source="simulator",
            action=CommandAction.PING,
            reason="heartbeat",
        )
        ack1 = AckPayload(
            cmd_id=cmd1.cmd_id,
            node="sim-01",
            ts=utc_now_iso(),
            epoch_ms=cmd1.sent_epoch_ms + 42,
            status=AckStatus.OK,
            relay_states={"load_1": True},
            detail="pong",
        )
        ack_res = dispatcher.handle_ack(ack1)
        assert ack_res is not None
        assert ack_res["latency_ms"] == pytest.approx(42.0)
        assert ack_res["delivery_status"] == "acked"

        metrics = dispatcher.get_latency_metrics(source="simulator")
        assert metrics.sample_count == 1
        assert metrics.latest_ms == pytest.approx(42.0)
        assert metrics.avg_ms == pytest.approx(42.0)
        assert metrics.p95_ms == pytest.approx(42.0)

        # 2. Retry then timeout
        cmd2 = dispatcher.dispatch(
            node="sim-01",
            source="simulator",
            action=CommandAction.SHED_LOAD,
            target_load_id="load_4",
            reason="retry test",
        )
        base_ms = cmd2.sent_epoch_ms

        ev1 = dispatcher.check_retries_and_timeouts(now_epoch_ms=base_ms + 1100)
        assert len(ev1) == 1
        assert ev1[0]["status"] == "retried"
        assert ev1[0]["retry_count"] == 1

        ev2 = dispatcher.check_retries_and_timeouts(now_epoch_ms=base_ms + 2200)
        assert len(ev2) == 1
        assert ev2[0]["status"] == "retried"
        assert ev2[0]["retry_count"] == 2

        ev3 = dispatcher.check_retries_and_timeouts(now_epoch_ms=base_ms + 3300)
        assert len(ev3) == 1
        assert ev3[0]["status"] == "timeout"

        with Session(engine) as session:
            row2 = session.exec(select(CommandLog).where(CommandLog.cmd_id == cmd2.cmd_id)).first()
            assert row2 is not None
            assert row2.delivery_status == "timeout"
            assert row2.ack_status == "timeout"
            assert row2.verified is False
            retries = query_audit_events(session, event_type="command_retried")
            timeouts = query_audit_events(session, event_type="command_timeout")
            assert len(retries) == 2
            assert len(timeouts) == 1

        events = []
        while not q.empty():
            events.append(q.get_nowait())
        assert any(e["type"] == "latency" for e in events)
    finally:
        stream_mgr.unsubscribe(q)
        gate.shutdown()
        engine.dispose()


def test_deny_expired_approval_raises_conflict_and_preserves_safe_default(tmp_path: Path) -> None:
    engine, pipeline, gate, _, _, _ = _setup_stack(tmp_path)
    try:
        telem = _make_telemetry(total_power_w=95.0)
        res = gate.evaluate_and_gate(
            source="simulator",
            node="sim-01",
            action=CommandAction.EMERGENCY_CUTOFF,
            target_load_id=None,
            reason="Expire then deny test",
            diagnosis=DiagnosisLabel.UNCERTAIN_ESCALATE,
            confidence=0.65,
            telemetry=telem,
        )
        approval_id = res["approval"]["id"]

        with Session(engine) as session:
            req = session.get(ApprovalRequest, approval_id)
            assert req is not None
            req.expires_at_epoch_ms = utc_now_epoch_ms() - 5000
            session.add(req)
            session.commit()

        with pytest.raises(ApprovalConflictError):
            gate.deny(approval_id, actor="operator", note="too late")

        with Session(engine) as session:
            req = session.get(ApprovalRequest, approval_id)
            assert req is not None
            assert req.status == "pending"

        expired = gate.check_expired_approvals(telemetry=telem)
        assert len(expired) == 1
        assert expired[0]["approval_id"] == approval_id
        assert expired[0]["command_dispatched"] is True
        assert len(pipeline.published_commands) == 1
    finally:
        gate.shutdown()
        engine.dispose()


def test_low_risk_in_flight_deduplication_prevents_duplicate_dispatch(tmp_path: Path) -> None:
    engine, pipeline, gate, dispatcher, _, _ = _setup_stack(tmp_path)
    try:
        telem = _make_telemetry(total_power_w=112.0)
        first = gate.evaluate_and_gate(
            source="simulator",
            node="sim-01",
            action=CommandAction.SHED_LOAD,
            target_load_id="load_4",
            reason="Overload tick 1",
            diagnosis=DiagnosisLabel.OVERLOAD,
            confidence=0.92,
            telemetry=telem,
        )
        assert first["status"] == "auto_approved"
        assert first["command_dispatched"] is True
        assert first["cmd_id"] is not None

        # Second call before ack is deduplicated in-flight
        second = gate.evaluate_and_gate(
            source="simulator",
            node="sim-01",
            action=CommandAction.SHED_LOAD,
            target_load_id="load_4",
            reason="Overload tick 2",
            diagnosis=DiagnosisLabel.OVERLOAD,
            confidence=0.93,
            telemetry=telem,
        )
        assert second["allowed"] is True
        assert second["status"] == "deduplicated_in_flight"
        assert second["deduplicated"] is True
        assert second["command_dispatched"] is False
        assert second["cmd_id"] == first["cmd_id"]
        assert len(pipeline.published_commands) == 1

        # Once acked, a subsequent evaluate_and_gate is no longer blocked as in-flight
        dispatcher.handle_ack(
            AckPayload(
                cmd_id=first["cmd_id"],
                node="sim-01",
                ts=utc_now_iso(),
                epoch_ms=utc_now_epoch_ms() + 10,
                status=AckStatus.OK,
                relay_states={"load_4": False},
                detail="shed",
            )
        )
        third = gate.evaluate_and_gate(
            source="simulator",
            node="sim-01",
            action=CommandAction.SHED_LOAD,
            target_load_id="load_4",
            reason="Overload tick 3",
            diagnosis=DiagnosisLabel.OVERLOAD,
            confidence=0.94,
            telemetry=telem,
        )
        assert third["status"] == "auto_approved"
        assert third["command_dispatched"] is True
        assert third["cmd_id"] != first["cmd_id"]
        assert len(pipeline.published_commands) == 2
    finally:
        gate.shutdown()
        engine.dispose()


def test_command_dispatcher_ignores_late_ack_after_timeout(tmp_path: Path) -> None:
    engine, pipeline, gate, dispatcher, verifier, _ = _setup_stack(
        tmp_path, ack_timeout_s=0.5, max_retries=1
    )
    try:
        cmd = dispatcher.dispatch(
            node="sim-01",
            source="simulator",
            action=CommandAction.SHED_LOAD,
            target_load_id="load_4",
            reason="timeout then late ack",
        )
        base_ms = cmd.sent_epoch_ms

        ev1 = dispatcher.check_retries_and_timeouts(now_epoch_ms=base_ms + 600)
        assert ev1[0]["status"] == "retried"
        ev2 = dispatcher.check_retries_and_timeouts(now_epoch_ms=base_ms + 1300)
        assert ev2[0]["status"] == "timeout"

        # Late ack arrives after timeout
        late_res = dispatcher.handle_ack(
            AckPayload(
                cmd_id=cmd.cmd_id,
                node="sim-01",
                ts=utc_now_iso(),
                epoch_ms=base_ms + 4000,
                status=AckStatus.OK,
                relay_states={"load_4": False},
                detail="very late ack",
            )
        )
        assert late_res is None

        # Duplicate ack on an already-acked command is also ignored
        cmd_ok = dispatcher.dispatch(
            node="sim-01",
            source="simulator",
            action=CommandAction.PING,
            reason="ping",
        )
        first_ack = dispatcher.handle_ack(
            AckPayload(
                cmd_id=cmd_ok.cmd_id,
                node="sim-01",
                ts=utc_now_iso(),
                epoch_ms=cmd_ok.sent_epoch_ms + 15,
                status=AckStatus.OK,
                relay_states={},
                detail="ok",
            )
        )
        assert first_ack is not None
        dup_ack = dispatcher.handle_ack(
            AckPayload(
                cmd_id=cmd_ok.cmd_id,
                node="sim-01",
                ts=utc_now_iso(),
                epoch_ms=cmd_ok.sent_epoch_ms + 500,
                status=AckStatus.OK,
                relay_states={},
                detail="duplicate",
            )
        )
        assert dup_ack is None

        with Session(engine) as session:
            row = session.exec(select(CommandLog).where(CommandLog.cmd_id == cmd.cmd_id)).first()
            assert row is not None
            assert row.delivery_status == "timeout"
            assert row.ack_status == "timeout"
            assert row.latency_ms is None
            assert row.verified is False

            row_ok = session.exec(
                select(CommandLog).where(CommandLog.cmd_id == cmd_ok.cmd_id)
            ).first()
            assert row_ok is not None
            assert row_ok.latency_ms == pytest.approx(15.0)

        assert cmd.cmd_id not in verifier._pending
        assert len(pipeline.published_commands) == 3
    finally:
        gate.shutdown()
        engine.dispose()
