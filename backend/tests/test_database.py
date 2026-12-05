from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.audit import log_audit_event, query_audit_events
from app.database import (
    configure_database,
    create_db_engine,
    get_session,
    init_db,
    session_scope,
)
from app.models import (
    ApprovalRequest,
    AuditLog,
    CommandLog,
    Incident,
    LoadState,
    NodeStatus,
    SystemState,
    TelemetryRecord,
)
from app.schemas import NodeStatusPayload, TelemetryPayload


def test_init_db_creates_all_eight_tables_sqlite_memory() -> None:
    engine = create_db_engine("sqlite:///:memory:")
    init_db(engine)

    table_names = set(inspect(engine).get_table_names())
    expected = {
        "telemetry_records",
        "load_states",
        "node_statuses",
        "incidents",
        "approval_requests",
        "command_logs",
        "audit_logs",
        "system_state",
    }
    assert expected.issubset(table_names)
    engine.dispose()


def test_file_sqlite_enables_wal_and_foreign_keys(tmp_path: Path) -> None:
    db_file = tmp_path / "wal_check.db"
    engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    init_db(engine)

    with engine.connect() as conn:
        journal_mode = conn.execute(text("PRAGMA journal_mode")).scalar_one()
        foreign_keys = conn.execute(text("PRAGMA foreign_keys")).scalar_one()

    assert str(journal_mode).lower() == "wal"
    assert foreign_keys == 1
    engine.dispose()


def test_epoch_ms_supports_64_bit_integers() -> None:
    engine = create_db_engine("sqlite:///:memory:")
    init_db(engine)

    epoch_ms_64 = 1_796_283_534_987  # > 2**31 - 1

    with session_scope(engine) as session:
        telem = TelemetryRecord(
            site="lab1",
            node="sim-01",
            source="simulator",
            ts="2026-12-03T07:38:54Z",
            epoch_ms=epoch_ms_64,
            seq=1,
            total_power_w=54.2,
            bus_voltage_v=12.05,
            temperature_c=31.4,
            vib_rms_g=0.08,
            vib_peak_g=0.19,
            vib_dominant_freq_hz=50.0,
        )
        node = NodeStatus(
            node="esp32-01",
            source="esp32",
            status="online",
            firmware_version="1.0.0",
            last_seen_epoch_ms=epoch_ms_64,
        )
        inc = Incident(
            source="simulator",
            site="lab1",
            node="sim-01",
            diagnosis="overload",
            severity="warning",
            confidence=0.92,
        )
        session.add(telem)
        session.add(node)
        session.add(inc)
        session.flush()

        req = ApprovalRequest(
            incident_id=inc.id,
            source="simulator",
            node="sim-01",
            action="shed_load",
            target_load_id="load_2",
            risk_level="medium",
            expires_at_epoch_ms=epoch_ms_64 + 15_000,
        )
        cmd = CommandLog(
            cmd_id="cmd-64bit-1",
            incident_id=inc.id,
            source="simulator",
            node="sim-01",
            action="shed_load",
            target_load_id="load_2",
            sent_epoch_ms=epoch_ms_64,
            expires_at_ms=epoch_ms_64 + 10_000,
            ack_epoch_ms=epoch_ms_64 + 42,
            latency_ms=42.0,
        )
        audit = AuditLog(
            ts="2026-12-03T07:38:54Z",
            epoch_ms=epoch_ms_64,
            event_type="command_dispatched",
            severity="info",
            source="simulator",
            node="sim-01",
            summary="Dispatched shed_load",
        )
        state = SystemState(key="active_source", value="simulator")
        session.add_all([req, cmd, audit, state])

    with session_scope(engine) as session:
        saved_telem = session.get(TelemetryRecord, 1)
        saved_node = session.get(NodeStatus, "esp32-01")
        saved_cmd = session.get(CommandLog, 1)
        saved_audit = session.get(AuditLog, 1)
        assert saved_telem is not None and saved_telem.epoch_ms == epoch_ms_64
        assert saved_node is not None and saved_node.last_seen_epoch_ms == epoch_ms_64
        assert saved_cmd is not None and saved_cmd.sent_epoch_ms == epoch_ms_64
        assert saved_audit is not None and saved_audit.epoch_ms == epoch_ms_64

    engine.dispose()


def test_load_state_unique_source_and_load_id() -> None:
    engine = create_db_engine("sqlite:///:memory:")
    init_db(engine)

    with session_scope(engine) as session:
        session.add(
            LoadState(
                source="simulator",
                node="sim-01",
                load_id="load_1",
                name="Cooling Fan",
                priority=1,
                critical=True,
                sheddable=False,
                max_current_a=2.5,
            )
        )
        session.add(
            LoadState(
                source="esp32",
                node="esp32-01",
                load_id="load_1",
                name="Cooling Fan",
                priority=1,
                critical=True,
                sheddable=False,
                max_current_a=2.5,
            )
        )

    with pytest.raises(IntegrityError):
        with session_scope(engine) as session:
            session.add(
                LoadState(
                    source="simulator",
                    node="sim-01",
                    load_id="load_1",
                    name="Cooling Fan Duplicate",
                    priority=1,
                )
            )

    engine.dispose()


