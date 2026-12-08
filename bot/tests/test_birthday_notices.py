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
        self.enterContext(patch.dict(os.environ, {"TRACKER_DB_PATH": str(tracker)}))
        self.enterContext(patch.object(birthday_notices, "async_session_maker", async_sessionmaker(engine)))
        self.bot = AsyncMock()
        self.now = datetime(2026, 2, 28, 9)

    async def test_daily_digest_only_to_linked_active_leaders(self):
        await birthday_notices._tick(self.bot, self.now - timedelta(minutes=1))
        self.bot.send_message.assert_not_awaited()

        await birthday_notices._tick(self.bot, self.now)
        await birthday_notices._tick(self.bot, self.now + timedelta(hours=1))
        calls = self.bot.send_message.await_args_list
        self.assertEqual([call.args[0] for call in calls], [101, 102, 103])
        for call in calls:
            self.assertIn("• Анна\n• Борис", call.args[1])
            self.assertNotIn("Виктор", call.args[1])

    async def test_retries_only_the_recipient_with_a_temporary_failure(self):
        self.bot.send_message.side_effect = [OSError("network"), None, None, None]
        with self.assertLogs(birthday_notices.logger, "ERROR"):
            await birthday_notices._tick(self.bot, self.now)
        await birthday_notices._tick(self.bot, self.now + timedelta(minutes=1))
        await birthday_notices._tick(self.bot, self.now + timedelta(minutes=5))
        self.assertEqual([call.args[0] for call in self.bot.send_message.await_args_list], [101, 102, 103, 101])

    async def test_no_message_without_birthdays(self):
        await birthday_notices._tick(self.bot, self.now + timedelta(days=1))
        self.bot.send_message.assert_not_awaited()
