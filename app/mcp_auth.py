"""Per-request bearer authentication for the mounted MCP app.

The raw token never leaves this module: only the resolved user id is placed in
a ContextVar so the tools can bind every cart/order to that user.
"""
import json
from contextvars import ContextVar

from sqlalchemy import select

from app.auth import token_hash
from app.db.models import User
from app.db.session import SessionLocal

CURRENT_USER_ID: ContextVar[int | None] = ContextVar("twiggy_current_user_id", default=None)


class MCPAuthMiddleware:
    """Pure ASGI middleware wrapping the Streamable HTTP app."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        raw = headers.get(b"authorization", b"").decode("latin-1")
        if not raw.lower().startswith("bearer "):
            await self._deny(send, "Missing bearer token")
            return
        token = raw.split(None, 1)[1].strip()
        with SessionLocal() as db:
            user = db.scalar(select(User).where(User.token_hash == token_hash(token)))
            if user is None:
                await self._deny(send, "Invalid bearer token")
                return
            user_id = user.id
        CURRENT_USER_ID.set(user_id)
        await self.app(scope, receive, send)

    @staticmethod
    async def _deny(send, message: str) -> None:
        body = json.dumps({"error": message}).encode()
        await send({
            "type": "http.response.start",
            "status": 401,
            "headers": [(b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode())],
        })
        await send({"type": "http.response.body", "body": body})
