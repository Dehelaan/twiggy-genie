"""Genie's tool-calling loop over the shared MCP server.

Every tool call goes through the real /mcp endpoint with the user's bearer
token. Guardrails are enforced in the MCP/commerce layer AND here (the
confirmation-before-order gate is code, not just a prompt instruction).
"""
import asyncio
import json
import os
import re
from typing import AsyncIterator

from sqlalchemy.orm import Session

from app.agent import memory
from app.agent.llm import GeminiLLM, LLMClient
from app.agent.format import describe_tool_call, describe_tool_result
from app.agent.mcp_client import GenieMCPSession
from app.agent.prompts import build_system_instruction

MAX_TOOL_ROUNDS = 8
CONFIRM_RE = re.compile(
    r"\b(yes|yeah|yep|ya|haan|confirm|confirmed|place it|place the order|"
    r"go ahead|proceed|order it|kar do|order kar do)\b",
    re.I,
)
VAGUE_RE = re.compile(
    r"^\s*(something nice|surprise me|anything|make it two|make it 2|something|"
    r"order something|kuch bhi)\s*[.!?]*$",
    re.I,
)


def is_explicit_confirmation(message: str) -> bool:
    return bool(CONFIRM_RE.search(message or ""))


def clarification_hint(message: str, cart: dict) -> str:
    text = (message or "").strip()
    if not VAGUE_RE.match(text):
        return ""
    if re.search(r"make it (two|2)", text, re.I) and (cart.get("item_count") or 0) == 0:
        return "The cart is empty. Ask ONE question: which dish they want two of."
    return "The request is vague. Ask ONE question about cuisine, dish or mood, then stop."


async def _stream_text(text: str, chunk: int = 90) -> AsyncIterator[dict]:
    """Emit readable streaming deltas for SSE."""
    if not text:
        return
    for i in range(0, len(text), chunk):
        yield {"type": "delta", "data": {"text": text[i:i + chunk]}}
        await asyncio.sleep(0)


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


class GenieAgent:
    def __init__(self, llm: LLMClient | None = None):
        self.llm = llm or GeminiLLM()

    async def run(
        self, db: Session, user, token: str, message: str
    ) -> AsyncIterator[dict]:
        profile = user.profile
        history = memory.get_history(user.id)
        contents: list[dict] = []

        for turn in history:
            contents.append({"role": turn["role"], "parts": [{"text": turn["text"]}]})

        async with GenieMCPSession(token) as session:
            tools = (await session.list_tools()).tools
            tool_defs = [
                {"name": t.name, "description": t.description or "", "inputSchema": t.inputSchema}
                for t in tools
            ]
            tool_names = {t.name for t in tools}

            cart = await _call_tool(session, "view_cart", {})
            prefix = build_system_instruction(
                profile, cart, memory.preference_summary(db, user.id),
                clarification_hint(message, cart),
            )

            contents.append({"role": "user", "parts": [{"text": message}]})
            memory.append_message(user.id, "user", message)

            confirmed = is_explicit_confirmation(message)
            preview_seen = False
            placed_order_id = None
            usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            tool_call_count = 0

            for _ in range(MAX_TOOL_ROUNDS):
                response = await self.llm.generate(contents, prefix, tool_defs)
                for k, v in (response.usage or {}).items():
                    usage[k] = usage.get(k, 0) + (v or 0)

                if not response.function_calls:
                    final_text = response.text or "I couldn't complete that. Could you clarify?"
                    async for delta in _stream_text(final_text):
                        yield delta
                    memory.append_message(user.id, "model", final_text)
                    yield {
                        "type": "done",
                        "data": {
                            "usage": usage,
                            "tool_calls": tool_call_count,
                            "order_id": placed_order_id,
                        },
                    }
                    break

                model_parts = [
                    {"call": {
                        "name": c["name"], "args": c["args"], "id": c.get("id"),
                        "thought_signature": c.get("thought_signature"),
                    }}
                    for c in response.function_calls
                ]
                contents.append({"role": "model", "parts": model_parts})
                result_parts = []

                for call in response.function_calls:
                    name, args = call["name"], call["args"]
                    tool_call_count += 1
                    if name not in tool_names:
                        result = {"ok": False, "error": "unknown_tool"}
                    elif name == "place_order" and not (confirmed and preview_seen):
                        # Code-level gate: no order without explicit user "yes"
                        # and a cart preview produced in this turn.
                        result = {
                            "ok": False,
                            "error": "confirmation_required",
                            "message": "Please confirm with 'yes' before I place the order.",
                        }
                    else:
                        result = await _call_tool(session, name, args)

                    yield {
                        "type": "tool_call",
                        "data": {"name": name, "args": args, "label": describe_tool_call(name, args)},
                    }
                    yield {
                        "type": "tool_result",
                        "data": {
                            "name": name,
                            "blocked": result.get("error") in ("confirmation_required", "unknown_tool"),
                            "summary": describe_tool_result(name, result),
                            "result": result,
                        },
                    }
                    result_parts.append({
                        "result": {"name": name, "data": result, "id": call.get("id")}
                    })

                    if name == "preview_order" and result.get("ok"):
                        preview_seen = True
                        yield {"type": "preview", "data": result}

                    if name == "place_order" and result.get("ok"):
                        placed_order_id = (result.get("order") or {}).get("order_id")

                    if name in ("add_to_cart", "view_cart", "clear_cart") or (
                        name.startswith("set_") or name.startswith("remove_")
                    ):
                        cart = await _call_tool(session, "view_cart", {})
                        yield {"type": "cart", "data": cart}

                contents.append({"role": "user", "parts": result_parts})
            else:
                text = "I ran out of steps while working on that. Could you try a shorter request?"
                async for delta in _stream_text(text):
                    yield delta
                memory.append_message(user.id, "model", text)
                yield {"type": "done", "data": {"usage": usage, "tool_calls": tool_call_count, "order_id": placed_order_id}}
                return

        # G3: push live order status updates into the chat after placement.
        if placed_order_id is not None:
            async for event in self._track_live(db, user, placed_order_id):
                yield event

    async def _track_live(
        self, db: Session, user, order_id: int,
        max_seconds: int | None = None,
    ):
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
            if status in ("DELIVERED", "CANCELLED"):
                return
            await asyncio.sleep(1)
