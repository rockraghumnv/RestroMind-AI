"""Provider-independent LLM interface, configuration, response models, and errors."""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError

TModel = TypeVar("TModel", bound=BaseModel)


class ProviderError(Exception):
    """Base exception raised by LLM provider adapters."""

    def __init__(
        self,
        message: str,
        *,
        provider_name: str = "unknown",
        model_name: str = "unknown",
        retriable: bool = False,
        cause: Exception | None = None,
    ) -> None:
        super().__init__(message)
        self.provider_name = provider_name
        self.model_name = model_name
        self.retriable = retriable
        self.cause = cause


class ProviderConfigurationError(ProviderError):
    """Raised when provider configuration or model setup is invalid."""


class ProviderTimeoutError(ProviderError):
    """Raised when a provider request times out."""

    def __init__(
        self,
        message: str,
        *,
        provider_name: str = "unknown",
        model_name: str = "unknown",
        cause: Exception | None = None,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            model_name=model_name,
            retriable=True,
            cause=cause,
        )


class ProviderRateLimitError(ProviderError):
    """Raised when a provider enforces a rate limit."""

    def __init__(
        self,
        message: str,
        *,
        provider_name: str = "unknown",
        model_name: str = "unknown",
        retry_after_seconds: float | None = None,
        retriable: bool = True,
        cause: Exception | None = None,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            model_name=model_name,
            retriable=retriable,
            cause=cause,
        )
        self.retry_after_seconds = retry_after_seconds


class ProviderQuotaExhaustedError(ProviderRateLimitError):
    """Raised when a daily or hard free-tier quota is exhausted (must not retry)."""

    def __init__(
        self,
        message: str,
        *,
        provider_name: str = "unknown",
        model_name: str = "unknown",
        retry_after_seconds: float | None = None,
        cause: Exception | None = None,
    ) -> None:
        super().__init__(
            message,
            provider_name=provider_name,
            model_name=model_name,
            retry_after_seconds=retry_after_seconds,
            retriable=False,
            cause=cause,
        )


class ProviderResponseError(ProviderError):
    """Raised when a provider returns empty, malformed, or schema-invalid output."""


class ModelConfig(BaseModel):
    """Configuration for a provider-independent LLM request."""

    model_config = ConfigDict(frozen=True)

    provider_name: str = "mock"
    model_name: str = "mock-analytics-v1"
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=2048, ge=1)
    timeout_seconds: float = Field(default=30.0, gt=0.0)
    extra_options: dict[str, Any] = Field(default_factory=dict)


class LLMMessage(BaseModel):
    """Single prompt message exchanged with an LLM provider."""

    model_config = ConfigDict(frozen=True)

    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1)


class TokenUsage(BaseModel):
    """Token accounting metadata returned by a provider when available."""

    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    thinking_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)


class LLMResponse(BaseModel):
    """Raw provider response carrying text/structured payload and usage metadata."""

    content: str
    parsed: dict[str, Any] | None = None
    model_name: str
    provider_name: str
    usage: TokenUsage = Field(default_factory=TokenUsage)
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


def _extract_json_payload(content: str) -> Any:
    """Parse JSON from raw text, stripping optional Markdown code fences."""
    stripped = content.strip()
    if not stripped:
        raise ValueError("Empty response content.")

    fence_match = re.match(
        r"^```(?:json)?\s*\n(?P<body>.*)\n```$",
        stripped,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if fence_match:
        stripped = fence_match.group("body").strip()

    return json.loads(stripped)


class LLMProvider(ABC):
    """Abstract interface decoupling analytics generation from specific LLM SDKs."""

    def __init__(self, config: ModelConfig | None = None) -> None:
        self._config = config or ModelConfig(provider_name=self.provider_name)

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Canonical provider identifier (e.g., 'mock', 'gemini', 'openai')."""

    @property
    def config(self) -> ModelConfig:
        """Default model configuration for this provider instance."""
        return self._config

    @abstractmethod
    def generate(
        self,
        messages: Sequence[LLMMessage],
        *,
        model_config: ModelConfig | None = None,
        response_schema: type[BaseModel] | None = None,
    ) -> LLMResponse:
        """Submit chat messages and return raw/parsed model output."""

    def generate_structured(
        self,
        messages: Sequence[LLMMessage],
        response_model: type[TModel],
        *,
        model_config: ModelConfig | None = None,
    ) -> tuple[TModel, LLMResponse]:
        """Submit messages and validate the response against a Pydantic model."""
        active_cfg = model_config or self._config
        if not messages:
            raise ProviderConfigurationError(
                "At least one LLMMessage is required.",
                provider_name=self.provider_name,
                model_name=active_cfg.model_name,
            )

        try:
            response = self.generate(
                messages,
                model_config=active_cfg,
                response_schema=response_model,
            )
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(
                f"Provider execution failed unexpectedly: {type(exc).__name__}",
                provider_name=self.provider_name,
                model_name=active_cfg.model_name,
                cause=exc,
            ) from exc

        try:
            payload = (
                response.parsed
                if response.parsed is not None
                else _extract_json_payload(response.content)
            )
            if not isinstance(payload, dict):
                raise ProviderResponseError(
                    "Structured output payload must decode to a JSON object.",
                    provider_name=self.provider_name,
                    model_name=response.model_name,
                )
            validated = response_model.model_validate(payload)
        except ProviderResponseError:
            raise
        except (ValueError, ValidationError, TypeError) as exc:
            raise ProviderResponseError(
                f"Failed to validate structured response against {response_model.__name__}: {exc}",
                provider_name=self.provider_name,
                model_name=response.model_name,
                cause=exc,
            ) from exc

        return validated, response
