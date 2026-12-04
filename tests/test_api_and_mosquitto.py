from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.schemas import HealthResponse, LoadOut, PolicyResponse, SourceStateResponse

POLICY_PATH = Path(__file__).resolve().parents[1] / "config" / "policy.yaml"


def _find_mosquitto_bin() -> str | None:
    candidates = [
        os.getenv("MOSQUITTO_BIN"),
        shutil.which("mosquitto"),
        r"C:\Users\Sam Rajkumar A\scoop\shims\mosquitto.exe",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return str(candidate)
    return None


def _get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_port(host: str, port: int, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.3):
                return
        except OSError:
            time.sleep(0.1)
    raise TimeoutError(f"Mosquitto did not accept TCP connections on {host}:{port}")


def _telemetry_payload(
    *,
    source: str = "simulator",
    node: str = "sim-01",
    seq: int = 1,
    epoch_ms: int = 1_700_000_000_000,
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
        "buffered": False,
        "total_power_w": total_power_w,
        "bus_voltage_v": 12.0,
        "temperature_c": 29.0,
        "vibration": {
            "rms_g": 0.05,
            "peak_g": 0.11,
            "dominant_freq_hz": 50.0,
            "sample_rate_hz": 800.0,
            "valid": True,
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


def test_rest_endpoints_audit_and_websocket_stream(tmp_path: Path) -> None:
    db_file = tmp_path / "api_test.db"
    settings = Settings(
        database_url=f"sqlite:///{db_file}",
        mqtt_enabled=False,
        policy_path=str(POLICY_PATH),
    )
    app = create_app(settings)

    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        parsed_health = HealthResponse.model_validate(health.json())
        assert parsed_health.status == "ok"
        assert parsed_health.database_ok is True
        assert parsed_health.active_source.value == "simulator"

        # No telemetry yet -> 404
        assert client.get("/api/telemetry/latest").status_code == 404

        # Ingest 2 simulator points via pipeline
        app.state.pipeline.handle_message(
            "gridguard/lab1/sim-01/telemetry",
            json.dumps(_telemetry_payload(seq=1, epoch_ms=1_700_000_001_000, total_power_w=46.0)),
        )
        app.state.pipeline.handle_message(
            "gridguard/lab1/sim-01/telemetry",
            json.dumps(_telemetry_payload(seq=2, epoch_ms=1_700_000_002_000, total_power_w=50.0)),
        )

        latest = client.get("/api/telemetry/latest")
        assert latest.status_code == 200
        assert latest.json()["seq"] == 2
        assert latest.json()["total_power_w"] == 50.0

        history = client.get("/api/telemetry/history?limit=10")
        assert history.status_code == 200
        hist_data = history.json()
        assert hist_data["count"] == 2
        assert [item["seq"] for item in hist_data["items"]] == [1, 2]

        loads_resp = client.get("/api/loads")
        assert loads_resp.status_code == 200
        loads_items = loads_resp.json()["items"]
        assert len(loads_items) == 4
        for item in loads_items:
            LoadOut.model_validate(item)

        policy_resp = client.get("/api/policy")
        assert policy_resp.status_code == 200
        PolicyResponse.model_validate(policy_resp.json())

        src_get = client.get("/api/source")
        assert src_get.status_code == 200
        SourceStateResponse.model_validate(src_get.json())

        bad_src = client.post("/api/source", json={"source": "arduino"})
        assert bad_src.status_code == 422

        # WebSocket stream receives connected + initial telemetry + live source_changed event
        with client.websocket_connect("/ws/stream") as ws:
            msg1 = ws.receive_json()
            assert msg1["type"] == "connected"
            msg2 = ws.receive_json()
            assert msg2["type"] == "telemetry"
            assert msg2["data"]["seq"] == 2

            sw = client.post("/api/source", json={"source": "esp32"})
            assert sw.status_code == 200
            assert sw.json()["source"] == "esp32"

            received_types = []
            for _ in range(3):
                ev = ws.receive_json()
                received_types.append(ev["type"])
                if "source_changed" in received_types:
                    break
            assert "source_changed" in received_types

        audit_resp = client.get("/api/audit?event_type=source_switch&source=esp32&limit=10")
        assert audit_resp.status_code == 200
        assert audit_resp.json()["count"] == 1
        assert audit_resp.json()["items"][0]["event_type"] == "source_switch"


@pytest.mark.anyio
async def test_stream_manager_bounded_queue_drops_oldest() -> None:
    import asyncio
    from app.stream import StreamManager

    stream_mgr = StreamManager(max_queue_size=3)
    stream_mgr.set_loop(asyncio.get_running_loop())
    q = stream_mgr.subscribe(maxsize=3)

    for seq in range(1, 6):
        await stream_mgr.publish("telemetry", {"seq": seq})

    assert q.qsize() == 3
    seqs = [q.get_nowait()["data"]["seq"] for _ in range(3)]
    assert seqs == [3, 4, 5]
    stream_mgr.unsubscribe(q)
    assert stream_mgr.subscriber_count == 0


@pytest.mark.anyio
async def test_sse_stream_generator_emits_connected_and_events(tmp_path: Path) -> None:
    import asyncio
    from starlette.requests import Request
    from app.stream import StreamManager, sse_event_generator

    stream_mgr = StreamManager()
    stream_mgr.set_loop(asyncio.get_running_loop())

    class _DummyRequest:
        async def is_disconnected(self) -> bool:
            return False

    gen = sse_event_generator(
        _DummyRequest(),  # type: ignore[arg-type]
        stream_mgr,
        initial_data={"source": "simulator", "node": "sim-01"},
        heartbeat_s=0.5,
    )
    first = await anext(gen)
    assert "event: connected" in first
    assert "sim-01" in first

    await stream_mgr.publish("telemetry", {"seq": 99, "total_power_w": 55.0})
    second = await anext(gen)
    assert "event: telemetry" in second
    assert '"seq": 99' in second
    await gen.aclose()


def test_live_mosquitto_end_to_end_ingestion_and_source_toggle(tmp_path: Path) -> None:
    mosquitto_bin = _find_mosquitto_bin()
    if mosquitto_bin is None:
        pytest.skip("Mosquitto binary not found on system")

    port = _get_free_port()
    conf_path = tmp_path / "mosquitto.conf"
    conf_path.write_text(
        f"listener {port} 127.0.0.1\nallow_anonymous true\npersistence false\n",
        encoding="utf-8",
    )

    proc = subprocess.Popen(
        [mosquitto_bin, "-c", str(conf_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    pub_client = None
    try:
        _wait_for_port("127.0.0.1", port, timeout_s=5.0)

        db_file = tmp_path / "live_mosquitto.db"
        settings = Settings(
            database_url=f"sqlite:///{db_file}",
            mqtt_enabled=True,
            mqtt_broker_host="127.0.0.1",
            mqtt_broker_port=port,
            mqtt_site="lab1",
            policy_path=str(POLICY_PATH),
        )
        app = create_app(settings)

        with TestClient(app) as client:
            assert app.state.pipeline.wait_connected(timeout=5.0) is True
            assert client.get("/api/health").json()["mqtt_connected"] is True
            assert app.state.pipeline.is_connected is True
            assert app.state.pipeline.subscribed is True

            pub_client = mqtt.Client(
                mqtt.CallbackAPIVersion.VERSION2,
                client_id="gridguard-test-publisher",
            )
            received_cmds: list[dict] = []
            pub_connected = threading.Event()
            pub_subscribed = threading.Event()

            def _on_pub_connect(_client, _userdata, _flags, reason_code, _properties=None):
                if reason_code == 0 or getattr(reason_code, "value", None) == 0:
                    pub_connected.set()
                    _client.subscribe("gridguard/lab1/esp32-01/cmd", qos=1)

            def _on_pub_subscribe(_client, _userdata, _mid, _reason_codes, _properties=None):
                pub_subscribed.set()

            def _on_test_msg(_client, _userdata, message):
                if message.topic == "gridguard/lab1/esp32-01/cmd":
                    received_cmds.append(json.loads(message.payload.decode("utf-8")))

            pub_client.on_connect = _on_pub_connect
            pub_client.on_subscribe = _on_pub_subscribe
            pub_client.on_message = _on_test_msg
            pub_client.connect("127.0.0.1", port, keepalive=30)
            pub_client.loop_start()
            assert pub_connected.wait(timeout=5.0) is True
            assert pub_subscribed.wait(timeout=5.0) is True

            sim_msg = _telemetry_payload(
                source="simulator",
                node="sim-01",
                seq=11,
                epoch_ms=1_700_000_011_000,
                total_power_w=51.5,
            )
            info = pub_client.publish(
                "gridguard/lab1/sim-01/telemetry",
                json.dumps(sim_msg),
                qos=1,
            )
            info.wait_for_publish(timeout=3.0)

            deadline = time.monotonic() + 5.0
            got_sim = False
            while time.monotonic() < deadline:
                resp = client.get("/api/telemetry/latest")
                if resp.status_code == 200 and resp.json().get("seq") == 11:
                    got_sim = True
                    break
                time.sleep(0.05)
            assert got_sim is True

            # Switch source to esp32
            sw = client.post("/api/source", json={"source": "esp32"})
            assert sw.status_code == 200
            assert sw.json()["node"] == "esp32-01"

            esp_msg = _telemetry_payload(
                source="esp32",
                node="esp32-01",
                seq=22,
                epoch_ms=1_700_000_022_000,
                total_power_w=63.2,
            )
            pub_client.publish(
                "gridguard/lab1/esp32-01/telemetry",
                json.dumps(esp_msg),
                qos=1,
            ).wait_for_publish(timeout=3.0)

            deadline = time.monotonic() + 5.0
            got_esp = False
            while time.monotonic() < deadline:
                resp = client.get("/api/telemetry/latest")
                if resp.status_code == 200 and resp.json().get("node") == "esp32-01":
                    got_esp = True
                    break
                time.sleep(0.05)
            assert got_esp is True

            # Publish LWT offline status for esp32-01
            pub_client.publish(
                "gridguard/lab1/esp32-01/status",
                json.dumps({"node": "esp32-01", "status": "offline", "ts": 0}),
                qos=1,
            ).wait_for_publish(timeout=3.0)

            deadline = time.monotonic() + 5.0
            got_netloss = False
            while time.monotonic() < deadline:
                audit = client.get("/api/audit?event_type=anomaly_detected&source=esp32")
                if audit.status_code == 200:
                    for item in audit.json()["items"]:
                        if item["details"].get("diagnosis") == "network_loss":
                            got_netloss = True
                            break
                if got_netloss:
                    break
                time.sleep(0.05)
            assert got_netloss is True

            sw_audit = client.get("/api/audit?event_type=source_switch")
            assert sw_audit.status_code == 200
            assert sw_audit.json()["count"] >= 1

            # Verify live command publish & ack round-trip over Mosquitto
            cmd_ok = app.state.pipeline.publish_command(
                "esp32-01",
                {
                    "cmd_id": "cmd-live-1",
                    "ts": "2026-12-03T08:05:00Z",
                    "epoch_ms": 1_700_000_300_000,
                    "expires_at_ms": 1_700_000_310_000,
                    "ttl_ms": 10000,
                    "action": "ping",
                    "target_load_id": None,
                    "reason": "live_test",
                },
            )
            assert cmd_ok is True

            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not received_cmds:
                time.sleep(0.05)
            assert len(received_cmds) == 1
            assert received_cmds[0]["cmd_id"] == "cmd-live-1"

            pub_client.publish(
                "gridguard/lab1/esp32-01/ack",
                json.dumps(
                    {
                        "cmd_id": "cmd-live-1",
                        "node": "esp32-01",
                        "ts": "2026-12-03T08:05:01Z",
                        "epoch_ms": 1_700_000_301_000,
                        "status": "ok",
                        "relay_states": {"load_1": True},
                        "detail": "pong",
                    }
                ),
                qos=1,
            ).wait_for_publish(timeout=3.0)

            deadline = time.monotonic() + 5.0
            got_ack_audit = False
            while time.monotonic() < deadline:
                ack_audit = client.get("/api/audit?event_type=cmd_ack_received&source=esp32")
                if ack_audit.status_code == 200 and ack_audit.json()["count"] >= 1:
                    got_ack_audit = True
                    break
                time.sleep(0.05)
            assert got_ack_audit is True
    finally:
        if pub_client is not None:
            try:
                pub_client.disconnect()
            except Exception:
                pass
            try:
                pub_client.loop_stop()
            except Exception:
                pass
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
