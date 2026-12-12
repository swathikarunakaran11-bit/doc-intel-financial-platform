import base64
import httpx
from typing import Any, Dict, List, Optional, Tuple

from backend.app.genai.llm.base import (
    BaseLLMProvider,
    LLMConfig,
    LLMInvalidResponseError,
    LLMRateLimitError,
    LLMResponse,
    LLMTimeoutError,
    LLMUnavailableError,
)


def _handle_http_status(response: httpx.Response, provider: str) -> Dict[str, Any]:
    """Convert non-2xx HTTP responses into typed LLMError exceptions without leaking keys."""
    status = response.status_code
    if status == 429:
        raise LLMRateLimitError(f"{provider} API rate limit exceeded (HTTP 429).")
    if status in (401, 403):
        raise LLMUnavailableError(
            f"{provider} API authentication failed (HTTP {status}). Verify your API key."
        )
    if status >= 500:
        detail = ""
        try:
            err_json = response.json()
            detail = str(err_json.get("error", {}).get("message") or "")[:200]
        except Exception:
            detail = ""
        suffix = f": {detail}" if detail else "."
        raise LLMUnavailableError(f"{provider} API server error (HTTP {status}){suffix}")
    if status >= 400:
        detail = ""
        try:
            err_json = response.json()
            detail = str(err_json.get("error", {}).get("message") or err_json)[:240]
        except Exception:
            detail = response.text[:240]
        raise LLMInvalidResponseError(f"{provider} API rejected request (HTTP {status}): {detail}")
    try:
        return response.json()
    except Exception as exc:
        raise LLMInvalidResponseError(f"{provider} returned non-JSON response body: {exc}") from exc


