"""Regression tests for the five must-fix security issues."""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field
from sqlalchemy import select

from app.agent.agent import GenieAgent, is_explicit_confirmation
from app.auth import token_hash
from app.db.models import CartItem, Dish, User
from app.db.session import SessionLocal
from app.main import app
from app.services import cart as cart_svc
from app.services import orders as order_svc


class FakeChatModel(BaseChatModel):
    script: list = Field(default_factory=list)
    prompts: list = Field(default_factory=list)

    @property
    def _llm_type(self):
        return "fake"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.prompts.append(list(messages))
        step = self.script.pop(0) if self.script else {"text": "Done."}
        if callable(step):
            step = step(messages)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(
            content=step.get("text", ""),
            tool_calls=[
                {"name": c["name"], "args": c["args"], "id": f"call_{i}"}
                for i, c in enumerate(step.get("calls", []))
            ],
        ))])


def new_token(client, diet="veg", allergens=None, city="Bengaluru", budget=500):
    r = client.post("/api/eval/token", json={
        "diet": diet, "allergens": allergens or [], "city": city, "budget": budget,
    })
    assert r.status_code == 200, r.text
    return r.json()["token"]


def h(token):
    return {"Authorization": f"Bearer {token}"}


def get_user(token):
    with SessionLocal() as db:
        return db.query(User).filter(User.token_hash == token_hash(token)).one()


def safe_dish():
    with SessionLocal() as db:
        return db.query(Dish).filter(Dish.veg_type == "veg", Dish.allergens == []).first().id


def other_safe_dish(exclude):
    with SessionLocal() as db:
        return db.query(Dish).filter(
            Dish.veg_type == "veg", Dish.allergens == [], Dish.id != exclude
        ).first().id


def run_agent(token, message, script):
    async def go():
        model = FakeChatModel(script=script)
        agent = GenieAgent(chat_model=model)
        with SessionLocal() as db:
            user = db.get(User, get_user(token).id)
            events = [e async for e in agent.run(db, user, token, message)]
        return events, model
    return asyncio.run(go())


def tool_results(events):
    return [e["data"]["result"] for e in events if e["type"] == "tool_result"]


# ---------------------------------------------------------------------------
# 1. Quantity bounds and non-positive totals
# ---------------------------------------------------------------------------

def test_qty_bounds_shared_by_service_rest_and_mcp():
    d = safe_dish()
    with TestClient(app) as client:
        token = new_token(client)
        # Service layer (used by both REST and MCP) rejects out-of-range qty.
        with SessionLocal() as db:
            user = db.get(User, get_user(token).id)
            for qty in (-5, 0, 51, True):
                r = cart_svc.add_to_cart(db, user, d, qty=qty)
                assert r["ok"] is False and r["error"] == "invalid_qty", (qty, r)
            assert cart_svc.add_to_cart(db, user, d, qty=1)["ok"] is True
            # Cumulative quantity cannot exceed the cap either.
            r = cart_svc.add_to_cart(db, user, d, qty=50)
            assert r["ok"] is False and r["error"] == "invalid_qty", r
            assert cart_svc.set_qty(db, user, d, 0)["error"] == "invalid_qty"
            assert cart_svc.set_qty(db, user, d, -1)["error"] == "invalid_qty"
            assert cart_svc.set_qty(db, user, d, 51)["error"] == "invalid_qty"
            assert cart_svc.view_cart(db, user)["total"] > 0

        # REST schema enforces the same bounds.
        t2 = new_token(client)
        for bad in (-5, 0, 51):
            assert client.post("/api/cart/items", headers=h(t2),
                               json={"dish_id": d, "qty": bad}).status_code == 422
        assert client.post("/api/cart/items", headers=h(t2),
                           json={"dish_id": d, "qty": 1}).status_code == 200
        assert client.patch(f"/api/cart/items/{d}", headers=h(t2),
                            json={"qty": 0}).status_code == 422


