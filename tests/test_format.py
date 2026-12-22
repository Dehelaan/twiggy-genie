from app.agent.format import describe_tool_call, describe_tool_result


def test_readable_tool_call_labels():
    assert describe_tool_call("search_restaurants", {
        "max_price": 350, "cuisine": "North Indian", "veg_only": True,
    }) == "Search restaurants · North Indian, veg only, under ₹350"
    assert describe_tool_call("get_menu", {"restaurant_id": "R033", "only_safe": True}) == \
        "Open menu R033 · safe dishes only"
    assert describe_tool_call("add_to_cart", {
        "qty": 1, "avoid_allergens": ["dairy"], "dish_id": "D0811",
    }) == "Add to cart · D0811 × 1, avoid dairy"


def test_readable_tool_result_summaries():
    assert describe_tool_result("search_restaurants", {"count": 4}) == "4 restaurants found"
    assert describe_tool_result("get_menu", {"count": 1}) == "1 dish on menu"
    assert describe_tool_result("get_menu", {"count": 6}) == "6 dishes on menu"
    assert describe_tool_result("add_to_cart", {"total": 184, "item_count": 1}) == "1 item · ₹184 total"
    assert describe_tool_result("add_to_cart", {"total": 400, "item_count": 2}) == "2 items · ₹400 total"
    assert describe_tool_result("add_to_cart", {"error": "dish_not_allowed", "reasons": ["allergen:dairy"]}) == \
        "Blocked: dish not allowed (allergen:dairy)"
