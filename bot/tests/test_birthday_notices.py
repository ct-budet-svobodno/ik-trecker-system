import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database.models import Activists, BirthdayNotice
from utils import birthday_notices


class BirthdayNoticeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        tracker = Path(directory.name) / "tracker.db"
        with closing(sqlite3.connect(tracker)) as db:
            db.executescript("""
                CREATE TABLE users (id INTEGER, telegram_id INTEGER, is_active INTEGER,
                                    role TEXT, leadership_position TEXT);
                CREATE TABLE direction_heads (user_id INTEGER);
                INSERT INTO users VALUES
                    (1, 101, 1, 'MANAGER', NULL),
                    (2, 102, 1, 'ADMIN', 'CHAIRMAN'),
                    (3, 103, 1, 'ADMIN', NULL),
                    (4, 104, 0, 'MANAGER', NULL),
                    (5, 105, 1, 'EMPLOYEE', NULL),
                    (6, NULL, 1, 'MANAGER', NULL),
                    (7, 107, 1, 'ADMIN', NULL);
                INSERT INTO direction_heads VALUES (3);
                ALTER TABLE users ADD COLUMN full_name TEXT DEFAULT 'Иван';
                UPDATE users SET full_name = 'Мария & <Маша>' WHERE id = 1;
            """)
        engine = create_async_engine(f"sqlite+aiosqlite:///{Path(directory.name) / 'bot.db'}")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.run_sync(Activists.__table__.create)
            await conn.run_sync(BirthdayNotice.__table__.create)
            for name, birthday, active in (
                ("Анна", datetime(2000, 2, 29), True),
                ("Борис", datetime(2001, 2, 28), True),
                ("Виктор", datetime(2001, 2, 28), False),
            ):
                await conn.execute(Activists.__table__.insert().values(
                    fio=name, birthday=birthday, is_active=active, tg_username="", email="",
                    studak=0, group="", phone="", clothes_size="", someone_div="", ik_div="",
                ))
        self.enterContext(patch.dict(os.environ, {
            "TRACKER_DB_PATH": str(tracker),
            "BIRTHDAY_CHAT_ID": "-1004376207047",
            "BIRTHDAY_THREAD_ID": "6",
        }))
        self.enterContext(patch.object(birthday_notices, "async_session_maker", async_sessionmaker(engine)))
        self.bot = AsyncMock()
        self.now = datetime(2026, 2, 27)

    async def test_midnight_digest_mentions_only_active_linked_leaders(self):
        await birthday_notices._tick(self.bot, self.now - timedelta(seconds=1))
        self.bot.send_message.assert_not_awaited()
        await birthday_notices._tick(self.bot, self.now)
        await birthday_notices._tick(self.bot, self.now + timedelta(hours=1))
        self.bot.send_message.assert_awaited_once()
        call = self.bot.send_message.await_args
        self.assertEqual(call.args[0], -1004376207047)
        self.assertEqual(call.kwargs["message_thread_id"], 6)
        self.assertEqual(call.kwargs["parse_mode"], "HTML")
        text = call.args[1]
        self.assertIn("• Анна\n• Борис", text)
        self.assertNotIn("Виктор", text)
        self.assertIn("Мария &amp; &lt;Маша&gt;", text)
        self.assertEqual(text.count("tg://user?id="), 3)
        for uid in (101, 102, 103):
            self.assertIn(f'tg://user?id={uid}"', text)

    async def test_vasya_only_on_december_29_at_midnight(self):
        midnight = datetime(2026, 12, 29)
        await birthday_notices._tick(self.bot, midnight - timedelta(seconds=1))
        self.bot.send_message.assert_not_awaited()
        await birthday_notices._tick(self.bot, midnight)
        self.bot.send_message.assert_awaited_once()
        text = self.bot.send_message.await_args.args[1]
        self.assertIn("Завтра, 30.12", text)
        self.assertIn("Вася Пупкин — ЦТ, Дизайн (тест)", text)
        for days in (1, 365):
            await birthday_notices._tick(self.bot, midnight + timedelta(days=days))
        self.bot.send_message.assert_awaited_once()

    async def test_retries_after_network_failure(self):
        self.bot.send_message.side_effect = [OSError("network"), None]
        with self.assertLogs(birthday_notices.logger, "ERROR"):
            await birthday_notices._tick(self.bot, self.now)
        await birthday_notices._tick(self.bot, self.now + timedelta(minutes=1))
        self.bot.send_message.assert_awaited_once()
        await birthday_notices._tick(self.bot, self.now + timedelta(minutes=5))
        self.assertEqual(self.bot.send_message.await_count, 2)

    async def test_missing_topic_does_not_send_to_general(self):
        with patch.dict(os.environ, {"BIRTHDAY_THREAD_ID": ""}):
            await birthday_notices._tick(self.bot, self.now)
        self.bot.send_message.assert_not_awaited()

    async def test_no_message_without_birthdays(self):
        await birthday_notices._tick(self.bot, self.now + timedelta(days=1))
        self.bot.send_message.assert_not_awaited()
