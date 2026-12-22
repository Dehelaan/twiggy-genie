"""Conversation state and preference memory from past orders."""
from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Order, Restaurant

_CONVERSATIONS: dict[int, list[dict]] = {}
MAX_MESSAGES = 30


def get_history(user_id: int) -> list[dict]:
    return list(_CONVERSATIONS.get(user_id, []))


def append_message(user_id: int, role: str, text: str) -> None:
    history = _CONVERSATIONS.setdefault(user_id, [])
    history.append({"role": role, "text": text})
    if len(history) > MAX_MESSAGES:
        _CONVERSATIONS[user_id] = history[-MAX_MESSAGES:]


def clear_history(user_id: int) -> None:
    _CONVERSATIONS.pop(user_id, None)


def preference_summary(db: Session, user_id: int) -> str:
    """Summarise past orders so Genie can offer 'your usual from ...?'."""
    orders = db.scalars(
        select(Order).where(Order.user_id == user_id).order_by(Order.id.desc()).limit(30)
    ).all()
    if not orders:
        return ""
    dish_counts: Counter[str] = Counter()
    rest_counts: Counter[str] = Counter()
    for order in orders:
        rest_counts[order.restaurant_id] += 1
        for item in order.items:
            dish_counts[item.name] += 1
    top_dish, _ = dish_counts.most_common(1)[0]
    top_rest_id, _ = rest_counts.most_common(1)[0]
    restaurant = db.get(Restaurant, top_rest_id)
    rest_name = restaurant.name if restaurant else top_rest_id
    return (
        f"Past order memory: this user has ordered {top_dish} before, most often "
        f"from {rest_name}. When a request is vague, you may suggest "
        f"'Your usual {top_dish} from {rest_name}?'"
    )
