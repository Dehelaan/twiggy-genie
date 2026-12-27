"""Genie agent: a LangGraph StateGraph over the shared MCP tools.

The graph is checkpointed to SQLite (`checkpoints.db`) per user, giving
durable multi-turn memory. Runtime context (chat model, MCP session, SSE event
queue, system prompt) is passed via config["configurable"].
"""
import asyncio
import os
from typing import AsyncIterator

from langchain_core.messages import HumanMessage
from langgraph.errors import GraphRecursionError
from sqlalchemy.orm import Session

from app.agent import memory
from app.agent.format import explain_error
from app.agent.graph import CHECKPOINT_DB, _call_tool, build_graph
from app.agent.llm import build_chat_model, model_name, provider_name
from app.agent.mcp_client import GenieMCPSession
from app.agent.prompts import build_system_instruction

import re

# Any negation anywhere disqualifies a message, even alongside "yes".
NEGATION_RE = re.compile(
    r"\b(no|not|nope|nah|na|never|don't|dont|do not|won't|wont|will not|"
    r"can't|cant|cannot|stop|cancel|hold|wait|later|nahi|nahin|mat)\b",
    re.I,
)
# Only short, unambiguous confirmations are accepted (an optional echoed amount
# must match the amount shown; that check lives in the graph).
CONFIRM_RE = re.compile(
    r"^\s*(?:"
    r"yes|yeah|yep|yup|ya|haan|haa|han|"
    r"(?:yes|haan|haa|sure|okay|ok|i)\s*[,.]?\s*"
    r"(?:please|confirm|approve|place it|place the order|go ahead|proceed|order it|"
    r"do it|kar do|order kar do)|"
    r"yes\s*[,.]?\s*i\s+confirm|"
    r"confirm|confirmed|i confirm|"
    r"place it|place the order|go ahead|proceed|order it|kar do|order kar do|"
    r"approve|approved|i approve"
    r")"
    r"(?:\s*[,.]?\s*(?:for|of|at|total(?:ing)?|amount)?\s*(?:₹|rs\.?|inr)?\s*[\d,]+)?"
    r"\s*[.!?]*\s*$",
    re.I,
)
AMOUNT_RE = re.compile(r"(?:₹|rs\.?|inr)?\s*([\d,]+)\s*$", re.I)
MAX_CONFIRM_CHARS = 60
MAX_CONFIRM_WORDS = 8
VAGUE_RE = re.compile(
    r"^\s*(something nice|surprise me|anything|make it two|make it 2|something|"
    r"order something|kuch bhi)\s*[.!?]*$",
    re.I,
)


def mentioned_amount(message: str) -> int | None:
    """Return the rupee amount echoed in a short confirmation, if any."""
    match = AMOUNT_RE.search((message or "").strip())
    return int(match.group(1).replace(",", "")) if match else None


def is_explicit_confirmation(message: str) -> bool:
    text = (message or "").strip()
    if not text or len(text) > MAX_CONFIRM_CHARS or len(text.split()) > MAX_CONFIRM_WORDS:
        return False
    if "?" in text or NEGATION_RE.search(text):
        return False
    return bool(CONFIRM_RE.match(text))


def clarification_hint(message: str, cart: dict) -> str:
    text = (message or "").strip()
    if not VAGUE_RE.match(text):
        return ""
    if re.search(r"make it (two|2)", text, re.I) and (cart.get("item_count") or 0) == 0:
        return "The cart is empty. Ask ONE question: which dish they want two of."
    return "The request is vague. Ask ONE question about cuisine, dish or mood, then stop."


class GenieAgent:
    def __init__(self, chat_model=None):
        self.chat_model = chat_model or build_chat_model()

    async def run(
        self, db: Session, user, token: str, message: str
    ) -> AsyncIterator[dict]:
        profile = user.profile
        queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue()

        async with GenieMCPSession(token) as session:
            tools = (await session.list_tools()).tools
            tool_defs = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description or "",
                        "parameters": t.inputSchema or {"type": "object", "properties": {}},
                    },
                }
                for t in tools
            ]
            cart = await _call_tool(session, "view_cart", {})
            system_instruction = build_system_instruction(
                profile, cart, memory.preference_summary(db, user.id),
                clarification_hint(message, cart),
            )
            confirmed = is_explicit_confirmation(message)
            config = {
                "configurable": {
                    "thread_id": f"user:{user.id}",
                    "chat_model": self.chat_model,
                    "tool_defs": tool_defs,
                    "tool_names": {t.name for t in tools},
                    "mcp_session": session,
                    "system_instruction": system_instruction,
                    "confirmed": confirmed,
                    "message": message,
                    "event_queue": queue,
                },
                "recursion_limit": 16,
            }

            async def run_graph():
                try:
                    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
                    async with AsyncSqliteSaver.from_conn_string(CHECKPOINT_DB) as saver:
                        graph = build_graph(saver)
                        result = await graph.ainvoke(
                            {
                                # Only per-turn keys are passed here; the pending
                                # confirmation and high-value approval live in the
                                # checkpoint and must survive between turns.
                                "messages": [HumanMessage(content=message)],
                                "confirmed": confirmed,
                                "placed_order_id": None,
                                "tool_calls": 0,
                                "usage": {},
                            },
                            config=config,
                        )
                    await queue.put(("done", {
                        "usage": result.get("usage") or {},
                        "tool_calls": result.get("tool_calls", 0),
                        "order_id": result.get("placed_order_id"),
                    }))
                except GraphRecursionError:
                    text = "I ran out of steps while working on that. Could you try a shorter request?"
                    for i in range(0, len(text), 90):
                        await queue.put(("delta", {"text": text[i:i + 90]}))
                    await queue.put(("done", {"usage": {}, "tool_calls": 0, "order_id": None}))
                except BaseException as exc:
                    await queue.put(("error", {"message": explain_error(exc)}))

            task = asyncio.create_task(run_graph())
            while True:
                kind, data = await queue.get()
                if kind == "done":
                    yield {"type": "done", "data": data}
                    break
                if kind == "error":
                    yield {"type": "error", "data": data}
                    break
                yield {"type": kind, "data": data}
            await task


async def track_live_events(db: Session, user, order_id: int, max_seconds: int | None = None):
    """G3: separate SSE stream for live order status."""
    if max_seconds is None:
        max_seconds = int(os.getenv("GENIE_TRACK_SECONDS", "60"))
    from app.services import orders as order_svc
    last = None
    for _ in range(max_seconds):
        data = order_svc.track_order(db, user, order_id)
        status = data.get("status")
        if status != last:
            last = status
            yield {"type": "order_status", "data": data}
        if status in ("DELIVERED", "CANCELLED", "OUT_FOR_DELIVERY"):
            return
        await asyncio.sleep(1)
