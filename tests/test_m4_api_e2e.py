from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlmodel import Session

from app.config import Settings
from app.main import create_app
from app.models import ApprovalRequest
from app.schemas import (
    ApprovalDecisionResponse,
    CommandAction,
    DiagnosisLabel,
    IncidentOut,
    LatencyMetricsOut,
    SimulatorScenarioResponse,
)
from app.stream import utc_now_epoch_ms, utc_now_iso

POLICY_PATH = Path(__file__).resolve().parents[1] / "config" / "policy.yaml"


def _telemetry_msg(
    *,
    seq: int = 1,
    epoch_ms: int = 1_700_000_000_000,
    total_power_w: float = 64.8,
    temperature_c: float = 29.0,
    rms_g: float = 0.055,
    load_states: dict[str, tuple[float, bool, str]] | None = None,
) -> dict[str, Any]:
    defaults = {
        "load_1": (1.0, True, "on"),
        "load_2": (2.0, True, "on"),
        "load_3": (1.5, True, "on"),
        "load_4": (0.9, True, "on"),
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
            {
                "id": lid,
                "name": name,
                "priority": prio,
                "voltage_v": 12.0 if on else 0.0,
                "current_a": curr if on else 0.0,
                "power_w": round(12.0 * curr, 2) if on else 0.0,
                "relay_on": on,
                "status": status,
            }
        )

    return {
        "schema_version": "1.0",
        "site": "lab1",
        "node": "sim-01",
        "source": "simulator",
        "ts": utc_now_iso(),
        "epoch_ms": epoch_ms,
        "seq": seq,
        "buffered": False,
        "total_power_w": total_power_w,
        "bus_voltage_v": 12.0,
        "temperature_c": temperature_c,
        "vibration": {
            "rms_g": rms_g,
            "peak_g": round(rms_g * 2.0, 4),
            "dominant_freq_hz": 100.0 if rms_g > 0.15 else 50.0,
            "sample_rate_hz": 800.0,
            "valid": True,
        },
        "loads": loads,
        "local_safety": {"tripped": False, "reason": ""},
    }


