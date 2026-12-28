"""Напоминание руководству в теме суперчата за день до дня рождения."""

import asyncio
import logging
import os
import sqlite3
from calendar import isleap
from contextlib import closing
from datetime import date, datetime, time, timedelta
from html import escape
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramRetryAfter
from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.sqlite import insert

from database.engine import async_session_maker
from database.models import Activists, BirthdayNotice
from utils.helpers import msk_now

logger = logging.getLogger(__name__)
POLL_SECONDS = 60
RETRY_DELAY = timedelta(minutes=5)


def _leaders(path: Path) -> list[tuple[int, str]]:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        rows = db.execute(
            """SELECT telegram_id, full_name FROM users
               WHERE is_active = 1 AND telegram_id > 0
                 AND (role = 'MANAGER' OR leadership_position IS NOT NULL
                      OR EXISTS (SELECT 1 FROM direction_heads WHERE user_id = users.id))
               ORDER BY id"""
        )
        return list(rows)


async def _birthday_names(birthday: date) -> list[str]:
    month_days = [birthday.strftime("%m-%d")]
    if birthday.month == 2 and birthday.day == 28 and not isleap(birthday.year):
        month_days.append("02-29")
    async with async_session_maker() as session:
        names = await session.scalars(
            select(Activists.fio)
            .where(Activists.is_active.is_(True), func.strftime("%m-%d", Activists.birthday).in_(month_days))
            .order_by(Activists.fio)
        )
        return [" ".join(name.split()) for name in names if name.strip()]


async def _claim(day: date, telegram_id: int, now: datetime) -> datetime | None:
    retry_after = now + RETRY_DELAY
    async with async_session_maker() as session:
        statement = insert(BirthdayNotice).values(day=day, telegram_id=telegram_id, retry_after=retry_after)
        result = await session.execute(statement.on_conflict_do_update(
            index_elements=[BirthdayNotice.day, BirthdayNotice.telegram_id],
            set_={"retry_after": retry_after},
            where=BirthdayNotice.retry_after <= now,
        ))
        await session.commit()
        return retry_after if result.rowcount else None


async def _update_claim(day: date, telegram_id: int, claimed_until: datetime, retry_after: datetime | None) -> None:
    async with async_session_maker() as session:
        await session.execute(update(BirthdayNotice).where(
            BirthdayNotice.day == day,
            BirthdayNotice.telegram_id == telegram_id,
            BirthdayNotice.retry_after == claimed_until,
        ).values(retry_after=retry_after))
        await session.commit()


async def _tick(bot: Bot, now: datetime) -> None:
    chat_id = int(os.getenv("BIRTHDAY_CHAT_ID") or 0)
    thread_id = int(os.getenv("BIRTHDAY_THREAD_ID") or 0)
    if chat_id >= 0 or thread_id <= 0:
        return

    today = now.date()
    async with async_session_maker() as session:
        sent_or_pending = await session.scalar(select(BirthdayNotice.day).where(
            BirthdayNotice.day == today,
            BirthdayNotice.telegram_id == chat_id,
            or_(BirthdayNotice.retry_after.is_(None), BirthdayNotice.retry_after > now),
        ))
    if sent_or_pending:
        return

    tomorrow = today + timedelta(days=1)
    names = await _birthday_names(tomorrow)
    # Разовая проверка без фиктивной анкеты в общем реестре актива.
    if tomorrow == date(2026, 12, 30):
        test_activist = Activists(fio="Вася Пупкин", ik_div="ЦТ, Дизайн")
        names.append(f"{test_activist.fio} — {test_activist.ik_div} (тест)")
    if not names:
        return

    tracker_path = Path(os.getenv("TRACKER_DB_PATH", "/tracker-data/ik_tracker.db"))
    if not tracker_path.is_file():
        logger.warning("Нет доступа к базе трекера для отметки руководителей")
        return
    leaders = await asyncio.to_thread(_leaders, tracker_path)
    mentions = " ".join(
        f'<a href="tg://user?id={uid}">{escape(name.strip() or "Руководитель")}</a>'
        for uid, name in leaders
    )
    text = f"🎂 Завтра, {tomorrow:%d.%m}, день рождения отмечают:\n"
    text += "\n".join(f"• {escape(name)}" for name in names)
    if mentions:
        text += f"\n\n{mentions}"

    claimed_until = await _claim(today, chat_id, now)
    if claimed_until is None:
        return
    try:
        await bot.send_message(
            chat_id, text, message_thread_id=thread_id, parse_mode="HTML", request_timeout=30,
        )
    except TelegramRetryAfter as exc:
        await _update_claim(today, chat_id, claimed_until, now + timedelta(seconds=exc.retry_after))
    except Exception:
        logger.exception("Ошибка отправки уведомления о дне рождения, повторим позже")
    else:
        await _update_claim(today, chat_id, claimed_until, None)


async def birthday_notice_worker(bot: Bot) -> None:
    while True:
        try:
            await _tick(bot, msk_now())
        except Exception:
            logger.exception("Ошибка проверки дней рождения")
        now = msk_now()
        midnight = datetime.combine(now.date() + timedelta(days=1), time.min)
        await asyncio.sleep(min(POLL_SECONDS, (midnight - now).total_seconds()))
