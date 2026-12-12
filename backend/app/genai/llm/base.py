import json
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Type, TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    """Base exception for all LLM integration errors."""

    def __init__(self, code: str, message: str, status_code: int = 502):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class LLMNotConfiguredError(LLMError):
    def __init__(self, message: Optional[str] = None):
        super().__init__(
            code="LLM_NOT_CONFIGURED",
            message=message
            or (
                "No cloud LLM API credentials are configured. Set GEMINI_API_KEY, "
                "OPENAI_API_KEY, GROQ_API_KEY, OPENROUTER_API_KEY, or ANTHROPIC_API_KEY "
                "in your environment or .env file to enable GenAI features."
            ),
            status_code=503,
        )


class LLMRateLimitError(LLMError):
    def __init__(self, message: str = "LLM API rate limit exceeded. Please retry shortly."):
        super().__init__(code="LLM_RATE_LIMITED", message=message, status_code=429)


class LLMTimeoutError(LLMError):
    def __init__(self, message: str = "LLM API request timed out."):
        super().__init__(code="LLM_TIMEOUT", message=message, status_code=504)


class LLMUnavailableError(LLMError):
    def __init__(self, message: str = "Cloud LLM service is currently unavailable."):
        super().__init__(code="LLM_UNAVAILABLE", message=message, status_code=503)


class LLMInvalidResponseError(LLMError):
    def __init__(self, message: str = "LLM returned an invalid or unparseable response."):
        super().__init__(code="LLM_INVALID_RESPONSE", message=message, status_code=502)


@dataclass
class LLMConfig:
    provider: str
    model: str
    api_key: str
    base_url: str = ""
    timeout_seconds: float = 30.0
    max_retries: int = 2
    temperature: float = 0.1


@dataclass
class LLMResponse:
    content: str
    provider: str
    model: str
    latency_ms: int = 0
    usage: Dict[str, Any] = field(default_factory=dict)
    parsed_json: Optional[Dict[str, Any]] = None


class BaseLLMProvider(ABC):
    """Provider-agnostic adapter interface with retry, timeout, and structured JSON validation."""

    def __init__(self, config: LLMConfig):
        self.config = config
        if not config.api_key or not config.api_key.strip():
            raise LLMNotConfiguredError()

    @property
    def provider_name(self) -> str:
        return self.config.provider

    @property
    def model_name(self) -> str:
        return self.config.model

    @abstractmethod
    def _send_request(
        self,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
        max_tokens: int = 1200,
    ) -> LLMResponse:
        """Execute a single provider-specific API call."""

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
        max_tokens: int = 1200,
        images: Optional[List[Tuple[bytes, str]]] = None,
    ) -> LLMResponse:
        """Execute LLM request with bounded exponential backoff retries."""
        attempts = max(1, self.config.max_retries + 1)
        last_error: Optional[Exception] = None

        for attempt in range(attempts):
            start = time.time()
            try:
                if images:
                    resp = self._send_request(
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        json_mode=json_mode,
                        max_tokens=max_tokens,
                        images=images,
                    )
                else:
                    resp = self._send_request(
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        json_mode=json_mode,
                        max_tokens=max_tokens,
                    )
                resp.latency_ms = max(1, int((time.time() - start) * 1000))
                if not resp.content or not resp.content.strip():
                    raise LLMInvalidResponseError("LLM returned an empty completion.")
                return resp
            except (LLMRateLimitError, LLMUnavailableError, LLMTimeoutError) as transient_err:
                last_error = transient_err
                if attempt < attempts - 1:
                    time.sleep(min(2.0 ** attempt * 0.5, 4.0))
                    continue
                raise
            except LLMError:
                raise
            except Exception as exc:
                raise LLMUnavailableError(f"Unexpected LLM provider failure: {exc}") from exc

        assert last_error is not None
        raise last_error

    def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: Type[T],
        max_tokens: int = 2048,
        images: Optional[List[Tuple[bytes, str]]] = None,
    ) -> tuple[T, LLMResponse]:
        """Generate JSON output and validate it strictly against a Pydantic schema."""
        resp = self.generate(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_mode=True,
            max_tokens=max_tokens,
            images=images,
        )
        raw_obj = self._extract_json_dict(resp.content)
        resp.parsed_json = raw_obj
        try:
            validated = schema.model_validate(raw_obj)
            return validated, resp
        except ValidationError as exc:
            raise LLMInvalidResponseError(
                f"LLM JSON output failed schema validation ({schema.__name__}): {exc.errors()}"
            ) from exc

    @staticmethod
    def _extract_json_dict(raw_text: str) -> Dict[str, Any]:
        """Extract and parse JSON from raw completion text (tolerating markdown fences)."""
        cleaned = raw_text.strip()
        fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned, re.IGNORECASE)
        if fence_match:
            cleaned = fence_match.group(1).strip()

        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            # Attempt extracting outermost JSON object
            start_idx = cleaned.find("{")
            end_idx = cleaned.rfind("}")
            if start_idx == -1 or end_idx == -1 or end_idx <= start_idx:
                raise LLMInvalidResponseError("LLM output did not contain a valid JSON object.")
            try:
                parsed = json.loads(cleaned[start_idx : end_idx + 1])
            except json.JSONDecodeError as exc:
                raise LLMInvalidResponseError(f"Malformed JSON in LLM output: {exc}") from exc

        if not isinstance(parsed, dict):
            raise LLMInvalidResponseError("Expected top-level JSON object from LLM.")
        return parsed
