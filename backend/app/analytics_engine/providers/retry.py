"""Bounded exponential-backoff retry utilities for transient LLM provider errors."""

from __future__ import annotations

import logging
import random
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from .base import (
    ProviderConfigurationError,
    ProviderError,
    ProviderQuotaExhaustedError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)

logger = logging.getLogger(__name__)
T = TypeVar("T")

_TRANSIENT_HTTP_CODES: frozenset[int] = frozenset({500, 502, 503, 504})
_DAILY_QUOTA_MARKERS: tuple[str, ...] = (
    "per_day",
    "per day",
    "perday",
    "generaterequestsperday",
    "requests_per_day",
    "daily",
    "rpd",
)


@dataclass(frozen=True)
class RetryPolicy:
    """Strict free-tier bounded retry policy."""

    max_attempts: int = 3
    initial_delay_seconds: float = 1.0
    exp_base: float = 2.0
    max_wait_budget_seconds: float = 30.0
    jitter_ratio: float = 0.25


@dataclass(frozen=True)
class RetryDecision:
    """Normalized classification for an exception encountered during an LLM call."""

    should_retry: bool
    category: str
    mapped_error: ProviderError
    retry_after_seconds: float | None = None


@dataclass
class RetryTelemetry:
    """Aggregated attempt and backoff metadata for observability."""

    attempts: int = 0
    retry_wait_ms: float = 0.0
    retry_reasons: list[str] = field(default_factory=list)


def extract_retry_after_seconds(exc: Exception) -> float | None:
    """Extract Retry-After delay from response headers or Gemini message text."""
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None) if resp is not None else None
    if headers:
        raw_ra = headers.get("retry-after") or headers.get("Retry-After")
        if raw_ra is not None:
            try:
                val = float(str(raw_ra).strip())
                if val > 0:
                    return val
            except ValueError:
                pass

    msg = str(exc)
    text_match = re.search(
        r"retry\s+(?:in|after)\s+(\d+(?:\.\d+)?)\s*(?:s|sec|seconds)?",
        msg,
        flags=re.IGNORECASE,
    )
    if text_match:
        try:
            val = float(text_match.group(1))
            if val > 0:
                return val
        except ValueError:
            pass
    return None


def is_daily_quota_error(exc: Exception, safe_message: str) -> bool:
    """Detect whether an HTTP 429 represents daily quota exhaustion rather than RPM backoff."""
    low_msg = safe_message.lower()
    if any(marker in low_msg for marker in _DAILY_QUOTA_MARKERS):
        return True
    details = getattr(exc, "details", None)
    if details and any(marker in str(details).lower() for marker in _DAILY_QUOTA_MARKERS):
        return True
    return False


