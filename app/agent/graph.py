"""LangGraph state machine for Genie.

Nodes:
    START ─► agent ─► (tool_calls?) ─► tools ─► agent
                   └─► finalize ─► END

Conversation history and the pending confirmation are checkpointed to SQLite
via SqliteSaver, keyed by `thread_id = user:<id>`, so multi-turn context
survives server restarts. All runtime context (chat model, MCP session, event
queue, system prompt) is passed through `config["configurable"]` and is never
checkpointed.
"""
import json
import os
import tempfile
from pathlib import Path
from typing import Annotated, TypedDict

from langchain_core.messages import SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph, add_messages

from app.agent.format import describe_tool_call, describe_tool_result
from app.agent.llm import ainvoke_with_retry
from app.services.guardrails import HIGH_VALUE_THRESHOLD

CART_TOOLS = {"add_to_cart", "view_cart", "clear_cart"}
CART_WRITE_TOOLS = {"add_to_cart", "clear_cart", "set_qty", "remove_item"}
ROOT = Path(__file__).resolve().parents[2]
# On Vercel the app directory is read-only; keep checkpoints in /tmp instead.
if os.getenv("VERCEL") or not os.access(ROOT, os.W_OK):
    CHECKPOINT_DB = str(Path(tempfile.gettempdir()) / "checkpoints.db")
else:
    CHECKPOINT_DB = str(ROOT / "checkpoints.db")


class GenieState(TypedDict):
    messages: Annotated[list, add_messages]
    confirmed: bool
    preview_seen: bool
    placed_order_id: int | None
    # Confirmation created before asking the user to say "yes". Any cart edit
    # clears these fields; only this exact confirmation id may be placed.
    pending_confirmation_id: str | None
    pending_total: int | None
    pending_cart_version: int | None
    # Exact amount shown to the user for carts above HIGH_VALUE_THRESHOLD.
    approval_pending: bool
    high_value_amount: int | None
    approval_cart_version: int | None
    approval_amount_shown: bool
    tool_calls: int
    usage: dict


def emit(config, kind: str, data: dict) -> None:
    queue = config.get("configurable", {}).get("event_queue")
    if queue is not None:
        queue.put_nowait((kind, data))


async def _call_tool(session, name: str, args: dict) -> dict:
    result = await session.call_tool(name, args)
    if result.structuredContent is not None:
        return result.structuredContent
    if result.content:
        try:
            return json.loads(result.content[0].text)
        except (ValueError, AttributeError):
            return {"ok": True, "text": result.content[0].text}
    return {"ok": False, "error": "empty_tool_result"}


def _emit_tool_trace(config, name: str, args: dict, result: dict) -> None:
    emit(config, "tool_call", {
        "name": name, "args": args, "label": describe_tool_call(name, args),
    })
    emit(config, "tool_result", {
        "name": name,
        "blocked": result.get("error") in (
            "confirmation_required", "confirmation_locked",
            "cart_change_blocked", "approval_required", "unknown_tool",
        ),
        "summary": describe_tool_result(name, result),
        "result": result,
    })


async def _run_tool(session, name: str, args: dict) -> dict:
    return await _call_tool(session, name, args)


async def _live_cart(session) -> dict:
    result = await _call_tool(session, "view_cart", {})
    return result if result.get("ok") else {}


def _is_confirmed(state: GenieState, config) -> bool:
    cfg = config.get("configurable", {})
    return bool(cfg.get("confirmed", False) or state.get("confirmed", False))


def _amount_matches(state: GenieState, config) -> bool:
    """If the user echoed an amount, it must match the exact amount shown."""
    from app.agent.agent import mentioned_amount
    amount = mentioned_amount(config.get("configurable", {}).get("message", ""))
    if amount is None:
        return True
    expected = (
        state.get("high_value_amount") if state.get("approval_pending")
        else state.get("pending_total")
    )
    return expected is not None and amount == expected


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            (p.get("text", "") if isinstance(p, dict) else str(p))
            for p in content
        )
    return str(content or "")


