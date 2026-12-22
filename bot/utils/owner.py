"""Проверки владельца для обработчиков и игровых мутов."""
import logging
import os
import re

from aiogram.types import Message


def owner_id() -> int | None:
    raw = os.getenv("OWNER_ID", "").strip()
    try:
        return int(raw) if raw else None
    except ValueError:
        logging.getLogger(__name__).error("OWNER_ID должен быть числом, а не %r", raw)
        return None


def owner_game_command(message: Message) -> bool:
    return bool(
        message.chat.type in ("group", "supergroup")
        and message.from_user and not message.from_user.is_bot
        and message.from_user.id == owner_id()
        and not message.sender_chat and not message.forward_origin
        and re.fullmatch(r"!(?:мут|анмут)(?:\s+@[a-zA-Z0-9_]{1,32})?",
                         (message.text or "").strip().casefold())
    )
