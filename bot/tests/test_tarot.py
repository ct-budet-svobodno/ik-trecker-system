import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage
from aiogram.types import FSInputFile
from PIL import Image

from handlers import command_tarot

BOT_DIR = Path(__file__).resolve().parent.parent


class TarotDeckTests(unittest.TestCase):
    def test_all_78_cards_have_unique_names_and_images(self):
        self.assertEqual(len(command_tarot.CARDS), 78)
        self.assertEqual(len({card["name"] for card in command_tarot.CARDS}), 78)
        self.assertEqual(len({card["name_en"] for card in command_tarot.CARDS}), 78)
        images = [card["image"] for card in command_tarot.CARDS]
        self.assertEqual(len(set(images)), 78)
        for card in command_tarot.CARDS:
            self.assertTrue(card["image"].startswith("assets/tarot/"))
            self.assertTrue(card["image"].endswith(".jpg"))

    def test_every_card_image_exists_and_is_high_resolution_jpeg(self):
        files = sorted((BOT_DIR / "assets" / "tarot").glob("*.jpg"))
        self.assertEqual(len(files), 78)
        for card in command_tarot.CARDS:
            path = command_tarot._card_image(card)
            self.assertIsNotNone(path, card["name"])
            self.assertEqual(path, BOT_DIR / card["image"])
            with Image.open(path) as image:
                self.assertEqual(image.format, "JPEG")
                self.assertGreaterEqual(image.width, 1000, card["name"])
                self.assertGreaterEqual(image.height, 1800, card["name"])

    def test_caption_fits_telegram_photo_limit(self):
        for card in command_tarot.CARDS:
            caption = command_tarot._format_card(card, date(2026, 12, 22))
            self.assertLessEqual(len(caption), 1024, card["name"])

    def test_daily_card_is_stable_for_user_and_day(self):
        day = date(2026, 12, 22)
        self.assertIs(
            command_tarot._pick_card_for(42, day),
            command_tarot._pick_card_for(42, day),
        )


class TarotHandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.msg = SimpleNamespace(
            from_user=SimpleNamespace(id=7),
            answer=AsyncMock(),
            answer_photo=AsyncMock(),
        )
        self.enterContext(patch.object(
            command_tarot, "moscow_today", return_value=date(2026, 12, 22)
        ))

    async def test_handler_sends_card_photo_with_caption(self):
        await command_tarot.tarot_cmd(self.msg)
        self.msg.answer_photo.assert_awaited_once()
        self.msg.answer.assert_not_awaited()
        photo = self.msg.answer_photo.await_args.args[0]
        self.assertIsInstance(photo, FSInputFile)
        self.assertIn("Карта дня", self.msg.answer_photo.await_args.kwargs["caption"])

    async def test_handler_falls_back_to_text_if_photo_fails(self):
        self.msg.answer_photo.side_effect = TelegramBadRequest(
            method=SendMessage(chat_id=1, text="x"), message="error"
        )
        await command_tarot.tarot_cmd(self.msg)
        self.msg.answer.assert_awaited_once()
        self.assertIn("Карта дня", self.msg.answer.await_args.args[0])


if __name__ == "__main__":
    unittest.main()
