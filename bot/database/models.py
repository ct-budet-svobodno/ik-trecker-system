from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy import BigInteger, Boolean, Date, Integer, JSON, String, DateTime
from datetime import date, datetime


class Base(DeclarativeBase):
    pass


class Activists(Base):
    __tablename__ = "activists"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tg_username: Mapped[str] = mapped_column(String)

    fio: Mapped[str] = mapped_column(String)
    email: Mapped[str] = mapped_column(String)
    studak: Mapped[int] = mapped_column(Integer)
    group: Mapped[str] = mapped_column(String)
    faculty: Mapped[str | None] = mapped_column(String(16))
    education: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    phone: Mapped[str] = mapped_column(String) # пусть будет лучше в стрингах храниться
    clothes_size: Mapped[int] = mapped_column(Integer)
    someone_div: Mapped[str] = mapped_column(String)
    birthday: Mapped[DateTime | None] = mapped_column(DateTime, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean)
    ik_div: Mapped[str] = mapped_column(String)


class BirthdayNotice(Base):
    __tablename__ = "birthday_notices"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # NULL после успешной отправки или окончательного отказа Telegram на этот день.
    retry_after: Mapped[datetime | None] = mapped_column(DateTime)


class Mafia(Base):
    __tablename__ = "mafia"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

class Quotes(Base):
    __tablename__ = "quotes"

    id: Mapped[int] = mapped_column(Integer, autoincrement=True, primary_key=True)

    tg_id: Mapped[str] = mapped_column(String)
    tg_username: Mapped[str] = mapped_column(String)

    text_of_quotes: Mapped[str] = mapped_column()
    # Когда сохранили: по ней подбираем аватарку того времени. У старых —
    # NULL: историческую Telegram-аватарку достоверно выбрать нельзя.
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
