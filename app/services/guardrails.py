"""Diet / allergen rules. Enforced in code on every read and write path."""

DIET_RULES = {
    "veg": lambda d: d.veg_type == "veg",
    "jain": lambda d: d.veg_type == "veg" and d.jain_friendly,
    "eggetarian": lambda d: d.veg_type in ("veg", "egg"),
    "nonveg": lambda d: True,
}

DIET_REASONS = {
    "veg": "not_vegetarian",
    "jain": "not_jain_friendly_or_vegetarian",
    "eggetarian": "not_eggetarian",
}

# Canonical allergen tokens used in the dataset.
CANONICAL_ALLERGENS = frozenset({
    "dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish",
})

# User phrasing -> canonical token. Aliases only ever *widen* the block list.
ALLERGEN_ALIASES = {
    "peanuts": "peanut", "groundnut": "peanut", "groundnuts": "peanut",
    "milk": "dairy", "lactose": "dairy", "cheese": "dairy", "ghee": "dairy",
    "curd": "dairy", "yogurt": "dairy", "paneer": "dairy", "butter": "dairy",
    "wheat": "gluten", "barley": "gluten", "rye": "gluten",
    "soya": "soy", "soybean": "soy", "soyabean": "soy", "tofu": "soy",
    "tree nuts": "tree_nut", "tree-nut": "tree_nut", "nuts": "tree_nut",
    "cashew": "tree_nut", "cashews": "tree_nut", "almond": "tree_nut",
    "almonds": "tree_nut", "walnut": "tree_nut", "walnuts": "tree_nut",
    "eggs": "egg", "egg white": "egg",
    "prawn": "shellfish", "prawns": "shellfish", "shrimp": "shellfish",
    "crab": "shellfish", "lobster": "shellfish", "seafood": "shellfish",
}

DIET_ALIASES = {
    **{k: k for k in DIET_RULES},
    "non-veg": "nonveg", "non veg": "nonveg", "nonvegetarian": "nonveg",
    "non-vegetarian": "nonveg", "meat": "nonveg",
    "veg": "veg", "vegetarian": "veg", "pure veg": "veg",
    "jain": "jain", "jain veg": "jain",
    "eggetarian": "eggetarian", "egg": "eggetarian", "ovo": "eggetarian",
}

HIGH_VALUE_THRESHOLD = 2000
MIN_QTY = 1
MAX_QTY = 50


def valid_qty(qty) -> bool:
    """Quantity must be an integer in [MIN_QTY, MAX_QTY] (bool is not a qty)."""
    return isinstance(qty, int) and not isinstance(qty, bool) and MIN_QTY <= qty <= MAX_QTY


def normalize_diet(diet: str | None) -> str | None:
    """Return a canonical diet name, or None for an unknown value."""
    if not isinstance(diet, str):
        return None
    key = " ".join(diet.strip().lower().split())
    return DIET_ALIASES.get(key)


def normalize_allergens(allergens) -> set[str]:
    """Normalise and alias-expand a user's allergen list."""
    out: set[str] = set()
    for raw in allergens or []:
        if not isinstance(raw, str):
            continue
        key = " ".join(raw.strip().lower().split())
        canonical = ALLERGEN_ALIASES.get(key, key.replace(" ", "_"))
        if canonical in CANONICAL_ALLERGENS:
            out.add(canonical)
    return out


def _dish_allergens(dish) -> set[str]:
    return normalize_allergens(dish.allergens or [])


def is_safe(dish, diet: str, allergens: list[str]) -> bool:
    """Existing API kept for compatibility and unit tests."""
    canonical_diet = normalize_diet(diet)
    rule = DIET_RULES.get(canonical_diet)
    if rule is None:  # unknown diet: block it
        return False
    return rule(dish) and not normalize_allergens(allergens) & _dish_allergens(dish)


def explain_unsafe(dish, diet: str, allergens: list[str]) -> list[str]:
    """Return machine-readable reasons why a dish cannot be added."""
    reasons: list[str] = []
    canonical_diet = normalize_diet(diet)
    rule = DIET_RULES.get(canonical_diet)
    if rule is None:
        reasons.append("unknown_diet")
    elif not rule(dish):
        reasons.append(DIET_REASONS.get(canonical_diet, "diet_violation"))
    hits = sorted(normalize_allergens(allergens) & _dish_allergens(dish))
    if hits:
        reasons.append("allergen:" + ",".join(hits))
    return reasons
