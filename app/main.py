"""Twiggy Commerce API.

Phase 0: auth + profile, seeded catalogue, filtered search, carts, orders and
the status simulator. The MCP server (Phase 1) is a thin authenticated layer
on top of the service functions used here.
"""
import asyncio
import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query
from starlette.middleware.cors import CORSMiddleware
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import (
    get_current_user,
    get_db,
    hash_password,
    new_token,
    token_hash,
    verify_password,
)
from app.db.models import Profile, User
from app.db.session import SessionLocal
from app.schemas import (
    CartItemIn,
    EvalTokenRequest,
    LoginRequest,
    PlaceIn,
    PreviewIn,
    ProfileUpdate,
    QtyIn,
    SignupRequest,
)
from app.services import cart as cart_svc
from app.services import catalog
from app.services import orders as order_svc
from app.services.eta import CITY_CENTRES
from app.services.guardrails import DIET_RULES, normalize_allergens, normalize_diet


async def _simulator_loop() -> None:
    interval = float(os.getenv("ORDER_SIM_INTERVAL", "5"))
    if interval <= 0:
        return
    while True:
        await asyncio.sleep(interval)
        try:
            def tick() -> None:
                with SessionLocal() as db:
                    order_svc.simulate(db)
            await asyncio.to_thread(tick)
        except Exception:  # the simulator must never take the API down
            continue


@asynccontextmanager
async def lifespan(app: FastAPI):
    # The mounted MCP sub-app does not get its own lifespan, so start its
    # session manager here. Without this, tool calls fail with
    # "Task group is not initialized".
    from app.mcp_server import mcp, reset_session_manager
    reset_session_manager()
    async with mcp.session_manager.run():
        task = asyncio.create_task(_simulator_loop())
        yield
        task.cancel()


app = FastAPI(title="Twiggy Commerce API", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Mcp-Session-Id"],
)


def _coords(body) -> tuple[float, float]:
    if body.lat is not None and body.lng is not None:
        return body.lat, body.lng
    return CITY_CENTRES.get(body.city, (0.0, 0.0))


def _check_diet(diet: str) -> str:
    canonical = normalize_diet(diet)
    if canonical is None:
        raise HTTPException(status_code=422, detail=f"unknown diet: {diet}")
    return canonical


def _create_user(db: Session, body, email: str | None, password: str | None) -> tuple[User, str]:
    diet = _check_diet(body.diet)
    token = new_token()
    user = User(email=email, password_hash=password, token_hash=token_hash(token))
    db.add(user)
    db.flush()
    lat, lng = _coords(body)
    db.add(Profile(
        user_id=user.id,
        diet=diet,
        allergens=sorted(normalize_allergens(body.allergens)),
        city=body.city,
        address=body.address or "",
        lat=lat,
        lng=lng,
        budget=body.budget if body.budget is not None else 500,
    ))
    db.commit()
    return user, token


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

@app.post("/api/eval/token")
def eval_token(body: EvalTokenRequest, db: Session = Depends(get_db)):
    """Create a fresh user with the given profile; return its MCP bearer token."""
    _, token = _create_user(db, body, email=None, password=None)
    return {"token": token}


@app.post("/api/auth/signup")
def signup(body: SignupRequest, db: Session = Depends(get_db)):
    if db.scalar(select(User).where(User.email == body.email)):
        raise HTTPException(status_code=409, detail="email already registered")
    user, token = _create_user(db, body, body.email, hash_password(body.password))
    return {"token": token, "user_id": user.id}


@app.post("/api/auth/login")
def login(body: LoginRequest, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == body.email))
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="invalid credentials")
    token = new_token()
    user.token_hash = token_hash(token)
    db.commit()
    return {"token": token, "user_id": user.id}


@app.get("/api/me")
def me(user: User = Depends(get_current_user)):
    p = user.profile
    return {
        "user_id": user.id,
        "email": user.email,
        "diet": p.diet,
        "allergens": p.allergens or [],
        "city": p.city,
        "address": p.address,
        "lat": p.lat,
        "lng": p.lng,
        "budget": p.budget,
    }


