import os
import re
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram import Bot
from aiogram.types import CallbackQuery, Message, User
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import engine as db
from database.admin_dao import AdminDAO
from database.admin_models import BotAdmin
from database.duel_dao import DuelDAO
from database.mod_dao import MuteDAO
from database.models import Base
from database.stats_dao import StatsDAO
from handlers import command_admin, command_help
from middlewares import dead_mute
from utils import duel_scheduler
from utils.helpers import msk_now


class OwnerGameMuteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.maker = async_sessionmaker(engine, expire_on_commit=False)
        for module in (command_admin, dead_mute, duel_scheduler):
            self.enterContext(patch.object(module, "async_session_maker", self.maker))
        self.enterContext(patch.dict(os.environ, {"OWNER_ID": "42"}))
        self.enterContext(patch.object(command_admin, "flush_stats", AsyncMock()))
        self.bot = Bot("123456:test-token")
        self.addAsyncCleanup(self.bot.session.close)
        self.api = self.enterContext(patch.object(Bot, "__call__", AsyncMock()))
        self.user = User(id=17, first_name="А & Б", username="SomeUser", is_bot=False)
        self.can_delete = True
        self.enterContext(patch.object(self.bot, "get_chat_member", side_effect=self.lookup))
        async with self.maker() as session:
            session.add(BotAdmin(tg_id=77, added_by=42, added_at=msk_now()))
            await StatsDAO(session).bump({}, {17: ("someuser", "Имя", msk_now())})

    async def lookup(self, chat_id, user_id):
        if user_id == self.bot.id:
            return SimpleNamespace(can_delete_messages=self.can_delete)
        self.assertEqual(user_id, self.user.id)
        return SimpleNamespace(status="member", user=self.user)

    def message(self, text, sender=42, chat=-100, reply=None, **extra):
        data = {
            "message_id": 12, "date": datetime.now(timezone.utc), "text": text,
            "chat": {"id": chat, "type": "supergroup" if chat < 0 else "private"},
            "from": {"id": sender, "first_name": "Егор", "username": "lerow_play", "is_bot": False},
            **extra,
        }
        if reply is not None:
            data["reply_to_message"] = dict(data, message_id=10, text="Привет", **{"from": reply})
        return Message.model_validate(data, context={"bot": self.bot})

    async def dispatch(self, message):
        await command_admin.admin_router.propagate_event("message", message, bot=self.bot, raw_state=None)

    async def test_reply_mute_tag_unmute_and_chat_scope(self):
        await self.dispatch(self.message("!МуТ", reply=self.user))
        self.assertIn("@SomeUser", self.api.await_args.args[0].text)
        async with self.maker() as session:
            dao = DuelDAO(session)
            soul = await dao.is_dead(-100, 17)
            self.assertEqual(soul.resurrect_at - soul.dies_at, timedelta(hours=1))
            self.assertEqual(await dao.top_fighters(-100), ([], []))
            await dao.kill(-200, 17, "SomeUser", "Имя")
            await MuteDAO(session).mute(17, "SomeUser", "Имя", None, 42)
        await self.dispatch(self.message("  !АнМуТ @sOmEuSer "))
        async with self.maker() as session:
            self.assertIsNone(await DuelDAO(session).is_dead(-100, 17))
            self.assertIsNotNone(await DuelDAO(session).is_dead(-200, 17))
            self.assertIsNotNone(await MuteDAO(session).is_muted(17))

    async def test_tag_mute_expires_and_revives(self):
        await self.dispatch(self.message("!мут @SomeUser"))
        async with self.maker() as session:
            until = (await DuelDAO(session).is_dead(-100, 17)).resurrect_at
        with patch.object(duel_scheduler, "msk_now", return_value=until):
            self.assertEqual(await duel_scheduler.duel_tick(self.bot), (1, 0))
        self.assertIn("@SomeUser воскрес", self.api.await_args.args[0].text)

    async def test_only_owner_has_access_by_default_and_forwarding_is_blocked(self):
        for msg in (
            self.message("!мут", sender=77, reply=self.user),
            self.message("!мут", sender=99, reply=self.user),
            self.message("!мут", chat=42, reply=self.user),
            self.message("!мут @SomeUser", sender_chat={"id": -100, "type": "supergroup"}),
            self.message("!мут @SomeUser", forward_origin={
                "type": "user", "sender_user": self.user, "date": datetime.now(timezone.utc)
            }),
        ):
            await self.dispatch(msg)
        self.api.assert_not_awaited()
        async with self.maker() as session:
            self.assertFalse(await DuelDAO(session).list_all())
            await DuelDAO(session).kill(-100, 17, "", "")
        await self.dispatch(self.message("!анмут", sender=77, reply=self.user))
        async with self.maker() as session:
            self.assertIsNotNone(await DuelDAO(session).is_dead(-100, 17))

    async def test_reply_without_tag_and_unmute_duel_death(self):
        target = self.user.model_copy(update={"username": None})
        async with self.maker() as session:
            await DuelDAO(session).kill(-100, 17, "", "А & Б", ttl=timedelta(hours=2))
        await self.dispatch(self.message("!анмут", reply=target))
        self.assertIn('tg://user?id=17">А &amp; Б', self.api.await_args.args[0].text)
        async with self.maker() as session:
            self.assertIsNone(await DuelDAO(session).is_dead(-100, 17))
        await self.dispatch(self.message("!анмут", reply=target))
        self.assertIn("нет игрового мута", self.api.await_args.args[0].text)

    async def test_invalid_targets_and_missing_permissions(self):
        self.user = self.user.model_copy(update={"username": "Changed"})
        await self.dispatch(self.message("!мут @SomeUser"))
        await self.dispatch(self.message("!мут", reply=self.bot_user()))
        await self.dispatch(self.message("!мут @Other", reply=self.user))
        await self.dispatch(self.message("!мут"))
        self.can_delete = False
        await self.dispatch(self.message("!мут", reply=self.user))
        self.assertIn("право удалять", self.api.await_args.args[0].text)
        async with self.maker() as session:
            self.assertFalse(await DuelDAO(session).list_all())

    def bot_user(self):
        return User(id=self.bot.id, first_name="Bot", is_bot=True)

    async def test_owner_game_commands_only_bypass_game_mute(self):
        async with self.maker() as session:
            await DuelDAO(session).kill(-100, 42, "lerow_play", "Егор")
        middleware = dead_mute.DeadMuteMiddleware()
        handler = AsyncMock()
        for text in ("привет", "!мут текст", "!дуэль", "!анмут @user и ещё"):
            await middleware(handler, self.message(text), {})
        handler.assert_not_awaited()
        for text in ("!мут @SomeUser", "!анмут @SomeUser"):
            await middleware(handler, self.message(text), {})
        self.assertEqual(handler.await_count, 2)
        async with self.maker() as session:
            await MuteDAO(session).mute(42, "lerow_play", "Егор", None, 77)
        await middleware(handler, self.message("!анмут @SomeUser"), {})
        self.assertEqual(handler.await_count, 2)

    async def test_help_only_in_owner_dm_by_default(self):
        for chat, sender in ((-100, 42), (77, 77)):
            text = await command_help.with_admin_block("Помощь", self.message("!помощь", sender, chat))
            self.assertNotIn("!мут", text)
        await command_help.help_cmd(self.message("!помощь", chat=42))
        text = self.api.await_args.args[0].text
        self.assertIn("как при проигрыше в дуэли", text)
        self.assertIn("снимает мут после дуэли, рулетки", text)
        self.assertLessEqual(len(re.sub(r"<[^>]*>", "", text).encode("utf-16-le")) // 2, 4096)

    async def click(self, data, sender=42, chat=42):
        call = CallbackQuery.model_validate({
            "id": "test", "chat_instance": "test", "data": data,
            "from": {"id": sender, "first_name": "Admin", "is_bot": False},
            "message": self.message("Админы", chat=chat),
        }, context={"bot": self.bot})
        await command_admin.admin_router.propagate_event(
            "callback_query", call, bot=self.bot, state=AsyncMock(), raw_state=None,
        )

    async def test_owner_can_grant_and_revoke_from_private_panel(self):
        def button(label):
            kb = self.api.await_args.args[0].reply_markup
            return next(b.callback_data for row in kb.inline_keyboard for b in row if b.text == label)

        with patch.object(self.bot, "get_chat", return_value=SimpleNamespace(username="admin77")):
            await self.click("ad:admins")
            await self.click(button("🔇 Игровые муты"))
            self.assertIn(command_admin.GAME_MUTE_HELP, self.api.await_args.args[0].text)
            await self.click(button("Выдать · @admin77"))
            revoke = button("Отозвать · @admin77")
            self.assertTrue(await command_admin.can_game_mute(77))
            dm = self.message("!помощь", sender=77, chat=77)
            help_text = await command_help.with_admin_block("Помощь", dm)
            self.assertIn(command_admin.GAME_MUTE_HELP, help_text)
            self.assertNotIn("!чат", help_text)
            self.assertNotIn("!мут", await command_help.with_admin_block(
                "Помощь", self.message("!помощь", sender=77)
            ))
            await self.dispatch(self.message("!мут", sender=77, reply=self.user))
            async with self.maker() as session:
                self.assertIsNotNone(await DuelDAO(session).is_dead(-100, 17))
            await self.dispatch(self.message("!анмут @SomeUser", sender=77))
            async with self.maker() as session:
                self.assertIsNone(await DuelDAO(session).is_dead(-100, 17))
            await self.click(revoke)
            self.assertFalse(await command_admin.can_game_mute(77))
            self.assertNotIn("!мут", await command_help.with_admin_block("Помощь", dm))
            self.api.reset_mock()
            await self.dispatch(self.message("!мут", sender=77, reply=self.user))
            self.api.assert_not_awaited()

    async def test_grants_require_owner_private_panel_and_active_admin(self):
        await self.click("ad:gm:77:1", sender=77, chat=77)
        await self.click("ad:gm:77:1", chat=-100)
        self.api.assert_not_awaited()
        self.assertFalse(await command_admin.can_game_mute(77))
        await self.click("ad:gm:99:1")
        self.assertFalse(await command_admin.is_admin(99))
        await self.click("ad:gm:42:0")
        self.assertTrue(await command_admin.can_game_mute(42))
        async with self.maker() as session:
            dao = AdminDAO(session)
            await dao.add(88, "other", "", 42)
            await dao.set_game_mute(77, True)
        await self.click("ad:gm:88:1", sender=77, chat=77)
        self.assertFalse(await command_admin.can_game_mute(88))
        async with self.maker() as session:
            dao = AdminDAO(session)
            await dao.remove(77)
            self.assertFalse(await dao.can_game_mute(77))
            await dao.add(77, "admin77", "", 42)
            self.assertFalse(await dao.can_game_mute(77))

    async def test_granted_commands_bypass_only_game_mute_until_revoked(self):
        async with self.maker() as session:
            await DuelDAO(session).kill(-100, 77, "admin77", "Админ")
            await AdminDAO(session).set_game_mute(77, True)
        handler = AsyncMock()
        middleware = dead_mute.DeadMuteMiddleware()
        command = self.message("!анмут @SomeUser", sender=77)
        await middleware(handler, command, {})
        await middleware(handler, self.message("текст", sender=77), {})
        handler.assert_awaited_once()
        async with self.maker() as session:
            await MuteDAO(session).mute(77, "", "", None, 42)
        await middleware(handler, command, {})
        handler.assert_awaited_once()
        async with self.maker() as session:
            await MuteDAO(session).unmute(77)
            await AdminDAO(session).set_game_mute(77, False)
        await middleware(handler, command, {})
        handler.assert_awaited_once()

    async def test_upgrade_existing_admins_once_and_preserve_grants_on_restart(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as conn:
            await conn.exec_driver_sql(
                "CREATE TABLE bot_admins (tg_id BIGINT PRIMARY KEY, username VARCHAR, "
                "title VARCHAR, added_by BIGINT, added_at DATETIME)"
            )
            await conn.exec_driver_sql("INSERT INTO bot_admins (tg_id) VALUES (77)")
        with patch.object(db, "engine", engine):
            await db.init_db()
            async with maker() as session:
                dao = AdminDAO(session)
                self.assertTrue(await dao.exists(77))
                self.assertFalse(await dao.can_game_mute(77))
                self.assertTrue(await dao.set_game_mute(77, True))
            await db.init_db()
            async with maker() as session:
                self.assertTrue(await AdminDAO(session).can_game_mute(77))
