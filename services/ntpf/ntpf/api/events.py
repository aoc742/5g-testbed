"""Nntpf_EventExposure router (/nntpf-events/v1) — Webhooks, WebSocket & SSE."""

from __future__ import annotations

import asyncio
from typing import AsyncGenerator

from fastapi import APIRouter, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse

from ..models import EventSubscription, EventSubscriptionCreate, TopologyEvent, utc_now
from ..store import TopologyPositionStore

router = APIRouter(prefix="/nntpf-events/v1", tags=["Nntpf_EventExposure"])


def _store(request: Request) -> TopologyPositionStore:
    return request.app.state.store


@router.get("/subscriptions", response_model=list[EventSubscription])
def list_subscriptions(request: Request) -> list[EventSubscription]:
    return list(_store(request).subscriptions.values())


@router.post("/subscriptions", response_model=EventSubscription, status_code=201)
def create_subscription(
    body: EventSubscriptionCreate, request: Request, response: Response
) -> EventSubscription:
    sub = _store(request).create_subscription(body)
    base = str(request.base_url).rstrip("/")
    response.headers["Location"] = f"{base}/nntpf-events/v1/subscriptions/{sub.subscription_id}"
    return sub


@router.delete("/subscriptions/{subscription_id}")
def delete_subscription(subscription_id: str, request: Request) -> dict[str, bool]:
    if not _store(request).delete_subscription(subscription_id):
        raise HTTPException(
            status_code=404, detail=f"Subscription '{subscription_id}' not found"
        )
    return {"deleted": True}


@router.get("/history", response_model=list[TopologyEvent])
def get_event_history(
    request: Request, limit: int = Query(100, ge=1, le=500)
) -> list[TopologyEvent]:
    return _store(request).get_event_history(limit=limit)


@router.websocket("/stream")
async def websocket_event_stream(websocket: WebSocket) -> None:
    """Real-time Nntpf_EventExposure WebSocket stream (initial SNAPSHOT + live deltas)."""
    await websocket.accept()
    store: TopologyPositionStore = websocket.app.state.store
    queue = store.register_stream()
    try:
        # Send immediate initial snapshot event
        snap = store.snapshot()
        init_ev = TopologyEvent(
            event_id=f"snap-{snap.revision}",
            revision=snap.revision,
            timestamp=utc_now(),
            event_type="SNAPSHOT",
            summary=f"Initial topology snapshot (rev {snap.revision})",
            payload=snap.model_dump(mode="json"),
        )
        await websocket.send_text(init_ev.model_dump_json())

        async def _recv_keepalive() -> None:
            while True:
                msg = await websocket.receive_text()
                if msg.strip().lower() == "ping":
                    await websocket.send_text('{"event_type":"PONG"}')

        recv_task = asyncio.create_task(_recv_keepalive())
        try:
            while True:
                ev = await queue.get()
                await websocket.send_text(ev.model_dump_json())
        finally:
            recv_task.cancel()
            try:
                await recv_task
            except BaseException:  # noqa: BLE001
                pass
    except WebSocketDisconnect:
        pass
    finally:
        store.unregister_stream(queue)


@router.get("/sse")
async def sse_event_stream(request: Request) -> StreamingResponse:
    """Server-Sent Events stream for lightweight HTTP/1.1 or curl consumers."""
    store = _store(request)
    queue = store.register_stream()

    async def _gen() -> AsyncGenerator[str, None]:
        try:
            snap = store.snapshot()
            init_ev = TopologyEvent(
                event_id=f"snap-{snap.revision}",
                revision=snap.revision,
                timestamp=utc_now(),
                event_type="SNAPSHOT",
                summary=f"Initial snapshot (rev {snap.revision})",
                payload=snap.model_dump(mode="json"),
            )
            yield f"event: SNAPSHOT\ndata: {init_ev.model_dump_json()}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"event: {ev.event_type}\ndata: {ev.model_dump_json()}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            store.unregister_stream(queue)

    return StreamingResponse(_gen(), media_type="text/event-stream")