def _confirmation_context(state: GenieState, config) -> str:
    """Tell the model exactly which confirmation/amount the user saw."""
    confirmed = _is_confirmed(state, config)
    pending_id = state.get("pending_confirmation_id")
    pending_total = state.get("pending_total")
    approval_pending = bool(state.get("approval_pending"))
    high_value_amount = state.get("high_value_amount")
    lines = []
    if confirmed:
        lines.append(
            "The user's current message is a short, clear confirmation of the "
            "cart you already showed them. Do NOT modify the cart in this turn."
        )
        if pending_id:
            lines.append(
                f"PENDING CONFIRMATION ID: {pending_id} (exact total Rs {pending_total}). "
                "Call place_order with exactly this confirmation_id; no other id is allowed."
            )
        if approval_pending and high_value_amount is not None:
            lines.append(
                f"HIGH-VALUE APPROVAL: the user was shown Rs {high_value_amount} "
                "(above Rs 2,000) and agreed. Call preview_order(approved=true) only if "
                "the cart total is still exactly that amount, then place_order with "
                "the returned confirmation_id."
            )
    else:
        if pending_id:
            lines.append(
                f"PREVIEW READY: confirmation_id {pending_id} for exact total Rs {pending_total}. "
                "Ask the user to confirm with 'yes'; do not change the cart after asking."
            )
        if approval_pending and high_value_amount is not None:
            lines.append(
                f"HIGH-VALUE APPROVAL REQUIRED: the cart total is Rs {high_value_amount} "
                "(above Rs 2,000). Show this exact amount and ask the user to approve it "
                "before ordering. Never call preview_order(approved=true) on your own."
            )
    return "\n".join(lines)


async def agent_node(state: GenieState, config):
    cfg = config["configurable"]
    model = cfg["chat_model"].bind_tools(cfg["tool_defs"])
    extra = _confirmation_context(state, config)
    instruction = cfg["system_instruction"] + ("\n\n" + extra if extra else "")
    messages = [SystemMessage(content=instruction)] + state["messages"]
    response = await ainvoke_with_retry(model, messages)

    usage = dict(state.get("usage") or {})
    meta = response.usage_metadata or {}
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        usage[key] = usage.get(key, 0) + (meta.get(key) or 0)

    if not response.tool_calls:
        text = _text_of(response.content) or "I couldn't complete that. Could you clarify?"
        for i in range(0, len(text), 90):
            emit(config, "delta", {"text": text[i:i + 90]})

    return {"messages": [response], "usage": usage}