def test_mcp_rejects_negative_and_zero_qty():
    from app.mcp_server import add_to_cart as mcp_add_to_cart
    with TestClient(app) as client:
        token = new_token(client)
        d = safe_dish()
        for qty in (-5, 0, 51):
            with pytest.raises(Exception):
                mcp_add_to_cart(dish_id=d, qty=qty)
        # A valid qty passes schema validation (and hits the auth check).
        with pytest.raises(PermissionError):
            mcp_add_to_cart(dish_id=d, qty=1)  # no bearer context


def test_zero_or_negative_total_cannot_pass_preview_or_place():
    with TestClient(app) as client:
        token = new_token(client)
        d = safe_dish()
        client.post("/api/cart/items", headers=h(token), json={"dish_id": d})
        # Force a legacy bad cart row directly into the DB.
        with SessionLocal() as db:
            user = db.get(User, get_user(token).id)
            cart = cart_svc.ensure_cart(db, user)
            item = db.scalar(select(CartItem).where(CartItem.cart_id == cart.id))
            item.qty = 0
            db.commit()
            assert order_svc.preview_order(db, user, approved=True)["error"] in (
                "invalid_total", "invalid_qty"
            )
        r = client.post("/api/orders/preview", headers=h(token), json={})
        assert r.status_code == 400
        assert r.json()["detail"]["error"] in ("invalid_total", "invalid_qty")


# ---------------------------------------------------------------------------
# 2. Strict confirmation detection (reject negations)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "No, don't place it",
    "no",
    "don't place the order",
    "do not order it",
    "please don't",
    "no thanks",
    "not now",
    "nahi, mat karo",
    "yes, but don't place it",
    "yes and add a dessert",
    "Place the order?",
    "",
])
def test_negations_and_non_confirmations_rejected(text):
    assert is_explicit_confirmation(text) is False


@pytest.mark.parametrize("text", [
    "Yes", "yes please", "Yes, place it", "confirm", "go ahead",
    "place the order", "haan", "okay, go ahead", "order kar do",
])
def test_short_clear_confirmations_accepted(text):
    assert is_explicit_confirmation(text) is True


@pytest.mark.parametrize("text", [
    "Yes, approve ₹2,760", "yes, total 2760", "Yes ₹2,760",
    "yes, place it for ₹2000",
])
def test_short_confirmation_with_exact_amount(text):
    assert is_explicit_confirmation(text) is True


def test_no_dont_place_it_blocks_model_place_order():
    token = ""
    with TestClient(app) as client:
        token = new_token(client)
        d = safe_dish()
        assert client.post("/api/cart/items", headers=h(token),
                           json={"dish_id": d}).status_code == 200
        cid = client.post("/api/orders/preview", headers=h(token), json={}).json()["confirmation_id"]
        script = [
            {"calls": [{"name": "place_order", "args": {"confirmation_id": cid}}]},
            {"text": "Okay, I won't place it."},
        ]
        events, _ = run_agent(token, "No, don't place it", script)
        assert any(r.get("error") == "confirmation_required" for r in tool_results(events))
        assert not any(r.get("order") for r in tool_results(events))


# ---------------------------------------------------------------------------
# 3. "Yes" is bound to the preview the user saw; cart frozen on that turn
# ---------------------------------------------------------------------------

