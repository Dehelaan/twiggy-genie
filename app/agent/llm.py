"""LLM adapter for Genie (Gemini by default, injectable for offline tests)."""
import asyncio
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")


@dataclass
class LLMResponse:
    text: str | None = None
    function_calls: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=dict)


class LLMClient:
    async def generate(
        self, contents: list[dict], system_instruction: str, tools: list[dict]
    ) -> LLMResponse:
        raise NotImplementedError


class GeminiLLM(LLMClient):
    def __init__(self, api_key: str | None = None, model: str | None = None):
        key = api_key or os.getenv("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not set (put it in .env or the environment)")
        from google import genai
        from google.genai import types
        self._types = types
        self.client = genai.Client(api_key=key)
        self.model = model or os.getenv("GEMINI_MODEL") or MODEL

    def _to_parts(self, parts: list[dict]):
        t = self._types
        out = []
        for p in parts:
            if "text" in p:
                out.append(t.Part(text=p["text"]))
            elif "call" in p:
                c = p["call"]
                out.append(t.Part(
                    function_call=t.FunctionCall(name=c["name"], args=c["args"]),
                    thought_signature=c.get("thought_signature"),
                ))
            elif "result" in p:
                r = p["result"]
                out.append(t.Part(function_response=t.FunctionResponse(
                    name=r["name"],
                    response={"result": json.dumps(r["data"])},
                    id=r.get("id"),
                )))
        return out

    async def generate(
        self, contents: list[dict], system_instruction: str, tools: list[dict]
    ) -> LLMResponse:
        t = self._types
        gemini_contents = [
            t.Content(role=c["role"], parts=self._to_parts(c["parts"]))
            for c in contents
        ]
        declarations = [
            t.FunctionDeclaration(
                name=tool["name"],
                description=tool.get("description") or "",
                parameters_json_schema=tool.get("inputSchema") or {
                    "type": "object", "properties": {},
                },
            )
            for tool in tools
        ]
        config = t.GenerateContentConfig(
            system_instruction=system_instruction,
            tools=[t.Tool(function_declarations=declarations)],
            temperature=0.2,
            automatic_function_calling=t.AutomaticFunctionCallingConfig(disable=True),
        )
        resp = None
        for attempt in range(5):
            try:
                resp = await self.client.aio.models.generate_content(
                    model=self.model, contents=gemini_contents, config=config
                )
                break
            except Exception as exc:
                msg = str(exc)
                transient = any(k in msg for k in (
                    "429", "RESOURCE_EXHAUSTED", "503", "UNAVAILABLE", "500", "INTERNAL"
                ))
                if transient and attempt < 4:
                    await asyncio.sleep(2 * (2 ** attempt))
                    continue
                raise
        if resp is None:
            raise RuntimeError("Gemini returned no response")
        # Gemini 3.x stores thought_signature on the Part, not on FunctionCall;
        # it must be replayed with the functionCall part on subsequent turns.
        signatures = []
        for candidate in (resp.candidates or []):
            content = getattr(candidate, "content", None)
            for part in (getattr(content, "parts", None) or []):
                if getattr(part, "function_call", None) is not None:
                    signatures.append(getattr(part, "thought_signature", None))

        calls = []
        for idx, c in enumerate(resp.function_calls or []):
            calls.append({
                "name": c.name,
                "args": dict(c.args or {}),
                "id": c.id,
                "thought_signature": signatures[idx] if idx < len(signatures) else None,
            })
        usage = {}
        meta = getattr(resp, "usage_metadata", None)
        if meta is not None:
            usage = {
                "prompt_tokens": getattr(meta, "prompt_token_count", 0) or 0,
                "completion_tokens": getattr(meta, "candidates_token_count", 0) or 0,
                "total_tokens": getattr(meta, "total_token_count", 0) or 0,
            }
        return LLMResponse(text=resp.text, function_calls=calls, usage=usage)
