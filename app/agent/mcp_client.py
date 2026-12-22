"""In-process MCP client used by Genie.

Genie connects to the exact same /mcp Streamable HTTP endpoint as Claude or
Cursor, using the user's bearer token and an ASGI transport (no extra port).
"""
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

_ASGI_APP = None


def set_asgi_app(app) -> None:
    global _ASGI_APP
    _ASGI_APP = app


def _factory(headers=None, timeout=None, auth=None) -> httpx.AsyncClient:
    if _ASGI_APP is None:
        raise RuntimeError("ASGI app not registered with app.agent.mcp_client")
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_ASGI_APP),
        base_url="http://127.0.0.1:8000",
        headers=headers,
        timeout=timeout or httpx.Timeout(30),
        auth=auth,
        follow_redirects=True,
    )


class GenieMCPSession:
    """Async context manager yielding an authenticated MCP ClientSession."""

    def __init__(self, token: str):
        self.token = token
        self._cm = None
        self._session_cm = None

    async def __aenter__(self) -> ClientSession:
        self._cm = streamablehttp_client(
            "http://127.0.0.1:8000/mcp",
            headers={"Authorization": f"Bearer {self.token}"},
            httpx_client_factory=_factory,
        )
        read, write, _ = await self._cm.__aenter__()
        self._session_cm = ClientSession(read, write)
        session = await self._session_cm.__aenter__()
        await session.initialize()
        return session

    async def __aexit__(self, exc_type, exc, tb):
        if self._session_cm is not None:
            await self._session_cm.__aexit__(exc_type, exc, tb)
        if self._cm is not None:
            await self._cm.__aexit__(exc_type, exc, tb)
