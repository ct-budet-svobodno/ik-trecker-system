from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class TelegramInitData(BaseModel):
    # Строка Telegram.WebApp.initData как есть.
    init_data: str = Field(min_length=1, max_length=8192)


class TelegramConfig(BaseModel):
    enabled: bool
    bot_username: str | None = None


class TelegramClaim(BaseModel):
    """Привязка Telegram к существующему аккаунту по коду из веб-версии."""

    init_data: str = Field(min_length=1, max_length=8192)
    code: str = Field(min_length=4, max_length=32)


class TelegramLinkCode(BaseModel):
    code: str
    # Ссылка, открывающая мини-апп с этим кодом (startapp=link_<код>).
    url: str | None


class RegistrationDirection(BaseModel):
    id: int
    name: str


class RegistrationOptions(BaseModel):
    """Списки для анкеты до входа."""

    directions: list[RegistrationDirection]
    faculties: list[str]
    clothes_sizes: list[str]


class StudyDetails(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    faculty: str = Field(min_length=1, max_length=16)
    status: Literal["studying", "graduated"]
    group: str = Field(default="", max_length=64)
    year: int | None = Field(default=None, ge=1900, le=2099)


class StudyHistory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bachelor: StudyDetails | None = None
    master: StudyDetails | None = None
