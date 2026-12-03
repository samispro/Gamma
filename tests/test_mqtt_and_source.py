from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlmodel import Session, select

from app.anomaly_detector import RollingBaselineAnomalyDetector
from app.audit import query_audit_events
from app.config import Settings
from app.database import configure_database, init_db
from app.models import AuditLog, TelemetryRecord
from app.mqtt_client import GridGuardMQTTPipeline, SourceManager
from app.policy_engine import PolicyEngine
from app.stream import StreamManager

POLICY_PATH = Path(__file__).resolve().parents[1] / "config" / "policy.yaml"


def _build_pipeline(tmp_path: Path):
    db_path = tmp_path / "mqtt_test.db"
    engine = configure_database(f"sqlite:///{db_path}")
    init_db(engine)
    settings = Settings(
        database_url=f"sqlite:///{db_path}",
        mqtt_enabled=False,
        policy_path=str(POLICY_PATH),
    )
    policy_engine = PolicyEngine(settings.policy_path)
    detector = RollingBaselineAnomalyDetector()
    source_mgr = SourceManager(
        default_source="simulator",
        sim_node="sim-01",
        esp32_node="esp32-01",
        mqtt_site="lab1",
        engine=engine,
    )
    stream_mgr = StreamManager()
    pipeline = GridGuardMQTTPipeline(
        settings=settings,
        policy_engine=policy_engine,
        anomaly_detector=detector,
        source_manager=source_mgr,
        stream_manager=stream_mgr,
        engine=engine,
    )
    return pipeline, source_mgr, engine


def _telemetry_dict(
    *,
    source: str = "simulator",
    node: str = "sim-01",
    seq: int = 1,
    epoch_ms: int = 1_700_000_000_000,
    buffered: bool = False,
    temperature_c: float | None = 28.5,
    vib_valid: bool = True,
    total_power_w: float = 48.0,
) -> dict:
    return {
        "schema_version": "1.0",
        "site": "lab1",
        "node": node,
        "source": source,
        "ts": "2026-12-03T08:00:00Z",
        "epoch_ms": epoch_ms,
        "seq": seq,
        "buffered": buffered,
        "total_power_w": total_power_w,
        "bus_voltage_v": 12.0,
        "temperature_c": temperature_c,
        "vibration": {
            "rms_g": 0.05 if vib_valid else 0.0,
            "peak_g": 0.11 if vib_valid else 0.0,
            "dominant_freq_hz": 50.0 if vib_valid else 0.0,
            "sample_rate_hz": 800.0,
            "valid": vib_valid,
        },
        "loads": [
            {
                "id": "load_1",
                "name": "Cooling Fan",
                "priority": 1,
                "voltage_v": 12.0,
                "current_a": 1.0,
                "power_w": 12.0,
                "relay_on": True,
                "status": "on",
            },
            {
                "id": "load_2",
                "name": "Primary Motor",
                "priority": 2,
                "voltage_v": 12.0,
                "current_a": 2.0,
                "power_w": 24.0,
                "relay_on": True,
                "status": "on",
            },
            {
                "id": "load_3",
                "name": "Aux Heater",
                "priority": 3,
                "voltage_v": 12.0,
                "current_a": 0.5,
                "power_w": 6.0,
                "relay_on": True,
                "status": "on",
            },
            {
                "id": "load_4",
                "name": "Workshop Lamp",
                "priority": 4,
                "voltage_v": 12.0,
                "current_a": 0.5,
                "power_w": 6.0,
                "relay_on": True,
                "status": "on",
            },
        ],
        "local_safety": {"tripped": False, "reason": ""},
    }


