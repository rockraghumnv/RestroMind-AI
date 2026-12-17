"""Server-side Telegram sender authorization and PostgreSQL tenant resolution."""

from __future__ import annotations

from dataclasses import dataclass
import uuid

from sqlalchemy import select
from telegram import Update

from ...database.connection import get_engine
from ...database.models_core import Tenant
from .config import TelegramBotConfig


@dataclass(frozen=True)
class AuthenticatedTelegramContext:
    """Trusted identity & server-resolved tenant bound to an incoming Telegram update."""

    telegram_user_id: int
    telegram_chat_id: int
    username: str
    tenant_id: str
    tenant_code: str
    tenant_name: str


class TenantResolver:
    """Resolves and caches active Tenant records cleanly from PostgreSQL."""

    def __init__(self, config: TelegramBotConfig) -> None:
        self._config = config
        self._cache: dict[str, tuple[str, str, str]] = {}

    def resolve_for_user(self, telegram_user_id: int) -> tuple[str, str, str]:
        """Return `(tenant_uuid_str, tenant_code, tenant_name)` for an authorized user."""
        tenant_key = self._config.user_tenant_map.get(
            telegram_user_id,
            self._config.default_tenant_id,
        )
        cached = self._cache.get(tenant_key)
        if cached is not None:
            return cached

        engine = get_engine()
        with engine.connect() as conn:
            stmt = select(Tenant.id, Tenant.tenant_code, Tenant.name, Tenant.is_active)
            try:
                parsed_uuid = uuid.UUID(tenant_key)
                stmt = stmt.where(Tenant.id == parsed_uuid)
            except ValueError:
                stmt = stmt.where(Tenant.tenant_code == tenant_key)
            row = conn.execute(stmt).first()

        if row is None:
            raise ValueError(f"Configured tenant {tenant_key!r} does not exist in tenants table.")
        if not row.is_active:
            raise ValueError(f"Configured tenant {row.tenant_code!r} is inactive.")

        resolved = (str(row.id), str(row.tenant_code), str(row.name))
        self._cache[tenant_key] = resolved
        return resolved


def check_private_and_allowlisted(
    update: Update,
    config: TelegramBotConfig,
) -> tuple[bool, str | None]:
    """Fail-closed authorization guard enforcing private chats and numeric user allowlist."""
    chat = update.effective_chat
    user = update.effective_user
    if chat is None or user is None:
        return False, "Unable to verify Telegram sender."
    if chat.type != "private":
        return False, "RestroMind AI is enabled for private direct chats only."
    if user.is_bot:
        return False, "Bot accounts are not permitted."
    if config.allow_public_access:
        return True, None
    if not config.allowed_user_ids:
        return False, (
            "Access denied: TELEGRAM_ALLOWED_USER_IDS is empty. "
            "Use /id in a private chat to inspect your numeric user ID and add it to .env."
        )
    if user.id not in config.allowed_user_ids:
        return False, "Access denied: your Telegram user ID is not allowlisted for this workspace."
    return True, None


def authenticate_update(
    update: Update,
    config: TelegramBotConfig,
    resolver: TenantResolver,
) -> AuthenticatedTelegramContext:
    """Validate private-chat allowlist membership and bind trusted server tenant_id."""
    ok, err = check_private_and_allowlisted(update, config)
    if not ok:
        raise PermissionError(err or "Unauthorized Telegram request.")

    chat = update.effective_chat
    user = update.effective_user
    assert chat is not None and user is not None

    tenant_id, tenant_code, tenant_name = resolver.resolve_for_user(user.id)
    return AuthenticatedTelegramContext(
        telegram_user_id=user.id,
        telegram_chat_id=chat.id,
        username=user.username or user.first_name or str(user.id),
        tenant_id=tenant_id,
        tenant_code=tenant_code,
        tenant_name=tenant_name,
    )
