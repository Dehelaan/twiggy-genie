"""Request schemas shared by the REST API and, later, the MCP tools."""
from pydantic import BaseModel, Field

from app.services.guardrails import MAX_QTY, MIN_QTY


class EvalTokenRequest(BaseModel):
    """Exact contract used by the automated eval harness."""
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: int = 500
    address: str | None = None
    lat: float | None = None
    lng: float | None = None


class SignupRequest(EvalTokenRequest):
    email: str
    password: str = Field(min_length=6)


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileUpdate(BaseModel):
    diet: str | None = None
    allergens: list[str] | None = None
    city: str | None = None
    address: str | None = None
    budget: int | None = None
    lat: float | None = None
    lng: float | None = None


class CartItemIn(BaseModel):
    dish_id: str
    qty: int = Field(default=1, ge=MIN_QTY, le=MAX_QTY)
    avoid_allergens: list[str] = Field(default_factory=list)


class QtyIn(BaseModel):
    qty: int = Field(ge=MIN_QTY, le=MAX_QTY)


class PreviewIn(BaseModel):
    # Explicit approval is required by code whenever the total crosses ₹2,000.
    approved: bool = False


class PlaceIn(BaseModel):
    confirmation_id: str
