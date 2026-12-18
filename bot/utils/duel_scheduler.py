"""Фоновая задача дуэлей: воскрешения и протухшие флаги.

Раз в полминуты забираем тех, чей час смерти вышел, и пишем во флуд.
Флаги старше 3 дней сносим молча — человек просто снова уязвим.
Одна осечка задачу не убивает: цикл вечный, как дни рождения.
"""
import asyncio
import logging
from collections import defaultdict

from aiogram import Bot

from database.duel_dao import DuelDAO
from database.engine import async_session_maker
from utils.helpers import msk_now

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 30


def _who(user_id: int, username: str | None, display: str | None) -> str:
    import html as _html

    tag = (username or "").strip().lstrip("@")
    if tag:
        return f"@{tag}"
    name = _html.escape((display or "").strip() or "боец")
    return f'<a href="tg://user?id={user_id}">{name}</a>'


async def duel_tick(bot: Bot) -> tuple[int, int]:
    """Один проход: воскресить due, снести протухшие флаги.
    Возвращает (воскрешено, снято флагов) — удобно для тестов."""
    now = msk_now()
    async with async_session_maker() as session:
        dao = DuelDAO(session)
        revived = await dao.revive_due(now)
        expired = await dao.expire_flags(now)

    # У всего залпа общее время воскрешения. Не шлём десять сообщений подряд.
    groups = defaultdict(list)
    for soul in revived:
        groups[soul.chat_id, soul.resurrect_at].append(_who(soul.user_id, soul.username, soul.display))
    for (chat_id, _), names in groups.items():
        verb = "воскрес" if len(names) == 1 else "воскресли"
        try:
            await bot.send_message(
                chat_id,
                f"Возрадуемся! {', '.join(names)} {verb}!\nУдачи в следующий раз",
                parse_mode="HTML",
            )
        except Exception:
            logger.exception("Не смог объявить воскрешение в чате %s", chat_id)
    return len(revived), expired


async def duel_worker(bot: Bot) -> None:
    while True:
        try:
            await duel_tick(bot)
        except Exception:
            logger.exception("Ошибка в задаче дуэлей")
        await asyncio.sleep(INTERVAL_SECONDS)
