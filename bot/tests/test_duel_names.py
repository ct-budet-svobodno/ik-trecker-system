import unittest
from itertools import count
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database.duel_dao import DuelDAO
from database.models import Activists, Base
from database.profile_models import ActivistLink
from database.stats_dao import StatsDAO
from handlers import command_admin, command_bar, command_duel, command_kalik
from utils import duel_scheduler
from utils.helpers import msk_now


VICTORY_HTML = "<b><u>F&amp;U prod. Зенищева. Победа</u></b>"


def user(user_id, username, full_name):
    return SimpleNamespace(id=user_id, username=username, full_name=full_name, is_bot=False)


def message(chat_id, sender, target=None, text="!дуэль"):
    return SimpleNamespace(
        chat=SimpleNamespace(id=chat_id, type="supergroup"),
        from_user=sender,
        reply_to_message=SimpleNamespace(from_user=target) if target else None,
        bot=None,
        text=text,
        answer=AsyncMock(),
        reply=AsyncMock(),
    )


class DuelNamesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.maker = async_sessionmaker(engine, expire_on_commit=False)
        for module in (command_duel, command_bar, command_kalik):
            self.enterContext(patch.object(module, "async_session_maker", self.maker))
        self.enterContext(patch.object(command_duel, "feature_on", return_value=True))
        self.ksenia = user(101, "Kkeywest", "Ксения")
        self.zarina = user(102, None, "Lex")
        self.anatoly = user(103, "yanejettt", "Козьмин Анатолий")
        async with self.maker() as session:
            for activist_id, telegram_user, fio in (
                (7, self.zarina, "Аюпова Зарина"),
                (8, self.anatoly, "Анатолий Козьмин Владиславович"),
            ):
                session.add(Activists(id=activist_id, tg_username=telegram_user.username or "",
                                     fio=fio, email="", studak=0, group="", phone="",
                                     clothes_size="", someone_div="", is_active=True, ik_div=""))
                session.add(ActivistLink(tg_id=telegram_user.id, activist_id=activist_id))
            await session.commit()

    async def test_ksenia_wins_against_all_five_in_each_direction(self):
        opponents = (
            user(104, "o1ezheq", "nick"),
            user(105, None, "Бородин Никита"),
            self.zarina,
            user(106, None, "Дмитрий Коротков"),
            user(107, None, "Эвелина"),
        )
        chats = count(-10, -1)
        with patch.object(command_duel.random, "random", side_effect=AssertionError):
            for opponent in opponents:
                for sender, target in ((self.ksenia, opponent), (opponent, self.ksenia)):
                    with self.subTest(opponent=opponent.full_name, sender=sender.id):
                        msg = message(next(chats), sender, target)
                        await command_duel.duel_cmd(msg)
                        msg.answer.assert_awaited_once()
                        self.assertTrue(msg.answer.await_args.args[0].endswith(
                            f" умер! Воскрешение запланировано через час.\n\n{VICTORY_HTML}"
                        ))
                        self.assertEqual(msg.answer.await_args.kwargs, {"parse_mode": "HTML"})
                        async with self.maker() as session:
                            dao = DuelDAO(session)
                            self.assertIsNotNone(await dao.is_dead(msg.chat.id, opponent.id))
                            winners, losers = await dao.top_fighters(msg.chat.id)
                            self.assertEqual([(row.user_id, row.duel_wins) for row in winners],
                                             [(self.ksenia.id, 1)])
                            self.assertEqual([(row.user_id, row.duel_losses) for row in losers],
                                             [(opponent.id, 1)])

    async def test_duel_with_other_opponent_still_draws_a_winner(self):
        win = message(-21, self.ksenia, self.anatoly)
        loss = message(-22, self.ksenia, self.anatoly)
        with patch.object(command_duel.random, "random", side_effect=[0.1, 0.9]) as draw:
            await command_duel.duel_cmd(win)
            await command_duel.duel_cmd(loss)
        self.assertEqual(draw.call_count, 2)
        win.answer.assert_awaited_once_with(
            "@yanejettt умер! Воскрешение запланировано через час.\n\n"
            + VICTORY_HTML,
            parse_mode="HTML",
        )
        result = loss.answer.await_args.args[0]
        self.assertTrue(result.endswith("Наслаждайся победой @yanejettt"))

    async def test_duel_with_bot_only_sends_rejection(self):
        bot_user = user(104, "IK_FLOOD_BOT", "Флуд ИК")
        bot_user.is_bot = True
        async with self.maker() as session:
            await StatsDAO(session).bump({}, {
                bot_user.id: ("old_flood_bot", bot_user.full_name, msk_now()),
            })

        calls = (
            (command_duel.duel_cmd, message(-31, self.zarina, bot_user)),
            (command_duel.duel_cmd, message(-32, self.zarina, text="!дуэль @ik_Flood_bot")),
            (command_duel.duel_cmd, message(-33, self.zarina, text="!дуэль @old_flood_bot")),
            (command_duel.mathduel_cmd, message(-34, self.zarina, text="!матдуэль @ik_flood_bot")),
        )
        for handler, msg in calls:
            with self.subTest(chat=msg.chat.id):
                msg.bot = SimpleNamespace(id=bot_user.id, me=AsyncMock(return_value=bot_user))
                await handler(msg)
                msg.answer.assert_awaited_once_with("Тишь-тишь, молодёжь")
                msg.reply.assert_not_awaited()
                self.assertNotIn(msg.chat.id, command_duel.MATH)
                async with self.maker() as session:
                    dao = DuelDAO(session)
                    self.assertEqual(await dao.list_dead(msg.chat.id), [])
                    self.assertEqual(await dao.top_fighters(msg.chat.id), ([], []))

    async def test_math_duel_win_uses_special_text(self):
        duel = command_duel.MathDuel(chat_id=-23, challenger=(101, "Kkeywest", "Ксения"),
                                    target=(103, "yanejettt", "Анатолий"), answer=700)
        msg = message(-23, self.ksenia, text="700")
        with patch.dict(command_duel.MATH, {-23: duel}):
            await command_duel.mathduel_answer(msg)
        msg.answer.assert_awaited_once_with(
            "@yanejettt повержен и молчит 10 минут.\n\n" + VICTORY_HTML,
            parse_mode="HTML",
        )

    async def test_death_graveyard_and_revival_show_username(self):
        duel = message(-25, self.anatoly, self.zarina)
        with patch.object(command_duel.random, "random", return_value=0.9):
            await command_duel.duel_cmd(duel)
        duel.answer.assert_awaited_once_with(
            "@yanejettt умер! Воскрешение запланировано через час. "
            'Наслаждайся победой <a href="tg://user?id=102">Зарина Аюпова</a>',
            parse_mode="HTML",
        )

        graveyard = message(-25, self.zarina, text="!кладбище")
        await command_duel.graveyard_cmd(graveyard)
        self.assertIn("@yanejettt — воскреснет", graveyard.answer.await_args.args[0])

        async with self.maker() as session:
            soul = await DuelDAO(session).is_dead(-25, self.anatoly.id)
            resurrection_time = soul.resurrect_at

        notice = "Возрадуемся! @yanejettt воскрес!\nУдачи в следующий раз"
        manual_bot = SimpleNamespace(send_message=AsyncMock())
        await command_admin._announce_revive(manual_bot, soul)
        manual_bot.send_message.assert_awaited_once_with(-25, notice, parse_mode="HTML")

        scheduler_bot = SimpleNamespace(send_message=AsyncMock())
        with patch.object(duel_scheduler, "async_session_maker", self.maker), patch.object(
            duel_scheduler, "msk_now", return_value=resurrection_time
        ):
            self.assertEqual(await duel_scheduler.duel_tick(scheduler_bot), (1, 0))
        scheduler_bot.send_message.assert_awaited_once_with(-25, notice, parse_mode="HTML")

    async def test_bar_and_kalik_use_profile_name_including_old_top_entries(self):
        for play, top, dao_type, save in (
            (command_bar.bar_cmd, command_bar.bartop_cmd, command_bar.BarDAO, "pour"),
            (command_kalik.kalik_cmd, command_kalik.kaliktop_cmd, command_kalik.KalikDAO, "puff"),
        ):
            with self.subTest(command=play.__name__):
                async with self.maker() as session:
                    await getattr(dao_type(session), save)(-24, self.zarina.id, "", "Lex", 3)
                old_top = message(-24, self.zarina)
                await top(old_top)
                self.assertIn("Зарина Аюпова", old_top.answer.await_args.args[0])

                msg = message(-24, self.zarina)
                with patch("random.randint", return_value=2):
                    await play(msg)
                result = msg.reply.await_args.args[0]
                self.assertIn("Зарина Аюпова", result)
                self.assertNotIn("Lex", result)