async def tools_node(state: GenieState, config):
    cfg = config["configurable"]
    session = cfg["mcp_session"]
    confirmed = _is_confirmed(state, config)
    preview_seen = state.get("preview_seen", False)
    placed_order_id = state.get("placed_order_id")
    pending_confirmation_id = state.get("pending_confirmation_id")
    pending_total = state.get("pending_total")
    pending_cart_version = state.get("pending_cart_version")
    approval_pending = bool(state.get("approval_pending", False))
    high_value_amount = state.get("high_value_amount")
    approval_cart_version = state.get("approval_cart_version")
    approval_amount_shown = bool(state.get("approval_amount_shown", False))
    tool_calls = state.get("tool_calls", 0)
    replies = []

    live_cart = await _live_cart(session)
    cart_total = live_cart.get("total") or 0
    cart_version = live_cart.get("version")

    version_matches = (
        pending_cart_version is None or pending_cart_version == cart_version
    )
    approval_version_matches = (
        approval_cart_version is None or approval_cart_version == cart_version
    )
    # The user agreed to this exact high-value amount in the previous turn.
    amount_matches = _amount_matches(state, config)
    high_value_approved = bool(
        confirmed
        and amount_matches
        and approval_pending
        and high_value_amount is not None
        and high_value_amount == cart_total
        and cart_total > HIGH_VALUE_THRESHOLD
        and approval_version_matches
        and approval_amount_shown
    )
    # On a "yes" turn the cart is frozen to exactly what the user was shown.
    cart_frozen = bool(
        confirmed
        and amount_matches
        and version_matches
        and (high_value_approved or (pending_confirmation_id
                                     and pending_total == cart_total))
    )

    def invalidate_preview():
        nonlocal pending_confirmation_id, pending_total, pending_cart_version
        nonlocal approval_pending, high_value_amount, approval_cart_version
        nonlocal approval_amount_shown, preview_seen
        pending_confirmation_id = None
        pending_total = None
        pending_cart_version = None
        approval_pending = False
        high_value_amount = None
        approval_cart_version = None
        approval_amount_shown = False
        preview_seen = False

    for call in state["messages"][-1].tool_calls:
        name, args, call_id = call["name"], dict(call["args"] or {}), call["id"]
        tool_calls += 1
        if name not in cfg["tool_names"]:
            result = {"ok": False, "error": "unknown_tool"}
        elif confirmed and (name in CART_WRITE_TOOLS or name.startswith(("set_", "remove_"))):
            result = {
                "ok": False,
                "error": "cart_change_blocked",
                "message": "Your cart is locked for confirmation. Say 'no' first to edit it.",
            }
        elif name == "preview_order":
            if confirmed:
                # Only the pre-created preview may be used. A high-value cart
                # may mint an approved preview ONLY after the user agreed to
                # the exact amount previously shown.
                if args.get("approved"):
                    if high_value_approved:
                        result = await _run_tool(session, name, {"approved": True})
                        if result.get("ok"):
                            fresh = await _live_cart(session)
                            pending_confirmation_id = result.get("confirmation_id")
                            pending_total = result.get("total")
                            pending_cart_version = fresh.get("version")
                            # Keep the user's approval bound to this exact
                            # amount/version for the rest of the turn.
                            high_value_amount = result.get("total")
                            approval_cart_version = fresh.get("version")
                            approval_amount_shown = True
                            preview_seen = True
                            emit(config, "preview", result)
                        else:
                            result = {
                                "ok": False,
                                "error": "approval_required",
                                "message": "The cart no longer matches the amount you approved.",
                            }
                    else:
                        result = {
                            "ok": False,
                            "error": "approval_required",
                            "message": "Only the exact amount shown to the user may be approved.",
                        }
                else:
                    result = {
                        "ok": False,
                        "error": "confirmation_locked",
                        "message": "Use the confirmation id you were already shown.",
                    }
            elif args.get("approved"):
                # approved=true is never a value the model can set by itself.
                result = {
                    "ok": False,
                    "error": "approval_required",
                    "message": "Only the user can approve a total above Rs 2,000.",
                }
            else:
                result = await _run_tool(session, name, {"approved": False})
                if result.get("ok"):
                    fresh = await _live_cart(session)
                    pending_confirmation_id = result.get("confirmation_id")
                    pending_total = result.get("total")
                    pending_cart_version = fresh.get("version")
                    approval_pending = False
                    high_value_amount = None
                    preview_seen = True
                    emit(config, "preview", result)
                elif result.get("error") == "high_value_requires_approval":
                    invalidate_preview()
                    approval_pending = True
                    high_value_amount = result.get("total")
                    approval_cart_version = cart_version
                    approval_amount_shown = False
        elif name == "place_order":
            allowed = (
                confirmed
                and cart_frozen
                and pending_confirmation_id is not None
                and args.get("confirmation_id") == pending_confirmation_id
                and (cart_total <= HIGH_VALUE_THRESHOLD or high_value_approved)
            )
            if not allowed:
                result = {
                    "ok": False,
                    "error": "confirmation_required",
                    "message": "Please confirm with 'yes' the exact preview you were shown.",
                }
            else:
                result = await _run_tool(
                    session, name, {"confirmation_id": pending_confirmation_id}
                )
        else:
            result = await _run_tool(session, name, args)

        _emit_tool_trace(config, name, args, result)

        if name in CART_WRITE_TOOLS and result.get("ok"):
            invalidate_preview()
        if name == "place_order" and result.get("ok"):
            placed_order_id = (result.get("order") or {}).get("order_id")
            invalidate_preview()
        if name in CART_TOOLS or name.startswith(("set_", "remove_")):
            emit(config, "cart", await _call_tool(session, "view_cart", {}))

        replies.append(ToolMessage(
            content=json.dumps(result), tool_call_id=call_id, name=name,
        ))

    return {
        "messages": replies,
        "preview_seen": preview_seen,
        "placed_order_id": placed_order_id,
        "pending_confirmation_id": pending_confirmation_id,
        "pending_total": pending_total,
        "pending_cart_version": pending_cart_version,
        "approval_pending": approval_pending,
        "high_value_amount": high_value_amount,
        "approval_cart_version": approval_cart_version,
        "approval_amount_shown": approval_amount_shown,
        "tool_calls": tool_calls,
    }


