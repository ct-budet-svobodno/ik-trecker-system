"""Общий сбор и сборы по факультетам и курсам."""

import html
import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from time import monotonic

from aiogram import Router
from aiogram.exceptions import TelegramBadRequest, TelegramNotFound
from aiogram.filters import BaseFilter
from aiogram.types import InputRichMessage, Message
from sqlalchemy import select

from database.admin_dao import AdminDAO
from database.engine import async_session_maker
from database.models import Activists
from database.profile_dao import ProfileDAO
from database.profile_models import ActivistLink
from database.stats_dao import StatsDAO
from handlers.command_admin import owner_id
from middlewares.message_counter import flush_stats
from utils.faculties import FACULTIES, FACULTY_ALIASES
from utils.format import DIVIDER
from utils.helpers import first_last, moscow_today
from utils.stats import build_names, plural
from utils.study_groups import DEGREES, PROGRAMS, legacy_education, stage_label, study_description, study_records

all_router = Router()
logger = logging.getLogger(__name__)

ALL_ALIASES = ("|все", "|всё", "|all", "!все", "!всё", "!all", "!общий сбор")
COMMANDS = dict.fromkeys(ALL_ALIASES)
COMMANDS.update({f"!{alias}": code for alias, code in FACULTY_ALIASES.items()})
COURSE_COMMANDS = ("!бак", "!мага", "!выпуск", "бак 4")
_COMMAND = re.compile(
    r"^(" + "|".join(map(re.escape, sorted((*COMMANDS, *COURSE_COMMANDS), key=len, reverse=True)))
    + r")(?=\s|$)",
    re.IGNORECASE,
)
_FACULTY_COURSE = re.compile(r"^!?(бак|мага|выпуск)(?=\s|$)", re.IGNORECASE)
_ALUMNI_DEGREE = re.compile(r"^!?(бак|мага)(?=\s|$)", re.IGNORECASE)
_NUMBER = re.compile(r"^([0-9]+)(?=\s|$)")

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
    async def __call__(self, message: Message) -> bool | dict:
        text = (message.text or "").strip()
        match = _COMMAND.match(text)
        if match is None:
            return False
        command = match[1].casefold()
        faculty = COMMANDS.get(command)
        remaining = text[match.end():].lstrip()
        stage = None
        if command in COURSE_COMMANDS:
            stage = "бак" if command == "бак 4" else command[1:]
        elif faculty:
            course = _FACULTY_COURSE.match(remaining)
            if course:
                stage = course[1].casefold()
                remaining = remaining[course.end():].lstrip()

        degree = None
        if stage == "выпуск" and (match_degree := _ALUMNI_DEGREE.match(remaining)):
            degree = match_degree[1].casefold()
            remaining = remaining[match_degree.end():].lstrip()
        number = 4 if command == "бак 4" else None
        if stage and command != "бак 4":
            value = _NUMBER.match(remaining)
            limit = PROGRAMS[stage][1] if stage in PROGRAMS else 0
            if limit and (value is None or len(value[1]) != 1 or not 1 <= int(value[1]) <= limit):
                return {"error": f"Укажи курс от 1 до {limit}, например <code>!{stage} 1</code>."}
            if value and (limit or re.fullmatch(r"20\d{2}", value[1])):
                number = int(value[1])
                remaining = remaining[value.end():].lstrip()
        return {"faculty": faculty, "stage": stage, "degree": degree,
                "number": number, "announcement": remaining}


def _tag(username: str | None) -> str:
    return (username or "").strip().lstrip("@").casefold()


async def _can_call(session, message: Message, scoped: bool) -> bool:
    user = message.from_user
    if message.sender_chat is not None or user is None or user.is_bot:
        return False
    if user.id == owner_id() or _tag(user.username) in LEADER_TAGS or await AdminDAO(session).exists(user.id):
        return True
    if not scoped:
        return False
    activist = await ProfileDAO(session).find(user.id, user.username)
    return activist is not None and activist.is_active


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


@dataclass
class RosterRow:
    faculty: str
    stage: str
    group: str
    mentions: list[str]
    studies: tuple[str, str]


