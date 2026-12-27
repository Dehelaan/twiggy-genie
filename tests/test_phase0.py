"""End-to-end smoke tests for Phase 0 (auth, search, cart, orders)."""
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def token(diet="veg", allergens=None, city="Bengaluru", budget=500):
    r = client.post("/api/eval/token", json={
        "diet": diet,
        "allergens": allergens or [],
        "city": city,
        "budget": budget,
    })
    assert r.status_code == 200, r.text
    return r.json()["token"]


def auth(t):
    return {"Authorization": f"Bearer {t}"}


def safe_dish(t, city="Bengaluru"):
    r = client.get("/api/dishes", headers=auth(t), params={"max_price": 400, "max_eta": 60})
    assert r.status_code == 200
    return r.json()[0]


def unsafe_dish(t):
    """A non-veg dish that a veg user must never be able to add."""
    r = client.get("/dishes", params={"city": "Bengaluru", "diet": "nonveg"})
    return next(d for d in r.json() if d["veg_type"] == "nonveg")


def test_eval_token_and_profile():
    t = token("jain", ["peanut"], "Mumbai", 450)
    r = client.get("/api/me", headers=auth(t))
    assert r.status_code == 200
    p = r.json()
    assert p["diet"] == "jain"
    assert p["allergens"] == ["peanut"]
    assert p["city"] == "Mumbai"
    assert p["budget"] == 450
    assert p["lat"] is not None and p["lng"] is not None


def test_invalid_token_rejected():
    r = client.get("/api/me", headers=auth("not-a-real-token"))
    assert r.status_code == 401


def test_search_filters_and_no_description():
    t = token("veg", ["peanut"])
    r = client.get("/restaurants", params={"city": "Bengaluru", "min_rating": 4.0, "max_eta": 60})
    assert r.status_code == 200
    for item in r.json():
        assert item["rating"] >= 4.0
        assert item["eta_minutes"] <= 60
        assert "description" not in item  # injected text never reaches an agent
    r = client.get("/api/dishes", headers=auth(t), params={"max_price": 200, "min_spice": 3})
    for d in r.json():
        assert d["price"] <= 200
        assert d["spice_level"] >= 3
        assert "peanut" not in d["allergens"]


def test_menu_has_safety_flags():
    t = token("veg", ["peanut"])
    r = client.get("/restaurants/R001/menu", headers=auth(t))
    assert r.status_code == 200
    menu = r.json()["menu"]
    assert menu
    assert all("safe" in d and "unsafe_reasons" in d for d in menu)
    assert all("description" not in d for d in menu)


def test_add_cart_guardrails_and_confirmation_flow():
    t = token("veg", ["peanut"])
    good = safe_dish(t)
    bad = unsafe_dish(t)

    r = client.post("/api/cart/items", headers=auth(t), json={"dish_id": bad["dish_id"], "qty": 1})
    assert r.status_code == 400
    assert r.json()["detail"]["error"] == "dish_not_allowed"

    r = client.post("/api/cart/items", headers=auth(t), json={"dish_id": good["dish_id"], "qty": 2})
    assert r.status_code == 200
    cart = r.json()
    assert cart["item_count"] == 2
    assert cart["needs_approval"] is False

    # place_order must never work without a confirmation id
    r = client.post("/api/orders/place", headers=auth(t), json={"confirmation_id": "bogus"})
    assert r.status_code == 400
    assert r.json()["detail"]["error"] == "invalid_confirmation"

    pv = client.post("/api/orders/preview", headers=auth(t), json={})
    assert pv.status_code == 200
    cid = pv.json()["confirmation_id"]

    # any cart edit invalidates the confirmation
    client.patch(f"/api/cart/items/{good['dish_id']}", headers=auth(t), json={"qty": 3})
    r = client.post("/api/orders/place", headers=auth(t), json={"confirmation_id": cid})
    assert r.status_code == 400
    assert r.json()["detail"]["error"] == "cart_changed"

    pv = client.post("/api/orders/preview", headers=auth(t), json={})
    cid = pv.json()["confirmation_id"]
    pl = client.post("/api/orders/place", headers=auth(t), json={"confirmation_id": cid})
    assert pl.status_code == 200, pl.text
    order_id = pl.json()["order"]["order_id"]
    assert pl.json()["order"]["status"] == "PLACED"

    # single-use
    r = client.post("/api/orders/place", headers=auth(t), json={"confirmation_id": cid})
    assert r.status_code == 400
    assert r.json()["detail"]["error"] == "confirmation_already_used"

    # lifecycle advances through every state
    seen = ["PLACED"]
    for _ in range(4):
        r = client.post(f"/api/orders/{order_id}/advance", headers=auth(t))
        assert r.status_code == 200
        seen.append(r.json()["status"])
    assert seen == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]

    tr = client.get(f"/api/orders/{order_id}", headers=auth(t))
    assert tr.json()["status"] == "DELIVERED"