async def finalize_node(state: GenieState, config):
    """Ensure a preview (or high-value amount ask) exists before inviting 'yes'."""
    cfg = config["configurable"]
    session = cfg["mcp_session"]
    if _is_confirmed(state, config) or state.get("placed_order_id"):
        return {}

    live_cart = await _live_cart(session)
    items = live_cart.get("items") or []
    total = live_cart.get("total") or 0
    version = live_cart.get("version")
    if not items or total <= 0:
        return {}

    pending_id = state.get("pending_confirmation_id")
    pending_total = state.get("pending_total")
    pending_version = state.get("pending_cart_version")
    preview_valid = bool(
        pending_id
        and pending_total == total
        and (pending_version is None or pending_version == version)
    )
    approval_already_shown = bool(
        state.get("approval_pending")
        and state.get("approval_amount_shown")
        and state.get("high_value_amount") == total
        and (state.get("approval_cart_version") is None
             or state.get("approval_cart_version") == version)
    )
    if preview_valid and (total <= HIGH_VALUE_THRESHOLD or approval_already_shown):
        return {}

    if total > HIGH_VALUE_THRESHOLD:
        # No confirmation id can be minted until the user agrees to this amount.
        result = await _run_tool(session, "preview_order", {"approved": False})
        _emit_tool_trace(config, "preview_order", {"approved": False}, result)
        if result.get("error") == "high_value_requires_approval":
            shown_total = result.get("total", total)
            agent_text = _text_of(state["messages"][-1].content)
            if str(shown_total) not in agent_text and f"{shown_total:,}" not in agent_text:
                message = (
                    f"Your order total is ₹{shown_total}, which is above ₹2,000. "
                    f"Please reply 'yes' to approve this exact amount (₹{shown_total}) "
                    "before I place the order."
                )
                for i in range(0, len(message), 90):
                    emit(config, "delta", {"text": message[i:i + 90]})
            emit(config, "preview", {
                "ok": True,
                "needs_approval": True,
                "total": shown_total,
                "items": live_cart.get("items", []),
                "eta_minutes": live_cart.get("items", [{}])[0].get("eta_minutes", 0),
            })
            return {
                "approval_pending": True,
                "high_value_amount": shown_total,
                "approval_cart_version": version,
                "approval_amount_shown": True,
                "pending_confirmation_id": None,
                "pending_total": None,
                "pending_cart_version": None,
                "preview_seen": False,
            }
        return {}

    result = await _run_tool(session, "preview_order", {"approved": False})
    _emit_tool_trace(config, "preview_order", {"approved": False}, result)
    if not result.get("ok"):
        return {}
    fresh = await _live_cart(session)
    emit(config, "preview", result)
    return {
        "pending_confirmation_id": result.get("confirmation_id"),
        "pending_total": result.get("total"),
        "pending_cart_version": fresh.get("version"),
        "approval_pending": False,
        "high_value_amount": None,
        "approval_cart_version": None,
        "approval_amount_shown": False,
        "preview_seen": True,
    }


def should_continue(state: GenieState):
    return "tools" if getattr(state["messages"][-1], "tool_calls", None) else "finalize"


def build_graph(checkpointer=None):
    builder = StateGraph(GenieState)
    builder.add_node("agent", agent_node)
    builder.add_node("tools", tools_node)
    builder.add_node("finalize", finalize_node)
    builder.add_edge(START, "agent")
    builder.add_conditional_edges("agent", should_continue)
    builder.add_edge("tools", "agent")
    builder.add_edge("finalize", END)
    return builder.compile(checkpointer=checkpointer)