class GeminiProvider(BaseLLMProvider):
    """Google Gemini REST API adapter via httpx with automatic fallback on 503/404 model issues."""

    DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
    FALLBACK_MODELS = (
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-flash-lite-latest",
        "gemini-3.5-flash-lite",
    )

    @staticmethod
    def _encode_image_part(img_bytes: bytes, mime_type: str = "image/jpeg") -> Dict[str, Any]:
        """Encode multimodal image bytes via google.genai Part.from_bytes when installed, or inlineData dict."""
        try:
            from google.genai import types as genai_types  # type: ignore

            part = genai_types.Part.from_bytes(data=img_bytes, mime_type=mime_type)
            inline = getattr(part, "inline_data", None)
            if inline is not None and getattr(inline, "data", None) is not None:
                raw_data = inline.data
                b64 = base64.b64encode(raw_data).decode("ascii") if isinstance(raw_data, (bytes, bytearray)) else str(raw_data)
                return {"inlineData": {"mimeType": getattr(inline, "mime_type", mime_type) or mime_type, "data": b64}}
        except Exception:
            pass
        return {
            "inlineData": {
                "mimeType": mime_type or "image/jpeg",
                "data": base64.b64encode(img_bytes).decode("ascii"),
            }
        }

    def _post_gemini(
        self,
        model_name: str,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool,
        max_tokens: int,
        images: Optional[List[Tuple[bytes, str]]] = None,
    ) -> LLMResponse:
        base_url = (self.config.base_url or self.DEFAULT_BASE_URL).rstrip("/")
        url = f"{base_url}/models/{model_name}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.config.api_key,
        }
        generation_config: Dict[str, Any] = {
            "temperature": self.config.temperature,
            "maxOutputTokens": max_tokens,
        }
        if json_mode:
            generation_config["responseMimeType"] = "application/json"

        user_parts: List[Dict[str, Any]] = [{"text": user_prompt}]
        if images:
            for img_bytes, img_mime in images:
                if img_bytes:
                    user_parts.append(self._encode_image_part(img_bytes, img_mime or "image/jpeg"))

        payload: Dict[str, Any] = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": user_parts}],
            "generationConfig": generation_config,
        }

        try:
            with httpx.Client(timeout=self.config.timeout_seconds) as client:
                resp = client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError(f"Gemini API request timed out after {self.config.timeout_seconds}s.") from exc
        except httpx.RequestError as exc:
            raise LLMUnavailableError(f"Network error contacting Gemini API: {exc}") from exc

        data = _handle_http_status(resp, "Gemini")
        candidates = data.get("candidates") or []
        if not candidates:
            raise LLMInvalidResponseError("Gemini response contained no candidates.")
        parts = candidates[0].get("content", {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
        usage = data.get("usageMetadata") or {}
        return LLMResponse(
            content=text,
            provider=self.config.provider,
            model=model_name,
            usage=usage,
        )

    def _send_request(
        self,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
        max_tokens: int = 1200,
        images: Optional[List[Tuple[bytes, str]]] = None,
    ) -> LLMResponse:
        try:
            return self._post_gemini(
                self.config.model, system_prompt, user_prompt, json_mode, max_tokens, images=images
            )
        except (LLMUnavailableError, LLMInvalidResponseError) as primary_err:
            # If the primary model returns a transient 503 or retired-model 404, try active fallback models
            is_retryable_model_err = "HTTP 503" in primary_err.message or "HTTP 404" in primary_err.message
            if is_retryable_model_err and self.config.max_retries > 0:
                for alt in self.FALLBACK_MODELS:
                    if alt != self.config.model:
                        try:
                            return self._post_gemini(
                                alt, system_prompt, user_prompt, json_mode, max_tokens, images=images
                            )
                        except (LLMUnavailableError, LLMInvalidResponseError):
                            continue
            raise primary_err


class OpenAICompatibleProvider(BaseLLMProvider):
    """Adapter for OpenAI, Groq, OpenRouter, or custom OpenAI-compatible endpoints."""

    DEFAULT_URLS = {
        "openai": "https://api.openai.com/v1",
        "groq": "https://api.groq.com/openai/v1",
        "openrouter": "https://openrouter.ai/api/v1",
    }

    def _send_request(
        self,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
        max_tokens: int = 1200,
        images: Optional[List[Tuple[bytes, str]]] = None,
    ) -> LLMResponse:
        base_url = (
            self.config.base_url
            or self.DEFAULT_URLS.get(self.config.provider, "https://api.openai.com/v1")
        ).rstrip("/")
        url = f"{base_url}/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.config.api_key}",
        }
        payload: Dict[str, Any] = {
            "model": self.config.model,
            "temperature": self.config.temperature,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if json_mode and self.config.provider in ("openai", "groq"):
            payload["response_format"] = {"type": "json_object"}

        try:
            with httpx.Client(timeout=self.config.timeout_seconds) as client:
                resp = client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError(
                f"{self.config.provider} API request timed out after {self.config.timeout_seconds}s."
            ) from exc
        except httpx.RequestError as exc:
            raise LLMUnavailableError(f"Network error contacting {self.config.provider} API: {exc}") from exc

        data = _handle_http_status(resp, self.config.provider.title())
        choices = data.get("choices") or []
        if not choices:
            raise LLMInvalidResponseError(f"{self.config.provider} response contained no choices.")
        content = (choices[0].get("message") or {}).get("content") or ""
        return LLMResponse(
            content=content.strip(),
            provider=self.config.provider,
            model=self.config.model,
            usage=data.get("usage") or {},
        )


class AnthropicProvider(BaseLLMProvider):
    """Anthropic Messages API adapter via httpx."""

    DEFAULT_BASE_URL = "https://api.anthropic.com/v1"

    def _send_request(
        self,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
        max_tokens: int = 1200,
        images: Optional[List[Tuple[bytes, str]]] = None,
    ) -> LLMResponse:
        base_url = (self.config.base_url or self.DEFAULT_BASE_URL).rstrip("/")
        url = f"{base_url}/messages"
        headers = {
            "Content-Type": "application/json",
            "x-api-key": self.config.api_key,
            "anthropic-version": "2023-06-01",
        }
        prompt_suffix = "\nReturn ONLY valid JSON." if json_mode else ""
        payload = {
            "model": self.config.model,
            "max_tokens": max_tokens,
            "temperature": self.config.temperature,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt + prompt_suffix}],
        }

        try:
            with httpx.Client(timeout=self.config.timeout_seconds) as client:
                resp = client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError(f"Anthropic API request timed out after {self.config.timeout_seconds}s.") from exc
        except httpx.RequestError as exc:
            raise LLMUnavailableError(f"Network error contacting Anthropic API: {exc}") from exc

        data = _handle_http_status(resp, "Anthropic")
        blocks = data.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text").strip()
        return LLMResponse(
            content=text,
            provider=self.config.provider,
            model=self.config.model,
            usage=data.get("usage") or {},
        )