def test_m4_rest_endpoints_ws_and_sse(tmp_path: Path) -> None:
    db_file = tmp_path / "m4_api_e2e.db"
    settings = Settings(
        database_url=f"sqlite:///{db_file}",
        mqtt_enabled=False,
        llm_provider="offline",
        policy_path=str(POLICY_PATH),
    )
    app = create_app(settings)

    with TestClient(app) as client:
        # 1. Trigger simulator scenario validation + audit
        bad_scen = client.post("/api/simulator/scenario", json={"scenario": "not_a_scenario"})
        assert bad_scen.status_code == 422

        ok_scen = client.post("/api/simulator/scenario", json={"scenario": "overload"})
        assert ok_scen.status_code == 200
        parsed_scen = SimulatorScenarioResponse.model_validate(ok_scen.json())
        assert parsed_scen.scenario == "overload"
        assert parsed_scen.node == "sim-01"

        # 2. Search audit logs
        audit_search = client.get("/api/audit?search=overload")
        assert audit_search.status_code == 200
        assert audit_search.json()["count"] >= 1
        assert audit_search.json()["items"][0]["event_type"] == "simulator_scenario_triggered"

        # 3. Warmup + critical overheating anomaly -> creates incident + high-risk pending approval
        base_ms = utc_now_epoch_ms()
        for i in range(12):
            app.state.pipeline.handle_message(
                "gridguard/lab1/sim-01/telemetry",
                json.dumps(_telemetry_msg(seq=i + 1, epoch_ms=base_ms + i * 1000)),
            )

        with client.websocket_connect("/ws/stream") as ws:
            msg_conn = ws.receive_json()
            assert msg_conn["type"] == "connected"
            msg_snap = ws.receive_json()
            assert msg_snap["type"] == "telemetry"

            # Inject critical overheating -> AI diagnosis -> Incident + Pending High-Risk Approval
            app.state.pipeline.handle_message(
                "gridguard/lab1/sim-01/telemetry",
                json.dumps(
                    _telemetry_msg(
                        seq=13,
                        epoch_ms=base_ms + 13_000,
                        total_power_w=68.0,
                        temperature_c=76.5,
                    )
                ),
            )

            seen_types: set[str] = set()
            for _ in range(15):
                ev = ws.receive_json()
                seen_types.add(ev["type"])
                if {"telemetry", "anomaly", "incident", "approval", "audit"}.issubset(seen_types):
                    break
            assert "incident" in seen_types
            assert "approval" in seen_types
            assert "audit" in seen_types

            # Check /api/incidents and /api/incidents/{id}
            inc_list = client.get("/api/incidents")
            assert inc_list.status_code == 200
            assert inc_list.json()["count"] >= 1
            inc_id = inc_list.json()["items"][0]["id"]

            inc_detail = client.get(f"/api/incidents/{inc_id}")
            assert inc_detail.status_code == 200
            inc_obj = IncidentOut.model_validate(inc_detail.json())
            assert inc_obj.diagnosis == DiagnosisLabel.OVERHEATING.value
            assert "# Incident #" in inc_obj.report_markdown
            assert client.get("/api/incidents/999999").status_code == 404

            # Check /api/approvals and approve with empty {} body -> dispatches command
            app_list = client.get("/api/approvals?status=pending")
            assert app_list.status_code == 200
            assert app_list.json()["count"] >= 1
            app_id = app_list.json()["items"][0]["id"]

            approve_resp = client.post(f"/api/approvals/{app_id}/approve", json={})
            assert approve_resp.status_code == 200
            decision = ApprovalDecisionResponse.model_validate(approve_resp.json())
            assert decision.command_dispatched is True
            assert decision.cmd_id is not None
            assert decision.approval.decided_by == "operator"

            # Conflict 409 on re-approve/deny, 404 on missing approval
            assert client.post(f"/api/approvals/{app_id}/approve", json={}).status_code == 409
            assert client.post(f"/api/approvals/{app_id}/deny", json={}).status_code == 409
            assert client.post("/api/approvals/999999/approve", json={}).status_code == 404
            assert client.post("/api/approvals/999999/deny", json={}).status_code == 404

            # Inject ack -> command_ack + latency events on WS + /api/metrics/latency
            app.state.pipeline.handle_message(
                "gridguard/lab1/sim-01/ack",
                json.dumps(
                    {
                        "cmd_id": decision.cmd_id,
                        "node": "sim-01",
                        "ts": utc_now_iso(),
                        "epoch_ms": utc_now_epoch_ms() + 25,
                        "status": "ok",
                        "relay_states": {
                            "load_1": True,
                            "load_2": False,
                            "load_3": False,
                            "load_4": False,
                        },
                        "detail": "emergency_cutoff executed",
                    }
                ),
            )

            ack_ws_types: set[str] = set()
            for _ in range(10):
                ev = ws.receive_json()
                ack_ws_types.add(ev["type"])
                if {"command_ack", "latency"}.issubset(ack_ws_types):
                    break
            assert "command_ack" in ack_ws_types
            assert "latency" in ack_ws_types

        # Check /api/metrics/latency
        lat_resp = client.get("/api/metrics/latency")
        assert lat_resp.status_code == 200
        lat = LatencyMetricsOut.model_validate(lat_resp.json())
        assert lat.sample_count >= 1
        assert lat.latest_ms is not None

        # Check pending -> deny flow (422 policy block also covered via medium/high gate)
        gate = app.state.action_gate
        queued = gate.evaluate_and_gate(
            source="simulator",
            node="sim-01",
            action=CommandAction.SHED_LOAD,
            target_load_id="load_2",
            reason="Manual deny test",
            diagnosis=DiagnosisLabel.ROTOR_IMBALANCE,
            confidence=0.88,
            telemetry=None,
        )
        deny_id = queued["approval"]["id"]
        deny_resp = client.post(
            f"/api/approvals/{deny_id}/deny",
            json={"actor": "qa_op", "note": "rejected"},
        )
        assert deny_resp.status_code == 200
        assert deny_resp.json()["approval"]["status"] == "denied"

        # Check GET /api/stream (SSE) emits connected + telemetry
        with client.stream("GET", "/api/stream") as sse_resp:
            assert sse_resp.status_code == 200
            assert "text/event-stream" in sse_resp.headers["content-type"]
            collected_lines: list[str] = []
            for line in sse_resp.iter_lines():
                collected_lines.append(line)
                if any("event: connected" in l for l in collected_lines) and len(collected_lines) >= 3:
                    break
            joined = "\n".join(collected_lines)
            assert "event: connected" in joined


def test_expired_approval_deny_returns_409_and_lifespan_disposes_engine(tmp_path: Path) -> None:
    db_file = tmp_path / "dispose_and_deny.db"
    settings = Settings(
        database_url=f"sqlite:///{db_file}",
        mqtt_enabled=False,
        llm_provider="offline",
        policy_path=str(POLICY_PATH),
    )
    app = create_app(settings)

    with TestClient(app) as client:
        gate = app.state.action_gate
        queued = gate.evaluate_and_gate(
            source="simulator",
            node="sim-01",
            action=CommandAction.EMERGENCY_CUTOFF,
            target_load_id=None,
            reason="API expired deny test",
            diagnosis=DiagnosisLabel.UNCERTAIN_ESCALATE,
            confidence=0.60,
            telemetry=None,
        )
        app_id = queued["approval"]["id"]
        with Session(app.state.engine) as session:
            req = session.get(ApprovalRequest, app_id)
            assert req is not None
            req.expires_at_epoch_ms = utc_now_epoch_ms() - 2000
            session.add(req)
            session.commit()

        deny_resp = client.post(f"/api/approvals/{app_id}/deny", json={})
        assert deny_resp.status_code == 409

    # After TestClient exits, engine.dispose() must have released SQLite WAL handles on Windows
    db_file.unlink()
    assert not db_file.exists()