async def _roster_rows(session, activists, faculty, stage, number, degree, today) -> tuple[list[RosterRow], int]:
    students = []
    for student in activists:
        records = [record for record in study_records(student.education, student.faculty, student.group, today)
                   if (not faculty or record.faculty == faculty)
                   and (not stage or record.stage == stage)
                   and (number is None or record.number == number)
                   and (not degree or record.degree == degree)]
        if records:
            students.append((student, records))
    if not students:
        return [], 0

    links = (await session.scalars(
        select(ActivistLink)
        .join(Activists, Activists.id == ActivistLink.activist_id)
        .where(Activists.is_active.is_(True))
        .order_by(ActivistLink.filled_at.desc(), ActivistLink.tg_id)
    )).all()
    accounts = {}
    for link in links:
        accounts.setdefault(link.activist_id, link)

    entries = []
    covered_tags, covered_ids = set(), set()
    # Сначала анкеты с ID, чтобы дубликат из импорта не заменил ссылку по ID обычным @тегом.
    for student, records in sorted(
        students, key=lambda entry: (entry[0].id not in accounts, entry[0].id)
    ):
        account = accounts.get(student.id)
        tag = _tag(account.username if account else student.tg_username)
        if not re.fullmatch(r"[a-z0-9_]{1,32}", tag):
            tag = ""
        if tag in covered_tags or (account and account.tg_id in covered_ids) or not (account or tag):
            continue
        if tag:
            covered_tags.add(tag)
        if account:
            covered_ids.add(account.tg_id)
            name = f"@{tag}" if tag else (first_last(student.fio) or "активист")[:80]
            mention = _link(account.tg_id, name)
        else:
            mention = f"@{html.escape(tag)}"
        name_without_tag = html.escape((first_last(student.fio) or tag or "активист")[:80])
        history = student.education
        if history is None:
            history = legacy_education(student.faculty, student.group, today)
        studies = tuple(study_description(history.get(key))[:130] for key in DEGREES)
        for record in records:
            group = " ".join(record.group.split())[:100] or "Группа не указана"
            entries.append((record, group, studies, student.id, mention, name_without_tag))

    entries.sort(key=lambda entry: (
        entry[0].faculty not in FACULTIES, entry[0].faculty or "", not entry[0].stage, entry[0].stage,
        entry[0].number is None, -(entry[0].number or 0) if entry[0].stage == "выпуск" else entry[0].number or 0,
        entry[0].degree, entry[1].casefold(),
    ))
    rows = defaultdict(list)
    mentioned = set()
    for record, group, studies, student_id, mention, name in entries:
        faculty_name = record.faculty or "Факультет не указан"
        label = stage_label(record.stage, record.number, record.degree)
        rows[faculty_name, label, group, studies if faculty else ("", "")].append(
            name if student_id in mentioned else mention
        )
        mentioned.add(student_id)
    return [RosterRow(f, label, group, names, studies)
            for (f, label, group, studies), names in rows.items()], len(mentioned)


def _roster_pages(rows: list[RosterRow]):
    # Сохраняем целые теги и подписи при переносе или откате к обычному сообщению.
    page, size = [], 0
    for row in rows:
        for start in range(0, len(row.mentions), 8):
            mentions = row.mentions[start:start + 8]
            row_size = sum(len(tag) for tag in mentions) + len(html.escape(row.group)) + 150
            row_size += sum(len(html.escape(study)) for study in row.studies)
            if page and size + row_size > 3100:
                yield page
                page, size = [], 0
            page.append(RosterRow(row.faculty, row.stage, row.group, mentions, row.studies))
            size += row_size
    if page:
        yield page


def _roster_text(header: str, rows: list[RosterRow], show_faculties: bool) -> str:
    lines = [header]
    previous_faculty = previous_stage = None
    for row in rows:
        if row.faculty != previous_faculty:
            if show_faculties:
                if previous_faculty is not None:
                    lines.append(DIVIDER)
                lines.append(f"<b>{html.escape(row.faculty)}</b>")
            previous_faculty, previous_stage = row.faculty, None
        if row.stage != previous_stage:
            lines.append(f"<b>{html.escape(row.stage)}</b>")
            previous_stage = row.stage
        lines.append(f"<i>{html.escape(row.group)}</i> · {' '.join(row.mentions)}")
        if not show_faculties and any(row.studies):
            bachelor, master = (html.escape(value or "—") for value in row.studies)
            lines.append(f"<i>Бакалавриат</i> · {bachelor}\n<i>Магистратура</i> · {master}")
    return "\n".join(lines)


