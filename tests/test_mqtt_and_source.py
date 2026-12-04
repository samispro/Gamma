from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlmodel import Session, select

from app.anomaly_detector import RollingBaselineAnomalyDetector
from app.audit import query_audit_events
from app.config import Settings
from app.database import configure_database, init_db
from app.models import AuditLog, LoadState, NodeStatus, TelemetryRecord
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


def test_inactive_source_cache_freshness_buffered_guard_and_ooo_live(tmp_path: Path) -> None:
    pipeline, source_mgr, engine = _build_pipeline(tmp_path)

    # Start with esp32 active at seq=10
    source_mgr.set_source("esp32", actor="operator")
    pipeline.handle_message(
        "gridguard/lab1/esp32-01/telemetry",
        json.dumps(
            _telemetry_dict(
                source="esp32",
                node="esp32-01",
                seq=10,
                epoch_ms=1_700_000_010_000,
                total_power_w=60.0,
            )
        ),
    )

    # Switch to simulator while esp32 sends live seq=12 and older buffered seq=5
    source_mgr.set_source("simulator", actor="operator")
    live_inactive = pipeline.handle_message(
        "gridguard/lab1/esp32-01/telemetry",
        json.dumps(
            _telemetry_dict(
                source="esp32",
                node="esp32-01",
                seq=12,
                epoch_ms=1_700_000_012_000,
                total_power_w=72.0,
            )
        ),
    )
    assert live_inactive["accepted"] is True
    assert live_inactive["active"] is False

    # Out-of-order older live packet must NOT overwrite newer cached seq=12
    ooo_inactive = pipeline.handle_message(
        "gridguard/lab1/esp32-01/telemetry",
        json.dumps(
            _telemetry_dict(
                source="esp32",
                node="esp32-01",
                seq=11,
                epoch_ms=1_700_000_011_000,
                total_power_w=55.0,
            )
        ),
    )
    assert ooo_inactive["accepted"] is True

    # Historical buffered packet on inactive esp32 must NOT overwrite LoadState, NodeStatus, or cache
    buf_inactive = pipeline.handle_message(
        "gridguard/lab1/esp32-01/telemetry",
        json.dumps(
            _telemetry_dict(
                source="esp32",
                node="esp32-01",
                seq=5,
                epoch_ms=1_700_000_005_000,
                buffered=True,
                total_power_w=19.0,
            )
        ),
    )
    assert buf_inactive["accepted"] is True
    assert buf_inactive["buffered"] is True

    # Switch back to esp32: latest telemetry must reflect seq=12 (72.0W), not stale seq=10
    source_mgr.set_source("esp32", actor="operator")
    latest = pipeline.get_latest_telemetry()
    assert latest is not None
    assert latest["seq"] == 12
    assert latest["total_power_w"] == 72.0

    # Active out-of-order live packet must NOT overwrite newer seq=12 cache
    pipeline.handle_message(
        "gridguard/lab1/esp32-01/telemetry",
        json.dumps(
            _telemetry_dict(
                source="esp32",
                node="esp32-01",
                seq=9,
                epoch_ms=1_700_000_009_000,
                total_power_w=33.0,
            )
        ),
    )
    latest_after_ooo = pipeline.get_latest_telemetry("esp32")
    assert latest_after_ooo is not None
    assert latest_after_ooo["seq"] == 12
    assert latest_after_ooo["total_power_w"] == 72.0

    with Session(engine) as session:
        node_row = session.get(NodeStatus, "esp32-01")
        assert node_row is not None
        assert node_row.last_seen_epoch_ms == 1_700_000_012_000
        load_rows = list(
            session.exec(select(LoadState).where(LoadState.source == "esp32")).all()
        )
        assert len(load_rows) == 4


def test_topic_vs_payload_identity_validation_rejects_spoofing(tmp_path: Path) -> None:
    pipeline, _, engine = _build_pipeline(tmp_path)

    # Telemetry site mismatch
    bad_site = _telemetry_dict()
    bad_site["site"] = "other_site"
    res_site = pipeline.handle_message(
        "gridguard/lab1/sim-01/telemetry", json.dumps(bad_site)
    )
    assert res_site["accepted"] is False
    assert res_site["reason"] == "schema_error"

    # Telemetry node mismatch (payload claims sim-01 on esp32-01 topic)
    bad_node = _telemetry_dict(source="simulator", node="sim-01")
    res_node = pipeline.handle_message(
        "gridguard/lab1/esp32-01/telemetry", json.dumps(bad_node)
    )
    assert res_node["accepted"] is False
    assert res_node["reason"] == "schema_error"

    # Status node mismatch and empty node
    res_status_mismatch = pipeline.handle_message(
        "gridguard/lab1/esp32-01/status",
        json.dumps({"node": "sim-01", "status": "online"}),
    )
    assert res_status_mismatch["accepted"] is False
    assert res_status_mismatch["reason"] == "schema_error"

    res_status_empty = pipeline.handle_message(
        "gridguard/lab1/esp32-01/status",
        json.dumps({"node": "", "status": "online"}),
    )
    assert res_status_empty["accepted"] is False
    assert res_status_empty["reason"] == "schema_error"

    # Ack node mismatch
    res_ack_mismatch = pipeline.handle_message(
        "gridguard/lab1/esp32-01/ack",
        json.dumps(
            {
                "cmd_id": "cmd-spoof",
                "node": "sim-01",
                "ts": "2026-12-03T08:00:00Z",
                "epoch_ms": 1_700_000_000_000,
                "status": "ok",
            }
        ),
    )
    assert res_ack_mismatch["accepted"] is False
    assert res_ack_mismatch["reason"] == "schema_error"

    with Session(engine) as session:
        schema_errors = query_audit_events(session, event_type="mqtt_schema_error")
        assert len(schema_errors) == 5