def test_high_value_requires_approval():
    t = token("veg", [], "Pune", 400)
    dish = safe_dish(t)
    client.post("/api/cart/items", headers=auth(t), json={"dish_id": dish["dish_id"], "qty": 40})
    r = client.post("/api/orders/preview", headers=auth(t), json={})
    assert r.status_code == 400
    assert r.json()["detail"]["error"] == "high_value_requires_approval"
    r = client.post("/api/orders/preview", headers=auth(t), json={"approved": True})
    assert r.status_code == 200
    assert r.json()["needs_approval"] is True


def test_closed_restaurant_cannot_take_orders():
    t = token("nonveg")
    from sqlalchemy import select
    from app.db.models import Dish as DishModel
    from app.db.session import SessionLocal
    with SessionLocal() as db:
        dish_id = db.scalar(
            select(DishModel.id).where(DishModel.restaurant_id == "R013")
        )
    assert dish_id is not None
    r = client.post("/api/cart/items", headers=auth(t), json={"dish_id": dish_id})
    assert r.status_code == 400
    assert r.json()["detail"]["error"] == "restaurant_closed"


def test_eta_uses_user_address_and_veg_filter():
    vt = token("veg")
    r = client.get("/api/restaurants", headers=auth(vt), params={"veg_only": True})
    assert r.status_code == 200
    assert r.json()
    assert all("safe_dish_count" in item for item in r.json())

    # Same restaurant, two addresses: a closer address must not increase ETA.
    from sqlalchemy import select
    from app.db.models import Restaurant as RestaurantModel
    from app.db.session import SessionLocal
    with SessionLocal() as db:
        rest = db.scalar(select(RestaurantModel).where(RestaurantModel.id == "R120"))
    assert rest is not None
    near_token = client.post("/api/eval/token", json={
        "diet": "nonveg", "allergens": [], "city": "Chennai",
        "lat": rest.lat, "lng": rest.lng,
    }).json()["token"]
    centre_token = client.post("/api/eval/token", json={
        "diet": "nonveg", "allergens": [], "city": "Chennai",
    }).json()["token"]
    near = client.get("/api/restaurants", headers=auth(near_token)).json()
    near_eta = next(i["eta_minutes"] for i in near if i["id"] == "R120")
    centre = client.get("/api/restaurants", headers=auth(centre_token)).json()
    centre_eta = next(i["eta_minutes"] for i in centre if i["id"] == "R120")
    assert near_eta <= centre_eta


def test_patch_cart_item_returns_200_on_success():
    t = token("veg", [])
    d = safe_dish(t)
    r = client.post("/api/cart/items", headers=auth(t), json={"dish_id": d["dish_id"], "qty": 1})
    assert r.status_code == 200
    r = client.patch(f"/api/cart/items/{d['dish_id']}", headers=auth(t), json={"qty": 4})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["items"][0]["qty"] == 4
    assert body["item_count"] == 4
    r = client.delete(f"/api/cart/items/{d['dish_id']}", headers=auth(t))
    assert r.status_code == 200 and r.json()["ok"] is True
    assert r.json()["item_count"] == 0
    r = client.delete("/api/cart", headers=auth(t))
    assert r.status_code == 200 and r.json()["ok"] is True


def test_zero_coords_fall_back_to_city_centre():
    r = client.post("/api/eval/token", json={
        "diet": "veg", "allergens": [], "city": "Delhi",
        "address": "string", "lat": 0.0, "lng": 0.0,
    })
    assert r.status_code == 200
    t = r.json()["token"]
    cart = client.get("/api/cart", headers=auth(t)).json()
    # Adding a dish should compute ETA from Delhi, not (0, 0) in the Gulf of Guinea.
    d = client.get("/dishes", params={"city": "Delhi", "diet": "veg"}).json()[0]
    added = client.post("/api/cart/items", headers=auth(t),
                        json={"dish_id": d["dish_id"]}).json()
    assert added["items"][0]["eta_minutes"] < 120


def test_per_user_isolation():
    t1 = token("veg", ["peanut"])
    t2 = token("nonveg")
    d = safe_dish(t1)
    client.post("/api/cart/items", headers=auth(t1), json={"dish_id": d["dish_id"]})
    assert client.get("/api/cart", headers=auth(t2)).json()["item_count"] == 0
    assert client.get("/api/cart", headers=auth(t1)).json()["item_count"] == 1