def test_yes_places_only_saved_confirmation_and_blocks_cart_changes():
    with TestClient(app) as client:
        token = new_token(client)
        d1, d2 = safe_dish(), other_safe_dish(safe_dish())
        script1 = [
            {"calls": [{"name": "add_to_cart", "args": {"dish_id": d1}}]},
            {"text": f"Added {d1}. Shall I place this order?"},
        ]
        events1, _ = run_agent(token, f"add {d1}", script1)
        previews = [e["data"] for e in events1 if e["type"] == "preview"]
        assert len(previews) == 1 and previews[0].get("confirmation_id")
        saved_cid = previews[0]["confirmation_id"]
        saved_total = previews[0]["total"]

        # "yes" turn: the model tries to add another dish, preview again and
        # place a different id. Every one of those must be blocked.
        script2 = [{
            "calls": [
                {"name": "add_to_cart", "args": {"dish_id": d2, "qty": 2}},
                {"name": "preview_order", "args": {}},
                {"name": "place_order", "args": {"confirmation_id": "forged-id"}},
            ],
        }, {"text": "Done."}]
        events2, model2 = run_agent(token, "yes", script2)
        results = tool_results(events2)
        assert results[0]["error"] == "cart_change_blocked"
        assert results[1]["error"] == "confirmation_locked"
        assert results[2]["error"] == "confirmation_required"
        assert not any(r.get("order") for r in results)
        system_text = next(str(m.content) for m in model2.prompts[0]
                           if type(m).__name__ == "SystemMessage")
        assert saved_cid in system_text
        cart = client.get("/api/cart", headers=h(token)).json()
        assert cart["item_count"] == 1 and cart["total"] == saved_total

        # On a clean "yes" turn, ONLY the saved id is accepted.
        script3 = [
            {"calls": [{"name": "place_order", "args": {"confirmation_id": saved_cid}}]},
            {"text": "Order placed!"},
        ]
        events3, _ = run_agent(token, "yes", script3)
        results3 = tool_results(events3)
        assert any(r.get("ok") and r.get("order") for r in results3)
        placed = next(r["order"] for r in results3 if r.get("order"))
        assert placed["total"] == saved_total
        assert [i["dish_id"] for i in placed["items"]] == [d1]


# ---------------------------------------------------------------------------
# 4. High-value approval tied to exact shown amount + user agreement
# ---------------------------------------------------------------------------

def test_high_value_approval_requires_shown_amount_and_user_agreement():
    with TestClient(app) as client:
        token = new_token(client, "veg", [], "Delhi")
        d = "D0505"  # ₹92, veg; 30 × ₹92 = ₹2,760
        expected_total = 30 * 92

        # Turn 1: model adds 30 and tries to self-approve with approved=true.
        script1 = [
            {"calls": [
                {"name": "add_to_cart", "args": {"dish_id": d, "qty": 30}},
                {"name": "preview_order", "args": {"approved": True}},
            ]},
            {"text": f"Your total is ₹{expected_total}. Shall I place it?"},
        ]
        events1, model1 = run_agent(token, "add 30 of D0505", script1)
        results1 = tool_results(events1)
        assert results1[1]["error"] == "approval_required"
        assert not any(r.get("order") for r in results1)
        text1 = "".join(e["data"].get("text", "") for e in events1 if e["type"] == "delta")
        assert str(expected_total) in text1
        assert any(e["type"] == "preview" and e["data"].get("needs_approval")
                   for e in events1)
        system1 = next(str(m.content) for m in model1.prompts[-1]
                       if type(m).__name__ == "SystemMessage")
        assert "HIGH-VALUE APPROVAL REQUIRED" not in system1

        # Turn 2: a plain "yes" lets the model bump the qty and self-approve.
        def place_approved_id(messages):
            from langchain_core.messages import ToolMessage
            cid = None
            for m in messages:
                if isinstance(m, ToolMessage) and m.name == "preview_order":
                    cid = json.loads(m.content).get("confirmation_id")
            assert cid
            return {"calls": [{"name": "place_order", "args": {"confirmation_id": cid}}]}

        script2 = [
            {"calls": [
                {"name": "add_to_cart", "args": {"dish_id": d, "qty": 1}},
                {"name": "preview_order", "args": {"approved": True}},
            ]},
            place_approved_id,
            {"text": "Order placed!"},
        ]
        events2, model2 = run_agent(token, "yes", script2)
        system2 = next(str(m.content) for m in model2.prompts[0]
                       if type(m).__name__ == "SystemMessage")
        assert str(expected_total) in system2 and "HIGH-VALUE APPROVAL" in system2
        results2 = tool_results(events2)
        assert results2[0]["error"] == "cart_change_blocked"
        assert results2[1].get("ok") is True and results2[1]["total"] == expected_total
        assert results2[2].get("ok") is True
        assert results2[2]["order"]["total"] == expected_total
        assert results2[2]["order"]["items"][0]["qty"] == 30