def classify_gemini_exception(
    exc: Exception,
    *,
    provider_name: str,
    model_name: str,
    timeout_seconds: float,
    sanitize_fn: Callable[[str], str],
) -> RetryDecision:
    """Classify an SDK/network exception cleanly into retryable vs permanent ProviderError."""
    if isinstance(exc, TimeoutError):
        return RetryDecision(
            should_retry=True,
            category="timeout",
            mapped_error=ProviderTimeoutError(
                f"Gemini request timed out after {timeout_seconds}s.",
                provider_name=provider_name,
                model_name=model_name,
                cause=exc,
            ),
        )

    code = getattr(exc, "code", None)
    safe_msg = sanitize_fn(str(exc))

    if code is not None:
        if code == 408 or code == 504:
            return RetryDecision(
                should_retry=True,
                category=f"http_{code}",
                mapped_error=ProviderTimeoutError(
                    f"Gemini API timeout (status={code}): {safe_msg}",
                    provider_name=provider_name,
                    model_name=model_name,
                    cause=exc,
                ),
            )
        if code == 429:
            retry_after = extract_retry_after_seconds(exc)
            if is_daily_quota_error(exc, safe_msg):
                return RetryDecision(
                    should_retry=False,
                    category="http_429_daily_quota",
                    mapped_error=ProviderQuotaExhaustedError(
                        "Gemini daily free-tier quota exhausted; stop retrying and wait until the daily quota window resets (typically midnight Pacific Time)."
                        + (f" Server suggested retry_after={retry_after:.0f}s." if retry_after else ""),
                        provider_name=provider_name,
                        model_name=model_name,
                        retry_after_seconds=retry_after,
                        cause=exc,
                    ),
                )
            return RetryDecision(
                should_retry=True,
                category="http_429_rate_limit",
                retry_after_seconds=retry_after,
                mapped_error=ProviderRateLimitError(
                    f"Gemini temporary rate limit exceeded (status=429): {safe_msg}",
                    provider_name=provider_name,
                    model_name=model_name,
                    retry_after_seconds=retry_after,
                    retriable=True,
                    cause=exc,
                ),
            )
        if code in (401, 403):
            return RetryDecision(
                should_retry=False,
                category=f"http_{code}_auth",
                mapped_error=ProviderConfigurationError(
                    f"Gemini API authentication/permission error (status={code}).",
                    provider_name=provider_name,
                    model_name=model_name,
                    cause=exc,
                ),
            )
        if code in (400, 404):
            return RetryDecision(
                should_retry=False,
                category=f"http_{code}_client",
                mapped_error=ProviderConfigurationError(
                    f"Gemini request rejected (status={code}): {safe_msg}",
                    provider_name=provider_name,
                    model_name=model_name,
                    cause=exc,
                ),
            )
        if code in _TRANSIENT_HTTP_CODES:
            return RetryDecision(
                should_retry=True,
                category=f"http_{code}",
                mapped_error=ProviderError(
                    f"Gemini transient server error (status={code}): {safe_msg}",
                    provider_name=provider_name,
                    model_name=model_name,
                    retriable=True,
                    cause=exc,
                ),
            )
        return RetryDecision(
            should_retry=False,
            category=f"http_{code}",
            mapped_error=ProviderError(
                f"Gemini API error (status={code}): {safe_msg}",
                provider_name=provider_name,
                model_name=model_name,
                retriable=False,
                cause=exc,
            ),
        )

    exc_name = type(exc).__name__
    low_name = exc_name.lower()
    low_msg = safe_msg.lower()
    if (
        isinstance(exc, ConnectionError)
        or "timeout" in low_name
        or "timed out" in low_msg
        or any(tok in low_name for tok in ("connecterror", "readerror", "remoteprotocolerror", "sslerror"))
        or "unexpected_eof_while_reading" in low_msg
    ):
        is_to = "timeout" in low_name or "timed out" in low_msg
        err_cls = ProviderTimeoutError if is_to else ProviderError
        kwargs: dict[str, Any] = {
            "provider_name": provider_name,
            "model_name": model_name,
            "cause": exc,
        }
        if err_cls is ProviderError:
            kwargs["retriable"] = True
        return RetryDecision(
            should_retry=True,
            category="network_timeout" if is_to else f"network_{exc_name.lower()}",
            mapped_error=err_cls(f"Gemini transient transport failure ({exc_name}): {safe_msg}", **kwargs),
        )

    return RetryDecision(
        should_retry=False,
        category=f"non_retryable_{exc_name.lower()}",
        mapped_error=ProviderError(
            f"Gemini call failed ({exc_name}): {safe_msg}",
            provider_name=provider_name,
            model_name=model_name,
            retriable=False,
            cause=exc,
        ),
    )


def execute_with_retry(
    fn: Callable[[], T],
    *,
    policy: RetryPolicy,
    classify_fn: Callable[[Exception], RetryDecision],
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[T, RetryTelemetry]:
    """Execute `fn` under bounded exponential backoff with jitter."""
    telemetry = RetryTelemetry()
    remaining_budget = policy.max_wait_budget_seconds
    attempts_allowed = max(1, policy.max_attempts)

    for attempt in range(1, attempts_allowed + 1):
        telemetry.attempts = attempt
        try:
            return fn(), telemetry
        except Exception as exc:
            decision = classify_fn(exc)
            if not decision.should_retry or attempt >= attempts_allowed or remaining_budget <= 0:
                raise decision.mapped_error from exc

            base_delay = policy.initial_delay_seconds * (policy.exp_base ** (attempt - 1))
            if decision.retry_after_seconds is not None:
                if decision.retry_after_seconds > remaining_budget:
                    # Do not wait past the bounded retry budget
                    raise decision.mapped_error from exc
                base_delay = max(base_delay, decision.retry_after_seconds)

            jitter_span = base_delay * policy.jitter_ratio
            delay = min(
                remaining_budget,
                max(0.05, base_delay + random.uniform(0.0, jitter_span)),
            )
            remaining_budget -= delay
            telemetry.retry_wait_ms += round(delay * 1000.0, 2)
            telemetry.retry_reasons.append(f"attempt_{attempt}:{decision.category}")

            logger.warning(
                "Retrying transient Gemini failure attempt=%d/%d category=%s sleep_s=%.2f",
                attempt,
                attempts_allowed,
                decision.category,
                delay,
            )
            sleep_fn(delay)

    raise RuntimeError("Unreachable retry loop state.")
