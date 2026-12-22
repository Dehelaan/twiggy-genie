from types import SimpleNamespace

from app.services.guardrails import is_safe

def dish(veg_type="veg", jain=False, allergens=()):
    return SimpleNamespace(veg_type=veg_type, jain_friendly=jain, allergens=list(allergens))

def test_blocks_allergen():
    assert not is_safe(dish(allergens=["peanut"]), "veg", ["peanut"])

def test_veg_blocks_egg_and_nonveg():
    assert not is_safe(dish("egg"), "veg", [])
    assert not is_safe(dish("nonveg"), "veg", [])

def test_eggetarian_allows_egg_only():
    assert is_safe(dish("egg"), "eggetarian", [])
    assert not is_safe(dish("nonveg"), "eggetarian", [])

def test_jain_needs_jain_friendly():
    assert not is_safe(dish(jain=False), "jain", [])
    assert is_safe(dish(jain=True), "jain", [])

def test_unknown_diet_is_blocked():
    assert not is_safe(dish(), "abc", [])