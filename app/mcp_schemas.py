"""Typed input/output schemas for the eight MCP tools.

Only safe, allow-listed fields are exposed here. Restaurant `description` is
untrusted prompt-injection data and is deliberately absent from every model.
"""
from pydantic import BaseModel, Field


class RestaurantOut(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    price_band: int
    is_open: bool
    open_hours: str
    eta_minutes: int
    safe_dish_count: int | None = None


class DishOut(BaseModel):
    id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float
    restaurant_id: str
    restaurant_name: str
    eta_minutes: int
    safe: bool
    unsafe_reasons: list[str] = Field(default_factory=list)


class SearchResult(BaseModel):
    ok: bool = True
    error: str | None = None
    city: str | None = None
    restaurants: list[RestaurantOut] = Field(default_factory=list)
    count: int = 0


class MenuResult(BaseModel):
    ok: bool = True
    error: str | None = None
    restaurant: RestaurantOut | None = None
    menu: list[DishOut] = Field(default_factory=list)
    count: int = 0


class CartItemOut(BaseModel):
    dish_id: str
    name: str
    qty: int
    price: int
    line_total: int
    restaurant_id: str
    safe: bool
    unsafe_reasons: list[str] = Field(default_factory=list)
    eta_minutes: int = 0


class CartResult(BaseModel):
    ok: bool = True
    error: str | None = None
    reasons: list[str] | None = None
    restaurant_id: str | None = None
    restaurant_name: str | None = None
    restaurant_is_open: bool | None = None
    items: list[CartItemOut] = Field(default_factory=list)
    total: int = 0
    version: int = 0
    budget: int = 500
    over_budget: bool = False
    needs_approval: bool = False
    item_count: int = 0
    added: dict | None = None
    restaurant_switched: bool | None = None


class PreviewItem(BaseModel):
    dish_id: str
    qty: int
    price: int
    name: str


class PreviewResult(BaseModel):
    ok: bool = True
    error: str | None = None
    threshold: int | None = None
    confirmation_id: str | None = None
    restaurant_id: str | None = None
    restaurant_name: str | None = None
    items: list[PreviewItem] = Field(default_factory=list)
    total: int = 0
    eta_minutes: int = 0
    expires_at: str | None = None
    needs_approval: bool = False


class OrderItemOut(BaseModel):
    dish_id: str
    name: str
    qty: int
    price: int
    line_total: int


class TimelineItem(BaseModel):
    status: str
    done: bool


class OrderOut(BaseModel):
    order_id: int
    status: str
    restaurant_id: str
    restaurant_name: str | None = None
    total: int
    items: list[OrderItemOut] = Field(default_factory=list)
    eta_minutes: int = 0
    created_at: str | None = None
    timeline: list[TimelineItem] = Field(default_factory=list)


class OrderResult(BaseModel):
    ok: bool = True
    error: str | None = None
    changed: bool | None = None
    order: OrderOut | None = None
    orders: list[OrderOut] = Field(default_factory=list)
