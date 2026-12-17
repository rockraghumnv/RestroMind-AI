"""Local entrypoint to run the RestroMind AI LangGraph Telegram Analytics Bot."""

from __future__ import annotations

import logging
from pathlib import Path
import sys

# Ensure repository root is importable when invoked as `.venv/bin/python scripts/run_telegram_bot.py`
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dotenv import load_dotenv

from backend.app.channels.telegram import TelegramConfigError, create_telegram_application


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    # Keep third-party HTTP debug logs quiet so bot tokens and API keys never appear in logs
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.INFO)


def main() -> int:
    load_dotenv(override=False)
    _configure_logging()
    logger = logging.getLogger(__name__)

    try:
        application = create_telegram_application()
    except TelegramConfigError as exc:
        logger.error("Telegram startup configuration error: %s", exc)
        return 1
    except Exception as exc:
        logger.error("RestroMind AI startup failed: %s", exc)
        return 1

    logger.info("Starting RestroMind AI Telegram bot via long polling (Ctrl+C to stop)...")
    try:
        application.run_polling(drop_pending_updates=True)
    except KeyboardInterrupt:
        logger.info("Received KeyboardInterrupt; stopping Telegram bot gracefully.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
