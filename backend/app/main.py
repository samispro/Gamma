from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Query, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from sqlalchemy import text
from sqlmodel import Session, select

from app.action_gate import (
    ActionGate,
    ApprovalConflictError,
    ApprovalNotFoundError,
    ApprovalPolicyError,
)
from app.ai_agent import AIAgentOrchestrator
from app.anomaly_detector import DetectorConfig, RollingBaselineAnomalyDetector
from app.audit import query_audit_events, record_audit_safe, serialize_audit_log
from app.command_dispatcher import CommandDispatcher
from app.config import Settings, get_settings
from app.database import configure_database, get_session, init_db
from app.incident_reporter import IncidentReporter
from app.models import ApprovalRequest, LoadState, TelemetryRecord
from app.mqtt_client import GridGuardMQTTPipeline, SourceManager
from app.policy_engine import PolicyEngine, TopologyConflictError
from app.recovery_verifier import RecoveryVerifier
from app.schemas import (
    AckPayload,
    AnomalyResult,
    ApprovalDecisionBody,
    ApprovalDecisionResponse,
    BranchConfig,
    BranchCreateRequest,
    CircuitCreateRequest,
    CircuitUpdateRequest,
    IncidentOut,
    LatencyMetricsOut,
    LoadPolicyConfig,
    SimulatorScenarioRequest,
    SimulatorScenarioResponse,
    SourceStateResponse,
    SourceSwitchRequest,
    SourceType,
    TelemetryPayload,
)
from app.stream import (
    StreamManager,
    sse_event_generator,
    utc_now_iso,
    websocket_stream_handler,
)
from app.topology_codegen import export_topology

logger = logging.getLogger(__name__)


async def _watchdog_loop(app: FastAPI, interval_s: float = 2.0) -> None:
    while True:
        await asyncio.sleep(interval_s)
        try:
            pipeline: GridGuardMQTTPipeline = app.state.pipeline
            detector: RollingBaselineAnomalyDetector = app.state.anomaly_detector
            source_mgr: SourceManager = app.state.source_manager
            policy_engine: PolicyEngine = app.state.policy_engine
            stream_mgr: StreamManager = app.state.stream_manager
            engine = app.state.engine

            active_node = source_mgr.active_node
            active_source = source_mgr.active_source
            result = detector.check_timeouts(active_node, policy_engine)
            if result is not None and result.detected:
                record_audit_safe(
                    event_type="anomaly_detected",
                    severity=result.severity.value,
                    source=active_source,
                    node=active_node,
                    actor="watchdog",
                    summary=result.summary,
                    details=result.model_dump(mode="json"),
                    stream_manager=stream_mgr,
                    engine=engine,
                )
                stream_mgr.publish_sync(
                    "anomaly",
                    {
                        "source": active_source,
                        "node": active_node,
                        **result.model_dump(mode="json"),
                    },
                )
                pipeline._invoke_hooks(pipeline.on_anomaly_hooks, result, None)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error inside timeout watchdog loop")


async def _m4_maintenance_loop(app: FastAPI, interval_s: float = 0.5) -> None:
    while True:
        await asyncio.sleep(interval_s)
        try:
            action_gate: ActionGate = app.state.action_gate
            dispatcher: CommandDispatcher = app.state.command_dispatcher
            verifier: RecoveryVerifier = app.state.recovery_verifier

            action_gate.check_expired_approvals()
            dispatcher.check_retries_and_timeouts()
            verifier.check_expired_verifications()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error inside M4 periodic maintenance loop")


