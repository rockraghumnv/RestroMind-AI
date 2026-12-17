"""Tests for provider-independent LLM interface and MockLLMProvider."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from backend.app.analytics_engine.providers import (
    LLMMessage,
    LLMResponse,
    MockLLMProvider,
    ModelConfig,
    ProviderConfigurationError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    TokenUsage,
)


class _DummyOutput(BaseModel):
    answer: str
    count: int


def test_generate_structured_parses_json_markdown_fence_and_tracks_usage() -> None:
    provider = MockLLMProvider(
        config=ModelConfig(provider_name="mock", model_name="mock-v2", temperature=0.0),
        scripted_responses=[
            LLMResponse(
                content='```json\n{"answer": "ok", "count": 3}\n```',
                model_name="mock-v2",
                provider_name="mock",
                usage=TokenUsage(prompt_tokens=12, completion_tokens=8, total_tokens=20),
            )
        ],
    )
    model, raw = provider.generate_structured(
        [LLMMessage(role="user", content="test")],
        _DummyOutput,
    )

    assert model.answer == "ok"
    assert model.count == 3
    assert raw.usage.total_tokens == 20
    assert len(provider.call_history) == 1
    assert provider.call_history[0].model_config.model_name == "mock-v2"


def test_generate_structured_raises_provider_response_error_on_malformed_json() -> None:
    provider = MockLLMProvider(
        scripted_responses=[
            LLMResponse(
                content="{not valid json",
                model_name="mock-v1",
                provider_name="mock",
            )
        ]
    )
    with pytest.raises(ProviderResponseError):
        provider.generate_structured(
            [LLMMessage(role="user", content="test")],
            _DummyOutput,
        )


def test_generate_structured_raises_provider_response_error_on_schema_mismatch() -> None:
    provider = MockLLMProvider(
        scripted_responses=[
            LLMResponse(
                content='{"answer": "ok"}',  # missing required 'count'
                model_name="mock-v1",
                provider_name="mock",
            )
        ]
    )
    with pytest.raises(ProviderResponseError):
        provider.generate_structured(
            [LLMMessage(role="user", content="test")],
            _DummyOutput,
        )


def test_generate_structured_propagates_provider_failures_and_validates_messages() -> None:
    empty_msg_provider = MockLLMProvider()
    with pytest.raises(ProviderConfigurationError):
        empty_msg_provider.generate_structured([], _DummyOutput)

    timeout_provider = MockLLMProvider(
        scripted_responses=[
            ProviderTimeoutError("upstream timed out", provider_name="mock", model_name="mock-v1")
        ]
    )
    with pytest.raises(ProviderTimeoutError) as timeout_exc:
        timeout_provider.generate_structured(
            [LLMMessage(role="user", content="test")],
            _DummyOutput,
        )
    assert timeout_exc.value.retriable is True

    rate_provider = MockLLMProvider(
        scripted_responses=[
            ProviderRateLimitError("rate limited", provider_name="mock", model_name="mock-v1")
        ]
    )
    with pytest.raises(ProviderRateLimitError) as rate_exc:
        rate_provider.generate_structured(
            [LLMMessage(role="user", content="test")],
            _DummyOutput,
        )
    assert rate_exc.value.retriable is True
