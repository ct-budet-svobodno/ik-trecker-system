import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import GetChatAdministrators
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database.models import Activists, Base
from database.profile_models import ActivistLink
from database.stats_dao import StatsDAO
from handlers import command_all
from utils.faculties import FACULTIES, faculty_for_group
from utils.helpers import msk_now


def message(text, user_id=1, username=None, admins=(), sender_chat=None):
    return SimpleNamespace(
        text=text,
        chat=SimpleNamespace(id=-100, type="supergroup"),
        from_user=SimpleNamespace(id=user_id, username=username, is_bot=False, full_name="Ксения Зенищева"),
        sender_chat=SimpleNamespace(id=sender_chat) if sender_chat else None,
        bot=SimpleNamespace(get_chat_administrators=AsyncMock(
            return_value=[SimpleNamespace(user=SimpleNamespace(id=uid)) for uid in admins],
        )),
        reply=AsyncMock(),
        answer=AsyncMock(),
    )


async def dispatch(msg):
    command = await command_all.MentionCommand()(msg)
    if command:
        await command_all.all_cmd(msg, **command)


class MentionCommandsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"OWNER_ID": "10"}))
        self.enterContext(patch.object(command_all, "_last_call", {}))

    async def test_recognizes_all_faculties_and_preserves_announcement(self):
        self.assertEqual(len(FACULTIES), 8)
        parse = command_all.MentionCommand()
        for faculty in FACULTIES:
            for spelling in (faculty.lower(), faculty, faculty.capitalize()):
                with self.subTest(command=spelling):
                    result = await parse(message(f"!{spelling}\nСбор в 18:00"))
                    self.assertEqual(result, {"faculty": faculty, "announcement": "Сбор в 18:00"})
        self.assertEqual(await parse(message("!Общий сбор Текст")), {
            "faculty": None, "announcement": "Текст",
        })
        self.assertEqual(await parse(message("!ИтиАБд")), {
            "faculty": "ФИТИАБД", "announcement": "",
        })
        self.assertFalse(await parse(message("!НАБОР")))
        self.assertFalse(await parse(message("|НАБ")))
        self.assertFalse(await parse(message("Просто текст |все")))
        self.assertEqual(faculty_for_group("мэо25-1"), "МЭО")
        self.assertEqual(faculty_for_group("Факультет экономики и бизнеса"), "ФЭБ")
        self.assertIsNone(faculty_for_group("Набор25-1"))
        self.assertIsNone(faculty_for_group("Э25-1"))

    async def test_requires_chat_admin_owner_or_explicitly_authorized_leader(self):
        for msg in (
            message("|все", user_id=10),
            message("|все", admins=(1,)),
            message("|все", sender_chat=-100),
        ):
            with self.subTest(msg=msg):
                self.assertTrue(await command_all._can_call(msg))
        for username in (
            "Authentichek_96", "diaa_le", "KKeyWest", "meowwow66", "milana00_00",
            "pamelonyyy", "Pockemon05", "vvvvvvvviko4ka", "yanejettt",
        ):
            with self.subTest(username=username):
                leader = message("|все", username=username)
                self.assertTrue(await command_all._can_call(leader))
                leader.bot.get_chat_administrators.assert_not_awaited()
        self.assertFalse(await command_all._can_call(message("|все", sender_chat=-200, admins=(1,))))
        unavailable = message("|все")
        unavailable.bot.get_chat_administrators.side_effect = TelegramBadRequest(
            method=GetChatAdministrators(chat_id=-100), message="Bad Request",
        )
        self.assertFalse(await command_all._can_call(unavailable))
        for alias in (*command_all.ALL_ALIASES, "!НАБ", "!Факультет экономики и бизнеса"):
            with self.subTest(alias=alias):
                denied = message(alias)
                await dispatch(denied)
                denied.reply.assert_awaited_once()
                denied.answer.assert_not_awaited()
        self.assertEqual(command_all._last_call, {})

    async def test_faculty_uses_active_profiles_and_shares_chat_cooldown(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as session:
            for activist_id, tag, group, active in (
                (1, "", "НАБ НБ25-1", True),
                (2, "tag_only", "НАБ", True),
                (3, "@TAG_ONLY", "НАБ", True),
                (4, "other_faculty", "МЭО25-1", True),
                (5, "inactive", "НАБ", False),
                (6, "unknown", "Э25-1", True),
                (7, "", "НАБ", True),
            ):
                session.add(Activists(
                    id=activist_id, tg_username=tag, fio="Иванова Анна", group=group,
                    is_active=active, email="", studak=0, phone="", clothes_size="",
                    someone_div="", ik_div="",
                ))
            session.add(ActivistLink(tg_id=601, activist_id=1, username=None))
            session.add(ActivistLink(tg_id=603, activist_id=7, username="linked_user"))
            seen = msk_now()
            await StatsDAO(session).bump(
                {(-100, 602, seen.date()): 1},
                {602: (None, "Участник без анкеты", seen)},
            )
        self.enterContext(patch.object(command_all, "async_session_maker", maker))
        self.enterContext(patch.object(command_all, "flush_stats", new_callable=AsyncMock))
        faculty = message("!нАб Сбор <сейчас>", user_id=10)
        await dispatch(faculty)
        self.assertIn("Сбор &lt;сейчас&gt;", faculty.answer.await_args_list[0].args[0])
        self.assertEqual(
            faculty.answer.await_args_list[1].args[0],
            '<a href="tg://user?id=601">Анна Иванова</a> '
            '<a href="tg://user?id=603">@linked_user</a> @tag_only',
        )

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
