"""Environment configuration and shared provider registry for agentic analytics."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from ..providers.base import LLMProvider, ModelConfig, ProviderConfigurationError
from ..providers.gemini_provider import GeminiProvider
from ..providers.retry import RetryPolicy


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int_env(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, int(raw.strip()))
    except ValueError:
        return default


@dataclass(frozen=True)
class AgentRuntimeConfig:
    """Server-side configuration governing agent models, checkpoints, and report generation."""

    default_model: str
    intent_model: str
    planner_model: str
    sql_model: str
    analyst_model: str
    answer_model: str
    report_model: str
    checkpoint_path: Path
    recursion_limit: int
    report_output_dir: Path
    report_auto_generation: bool
    max_display_rows: int
    allow_dev_tx_readonly: bool
    app_env: str

    @classmethod
    def from_env(cls) -> "AgentRuntimeConfig":
        load_dotenv(override=False)
        default_model = (os.getenv("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip()

        def _pick(env_key: str) -> str:
            val = (os.getenv(env_key) or "").strip()
            return val or default_model

        app_env = (os.getenv("APP_ENV") or "development").strip().lower()
        return cls(
            default_model=default_model,
            intent_model=_pick("GEMINI_INTENT_MODEL"),
            planner_model=_pick("GEMINI_PLANNER_MODEL"),
            sql_model=_pick("GEMINI_SQL_MODEL"),
            analyst_model=_pick("GEMINI_ANALYST_MODEL"),
            answer_model=_pick("GEMINI_ANSWER_MODEL"),
            report_model=_pick("GEMINI_REPORT_MODEL"),
            checkpoint_path=Path(
                (os.getenv("LANGGRAPH_CHECKPOINT_PATH") or "data/runtime/langgraph_checkpoints.sqlite").strip()
            ),
            recursion_limit=_parse_int_env("LANGGRAPH_RECURSION_LIMIT", 50, minimum=10),
            report_output_dir=Path(
                (os.getenv("REPORT_OUTPUT_DIR") or "data/generated_reports").strip()
            ),
            report_auto_generation=_parse_bool_env("REPORT_AUTO_GENERATION", True),
            max_display_rows=_parse_int_env("TELEGRAM_MAX_DISPLAY_ROWS", 30, minimum=5),
            allow_dev_tx_readonly=_parse_bool_env("ALLOW_DEV_TX_READONLY", False),
            app_env=app_env,
        )

    def model_for_role(self, role: str) -> str:
        mapping = {
            "intent": self.intent_model,
            "planner": self.planner_model,
            "sql": self.sql_model,
            "analyst": self.analyst_model,
            "answer": self.answer_model,
            "report": self.report_model,
        }
        return mapping.get(role, self.default_model)


class ProviderRegistry:
    """Lazy, thread-safe registry providing role-configured LLMProvider instances."""

    def __init__(
        self,
        *,
        runtime_config: AgentRuntimeConfig,
        default_provider: LLMProvider | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> None:
        self._runtime_config = runtime_config
        self._injected_provider = default_provider
        self._retry_policy = retry_policy or RetryPolicy()
        self._cache: dict[tuple[str, float, int], LLMProvider] = {}
        self._api_key: str | None = None

    def get(
        self,
        role: str,
        *,
        temperature: float = 0.0,
        max_tokens: int = 4096,
        timeout_seconds: float = 45.0,
    ) -> LLMProvider:
        if self._injected_provider is not None:
            return self._injected_provider

        model_name = self._runtime_config.model_for_role(role)
        key = (model_name, round(temperature, 2), max_tokens)
        cached = self._cache.get(key)
        if cached is not None:
            return cached

        load_dotenv(override=False)
        if self._api_key is None:
            self._api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
        if not self._api_key:
            raise ProviderConfigurationError(
                "GEMINI_API_KEY is missing. Configure GEMINI_API_KEY in .env.",
                provider_name="gemini",
                model_name=model_name,
            )

        provider = GeminiProvider(
            api_key=self._api_key,
            config=ModelConfig(
                provider_name="gemini",
                model_name=model_name,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout_seconds=timeout_seconds,
            ),
            retry_policy=self._retry_policy,
        )
        self._cache[key] = provider
        return provider

    def config_for_role(
        self,
        role: str,
        *,
        temperature: float = 0.0,
        max_tokens: int = 4096,
        timeout_seconds: float = 45.0,
    ) -> ModelConfig:
        if self._injected_provider is not None:
            base = self._injected_provider.config
            return ModelConfig(
                provider_name=base.provider_name,
                model_name=base.model_name,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout_seconds=timeout_seconds,
            )
        return ModelConfig(
            provider_name="gemini",
            model_name=self._runtime_config.model_for_role(role),
            temperature=temperature,
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds,
        )
