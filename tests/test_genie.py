"""Phase 3: Genie agent over the real MCP tools (offline LLM double)."""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.agent.agent import GenieAgent
from app.agent.llm import LLMClient, LLMResponse
from app.agent.mcp_client import GenieMCPSession
from app.auth import token_hash
from app.db.models import Dish, User
from app.db.session import SessionLocal
from app.main import app


@pytest.fixture(autouse=True)
def fast_tracking(monkeypatch):
    monkeypatch.setenv("GENIE_TRACK_SECONDS", "1")


class FakeLLM(LLMClient):
    def __init__(self, script):
        self.script = list(script)
        self.prompts = []

    async def generate(self, contents, system_instruction, tools):
        self.prompts.append(system_instruction)
        step = self.script.pop(0) if self.script else {"text": "Done."}
        if callable(step):
            step = step(contents)
        return LLMResponse(
            text=step.get("text"),
            function_calls=step.get("calls", []),
            usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        )


def make_token(diet="veg", allergens=None, city="Bengaluru", budget=500):
    with TestClient(app) as client:
        r = client.post("/api/eval/token", json={
            "diet": diet, "allergens": allergens or [], "city": city, "budget": budget,
        })
        assert r.status_code == 200
        return r.json()["token"]


def get_user(token):
    with SessionLocal() as db:
        return db.query(User).filter(User.token_hash == token_hash(token)).one()


def safe_dish():
    with SessionLocal() as db:
        return db.query(Dish).filter(Dish.veg_type == "veg", Dish.allergens == []).first().id


def run_agent(token, message, script):
    async def go():
        llm = FakeLLM(script)
        agent = GenieAgent(llm)
        with SessionLocal() as db:
            user = db.get(User, get_user(token).id)
            events = [e async for e in agent.run(db, user, token, message)]
        return events, llm
    return asyncio.run(go())


def test_genie_mcp_session_in_process():
    token = make_token()
    async def go():
        async with GenieMCPSession(token) as session:
            tools = await session.list_tools()
            assert len(tools.tools) == 8
            cart = await session.call_tool("view_cart", {})
            assert cart.structuredContent["ok"] is True
    with TestClient(app):
        asyncio.run(go())


def test_agent_uses_mcp_tools_and_streams_trace():
    token = make_token("veg", ["peanut"])
    d = safe_dish()
    script = [
        {"calls": [{"name": "add_to_cart", "args": {"dish_id": d}}]},
        {"text": "Added to your cart. Shall I place this order?"},
    ]
    with TestClient(app):
        events, llm = run_agent(token, "add a safe veg dish", script)
    types = [e["type"] for e in events]
    assert "tool_call" in types and "tool_result" in types and "cart" in types
    assert "delta" in types and "done" in types
    assert not any(e["type"] == "error" for e in events)
    done = next(e["data"] for e in events if e["type"] == "done")
    assert done["tool_calls"] == 1
    assert done["usage"]["total_tokens"] == 30
    cart = next(e["data"] for e in events if e["type"] == "cart")
    assert cart["items"][0]["dish_id"] == d


def test_place_order_blocked_without_explicit_yes():
    token = make_token()
    d = safe_dish()
    script = [
        {"calls": [{"name": "add_to_cart", "args": {"dish_id": d}}]},
        {"calls": [{"name": "preview_order", "args": {}}]},
        {"calls": [{"name": "place_order", "args": {"confirmation_id": "from-tool"}}]},
        {"text": "I need your confirmation first."},
    ]
    with TestClient(app):
        events, _ = run_agent(token, "make it two", script)
    results = [e["data"]["result"] for e in events if e["type"] == "tool_result"]
    assert any(r.get("error") == "confirmation_required" for r in results)
    assert not any(e["type"] == "order_status" for e in events)
    assert "confirmation_required" in "\n".join(
        json.dumps(e["data"]) for e in events if e["type"] == "tool_result"
    )


def test_confirmed_order_goes_through_preview_and_place():
    token = make_token()
    d = safe_dish()
    script = [
        {"calls": [{"name": "add_to_cart", "args": {"dish_id": d, "qty": 2}}]},
        {"calls": [{"name": "preview_order", "args": {}}]},
        {"text": "Your cart is ready. Shall I place it?"},
    ]
    with TestClient(app):
        events1, _ = run_agent(token, "two of that dish", script)
    assert any(e["type"] == "preview" and e["data"].get("confirmation_id") for e in events1)

    def place_with_preview_id(contents):
        cid = None
        for c in contents:
            for p in c["parts"]:
                if "result" in p and p["result"]["name"] == "preview_order":
                    cid = p["result"]["data"].get("confirmation_id")
        assert cid
        return {"calls": [{"name": "place_order", "args": {"confirmation_id": cid}}]}

    script2 = [
        {"calls": [{"name": "preview_order", "args": {}}]},
        place_with_preview_id,
        {"text": "Order placed!"},
    ]
    with TestClient(app):
        events2, _ = run_agent(token, "yes", script2)
    results = [e["data"]["result"] for e in events2 if e["type"] == "tool_result"]
    assert any(r.get("ok") and r.get("order") for r in results)
    order_id = next(r["order"]["order_id"] for r in results if r.get("order"))
    from app.agent.agent import track_live_events
    async def live():
        with SessionLocal() as db:
            u = db.get(User, get_user(token).id)
            return [e async for e in track_live_events(db, u, order_id)]
    with TestClient(app):
        live_events = asyncio.run(live())
    assert live_events and live_events[0]["type"] == "order_status"
    assert live_events[0]["data"]["order_id"] == order_id


def test_cancel_before_out_for_delivery_and_order_stream():
    token = make_token()
    with TestClient(app) as client:
        h = {"Authorization": f"Bearer {token}"}
        d = safe_dish()
        assert client.post("/api/cart/items", headers=h, json={"dish_id": d}).status_code == 200
        cid = client.post("/api/orders/preview", headers=h, json={}).json()["confirmation_id"]
        oid = client.post("/api/orders/place", headers=h,
                          json={"confirmation_id": cid}).json()["order"]["order_id"]
        assert client.get(f"/api/orders/{oid}/stream", headers=h).status_code == 200

        # Cancel works in PLACED / ACCEPTED / PREPARING.
        r = client.post(f"/api/orders/{oid}/cancel", headers=h)
        assert r.status_code == 200
        assert r.json()["status"] == "CANCELLED"

        # Once cancelled (or out for delivery), cancellation is refused.
        r = client.post(f"/api/orders/{oid}/cancel", headers=h)
        assert r.status_code == 400
        assert r.json()["detail"]["error"] == "too_late_to_cancel"


def test_sse_chat_endpoint(monkeypatch):
    token = make_token()
    d = safe_dish()
    monkeypatch.setattr("app.api.chat.GenieAgent", lambda: GenieAgent(FakeLLM([
        {"calls": [{"name": "add_to_cart", "args": {"dish_id": d}}]},
        {"text": "Added! Shall I place this order?"},
    ])))
    with TestClient(app) as client:
        r = client.post("/api/chat/stream",
                        headers={"Authorization": f"Bearer {token}"},
                        json={"message": "add something veg"})
        assert r.status_code == 200
        assert "text/event-stream" in r.headers["content-type"]
        events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    assert any(e["type"] == "tool_call" for e in events)
    assert any(e["type"] == "cart" for e in events)
    assert any("Shall I place" in (e["data"].get("text") or "") for e in events if e["type"] == "delta")
