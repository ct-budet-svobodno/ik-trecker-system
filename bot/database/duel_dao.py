"""Запросы для дуэлей: смерти, флаги, воскрешения."""
from datetime import datetime, timedelta

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from database.duel_models import DeadSoul, DuelStat, MathStat, OreshnikCooldown, WhiteFlag
from database.mod_models import AdminMute
from database.stats_models import MessageStat
from utils.helpers import msk_now

DEATH_TTL = timedelta(hours=1)
FLAG_TTL = timedelta(days=3)
ATTACK_COOLDOWN = timedelta(hours=2)
GROUP_ATTACK_SIZE = 10


class DuelDAO:
    def __init__(self, session: AsyncSession):
        self.session = session

    # ── смерти ──

    async def is_dead(self, chat_id: int, user_id: int) -> DeadSoul | None:
        query = select(DeadSoul).where(
            DeadSoul.chat_id == chat_id, DeadSoul.user_id == user_id
        )
        return (await self.session.execute(query)).scalars().first()

    async def is_dead_anywhere(self, user_id: int) -> DeadSoul | None:
        """Мёртв хоть в каком-то чате — для теневой модерации, где мут
        глобальный и чат неизвестен."""
        query = select(DeadSoul).where(DeadSoul.user_id == user_id)
        return (await self.session.execute(query)).scalars().first()

    async def kill(
        self, chat_id: int, user_id: int, username: str, display: str,
        now: datetime | None = None, ttl: timedelta | None = None,
    ) -> DeadSoul:
        """Убить. По умолчанию на час, ttl — для коротких мутов
        (матдуэль: 10 минут). Воскрешает общий планировщик по resurrect_at."""
        now = now or msk_now()
        ttl = ttl or DEATH_TTL
        soul = await self.is_dead(chat_id, user_id)
        if soul is None:
            soul = DeadSoul(
                chat_id=chat_id, user_id=user_id,
                username=username or "", display=display or "",
                dies_at=now, resurrect_at=now + ttl,
            )
            self.session.add(soul)
        elif soul.resurrect_at < now + ttl:
            # Таймер начатой раньше матдуэли не должен сокращать мут «Орешника».
            soul.dies_at = now
            soul.resurrect_at = now + ttl
        await self.session.commit()
        return soul

    async def attack_cooldown_until(self, chat_id: int) -> datetime | None:
        """«Кракен» и «Орешник» используют прежнюю таблицу и один таймер."""
        cooldown = await self.session.get(OreshnikCooldown, chat_id)
        return cooldown.until if cooldown else None

    async def attack_candidates(self, chat_id: int) -> set[int]:
        """Писавшие в этом чате без игрового или модераторского мута."""
        query = select(MessageStat.user_id).distinct().where(
            MessageStat.chat_id == chat_id,
            MessageStat.user_id.not_in(select(DeadSoul.user_id).where(DeadSoul.chat_id == chat_id)),
            MessageStat.user_id.not_in(select(AdminMute.user_id)),
        )
        return set((await self.session.scalars(query)).all())

    async def _start_cooldown(self, chat_id: int, now: datetime) -> bool:
        cooldown = await self.session.get(OreshnikCooldown, chat_id)
        if cooldown and cooldown.until > now:
            return False
        until = now + ATTACK_COOLDOWN
        if cooldown is None:
            self.session.add(OreshnikCooldown(chat_id=chat_id, until=until))
        else:
            cooldown.until = until
        return True

    async def launch_oreshnik(
        self, chat_id: int, targets: list[tuple[int, str, str]]
    ) -> datetime | None:
        """Проверить условия после отсчёта и записать весь залп одной транзакцией."""
        ids = {uid for uid, _, _ in targets}
        if len(targets) != GROUP_ATTACK_SIZE or len(ids) != GROUP_ATTACK_SIZE:
            return None
        await self.session.execute(text("BEGIN IMMEDIATE"))
        now = msk_now()
        if not await self._start_cooldown(chat_id, now) or not ids.issubset(
            await self.attack_candidates(chat_id)
        ):
            await self.session.rollback()
            return None
        until = now + ATTACK_COOLDOWN
        self.session.add_all(
            DeadSoul(chat_id=chat_id, user_id=uid, username=tag, display=name,
                     dies_at=now, resurrect_at=until)
            for uid, tag, name in targets
        )
        await self.session.commit()
        return until

    async def cancel_oreshnik(self, chat_id: int, until: datetime, ids: list[int]) -> None:
        """При сбое объявления снять только муты и перезарядку этого залпа."""
        await self.session.execute(delete(DeadSoul).where(
            DeadSoul.chat_id == chat_id, DeadSoul.user_id.in_(ids),
            DeadSoul.dies_at == until - ATTACK_COOLDOWN, DeadSoul.resurrect_at == until,
        ))
        await self.session.execute(delete(OreshnikCooldown).where(
            OreshnikCooldown.chat_id == chat_id, OreshnikCooldown.until == until,
        ))
        await self.session.commit()

    async def kraken_capture(
        self, chat_id: int, target: tuple[int, str, str], seconds: int, *, first: bool
    ) -> DeadSoul | None:
        """Начать перезарядку с первого захвата. Чужой мут не заменяем."""
        uid, tag, display = target
        await self.session.execute(text("BEGIN IMMEDIATE"))
        now = msk_now()
        if (await self.is_dead(chat_id, uid) or await self.session.get(AdminMute, uid)
                or (first and not await self._start_cooldown(chat_id, now))):
            await self.session.rollback()
            return None
        soul = DeadSoul(chat_id=chat_id, user_id=uid, username=tag, display=display,
                        dies_at=now, resurrect_at=now + timedelta(seconds=seconds))
        self.session.add(soul)
        await self.session.commit()
        return soul

    async def cancel_kraken_capture(self, soul: DeadSoul, *, first: bool) -> None:
        """Откатить только захват, о котором не удалось сообщить в чат."""
        await self.session.execute(delete(DeadSoul).where(
            DeadSoul.id == soul.id, DeadSoul.dies_at == soul.dies_at,
            DeadSoul.resurrect_at == soul.resurrect_at,
        ))
        if first:
            await self.session.execute(delete(OreshnikCooldown).where(
                OreshnikCooldown.chat_id == soul.chat_id,
                OreshnikCooldown.until == soul.dies_at + ATTACK_COOLDOWN,
            ))
        await self.session.commit()

    async def revive_due(
        self, now: datetime | None = None
    ) -> list[DeadSoul]:
        """Снять истёкшие муты до отправки уведомлений, даже если Telegram недоступен."""
        now = now or msk_now()
        query = delete(DeadSoul).where(DeadSoul.resurrect_at <= now).returning(DeadSoul)
        revived = list((await self.session.scalars(query)).all())
        await self.session.commit()
        return revived

    async def list_dead(self, chat_id: int) -> list[DeadSoul]:
        """Все мёртвые чата — для !кладбище. Ближайшее воскрешение первым."""
        query = (
            select(DeadSoul)
            .where(DeadSoul.chat_id == chat_id)
            .order_by(DeadSoul.resurrect_at)
        )
        return list((await self.session.execute(query)).scalars().all())

    async def revive(self, soul: DeadSoul) -> None:
        await self.session.delete(soul)
        await self.session.commit()

    async def list_all(self) -> list[DeadSoul]:
        """Все мёртвые во всех чатах — для админской кнопки воскрешения."""
        query = select(DeadSoul).order_by(DeadSoul.resurrect_at)
        return list((await self.session.execute(query)).scalars().all())

    async def revive_all(self) -> int:
        """Воскресить всех сразу. Возвращает сколько воскресил."""
        result = await self.session.execute(delete(DeadSoul))
        await self.session.commit()
        return result.rowcount or 0

    # ── флаги ──

    async def get_flag(self, chat_id: int, user_id: int) -> WhiteFlag | None:
        query = select(WhiteFlag).where(
            WhiteFlag.chat_id == chat_id, WhiteFlag.user_id == user_id
        )
        return (await self.session.execute(query)).scalars().first()

    async def list_flags(self, chat_id: int) -> list[WhiteFlag]:
        """Все поднятые флаги чата — для !мирные. Давно поднятые первыми
        (они раньше и слетят)."""
        query = (
            select(WhiteFlag)
            .where(WhiteFlag.chat_id == chat_id)
            .order_by(WhiteFlag.raised_at)
        )
        return list((await self.session.execute(query)).scalars().all())

    async def raise_flag(
        self, chat_id: int, user_id: int, username: str, display: str,
        now: datetime | None = None,
    ) -> bool:
        """Поднять флаг. False — он уже поднят (повтор). Поднятие заново
        не продлевает: флаг живёт 3 дня с первого поднятия."""
        if await self.get_flag(chat_id, user_id) is not None:
            return False
        self.session.add(WhiteFlag(
            chat_id=chat_id, user_id=user_id,
            username=username or "", display=display or "",
            raised_at=now or msk_now(),
        ))
        await self.session.commit()
        return True

    async def lower_flag(self, chat_id: int, user_id: int) -> bool:
        """Опустить флаг. False — его и не было."""
        flag = await self.get_flag(chat_id, user_id)
        if flag is None:
            return False
        await self.session.delete(flag)
        await self.session.commit()
        return True

    async def expire_flags(self, now: datetime | None = None) -> int:
        """Снести протухшие (старше 3 дней). Возвращает сколько снёс."""
        now = now or msk_now()
        result = await self.session.execute(
            delete(WhiteFlag).where(WhiteFlag.raised_at <= now - FLAG_TTL)
        )
        await self.session.commit()
        return result.rowcount or 0

    # ── счёт ──

    async def _stat_row(
        self, chat_id: int, user_id: int, username: str, display: str
    ) -> DuelStat:
        row = (await self.session.execute(
            select(DuelStat).where(
                DuelStat.chat_id == chat_id, DuelStat.user_id == user_id
            )
        )).scalars().first()
        if row is None:
            # Счётчики дублируем и в питоне: default=0 срабатывает только
            # в базе, а прибавляем мы раньше flush.
            row = DuelStat(
                chat_id=chat_id, user_id=user_id,
                duel_wins=0, duel_losses=0, roulette_wins=0, roulette_losses=0,
            )
            self.session.add(row)
        row.username = username or ""
        row.display = display or ""
        return row

    async def record_duel(
        self,
        chat_id: int,
        winner: tuple[int, str, str],
        loser: tuple[int, str, str],
    ) -> None:
        """Победа — противник умер, поражение — умер сам."""
        w = await self._stat_row(chat_id, winner[0], winner[1], winner[2])
        w.duel_wins += 1
        l = await self._stat_row(chat_id, loser[0], loser[1], loser[2])
        l.duel_losses += 1
        await self.session.commit()

    async def record_roulette(
        self, chat_id: int, user: tuple[int, str, str], survived: bool
    ) -> None:
        """В рулетке победа — остался жив, поражение — умер."""
        row = await self._stat_row(chat_id, user[0], user[1], user[2])
        if survived:
            row.roulette_wins += 1
        else:
            row.roulette_losses += 1
        await self.session.commit()

    async def top_fighters(
        self, chat_id: int, limit: int = 3
    ) -> tuple[list[DuelStat], list[DuelStat]]:
        """(топ победителей, топ проигравших) — суммарно дуэли + рулетка."""
        rows = (await self.session.execute(
            select(DuelStat).where(DuelStat.chat_id == chat_id)
        )).scalars().all()
        winners = sorted(
            (r for r in rows if r.duel_wins + r.roulette_wins > 0),
            key=lambda r: (-(r.duel_wins + r.roulette_wins), r.user_id),
        )[:limit]
        losers = sorted(
            (r for r in rows if r.duel_losses + r.roulette_losses > 0),
            key=lambda r: (-(r.duel_losses + r.roulette_losses), r.user_id),
        )[:limit]
        return winners, losers

    # ── матдуэли ──

    async def _math_row(
        self, chat_id: int, user_id: int, username: str, display: str
    ) -> MathStat:
        row = (await self.session.execute(
            select(MathStat).where(
                MathStat.chat_id == chat_id, MathStat.user_id == user_id
            )
        )).scalars().first()
        if row is None:
            # Счётчики дублируем и в питоне: default=0 срабатывает только
            # в базе, а прибавляем мы раньше flush.
            row = MathStat(chat_id=chat_id, user_id=user_id, wins=0, losses=0)
            self.session.add(row)
        row.username = username or ""
        row.display = display or ""
        return row

    async def record_math_win(
        self,
        chat_id: int,
        winner: tuple[int, str, str],
        loser: tuple[int, str, str],
    ) -> None:
        w = await self._math_row(chat_id, winner[0], winner[1], winner[2])
        w.wins += 1
        l = await self._math_row(chat_id, loser[0], loser[1], loser[2])
        l.losses += 1
        await self.session.commit()

    async def record_math_timeout(
        self, chat_id: int, first: tuple[int, str, str], second: tuple[int, str, str]
    ) -> None:
        """Никто не ответил — поражение обоим."""
        for person in (first, second):
            row = await self._math_row(chat_id, person[0], person[1], person[2])
            row.losses += 1
        await self.session.commit()

    async def top_math(
        self, chat_id: int, limit: int = 3
    ) -> tuple[list[MathStat], list[MathStat]]:
        """(топ победителей, топ проигравших) матдуэлей."""
        rows = (await self.session.execute(
            select(MathStat).where(MathStat.chat_id == chat_id)
        )).scalars().all()
        winners = sorted(
            (r for r in rows if r.wins > 0),
            key=lambda r: (-r.wins, r.user_id),
        )[:limit]
        losers = sorted(
            (r for r in rows if r.losses > 0),
            key=lambda r: (-r.losses, r.user_id),
        )[:limit]
        return winners, losers
