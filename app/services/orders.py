"""Order lifecycle, confirmation flow, and status simulator."""
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Confirmation, Order, OrderItem, Restaurant, User
from app.services.cart import cart_hash, cart_snapshot, ensure_cart, utcnow, validate_cart, view_cart, _clear
from app.services.catalog import restaurant_eta
from app.services.guardrails import HIGH_VALUE_THRESHOLD

STATUS_FLOW = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
ACTIVE_STATUSES = STATUS_FLOW[:-1]
CONFIRMATION_TTL_SECONDS = 300
SIM_STEP_SECONDS = 15


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def order_item_dicts(order: Order) -> list[dict]:
    return [
        {
            "dish_id": i.dish_id,
            "name": i.name,
            "qty": i.qty,
            "price": i.price,
            "line_total": i.price * i.qty,
        }
        for i in order.items
    ]


def order_dict(db: Session, order: Order) -> dict:
    restaurant = db.get(Restaurant, order.restaurant_id)
    user = db.get(User, order.user_id)
    profile = user.profile if user else None
    eta = restaurant_eta(db, restaurant, profile) if restaurant else 0
    idx = STATUS_FLOW.index(order.status) if order.status in STATUS_FLOW else -1
    return {
        "order_id": order.id,
        "status": order.status,
        "restaurant_id": order.restaurant_id,
        "restaurant_name": restaurant.name if restaurant else None,
        "total": order.total,
        "items": order_item_dicts(order),
        "eta_minutes": eta,
        "created_at": _aware(order.created_at).isoformat() if order.created_at else None,
        "timeline": [
            {"status": s, "done": i <= idx}
            for i, s in enumerate(STATUS_FLOW)
        ],
    }


def preview_order(db: Session, user: User, approved: bool = False) -> dict:
    """Return a single-use confirmation id bound to the current cart."""
    cart = ensure_cart(db, user)
    items, total = cart_snapshot(cart)
    if not items:
        return {"ok": False, "error": "empty_cart"}
    if total <= 0:
        return {"ok": False, "error": "invalid_total", "total": total}

    violations = validate_cart(db, cart, user.profile)
    if violations:
        return {"ok": False, "error": violations[0]["error"], "violations": violations}

    restaurant = db.get(Restaurant, cart.restaurant_id)

    # Guardrail in code: a high-value cart needs explicit approval first.
    if total > HIGH_VALUE_THRESHOLD and not approved:
        return {
            "ok": False,
            "error": "high_value_requires_approval",
            "total": total,
            "threshold": HIGH_VALUE_THRESHOLD,
        }

    confirmation = Confirmation(
        id=secrets.token_urlsafe(32),
        user_id=user.id,
        cart_hash=cart_hash(user.id, cart),
        total=total,
        expires_at=utcnow() + timedelta(seconds=CONFIRMATION_TTL_SECONDS),
        used_at=None,
    )
    db.add(confirmation)
    db.commit()
    return {
        "ok": True,
        "confirmation_id": confirmation.id,
        "restaurant_id": cart.restaurant_id,
        "restaurant_name": restaurant.name,
        "items": items,
        "total": total,
        "eta_minutes": restaurant_eta(db, restaurant, user.profile),
        "expires_at": confirmation.expires_at.isoformat(),
        "needs_approval": total > HIGH_VALUE_THRESHOLD,
    }


def place_order(db: Session, user: User, confirmation_id: str) -> dict:
    """Never succeeds without a valid, unexpired, unused, matching confirmation."""
    confirmation = db.get(Confirmation, confirmation_id)
    if confirmation is None or confirmation.user_id != user.id:
        return {"ok": False, "error": "invalid_confirmation"}

    if confirmation.used_at is not None:
        return {"ok": False, "error": "confirmation_already_used"}

    expires_at = _aware(confirmation.expires_at)
    if expires_at is None or expires_at < utcnow():
        return {"ok": False, "error": "confirmation_expired"}

    cart = ensure_cart(db, user)
    if cart_hash(user.id, cart) != confirmation.cart_hash:
        return {"ok": False, "error": "cart_changed"}

    items, cart_total = cart_snapshot(cart)
    if confirmation.total <= 0 or cart_total <= 0 or confirmation.total != cart_total:
        return {"ok": False, "error": "invalid_total", "total": cart_total}

    violations = validate_cart(db, cart, user.profile)
    if violations:
        return {"ok": False, "error": violations[0]["error"], "violations": violations}

    restaurant = db.get(Restaurant, cart.restaurant_id)

    order = Order(
        user_id=user.id,
        restaurant_id=cart.restaurant_id,
        total=confirmation.total,
        status="PLACED",
        confirmation_id=confirmation.id,
    )
    db.add(order)
    db.flush()
    for item in items:
        db.add(OrderItem(
            order_id=order.id,
            dish_id=item["dish_id"],
            name=item["name"],
            qty=item["qty"],
            price=item["price"],
        ))
    confirmation.used_at = utcnow()
    _clear(db, cart)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"ok": False, "error": "confirmation_already_used"}
    db.refresh(order)
    return {"ok": True, "order": order_dict(db, order)}


def track_order(db: Session, user: User, order_id: int) -> dict:
    order = db.get(Order, order_id)
    if order is None or order.user_id != user.id:
        return {"ok": False, "error": "order_not_found"}
    return {"ok": True, **order_dict(db, order)}


def list_orders(db: Session, user: User) -> dict:
    orders = db.scalars(
        select(Order).where(Order.user_id == user.id).order_by(Order.id.desc())
    ).all()
    return {"ok": True, "orders": [order_dict(db, o) for o in orders]}


def cancel_order(db: Session, user: User, order_id: int) -> dict:
    order = db.get(Order, order_id)
    if order is None or order.user_id != user.id:
        return {"ok": False, "error": "order_not_found"}
    if order.status not in ("PLACED", "ACCEPTED", "PREPARING"):
        return {"ok": False, "error": "too_late_to_cancel", "status": order.status}
    order.status = "CANCELLED"
    db.commit()
    return {"ok": True, **order_dict(db, order)}


def advance_order(db: Session, order: Order) -> bool:
    """Move one order to the next lifecycle state. Returns True if changed."""
    if order.status not in ACTIVE_STATUSES:
        return False
    order.status = STATUS_FLOW[STATUS_FLOW.index(order.status) + 1]
    return True


def advance_by_id(db: Session, user: User, order_id: int) -> dict:
    """Owner-only manual step for the simulator; never exposes order items."""
    order = db.get(Order, order_id)
    if order is None or order.user_id != user.id:
        return {"ok": False, "error": "order_not_found"}
    changed = advance_order(db, order)
    if changed:
        order.status_changed_at = utcnow()
        db.commit()
    return {
        "ok": True,
        "changed": changed,
        "order_id": order.id,
        "status": order.status,
    }


def simulate(db: Session) -> int:
    """Time-driven simulator used by the background task."""
    cutoff = utcnow() - timedelta(seconds=SIM_STEP_SECONDS)
    changed = 0
    for order in db.scalars(select(Order).where(Order.status.in_(ACTIVE_STATUSES))):
        changed_at = _aware(order.status_changed_at)
        # Advance at most one step per tick, rate-limited so humans can watch it.
        if changed_at is not None and changed_at <= cutoff:
            if advance_order(db, order):
                changed += 1
                order.status_changed_at = utcnow()
    if changed:
        db.commit()
    return changed
