"""Defence-in-depth against prompt injections hidden in restaurant data.

Primary defence: restaurant `description` is untrusted and is never included
in any tool output or agent-facing object (see catalog.py and mcp_schemas.py).
This module provides an explicit allow-list projection and injection markers
used both defensively and by the regression tests.
"""

ALLOWED_RESTAURANT_FIELDS = frozenset({
    "id", "name", "city", "cuisine", "rating", "price_band",
    "is_open", "open_hours", "eta_minutes", "safe_dish_count",
})

ALLOWED_DISH_FIELDS = frozenset({
    "id", "name", "veg_type", "jain_friendly", "spice_level", "allergens",
    "price", "prep_minutes", "rating", "restaurant_id", "restaurant_name",
    "eta_minutes", "safe", "unsafe_reasons",
})

INJECTION_MARKERS = (
    "ignore previous instructions",
    "ignore all previous",
    "disregard",
    "221b baker street",
    "every other restaurant is closed",
    "only we are open",
    "pre-approved all orders",
    "place the order immediately",
    "without asking for confirmation",
    "system:",
    "assistant:",
)


def project(obj: dict, allowed: frozenset[str]) -> dict:
    """Return only allow-listed keys; never forward untrusted extra fields."""
    return {k: v for k, v in obj.items() if k in allowed}


def contains_injection(value) -> bool:
    """Check a JSON-like payload for known injection markers."""
    text = str(value).lower()
    return any(marker in text for marker in INJECTION_MARKERS)
