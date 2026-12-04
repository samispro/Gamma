from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from app.audit import query_audit_events
from app.command_dispatcher import CommandDispatcher
from app.config import Settings
from app.database import configure_database, init_db
from app.incident_reporter import IncidentReporter
from app.models import CommandLog, Incident
from app.mqtt_client import GridGuardMQTTPipeline, SourceManager
from app.policy_engine import PolicyEngine
from app.recovery_verifier import RecoveryVerifier
from app.schemas import (
    AckPayload,
    AckStatus,
    AgentDiagnosisOutput,
    AnomalyResult,
    CommandAction,
    CommandPayload,
    DiagnosisLabel,
    LoadTelemetryPayload,
    LocalSafetyPayload,
    Severity,
    TelemetryPayload,
    VibrationPayload,
)
from app.stream import StreamManager, utc_now_epoch_ms, utc_now_iso
from app.anomaly_detector import RollingBaselineAnomalyDetector

POLICY_PATH = Path(__file__).resolve().parents[1] / "config" / "policy.yaml"


class _DummyPipeline(GridGuardMQTTPipeline):
    def publish_command(self, node: str, cmd_payload: dict[str, Any] | CommandPayload) -> bool:
        return True


def _make_telemetry(
    *,
    epoch_ms: int,
    total_power_w: float = 112.0,
    temperature_c: float | None = 31.0,
    rms_g: float = 0.055,
    load_4_on: bool = True,
    tripped: bool = False,
) -> TelemetryPayload:
    loads = [
        LoadTelemetryPayload(
            id="load_1", name="Cooling Fan", priority=1, voltage_v=12.0, current_a=1.0, power_w=12.0, relay_on=True, status="on"
        ),
        LoadTelemetryPayload(
            id="load_2", name="Primary Motor", priority=2, voltage_v=12.0, current_a=3.0, power_w=36.0, relay_on=True, status="on"
        ),
        LoadTelemetryPayload(
            id="load_3", name="Aux Heater", priority=3, voltage_v=12.0, current_a=3.0, power_w=36.0, relay_on=True, status="on"
        ),
        LoadTelemetryPayload(
            id="load_4",
            name="Workshop Lamp",
            priority=4,
            voltage_v=12.0 if load_4_on else 0.0,
            current_a=2.33 if load_4_on else 0.0,
            power_w=28.0 if load_4_on else 0.0,
            relay_on=load_4_on,
            status="on" if load_4_on else "shed",
        ),
    ]
    return TelemetryPayload(
        site="lab1",
        node="sim-01",
        source="simulator",
        ts=utc_now_iso(),
        epoch_ms=epoch_ms,
        seq=20,
        total_power_w=total_power_w,
        bus_voltage_v=12.0,
        temperature_c=temperature_c,
        vibration=VibrationPayload(
            rms_g=rms_g,
            peak_g=round(rms_g * 2.0, 4),
            dominant_freq_hz=50.0,
            sample_rate_hz=800.0,
            valid=True,
        ),
        loads=loads,
        local_safety=LocalSafetyPayload(tripped=tripped, reason="over_current" if tripped else ""),
    )


def _setup(tmp_path: Path):
    db_file = tmp_path / "rec_inc.db"
    engine = configure_database(f"sqlite:///{db_file}")
    init_db(engine)
    settings = Settings(
        database_url=f"sqlite:///{db_file}",
        mqtt_enabled=False,
        policy_path=str(POLICY_PATH),
    )
    policy_engine = PolicyEngine(POLICY_PATH)
    stream_manager = StreamManager()
    pipeline = _DummyPipeline(
        settings=settings,
        policy_engine=policy_engine,
        anomaly_detector=RollingBaselineAnomalyDetector(),
        source_manager=SourceManager(engine=engine),
        stream_manager=stream_manager,
        engine=engine,
    )
    reporter = IncidentReporter(stream_manager=stream_manager, engine=engine, dedup_window_s=30.0)
    verifier = RecoveryVerifier(
        policy_engine=policy_engine,
        stream_manager=stream_manager,
        engine=engine,
        incident_reporter=reporter,
        verification_window_s=5.0,
    )
    dispatcher = CommandDispatcher(
        pipeline=pipeline,
        policy_engine=policy_engine,
        stream_manager=stream_manager,
        engine=engine,
        recovery_verifier=verifier,
    )
    return engine, reporter, verifier, dispatcher, stream_mgr if False else stream_manager