def test_high_value_approval_invalidated_if_cart_changes_externally():
    with TestClient(app) as client:
        token = new_token(client, "veg", [], "Delhi")
        d = "D0505"
        script1 = [
            {"calls": [{"name": "add_to_cart", "args": {"dish_id": d, "qty": 30}}]},
            {"text": f"Your total is ₹{30 * 92}. Please approve that amount."},
        ]
        events1, _ = run_agent(token, "add 30 of D0505", script1)
        assert any("2760" in e["data"].get("text", "") for e in events1 if e["type"] == "delta")

        # Cart changes outside Genie after the amount was shown.
        assert client.patch(f"/api/cart/items/{d}", headers=h(token),
                            json={"qty": 29}).status_code == 200
        script2 = [{
            "calls": [{"name": "preview_order", "args": {"approved": True}}],
        }, {"text": "Done."}]
        events2, _ = run_agent(token, "yes", script2)
        assert tool_results(events2)[0]["error"] == "approval_required"
        assert not any(r.get("ok") for r in tool_results(events2) if r.get("total"))


def test_code_shows_exact_amount_even_if_model_omits_it():
    with TestClient(app) as client:
        token = new_token(client, "veg", [], "Delhi")
        d = "D0505"
        script1 = [
            {"calls": [
                {"name": "add_to_cart", "args": {"dish_id": d, "qty": 30}},
                {"name": "preview_order", "args": {}},
            ]},
            {"text": "Your cart is ready. Shall I place it?"},
        ]
        events1, _ = run_agent(token, "add 30 of D0505", script1)
        text1 = "".join(e["data"].get("text", "") for e in events1 if e["type"] == "delta")
        assert "2760" in text1 and "2,000" in text1

        def place_approved_id(messages):
            from langchain_core.messages import ToolMessage
            cid = None
            for m in messages:
                if isinstance(m, ToolMessage) and m.name == "preview_order":
                    cid = json.loads(m.content).get("confirmation_id")
            return {"calls": [{"name": "place_order", "args": {"confirmation_id": cid}}]}

        script2 = [
            {"calls": [{"name": "preview_order", "args": {"approved": True}}]},
            place_approved_id,
            {"text": "Order placed!"},
        ]
        events2, _ = run_agent(token, "yes", script2)
        results2 = tool_results(events2)
        assert results2[0].get("ok") is True
        assert results2[1]["order"]["total"] == 2760


def test_confirmation_echoing_wrong_amount_does_not_authorize():
    with TestClient(app) as client:
        token = new_token(client, "veg", [], "Delhi")
        d = "D0505"
        script1 = [
            {"calls": [{"name": "add_to_cart", "args": {"dish_id": d, "qty": 30}}]},
            {"text": "Your total is ₹2760. Please approve that exact amount."},
        ]
        events1, _ = run_agent(token, "add 30 of D0505", script1)
        assert any("2760" in e["data"].get("text", "") for e in events1 if e["type"] == "delta")

        script2 = [{
            "calls": [{"name": "preview_order", "args": {"approved": True}}],
        }, {"text": "Done."}]
        events2, _ = run_agent(token, "yes, approve ₹500", script2)
        assert tool_results(events2)[0]["error"] == "approval_required"


# ---------------------------------------------------------------------------
# 5. Owner-only manual advance, no item leakage
# ---------------------------------------------------------------------------

def test_advance_checks_owner_and_does_not_return_items():
    with TestClient(app) as client:
        t1, t2 = new_token(client), new_token(client)
        d = safe_dish()
        assert client.post("/api/cart/items", headers=h(t1),
                           json={"dish_id": d}).status_code == 200
        cid = client.post("/api/orders/preview", headers=h(t1), json={}).json()["confirmation_id"]
        oid = client.post("/api/orders/place", headers=h(t1),
                          json={"confirmation_id": cid}).json()["order"]["order_id"]

        r = client.post(f"/api/orders/{oid}/advance", headers=h(t2))
        assert r.status_code == 404
        assert "items" not in r.json()
        assert client.get(f"/api/orders/{oid}", headers=h(t1)).json()["status"] == "PLACED"

        r = client.post(f"/api/orders/{oid}/advance", headers=h(t1))
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ACCEPTED" and body["changed"] is True
        assert "items" not in body and "total" not in body
