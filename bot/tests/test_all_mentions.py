import os
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendRichMessage
from aiogram.types import InputRichMessage
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database.admin_models import BotAdmin
from database.models import Activists, Base
from database.profile_models import ActivistLink
from database.stats_dao import StatsDAO
from handlers import command_all
from utils.faculties import FACULTIES, faculty_for_group
from utils.helpers import msk_now
from utils.study_groups import academic_stage


def message(text, user_id=1, username=None, sender_chat=None):
    return SimpleNamespace(
        text=text,
        chat=SimpleNamespace(id=-100, type="supergroup"),
        from_user=SimpleNamespace(id=user_id, username=username, is_bot=False),
        sender_chat=SimpleNamespace(id=sender_chat) if sender_chat else None,
        is_topic_message=True,
        message_thread_id=7,
        bot=SimpleNamespace(send_rich_message=AsyncMock(), get_chat_administrators=AsyncMock()),
        reply=AsyncMock(),
        answer=AsyncMock(),
    )


async def dispatch(msg):
    command = await command_all.MentionCommand()(msg)
    if command:
        await command_all.all_cmd(msg, **command)


class MentionCommandsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ, {"OWNER_ID": "10"}))
        self.enterContext(patch.object(command_all, "_last_call", {}))
        self.enterContext(patch.object(command_all, "moscow_today", return_value=date(2026, 12, 9)))
        self.enterContext(patch.object(command_all, "flush_stats", new_callable=AsyncMock))
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.maker = async_sessionmaker(engine, expire_on_commit=False)
        self.enterContext(patch.object(command_all, "async_session_maker", self.maker))
        async with self.maker() as session:
            for activist_id, tag, group, faculty, active in (
                (1, "", "НАБ НБ26-1", None, True),
                (2, "tag_only", "НБ26-2", "НАБ", True),
                (3, "@TAG_ONLY", "НАБ НБ26-2", None, True),
                (4, "other_faculty", "МЭО26-1", None, True),
                (5, "inactive", "НАБ НБ26-1", None, False),
                (6, "unknown", "Э26-1", None, True),
                (7, "", "НАБ НБ23-1", None, True),
                (8, "graduate_25", "НАБ НБ21-1", None, True),
                (9, "graduate_24", "НАБ НБ20-1", None, True),
                (11, "master", "Магистратура 2025, ПИ25-1", "ФИТИАБД", True),
            ):
                session.add(Activists(
                    id=activist_id, tg_username=tag, fio="Иванова Анна", group=group,
                    faculty=faculty, is_active=active, email="", studak=0, phone="",
                    clothes_size="", someone_div="", ik_div="",
                ))
            session.add(ActivistLink(tg_id=601, activist_id=1, username=None))
            session.add(ActivistLink(tg_id=603, activist_id=7, username="linked_user"))
            seen = msk_now()
            session.add(BotAdmin(tg_id=20, added_by=10, added_at=seen.replace(tzinfo=None)))
            await StatsDAO(session).bump(
                {(-100, 602, seen.date()): 1},
                {602: (None, "Участник без анкеты", seen)},
            )

    async def test_recognizes_faculties_and_course_commands(self):
        parse = command_all.MentionCommand()
        for faculty in FACULTIES:
            result = await parse(message(f"!{faculty.lower()}\nСбор в 18:00"))
            self.assertEqual((result["faculty"], result["announcement"]), (faculty, "Сбор в 18:00"))
        for text, faculty, stage, number in (
            ("!ИтиАБд", "ФИТИАБД", None, None),
            ("!бак 1", None, "бак", 1),
            ("!бак 2", None, "бак", 2),
            ("!бак 3", None, "бак", 3),
            ("!бак 4", None, "бак", 4),
            ("бак 4", None, "бак", 4),
            ("!мага 1", None, "мага", 1),
            ("!мага 2", None, "мага", 2),
            ("!выпуск", None, "выпуск", None),
            ("!выпуск 2025", None, "выпуск", 2025),
            ("!нАб БАК 1", "НАБ", "бак", 1),
        ):
            with self.subTest(text=text):
                self.assertEqual(await parse(message(f"{text}\nСбор")), dict(
                    faculty=faculty, stage=stage, degree=None, number=number, announcement="Сбор",
                ))
        result = await parse(message("!наб выпуск мага 2025"))
        self.assertEqual((result["faculty"], result["stage"], result["degree"], result["number"]),
                         ("НАБ", "выпуск", "мага", 2025))
        self.assertIn("error", await parse(message("!мага 3")))
        self.assertFalse(await parse(message("!НАБОР")))
        self.assertFalse(await parse(message("|НАБ")))
        self.assertFalse(await parse(message("Просто текст |все")))
        self.assertEqual(faculty_for_group("мэо25-1"), "МЭО")
        self.assertIsNone(faculty_for_group("Э25-1"))

    def test_academic_boundaries_and_legacy_groups(self):
        self.assertEqual(academic_stage("НАБ НБ23-1", date(2026, 12, 9)), ("бак", 4))
        self.assertEqual(academic_stage("НБ23-1", date(2027, 6, 30)), ("бак", 4))
        self.assertEqual(academic_stage("НБ23-1", date(2027, 7, 1)), ("выпуск", 2027))
        self.assertEqual(academic_stage("НБ26-1", date(2026, 8, 31)), ("", None))
        self.assertEqual(academic_stage("НБ26-1", date(2026, 9, 1)), ("бак", 1))
        self.assertEqual(academic_stage("Магистратура 2025, ПИ25-1", date(2027, 7, 1)), ("выпуск", 2027))
        self.assertEqual(academic_stage("ПИМ25-1", date(2026, 9, 1)), ("мага", 2))
        self.assertEqual(academic_stage("выпуск 2024", date(2026, 9, 1)), ("выпуск", 2024))
        self.assertEqual(academic_stage("НАБ", date(2026, 9, 1)), ("", None))

    async def test_permissions_use_bot_roles_and_active_profiles(self):
        async with self.maker() as session:
            for msg in (message("|все", user_id=10), message("|все", user_id=20),
                        message("|все", username="Authentichek_96")):
                self.assertTrue(await command_all._can_call(session, msg, scoped=False))
            for msg in (message("!наб", user_id=601), message("!наб", username="Tag_Only")):
                self.assertTrue(await command_all._can_call(session, msg, scoped=True))
                self.assertFalse(await command_all._can_call(session, msg, scoped=False))
            for msg in (message("!наб", username="inactive"), message("!наб", sender_chat=-100),
                        message("!наб", sender_chat=-200), message("!наб")):
                self.assertFalse(await command_all._can_call(session, msg, scoped=True))
                msg.bot.get_chat_administrators.assert_not_awaited()

        for alias in (*command_all.ALL_ALIASES, "!НАБ", "!бак 1"):
            denied = message(alias)
            await dispatch(denied)
            denied.reply.assert_awaited_once()
            denied.answer.assert_not_awaited()
        self.assertEqual(command_all._last_call, {})

    async def test_faculty_renders_telegram_table_and_keeps_cooldown(self):
        faculty = message("!нАб Сбор <сейчас>", user_id=601)
        await dispatch(faculty)
        rich = faculty.bot.send_rich_message.await_args.kwargs
        self.assertEqual(rich["message_thread_id"], 7)
        body = rich["rich_message"].html
        self.assertIn("Сбор &lt;сейчас&gt;", body)
        self.assertIn("<th>Группа</th>", body)
        self.assertIn('tg://user?id=601', body)
        self.assertIn('tg://user?id=603', body)
        self.assertEqual(body.count("@tag_only"), 1)
        self.assertIn("Выпуск 2025", body)
        self.assertIn("НАБ НБ26-1", body)
        self.assertNotIn("@other_faculty", body)
        self.assertNotIn("@inactive", body)

        common = message("!all", user_id=10)
        await dispatch(common)
        common.answer.assert_not_awaited()
        common.reply.assert_awaited_once()

        command_all._last_call.clear()
        common = message("|все", user_id=10)
        await dispatch(common)
        mentions = common.answer.await_args_list[1].args[0]
        self.assertIn('tg://user?id=602', mentions)
        self.assertIn("@other_faculty", mentions)
        self.assertNotIn("@inactive", mentions)

    async def test_course_sections_alumni_filter_and_faculty_fallback(self):
        course = message("!бак 1", user_id=601)
        await dispatch(course)
        body = course.answer.await_args.args[0]
        self.assertIn("<b>МЭО</b>", body)
        self.assertIn("<b>НАБ</b>", body)
        self.assertIn("Факультет не указан", body)
        self.assertIn(command_all.DIVIDER, body)
        self.assertNotIn("@master", body)

        command_all._last_call.clear()
        alumni = message("!выпуск 2025", user_id=601)
        await dispatch(alumni)
        body = alumni.answer.await_args.args[0]
        self.assertIn("Выпуск 2025", body)
        self.assertIn("@graduate_25", body)
        self.assertNotIn("@graduate_24", body)

        command_all._last_call.clear()
        faculty = message("!итиабд мага 2", user_id=601)
        faculty.bot.send_rich_message.side_effect = TelegramBadRequest(
            method=SendRichMessage(chat_id=-100, rich_message=InputRichMessage(html="<p>Test</p>")),
            message="Unsupported rich message",
        )
        await dispatch(faculty)
        body = faculty.answer.await_args.args[0]
        self.assertIn("Магистратура, 2 курс", body)
        self.assertIn("@master", body)
        self.assertNotIn("@tag_only", body)

    async def test_dual_faculties_and_two_alumni_degrees(self):
        async with self.maker() as session:
            mixed = await session.get(Activists, 11)
            mixed.education = {
                "bachelor": {"faculty": "ФИТИАБД", "status": "graduated", "year": 2025, "group": "ПИ21-1"},
                "master": {"faculty": "НАБ", "status": "studying", "year": 2025, "group": "НБ25-1"},
            }
            graduate = await session.get(Activists, 8)
            graduate.education = {
                "bachelor": {"faculty": "ФИТИАБД", "status": "graduated", "year": 2023, "group": "ПИ19-1"},
                "master": {"faculty": "МЭО", "status": "graduated", "year": 2025, "group": "МЭО23-1"},
            }
            await session.commit()
        old_faculty = message("!итиабд", user_id=601)
        await dispatch(old_faculty)
        table = old_faculty.bot.send_rich_message.await_args.kwargs["rich_message"].html
        self.assertIn("<th>Бакалавриат</th><th>Магистратура</th>", table)
        self.assertIn("ФИТИАБД · Выпуск 2025", table)
        self.assertIn("НАБ · Учится с 2025", table)
        self.assertIn("@master", table)

        command_all._last_call.clear()
        new_faculty = message("!наб мага 2", user_id=601)
        await dispatch(new_faculty)
        table = new_faculty.bot.send_rich_message.await_args.kwargs["rich_message"].html
        self.assertIn("@master", table)
        self.assertNotIn("@graduate_25", table)

        command_all._last_call.clear()
        alumni = message("!выпуск", user_id=601)
        await dispatch(alumni)
        body = alumni.answer.await_args.args[0]
        self.assertEqual(body.count("@graduate_25"), 1)
        self.assertIn("Выпуск 2023 · бакалавриат", body)
        self.assertIn("Выпуск 2025 · магистратура", body)
        self.assertIn("@master", body)

        command_all._last_call.clear()
        alumni = message("!выпуск бак 2025", user_id=601)
        await dispatch(alumni)
        body = alumni.answer.await_args.args[0]
        self.assertIn("@master", body)
        self.assertNotIn("@graduate_25", body)