async def _send_roster(message: Message, header: str, rows: list[RosterRow], faculty: str | None):
    use_table = faculty is not None
    for page in _roster_pages(rows):
        if use_table:
            rich_header = header.replace("\n", "<br>")
            table_rows = "".join(
                f"<tr><td>{html.escape(row.stage)}</td><td>{html.escape(row.group)}</td>"
                f"<td>{html.escape(row.studies[0] or '—')}</td><td>{html.escape(row.studies[1] or '—')}</td>"
                f"<td>{' '.join(row.mentions)}</td></tr>" for row in page
            )
            try:
                await message.bot.send_rich_message(
                    chat_id=message.chat.id,
                    message_thread_id=message.message_thread_id if message.is_topic_message else None,
                    rich_message=InputRichMessage(html=(
                        f"<p>{rich_header}</p>"
                        "<table bordered compact><tr><th>Курс / выпуск</th><th>Группа</th>"
                        "<th>Бакалавриат</th><th>Магистратура</th><th>Актив</th></tr>"
                        f"{table_rows}</table>"
                    )),
                )
                continue
            except (TelegramBadRequest, TelegramNotFound) as exc:
                logger.warning("Не удалось отправить таблицу сбора, отправляю текст: %s", exc.message)
                use_table = False
        await message.answer(_roster_text(header, page, faculty is None), parse_mode="HTML",
                             disable_web_page_preview=True)


@all_router.message(MentionCommand())
async def all_cmd(message: Message, faculty: str | None = None, stage: str | None = None,
                  number: int | None = None, degree: str | None = None,
                  announcement: str = "", error: str | None = None):
    if message.chat.type not in ("group", "supergroup"):
        await message.reply(GROUP_ONLY)
        return
    if error:
        await message.reply(error, parse_mode="HTML")
        return
    scoped = faculty is not None or stage is not None
    async with async_session_maker() as session:
        if not await _can_call(session, message, scoped):
            await message.reply("Сбор по факультету или курсу доступен активистам ИК." if scoped
                                else "Общий сбор доступен руководителям ИК и администраторам бота.")
            return
        if not scoped:
            await flush_stats()
        activists = (await session.scalars(select(Activists).where(Activists.is_active.is_(True)))).all()
        if scoped:
            rows, total = await _roster_rows(session, activists, faculty, stage, number, degree, moscow_today())
        else:
            mentions = await _all_mentions(session, message.chat.id, activists)
            total = len(mentions)

    if not total:
        if not scoped:
            await message.reply("Звать некого: в базе актива нет ни одного @тега, и писавших я пока не видел.")
        else:
            await message.reply("В анкетах актива нет участников с Telegram-аккаунтом для этого сбора.")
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

    if scoped:
        course = stage_label(stage, number, degree or "") if stage else ""
        if stage == "выпуск" and number is None:
            course = f"Выпускники · {PROGRAMS[degree][0].lower()}" if degree else "Выпускники"
        title = " · ".join(filter(None, (faculty, course)))
        header = f"📣 <b>{html.escape(title)}</b>"
        if announcement:
            header += f"\n{html.escape(' '.join(announcement.split())[:500])}"
        header += f"\n<i>Зову {total} {plural(total, 'человека', 'человек', 'человек')}</i>"
        await _send_roster(message, header, rows, faculty)
        return

    title = "Общий сбор!"
    header = html.escape(announcement[:3900]) if announcement else title
    await message.answer(
        f"📣 <b>{header}</b>\n"
        f"<i>Зову {total} {plural(total, 'человека', 'человек', 'человек')} — "
        "весь актив из базы плюс всех, кто писал в чате</i>",
        parse_mode="HTML",
    )
    for start in range(0, total, CHUNK):
        await message.answer(
            " ".join(mentions[start:start + CHUNK]),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