def test_valid_telemetry_ack_and_status_ingestion(tmp_path: Path) -> None:
    pipeline, _, _ = _build_pipeline(tmp_path)

    res = pipeline.handle_message(
        "gridguard/lab1/sim-01/telemetry",
        json.dumps(_telemetry_dict(seq=1)),
    )
    assert res["accepted"] is True
    assert res["active"] is True
    assert res["anomaly"] == "normal"

    ack_res = pipeline.handle_message(
        "gridguard/lab1/sim-01/ack",
        json.dumps(
            {
                "cmd_id": "cmd-123",
                "node": "sim-01",
                "ts": "2026-12-03T08:00:01Z",
                "epoch_ms": 1_700_000_001_000,
                "status": "ok",
                "relay_states": {"load_1": True, "load_4": False},
                "detail": "shed complete",
            }
        ),
    )
    assert ack_res["accepted"] is True
    assert ack_res["status"] == "ok"

    online_res = pipeline.handle_message(
        "gridguard/lab1/esp32-01/status",
        json.dumps({"node": "esp32-01", "status": "online", "firmware_version": "1.0.0"}),
    )
    assert online_res["accepted"] is True
    assert online_res["status"] == "online"

    lwt_res = pipeline.handle_message(
        "gridguard/lab1/esp32-01/status",
        json.dumps({"node": "esp32-01", "status": "offline", "ts": 0}),
    )
    assert lwt_res["accepted"] is True
    assert lwt_res["status"] == "offline"


def test_malformed_json_nan_and_schema_error_logged_to_audit(tmp_path: Path) -> None:
    pipeline, _, engine = _build_pipeline(tmp_path)

    bad_json = pipeline.handle_message("gridguard/lab1/sim-01/telemetry", "{not-valid-json")
    assert bad_json["accepted"] is False
    assert bad_json["reason"] == "malformed_json"

    nan_payload = json.dumps(_telemetry_dict()).replace("48.0", "NaN")
    nan_res = pipeline.handle_message("gridguard/lab1/sim-01/telemetry", nan_payload)
    assert nan_res["accepted"] is False
    assert nan_res["reason"] == "malformed_json"

    inf_payload = json.dumps(_telemetry_dict()).replace("48.0", "Infinity")
    inf_res = pipeline.handle_message("gridguard/lab1/sim-01/telemetry", inf_payload)
    assert inf_res["accepted"] is False
    assert inf_res["reason"] == "malformed_json"

    wrong_schema = _telemetry_dict()
    wrong_schema["schema_version"] = "9.9"
    schema_res = pipeline.handle_message(
        "gridguard/lab1/sim-01/telemetry", json.dumps(wrong_schema)
    )
    assert schema_res["accepted"] is False
    assert schema_res["reason"] == "schema_error"

    missing_loads = _telemetry_dict()
    del missing_loads["loads"]
    missing_res = pipeline.handle_message(
        "gridguard/lab1/sim-01/telemetry", json.dumps(missing_loads)
    )
    assert missing_res["accepted"] is False
    assert missing_res["reason"] == "schema_error"

    with Session(engine) as session:
        malformed_rows = query_audit_events(session, event_type="mqtt_malformed")
        schema_rows = query_audit_events(session, event_type="mqtt_schema_error")
        assert len(malformed_rows) == 3
        assert len(schema_rows) == 2


def test_null_temp_and_invalid_vib_accepted_as_sensor_dropout(tmp_path: Path) -> None:
    pipeline, _, engine = _build_pipeline(tmp_path)

    res = pipeline.handle_message(
        "gridguard/lab1/sim-01/telemetry",
        json.dumps(_telemetry_dict(temperature_c=None, vib_valid=False)),
    )
    assert res["accepted"] is True
    assert res["anomaly"] == "sensor_dropout"

    with Session(engine) as session:
        rows = query_audit_events(session, event_type="anomaly_detected")
        assert len(rows) == 1
        assert "sensor" in rows[0].summary.lower() or "vibration" in rows[0].summary.lower()


