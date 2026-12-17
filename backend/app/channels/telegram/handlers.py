"""Thin async Telegram command and message handlers delegating to LangGraph."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import uuid

from telegram import Update
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from ...analytics_engine.agents import AgentRuntimeConfig
from ...analytics_engine.graph import (
    AgenticAnalyticsOrchestrator,
    AnalyticsChatRequest,
    ThreadCheckpointManager,
)
from .auth import TenantResolver, authenticate_update
from .config import TelegramBotConfig

logger = logging.getLogger(__name__)

_TELEGRAM_MSG_MAX = 3900


def _split_telegram_message(text: str, max_len: int = _TELEGRAM_MSG_MAX) -> list[str]:
    clean = (text or "").strip()
    if not clean:
        return ["(No response text produced.)"]
    if len(clean) <= max_len:
        return [clean]

    chunks: list[str] = []
    remaining = clean
    while len(remaining) > max_len:
        split_at = remaining.rfind("\n\n", 0, max_len)
        if split_at <= 0:
            split_at = remaining.rfind("\n", 0, max_len)
        if split_at <= 0:
            split_at = remaining.rfind(" ", 0, max_len)
        if split_at <= 0:
            split_at = max_len
        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks


async def _send_safe_text(update: Update, text: str) -> None:
    msg = update.effective_message
    if msg is None:
        return
    for chunk in _split_telegram_message(text):
        try:
            await msg.reply_text(chunk, parse_mode=ParseMode.MARKDOWN)
        except BadRequest:
            await msg.reply_text(chunk)


class TelegramAnalyticsHandlers:
    """Thin Telegram handler layer (no SQL/business/orchestration logic inside handlers)."""

    def __init__(
        self,
        *,
        bot_config: TelegramBotConfig,
        runtime_config: AgentRuntimeConfig,
        tenant_resolver: TenantResolver,
        checkpoint_manager: ThreadCheckpointManager,
        orchestrator: AgenticAnalyticsOrchestrator,
    ) -> None:
        self._bot_cfg = bot_config
        self._runtime_cfg = runtime_config
        self._resolver = tenant_resolver
        self._checkpoints = checkpoint_manager
        self._orchestrator = orchestrator
        self._semaphore = asyncio.Semaphore(bot_config.max_concurrent_requests)

    async def cmd_id(self, update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
        """Return sender's numeric Telegram user ID in private chat without calling Gemini or DB."""
        chat = update.effective_chat
        user = update.effective_user
        if chat is None or user is None or chat.type != "private":
            return
        if self._bot_cfg.allow_public_access:
            status = "public access enabled"
        else:
            allowed = user.id in self._bot_cfg.allowed_user_ids
            status = "authorized" if allowed else "not allowlisted"
        await _send_safe_text(
            update,
            f"Your Telegram user ID: `{user.id}`\nAllowlist status: `{status}`",
        )

    async def cmd_start(self, update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
        try:
            auth = authenticate_update(update, self._bot_cfg, self._resolver)
        except PermissionError as exc:
            await _send_safe_text(update, str(exc))
            return

        await _send_safe_text(
            update,
            f"Welcome to *RestroMind AI*, {auth.username}!\n"
            f"Workspace: *{auth.tenant_name}* (`{auth.tenant_code}`)\n\n"
            "Ask restaurant analytics questions in plain language, follow up conversationally, "
            "or ask for a detailed PDF report.\n\n"
            "Examples:\n"
            "- _Show total net sales by outlet in October 2026_\n"
            "- _Compare October vs November sales across outlets and explain what changed_\n"
            "- _Which Swiggy and Zomato payouts have short receipts or are pending?_\n"
            "- _Generate a PDF report for this_\n\n"
            "Commands: /help, /status, /new, /id",
        )

    async def cmd_help(self, update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
        try:
            authenticate_update(update, self._bot_cfg, self._resolver)
        except PermissionError as exc:
            await _send_safe_text(update, str(exc))
            return

        await _send_safe_text(
            update,
            "*RestroMind AI Commands & Capabilities*\n"
            "- `/start` — Initialize workspace greeting\n"
            "- `/new` — Clear current thread memory and start a fresh analytics conversation\n"
            "- `/status` — Show active tenant, model, and thread status\n"
            "- `/id` — Show your Telegram numeric user ID\n\n"
            "Supported analytics:\n"
            "POS & aggregator net sales, catering invoices & receivables, Swiggy/Zomato payouts, "
            "vendor purchase invoices & payables aging, petty cash expenses, Cash-UPI variances, "
            "and bank statement flows/balances.",
        )

    async def cmd_status(self, update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
        try:
            auth = authenticate_update(update, self._bot_cfg, self._resolver)
        except PermissionError as exc:
            await _send_safe_text(update, str(exc))
            return

        thread_id = await self._checkpoints.get_active_thread_id(
            tenant_id=auth.tenant_id,
            telegram_user_id=auth.telegram_user_id,
            telegram_chat_id=auth.telegram_chat_id,
        )
        await _send_safe_text(
            update,
            "*RestroMind AI Status*\n"
            f"- Tenant: `{auth.tenant_code}` ({auth.tenant_name})\n"
            f"- Thread ID: `{thread_id}`\n"
            f"- Default Gemini Model: `{self._runtime_cfg.default_model}`\n"
            f"- Auto PDF Reports: `{'enabled' if self._runtime_cfg.report_auto_generation else 'disabled'}`\n"
            f"- Max Concurrent Requests: `{self._bot_cfg.max_concurrent_requests}`",
        )

    async def cmd_new(self, update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
        try:
            auth = authenticate_update(update, self._bot_cfg, self._resolver)
        except PermissionError as exc:
            await _send_safe_text(update, str(exc))
            return

        new_thread = await self._checkpoints.start_new_thread(
            tenant_id=auth.tenant_id,
            telegram_user_id=auth.telegram_user_id,
            telegram_chat_id=auth.telegram_chat_id,
        )
        await _send_safe_text(
            update,
            f"Started a fresh conversation thread (`{new_thread}`). Ask your next analytics question!",
        )

    async def handle_text_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        chat = update.effective_chat
        if msg is None or chat is None or not msg.text:
            return

        try:
            auth = authenticate_update(update, self._bot_cfg, self._resolver)
        except PermissionError as exc:
            if chat.type == "private":
                await _send_safe_text(update, str(exc))
            return
        except Exception as exc:
            logger.exception("Server-side tenant resolution failed for user=%s", update.effective_user.id if update.effective_user else "unknown")
            await _send_safe_text(update, "Tenant configuration error. Please check server `.env` settings.")
            return

        user_text = msg.text.strip()
        if not user_text:
            return

        ack_msg = await msg.reply_text("Analyzing your request...")
        await context.bot.send_chat_action(chat_id=chat.id, action=ChatAction.TYPING)

        async with self._semaphore:
            thread_id = await self._checkpoints.get_active_thread_id(
                tenant_id=auth.tenant_id,
                telegram_user_id=auth.telegram_user_id,
                telegram_chat_id=auth.telegram_chat_id,
            )
            req = AnalyticsChatRequest(
                request_id=uuid.uuid4().hex[:12],
                message=user_text,
                trusted_tenant_id=auth.tenant_id,
                tenant_label=f"{auth.tenant_name} ({auth.tenant_code})",
                telegram_user_id=auth.telegram_user_id,
                telegram_chat_id=auth.telegram_chat_id,
                thread_id=thread_id,
            )
            last_status_text = ["Analyzing your request..."]

            async def _on_progress(status_msg: str) -> None:
                if status_msg == last_status_text[0]:
                    return
                last_status_text[0] = status_msg
                try:
                    await ack_msg.edit_text(status_msg)
                    await context.bot.send_chat_action(chat_id=chat.id, action=ChatAction.TYPING)
                except Exception:
                    pass

            try:
                response = await self._orchestrator.handle_message(req, on_progress=_on_progress)
            except Exception:
                logger.exception("Unhandled orchestration failure request_id=%s", req.request_id)
                await _safe_delete_ack(ack_msg)
                await _send_safe_text(
                    update,
                    "An unexpected internal error occurred while analyzing your question. Please try again shortly.",
                )
                return

        await _safe_delete_ack(ack_msg)

        reply_body = response.response_text
        if response.suggested_follow_ups:
            suggestions = "\n".join(f"- _{s}_" for s in response.suggested_follow_ups[:3])
            reply_body = f"{reply_body}\n\n*Suggested follow-ups:*\n{suggestions}"

        await _send_safe_text(update, reply_body)

        # Deliver PDF cleanly via send_document and delete temp PDF afterwards
        if response.pdf_path:
            pdf_file = Path(response.pdf_path)
            try:
                if pdf_file.exists():
                    await context.bot.send_chat_action(chat_id=chat.id, action=ChatAction.UPLOAD_DOCUMENT)
                    with pdf_file.open("rb") as fh:
                        await msg.reply_document(
                            document=fh,
                            filename=response.pdf_filename or pdf_file.name,
                            caption=(response.report_title or "RestroMind AI PDF Report")[:1000],
                        )
            finally:
                try:
                    if pdf_file.exists():
                        pdf_file.unlink()
                except OSError:
                    logger.warning("Failed to delete temporary PDF artifact %s", pdf_file)


async def _safe_delete_ack(ack_msg) -> None:
    try:
        await ack_msg.delete()
    except Exception:
        pass
