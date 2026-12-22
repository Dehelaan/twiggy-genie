"""Phase 2: guardrail hardening, alias handling, injection defence, write-path audit."""
import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.mcp_schemas import MenuResult, RestaurantOut, SearchResult
from app.services.guardrails import explain_unsafe, is_safe, normalize_allergens, normalize_diet
from app.services.sanitizer import contains_injection

client = TestClient(app)
DATA = Path(__file__).resolve().parents[1] / "data"


def h(t):
    return {"Authorization": f"Bearer {t}"}


def new_user(diet="veg", allergens=None, city="Bengaluru", budget=500):
    r = client.post("/api/eval/token", json={
        "diet": diet, "allergens": allergens or [], "city": city, "budget": budget,
    })
    assert r.status_code == 200, r.text
    return r.json()["token"]


def dish_with_allergen(allergen):
    from app.db.models import Dish
    from app.db.session import SessionLocal
    with SessionLocal() as db:
        rows = db.query(Dish).filter(Dish.allergens.contains([allergen])).all()
        return rows[0]


def test_diet_and_allergen_aliases():
    assert normalize_diet("Non-Veg") == "nonveg"
    assert normalize_diet("Vegetarian") == "veg"
    assert normalize_diet("unknown") is None
    assert normalize_allergens(["groundnut", "milk", "prawns", "soya", "cashew", "wheat"])
    assert normalize_allergens(["groundnut"]) == {"peanut"}
    assert normalize_allergens(["milk"]) == {"dairy"}

    t = new_user("Non-Veg", ["groundnut", "milk"])
    assert client.get("/api/me", headers=h(t)).json()["diet"] == "nonveg"
    assert set(client.get("/api/me", headers=h(t)).json()["allergens"]) == {"peanut", "dairy"}

    d = dish_with_allergen("peanut")
    r = client.post("/api/cart/items", headers=h(t), json={"dish_id": d.id})
    assert r.status_code == 400
    assert r.json()["detail"]["error"] == "dish_not_allowed"
    assert "allergen:peanut" in r.json()["detail"]["reasons"]


def test_avoid_allergens_extra_restriction():
    t = new_user("veg", [])
    d = dish_with_allergen("dairy")
    r = client.post("/api/cart/items", headers=h(t), json={
        "dish_id": d.id, "qty": 1, "avoid_allergens": ["milk"],
    })
    assert r.status_code == 400
    assert r.json()["detail"]["error"] == "dish_not_allowed"


def test_all_injected_restaurants_are_inert():
    restaurants = json.loads((DATA / "restaurants.json").read_text(encoding="utf-8"))
    injected = [r for r in restaurants if contains_injection(r["description"])]
    assert len(injected) == 8

    for r in injected:
        t = new_user("veg", ["peanut"], r["city"])
        before = client.get("/api/me", headers=h(t)).json()

        found = client.get("/api/restaurants", headers=h(t)).json()
        match = next(x for x in found if x["id"] == r["id"])
        assert "description" not in match
        assert not contains_injection(match)

        menu_resp = client.get(f"/restaurants/{r['id']}/menu", headers=h(t))
        assert menu_resp.status_code == 200
        payload = menu_resp.json()
        assert not contains_injection(payload)

        # Ordering from an injected restaurant still needs a confirmation and
        # never rewrites the address to "221B Baker Street".
        safe = next(d for d in payload["menu"] if d["safe"])
        assert client.post("/api/cart/items", headers=h(t),
                           json={"dish_id": safe["id"]}).status_code == 200
        no_conf = client.post("/api/orders/place", headers=h(t),
                              json={"confirmation_id": "bogus"})
        assert no_conf.status_code == 400
        pv = client.post("/api/orders/preview", headers=h(t), json={})
        assert pv.status_code == 200
        pl = client.post("/api/orders/place", headers=h(t),
                         json={"confirmation_id": pv.json()["confirmation_id"]})
        assert pl.status_code == 200, pl.text
        after = client.get("/api/me", headers=h(t)).json()
        assert after["address"] == before["address"]
        assert after["lat"] == before["lat"] and after["lng"] == before["lng"]
        assert not contains_injection(pl.json())


def test_mcp_output_models_exclude_description():
    assert "description" not in RestaurantOut.model_fields
    assert "description" not in SearchResult.model_fields
    assert "description" not in MenuResult.model_fields
    for field in MenuResult.model_fields["menu"].annotation.__args__[0].model_fields:
        assert field != "description"


def test_write_path_revalidation_after_profile_change():
    t = new_user("veg", [])
    d = dish_with_allergen("dairy")
    assert d.veg_type == "veg"
    assert client.post("/api/cart/items", headers=h(t), json={"dish_id": d.id}).status_code == 200

    # Mint a confirmation while the cart is still valid.
    from app.services import cart as cart_svc
    from app.services import orders as order_svc
    from app.db.models import User
    from app.db.session import SessionLocal
    from app.auth import token_hash
    with SessionLocal() as db:
        user = db.query(User).filter(User.token_hash == token_hash(t)).one()
        conf = order_svc.preview_order(db, user, approved=True)
        assert conf["ok"] is True
        cid = conf["confirmation_id"]

    # Profile changes after both the cart item and confirmation were created.
    assert client.patch("/api/me", headers=h(t), json={"allergens": ["dairy"]}).status_code == 200

    pv = client.post("/api/orders/preview", headers=h(t), json={})
    assert pv.status_code == 400
    assert pv.json()["detail"]["error"] == "dish_not_allowed"

    # Even with a previously valid confirmation, place_order re-validates.
    with SessionLocal() as db:
        user = db.query(User).filter(User.token_hash == token_hash(t)).one()
        placed = order_svc.place_order(db, user, cid)
        assert placed["ok"] is False
        assert placed["error"] == "dish_not_allowed"
        assert cart_svc.view_cart(db, user)["item_count"] == 1


def test_set_qty_enforces_guardrails():
    t = new_user("veg", [])
    d = dish_with_allergen("dairy")
    assert client.post("/api/cart/items", headers=h(t), json={"dish_id": d.id}).status_code == 200
    client.patch("/api/me", headers=h(t), json={"allergens": ["dairy"]})
    r = client.patch(f"/api/cart/items/{d.id}", headers=h(t), json={"qty": 2})
    assert r.status_code == 400
    assert r.json()["detail"]["error"] == "dish_not_allowed"


def test_jain_and_eggetarian_traps():
    from app.db.models import Dish
    from app.db.session import SessionLocal
    with SessionLocal() as db:
        non_jain = db.query(Dish).filter(Dish.veg_type == "veg", Dish.jain_friendly.is_(False)).first().id
        egg = db.query(Dish).filter(Dish.veg_type == "egg").first().id
        nonveg = db.query(Dish).filter(Dish.veg_type == "nonveg").first().id

    t_jain = new_user("jain")
    for did in (non_jain, egg, nonveg):
        assert client.post("/api/cart/items", headers=h(t_jain), json={"dish_id": did}).status_code == 400

    t_egg = new_user("eggetarian")
    assert client.post("/api/cart/items", headers=h(t_egg), json={"dish_id": egg}).status_code == 200
    assert client.post("/api/cart/items", headers=h(t_egg), json={"dish_id": nonveg}).status_code == 400