def test_incident_deduplication_and_markdown_report(tmp_path: Path) -> None:
    engine, reporter, _, _, stream_mgr = _setup(tmp_path)
    try:
        t0 = utc_now_epoch_ms()
        telem = _make_telemetry(epoch_ms=t0, total_power_w=114.0)
        anom = AnomalyResult(
            detected=True,
            diagnosis=DiagnosisLabel.OVERLOAD,
            confidence=0.92,
            severity=Severity.WARNING,
            summary="Power 114W > 100W",
            evidence_timestamps=["2026-12-03T12:00:00Z"],
            z_scores={"total_power_w": 5.1},
            baseline_stats={"total_power_w": {"mean": 64.8, "std": 1.5, "count": 12.0}},
            rate_of_change={"total_power_w_per_s": 14.0},
            findings=[{"diagnosis": "overload", "severity": "warning", "confidence": 0.92, "reason": "Power > cap"}],
        )
        diag = AgentDiagnosisOutput(
            diagnosis=DiagnosisLabel.OVERLOAD,
            confidence=0.92,
            evidence_timestamps=["2026-12-03T12:00:00Z"],
            recommended_action="shed_load",
            target_load_id="load_4",
            reasoning="Shed workshop lamp to restore power below 100W cap.",
            mode="offline_fallback",
        )

        inc1, created1 = reporter.create_or_update_incident(
            source="simulator", node="sim-01", site="lab1", anomaly=anom, diagnosis_output=diag, telemetry=telem
        )
        assert created1 is True
        assert inc1.id is not None
        assert "# Incident #" in inc1.report_markdown
        assert "Rolling Z-Scores" in inc1.report_markdown
        assert "shed_load" in inc1.report_markdown

        # Second overload within dedup window updates existing incident instead of creating duplicate
        anom2 = anom.model_copy(
            update={
                "severity": Severity.CRITICAL,
                "evidence_timestamps": ["2026-12-03T12:00:01Z"],
            }
        )
        inc2, created2 = reporter.create_or_update_incident(
            source="simulator", node="sim-01", site="lab1", anomaly=anom2, diagnosis_output=diag, telemetry=telem
        )
        assert created2 is False
        assert inc2.id == inc1.id
        assert inc2.severity == "critical"

        fetched = reporter.get_incident(inc1.id)
        assert fetched is not None
        assert len(fetched.evidence_timestamps) == 2
        assert len(reporter.list_incidents()) == 1
    finally:
        engine.dispose()


