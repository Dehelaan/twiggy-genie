"""Provider-agnostic chat model via LangChain's init_chat_model.

Set LLM_PROVIDER (google_genai | openai | anthropic | ...) and LLM_MODEL in
.env to switch models. GEMINI_API_KEY / GEMINI_MODEL remain supported for
backwards compatibility.
"""
import asyncio
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

DEFAULT_PROVIDER = "google_genai"
DEFAULT_MODEL = "gemini-3.1-flash-lite"


def provider_name() -> str:
    raw = (os.getenv("LLM_PROVIDER") or DEFAULT_PROVIDER).lower()
    return {"gemini": "google_genai", "google": "google_genai"}.get(raw, raw)


def model_name() -> str:
    return (
        os.getenv("LLM_MODEL")
        or os.getenv("GEMINI_MODEL")
        or DEFAULT_MODEL
    )


MODEL = model_name()


def build_chat_model():
    """Return a LangChain BaseChatModel bound to the configured provider."""
    provider = provider_name()
    model = model_name()
    if provider == "google_genai":
        # langchain-google-genai looks for GOOGLE_API_KEY; keep .env's
        # GEMINI_API_KEY working without duplicating the secret.
        os.environ.setdefault("GOOGLE_API_KEY", os.getenv("GEMINI_API_KEY") or "")
    from langchain.chat_models import init_chat_model
    return init_chat_model(f"{provider}:{model}", temperature=0.2)


async def ainvoke_with_retry(model, messages, max_attempts: int = 4):
    """Retry transient provider errors (429 / 503) with short backoff."""
    for attempt in range(max_attempts):
        try:
            return await model.ainvoke(messages)
        except Exception as exc:
            msg = str(exc)
            transient = any(k in msg for k in (
                "429", "RESOURCE_EXHAUSTED", "503", "UNAVAILABLE", "500", "INTERNAL"
            ))
            if transient and attempt < max_attempts - 1:
                await asyncio.sleep(2 * (2 ** attempt))
                continue
            raise
