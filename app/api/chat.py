"""Streaming chat endpoint (SSE) with tool trace and live order updates."""
import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.agent import memory
from app.agent.agent import GenieAgent, track_live_events
from app.auth import get_current_user, get_db
from app.db.models import Order, User
from app.db.session import SessionLocal

router = APIRouter()


class ChatIn(BaseModel):
    message: str


def _raw_token(request: Request) -> str:
    return request.headers["authorization"].split(None, 1)[1].strip()


def explain_error(exc: BaseException, depth: int = 0) -> str:
    """Unwrap anyio ExceptionGroups so the real failure is visible in chat."""
    if depth > 4:
        return str(exc)
    parts = [f"{type(exc).__name__}: {exc}"]
    for sub in getattr(exc, "exceptions", ()) or ():
        parts.append("  ↳ " + explain_error(sub, depth + 1))
    cause = exc.__cause__ or exc.__context__
    if cause is not None and cause is not exc:
        parts.append("  caused by " + explain_error(cause, depth + 1))
    return "\n".join(parts)


@router.post("/api/chat/stream")
async def chat_stream(
    body: ChatIn,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    token = _raw_token(request)
    user_id = user.id
    queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue()

    # Run the whole agent (including the MCP client's anyio task group) inside
    # a single dedicated task. StreamingResponse runs its generator in a
    # different task group, which would otherwise break cancel-scope pairing
    # when streamablehttp_client exits.
    async def producer():
        with SessionLocal() as stream_db:
            try:
                agent = GenieAgent()
                stream_user = stream_db.get(User, user_id)
                async for event in agent.run(stream_db, stream_user, token, body.message):
                    await queue.put(("event", event))
            except BaseException as exc:
                await queue.put(("error", explain_error(exc)))
            finally:
                await queue.put(("end", None))

    task = asyncio.create_task(producer())

    async def events():
        try:
            while True:
                kind, payload = await queue.get()
                if kind == "end":
                    break
                if kind == "event":
                    yield f"data: {json.dumps(payload)}\n\n"
                else:
                    yield f"data: {json.dumps({'type': 'error', 'data': {'message': payload}})}\n\n"
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/api/orders/{order_id}/stream")
async def order_stream(
    order_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Live order-status SSE channel, independent of chat so input stays enabled."""
    order = db.get(Order, order_id)
    if order is None or order.user_id != user.id:
        raise HTTPException(status_code=404, detail="order not found")
    user_id = user.id

    async def events():
        with SessionLocal() as stream_db:
            stream_user = stream_db.get(User, user_id)
            async for event in track_live_events(stream_db, stream_user, order_id):
                yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/api/chat/history")
def history(user: User = Depends(get_current_user)):
    return {"messages": memory.get_history(user.id)}


@router.delete("/api/chat/history")
def clear_history(user: User = Depends(get_current_user)):
    memory.clear_history(user.id)
    return {"ok": True}
