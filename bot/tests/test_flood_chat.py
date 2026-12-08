import os
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from aiogram import Bot
from aiogram.types import Message

from handlers.command_admin import admin_router
from handlers.command_help import with_admin_block


class FloodChatTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = Bot("123456:example-token-for-tests")
        self.addAsyncCleanup(self.bot.session.close)
        env = patch.dict(os.environ, {
            "OWNER_ID": "42",
            "FLOOD_CHAT_ID": "-100123",
            "TELEGRAM_GAMES_CHAT_ID": "-100456",
        })
        env.start()
        self.addCleanup(env.stop)

    def message(self, *, user_id=42, username="lerow_play", group=False, text="!чат Тест"):
        return Message.model_validate({
            "message_id": 1,
            "date": datetime.now(timezone.utc),
            "chat": {"id": -100123 if group else user_id, "type": "supergroup" if group else "private"},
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
        self.assertEqual((sent.chat_id, sent.text, sent.parse_mode), (-100123, "<текст>\nвторая строка", None))
        self.assertEqual(confirmation.chat_id, 42)

    async def test_games_chat_is_used_when_no_flood_override_is_configured(self):
        with patch.dict(os.environ, {"FLOOD_CHAT_ID": ""}), patch.object(Bot, "__call__", AsyncMock()) as api:
            await self.dispatch(self.message())
        self.assertEqual(api.await_args_list[0].args[0].chat_id, -100456)

    async def test_help_only_shows_command_to_named_owner_in_private_chat(self):
        with patch("handlers.command_help.is_admin", AsyncMock(return_value=True)):
            self.assertIn("!чат", await with_admin_block("Справка", self.message()))
            self.assertNotIn("!чат", await with_admin_block("Справка", self.message(user_id=99)))
            self.assertNotIn("!чат", await with_admin_block("Справка", self.message(group=True)))