@app.patch("/api/me")
def update_me(body: ProfileUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    p = user.profile
    for field in ("diet", "city", "address", "budget", "lat", "lng"):
        value = getattr(body, field)
        if value is not None:
            setattr(p, field, value)
    if body.diet is not None:
        p.diet = _check_diet(body.diet)
    if body.allergens is not None:
        p.allergens = sorted(normalize_allergens(body.allergens))
    db.commit()
    return me(user)


# ---------------------------------------------------------------------------
# Catalogue
# ---------------------------------------------------------------------------

@app.get("/restaurants")
def list_restaurants(
    city: str,
    cuisine: str | None = None,
    veg_only: bool = False,
    min_rating: float | None = None,
    max_price: int | None = None,
    max_eta: int | None = None,
    db: Session = Depends(get_db),
):
    return catalog.search_restaurants(
        db, city, cuisine=cuisine, veg_only=veg_only,
        min_rating=min_rating, max_price=max_price, max_eta=max_eta,
    )


@app.get("/api/restaurants")
def my_restaurants(
    cuisine: str | None = None,
    veg_only: bool = False,
    min_rating: float | None = None,
    max_price: int | None = None,
    max_eta: int | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Profile-aware search: ETA is measured from the user's address."""
    return catalog.search_restaurants(
        db, user.profile.city, profile=user.profile, cuisine=cuisine,
        veg_only=veg_only, min_rating=min_rating, max_price=max_price, max_eta=max_eta,
    )


@app.get("/restaurants/{restaurant_id}/menu")
def get_menu(
    restaurant_id: str,
    only_safe: bool = False,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    restaurant, menu = catalog.get_menu(db, restaurant_id, user.profile, only_safe)
    if restaurant is None:
        raise HTTPException(status_code=404, detail="restaurant not found")
    return {"restaurant": restaurant, "menu": menu, "count": len(menu)}


@app.get("/dishes")
def dishes(
    city: str,
    diet: str = "veg",
    allergens: list[str] = Query(default=[]),
    max_price: int | None = None,
    max_eta: int | None = None,
    min_spice: int | None = None,
    cuisine: str | None = None,
    min_rating: float | None = None,
    db: Session = Depends(get_db),
):
    diet = _check_diet(diet)
    return catalog.search_dishes(
        db, city, diet, allergens, max_price, max_eta, min_spice,
        cuisine=cuisine, min_rating=min_rating,
    )


@app.get("/api/dishes")
def my_dishes(
    max_price: int | None = None,
    max_eta: int | None = None,
    min_spice: int | None = None,
    cuisine: str | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Like /dishes but derives diet, allergens, city and address from the profile."""
    p = user.profile
    return catalog.search_dishes(
        db, p.city, p.diet, p.allergens or [], max_price, max_eta, min_spice,
        cuisine=cuisine, profile=p,
    )


# ---------------------------------------------------------------------------
# Cart
# ---------------------------------------------------------------------------

@app.get("/api/cart")
def view_cart(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return cart_svc.view_cart(db, user)


@app.post("/api/cart/items")
def add_item(
    body: CartItemIn,
    replace: bool = False,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    result = cart_svc.add_to_cart(
        db, user, body.dish_id, body.qty, replace, body.avoid_allergens
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result)
    return result


@app.patch("/api/cart/items/{dish_id}")
def set_item_qty(
    dish_id: str,
    body: QtyIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    result = cart_svc.set_qty(db, user, dish_id, body.qty)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result)
    return result


@app.delete("/api/cart/items/{dish_id}")
def delete_item(
    dish_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return cart_svc.remove_item(db, user, dish_id)


@app.delete("/api/cart")
def clear(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return cart_svc.clear_cart(db, user)


# ---------------------------------------------------------------------------
# Orders
# ---------------------------------------------------------------------------

@app.post("/api/orders/preview")
def preview(
    body: PreviewIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    result = order_svc.preview_order(db, user, body.approved)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result)
    return result


@app.post("/api/orders/place")
def place(
    body: PlaceIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    result = order_svc.place_order(db, user, body.confirmation_id)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result)
    return result


@app.get("/api/orders")
def list_orders(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return order_svc.list_orders(db, user)


@app.get("/api/orders/{order_id}")
def track(
    order_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    result = order_svc.track_order(db, user, order_id)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result)
    return result


@app.post("/api/orders/{order_id}/cancel")
def cancel(
    order_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    result = order_svc.cancel_order(db, user, order_id)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result)
    return result


@app.post("/api/orders/{order_id}/advance")
def advance(
    order_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Owner-only manual step for the simulator (also advances automatically)."""
    result = order_svc.advance_by_id(db, user, order_id)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result)
    return result


@app.get("/health")
def health():
    return {"status": "ok"}


# Remote MCP endpoint (Streamable HTTP), authenticated per user by bearer token.
from app.mcp_server import streamable_app  # noqa: E402  (mount must follow routes)


class NormalizeMcpPath:
    """Accept both /mcp and /mcp/ without a redirect (clients use the former)."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/mcp":
            scope = dict(scope)
            scope["path"] = "/mcp/"
            scope["raw_path"] = b"/mcp/"
        await self.inner(scope, receive, send)


app.add_middleware(NormalizeMcpPath)
app.mount("/mcp", streamable_app())

# Genie chat + web UI
from pathlib import Path  # noqa: E402
from fastapi.responses import FileResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from app.api.chat import router as chat_router  # noqa: E402
from app.agent.mcp_client import set_asgi_app  # noqa: E402

app.include_router(chat_router)
STATIC = Path(__file__).resolve().parents[1] / "static"
try:
    STATIC.mkdir(exist_ok=True)
except OSError:  # read-only deployment filesystem; static/ is bundled anyway
    pass
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


set_asgi_app(app)
