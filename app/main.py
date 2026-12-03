from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from sqlalchemy import text
from sqlmodel import Session, select

from app.anomaly_detector import DetectorConfig, RollingBaselineAnomalyDetector
from app.audit import query_audit_events, record_audit_safe, serialize_audit_log
from app.config import Settings, get_settings
from app.database import configure_database, get_session, init_db
from app.models import LoadState, TelemetryRecord
from app.mqtt_client import GridGuardMQTTPipeline, SourceManager
from app.policy_engine import PolicyEngine
from app.schemas import SourceStateResponse, SourceSwitchRequest, SourceType
from app.stream import (
    StreamManager,
    sse_event_generator,
    utc_now_iso,
    websocket_stream_handler,
)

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

    @router.get("/api/audit")
    def get_audit(
        event_type: str | None = None,
        severity: str | None = None,
        source: str | None = None,
        limit: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        rows = query_audit_events(
            session,
            event_type=event_type,
            severity=severity,
            source=source,
            limit=limit,
            offset=offset,
        )
        items = [serialize_audit_log(r) for r in rows]
        return {
            "count": len(items),
            "items": items,
        }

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

        app.state.settings = resolved_settings
        app.state.engine = engine
        app.state.policy_engine = policy_engine
        app.state.stream_manager = stream_manager
        app.state.anomaly_detector = anomaly_detector
        app.state.source_manager = source_manager
        app.state.pipeline = pipeline
        app.state.start_time = time.monotonic()

        if resolved_settings.mqtt_enabled:
            pipeline.start()

        watchdog_task = asyncio.create_task(_watchdog_loop(app))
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
            },
            stream_manager=stream_manager,
            engine=engine,
        )

        try:
            yield
        finally:
            watchdog_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watchdog_task
            pipeline.stop()
            stream_manager.set_loop(None)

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
