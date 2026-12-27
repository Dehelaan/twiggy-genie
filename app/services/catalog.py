"""Read-side commerce logic: restaurant search, menus, dish search, ETA.

Important: restaurant `description` is untrusted data and is deliberately
never included in any object returned from this module.
"""
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Dish, Restaurant
from app.services.eta import CITY_CENTRES, eta_minutes
from app.services.guardrails import explain_unsafe, is_safe
from app.services.sanitizer import ALLOWED_DISH_FIELDS, ALLOWED_RESTAURANT_FIELDS, project


def coords_for(profile) -> tuple[float, float]:
    """Use the user's address when known, otherwise the city centre."""
    if profile is not None and profile.lat is not None and profile.lng is not None:
        # (0.0, 0.0) is Swagger's example value ("Null Island"), not an Indian
        # address — fall back to the city centre instead of computing a 26,000-min ETA.
        if not (profile.lat == 0.0 and profile.lng == 0.0):
            return profile.lat, profile.lng
    city = getattr(profile, "city", None) if profile is not None else None
    return CITY_CENTRES.get(city, (0.0, 0.0))


def dish_eta(dish, restaurant, profile) -> int:
    lat, lng = coords_for(profile)
    return eta_minutes(dish.prep_minutes, lat, lng, restaurant.lat, restaurant.lng)


def restaurant_eta(db: Session, restaurant, profile) -> int:
    """ETA for a restaurant = fastest prep time + travel from the user."""
    min_prep = db.scalar(
        select(func.min(Dish.prep_minutes)).where(Dish.restaurant_id == restaurant.id)
    )
    lat, lng = coords_for(profile)
    return eta_minutes(min_prep or 0, lat, lng, restaurant.lat, restaurant.lng)


def restaurant_dict(db: Session, r: Restaurant, profile=None) -> dict:
    out = {
        "id": r.id,
        "name": r.name,
        "city": r.city,
        "cuisine": r.cuisine,
        "rating": r.rating,
        "price_band": r.price_band,
        "is_open": r.is_open,
        "open_hours": r.open_hours,
        "eta_minutes": restaurant_eta(db, r, profile),
    }
    if profile is not None:
        safe_count = 0
        for d in db.scalars(select(Dish).where(Dish.restaurant_id == r.id)):
            if is_safe(d, profile.diet, profile.allergens):
                safe_count += 1
        out["safe_dish_count"] = safe_count
    return project(out, ALLOWED_RESTAURANT_FIELDS)


def search_restaurants(
    db: Session,
    city: str,
    profile=None,
    cuisine: str | None = None,
    veg_only: bool = False,
    min_rating: float | None = None,
    max_price: int | None = None,
    max_eta: int | None = None,
    open_only: bool = True,
    limit: int = 50,
) -> list[dict]:
    query = select(Restaurant).where(Restaurant.city == city)
    if open_only:
        query = query.where(Restaurant.is_open.is_(True))
    if cuisine:
        query = query.where(Restaurant.cuisine.ilike(f"%{cuisine}%"))
    if min_rating is not None:
        query = query.where(Restaurant.rating >= min_rating)

    results = []
    price_map: dict[str, int] = {}
    veg_map: dict[str, bool] = {}
    if max_price is not None or veg_only:
        rows = db.execute(
            select(Dish.restaurant_id, func.min(Dish.price), func.max(Dish.veg_type == "veg"))
            .group_by(Dish.restaurant_id)
        )
        for rid, lo, has_veg in rows:
            price_map[rid] = lo or 0
            veg_map[rid] = bool(has_veg)

    for r in db.scalars(query):
        if max_price is not None and price_map.get(r.id, 10**9) > max_price:
            continue
        if veg_only and not veg_map.get(r.id, False):
            continue
        item = restaurant_dict(db, r, profile)
        if max_eta is not None and item["eta_minutes"] > max_eta:
            continue
        results.append(item)
    results.sort(key=lambda x: (-x["rating"], x["eta_minutes"]))
    return results[:limit]


def get_menu(
    db: Session,
    restaurant_id: str,
    profile=None,
    only_safe: bool = False,
) -> tuple[dict, list[dict]]:
    r = db.get(Restaurant, restaurant_id)
    if r is None:
        return None, []
    menu = []
    for d in db.scalars(select(Dish).where(Dish.restaurant_id == restaurant_id)):
        reasons = explain_unsafe(d, profile.diet, profile.allergens) if profile else []
        safe = not reasons
        if only_safe and not safe:
            continue
        menu.append(project({
            "id": d.id,
            "name": d.name,
            "veg_type": d.veg_type,
            "jain_friendly": d.jain_friendly,
            "spice_level": d.spice_level,
            "allergens": d.allergens or [],
            "price": d.price,
            "prep_minutes": d.prep_minutes,
            "rating": d.rating,
            "restaurant_id": r.id,
            "restaurant_name": r.name,
            "eta_minutes": dish_eta(d, r, profile),
            "safe": safe,
            "unsafe_reasons": reasons,
        }, ALLOWED_DISH_FIELDS))
    menu.sort(key=lambda x: x["id"])
    return restaurant_dict(db, r, profile), menu


def search_dishes(
    db: Session,
    city: str,
    diet: str,
    allergens: list[str],
    max_price: int | None = None,
    max_eta: int | None = None,
    min_spice: int | None = None,
    cuisine: str | None = None,
    min_rating: float | None = None,
    profile=None,
    limit: int = 50,
) -> list[dict]:
    """Dish-level search used by /dishes and by the MCP search tool."""
    if city not in CITY_CENTRES:
        return []
    query = (
        select(Dish, Restaurant)
        .join(Restaurant, Dish.restaurant_id == Restaurant.id)
        .where(Restaurant.city == city, Restaurant.is_open.is_(True))
    )
    if max_price is not None:
        query = query.where(Dish.price <= max_price)
    if min_spice is not None:
        query = query.where(Dish.spice_level >= min_spice)
    if min_rating is not None:
        query = query.where(Dish.rating >= min_rating)
    if cuisine:
        query = query.where(Restaurant.cuisine.ilike(f"%{cuisine}%"))

    results = []
    for d, r in db.execute(query):
        if not is_safe(d, diet, allergens):
            continue
        eta = dish_eta(d, r, profile)
        if max_eta is not None and eta > max_eta:
            continue
        results.append({
            "dish_id": d.id,
            "name": d.name,
            "price": d.price,
            "restaurant_id": r.id,
            "restaurant": r.name,
            "veg_type": d.veg_type,
            "spice_level": d.spice_level,
            "allergens": d.allergens or [],
            "eta_minutes": eta,
        })
    results.sort(key=lambda x: (x["eta_minutes"], x["price"]))
    return results[:limit]
