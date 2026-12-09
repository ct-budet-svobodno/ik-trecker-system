"""Факультеты Финуниверситета для массовых упоминаний."""

import re


FACULTIES = {
    "НАБ": ("факультет налогов, аудита и бизнес-анализа",),
    "СНИМК": ("факультет социальных наук и массовых коммуникаций",),
    "ФИНФАК": ("финансовый факультет",),
    "ЮРФАК": ("юридический факультет",),
    "МЭО": ("факультет международных экономических отношений",),
    "ФЭБ": ("факультет экономики и бизнеса",),
    "ВШУ": ("высшая школа управления",),
    "ФИТИАБД": ("итиабд", "фит", "факультет информационных технологий и анализа больших данных"),
}

FACULTY_ALIASES = {
    alias.casefold(): code
    for code, aliases in FACULTIES.items()
    for alias in (code, *aliases)
}

_GROUP_PREFIX = re.compile(
    r"^(" + "|".join(map(re.escape, sorted(FACULTY_ALIASES, key=len, reverse=True)))
    + r")(?=$|[\W\d])"
)


def faculty_for_group(group: str | None) -> str | None:
    """Например, «МЭО24-1» или «СНиМК, учебная группа»."""
    prefix = _GROUP_PREFIX.match(" ".join((group or "").casefold().split()))
    return FACULTY_ALIASES[prefix[1]] if prefix else None


def canonical_faculty(value: str | None) -> str | None:
    return FACULTY_ALIASES.get(" ".join((value or "").casefold().split()))
