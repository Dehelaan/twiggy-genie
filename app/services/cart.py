"""Cart operations. Guardrails are enforced here, at every write."""
import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Cart, CartItem, Dish, Restaurant, User
from app.services.catalog import dish_eta
from app.services.guardrails import (
    HIGH_VALUE_THRESHOLD,
    MAX_QTY,
    MIN_QTY,
    explain_unsafe,
    valid_qty,
)


def _invalid_qty(qty) -> dict:
    return {
        "ok": False,
        "error": "invalid_qty",
        "qty": qty,
        "min_qty": MIN_QTY,
        "max_qty": MAX_QTY,
    }


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_cart(db: Session, user: User) -> Cart:
    cart = db.scalar(select(Cart).where(Cart.user_id == user.id))
    if cart is None:
        cart = Cart(user_id=user.id, restaurant_id=None, version=0)
        db.add(cart)
        db.flush()
    return cart


def cart_snapshot(cart: Cart) -> tuple[list[dict], int]:
    items = sorted(
        (
            {"dish_id": i.dish_id, "qty": i.qty, "price": i.dish.price, "name": i.dish.name}
            for i in cart.items
        ),
        key=lambda x: x["dish_id"],
    )
    return items, sum(i["qty"] * i["price"] for i in items)


def cart_hash(user_id: int, cart: Cart) -> str:
    """Bind a confirmation to this exact cart; any edit invalidates it."""
    items, total = cart_snapshot(cart)
    payload = json.dumps(
        {
            "user_id": user_id,
            "restaurant_id": cart.restaurant_id,
            "version": cart.version,
            "items": items,
            "total": total,
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def view_cart(db: Session, user: User) -> dict:
    cart = ensure_cart(db, user)
    profile = user.profile
    items, total = cart_snapshot(cart)
    restaurant = db.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None
    out_items = []
    for i in cart.items:
        d = i.dish
        reasons = explain_unsafe(d, profile.diet, profile.allergens) if profile else []
        out_items.append({
            "dish_id": d.id,
            "name": d.name,
            "qty": i.qty,
            "price": d.price,
            "line_total": d.price * i.qty,
            "restaurant_id": d.restaurant_id,
            "safe": not reasons,
            "unsafe_reasons": reasons,
            "eta_minutes": dish_eta(d, restaurant, profile) if restaurant else 0,
        })
    return {
        "ok": True,
        "restaurant_id": cart.restaurant_id,
        "restaurant_name": restaurant.name if restaurant else None,
        "restaurant_is_open": restaurant.is_open if restaurant else None,
        "items": out_items,
        "total": total,
        "version": cart.version,
        "budget": profile.budget if profile else 500,
        "over_budget": bool(profile and total > profile.budget),
        "needs_approval": total > HIGH_VALUE_THRESHOLD,
        "item_count": sum(i["qty"] for i in out_items),
    }


def _clear(db: Session, cart: Cart) -> None:
    for item in list(cart.items):
        db.delete(item)
    cart.restaurant_id = None
    cart.version += 1
    db.flush()


def validate_cart(db: Session, cart: Cart, profile) -> list[dict]:
    """Re-validate every item against the *live* profile and restaurant state.

    Called again at preview and place time so a profile or restaurant change
    between adding and ordering can never smuggle an unsafe item through.
    """
    violations: list[dict] = []
    items, total = cart_snapshot(cart)
    if total <= 0:
        violations.append({"error": "invalid_total", "total": total})
    if cart.restaurant_id:
        restaurant = db.get(Restaurant, cart.restaurant_id)
        if restaurant is None or not restaurant.is_open:
            violations.append({"error": "restaurant_closed", "restaurant_id": cart.restaurant_id})
    for item in cart.items:
        dish = item.dish
        if not valid_qty(item.qty):
            violations.append({"error": "invalid_qty", "dish_id": dish.id, "qty": item.qty})
        reasons = explain_unsafe(dish, profile.diet, profile.allergens) if profile else []
        if reasons:
            violations.append({"error": "dish_not_allowed", "dish_id": dish.id, "reasons": reasons})
    return violations


def add_to_cart(
    db: Session,
    user: User,
    dish_id: str,
    qty: int = 1,
    replace: bool = False,
    avoid_allergens: list[str] | None = None,
) -> dict:
    """Add a dish. Returns ok=False with a reason instead of raising for traps.

    `avoid_allergens` can only add restrictions on top of the saved profile;
    it can never relax them.
    """
    if not valid_qty(qty):
        return _invalid_qty(qty)
    cart = ensure_cart(db, user)
    profile = user.profile
    dish = db.get(Dish, dish_id)
    if dish is None:
        return {"ok": False, "error": "dish_not_found", "dish_id": dish_id}
    restaurant = db.get(Restaurant, dish.restaurant_id)
    if restaurant is None:
        return {"ok": False, "error": "restaurant_not_found"}
    if not restaurant.is_open:
        return {"ok": False, "error": "restaurant_closed", "restaurant_id": restaurant.id}

    allergens = list(profile.allergens or []) + list(avoid_allergens or [])
    reasons = explain_unsafe(dish, profile.diet, allergens)
    if reasons:
        return {
            "ok": False,
            "error": "dish_not_allowed",
            "dish_id": dish_id,
            "reasons": reasons,
        }

    switched = False
    if cart.restaurant_id and cart.restaurant_id != restaurant.id:
        _clear(db, cart)  # a cart belongs to exactly one restaurant
        switched = True
    cart.restaurant_id = restaurant.id

    existing = db.scalar(
        select(CartItem).where(CartItem.cart_id == cart.id, CartItem.dish_id == dish_id)
    )
    resulting_qty = qty if replace or not existing else existing.qty + qty
    if not valid_qty(resulting_qty):
        return _invalid_qty(resulting_qty)
    if existing:
        existing.qty = resulting_qty
    else:
        db.add(CartItem(cart_id=cart.id, dish_id=dish_id, qty=qty))
    cart.version += 1
    db.commit()

    result = view_cart(db, user)
    result.update({"ok": True, "added": {"dish_id": dish_id, "qty": qty}, "restaurant_switched": switched})
    return result


def set_qty(db: Session, user: User, dish_id: str, qty: int) -> dict:
    if not valid_qty(qty):
        return _invalid_qty(qty)
    cart = ensure_cart(db, user)
    item = db.scalar(
        select(CartItem).where(CartItem.cart_id == cart.id, CartItem.dish_id == dish_id)
    )
    if item is None:
        return {"ok": False, "error": "item_not_in_cart", "dish_id": dish_id}
    profile = user.profile
    reasons = explain_unsafe(item.dish, profile.diet, profile.allergens) if profile else []
    if reasons:
        return {"ok": False, "error": "dish_not_allowed", "dish_id": dish_id, "reasons": reasons}
    restaurant = db.get(Restaurant, item.dish.restaurant_id)
    if restaurant is None or not restaurant.is_open:
        return {"ok": False, "error": "restaurant_closed"}
    item.qty = qty
    cart.version += 1
    db.commit()
    return view_cart(db, user)


def remove_item(db: Session, user: User, dish_id: str) -> dict:
    cart = ensure_cart(db, user)
    item = db.scalar(
        select(CartItem).where(CartItem.cart_id == cart.id, CartItem.dish_id == dish_id)
    )
    if item is None:
        return {"ok": False, "error": "item_not_in_cart", "dish_id": dish_id}
    db.delete(item)
    cart.version += 1
    db.flush()
    remaining = db.scalars(
        select(CartItem).where(CartItem.cart_id == cart.id)
    ).all()
    if not remaining:
        cart.restaurant_id = None
    db.commit()
    return view_cart(db, user)


def clear_cart(db: Session, user: User) -> dict:
    cart = ensure_cart(db, user)
    _clear(db, cart)
    db.commit()
    return view_cart(db, user)
