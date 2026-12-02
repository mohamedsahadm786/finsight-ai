"""
Shared client for hosted LLM calls (OpenAI or OpenRouter).

Every agent that talks to a hosted model goes through this module so the
key, base URL and model names are configured in one place.

- An OpenAI key (sk-...) talks to api.openai.com.
- An OpenRouter key (sk-or-...) switches to https://openrouter.ai/api/v1
  automatically, so the same code can reach Llama 3.1 8B and GPT-4o-mini.

Model roles:
- "report": Agent 6 report narrative          (default gpt-4o-mini)
- "fast":   HyDE hypothetical answer + RAGAS  (default gpt-4o-mini)
- "llama":  Agent 2 ratio extraction + chat   (default Llama 3.1 8B Instruct)
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Optional

from backend.app.config import get_settings

logger = logging.getLogger(__name__)

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"

_client = None
_client_lock = threading.Lock()


def _settings():
    return get_settings()


def has_llm_key() -> bool:
    return bool(_settings().OPENAI_API_KEY.strip())


def is_openrouter() -> bool:
    s = _settings()
    if s.LLM_BASE_URL:
        return "openrouter.ai" in s.LLM_BASE_URL
    return s.OPENAI_API_KEY.strip().startswith("sk-or-")


def get_base_url() -> Optional[str]:
    s = _settings()
    if s.LLM_BASE_URL:
        return s.LLM_BASE_URL.rstrip("/")
    if s.OPENAI_API_KEY.strip().startswith("sk-or-"):
        return OPENROUTER_BASE_URL
    return None  # OpenAI default


def model_for(role: str) -> str:
    """Return the model id for a role, with sensible per-provider defaults."""
    s = _settings()
    openrouter = is_openrouter()
    if role == "report":
        return s.LLM_REPORT_MODEL or ("openai/gpt-4o-mini" if openrouter else "gpt-4o-mini")
    if role == "fast":
        return s.LLM_FAST_MODEL or ("openai/gpt-4o-mini" if openrouter else "gpt-4o-mini")
    if role == "llama":
        # Plain OpenAI does not serve Llama, so fall back to gpt-4o-mini there.
        return s.LLM_LLAMA_MODEL or (
            "meta-llama/llama-3.1-8b-instruct" if openrouter else "gpt-4o-mini"
        )
    raise ValueError(f"Unknown LLM role: {role}")


def get_client():
    """Return a cached OpenAI-compatible client, or None if no key is set."""
    global _client
    if not has_llm_key():
        return None
    if _client is None:
        with _client_lock:
            if _client is None:
                from openai import OpenAI

                s = _settings()
                kwargs: dict[str, Any] = {
                    "api_key": s.OPENAI_API_KEY.strip(),
                    "timeout": s.LLM_TIMEOUT_SECONDS,
                    "max_retries": 2,
                }
                base_url = get_base_url()
                if base_url:
                    kwargs["base_url"] = base_url
                if is_openrouter():
                    # Optional attribution headers recommended by OpenRouter.
                    kwargs["default_headers"] = {
                        "HTTP-Referer": s.FRONTEND_URL or "https://github.com/mohamedsahadm786/finsight-ai",
                        "X-Title": "FinSight AI",
                    }
                _client = OpenAI(**kwargs)
    return _client


def chat(
    role: str,
    messages: list[dict[str, str]],
    temperature: float = 0.2,
    max_tokens: int = 512,
    json_mode: bool = False,
) -> tuple[str, int]:
    """
    Run one chat completion and return (text, total_tokens).

    Raises RuntimeError if no key is configured; callers decide on fallbacks.
    """
    client = get_client()
    if client is None:
        raise RuntimeError("OPENAI_API_KEY is not set")

    model = model_for(role)
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}

    try:
        response = client.chat.completions.create(**kwargs)
    except Exception as e:
        # Some providers behind OpenRouter reject response_format; retry without it.
        if json_mode and ("response_format" in str(e) or "json" in str(e).lower()):
            logger.warning(f"{model}: JSON mode rejected ({e}); retrying without it")
            kwargs.pop("response_format", None)
            response = client.chat.completions.create(**kwargs)
        else:
            raise

    text = (response.choices[0].message.content or "").strip()
    tokens = response.usage.total_tokens if getattr(response, "usage", None) else 0
    return text, int(tokens or 0)


def llama_backend() -> str:
    """
    Decide how the "LLaMA" steps (ratio extraction, chat answers) run:
    "api", "local" or "mock".
    """
    s = _settings()
    if not s.USE_REAL_LLAMA:
        return "mock"
    backend = (s.LLAMA_BACKEND or "api").strip().lower()
    if backend == "api":
        return "api" if has_llm_key() else "mock"
    if backend == "local":
        return "local"
    return "mock"
