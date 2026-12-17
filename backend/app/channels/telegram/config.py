"""Telegram configuration loader with strict fail-closed defaults and redacted diagnostics."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os

from dotenv import load_dotenv


class TelegramConfigError(RuntimeError):
    """Raised when required Telegram bot or authorization configuration is invalid."""


def _parse_allowed_user_ids(raw: str | None) -> frozenset[int]:
    if not raw or not raw.strip():
        return frozenset()
    ids: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        try:
            uid = int(cleaned)
        except ValueError as exc:
            raise TelegramConfigError(
                f"TELEGRAM_ALLOWED_USER_IDS contains non-integer value: {cleaned!r}"
            ) from exc
        if uid <= 0:
            raise TelegramConfigError("TELEGRAM_ALLOWED_USER_IDS must contain positive numeric user IDs.")
        ids.add(uid)
    return frozenset(ids)


def _parse_user_tenant_map(raw: str | None) -> dict[int, str]:
    if not raw or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise TelegramConfigError("TELEGRAM_USER_TENANT_MAP must be valid JSON mapping user_id -> tenant_id.") from exc
    if not isinstance(parsed, dict):
        raise TelegramConfigError("TELEGRAM_USER_TENANT_MAP must be a JSON object.")
    out: dict[int, str] = {}
    for k, v in parsed.items():
        out[int(k)] = str(v).strip()
    return out


@dataclass(frozen=True)
class TelegramBotConfig:
    """Validated Telegram integration configuration."""

    bot_token: str
    allowed_user_ids: frozenset[int]
    default_tenant_id: str
    user_tenant_map: dict[int, str]
    max_concurrent_requests: int
    allow_public_access: bool = False

    @classmethod
    def from_env(cls) -> "TelegramBotConfig":
        load_dotenv(override=False)
        token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
        if not token:
            raise TelegramConfigError(
                "TELEGRAM_BOT_TOKEN is not set in .env or environment. Create a bot via @BotFather and set TELEGRAM_BOT_TOKEN."
            )

        raw_allowed = (os.getenv("TELEGRAM_ALLOWED_USER_IDS") or "").strip()
        raw_public = (os.getenv("TELEGRAM_ALLOW_PUBLIC") or "").strip().lower()
        allow_public = raw_public in {"1", "true", "yes", "on"} or raw_allowed == "*"
        allowed = frozenset() if raw_allowed == "*" else _parse_allowed_user_ids(raw_allowed)
        default_tenant = (os.getenv("TELEGRAM_DEFAULT_TENANT_ID") or "").strip()
        if not default_tenant:
            raise TelegramConfigError(
                "TELEGRAM_DEFAULT_TENANT_ID is not set. Configure the tenant UUID or tenant_code (e.g. NAMMA_OOTA) in .env."
            )

        raw_conc = (os.getenv("TELEGRAM_MAX_CONCURRENT_REQUESTS") or "2").strip()
        try:
            concurrency = max(1, min(int(raw_conc), 10))
        except ValueError:
            concurrency = 2

        return cls(
            bot_token=token,
            allowed_user_ids=allowed,
            default_tenant_id=default_tenant,
            user_tenant_map=_parse_user_tenant_map(os.getenv("TELEGRAM_USER_TENANT_MAP")),
            max_concurrent_requests=concurrency,
            allow_public_access=allow_public,
        )

    def masked_token_preview(self) -> str:
        if ":" in self.bot_token:
            bot_id = self.bot_token.split(":", 1)[0]
            return f"{bot_id}:[REDACTED]"
        return "[REDACTED]"
