import os
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage
from aiogram.types import Message

from handlers.command_admin import admin_router
from handlers.command_help import with_admin_block


class FloodChatTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = Bot("123456:example-token-for-tests")
        self.addAsyncCleanup(self.bot.session.close)
        env = patch.dict(os.environ, {
            "OWNER_ID": "42",
            "FLOOD_CHAT_ID": "-1004439648014",
            "TELEGRAM_GAMES_CHAT_ID": "-100456",
        })
        env.start()
        self.addCleanup(env.stop)

    def message(self, *, user_id=42, username="lerow_play", group=False, text="!чат Тест"):
        return Message.model_validate({
            "message_id": 1,
            "date": datetime.now(timezone.utc),
            "chat": {"id": -1004439648014 if group else user_id, "type": "supergroup" if group else "private"},
            "from": {"id": user_id, "is_bot": False, "first_name": "Test", "username": username},
            "text": text,
        }, context={"bot": self.bot})

    async def dispatch(self, message):
        await admin_router.propagate_event("message", message, bot=self.bot, raw_state=None)

    async def test_only_named_owner_can_post_from_private_chat(self):
        with patch.object(Bot, "__call__", AsyncMock()) as api:
            await self.dispatch(self.message(user_id=99))
            await self.dispatch(self.message(username="someone_else"))
            await self.dispatch(self.message(group=True))
            api.assert_not_awaited()

    async def test_posts_plain_text_as_bot_and_confirms_privately(self):
        with patch.object(Bot, "__call__", AsyncMock()) as api:
            await self.dispatch(self.message(text="!ЧАТ <текст>\nвторая строка"))
        sent, confirmation = [call.args[0] for call in api.await_args_list]
        self.assertEqual((sent.chat_id, sent.text, sent.parse_mode), (-1004439648014, "<текст>\nвторая строка", None))
        self.assertIsNone(sent.reply_parameters)
        self.assertEqual(confirmation.chat_id, 42)

    async def test_replies_to_original_message_and_confirms_privately(self):
        examples = (
            ("https://t.me/c/4439648014/39690", None),
            ("https://t.me/c/4439648014/12/39690", 12),
            ("https://t.me/c/4439648014/39690?single&thread=12", 12),
        )
        for link, thread_id in examples:
            with self.subTest(link=link), patch.object(Bot, "__call__", AsyncMock()) as api:
                await self.dispatch(self.message(text=f"!чат {link} <ответ>\nвторая строка"))
                sent, confirmation = [call.args[0] for call in api.await_args_list]
                self.assertEqual(sent.chat_id, -1004439648014)
                self.assertEqual(sent.text, "<ответ>\nвторая строка")
                self.assertIsNone(sent.parse_mode)
                self.assertEqual(sent.reply_parameters.message_id, 39690)
                self.assertFalse(sent.reply_parameters.allow_sending_without_reply)
                self.assertEqual(sent.message_thread_id, thread_id)
                self.assertEqual(confirmation.chat_id, 42)

    async def test_invalid_flood_reply_does_not_post_to_group(self):
        for text in (
            "!чат https://t.me/c/4439648015/39690 другой чат",
            "!чат https://t.me/c/4439648014/0 неверное сообщение",
            "!чат https://t.me/c/4439648014/39690",
            "!чат https://t.me/c/4439648014/39690?comment=123 ссылка на комментарий",
        ):
            with self.subTest(text=text), patch.object(Bot, "__call__", AsyncMock()) as api:
                await self.dispatch(self.message(text=text))
                api.assert_awaited_once()
                self.assertEqual(api.await_args.args[0].chat_id, 42)

    async def test_telegram_rejection_does_not_post_standalone_message(self):
        rejected = TelegramBadRequest(
            method=SendMessage(chat_id=-1004439648014, text="Ответ"),
            message="message to be replied not found",
        )
        with patch.object(Bot, "__call__", AsyncMock(side_effect=[rejected, None])) as api:
            await self.dispatch(self.message(text="!чат https://t.me/c/4439648014/39690 Ответ"))
        sent, error = [call.args[0] for call in api.await_args_list]
        self.assertEqual(sent.reply_parameters.message_id, 39690)
        self.assertEqual(error.chat_id, 42)
        self.assertIn("не подтвердил отправку ответа", error.text)

    async def test_games_chat_is_used_when_no_flood_override_is_configured(self):
        with patch.dict(os.environ, {"FLOOD_CHAT_ID": ""}), patch.object(Bot, "__call__", AsyncMock()) as api:
            await self.dispatch(self.message())
        self.assertEqual(api.await_args_list[0].args[0].chat_id, -100456)

    async def test_help_only_shows_command_to_named_owner_in_private_chat(self):
        with patch("handlers.command_help.is_admin", AsyncMock(return_value=True)), patch(
            "handlers.command_help.can_game_mute", AsyncMock(return_value=False)
        ):
            self.assertIn("!чат", await with_admin_block("Справка", self.message()))
            self.assertNotIn("!чат", await with_admin_block("Справка", self.message(user_id=99)))
            self.assertNotIn("!чат", await with_admin_block("Справка", self.message(group=True)))
