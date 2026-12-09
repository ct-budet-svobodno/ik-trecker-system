import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database.admin_dao import RosterDAO
from database.models import Activists, Base
from handlers import command_profile
from utils.roster_excel import build_workbook, parse_workbook
from utils.study_groups import study_records


class StudyProfilesTest(unittest.IsolatedAsyncioTestCase):
    def test_entering_study_details_and_selecting_alumni_without_a_year(self):
        with patch.object(command_profile, "moscow_today", return_value=date(2026, 12, 9)):
            self.assertEqual(command_profile._parse_study("учусь\n2025 НБ25-1"), {
                "status": "studying", "year": 2025, "group": "НБ25-1",
            })
            self.assertEqual(command_profile._parse_study("выпуск"), {
                "status": "graduated", "year": None, "group": "",
            })
            self.assertIsNone(command_profile._parse_study("выпуск 2031"))

        records = study_records({"bachelor": {"faculty": "ФИТИАБД", "status": "graduated"}},
                                None, "", date(2026, 12, 9))
        self.assertEqual([(r.faculty, r.stage, r.degree, r.number) for r in records],
                         [("ФИТИАБД", "выпуск", "бак", None)])

        history = {"master": {"faculty": "НАБ", "status": "studying", "year": 2025}}
        records = study_records(history, "ФИТИАБД", "выпуск 2025", date(2026, 12, 9))
        self.assertEqual([(r.faculty, r.stage, r.number) for r in records],
                         [("НАБ", "мага", 2), ("ФИТИАБД", "выпуск", 2025)])

    async def test_excel_round_trip_keeps_legacy_and_both_new_studies(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as session:
            person = Activists(
                fio="Иванова Анна", faculty="ФИТИАБД", group="ПИ21-1", tg_username="student_test",
                email="", studak=0, phone="", clothes_size="", someone_div="", is_active=True, ik_div="",
            )
            session.add(person)
            await session.commit()
            dao = RosterDAO(session)
            old_rows, errors = parse_workbook(build_workbook([person], set()))
            self.assertEqual(errors, [])
            self.assertNotIn("education_update", old_rows[0])
            self.assertEqual((await dao.plan(old_rows))["updates"], [])

            history = {
                "bachelor": {"faculty": "ФИТИАБД", "group": "ПИ21-1", "status": "graduated", "year": 2025},
                "master": {"faculty": "НАБ", "group": "НБ25-1", "status": "studying", "year": 2025},
            }
            edited = SimpleNamespace(id=person.id, fio=person.fio, faculty=person.faculty, group=person.group,
                                     tg_username=person.tg_username, education=history, is_active=True, birthday=None)
            rows, errors = parse_workbook(build_workbook([edited], set()))
            self.assertEqual(errors, [])
            plan = await dao.plan(rows)
            self.assertEqual(plan["updates"][0]["changed"], ["education"])
            await dao.apply(plan)
            self.assertEqual(person.education, history)

            edited.education = {"bachelor": history["bachelor"]}
            rows, errors = parse_workbook(build_workbook([edited], set()))
            self.assertEqual(errors, [])
            await dao.apply(await dao.plan(rows))
            self.assertEqual(person.education, edited.education)
