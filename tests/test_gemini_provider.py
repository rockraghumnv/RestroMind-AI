"""Offline unit tests for GeminiProvider (mocking google-genai SDK client)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from google.genai import errors as genai_errors

from backend.app.analytics_engine.generation.models import SQLGenerationDraft
from backend.app.analytics_engine.providers import (
    GeminiProvider,
    LLMMessage,
    ModelConfig,
    ProviderConfigurationError,
    ProviderError,
    ProviderQuotaExhaustedError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    RetryPolicy,
)


class _FakeModels:
    def __init__(self, result_or_exc):
        self._items = list(result_or_exc) if isinstance(result_or_exc, list) else [result_or_exc]
        self.calls = []

    def generate_content(self, *, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        item = self._items.pop(0) if len(self._items) > 1 else self._items[0]
        if isinstance(item, Exception):
            raise item
        return item


class _FakeClient:
    def __init__(self, result_or_exc):
        self.models = _FakeModels(result_or_exc)


def test_gemini_from_env_requires_api_key_and_model(monkeypatch) -> None:
    monkeypatch.setattr(
        "backend.app.analytics_engine.providers.gemini_provider.load_dotenv",
        lambda **kwargs: False,
    )
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    with pytest.raises(ProviderConfigurationError, match="GEMINI_API_KEY"):
        GeminiProvider.from_env()

    monkeypatch.setenv("GEMINI_API_KEY", "fake-test-key-xyz")
    with pytest.raises(ProviderConfigurationError, match="GEMINI_MODEL"):
        GeminiProvider.from_env()

    monkeypatch.setenv("GEMINI_MODEL", "gemini-selected-test")
    provider = GeminiProvider.from_env()
    assert provider.provider_name == "gemini"
    assert provider.config.model_name == "gemini-selected-test"


def test_gemini_structured_output_and_usage_metadata() -> None:
    draft_payload = {
        "interpreted_intent": "Outlet net sales in Oct 2026",
        "sql_query": "SELECT o.outlet_code, SUM(ds.net_sales) FROM daily_sales ds JOIN outlets o ON o.tenant_id = ds.tenant_id AND o.id = ds.outlet_id WHERE ds.tenant_id = :tenant_id GROUP BY o.outlet_code",
        "parameters": {},
        "used_tables": ["daily_sales", "outlets"],
        "used_columns": {
            "daily_sales": ["tenant_id", "outlet_id", "net_sales"],
            "outlets": ["tenant_id", "id", "outlet_code"],
        },
        "explanation": "Sums net_sales per outlet.",
        "assumptions": [],
    }
    fake_resp = SimpleNamespace(
        text=json.dumps(draft_payload),
        usage_metadata=SimpleNamespace(
            prompt_token_count=120,
            candidates_token_count=45,
            thoughts_token_count=15,
            total_token_count=180,
        ),
    )
    fake_client = _FakeClient(fake_resp)
    provider = GeminiProvider(
        api_key="super-secret-api-key",
        config=ModelConfig(provider_name="gemini", model_name="gemini-test-model", timeout_seconds=15.0),
        client=fake_client,
    )

    draft, raw = provider.generate_structured(
        [
            LLMMessage(role="system", content="System rules"),
            LLMMessage(role="user", content="Analyze sales"),
        ],
        SQLGenerationDraft,
    )

    assert draft.interpreted_intent == "Outlet net sales in Oct 2026"
    assert raw.usage.prompt_tokens == 120
    assert raw.usage.completion_tokens == 45
    assert raw.usage.thinking_tokens == 15
    assert raw.usage.total_tokens == 180
    assert len(provider.call_history) == 1
    assert provider.call_history[0]["model_name"] == "gemini-test-model"
    assert provider.call_history[0]["attempts"] == 1
    assert "latency_ms" in raw.raw_metadata

    sent_cfg = fake_client.models.calls[0]["config"]
    assert sent_cfg.response_mime_type == "application/json"
    assert sent_cfg.response_json_schema is not None
    assert sent_cfg.system_instruction == "System rules"


def test_gemini_error_mapping_and_secret_redaction() -> None:
    secret = "AIzaVerySecretKeyDoNotLeak"
    cfg = ModelConfig(provider_name="gemini", model_name="gemini-test-model")
    sleeps: list[float] = []

    # 1. Timeout retries cleanly up to max_attempts then fails cleanly
    timeout_client = _FakeClient(TimeoutError(f"timed out using {secret}"))
    timeout_provider = GeminiProvider(
        api_key=secret,
        config=cfg,
        client=timeout_client,
        retry_policy=RetryPolicy(max_attempts=3),
        sleep_fn=sleeps.append,
    )
    with pytest.raises(ProviderTimeoutError):
        timeout_provider.generate([LLMMessage(role="user", content="hi")])
    assert len(timeout_client.models.calls) == 3
    assert len(sleeps) == 2

    # 2. Temporary rate limit 429 retries honoring Retry-After in message/headers
    rate_sleeps: list[float] = []
    rate_err = genai_errors.APIError(429, {"error": {"message": f"rate limit exceeded retry in 2.5s {secret}"}})
    rate_ok = SimpleNamespace(
        text="recovered",
        usage_metadata=SimpleNamespace(prompt_token_count=10, candidates_token_count=5, total_token_count=15),
    )
    rate_client = _FakeClient([rate_err, rate_ok])
    rate_provider = GeminiProvider(
        api_key=secret,
        config=cfg,
        client=rate_client,
        retry_policy=RetryPolicy(max_attempts=3, initial_delay_seconds=1.0, jitter_ratio=0.0),
        sleep_fn=rate_sleeps.append,
    )
    resp = rate_provider.generate([LLMMessage(role="user", content="hi")])
    assert resp.content == "recovered"
    assert len(rate_client.models.calls) == 2
    assert rate_sleeps == [2.5]
    assert rate_provider.call_history[0]["attempts"] == 2
    assert rate_provider.call_history[0]["retry_reasons"] == ["attempt_1:http_429_rate_limit"]

    # 3. Daily quota 429 MUST NOT RETRY
    daily_sleeps: list[float] = []
    daily_err = genai_errors.APIError(
        429, {"error": {"message": "Quota exceeded for GenerateRequestsPerDayPerProjectPerModel"}}
    )
    daily_client = _FakeClient([daily_err, rate_ok])
    daily_provider = GeminiProvider(
        api_key=secret,
        config=cfg,
        client=daily_client,
        retry_policy=RetryPolicy(max_attempts=3),
        sleep_fn=daily_sleeps.append,
    )
    with pytest.raises(ProviderQuotaExhaustedError, match="midnight Pacific"):
        daily_provider.generate([LLMMessage(role="user", content="hi")])
    assert len(daily_client.models.calls) == 1
    assert daily_sleeps == []

    # 4. Non-retryable 400, 403, 404 stop after 1 attempt with secrets redacted
    for status in (400, 403, 404):
        err = genai_errors.APIError(status, {"error": {"message": f"bad call key={secret}"}})
        c = _FakeClient([err, rate_ok])
        p = GeminiProvider(api_key=secret, config=cfg, client=c, sleep_fn=sleeps.append)
        with pytest.raises(ProviderConfigurationError) as exc_info:
            p.generate([LLMMessage(role="user", content="hi")])
        assert len(c.models.calls) == 1
        assert secret not in str(exc_info.value)

    # 5. Transient HTTP 503 succeeds within bounded attempts
    err_503 = genai_errors.APIError(503, {"error": {"message": "high demand"}})
    transient_client = _FakeClient([err_503, err_503, rate_ok])
    t_sleeps: list[float] = []
    transient_provider = GeminiProvider(
        api_key=secret,
        config=cfg,
        client=transient_client,
        retry_policy=RetryPolicy(max_attempts=3, initial_delay_seconds=1.0, jitter_ratio=0.0),
        sleep_fn=t_sleeps.append,
    )
    assert transient_provider.generate([LLMMessage(role="user", content="hi")]).content == "recovered"
    assert len(transient_client.models.calls) == 3
    assert t_sleeps == [1.0, 2.0]

    # 6. Empty or malformed structured response does not retry
    empty_provider = GeminiProvider(
        api_key=secret,
        config=cfg,
        client=_FakeClient(SimpleNamespace(text="   ", usage_metadata=None)),
    )
    with pytest.raises(ProviderResponseError):
        empty_provider.generate_structured([LLMMessage(role="user", content="hi")], SQLGenerationDraft)

    bad_json_provider = GeminiProvider(
        api_key=secret,
        config=cfg,
        client=_FakeClient(SimpleNamespace(text="{not-json", usage_metadata=None)),
    )
    with pytest.raises(ProviderResponseError):
        bad_json_provider.generate_structured([LLMMessage(role="user", content="hi")], SQLGenerationDraft)
