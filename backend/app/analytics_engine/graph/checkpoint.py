"""Async SQLite checkpoint and isolated user-thread session management for LangGraph."""

from __future__ import annotations

from datetime import UTC, datetime
import logging
from pathlib import Path

import aiosqlite
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

logger = logging.getLogger(__name__)


def build_thread_id(
    *,
    tenant_id: str,
    telegram_user_id: int,
    telegram_chat_id: int,
    session_epoch: int,
) -> str:
    """Construct a strict tenant + user + chat + epoch isolated LangGraph thread ID."""
    return f"tg:{tenant_id}:u:{telegram_user_id}:c:{telegram_chat_id}:s{session_epoch}"


class ThreadCheckpointManager:
    """Manages swappable LangGraph SQLite checkpointing and `/new` thread resets."""

    def __init__(self, db_path: Path | str = Path("data/runtime/langgraph_checkpoints.sqlite")) -> None:
        self._db_path = Path(db_path)
        self._conn: aiosqlite.Connection | None = None
        self._checkpointer: AsyncSqliteSaver | None = None

    @property
    def checkpointer(self) -> AsyncSqliteSaver:
        if self._checkpointer is None:
            raise RuntimeError("ThreadCheckpointManager has not been opened yet.")
        return self._checkpointer

    async def open(self) -> AsyncSqliteSaver:
        """Open SQLite WAL connection cleanly and initialize LangGraph + session tables."""
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self._db_path))
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_thread_sessions (
                tenant_id TEXT NOT NULL,
                telegram_user_id INTEGER NOT NULL,
                telegram_chat_id INTEGER NOT NULL,
                session_epoch INTEGER NOT NULL DEFAULT 1,
                updated_at_utc TEXT NOT NULL,
                PRIMARY KEY (tenant_id, telegram_user_id, telegram_chat_id)
            );
            """
        )
        await self._conn.commit()
        self._checkpointer = AsyncSqliteSaver(self._conn)
        await self._checkpointer.setup()
        logger.info("Initialized LangGraph SQLite checkpointer at %s", self._db_path)
        return self._checkpointer

    async def close(self) -> None:
        """Close underlying SQLite connection gracefully on shutdown."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None
            self._checkpointer = None

    async def get_active_thread_id(
        self,
        *,
        tenant_id: str,
        telegram_user_id: int,
        telegram_chat_id: int,
    ) -> str:
        """Return the active isolated thread_id for this tenant + user + chat."""
        if self._conn is None:
            raise RuntimeError("ThreadCheckpointManager is not open.")
        async with self._conn.execute(
            """
            SELECT session_epoch
            FROM user_thread_sessions
            WHERE tenant_id = ? AND telegram_user_id = ? AND telegram_chat_id = ?
            """,
            (tenant_id, telegram_user_id, telegram_chat_id),
        ) as cur:
            row = await cur.fetchone()
        if row is not None:
            epoch = int(row[0])
        else:
            epoch = 1
            now_utc = datetime.now(UTC).isoformat()
            await self._conn.execute(
                """
                INSERT INTO user_thread_sessions (
                    tenant_id, telegram_user_id, telegram_chat_id, session_epoch, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (tenant_id, telegram_user_id, telegram_chat_id, epoch, now_utc),
            )
            await self._conn.commit()

        return build_thread_id(
            tenant_id=tenant_id,
            telegram_user_id=telegram_user_id,
            telegram_chat_id=telegram_chat_id,
            session_epoch=epoch,
        )

    async def start_new_thread(
        self,
        *,
        tenant_id: str,
        telegram_user_id: int,
        telegram_chat_id: int,
    ) -> str:
        """Reset conversation state via `/new` by deleting old thread checkpoints and bumping epoch."""
        if self._conn is None or self._checkpointer is None:
            raise RuntimeError("ThreadCheckpointManager is not open.")

        old_thread = await self.get_active_thread_id(
            tenant_id=tenant_id,
            telegram_user_id=telegram_user_id,
            telegram_chat_id=telegram_chat_id,
        )
        old_epoch = int(old_thread.rsplit(":s", 1)[1])
        new_epoch = old_epoch + 1
        now_utc = datetime.now(UTC).isoformat()

        try:
            await self._checkpointer.adelete_thread(old_thread)
        except Exception:
            logger.warning("Could not delete prior checkpoint thread %s during /new", old_thread)

        await self._conn.execute(
            """
            INSERT INTO user_thread_sessions (
                tenant_id, telegram_user_id, telegram_chat_id, session_epoch, updated_at_utc
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (tenant_id, telegram_user_id, telegram_chat_id)
            DO UPDATE SET session_epoch = excluded.session_epoch, updated_at_utc = excluded.updated_at_utc
            """,
            (tenant_id, telegram_user_id, telegram_chat_id, new_epoch, now_utc),
        )
        await self._conn.commit()
        return build_thread_id(
            tenant_id=tenant_id,
            telegram_user_id=telegram_user_id,
            telegram_chat_id=telegram_chat_id,
            session_epoch=new_epoch,
        )