def build_core_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/health")
    def get_health(
        request: Request,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        app = request.app
        settings: Settings = app.state.settings
        source_mgr: SourceManager = app.state.source_manager
        pipeline: GridGuardMQTTPipeline = app.state.pipeline
        policy_engine: PolicyEngine = app.state.policy_engine
        start_time: float = app.state.start_time

        db_ok = True
        try:
            session.execute(text("SELECT 1"))
        except Exception:
            db_ok = False

        now_iso = utc_now_iso()
        return {
            "status": "ok" if db_ok else "degraded",
            "version": "1.0.0",
            "app_env": settings.app_env,
            "active_source": source_mgr.active_source,
            "active_node": source_mgr.active_node,
            "mqtt_connected": pipeline.connected,
            "database_ok": db_ok,
            "db_ok": db_ok,
            "policy_loaded": policy_engine.config is not None,
            "uptime_s": round(time.monotonic() - start_time, 2),
            "timestamp": now_iso,
            "ts": now_iso,
        }

    @router.get("/api/telemetry/latest")
    def get_telemetry_latest(
        request: Request,
        source: SourceType | None = None,
    ) -> dict[str, Any]:
        pipeline: GridGuardMQTTPipeline = request.app.state.pipeline
        source_mgr: SourceManager = request.app.state.source_manager
        target_source = source.value if source is not None else source_mgr.active_source
        latest = pipeline.get_latest_telemetry(target_source)
        if latest is None:
            raise HTTPException(
                status_code=404,
                detail=f"No telemetry recorded yet for source '{target_source}'",
            )
        return latest

    @router.get("/api/telemetry/history")
    def get_telemetry_history(
        request: Request,
        limit: int = Query(120, ge=1, le=1000),
        source: SourceType | None = None,
        since_epoch_ms: int | None = None,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        source_mgr: SourceManager = request.app.state.source_manager
        target_source = source.value if source is not None else source_mgr.active_source

        stmt = select(TelemetryRecord).where(TelemetryRecord.source == target_source)
        if since_epoch_ms is not None:
            stmt = stmt.where(TelemetryRecord.epoch_ms >= since_epoch_ms)
        stmt = stmt.order_by(TelemetryRecord.epoch_ms.desc(), TelemetryRecord.id.desc()).limit(limit)

        rows = list(session.exec(stmt).all())
        rows.reverse()
        items = [GridGuardMQTTPipeline.telemetry_record_to_dict(r) for r in rows]
        return {
            "source": target_source,
            "node": source_mgr.node_for_source(target_source),
            "count": len(items),
            "items": items,
        }

    @router.get("/api/loads")
    def get_loads(
        request: Request,
        source: SourceType | None = None,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        source_mgr: SourceManager = request.app.state.source_manager
        policy_engine: PolicyEngine = request.app.state.policy_engine
        target_source = source.value if source is not None else source_mgr.active_source
        target_node = source_mgr.node_for_source(target_source)

        rows = list(
            session.exec(
                select(LoadState).where(LoadState.source == target_source)
            ).all()
        )
        by_id = {row.load_id: row for row in rows}

        items: list[dict[str, Any]] = []
        for cfg in sorted(policy_engine.config.loads, key=lambda item: item.priority):
            row = by_id.get(cfg.id)
            items.append(
                {
                    "id": cfg.id,
                    "load_id": cfg.id,
                    "name": cfg.name,
                    "priority": cfg.priority,
                    "critical": cfg.critical,
                    "sheddable": cfg.sheddable,
                    "max_current_a": cfg.max_current_a,
                    "source": target_source,
                    "node": row.node if row else target_node,
                    "voltage_v": row.voltage_v if row else 0.0,
                    "current_a": row.current_a if row else 0.0,
                    "power_w": row.power_w if row else 0.0,
                    "relay_on": row.relay_on if row else False,
                    "status": row.status if row else "unknown",
                    "updated_at": (
                        row.updated_at.isoformat().replace("+00:00", "Z")
                        if row and row.updated_at
                        else None
                    ),
                }
            )

        return {
            "source": target_source,
            "node": target_node,
            "count": len(items),
            "items": items,
        }

    @router.get("/api/policy")
    def get_policy(request: Request) -> dict[str, Any]:
        policy_engine: PolicyEngine = request.app.state.policy_engine
        cfg = policy_engine.config
        return {
            "policy": cfg.model_dump(mode="json"),
            "quiet_hours_active": policy_engine.is_quiet_hours(),
            "effective_power_cap_w": policy_engine.effective_power_cap_w(),
        }

    def _build_topology_payload(
        request: Request,
        session: Session,
        source: str | None = None,
    ) -> dict[str, Any]:
        source_mgr: SourceManager = request.app.state.source_manager
        policy_engine: PolicyEngine = request.app.state.policy_engine
        target_source = (source or source_mgr.active_source).strip().lower()
        target_node = source_mgr.node_for_source(target_source)
        rows = session.exec(
            select(LoadState).where(LoadState.source == target_source)
        ).all()
        by_id = {row.load_id: row for row in rows}
        latest_map: dict[str, TelemetryPayload] = getattr(
            request.app.state, "latest_telemetry_payloads", {}
        )
        latest = latest_map.get(target_source)

        circuits: list[dict[str, Any]] = []
        branch_power_w: dict[str, float] = {}
        branch_circuit_count: dict[str, int] = {}
        total_power_w = 0.0
        for cfg in sorted(policy_engine.config.loads, key=lambda item: (item.priority, item.id)):
            row = by_id.get(cfg.id)
            p_w = float(row.power_w) if row else 0.0
            total_power_w += p_w
            branch_id = cfg.branch_id or "main_bus"
            parent_id = cfg.parent_id or branch_id or "main_bus"
            branch_power_w[branch_id] = branch_power_w.get(branch_id, 0.0) + p_w
            branch_circuit_count[branch_id] = branch_circuit_count.get(branch_id, 0) + 1
            circuits.append(
                {
                    "id": cfg.id,
                    "name": cfg.name,
                    "priority": cfg.priority,
                    "max_current_a": cfg.max_current_a,
                    "sheddable": cfg.sheddable,
                    "critical": cfg.critical,
                    "bus_branch": cfg.bus_branch,
                    "branch_id": branch_id,
                    "parent_id": parent_id,
                    "gpio_pin": cfg.gpio_pin,
                    "ina219_addr": cfg.ina219_addr,
                    "source": target_source,
                    "node": row.node if row else target_node,
                    "voltage_v": float(row.voltage_v) if row else 0.0,
                    "current_a": float(row.current_a) if row else 0.0,
                    "power_w": p_w,
                    "relay_on": bool(row.relay_on) if row else False,
                    "status": row.status if row else "unknown",
                }
            )

        branches: list[dict[str, Any]] = [
            {
                "id": b.id,
                "name": b.name,
                "parent_id": b.parent_id or "main_bus",
                "max_power_w": b.max_power_w,
                "color": b.color,
                "power_w": round(branch_power_w.get(b.id, 0.0), 2),
                "circuit_count": branch_circuit_count.get(b.id, 0),
            }
            for b in policy_engine.config.branches
        ]

        edges: list[dict[str, str]] = [
            {
                "from": b["parent_id"],
                "to": b["id"],
                "kind": "branch",
            }
            for b in branches
        ]
        edges.extend(
            {
                "from": c["parent_id"],
                "to": c["id"],
                "kind": "circuit",
            }
            for c in circuits
        )

        return {
            "bus": {
                "id": "main_bus",
                "label": "12 V DC Main Bus",
                "total_power_cap_w": policy_engine.config.total_power_cap_w,
                "effective_power_cap_w": policy_engine.effective_power_cap_w(),
                "quiet_hours_active": policy_engine.is_quiet_hours(),
                "bus_voltage_v": float(latest.bus_voltage_v) if latest else 12.0,
                "total_power_w": float(latest.total_power_w) if latest else round(total_power_w, 2),
                "active_source": target_source,
                "active_node": target_node,
            },
            "branches": branches,
            "count": len(circuits),
            "circuits": circuits,
            "edges": edges,
        }

    @router.get("/api/topology")
    def get_topology(
        request: Request,
        source: str | None = None,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        return _build_topology_payload(request, session, source=source)

    @router.get("/api/topology/export")
    def export_topology_file(
        request: Request,
        format: str = Query(default="esp32"),
    ) -> dict[str, Any]:
        policy_engine: PolicyEngine = request.app.state.policy_engine
        settings: Settings = request.app.state.settings
        source_mgr: SourceManager = request.app.state.source_manager
        try:
            return export_topology(
                policy_engine.config,
                fmt=format,
                mqtt_site=settings.mqtt_site,
                active_node=source_mgr.active_node,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/topology/branches", status_code=201)
    def add_topology_branch(
        body: BranchCreateRequest,
        request: Request,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        policy_engine: PolicyEngine = request.app.state.policy_engine
        source_mgr: SourceManager = request.app.state.source_manager
        stream_mgr: StreamManager = request.app.state.stream_manager
        branch_cfg = BranchConfig(
            id=body.id.strip(),
            name=body.name.strip(),
            parent_id=body.parent_id.strip() or "main_bus",
            max_power_w=body.max_power_w,
            color=body.color.strip() or "#FACC15",
        )
        try:
            created = policy_engine.add_branch(branch_cfg, persist=True)
        except TopologyConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        record_audit_safe(
            event_type="topology_updated",
            severity="info",
            source=source_mgr.active_source,
            node=source_mgr.active_node,
            actor="operator",
            summary=f"Added branch '{created.name}' ({created.id}) under {created.parent_id}",
            details=created.model_dump(mode="json"),
            engine=request.app.state.engine,
            stream_manager=stream_mgr,
        )
        topology = _build_topology_payload(request, session)
        stream_mgr.publish_sync("topology_updated", topology)
        return topology

    @router.delete("/api/topology/branches/{branch_id}")
    def delete_topology_branch(
        branch_id: str,
        request: Request,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        policy_engine: PolicyEngine = request.app.state.policy_engine
        source_mgr: SourceManager = request.app.state.source_manager
        stream_mgr: StreamManager = request.app.state.stream_manager
        try:
            removed = policy_engine.remove_branch(branch_id, persist=True)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        record_audit_safe(
            event_type="topology_updated",
            severity="info",
            source=source_mgr.active_source,
            node=source_mgr.active_node,
            actor="operator",
            summary=f"Removed branch '{removed.name}' ({removed.id}) and rerouted children to main_bus",
            details=removed.model_dump(mode="json"),
            engine=request.app.state.engine,
            stream_manager=stream_mgr,
        )
        topology = _build_topology_payload(request, session)
        stream_mgr.publish_sync("topology_updated", topology)
        return topology

    @router.post("/api/topology/circuits", status_code=201)
    def add_topology_circuit(
        body: CircuitCreateRequest,
        request: Request,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        policy_engine: PolicyEngine = request.app.state.policy_engine
        source_mgr: SourceManager = request.app.state.source_manager
        stream_mgr: StreamManager = request.app.state.stream_manager
        branch_id = body.branch_id.strip() or "main_bus"
        parent_id = (body.parent_id.strip() if body.parent_id else "") or branch_id
        bus_branch = body.bus_branch.strip() or "Main Bus"
        if bus_branch == "Main Bus" and branch_id != "main_bus":
            branch_cfg = policy_engine.get_branch_config(branch_id)
            if branch_cfg is not None:
                bus_branch = branch_cfg.name

        load_cfg = LoadPolicyConfig(
            id=body.id.strip(),
            name=body.name.strip(),
            priority=body.priority,
            max_current_a=body.max_current_a,
            sheddable=False if body.critical else body.sheddable,
            critical=body.critical,
            bus_branch=bus_branch,
            branch_id=branch_id,
            parent_id=parent_id,
            gpio_pin=body.gpio_pin.strip(),
            ina219_addr=body.ina219_addr.strip(),
        )
        try:
            policy_engine.add_load(load_cfg, persist=True)
        except TopologyConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        record_audit_safe(
            event_type="topology_updated",
            severity="info",
            source=source_mgr.active_source,
            node=source_mgr.active_node,
            actor="operator",
            summary=f"Added circuit '{load_cfg.name}' ({load_cfg.id}) on {load_cfg.bus_branch} (P{load_cfg.priority})",
            details=load_cfg.model_dump(mode="json"),
            engine=request.app.state.engine,
            stream_manager=stream_mgr,
        )
        topology = _build_topology_payload(request, session)
        stream_mgr.publish_sync("topology_updated", topology)
        return topology

    @router.patch("/api/topology/circuits/{load_id}")
    def update_topology_circuit(
        load_id: str,
        body: CircuitUpdateRequest,
        request: Request,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        policy_engine: PolicyEngine = request.app.state.policy_engine
        source_mgr: SourceManager = request.app.state.source_manager
        stream_mgr: StreamManager = request.app.state.stream_manager
        try:
            updated = policy_engine.update_load(load_id, body, persist=True)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        record_audit_safe(
            event_type="topology_updated",
            severity="info",
            source=source_mgr.active_source,
            node=source_mgr.active_node,
            actor="operator",
            summary=f"Updated circuit '{updated.name}' ({updated.id}) on {updated.bus_branch} (P{updated.priority})",
            details=updated.model_dump(mode="json"),
            engine=request.app.state.engine,
            stream_manager=stream_mgr,
        )
        topology = _build_topology_payload(request, session)
        stream_mgr.publish_sync("topology_updated", topology)
        return topology

    @router.delete("/api/topology/circuits/{load_id}")
    def delete_topology_circuit(
        load_id: str,
        request: Request,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        policy_engine: PolicyEngine = request.app.state.policy_engine
        source_mgr: SourceManager = request.app.state.source_manager
        stream_mgr: StreamManager = request.app.state.stream_manager
        try:
            removed = policy_engine.remove_load(load_id, persist=True)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        record_audit_safe(
            event_type="topology_updated",
            severity="info",
            source=source_mgr.active_source,
            node=source_mgr.active_node,
            actor="operator",
            summary=f"Removed circuit '{removed.name}' ({removed.id}) from topology",
            details=removed.model_dump(mode="json"),
            engine=request.app.state.engine,
            stream_manager=stream_mgr,
        )
        topology = _build_topology_payload(request, session)
        stream_mgr.publish_sync("topology_updated", topology)
        return topology

    @router.get("/api/source", response_model=SourceStateResponse)
    def get_source(request: Request) -> dict[str, Any]:
        source_mgr: SourceManager = request.app.state.source_manager
        return source_mgr.get_state()

    @router.post("/api/source", response_model=SourceStateResponse)
    def switch_source(
        body: SourceSwitchRequest,
        request: Request,
    ) -> dict[str, Any]:
        source_mgr: SourceManager = request.app.state.source_manager
        stream_mgr: StreamManager = request.app.state.stream_manager
        try:
            return source_mgr.set_source(
                body.source,
                actor="operator",
                stream_manager=stream_mgr,
                persist=True,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/incidents")
    def get_incidents(
        request: Request,
        status: str | None = None,
        source: str | None = None,
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        reporter: IncidentReporter = request.app.state.incident_reporter
        items = reporter.list_incidents(
            status=status,
            source=source,
            limit=limit,
            offset=offset,
        )
        return {
            "count": len(items),
            "items": [item.model_dump(mode="json") for item in items],
        }

    @router.get("/api/incidents/{incident_id}", response_model=IncidentOut)
    def get_incident_by_id(
        incident_id: int,
        request: Request,
    ) -> IncidentOut:
        reporter: IncidentReporter = request.app.state.incident_reporter
        item = reporter.get_incident(incident_id)
        if item is None:
            raise HTTPException(
                status_code=404,
                detail=f"Incident {incident_id} not found",
            )
        return item

    @router.get("/api/approvals")
    def get_approvals(
        request: Request,
        status: str | None = None,
        source: str | None = None,
        limit: int = Query(100, ge=1, le=500),
    ) -> dict[str, Any]:
        action_gate: ActionGate = request.app.state.action_gate
        items = action_gate.list_approvals(status=status, source=source, limit=limit)
        return {
            "count": len(items),
            "items": [item.model_dump(mode="json") for item in items],
        }

    @router.post("/api/approvals/{approval_id}/approve", response_model=ApprovalDecisionResponse)
    def approve_request(
        approval_id: int,
        request: Request,
        body: ApprovalDecisionBody | None = Body(default=None),
    ) -> ApprovalDecisionResponse:
        action_gate: ActionGate = request.app.state.action_gate
        resolved_body = body or ApprovalDecisionBody()
        telem_payload: TelemetryPayload | None = None
        with Session(request.app.state.engine) as db_sess:
            row = db_sess.get(ApprovalRequest, approval_id)
            if row is not None:
                telem_payload = request.app.state.latest_telemetry_payloads.get(row.source)
        try:
            return action_gate.approve(
                approval_id,
                actor=resolved_body.resolved_actor,
                note=resolved_body.note,
                telemetry=telem_payload,
            )
        except ApprovalNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ApprovalConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ApprovalPolicyError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/approvals/{approval_id}/deny", response_model=ApprovalDecisionResponse)
    def deny_request(
        approval_id: int,
        request: Request,
        body: ApprovalDecisionBody | None = Body(default=None),
    ) -> ApprovalDecisionResponse:
        action_gate: ActionGate = request.app.state.action_gate
        resolved_body = body or ApprovalDecisionBody()
        try:
            return action_gate.deny(
                approval_id,
                actor=resolved_body.resolved_actor,
                note=resolved_body.note,
            )
        except ApprovalNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ApprovalConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/api/audit")
    def get_audit(
        event_type: str | None = None,
        severity: str | None = None,
        source: str | None = None,
        search: str | None = None,
        limit: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        rows = query_audit_events(
            session,
            event_type=event_type,
            severity=severity,
            source=source,
            search=search,
            limit=limit,
            offset=offset,
        )
        items = [serialize_audit_log(r) for r in rows]
        return {
            "count": len(items),
            "items": items,
        }

    @router.get("/api/metrics/latency", response_model=LatencyMetricsOut)
    def get_latency_metrics(
        request: Request,
        source: SourceType | None = None,
        limit: int = Query(50, ge=1, le=500),
    ) -> LatencyMetricsOut:
        dispatcher: CommandDispatcher = request.app.state.command_dispatcher
        return dispatcher.get_latency_metrics(
            source=source.value if source is not None else None,
            limit=limit,
        )

    @router.post("/api/simulator/scenario", response_model=SimulatorScenarioResponse)
    def trigger_simulator_scenario(
        body: SimulatorScenarioRequest,
        request: Request,
    ) -> SimulatorScenarioResponse:
        pipeline: GridGuardMQTTPipeline = request.app.state.pipeline
        source_mgr: SourceManager = request.app.state.source_manager
        stream_mgr: StreamManager = request.app.state.stream_manager
        engine = request.app.state.engine

        sim_node = source_mgr.node_for_source("simulator")
        control_payload = {
            "scenario": body.scenario,
            "skip_warmup": True,
            "reset_relays": True,
        }
        published = pipeline.publish_sim_control(sim_node, control_payload)
        started_at = utc_now_iso()

        record_audit_safe(
            event_type="simulator_scenario_triggered",
            severity="info",
            source="simulator",
            node=sim_node,
            actor="operator",
            summary=f"Triggered simulator scenario '{body.scenario}' on {sim_node}",
            details={
                "scenario": body.scenario,
                "node": sim_node,
                "sim_control_published": published,
                "started_at": started_at,
            },
            stream_manager=stream_mgr,
            engine=engine,
        )
        return SimulatorScenarioResponse(
            scenario=body.scenario,
            source="simulator",
            node=sim_node,
            started_at=started_at,
            status="dispatched" if published else "queued",
            message=(
                f"Published sim_control for '{body.scenario}' to {sim_node}"
                if published
                else f"Scenario '{body.scenario}' logged (MQTT broker offline/disabled)"
            ),
        )

    @router.websocket("/ws/stream")
    async def ws_stream(websocket: WebSocket) -> None:
        stream_mgr: StreamManager = websocket.app.state.stream_manager
        source_mgr: SourceManager = websocket.app.state.source_manager
        pipeline: GridGuardMQTTPipeline = websocket.app.state.pipeline
        await websocket_stream_handler(
            websocket,
            stream_mgr,
            initial_data=source_mgr.get_state(),
            latest_snapshot=pipeline.get_latest_telemetry(),
        )

    @router.get("/api/stream")
    async def sse_stream(request: Request) -> StreamingResponse:
        stream_mgr: StreamManager = request.app.state.stream_manager
        source_mgr: SourceManager = request.app.state.source_manager
        pipeline: GridGuardMQTTPipeline = request.app.state.pipeline
        return StreamingResponse(
            sse_event_generator(
                request,
                stream_mgr,
                initial_data=source_mgr.get_state(),
                latest_snapshot=pipeline.get_latest_telemetry(),
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return router


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved_settings = settings or get_settings()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = configure_database(resolved_settings.database_url)
        init_db(engine)

        policy_engine = PolicyEngine(resolved_settings.policy_path)
        stream_manager = StreamManager()
        stream_manager.set_loop(asyncio.get_running_loop())

        detector_cfg = DetectorConfig(
            window_size=resolved_settings.anomaly_window_size,
            min_warmup_samples=resolved_settings.anomaly_min_samples,
            z_threshold=resolved_settings.anomaly_z_threshold,
        )
        anomaly_detector = RollingBaselineAnomalyDetector(detector_cfg)
        source_manager = SourceManager(
            default_source=resolved_settings.default_active_source,
            sim_node=resolved_settings.mqtt_sim_node,
            esp32_node=resolved_settings.mqtt_esp32_node,
            mqtt_site=resolved_settings.mqtt_site,
            engine=engine,
        )
        pipeline = GridGuardMQTTPipeline(
            settings=resolved_settings,
            policy_engine=policy_engine,
            anomaly_detector=anomaly_detector,
            source_manager=source_manager,
            stream_manager=stream_manager,
            engine=engine,
        )

        ai_agent = AIAgentOrchestrator(
            settings=resolved_settings,
            policy_engine=policy_engine,
            anomaly_detector=anomaly_detector,
            engine=engine,
        )
        incident_reporter = IncidentReporter(
            stream_manager=stream_manager,
            engine=engine,
            dedup_window_s=resolved_settings.incident_dedup_window_s,
        )
        recovery_verifier = RecoveryVerifier(
            policy_engine=policy_engine,
            stream_manager=stream_manager,
            engine=engine,
            incident_reporter=incident_reporter,
            verification_window_s=resolved_settings.recovery_window_s,
        )
        command_dispatcher = CommandDispatcher(
            pipeline=pipeline,
            policy_engine=policy_engine,
            stream_manager=stream_manager,
            engine=engine,
            ttl_ms=resolved_settings.command_ttl_ms,
            ack_timeout_s=resolved_settings.command_ack_timeout_s,
            max_retries=resolved_settings.command_max_retries,
            recovery_verifier=recovery_verifier,
        )
        action_gate = ActionGate(
            policy_engine=policy_engine,
            command_dispatcher=command_dispatcher,
            stream_manager=stream_manager,
            engine=engine,
            incident_reporter=incident_reporter,
            recovery_verifier=recovery_verifier,
        )

        app.state.settings = resolved_settings
        app.state.engine = engine
        app.state.policy_engine = policy_engine
        app.state.stream_manager = stream_manager
        app.state.anomaly_detector = anomaly_detector
        app.state.source_manager = source_manager
        app.state.pipeline = pipeline
        app.state.ai_agent = ai_agent
        app.state.incident_reporter = incident_reporter
        app.state.recovery_verifier = recovery_verifier
        app.state.command_dispatcher = command_dispatcher
        app.state.action_gate = action_gate
        app.state.latest_telemetry_payloads = {}
        app.state.start_time = time.monotonic()

        def _on_telemetry_hook(payload: TelemetryPayload, anomaly: AnomalyResult) -> None:
            app.state.latest_telemetry_payloads[payload.source.value] = payload
            recovery_verifier.evaluate_telemetry(payload, anomaly)

        def _on_ack_hook(ack: AckPayload) -> None:
            ack_result = command_dispatcher.handle_ack(ack)
            event_payload = ack.model_dump(mode="json")
            if ack_result is not None:
                event_payload.update(ack_result)
            stream_manager.publish_sync("command_ack", event_payload)

        def _on_anomaly_hook(
            anomaly: AnomalyResult,
            telemetry: TelemetryPayload | None,
        ) -> None:
            if not anomaly.detected:
                return
            if telemetry is not None:
                node = telemetry.node
                source = telemetry.source.value
                site = telemetry.site
            else:
                node = source_manager.active_node
                source = source_manager.active_source
                site = resolved_settings.mqtt_site

            diag = ai_agent.investigate(
                anomaly=anomaly,
                telemetry=telemetry,
                source=source,
                node=node,
            )
            record_audit_safe(
                event_type="ai_diagnosis",
                severity=anomaly.severity.value,
                source=source,
                node=node,
                actor="ai_agent",
                summary=(
                    f"AI diagnosis ({diag.mode}): {diag.diagnosis.value} "
                    f"(conf={diag.confidence:.2f}, action={diag.recommended_action})"
                ),
                details=diag.model_dump(mode="json"),
                stream_manager=stream_manager,
                engine=engine,
            )
            incident, _ = incident_reporter.create_or_update_incident(
                source=source,
                node=node,
                site=site,
                anomaly=anomaly,
                diagnosis_output=diag,
                telemetry=telemetry,
            )
            if diag.recommended_action != "none":
                action_gate.evaluate_and_gate(
                    source=source,
                    node=node,
                    action=diag.recommended_action,
                    target_load_id=diag.target_load_id,
                    reason=diag.reasoning,
                    diagnosis=diag.diagnosis,
                    confidence=diag.confidence,
                    telemetry=telemetry,
                    incident_id=incident.id,
                )

        pipeline.on_telemetry_hooks.append(_on_telemetry_hook)
        pipeline.on_ack_hooks.append(_on_ack_hook)
        pipeline.on_anomaly_hooks.append(_on_anomaly_hook)

        if resolved_settings.mqtt_enabled:
            pipeline.start()

        watchdog_task = asyncio.create_task(_watchdog_loop(app))
        maintenance_task = asyncio.create_task(_m4_maintenance_loop(app))
        record_audit_safe(
            event_type="system_startup",
            severity="info",
            source=source_manager.active_source,
            node=source_manager.active_node,
            actor="system",
            summary="GridGuard backend initialized",
            details={
                "mqtt_enabled": resolved_settings.mqtt_enabled,
                "mqtt_site": resolved_settings.mqtt_site,
                "active_source": source_manager.active_source,
                "llm_provider": resolved_settings.llm_provider,
            },
            stream_manager=stream_manager,
            engine=engine,
        )

        try:
            yield
        finally:
            maintenance_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await maintenance_task
            watchdog_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watchdog_task
            action_gate.shutdown()
            pipeline.stop()
            stream_manager.set_loop(None)
            engine.dispose()

    app = FastAPI(
        title="GridGuard Autonomous Load Governor API",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(build_core_router())
    return app


app = create_app()
