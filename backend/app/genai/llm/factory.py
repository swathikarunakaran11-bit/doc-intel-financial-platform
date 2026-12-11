from typing import Any, Dict, Optional, Tuple

from backend.app.core.config import settings
from backend.app.genai.llm.base import BaseLLMProvider, LLMConfig, LLMNotConfiguredError
from backend.app.genai.llm.providers import (
    AnthropicProvider,
    GeminiProvider,
    OpenAICompatibleProvider,
)

DEFAULT_MODELS = {
    "gemini": "gemini-3.5-flash-lite",
    "openai": "gpt-4o-mini",
    "groq": "llama-3.3-70b-versatile",
    "openrouter": "google/gemini-2.0-flash-001",
    "anthropic": "claude-3-5-haiku-latest",
}


_PLACEHOLDER_KEYS = {"your_actual_api_key", "changeme", "placeholder", "none", "null"}


def _clean_key(raw: str) -> str:
    val = (raw or "").strip()
    if not val or val.lower() in _PLACEHOLDER_KEYS or val.startswith("<"):
        return ""
    return val


def _resolve_provider_and_key() -> Tuple[Optional[str], str]:
    pref = (settings.LLM_PROVIDER or "auto").strip().lower()
    key_map = {
        "gemini": _clean_key(settings.GEMINI_API_KEY),
        "openai": _clean_key(settings.OPENAI_API_KEY),
        "groq": _clean_key(settings.GROQ_API_KEY),
        "openrouter": _clean_key(settings.OPENROUTER_API_KEY),
        "anthropic": _clean_key(settings.ANTHROPIC_API_KEY),
    }

    if pref != "auto":
        return pref, key_map.get(pref, "")

    for provider_name in ("gemini", "openai", "groq", "openrouter", "anthropic"):
        if key_map.get(provider_name):
            return provider_name, key_map[provider_name]
    return None, ""


def get_llm_status() -> Dict[str, Any]:
    """Return non-sensitive LLM configuration status for UI and diagnostics."""
    provider, api_key = _resolve_provider_and_key()
    configured = bool(provider and api_key)
    model = settings.LLM_MODEL.strip() or (DEFAULT_MODELS.get(provider or "", "") if provider else "")

    setup_message = None
    if not configured:
        requested = (settings.LLM_PROVIDER or "auto").strip().lower()
        if requested != "auto":
            env_var = f"{requested.upper()}_API_KEY"
            setup_message = (
                f"LLM provider '{requested}' is selected, but {env_var} is not set. "
                f"Set {env_var} in your environment or .env file and restart or reload configuration."
            )
        else:
            setup_message = (
                "No cloud LLM API key is configured. Set GEMINI_API_KEY, OPENAI_API_KEY, "
                "GROQ_API_KEY, OPENROUTER_API_KEY, or ANTHROPIC_API_KEY in .env to enable "
                "GenAI summarization, RAG Q&A, comparison narratives, and agent explanations."
            )

    return {
        "configured": configured,
        "provider": provider or "unconfigured",
        "model": model or "unconfigured",
        "embedding_model": settings.EMBEDDING_MODEL,
        "timeout_seconds": settings.LLM_TIMEOUT_SECONDS,
        "max_retries": settings.LLM_MAX_RETRIES,
        "setup_message": setup_message,
    }


def get_llm_provider() -> BaseLLMProvider:
    """Instantiate the configured cloud LLM provider adapter or raise LLMNotConfiguredError."""
    provider, api_key = _resolve_provider_and_key()
    if not provider or not api_key:
        status = get_llm_status()
        raise LLMNotConfiguredError(status["setup_message"])

    model = settings.LLM_MODEL.strip() or DEFAULT_MODELS.get(provider, "")
    config = LLMConfig(
        provider=provider,
        model=model,
        api_key=api_key,
        base_url=settings.LLM_BASE_URL.strip(),
        timeout_seconds=settings.LLM_TIMEOUT_SECONDS,
        max_retries=settings.LLM_MAX_RETRIES,
        temperature=settings.LLM_TEMPERATURE,
    )

    if provider == "gemini":
        return GeminiProvider(config)
    if provider == "anthropic":
        return AnthropicProvider(config)
    if provider in ("openai", "groq", "openrouter"):
        return OpenAICompatibleProvider(config)

    raise LLMNotConfiguredError(
        f"Unsupported LLM_PROVIDER '{provider}'. Supported values: auto, gemini, openai, groq, openrouter, anthropic."
    )