def test_mqtt_readiness_requires_connack_and_suback(tmp_path: Path) -> None:
    import paho.mqtt.client as mqtt

    pipeline, _, _ = _build_pipeline(tmp_path)

    class _FakeClient:
        def __init__(self) -> None:
            self.subscribed_topics = None

        def subscribe(self, topics):
            self.subscribed_topics = topics
            return (mqtt.MQTT_ERR_SUCCESS, 42)

    fake = _FakeClient()

    assert pipeline.connected is False
    assert pipeline.is_connected is False
    assert pipeline.subscribed is False
    assert pipeline.wait_connected(timeout=0.01) is False

    # After CONNACK only, readiness must still be False until SUBACK arrives
    pipeline._on_connect(fake, None, None, 0)
    assert fake.subscribed_topics == [
        ("gridguard/lab1/+/telemetry", 1),
        ("gridguard/lab1/+/ack", 1),
        ("gridguard/lab1/+/status", 1),
    ]
    assert pipeline.connected is False
    assert pipeline.is_connected is False
    assert pipeline.subscribed is False
    assert pipeline.wait_connected(timeout=0.01) is False

    # Partial or mismatched SUBACK must not mark ready
    pipeline._on_subscribe(fake, None, 99, [1, 1, 1])
    assert pipeline.connected is False
    pipeline._on_subscribe(fake, None, 42, [1, 128, 1])
    assert pipeline.connected is False

    # Matching 3-topic SUBACK completes readiness
    pipeline._on_subscribe(fake, None, 42, [1, 1, 1])
    assert pipeline.connected is True
    assert pipeline.is_connected is True
    assert pipeline.subscribed is True
    assert pipeline.wait_connected(timeout=0.1) is True

    # Disconnect clears readiness
    pipeline._on_disconnect(fake, None, None, 0)
    assert pipeline.connected is False
    assert pipeline.is_connected is False
    assert pipeline.subscribed is False
    assert pipeline.wait_connected(timeout=0.01) is False


def test_empty_topic_segments_source_spoof_and_publish_sim_control(tmp_path: Path) -> None:
    import paho.mqtt.client as mqtt

    pipeline, _, _ = _build_pipeline(tmp_path)

    # Empty topic segments must be rejected
    for bad_topic in (
        "gridguard/lab1//telemetry",
        "gridguard//sim-01/telemetry",
        "gridguard/lab1/sim-01/",
        "gridguard/lab1/sim-01",
    ):
        res = pipeline.handle_message(bad_topic, json.dumps(_telemetry_dict()))
        assert res["accepted"] is False
        assert res["reason"] == "ignored_topic"

    # Source spoof mismatch on known node (sim-01 claiming source="esp32") must be rejected
    spoof_payload = _telemetry_dict(source="esp32", node="sim-01")
    spoof_res = pipeline.handle_message(
        "gridguard/lab1/sim-01/telemetry",
        json.dumps(spoof_payload),
    )
    assert spoof_res["accepted"] is False
    assert spoof_res["reason"] == "schema_error"

    # publish_sim_control publishes to gridguard/<site>/<node>/sim_control with QoS 1
    assert pipeline.publish_sim_control("sim-01", {"scenario": "overload"}) is False

    class _FakePubClient:
        def __init__(self) -> None:
            self.published: list[tuple[str, str, int]] = []

        def publish(self, topic: str, payload: str, qos: int = 0):
            self.published.append((topic, payload, qos))

            class _Info:
                rc = mqtt.MQTT_ERR_SUCCESS

            return _Info()

    fake_client = _FakePubClient()
    pipeline._client = fake_client  # type: ignore[assignment]
    pipeline._connected = True
    ok = pipeline.publish_sim_control("sim-01", {"scenario": "overload", "skip_warmup": True})
    assert ok is True
    assert len(fake_client.published) == 1
    topic, encoded, qos = fake_client.published[0]
    assert topic == "gridguard/lab1/sim-01/sim_control"
    assert qos == 1
    assert json.loads(encoded)["scenario"] == "overload"
