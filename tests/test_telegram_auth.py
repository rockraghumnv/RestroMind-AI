"""Tests for Telegram config parsing and private-chat / public-access authorization."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.app.channels.telegram.auth import check_private_and_allowlisted
from backend.app.channels.telegram.config import TelegramBotConfig, TelegramConfigError


def _fake_update(*, user_id: int = 999999, chat_type: str = "private", is_bot: bool = False):
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=user_id, type=chat_type),
        effective_user=SimpleNamespace(id=user_id, is_bot=is_bot, username="tester", first_name="Tester"),
    )


def test_fail_closed_when_allowlist_empty_and_public_disabled() -> None:
    cfg = TelegramBotConfig(
        bot_token="123:abc",
        allowed_user_ids=frozenset(),
        default_tenant_id="NAMMA_OOTA",
        user_tenant_map={},
        max_concurrent_requests=2,
        allow_public_access=False,
    )
    ok, err = check_private_and_allowlisted(_fake_update(user_id=42), cfg)
    assert ok is False
    assert err and "TELEGRAM_ALLOWED_USER_IDS is empty" in err


def test_allowlisted_user_allowed_when_public_disabled() -> None:
    cfg = TelegramBotConfig(
        bot_token="123:abc",
        allowed_user_ids=frozenset({42}),
        default_tenant_id="NAMMA_OOTA",
        user_tenant_map={},
        max_concurrent_requests=2,
        allow_public_access=False,
    )
    assert check_private_and_allowlisted(_fake_update(user_id=42), cfg) == (True, None)
    ok, err = check_private_and_allowlisted(_fake_update(user_id=99), cfg)
    assert ok is False
    assert err and "not allowlisted" in err


def test_public_access_allows_any_private_human_but_blocks_groups_and_bots() -> None:
    cfg = TelegramBotConfig(
        bot_token="123:abc",
        allowed_user_ids=frozenset(),
        default_tenant_id="NAMMA_OOTA",
        user_tenant_map={},
        max_concurrent_requests=2,
        allow_public_access=True,
    )
    assert check_private_and_allowlisted(_fake_update(user_id=777777), cfg) == (True, None)

    ok_group, _ = check_private_and_allowlisted(_fake_update(user_id=777777, chat_type="group"), cfg)
    assert ok_group is False

    ok_bot, _ = check_private_and_allowlisted(_fake_update(user_id=777777, is_bot=True), cfg)
    assert ok_bot is False


def test_from_env_public_flag_and_wildcard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_DEFAULT_TENANT_ID", "NAMMA_OOTA")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "")
    monkeypatch.setenv("TELEGRAM_ALLOW_PUBLIC", "true")
    cfg = TelegramBotConfig.from_env()
    assert cfg.allow_public_access is True
    assert cfg.allowed_user_ids == frozenset()

    monkeypatch.setenv("TELEGRAM_ALLOW_PUBLIC", "false")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "*")
    cfg_star = TelegramBotConfig.from_env()
    assert cfg_star.allow_public_access is True
    assert cfg_star.allowed_user_ids == frozenset()

    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "bad_value")
    with pytest.raises(TelegramConfigError):
        TelegramBotConfig.from_env()
