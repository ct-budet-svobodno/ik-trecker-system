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


class GroupAttackTests(unittest.IsolatedAsyncioTestCase):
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
        # По умолчанию атаки выключены; механику проверяем с включёнными флагами.
        async with self.maker() as session:
            dao = feature_dao.FeatureDAO(session)
            await dao.set("oreshnik", True)
            await dao.set("kraken", True)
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
            until = await dao.attack_cooldown_until(-3)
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
            until = await dao.attack_cooldown_until(-1)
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
                self.assertIsNone(await DuelDAO(session).attack_cooldown_until(chat))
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
            self.assertIsNone(await DuelDAO(session).attack_cooldown_until(-1))

    async def test_failed_announcement_removes_batch_and_cooldown(self):
        msg = command()
        msg.answer.side_effect = [
            None, None, TelegramBadRequest(method=SendMessage(chat_id=-1, text="x"), message="error")
        ]
        with self.assertRaises(TelegramBadRequest):
            await duel.oreshnik_cmd(msg)
        async with self.maker() as session:
            self.assertFalse(await DuelDAO(session).list_dead(-1))
            self.assertIsNone(await DuelDAO(session).attack_cooldown_until(-1))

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

    async def test_kraken_intro_ten_intervals_independent_timers_and_no_repeats(self):
        msg = command(sender=20)
        msg.text = "  !КрАкЕн  "
        start = msk_now()
        elapsed = 0
        sent = []
        durations = [10, 7200, 61, 3662, 3600, 45, 600, 60, 10, 7199]

        async def advance(seconds):
            nonlocal elapsed
            elapsed += seconds

        async def answer(text, **kwargs):
            sent.append((elapsed, text))
            if len(sent) > 4:
                await advance(0.25)  # отправка не должна сдвигать следующие захваты

        duel.asyncio.sleep.side_effect = advance
        msg.answer.side_effect = answer
        self.enterContext(patch.object(duel, "monotonic", side_effect=lambda: elapsed))
        self.enterContext(patch("database.duel_dao.msk_now",
                                side_effect=lambda: start + timedelta(seconds=elapsed)))
        self.enterContext(patch.object(duel.random, "shuffle", side_effect=lambda ids: ids.sort()))
        draw = self.enterContext(patch.object(duel.random, "randint", side_effect=durations))
        wake = self.enterContext(patch.object(duel, "wake_on_resurrection"))
        await duel.duel_router.message.trigger(msg)
        self.assertEqual([text for _, text in sent[:4]], [
            "<b><i>Ничей голос не отзовется радостью</i></b>",
            "И никто в храмы не кинется с воплем",
            "Проклянут сей день проклинающие, способные разбудить сегодня...",
            "Кракена!",
        ])
        self.assertEqual([t - sent[3][0] for t, _ in sent[4:]], list(range(5, 51, 5)))
        self.assertIn("@user1 на 10 секунд!", sent[4][1])
        self.assertIn("@user2 на 2 часа!", sent[5][1])
        self.assertIn("@user3 на 1 минуту 1 секунду!", sent[6][1])
        self.assertIn("tg://user?id=10", sent[-1][1])
        self.assertEqual([c.args for c in draw.call_args_list], [(10, 7200)] * 10)
        async with self.maker() as session:
            dao = DuelDAO(session)
            victims = sorted(await dao.list_dead(-1), key=lambda soul: soul.dies_at)
            self.assertEqual([s.user_id for s in victims], list(range(1, 11)))
            self.assertEqual([s.dies_at for s in victims],
                             [start + timedelta(seconds=t) for t, _ in sent[4:]])
            self.assertEqual([s.resurrect_at - s.dies_at for s in victims],
                             [timedelta(seconds=n) for n in durations])
            self.assertEqual(await dao.attack_cooldown_until(-1),
                             victims[0].dies_at + timedelta(hours=2))
            self.assertEqual([c.args[0] for c in wake.call_args_list], [s.resurrect_at for s in victims])
            self.assertEqual([s.user_id for s in await dao.revive_due(victims[0].resurrect_at)], [1])

    async def test_kraken_and_oreshnik_share_lock_and_cooldown_in_both_directions(self):
        kraken, parallel = command(), command(sender=101)

        async def during_intro(text, **kwargs):
            if text == "Кракена!":
                await duel.oreshnik_cmd(parallel)

        kraken.answer.side_effect = during_intro
        await duel.kraken_cmd(kraken)
        parallel.reply.assert_awaited_once_with("Запуск уже идёт.")
        await duel.oreshnik_cmd(parallel)
        self.assertIn("Перезарядка", parallel.reply.await_args.args[0])
        parallel.bot.get_chat_member.assert_not_awaited()
        other = command(-2)
        await duel.oreshnik_cmd(other)
        self.assertEqual(other.answer.await_count, 3)
        blocked = command(-2)
        await duel.kraken_cmd(blocked)
        self.assertIn("Перезарядка", blocked.reply.await_args.args[0])
        blocked.bot.get_chat_member.assert_not_awaited()

    async def test_kraken_replaces_departed_or_newly_muted_people(self):
        msg = command(sender=1)
        departed = set()

        async def during_intro(text, **kwargs):
            if text == "Кракена!":
                departed.add(2)
                async with self.maker() as session:
                    await MuteDAO(session).mute(3, "", "", None, 100)

        def lookup(chat_id, uid):
            result = member(chat_id, uid)
            if uid in departed:
                result.status = "left"
            return result

        msg.answer.side_effect = during_intro
        msg.bot.get_chat_member.side_effect = lookup
        with patch.object(duel.random, "shuffle", side_effect=lambda ids: ids.sort()):
            await duel.kraken_cmd(msg)
        async with self.maker() as session:
            victims = await DuelDAO(session).list_dead(-1)
            self.assertCountEqual([s.user_id for s in victims], range(4, 14))

    async def test_kraken_announcement_failure_only_reverts_unannounced_capture(self):
        for chat, count in [(-1, 0), (-2, 2)]:
            msg = command(chat)
            msg.answer.side_effect = [None] * (4 + count) + [
                TelegramBadRequest(method=SendMessage(chat_id=chat, text="x"), message="error")
            ]
            with self.assertRaises(TelegramBadRequest):
                await duel.kraken_cmd(msg)
            async with self.maker() as session:
                dao = DuelDAO(session)
                self.assertEqual(len(await dao.list_dead(chat)), count)
                self.assertEqual(bool(await dao.attack_cooldown_until(chat)), bool(count))
            self.assertNotIn(chat, duel._attacks_running)

    async def test_kraken_can_be_disabled_separately_and_requires_ten(self):
        msg = command(-5)
        await duel.kraken_cmd(msg)
        self.assertIn("10 живых", msg.reply.await_args.args[0])
        msg.answer.assert_not_awaited()
        async with self.maker() as session:
            self.assertIsNone(await DuelDAO(session).attack_cooldown_until(-5))
            await feature_dao.FeatureDAO(session).set("kraken", False)
        msg = command()
        await duel.kraken_cmd(msg)
        msg.reply.assert_awaited_once_with("Кракен спит.")
        await duel.oreshnik_cmd(msg)
        self.assertEqual(msg.answer.await_count, 3)

    async def test_short_capture_wakes_resurrection_worker_before_normal_poll(self):
        self.enterContext(patch.object(duel_scheduler, "_wake", asyncio.Event()))
        bot = SimpleNamespace(send_message=AsyncMock())
        async with self.maker() as session:
            soul = await DuelDAO(session).kraken_capture(-1, (1, "user1", ""), 10, first=True)
        with patch.object(duel_scheduler, "msk_now", return_value=soul.resurrect_at):
            duel_scheduler.wake_on_resurrection(soul.resurrect_at)
            await asyncio.wait_for(duel_scheduler._wake.wait(), timeout=1)
            self.assertEqual(await duel_scheduler.duel_tick(bot), (1, 0))
        self.assertIn("@user1 воскрес!", bot.send_message.await_args.args[1])


class GroupAttackFeatureFlagTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.maker = async_sessionmaker(engine, expire_on_commit=False)
        for module in (duel, feature_dao):
            self.enterContext(patch.object(module, "async_session_maker", self.maker))

    async def test_oreshnik_and_kraken_off_by_default_and_forced_off(self):
        await feature_dao.ensure_defaults()
        async with self.maker() as session:
            dao = feature_dao.FeatureDAO(session)
            self.assertFalse(await dao.is_on("oreshnik"))
            self.assertFalse(await dao.is_on("kraken"))
            # Старая база: флаги уже включены, ручной тумблер другой фичи — тоже.
            await dao.set("oreshnik", True)
            await dao.set("kraken", True)
            await dao.set("duel", True)
        await feature_dao.ensure_defaults()
        async with self.maker() as session:
            dao = feature_dao.FeatureDAO(session)
            self.assertFalse(await dao.is_on("oreshnik"))
            self.assertFalse(await dao.is_on("kraken"))
            self.assertTrue(await dao.is_on("duel"))
        msg = command()
        await duel.oreshnik_cmd(msg)
        msg.reply.assert_awaited_once_with("Запуск «Орешника» отключён.")
        msg.bot.get_chat_member.assert_not_awaited()
        msg = command()
        await duel.kraken_cmd(msg)
        msg.reply.assert_awaited_once_with("Кракен спит.")
        msg.bot.get_chat_member.assert_not_awaited()
