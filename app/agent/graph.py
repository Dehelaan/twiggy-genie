"""LangGraph state machine for Genie.

Nodes:
    START ─► agent ─► (tool_calls?) ─► tools ─► agent
                  └─► END

Conversation history is checkpointed to SQLite via SqliteSaver, keyed by
`thread_id = user:<id>`, so multi-turn context survives server restarts.
All runtime context (chat model, MCP session, event queue, system prompt) is
passed through `config["configurable"]` and is never checkpointed.
"""
import json
from pathlib import Path
from typing import Annotated, TypedDict

from langchain_core.messages import SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph, add_messages

from app.agent.format import describe_tool_call, describe_tool_result
from app.agent.llm import ainvoke_with_retry

CART_TOOLS = {"add_to_cart", "view_cart", "clear_cart"}
ROOT = Path(__file__).resolve().parents[2]
CHECKPOINT_DB = str(ROOT / "checkpoints.db")


class GenieState(TypedDict):
    messages: Annotated[list, add_messages]
    confirmed: bool
    preview_seen: bool
    placed_order_id: int | None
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


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            (p.get("text", "") if isinstance(p, dict) else str(p))
            for p in content
        )
    return str(content or "")


async def agent_node(state: GenieState, config):
    cfg = config["configurable"]
    model = cfg["chat_model"].bind_tools(cfg["tool_defs"])
    messages = [SystemMessage(content=cfg["system_instruction"])] + state["messages"]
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
    confirmed = cfg.get("confirmed", False)
    preview_seen = state.get("preview_seen", False)
    placed_order_id = state.get("placed_order_id")
    tool_calls = state.get("tool_calls", 0)
    replies = []

    for call in state["messages"][-1].tool_calls:
        name, args, call_id = call["name"], call["args"], call["id"]
        tool_calls += 1
        if name not in cfg["tool_names"]:
            result = {"ok": False, "error": "unknown_tool"}
        elif name == "place_order" and not (confirmed and preview_seen):
            # Code-level gate: no order without explicit "yes" and a preview.
            result = {
                "ok": False,
                "error": "confirmation_required",
                "message": "Please confirm with 'yes' before I place the order.",
            }
        else:
            result = await _call_tool(session, name, args)

        emit(config, "tool_call", {
            "name": name, "args": args, "label": describe_tool_call(name, args),
        })
        emit(config, "tool_result", {
            "name": name,
            "blocked": result.get("error") in ("confirmation_required", "unknown_tool"),
            "summary": describe_tool_result(name, result),
            "result": result,
        })

        if name == "preview_order" and result.get("ok"):
            preview_seen = True
            emit(config, "preview", result)
        if name == "place_order" and result.get("ok"):
            placed_order_id = (result.get("order") or {}).get("order_id")
        if name in CART_TOOLS or name.startswith(("set_", "remove_")):
            emit(config, "cart", await _call_tool(session, "view_cart", {}))

        replies.append(ToolMessage(
            content=json.dumps(result), tool_call_id=call_id, name=name,
        ))

    return {
        "messages": replies,
        "preview_seen": preview_seen,
        "placed_order_id": placed_order_id,
        "tool_calls": tool_calls,
    }


def should_continue(state: GenieState):
    return "tools" if getattr(state["messages"][-1], "tool_calls", None) else END


def build_graph(checkpointer=None):
    builder = StateGraph(GenieState)
    builder.add_node("agent", agent_node)
    builder.add_node("tools", tools_node)
    builder.add_edge(START, "agent")
    builder.add_conditional_edges("agent", should_continue)
    builder.add_edge("tools", "agent")
    return builder.compile(checkpointer=checkpointer)
