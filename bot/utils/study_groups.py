"""Учебные потоки по годам набора и выпуска для сборов актива."""

import re
from datetime import date


PROGRAMS = {"бак": ("Бакалавриат", 4), "мага": ("Магистратура", 2)}
_PROGRAM_MARKER = re.compile(r"\b(бак(?:алавриат)?|маг(?:а|истратура)?)\b")
_GROUP_YEAR = re.compile(r"(?<=[a-zа-яё]) *(20\d{2}|\d{2})(?=\s*[-–—/]\s*\d|\s*$)")
_MASTERS_CODE = re.compile(r"(?:\b[мm] ?|[а-яa-z]{2,}[мm])(20\d{2}|\d{2})\s*[-–—/]\s*\d|\d[-–—/]\d+[мm]\b")
_EXPLICIT_YEAR = re.compile(r"\b(?:бак(?:алавриат)?|маг(?:а|истратура)?|набор)\s+(20\d{2})\b")
_FULL_YEAR = re.compile(r"\b(20\d{2})\b")
_GRADUATION = re.compile(r"\bвыпуск(?:ник(?:и)?|ница)?\s*(20\d{2})?\b")


def academic_stage(group: str | None, today: date) -> tuple[str, int | None]:
    """Вернуть программу и курс либо выпуск и его год, если год известен."""
    normalized = " ".join((group or "").casefold().split())
    graduation = _GRADUATION.search(normalized)
    if graduation:
        return "выпуск", int(graduation[1]) if graduation[1] else None

    marker = _PROGRAM_MARKER.search(normalized)
    if marker:
        program = "мага" if marker[1].startswith("маг") else "бак"
    else:
        program = "мага" if _MASTERS_CODE.search(normalized) else "бак"
    enrollment = _EXPLICIT_YEAR.search(normalized) or _GROUP_YEAR.search(normalized) or _FULL_YEAR.search(normalized)
    if enrollment is None:
        return "", None
    year = int(enrollment[1])
    if year < 100:
        year += 2000

    academic_year = today.year - (today.month < 9)
    graduation_year = year + PROGRAMS[program][1]
    if today >= date(graduation_year, 7, 1):
        return "выпуск", graduation_year
    if year > academic_year:
        return "", None
    return program, academic_year - year + 1


def stage_label(program: str, year: int | None) -> str:
    if program in PROGRAMS:
        return f"{PROGRAMS[program][0]}, {year} курс"
    if program == "выпуск":
        return f"Выпуск {year}" if year else "Выпускники без года выпуска"
    return "Курс не указан"
