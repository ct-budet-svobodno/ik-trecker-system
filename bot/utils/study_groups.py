"""Учебные потоки по годам набора и выпуска для сборов актива."""

import re
from dataclasses import dataclass
from datetime import date

from utils.faculties import faculty_for_group


PROGRAMS = {"бак": ("Бакалавриат", 4), "мага": ("Магистратура", 2)}
DEGREES = {"bachelor": "бак", "master": "мага"}
STATUSES = {"studying": "Учусь", "graduated": "Выпуск"}
_PROGRAM_MARKER = re.compile(r"\b(бак(?:алавриат)?|маг(?:а|истратура)?)\b")
_GROUP_YEAR = re.compile(r"(?<=[a-zа-яё]) *(20\d{2}|\d{2})(?=\s*[-–—/]\s*\d|\s*$)")
_MASTERS_CODE = re.compile(r"(?:\b[мm] ?|[а-яa-z]{2,}[мm])(20\d{2}|\d{2})\s*[-–—/]\s*\d|\d[-–—/]\d+[мm]\b")
_EXPLICIT_YEAR = re.compile(r"\b(?:бак(?:алавриат)?|маг(?:а|истратура)?|набор)\s+(20\d{2})\b")
_FULL_YEAR = re.compile(r"\b(20\d{2})\b")
_GRADUATION = re.compile(r"\bвыпуск(?:ник(?:и)?|ница)?\s*(20\d{2})?\b")


def _program(group: str, *, guess: bool = True) -> str:
    marker = _PROGRAM_MARKER.search(group)
    if marker:
        return "мага" if marker[1].startswith("маг") else "бак"
    if _MASTERS_CODE.search(group):
        return "мага"
    return "бак" if guess else ""


def _entry_year(group: str) -> int | None:
    enrollment = _EXPLICIT_YEAR.search(group) or _GROUP_YEAR.search(group) or _FULL_YEAR.search(group)
    if enrollment:
        year = int(enrollment[1])
        return year + 2000 if year < 100 else year
    return None


def academic_stage(group: str | None, today: date) -> tuple[str, int | None]:
    """Вернуть программу и курс либо выпуск и его год, если год известен."""
    normalized = " ".join((group or "").casefold().split())
    graduation = _GRADUATION.search(normalized)
    if graduation:
        return "выпуск", int(graduation[1]) if graduation[1] else None

    program = _program(normalized)
    year = _entry_year(normalized)
    if year is None:
        return "", None

    academic_year = today.year - (today.month < 9)
    graduation_year = year + PROGRAMS[program][1]
    if today >= date(graduation_year, 7, 1):
        return "выпуск", graduation_year
    if year > academic_year:
        return "", None
    return program, academic_year - year + 1


def stage_label(program: str, year: int | None, degree: str = "") -> str:
    if program in PROGRAMS:
        course = f"{year} курс" if year else "курс не указан"
        return f"{PROGRAMS[program][0]}, {course}"
    if program == "выпуск":
        label = f"Выпуск {year}" if year else "Выпускники без года выпуска"
        return f"{label} · {PROGRAMS[degree][0].lower()}" if degree else label
    return "Курс не указан"


def study_description(details: dict | None) -> str:
    if not details:
        return ""
    year = details.get("year")
    status = "Выпуск" if details["status"] == "graduated" else "Учится"
    if year:
        status += f" {year}" if details["status"] == "graduated" else f" с {year}"
    return " · ".join(filter(None, (details["faculty"], status, details.get("group"))))


def legacy_education(faculty: str | None, group: str, today: date) -> dict:
    """Предзаполнить известную ступень старой анкеты, не записывая догадку в базу."""
    faculty = faculty or faculty_for_group(group)
    normalized = " ".join(group.casefold().split())
    graduation = _GRADUATION.search(normalized)
    enrollment = _entry_year(normalized)
    program = _program(normalized, guess=bool(enrollment and not graduation))
    if not faculty or not program:
        return {}
    stage, number = academic_stage(group, today)
    graduated = stage == "выпуск"
    return {key: {"faculty": faculty, "group": group, "status": "graduated" if graduated else "studying",
                  "year": number if graduated else enrollment}
            for key, value in DEGREES.items() if value == program}


@dataclass(frozen=True)
class StudyRecord:
    faculty: str | None
    group: str
    degree: str
    stage: str
    number: int | None


def study_records(education: dict | None, faculty: str | None, group: str, today: date) -> list[StudyRecord]:
    stage, number = academic_stage(group, today)
    normalized = " ".join(group.casefold().split())
    degree = _program(normalized, guess=bool(stage and not _GRADUATION.search(normalized)))
    legacy = StudyRecord(faculty or faculty_for_group(group), group, degree, stage, number)
    if education is None:
        return [legacy]

    records = []
    for key, degree in DEGREES.items():
        details = education.get(key)
        if not details:
            continue
        year = details.get("year")
        group_name = details.get("group") or ""
        if details["status"] == "graduated":
            stage, number = "выпуск", year
        else:
            enrollment = year or _entry_year(group_name.casefold())
            academic_year = today.year - (today.month < 9)
            course = academic_year - enrollment + 1 if enrollment else 0
            stage, number = degree, course if 1 <= course <= PROGRAMS[degree][1] else None
        records.append(StudyRecord(details["faculty"], group_name, degree, stage, number))
    if len(records) == 1 and legacy.faculty and legacy.stage == "выпуск" and not legacy.degree:
        current = records[0]
        if current.faculty != legacy.faculty or current.stage != "выпуск":
            records.append(legacy)
    return records
