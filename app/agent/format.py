"""Human-readable labels for tool calls and results (trace display)."""


def explain_error(exc: BaseException, depth: int = 0) -> str:
    """Unwrap anyio ExceptionGroups / chained causes for display in chat."""
    if depth > 4:
        return str(exc)
    parts = [f"{type(exc).__name__}: {exc}"]
    for sub in getattr(exc, "exceptions", ()) or ():
        parts.append("  ↳ " + explain_error(sub, depth + 1))
    cause = exc.__cause__ or exc.__context__
    if cause is not None and cause is not exc:
        parts.append("  caused by " + explain_error(cause, depth + 1))
    return "\n".join(parts)


def _money(v) -> str:
    return f"₹{v}"


def describe_tool_call(name: str, args: dict) -> str:
    args = args or {}
    if name == "search_restaurants":
        bits = []
        if args.get("city"):
            bits.append(str(args["city"]))
        if args.get("cuisine"):
            bits.append(str(args["cuisine"]))
        if args.get("veg_only"):
            bits.append("veg only")
        if args.get("min_rating") is not None:
            bits.append(f"rated {args['min_rating']}+")
        if args.get("max_price") is not None:
            bits.append(f"under {_money(args['max_price'])}")
        if args.get("max_eta") is not None:
            bits.append(f"within {args['max_eta']} min")
        return "Search restaurants" + (" · " + ", ".join(bits) if bits else "")

    if name == "get_menu":
        rid = args.get("restaurant_id", "")
        suffix = " · safe dishes only" if args.get("only_safe") else ""
        return f"Open menu {rid}{suffix}"

    if name == "add_to_cart":
        bits = [f"{args.get('dish_id', '?')} × {args.get('qty', 1)}"]
        avoid = args.get("avoid_allergens") or []
        if avoid:
            bits.append("avoid " + ", ".join(str(a) for a in avoid))
        if args.get("replace"):
            bits.append("replace quantity")
        return "Add to cart · " + ", ".join(bits)

    if name == "view_cart":
        return "View cart"

    if name == "preview_order":
        return "Preview order" + (" · high-value approved" if args.get("approved") else "")

    if name == "place_order":
        return "Place order"

    if name == "track_order":
        return f"Track order #{args.get('order_id', '?')}"

    if name == "cancel_order":
        return f"Cancel order #{args.get('order_id', '?')}"

    return name.replace("_", " ").capitalize()


def _plural(n, word: str) -> str:
    if n == 1:
        return f"1 {word}"
    suffix = "es" if word.endswith(("s", "sh", "ch", "x")) else "s"
    return f"{n} {word}{suffix}"


def describe_tool_result(name: str, result: dict) -> str:
    if not isinstance(result, dict):
        return "ok"
    error = result.get("error")
    if error:
        reasons = result.get("reasons") or []
        detail = f" ({', '.join(str(r) for r in reasons)})" if reasons else ""
        label = error.replace("_", " ")
        return f"Blocked: {label}{detail}"

    if name == "search_restaurants":
        return f"{_plural(result.get('count', len(result.get('restaurants', []))), 'restaurant')} found"
    if name == "get_menu":
        return f"{_plural(result.get('count', len(result.get('menu', []))), 'dish')} on menu"
    if name in ("add_to_cart", "view_cart"):
        total = _money(result.get("total", 0))
        count = _plural(result.get("item_count", len(result.get("items", []))), "item")
        return f"{count} · {total} total"
    if name == "preview_order":
        bits = [f"confirmation ready · {_money(result.get('total', 0))}"]
        if result.get("eta_minutes"):
            bits.append(f"~{result['eta_minutes']} min")
        return " · ".join(bits)
    if name == "place_order":
        order = result.get("order") or {}
        return f"Order #{order.get('order_id', '?')} placed · {order.get('status', 'PLACED')}"
    if name in ("track_order", "cancel_order"):
        order = result.get("order") or {}
        return f"Order #{order.get('order_id', '?')} · {order.get('status', '')}".strip()
    return "ok"