def test_session_scope_rolls_back_on_exception() -> None:
    engine = create_db_engine("sqlite:///:memory:")
    init_db(engine)

    with pytest.raises(RuntimeError):
        with session_scope(engine) as session:
            session.add(SystemState(key="rollback_key", value="temp"))
            raise RuntimeError("boom")

    with session_scope(engine) as session:
        assert session.get(SystemState, "rollback_key") is None

    engine.dispose()


def test_configure_database_and_get_session_generator(tmp_path: Path) -> None:
    db_path = tmp_path / "configured.db"
    engine = configure_database(f"sqlite:///{db_path.as_posix()}")
    init_db(engine)

    gen = get_session()
    session = next(gen)
    try:
        session.add(SystemState(key="active_source", value="esp32"))
        session.commit()
    finally:
        gen.close()

    with session_scope() as verify_session:
        row = verify_session.get(SystemState, "active_source")
        assert row is not None
        assert row.value == "esp32"


def test_schemas_reject_non_finite_floats_and_accept_esp32_payloads() -> None:
    base_payload = {
        "schema_version": "1.0",
        "site": "lab1",
        "node": "esp32-01",
        "source": "esp32",
        "ts": "2026-12-03T07:40:00Z",
        "epoch_ms": 1796283600000,
        "seq": 7,
        "buffered": True,
        "total_power_w": 24.0,
        "bus_voltage_v": 12.0,
        "temperature_c": None,
        "vibration": {
            "rms_g": 0.0,
            "peak_g": 0.0,
            "dominant_freq_hz": 0.0,
            "sample_rate_hz": 800.0,
            "valid": False,
        },
        "loads": [
            {
                "id": "load_1",
                "name": "Cooling Fan",
                "priority": 1,
                "voltage_v": 12.0,
                "current_a": 2.0,
                "power_w": 24.0,
                "relay_on": True,
                "status": "ok",
            }
        ],
        "local_safety": {"tripped": False, "reason": ""},
    }

    parsed = TelemetryPayload.model_validate(base_payload)
    assert parsed.temperature_c is None
    assert parsed.vibration.valid is False

    lwt_offline = NodeStatusPayload.model_validate(
        {"node": "esp32-01", "status": "offline", "ts": 0}
    )
    assert lwt_offline.ts == 0
    assert lwt_offline.firmware_version is None

    online = NodeStatusPayload.model_validate(
        {"node": "esp32-01", "status": "online", "firmware_version": "1.0.0"}
    )
    assert online.firmware_version == "1.0.0"

    bad_nan = dict(base_payload, total_power_w=float("nan"))
    with pytest.raises(ValidationError):
        TelemetryPayload.model_validate(bad_nan)

    bad_inf = dict(base_payload, bus_voltage_v=float("inf"))
    with pytest.raises(ValidationError):
        TelemetryPayload.model_validate(bad_inf)


def test_audit_truncates_fields_and_skips_broadcast_when_uncommitted() -> None:
    import asyncio
    from app.stream import StreamManager

    engine = create_db_engine("sqlite:///:memory:")
    init_db(engine)

    stream_mgr = StreamManager()
    loop = asyncio.new_event_loop()
    stream_mgr.set_loop(loop)
    q = stream_mgr.subscribe()
    try:
        long_source = "s" * 100
        long_node = "n" * 150
        long_summary = "x" * 700

        with session_scope(engine) as session:
            uncommitted = log_audit_event(
                session,
                event_type="mqtt_schema_error",
                severity="warning",
                source=long_source,
                node=long_node,
                summary=long_summary,
                commit=False,
                stream_manager=stream_mgr,
            )
            assert len(uncommitted.source or "") == 32
            assert len(uncommitted.node or "") == 64
            assert len(uncommitted.summary) == 512
            # Give loop a chance to process any scheduled publish (there should be none)
            loop.run_until_complete(asyncio.sleep(0))
            assert q.empty() is True

            committed = log_audit_event(
                session,
                event_type="mqtt_schema_error",
                severity="warning",
                source="simulator",
                node="sim-01",
                summary="committed event",
                commit=True,
                stream_manager=stream_mgr,
            )
            assert committed.id is not None
            loop.run_until_complete(asyncio.sleep(0))
            assert q.qsize() == 1

        with session_scope(engine) as session:
            rows = query_audit_events(session, event_type="mqtt_schema_error")
            assert len(rows) == 2
    finally:
        stream_mgr.unsubscribe(q)
        stream_mgr.set_loop(None)
        loop.close()
        engine.dispose()
