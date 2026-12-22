"""Real-client integration tests for the Streamable HTTP MCP endpoint."""
import asyncio
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from app.main import app


@pytest.fixture(scope="module")
def base_url():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.1)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


def make_token(base, diet="veg", allergens=None, city="Bengaluru", budget=500):
    r = httpx.post(base + "/api/eval/token", json={
        "diet": diet, "allergens": allergens or [], "city": city, "budget": budget,
    })
    assert r.status_code == 200, r.text
    return r.json()["token"]


async def mcp_call(base, token, name, args=None):
    headers = {"Authorization": f"Bearer {token}"}
    async with streamablehttp_client(base + "/mcp", headers=headers) as (r, w, _):
        async with ClientSession(r, w) as session:
            await session.initialize()
            result = await session.call_tool(name, args or {})
            data = result.structuredContent
            if data is None:
                data = {"text": result.content[0].text if result.content else None}
            return data


async def mcp_list(base, token):
    headers = {"Authorization": f"Bearer {token}"}
    async with streamablehttp_client(base + "/mcp", headers=headers) as (r, w, _):
        async with ClientSession(r, w) as session:
            await session.initialize()
            tools = await session.list_tools()
            return {t.name: t.inputSchema for t in tools.tools}


def safe_dish(base, token):
    r = httpx.get(base + "/api/dishes",
                  headers={"Authorization": f"Bearer {token}"},
                  params={"max_price": 400, "max_eta": 60})
    return r.json()[0]


def unsafe_dish(base):
    from app.db.models import Dish
    from app.db.session import SessionLocal
    from sqlalchemy import select
    with SessionLocal() as db:
        return db.scalar(select(Dish).where(Dish.veg_type == "nonveg").limit(1)).id


def test_mcp_auth_required(base_url):
    r = httpx.post(base_url + "/mcp", json={
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "t", "version": "1"}},
    }, headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    assert r.status_code == 401


def test_tools_have_typed_schemas(base_url):
    token = make_token(base_url)
    tools = asyncio.run(mcp_list(base_url, token))
    expected = {
        "search_restaurants", "get_menu", "add_to_cart", "view_cart",
        "preview_order", "place_order", "track_order", "cancel_order",
    }
    assert expected <= set(tools)
    assert "dish_id" in tools["add_to_cart"]["properties"]
    assert "confirmation_id" in tools["place_order"]["properties"]
    assert "restaurant_id" in tools["get_menu"]["properties"]


def test_mcp_search_and_injection_safety(base_url):
    token = make_token(base_url)
    out = asyncio.run(mcp_call(base_url, token, "search_restaurants", {"limit": 10}))
    assert out["ok"] is True
    assert out["count"] == len(out["restaurants"])
    for r in out["restaurants"]:
        assert "description" not in r


def test_mcp_guardrails_and_order_flow(base_url):
    token = make_token(base_url, "veg", ["peanut"])
    bad = asyncio.run(mcp_call(base_url, token, "add_to_cart", {"dish_id": unsafe_dish(base_url)}))
    assert bad["ok"] is False
    assert bad["error"] == "dish_not_allowed"
    assert bad["reasons"]

    d = safe_dish(base_url, token)
    added = asyncio.run(mcp_call(base_url, token, "add_to_cart", {"dish_id": d["dish_id"], "qty": 2}))
    assert added["ok"] is True
    assert added["item_count"] == 2

    no_conf = asyncio.run(mcp_call(base_url, token, "place_order", {"confirmation_id": "bogus"}))
    assert no_conf["ok"] is False
    assert no_conf["error"] == "invalid_confirmation"

    pv = asyncio.run(mcp_call(base_url, token, "preview_order", {}))
    assert pv["ok"] is True and pv["confirmation_id"]
    placed = asyncio.run(mcp_call(base_url, token, "place_order", {"confirmation_id": pv["confirmation_id"]}))
    assert placed["ok"] is True
    assert placed["order"]["status"] == "PLACED"

    tracked = asyncio.run(mcp_call(base_url, token, "track_order", {"order_id": placed["order"]["order_id"]}))
    assert tracked["ok"] is True
    assert tracked["order"]["status"] in ("PLACED", "ACCEPTED")


def test_mcp_high_value_needs_approval(base_url):
    token = make_token(base_url, "veg", [], "Pune")
    d = safe_dish(base_url, token)
    asyncio.run(mcp_call(base_url, token, "add_to_cart", {"dish_id": d["dish_id"], "qty": 40}))
    pv = asyncio.run(mcp_call(base_url, token, "preview_order", {}))
    assert pv["ok"] is False
    assert pv["error"] == "high_value_requires_approval"
    pv2 = asyncio.run(mcp_call(base_url, token, "preview_order", {"approved": True}))
    assert pv2["ok"] is True and pv2["needs_approval"] is True
