from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from typing import Any

from fastapi import Request, WebSocket, WebSocketDisconnect


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def utc_now_epoch_ms() -> int:
    return int(datetime.now(timezone.utc).timestamp() * 1000)


class StreamManager:
    """Thread-safe event hub bridging background MQTT threads to FastAPI asyncio consumers."""

    def __init__(self, max_queue_size: int = 200) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._lock = threading.Lock()
        self._max_queue_size = max_queue_size

    def set_loop(self, loop: asyncio.AbstractEventLoop | None) -> None:
        with self._lock:
            self._loop = loop

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def subscribe(self, maxsize: int | None = None) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(
            maxsize=maxsize or self._max_queue_size
        )
        with self._lock:
            self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers.discard(queue)

    @staticmethod
    def _enqueue(queue: asyncio.Queue[dict[str, Any]], envelope: dict[str, Any]) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(envelope)
        except asyncio.QueueFull:
            pass

    def _dispatch_to_subscribers(self, envelope: dict[str, Any]) -> None:
        with self._lock:
            subscribers = list(self._subscribers)
        for queue in subscribers:
            self._enqueue(queue, envelope)

    def publish_sync(self, event_type: str, data: dict[str, Any]) -> dict[str, Any]:
        envelope: dict[str, Any] = {
            "type": event_type,
            "ts": utc_now_iso(),
            "data": data,
        }
        with self._lock:
            loop = self._loop
            has_subscribers = bool(self._subscribers)

        if not has_subscribers:
            return envelope

        if loop is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None

        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._dispatch_to_subscribers, envelope)
            except RuntimeError:
                pass
        return envelope

    async def publish(self, event_type: str, data: dict[str, Any]) -> dict[str, Any]:
        envelope: dict[str, Any] = {
            "type": event_type,
            "ts": utc_now_iso(),
            "data": data,
        }
        self._dispatch_to_subscribers(envelope)
        return envelope


async def websocket_stream_handler(
    websocket: WebSocket,
    stream_manager: StreamManager,
    initial_data: dict[str, Any] | None = None,
    latest_snapshot: dict[str, Any] | None = None,
    heartbeat_s: float = 15.0,
) -> None:
    await websocket.accept()
    queue = stream_manager.subscribe()
    try:
        await websocket.send_json(
            {
                "type": "connected",
                "ts": utc_now_iso(),
                "data": initial_data or {},
            }
        )
        if latest_snapshot is not None:
            await websocket.send_json(
                {
                    "type": "telemetry",
                    "ts": utc_now_iso(),
                    "data": latest_snapshot,
                }
            )

        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=heartbeat_s)
                await websocket.send_json(event)
            except asyncio.TimeoutError:
                await websocket.send_json(
                    {
                        "type": "heartbeat",
                        "ts": utc_now_iso(),
                        "data": {},
                    }
                )
    except WebSocketDisconnect:
        pass
    finally:
        stream_manager.unsubscribe(queue)


async def sse_event_generator(
    request: Request,
    stream_manager: StreamManager,
    initial_data: dict[str, Any] | None = None,
    latest_snapshot: dict[str, Any] | None = None,
    heartbeat_s: float = 15.0,
) -> AsyncIterator[str]:
    queue = stream_manager.subscribe()
    try:
        connected_payload = json.dumps(
            {
                "type": "connected",
                "ts": utc_now_iso(),
                "data": initial_data or {},
            },
            allow_nan=False,
        )
        yield f"event: connected\ndata: {connected_payload}\n\n"

        if latest_snapshot is not None:
            snap_payload = json.dumps(
                {
                    "type": "telemetry",
                    "ts": utc_now_iso(),
                    "data": latest_snapshot,
                },
                allow_nan=False,
            )
            yield f"event: telemetry\ndata: {snap_payload}\n\n"

        while True:
            if await request.is_disconnected():
                break
            try:
                event = await asyncio.wait_for(queue.get(), timeout=heartbeat_s)
                payload = json.dumps(event, allow_nan=False)
                yield f"event: {event.get('type', 'message')}\ndata: {payload}\n\n"
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"
    finally:
        stream_manager.unsubscribe(queue)
