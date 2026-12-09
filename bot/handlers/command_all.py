"""Общий и факультетский сборы. Источники — статистика чата и анкеты актива."""

import html
import re
from time import monotonic

from aiogram import Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import BaseFilter
from aiogram.types import Message
from sqlalchemy import select

from database.engine import async_session_maker
from database.models import Activists
from database.profile_models import ActivistLink
from database.stats_dao import StatsDAO
from handlers.command_admin import owner_id
from middlewares.message_counter import flush_stats
from utils.faculties import FACULTY_ALIASES, faculty_for_group
from utils.helpers import first_last
from utils.stats import build_names, plural

all_router = Router()

ALL_ALIASES = ("|все", "|всё", "|all", "!все", "!всё", "!all", "!общий сбор")
COMMANDS = dict.fromkeys(ALL_ALIASES)
COMMANDS.update({f"!{alias}": code for alias, code in FACULTY_ALIASES.items()})
_COMMAND = re.compile(
    r"^(" + "|".join(map(re.escape, sorted(COMMANDS, key=len, reverse=True)))
    + r")(?=\s|$)",
    re.IGNORECASE,
)

# Подтверждённые Telegram-теги руководителей. Владелец проверяется по OWNER_ID.
LEADER_TAGS = {
    "authentichek_96",
    "diaa_le",
    "kkeywest",
    "meowwow66",
    "milana00_00",
    "pamelonyyy",
    "pockemon05",
    "vvvvvvvviko4ka",
    "yanejettt",
}

COOLDOWN_SECONDS = 5 * 60
CHUNK = 40
GROUP_ONLY = "Эта команда для группового чата — в личке тегать некого 🙂"
_last_call: dict[int, float] = {}


class MentionCommand(BaseFilter):
    async def __call__(self, message: Message) -> bool | dict[str, str | None]:
        text = (message.text or "").strip()
        match = _COMMAND.match(text)
        if match is None:
            return False
        return {"faculty": COMMANDS[match[1].casefold()], "announcement": text[match.end():].strip()}


def _tag(username: str | None) -> str:
    return (username or "").strip().lstrip("@").casefold()


async def _can_call(message: Message) -> bool:
    if message.sender_chat is not None:
        # Telegram передаёт саму группу как sender_chat у анонимного админа.
        return message.sender_chat.id == message.chat.id
    user = message.from_user
    if user is None or user.is_bot:
        return False
    if user.id == owner_id() or _tag(user.username) in LEADER_TAGS:
        return True
    try:
        admins = await message.bot.get_chat_administrators(message.chat.id)
    except TelegramAPIError:
        return False
    return any(admin.user.id == user.id for admin in admins)


def _link(user_id: int, name: str) -> str:
    return f'<a href="tg://user?id={user_id}">{html.escape(name)}</a>'


def _extra_mentions(activists, covered: set[str]) -> list[str]:
    tags = {_tag(activist.tg_username) for activist in activists}
    return [f"@{html.escape(tag)}" for tag in sorted(tags - covered - {""})]


async def _all_mentions(session, chat_id: int, activists: list[Activists]) -> list[str]:
    dao = StatsDAO(session)
    user_ids = [user_id for user_id, _ in await dao.leaderboard(chat_id)]
    names = await build_names(session, user_ids) if user_ids else {}
    seen = await dao.users(user_ids)
    covered = {_tag(user.username) for user in seen.values()}
    return [_link(user_id, names[user_id]) for user_id in user_ids] + _extra_mentions(activists, covered)


async def _faculty_mentions(session, faculty: str, activists: list[Activists]) -> list[str]:
    students = [activist for activist in activists if faculty_for_group(activist.group) == faculty]
    if not students:
        return []

    links = (await session.scalars(
        select(ActivistLink)
        .where(ActivistLink.activist_id.in_([student.id for student in students]))
        .order_by(ActivistLink.filled_at.desc(), ActivistLink.tg_id)
    )).all()
    accounts = {}
    for link in links:
        accounts.setdefault(link.activist_id, link)

    mentions = []
    tagged_only = []
    covered = set()
    for student in students:
        account = accounts.get(student.id)
        if account is None:
            tagged_only.append(student)
            continue
        tag = _tag(student.tg_username) or _tag(account.username)
        name = f"@{tag}" if tag else first_last(student.fio) or "активист"
        mentions.append(_link(account.tg_id, name))
        covered.update((tag, _tag(account.username)))
    return mentions + _extra_mentions(tagged_only, covered)


@all_router.message(MentionCommand())
async def all_cmd(message: Message, faculty: str | None, announcement: str):
    if message.chat.type not in ("group", "supergroup"):
        await message.reply(GROUP_ONLY)
        return
    if not await _can_call(message):
        await message.reply(
            "Сборы доступны админам чата, руководителям ИК и владельцу бота."
        )
        return

    if faculty is None:
        await flush_stats()
    async with async_session_maker() as session:
        activists = (await session.scalars(select(Activists).where(Activists.is_active.is_(True)))).all()
        if faculty is None:
            mentions = await _all_mentions(session, message.chat.id, activists)
        else:
            mentions = await _faculty_mentions(session, faculty, activists)

    if not mentions:
        if faculty is None:
            await message.reply("Звать некого: в базе актива нет ни одного @тега, и писавших я пока не видел.")
        else:
            await message.reply(f"В анкетах актива пока нет участников {faculty} с Telegram-аккаунтом.")
        return

    # Проверка и запись идут подряд, чтобы одновременные команды не начали два сбора.
    now = monotonic()
    last = _last_call.get(message.chat.id)
    if last is not None and now - last < COOLDOWN_SECONDS:
        left = int(COOLDOWN_SECONDS - (now - last))
        await message.reply(
            f"Только что уже звали. Следующий сбор через {left // 60} мин {left % 60} сек ⏳"
        )
        return
    _last_call[message.chat.id] = now

    title = f"Сбор {faculty}!" if faculty else "Общий сбор!"
    header = html.escape(announcement[:3900]) if announcement else title
    total = len(mentions)
    scope = f"актив {faculty} по анкетам" if faculty else "весь актив из базы плюс всех, кто писал в чате"
    await message.answer(
        f"📣 <b>{header}</b>\n"
        f"<i>Зову {total} {plural(total, 'человека', 'человек', 'человек')} — {scope}</i>",
        parse_mode="HTML",
    )
    for start in range(0, total, CHUNK):
        await message.answer(
            " ".join(mentions[start:start + CHUNK]),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