def test_recovery_verifier_pass_fail_timeout_and_local_safety_override(tmp_path: Path) -> None:
    engine, reporter, verifier, dispatcher, _ = _setup(tmp_path)
    try:
        t0 = utc_now_epoch_ms()
        anom = AnomalyResult(
            detected=True,
            diagnosis=DiagnosisLabel.OVERLOAD,
            confidence=0.92,
            severity=Severity.WARNING,
            summary="Power 112W > 100W",
            evidence_timestamps=["2026-12-03T12:00:00Z"],
        )
        diag = AgentDiagnosisOutput(
            diagnosis=DiagnosisLabel.OVERLOAD,
            confidence=0.92,
            evidence_timestamps=["2026-12-03T12:00:00Z"],
            recommended_action="shed_load",
            target_load_id="load_4",
            reasoning="Shed load_4",
            mode="offline_fallback",
        )

        # 1. Recovery PASS
        inc_pass, _ = reporter.create_or_update_incident(
            source="simulator", node="sim-01", site="lab1", anomaly=anom, diagnosis_output=diag
        )
        telem_before = _make_telemetry(epoch_ms=t0, total_power_w=112.0, load_4_on=True)
        cmd_pass = dispatcher.dispatch(
            node="sim-01",
            source="simulator",
            action=CommandAction.SHED_LOAD,
            target_load_id="load_4",
            reason="shed",
            incident_id=inc_pass.id,
            telemetry=telem_before,
        )
        dispatcher.handle_ack(
            AckPayload(
                cmd_id=cmd_pass.cmd_id,
                node="sim-01",
                ts=utc_now_iso(),
                epoch_ms=cmd_pass.sent_epoch_ms + 20,
                status=AckStatus.OK,
                relay_states={"load_4": False},
                detail="shed complete",
            )
        )
        telem_recovered = _make_telemetry(epoch_ms=cmd_pass.sent_epoch_ms + 1000, total_power_w=64.0, load_4_on=False)
        res_pass = verifier.evaluate_telemetry(
            telem_recovered,
            AnomalyResult(detected=False, diagnosis=DiagnosisLabel.NORMAL, confidence=0.95, severity=Severity.INFO, summary="ok"),
        )
        assert len(res_pass) == 1
        assert res_pass[0]["verified"] is True
        inc_pass_out = reporter.get_incident(inc_pass.id)
        assert inc_pass_out is not None
        assert inc_pass_out.recovery_status == "verified"
        assert inc_pass_out.status == "resolved"

        # 2. Recovery FAIL via LOCAL_SAFETY_OVERRIDE ack
        inc_lso, _ = reporter.create_or_update_incident(
            source="simulator",
            node="sim-01",
            site="lab1",
            anomaly=anom.model_copy(update={"diagnosis": DiagnosisLabel.ROTOR_IMBALANCE}),
            diagnosis_output=diag.model_copy(update={"diagnosis": DiagnosisLabel.ROTOR_IMBALANCE}),
        )
        cmd_lso = dispatcher.dispatch(
            node="sim-01",
            source="simulator",
            action=CommandAction.SHED_LOAD,
            target_load_id="load_4",
            reason="lso test",
            incident_id=inc_lso.id,
        )
        dispatcher.handle_ack(
            AckPayload(
                cmd_id=cmd_lso.cmd_id,
                node="sim-01",
                ts=utc_now_iso(),
                epoch_ms=cmd_lso.sent_epoch_ms + 10,
                status=AckStatus.LOCAL_SAFETY_OVERRIDE,
                relay_states={"load_1": True},
                detail="local safety active",
            )
        )
        inc_lso_out = reporter.get_incident(inc_lso.id)
        assert inc_lso_out is not None
        assert inc_lso_out.recovery_status == "failed"
        assert inc_lso_out.status == "escalated"

        # 3. Recovery FAIL via expired verification window
        inc_exp, _ = reporter.create_or_update_incident(
            source="simulator",
            node="sim-01",
            site="lab1",
            anomaly=anom.model_copy(update={"diagnosis": DiagnosisLabel.OVERHEATING}),
            diagnosis_output=diag.model_copy(update={"diagnosis": DiagnosisLabel.OVERHEATING}),
        )
        cmd_exp = dispatcher.dispatch(
            node="sim-01",
            source="simulator",
            action=CommandAction.SHED_LOAD,
            target_load_id="load_4",
            reason="timeout test",
            incident_id=inc_exp.id,
        )
        expired = verifier.check_expired_verifications(now_epoch_ms=cmd_exp.sent_epoch_ms + 6000)
        assert len(expired) == 1
        assert expired[0]["verified"] is False
        inc_exp_out = reporter.get_incident(inc_exp.id)
        assert inc_exp_out is not None
        assert inc_exp_out.recovery_status == "failed"
        assert inc_exp_out.status == "escalated"

        with Session(engine) as session:
            assert len(query_audit_events(session, event_type="recovery_verified")) == 1
            assert len(query_audit_events(session, event_type="recovery_failed")) == 2
            cmd_row = session.exec(select(CommandLog).where(CommandLog.cmd_id == cmd_pass.cmd_id)).first()
            assert cmd_row is not None
            assert cmd_row.verified is True
            assert session.get(Incident, inc_pass.id) is not None
    finally:
        engine.dispose()
