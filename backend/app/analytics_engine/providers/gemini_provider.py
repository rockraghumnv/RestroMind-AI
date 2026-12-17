"""Official Google Gen AI SDK adapter implementing the LLMProvider interface."""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Callable, Sequence
from typing import Any

from dotenv import load_dotenv
from google import genai
from google.genai import types as genai_types
from pydantic import BaseModel

from .base import (
    LLMMessage,
    LLMProvider,
    LLMResponse,
    ModelConfig,
    ProviderConfigurationError,
    ProviderResponseError,
    TokenUsage,
)
from .retry import RetryPolicy, classify_gemini_exception, execute_with_retry

logger = logging.getLogger(__name__)


def _sanitize_error_text(raw: str, secret: str | None) -> str:
    """Ensure API key substrings or key query parameters never propagate into logs/errors."""
    cleaned = str(raw)
    if secret:
        cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = re.sub(r"AIza[0-9A-Za-z_-]{20,}", "[REDACTED_KEY]", cleaned)
    cleaned = re.sub(r"([?&]key=)[^&\s\"']+", r"\1[REDACTED]", cleaned, flags=re.IGNORECASE)
    return cleaned


class GeminiProvider(LLMProvider):
    """Provider-independent adapter backed by the official `google-genai` SDK."""

    def __init__(
        self,
        *,
        api_key: str,
        config: ModelConfig,
        client: Any | None = None,
        retry_policy: RetryPolicy | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ProviderConfigurationError(
                "GEMINI_API_KEY is missing or empty.",
                provider_name="gemini",
                model_name=config.model_name,
            )
        if not config.model_name or not config.model_name.strip():
            raise ProviderConfigurationError(
                "GEMINI_MODEL must be explicitly configured (no hardcoded default).",
                provider_name="gemini",
                model_name="",
            )
        super().__init__(config)
        self._api_key = api_key.strip()
        self._client = client
        self._retry_policy = retry_policy or RetryPolicy()
        self._sleep_fn = sleep_fn
        self.call_history: list[dict[str, Any]] = []

    @classmethod
    def from_env(
        cls,
        *,
        temperature: float = 0.0,
        max_tokens: int = 4096,
        timeout_seconds: float = 45.0,
        client: Any | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> "GeminiProvider":
        """Construct GeminiProvider from `.env` / environment variables without logging secrets."""
        load_dotenv(override=False)
        api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
        model_name = (os.getenv("GEMINI_MODEL") or "").strip()

        if not api_key:
            raise ProviderConfigurationError(
                "GEMINI_API_KEY is not set in environment or .env.",
                provider_name="gemini",
                model_name=model_name or "unset",
            )
        if not model_name:
            raise ProviderConfigurationError(
                "GEMINI_MODEL is not set in environment or .env. Set your selected Gemini model name.",
                provider_name="gemini",
                model_name="unset",
            )

        cfg = ModelConfig(
            provider_name="gemini",
            model_name=model_name,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds,
        )
        return cls(
            api_key=api_key,
            config=cfg,
            client=client,
            retry_policy=retry_policy,
        )

    @property
    def provider_name(self) -> str:
        return "gemini"

    def _get_client(self, timeout_seconds: float) -> Any:
        if self._client is not None and timeout_seconds == self._config.timeout_seconds:
            return self._client
        timeout_ms = max(1000, int(timeout_seconds * 1000))
        # Disable SDK's hidden 5x retries so our RetryPolicy enforces exact <=3 free-tier attempts.
        client = genai.Client(
            api_key=self._api_key,
            http_options=genai_types.HttpOptions(
                timeout=timeout_ms,
                retry_options=genai_types.HttpRetryOptions(attempts=1),
            ),
        )
        if self._client is None and timeout_seconds == self._config.timeout_seconds:
            self._client = client
        return client

    def _build_config_and_contents(
        self,
        messages: Sequence[LLMMessage],
        active_cfg: ModelConfig,
        response_schema: type[BaseModel] | None,
    ) -> tuple[genai_types.GenerateContentConfig, list[genai_types.Content]]:
        system_parts: list[str] = []
        contents: list[genai_types.Content] = []
        for msg in messages:
            if msg.role == "system":
                system_parts.append(msg.content)
            else:
                role = "model" if msg.role == "assistant" else "user"
                contents.append(
                    genai_types.Content(
                        role=role,
                        parts=[genai_types.Part.from_text(text=msg.content)],
                    )
                )

        if not contents:
            raise ProviderConfigurationError(
                "Gemini request requires at least one user or assistant message.",
                provider_name=self.provider_name,
                model_name=active_cfg.model_name,
            )

        config_kwargs: dict[str, Any] = {
            "temperature": active_cfg.temperature,
            "max_output_tokens": active_cfg.max_tokens,
        }
        if system_parts:
            config_kwargs["system_instruction"] = "\n\n".join(system_parts)

        if response_schema is not None:
            config_kwargs["response_mime_type"] = "application/json"
            config_kwargs["response_json_schema"] = response_schema.model_json_schema()

        return genai_types.GenerateContentConfig(**config_kwargs), contents

    def generate(
        self,
        messages: Sequence[LLMMessage],
        *,
        model_config: ModelConfig | None = None,
        response_schema: type[BaseModel] | None = None,
    ) -> LLMResponse:
        active_cfg = model_config or self._config
        gen_config, contents = self._build_config_and_contents(
            messages, active_cfg, response_schema
        )
        client = self._get_client(active_cfg.timeout_seconds)

        t0 = time.perf_counter()
        raw_resp, retry_telemetry = execute_with_retry(
            lambda: client.models.generate_content(
                model=active_cfg.model_name,
                contents=contents,
                config=gen_config,
            ),
            policy=self._retry_policy,
            classify_fn=lambda exc: classify_gemini_exception(
                exc,
                provider_name=self.provider_name,
                model_name=active_cfg.model_name,
                timeout_seconds=active_cfg.timeout_seconds,
                sanitize_fn=lambda msg: _sanitize_error_text(msg, self._api_key),
            ),
            sleep_fn=self._sleep_fn,
        )

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        text = getattr(raw_resp, "text", None)
        if not text or not str(text).strip():
            raise ProviderResponseError(
                "Gemini returned an empty response body.",
                provider_name=self.provider_name,
                model_name=active_cfg.model_name,
            )

        usage_meta = getattr(raw_resp, "usage_metadata", None)
        usage = TokenUsage(
            prompt_tokens=int(getattr(usage_meta, "prompt_token_count", 0) or 0),
            completion_tokens=int(getattr(usage_meta, "candidates_token_count", 0) or 0),
            thinking_tokens=int(getattr(usage_meta, "thoughts_token_count", 0) or 0),
            total_tokens=int(getattr(usage_meta, "total_token_count", 0) or 0),
        )

        logger.info(
            "Gemini call completed model=%s attempts=%d latency_ms=%.2f tokens=%d",
            active_cfg.model_name,
            retry_telemetry.attempts,
            latency_ms,
            usage.total_tokens,
        )
        self.call_history.append(
            {
                "call_index": len(self.call_history) + 1,
                "model_name": active_cfg.model_name,
                "schema_name": response_schema.__name__ if response_schema else None,
                "latency_ms": latency_ms,
                "attempts": retry_telemetry.attempts,
                "retry_wait_ms": retry_telemetry.retry_wait_ms,
                "retry_reasons": list(retry_telemetry.retry_reasons),
                "usage": usage.model_dump(),
            }
        )

        return LLMResponse(
            content=str(text),
            parsed=None,
            model_name=active_cfg.model_name,
            provider_name=self.provider_name,
            usage=usage,
            raw_metadata={
                "latency_ms": latency_ms,
                "attempts": retry_telemetry.attempts,
                "retry_reasons": list(retry_telemetry.retry_reasons),
            },
        )
