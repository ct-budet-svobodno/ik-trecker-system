"""Личные уведомления руководству о сегодняшних именинниках актива."""

import asyncio
import logging
import os
import sqlite3
from calendar import isleap
from contextlib import closing
from datetime import date, datetime, time, timedelta
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.sqlite import insert

from database.engine import async_session_maker
from database.models import Activists, BirthdayNotice
from utils.helpers import msk_now

logger = logging.getLogger(__name__)
SEND_FROM = time(9)
POLL_SECONDS = 60
RETRY_DELAY = timedelta(minutes=5)


def _recipient_ids(path: Path) -> list[int]:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        rows = db.execute(
            """SELECT telegram_id FROM users
               WHERE is_active = 1 AND telegram_id > 0
                 AND (role = 'MANAGER' OR leadership_position IS NOT NULL
                      OR EXISTS (SELECT 1 FROM direction_heads WHERE user_id = users.id))
               ORDER BY id"""
        )
        return [row[0] for row in rows]


async def _birthday_names(today: date) -> list[str]:
    month_days = [today.strftime("%m-%d")]
    if today.month == 2 and today.day == 28 and not isleap(today.year):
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
    if now.time() < SEND_FROM:
        return
    today = now.date()
    names = await _birthday_names(today)
    if not names:
        return
    tracker_path = Path(os.getenv("TRACKER_DB_PATH", "/tracker-data/ik_tracker.db"))
    if not tracker_path.is_file():
        return
    recipients = await asyncio.to_thread(_recipient_ids, tracker_path)
    async with async_session_maker() as session:
        skip = set(await session.scalars(select(BirthdayNotice.telegram_id).where(
            BirthdayNotice.day == today,
            or_(BirthdayNotice.retry_after.is_(None), BirthdayNotice.retry_after > now),
        )))
    text = "🎂 Сегодня день рождения отмечают:\n" + "\n".join(f"• {name}" for name in names)
    if len(text) > 4000:
        text = text[:3950].rsplit("\n", 1)[0] + "\n…"

    for telegram_id in recipients:
        if telegram_id in skip:
            continue
        claimed_until = await _claim(today, telegram_id, now)
        if claimed_until is None:
            continue
        try:
            await bot.send_message(telegram_id, text, request_timeout=30)
        except (TelegramForbiddenError, TelegramBadRequest) as exc:
            logger.info("Уведомление о дне рождения не доставлено: %s", exc)
        except TelegramRetryAfter as exc:
            await _update_claim(today, telegram_id, claimed_until, now + timedelta(seconds=exc.retry_after))
            break
        except Exception:
            logger.exception("Ошибка отправки уведомления о дне рождения, повторим позже")
            continue
        await _update_claim(today, telegram_id, claimed_until, None)


async def birthday_notice_worker(bot: Bot) -> None:
    while True:
        try:
            await _tick(bot, msk_now())
        except Exception:
            logger.exception("Ошибка проверки дней рождения")
        await asyncio.sleep(POLL_SECONDS)
