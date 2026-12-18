import asyncio
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import feature_dao
from database.duel_dao import DuelDAO
from database.mod_dao import MuteDAO
from database.models import Base
from database.stats_dao import StatsDAO
from handlers import command_duel as duel
from middlewares import dead_mute
from utils import duel_scheduler
from utils.helpers import msk_now


def member(chat_id, uid):
    user = SimpleNamespace(id=uid, username=f"user{uid}", full_name="Имя", is_bot=uid in (90, 99))
    if uid == 10:
        user.username, user.full_name = None, "А & Б"
    return SimpleNamespace(user=user, status="left" if uid == 91 else "member",
                           can_delete_messages=uid == 99)


def command(chat_id=-1, sender=100):
    return SimpleNamespace(
        chat=SimpleNamespace(id=chat_id, type="supergroup"),
        from_user=member(chat_id, sender).user, sender_chat=None, forward_origin=None,
        bot=SimpleNamespace(id=99, get_chat_member=AsyncMock(side_effect=member)),
        answer=AsyncMock(), reply=AsyncMock(), delete=AsyncMock(), text="!ОрЕшНиК",
    )


class OreshnikTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.maker = async_sessionmaker(engine, expire_on_commit=False)
        for module in (duel, feature_dao, dead_mute, duel_scheduler):
            self.enterContext(patch.object(module, "async_session_maker", self.maker))
        self.enterContext(patch.object(duel, "flush_stats", AsyncMock()))
        self.enterContext(patch.object(duel, "asyncio", SimpleNamespace(sleep=AsyncMock())))
        await feature_dao.ensure_defaults()
        now = msk_now()
        async with self.maker() as session:
            await StatsDAO(session).bump({
                (chat, uid, now.date()): 1
                for chat in (-1, -2) for uid in range(1, 21)
            }, {})

    async def test_exact_ten_current_members_messages_and_resurrection(self):
        msg = command(-3)
        now = msk_now()
        async with self.maker() as session:
            await StatsDAO(session).bump({
                (-3, uid, now.date()): 1 for uid in [*range(1, 13), 90, 91, 99, 100]
            }, {})
            dao = DuelDAO(session)
            await dao.raise_flag(-3, 10, "", "")
            await dao.kill(-3, 11, "", "", ttl=timedelta(hours=3))
            await MuteDAO(session).mute(12, "", "", None, 100)
        await duel.duel_router.message.trigger(msg)
        self.assertEqual(msg.answer.await_count, 3)
        first, second, result = msg.answer.await_args_list
        self.assertEqual(first.args[0], 'Запуск системы "Орешник" 3...2...1...')
        self.assertEqual(second.args[0], "Милана, стреляй!")
        names, suffix = result.args[0].split(" попали под удар ракеты, ")
        self.assertEqual(suffix, "воскрешение наступит через 2 часа")
        self.assertCountEqual(names.split(", "), [f"@user{i}" for i in range(1, 10)]
                              + ['<a href="tg://user?id=10">А &amp; Б</a>'])
        async with self.maker() as session:
            dao = DuelDAO(session)
            until = await dao.oreshnik_until(-3)
            batch = [s for s in await dao.list_dead(-3) if s.resurrect_at == until]
            self.assertCountEqual([s.user_id for s in batch], range(1, 11))
            self.assertEqual({until - s.dies_at for s in batch}, {timedelta(hours=2)})
            await dao.kill(-3, 1, "", "", ttl=timedelta(minutes=10))
            self.assertEqual((await dao.is_dead(-3, 1)).resurrect_at, until)

        event, handler = command(-3, 1), AsyncMock()
        middleware = dead_mute.DeadMuteMiddleware()
        await middleware(handler, event, {})
        event.delete.assert_awaited_once()
        handler.assert_not_awaited()
        with patch.object(dead_mute, "msk_now", return_value=until):
            await middleware(handler, event, {})
        handler.assert_awaited_once()
        bot = SimpleNamespace(send_message=AsyncMock())
        with patch.object(duel_scheduler, "msk_now", return_value=until):
            self.assertEqual(await duel_scheduler.duel_tick(bot), (10, 0))
        bot.send_message.assert_awaited_once()
        self.assertIn("воскресли", bot.send_message.await_args.args[1])
        async with self.maker() as session:
            self.assertEqual([s.user_id for s in await DuelDAO(session).list_dead(-3)], [11])

    async def test_parallel_calls_and_cooldown_per_chat(self):
        first, second = command(), command(sender=101)
        await asyncio.gather(duel.oreshnik_cmd(first), duel.oreshnik_cmd(second))
        self.assertEqual(first.answer.await_count + second.answer.await_count, 3)
        again = command(sender=102)
        await duel.oreshnik_cmd(again)
        self.assertIn("Перезарядка", again.reply.await_args.args[0])
        again.bot.get_chat_member.assert_not_awaited()
        other = command(-2)
        await duel.oreshnik_cmd(other)
        self.assertEqual(other.answer.await_count, 3)
        async with self.maker() as session:
            dao = DuelDAO(session)
            self.assertEqual(len(await dao.list_dead(-1)), 10)
            until = await dao.oreshnik_until(-1)
            await dao.revive_due(until)
        with patch.object(duel, "msk_now", return_value=until), patch(
            "database.duel_dao.msk_now", return_value=until
        ):
            await duel.oreshnik_cmd(again)
        self.assertEqual(again.answer.await_count, 3)

    async def test_shortage_and_no_delete_rights_do_not_start_cooldown(self):
        msg = command(-4)
        await duel.oreshnik_cmd(msg)
        self.assertIn("10 живых", msg.reply.await_args.args[0])
        denied = command()
        denied.bot.get_chat_member.side_effect = None
        denied.bot.get_chat_member.return_value = SimpleNamespace(can_delete_messages=False)
        await duel.oreshnik_cmd(denied)
        denied.answer.assert_not_awaited()
        async with self.maker() as session:
            for chat in (-1, -4):
                self.assertIsNone(await DuelDAO(session).oreshnik_until(chat))
                self.assertFalse(await DuelDAO(session).list_dead(chat))

    async def test_change_during_countdown_aborts_whole_batch(self):
        msg = command()
        async def change(*args):
            if args[0] == "Милана, стреляй!":
                async with self.maker() as session:
                    await DuelDAO(session).kill(-1, 1, "", "")
        msg.answer.side_effect = change
        with patch.object(duel.random, "shuffle", side_effect=lambda ids: ids.sort()):
            await duel.oreshnik_cmd(msg)
        self.assertIn("отменён", msg.answer.await_args.args[0])
        async with self.maker() as session:
            self.assertEqual([s.user_id for s in await DuelDAO(session).list_dead(-1)], [1])
            self.assertIsNone(await DuelDAO(session).oreshnik_until(-1))

    async def test_failed_announcement_removes_batch_and_cooldown(self):
        msg = command()
        msg.answer.side_effect = [
            None, None, TelegramBadRequest(method=SendMessage(chat_id=-1, text="x"), message="error")
        ]
        with self.assertRaises(TelegramBadRequest):
            await duel.oreshnik_cmd(msg)
        async with self.maker() as session:
            self.assertFalse(await DuelDAO(session).list_dead(-1))
            self.assertIsNone(await DuelDAO(session).oreshnik_until(-1))

    async def test_private_forwarded_and_disabled(self):
        msg = command()
        msg.chat.type = "private"
        await duel.oreshnik_cmd(msg)
        msg.reply.assert_awaited_once_with(duel.GROUP_ONLY)
        msg.chat.type = "group"
        msg.forward_origin = object()
        await duel.oreshnik_cmd(msg)
        msg.forward_origin = None
        async with self.maker() as session:
            await feature_dao.FeatureDAO(session).set("oreshnik", False)
        await feature_dao.ensure_defaults()
        await duel.oreshnik_cmd(msg)
        msg.bot.get_chat_member.assert_not_awaited()
        self.assertIn("отключён", msg.reply.await_args.args[0])
