"""Telegram bot bootstrap wiring LangGraph, Gemini providers, SQLite checkpoints, & PDFs."""

from __future__ import annotations

import logging
import os

from dotenv import load_dotenv
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from ...analytics_engine.agents import AgentRuntimeConfig, ProviderRegistry
from ...analytics_engine.context import ContextBuilder
from ...analytics_engine.execution import ExecutionConfig, ReadOnlyPostgreSQLExecutor, SQLAstValidator
from ...analytics_engine.graph import (
    AgenticAnalyticsOrchestrator,
    GraphWorkflowDeps,
    ThreadCheckpointManager,
)
from ...database.connection import get_database_url
from ...reporting import PDFReportService
from .auth import TenantResolver
from .config import TelegramBotConfig
from .handlers import TelegramAnalyticsHandlers

logger = logging.getLogger(__name__)


def _build_readonly_executor(runtime_cfg: AgentRuntimeConfig) -> ReadOnlyPostgreSQLExecutor:
    load_dotenv(override=False)
    ro_url = (os.getenv("READONLY_DATABASE_URL") or "").strip()
    exec_cfg = ExecutionConfig(timeout_ms=10_000, max_rows=500)
    if ro_url:
        return ReadOnlyPostgreSQLExecutor(
            readonly_database_url=ro_url,
            config=exec_cfg,
            enforce_separate_role=True,
        )

    allow_dev = runtime_cfg.allow_dev_tx_readonly or (
        runtime_cfg.app_env == "development" and os.getenv("ALLOW_DEV_TX_READONLY") is None
    )
    if allow_dev:
        logger.warning(
            "READONLY_DATABASE_URL is unset in development; using ReadOnlyPostgreSQLExecutor with enforce_separate_role=False (SQLGlot + SET TRANSACTION READ ONLY + 10s statement_timeout + ROLLBACK)."
        )
        return ReadOnlyPostgreSQLExecutor(
            readonly_database_url=get_database_url(),
            config=exec_cfg,
            enforce_separate_role=False,
        )

    return ReadOnlyPostgreSQLExecutor(config=exec_cfg, enforce_separate_role=True)


def create_telegram_application() -> Application:
    """Build and wire the asynchronous python-telegram-bot Application cleanly."""
    bot_cfg = TelegramBotConfig.from_env()
    runtime_cfg = AgentRuntimeConfig.from_env()

    if bot_cfg.allow_public_access:
        logger.info(
            "TELEGRAM_ALLOW_PUBLIC is enabled: any non-bot user in a private chat can access tenant %s.",
            bot_cfg.default_tenant_id,
        )
    elif not bot_cfg.allowed_user_ids:
        logger.warning(
            "TELEGRAM_ALLOWED_USER_IDS is empty: all private chat requests except /id will be denied fail-closed."
        )

    tenant_resolver = TenantResolver(bot_cfg)
    # Verify default tenant at startup so misconfigurations fail early without leaking secrets
    t_uuid, t_code, t_name = tenant_resolver.resolve_for_user(-1)
    logger.info("Verified default tenant at startup: code=%s name=%s uuid=%s", t_code, t_name, t_uuid)

    registry = ProviderRegistry(runtime_config=runtime_cfg)
    # Verify Gemini API key / config early cleanly
    registry.get("intent")

    context_builder = ContextBuilder(include_live_db=True)
    validator = SQLAstValidator(context_builder.catalog)
    executor = _build_readonly_executor(runtime_cfg)
    report_service = PDFReportService(output_dir=runtime_cfg.report_output_dir)
    deps = GraphWorkflowDeps(
        runtime_config=runtime_cfg,
        registry=registry,
        context_builder=context_builder,
        validator=validator,
        executor=executor,
        report_service=report_service,
    )
    checkpoint_manager = ThreadCheckpointManager(db_path=runtime_cfg.checkpoint_path)

    state_holder: dict[str, TelegramAnalyticsHandlers | None] = {"handlers": None}

    async def _post_init(_app: Application) -> None:
        saver = await checkpoint_manager.open()
        orchestrator = AgenticAnalyticsOrchestrator(deps=deps, checkpointer=saver)
        handlers = TelegramAnalyticsHandlers(
            bot_config=bot_cfg,
            runtime_config=runtime_cfg,
            tenant_resolver=tenant_resolver,
            checkpoint_manager=checkpoint_manager,
            orchestrator=orchestrator,
        )
        state_holder["handlers"] = handlers
        logger.info(
            "RestroMind AI Telegram bot initialized (token=%s, model=%s, concurrency=%s)",
            bot_cfg.masked_token_preview(),
            runtime_cfg.default_model,
            bot_cfg.max_concurrent_requests,
        )

    async def _post_shutdown(_app: Application) -> None:
        await checkpoint_manager.close()
        executor.close()
        logger.info("RestroMind AI Telegram bot shutdown completed cleanly.")

    app = (
        Application.builder()
        .token(bot_cfg.bot_token)
        .concurrent_updates(True)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )

    async def _dispatch(method_name: str, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        handlers = state_holder["handlers"]
        if handlers is None:
            return
        await getattr(handlers, method_name)(update, context)

    private_only = filters.ChatType.PRIVATE
    app.add_handler(CommandHandler("id", lambda u, c: _dispatch("cmd_id", u, c), filters=private_only))
    app.add_handler(CommandHandler("start", lambda u, c: _dispatch("cmd_start", u, c), filters=private_only))
    app.add_handler(CommandHandler("help", lambda u, c: _dispatch("cmd_help", u, c), filters=private_only))
    app.add_handler(CommandHandler("status", lambda u, c: _dispatch("cmd_status", u, c), filters=private_only))
    app.add_handler(CommandHandler("new", lambda u, c: _dispatch("cmd_new", u, c), filters=private_only))
    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND & private_only,
            lambda u, c: _dispatch("handle_text_message", u, c),
        )
    )
    return app