def test_buffered_flush_does_not_overwrite_newer_live_or_trigger_network_loss(
    tmp_path: Path,
) -> None:
    pipeline, _, engine = _build_pipeline(tmp_path)

    live_res = pipeline.handle_message(
        "gridguard/lab1/sim-01/telemetry",
        json.dumps(_telemetry_dict(seq=10, epoch_ms=1_700_000_010_000, total_power_w=52.0)),
    )
    assert live_res["accepted"] is True

    # Historical buffered sample arrives with older epoch_ms
    buf_res = pipeline.handle_message(
        "gridguard/lab1/sim-01/telemetry",
        json.dumps(
            _telemetry_dict(
                seq=4,
                epoch_ms=1_700_000_004_000,
                buffered=True,
                total_power_w=40.0,
            )
        ),
    )
    assert buf_res["accepted"] is True
    assert buf_res["buffered"] is True

    latest = pipeline.get_latest_telemetry("simulator")
    assert latest is not None
    assert latest["epoch_ms"] == 1_700_000_010_000
    assert latest["total_power_w"] == 52.0

    with Session(engine) as session:
        records = list(session.exec(select(TelemetryRecord)).all())
        assert len(records) == 2
        assert any(r.buffered for r in records)
        anomalies = query_audit_events(session, event_type="anomaly_detected")
        assert len(anomalies) == 0


def test_source_isolation_switch_and_hooks(tmp_path: Path) -> None:
    pipeline, source_mgr, engine = _build_pipeline(tmp_path)

    seen_telemetry: list[tuple[str, str]] = []
    seen_anomalies: list[str] = []
    seen_acks: list[str] = []

    def _bad_hook(*_args):
        raise RuntimeError("boom")

    pipeline.on_telemetry_hooks.append(_bad_hook)
    pipeline.on_telemetry_hooks.append(
        lambda payload, _anom: seen_telemetry.append((payload.source.value, payload.node))
    )
    pipeline.on_anomaly_hooks.append(
        lambda anom, _payload: seen_anomalies.append(anom.diagnosis.value)
    )
    pipeline.on_ack_hooks.append(lambda ack: seen_acks.append(ack.cmd_id))

    # Active source is simulator; ESP32 spike must NOT fire active anomaly or hooks
    esp_inactive = pipeline.handle_message(
        "gridguard/lab1/esp32-01/telemetry",
        json.dumps(
            _telemetry_dict(
                source="esp32",
                node="esp32-01",
                seq=1,
                total_power_w=130.0,
            )
        ),
    )
    assert esp_inactive["accepted"] is True
    assert esp_inactive["active"] is False
    assert seen_telemetry == []
    assert seen_anomalies == []
    assert pipeline.get_latest_telemetry("simulator") is None

    # Switch active source to esp32
    state = source_mgr.set_source("esp32", actor="operator")
    assert state["source"] == "esp32"
    assert state["node"] == "esp32-01"

    with pytest.raises(ValueError):
        source_mgr.set_source("invalid_source")

    # Now simulator is ignored for active pipeline
    sim_inactive = pipeline.handle_message(
        "gridguard/lab1/sim-01/telemetry",
        json.dumps(_telemetry_dict(source="simulator", node="sim-01", seq=2)),
    )
    assert sim_inactive["active"] is False

    # ESP32 overload fires active anomaly + hooks
    esp_active = pipeline.handle_message(
        "gridguard/lab1/esp32-01/telemetry",
        json.dumps(
            _telemetry_dict(
                source="esp32",
                node="esp32-01",
                seq=2,
                epoch_ms=1_700_000_002_000,
                total_power_w=130.0,
            )
        ),
    )
    assert esp_active["active"] is True
    assert esp_active["anomaly"] == "overload"
    assert seen_telemetry == [("esp32", "esp32-01")]
    assert seen_anomalies == ["overload"]

    pipeline.handle_message(
        "gridguard/lab1/esp32-01/ack",
        json.dumps(
            {
                "cmd_id": "cmd-99",
                "node": "esp32-01",
                "ts": "2026-12-03T08:00:03Z",
                "epoch_ms": 1_700_000_003_000,
                "status": "ok",
                "relay_states": {"load_1": True},
                "detail": "ok",
            }
        ),
    )
    assert seen_acks == ["cmd-99"]

    with Session(engine) as session:
        switches = query_audit_events(session, event_type="source_switch")
        assert len(switches) == 1
        assert switches[0].source == "esp32"
        assert AuditLog.__tablename__ == "audit_logs"
