from __future__ import annotations

from datetime import date, datetime
import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from duty_scheduler.schedule_service import ScheduleService

from tests.helpers import FakeWorksheet, duty_sheet_fixture, make_config


class ScheduleServiceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.config = make_config(project_root=Path(self.temp_dir.name))
        self.service = ScheduleService(self.config, logging.getLogger("schedule-service-test"))
        self.reference = datetime(2026, 9, 2, 10, 0, 0, tzinfo=self.service.server_tz)

    def parse_fixture(self) -> dict[date, dict]:
        worksheet = FakeWorksheet(duty_sheet_fixture())
        with patch.object(self.service, "get_current_datetime", return_value=self.reference):
            parsed = self.service.parse_duty_sheet(worksheet)
        return {duty["date"]: duty for duty in parsed}

    def test_weekly_sheet_repeats_weekdays_and_keeps_groups_and_saturday(self) -> None:
        rows = [
            ["", "ПОНЕДЕЛЬНИК", "", "ВТОРНИК", "", "СРЕДА", "", "ЧЕТВЕРГ", "", "ПЯТНИЦА", "", "", "", "СУББОТА"],
            ["", "РТФ", "ИНЭУ", "РТФ", "ИНЭУ", "РТФ", "ИНЭУ", "РТФ", "ИНЭУ", "РТФ", "ИНЭУ", "", "", "РТФ", "ИНЭУ"],
            ["Утро с 8:20 до 10:30", "Иванов Иван", "Петров Пётр", "", "", "", "", "", "", "", "", "", "05.09", "Один\nВторой", "Третий"],
            ["День с 10:30 до 17:00", "-", "Сидоров Семён"],
            ["Вечер с 17:00 до 19:30", "Другой Человек", ""],
        ]
        with patch.object(self.service, "get_current_datetime", return_value=self.reference):
            parsed = self.service.parse_duty_sheet(FakeWorksheet(rows))
        by_date = {item["date"]: item for item in parsed}
        monday = by_date[date(2026, 8, 31)]
        self.assertEqual(monday["groups"]["РТФ"]["morning"], "Иванов Иван")
        self.assertEqual(monday["groups"]["ИНЭУ"]["day"], "Сидоров Семён")
        self.assertEqual(monday["groups"]["РТФ"]["day"], "")
        self.assertEqual(by_date[date(2026, 9, 7)]["groups"], monday["groups"])
        self.assertEqual(by_date[date(2026, 9, 5)]["groups"]["РТФ"]["evening"], "Один, Второй")
        self.service.data_cache["schedule"] = parsed
        with patch.object(self.service, "get_current_datetime", return_value=self.reference):
            api_day = self.service.build_api_payload()["weeks"][0][0]
        self.assertEqual(api_day["groups"]["РТФ"]["morning"], "Иванов Иван")
        self.assertNotIn("day", api_day["groups"]["ИНЭУ"])

    def test_mira_sheet_reads_weekday_and_saturday_assignments(self) -> None:
        rows = [
            ["дата", "23.11", "24.11", "", "", "27.11"],
            ["С 8:30 до 17:00", "Иванов Иван", "—", "", "", "Петров Пётр",
             "с 8:00 до 13:00", "", "28.11", "Сидоров Семён\nОрлов Олег"],
            ["", "", "", "", "", "", "", "", "05.12"],
        ]
        self.assertEqual(self.service.parse_mira_schedule(rows, date(2026, 11, 27)), {
            date(2026, 11, 23): "Иванов Иван",
            date(2026, 11, 27): "Петров Пётр",
            date(2026, 11, 28): "Сидоров Семён, Орлов Олег",
        })

    def test_inline_saturday_uses_its_date_and_assignment_cells(self) -> None:
        rows = [
            ["", "30.11.26", "", "1.12.26", "", "2.12.26", "", "3.12.26", "", "4.12.26", "", "5.12.26"],
            ["", "ПОНЕДЕЛЬНИК", "", "ВТОРНИК", "", "СРЕДА", "", "ЧЕТВЕРГ", "", "ПЯТНИЦА", "",
             "СУББОТА (с 8:30 до 15:00)"],
            ["", *["РТФ", "ИНЭУ"] * 6],
            ["Утро", "", "", "", "", "", "", "", "", "", "", "Иванов Иван", "Петров Пётр"],
            ["День"],
            ["Вечер"],
        ]
        schedule = self.service.parse_duty_sheet(FakeWorksheet(rows))
        saturday = schedule[-1]
        self.assertEqual(saturday["date"], date(2026, 12, 5))
        self.assertEqual(saturday["evening"], "Иванов Иван, Петров Пётр")
        self.assertEqual(saturday["morning"], "")
        self.assertEqual(saturday["slots"], [
            {"shift": "saturday", "name": "Иванов Иван", "row": 4, "col": 12, "group": "РТФ"},
            {"shift": "saturday", "name": "Петров Пётр", "row": 4, "col": 13, "group": "ИНЭУ"},
        ])

        # У Мира своя колонка субботы и одна строка дежурных на весь день.
        mira_rows = [row[:11] + ["", ""] + row[11:12] for row in rows[:4]]
        mira_rows[3][1] = "Орлов Олег"
        self.assertEqual(self.service.parse_mira_schedule(mira_rows, date(2026, 12, 5)), {
            date(2026, 11, 30): "Орлов Олег",
            date(2026, 12, 5): "Иванов Иван",
        })

    def test_dated_weekly_blocks_are_distinct_and_saturdays_keep_cell_locations(self) -> None:
        header = ["", "ПОНЕДЕЛЬНИК", "", "ВТОРНИК", "", "СРЕДА", "", "ЧЕТВЕРГ", "", "ПЯТНИЦА", "", "", "", "СУББОТА"]
        groups = ["", "РТФ", "ИНЭУ", "РТФ", "ИНЭУ", "РТФ", "ИНЭУ", "РТФ", "ИНЭУ", "РТФ", "ИНЭУ", "", "", "РТФ", "ИНЭУ"]
        rows = [
            ["", "16.11.26", "", "17.11.26", "", "18.11.26", "", "19.11.26", "", "20.11.26"],
            header, groups,
            ["Утро", "Первый Иван", "Второй Иван", "", "", "Сегодня Иван", "", "", "", "", "", "", "21.11", "Субботин Иван", "Петров Пётр"],
            ["День", "-", "Дневной Иван"],
            ["Вечер", "Вечерний Иван"],
            [],
            ["", "23.11.26", "", "24.11.26", "", "25.11.26", "", "26.11.26", "", "27.11.26", "", "", "28.11", "Другой Иван", ""],
            header[:11], groups[:11],
            ["Утро", "Следующий Иван"], ["День"], ["Вечер"],
            [], [], header[:11], groups[:11], ["Утро"], ["День"], ["Вечер"],
        ]
        now = datetime(2026, 11, 18, 10, 0, tzinfo=self.service.server_tz)
        with patch.object(self.service, "get_current_datetime", return_value=now):
            parsed = self.service.parse_duty_sheet(FakeWorksheet(rows))
        by_date = {item["date"]: item for item in parsed}
        self.assertEqual(by_date[date(2026, 11, 16)]["groups"]["РТФ"]["morning"], "Первый Иван")
        self.assertEqual(by_date[date(2026, 11, 23)]["groups"]["РТФ"]["morning"], "Следующий Иван")
        self.assertEqual(by_date[date(2026, 11, 18)]["groups"]["РТФ"]["morning"], "Сегодня Иван")
        self.assertEqual(by_date[date(2026, 11, 16)]["groups"]["ИНЭУ"]["day"], "Дневной Иван")
        self.assertNotIn(date(2026, 11, 30), by_date)
        slot = by_date[date(2026, 11, 23)]["slots"][0]
        self.assertEqual((slot["row"], slot["col"], slot["recurring"]), (11, 2, True))
        saturday = by_date[date(2026, 11, 21)]
        self.assertEqual(saturday["groups"]["РТФ"]["evening"], "Субботин Иван")
        self.assertEqual((saturday["slots"][0]["row"], saturday["slots"][0]["col"]), (4, 14))
        self.assertEqual(by_date[date(2026, 11, 28)]["groups"]["РТФ"]["evening"], "Другой Иван")

    def test_incomplete_week_dates_are_not_silently_accepted(self) -> None:
        header = ["", "ПОНЕДЕЛЬНИК", "", "ВТОРНИК", "", "СРЕДА", "", "ЧЕТВЕРГ", "", "ПЯТНИЦА"]
        groups = ["", "РТФ", "ИНЭУ"] * 5
        rows = [["", "16.11.26"], header, groups, ["Утро"], ["День"], ["Вечер"]]
        with self.assertRaisesRegex(ValueError, "даты или подразделения"):
            self.service.parse_duty_sheet(FakeWorksheet(rows))

    def test_parse_duty_sheet_reads_morning_and_evening_from_one_block(self) -> None:
        by_date = self.parse_fixture()

        self.assertEqual(by_date[date(2026, 9, 1)]["morning"], "Булатов Иван Олегович")
        self.assertEqual(by_date[date(2026, 9, 1)]["evening"], "Афонин Кирилл Борисович")
        self.assertEqual(by_date[date(2026, 9, 1)]["weekday"], "ВТ")

    def test_parse_duty_sheet_covers_every_date_of_both_weeks(self) -> None:
        by_date = self.parse_fixture()

        self.assertEqual(len(by_date), 12)
        self.assertEqual(min(by_date), date(2026, 8, 31))
        self.assertEqual(max(by_date), date(2026, 9, 12))
        # Понедельник 31.08 в таблице пуст, но дата все равно разобрана.
        self.assertEqual(by_date[date(2026, 8, 31)]["morning"], "")

    def test_parse_duty_sheet_ignores_time_and_reference_columns(self) -> None:
        names = {
            value
            for duty in self.parse_fixture().values()
            for value in (duty["morning"], duty["evening"])
        }

        self.assertNotIn("с 8:00 до 10:00", names)
        self.assertNotIn("с 17:00 до 20:00", names)
        self.assertNotIn("с 8:00 до 16:00", names)
        self.assertNotIn("мистер х", names)

    def test_parse_duty_sheet_merges_saturday_into_single_shift(self) -> None:
        saturday = self.parse_fixture()[date(2026, 9, 5)]

        self.assertEqual(saturday["morning"], "")
        self.assertEqual(
            saturday["evening"],
            "Козлов Егор Евгеньевич, Козлов Данила Дмитриевич",
        )

    def test_parse_duty_sheet_remembers_cell_of_every_person(self) -> None:
        by_date = self.parse_fixture()

        # 01.09 — колонка C; утро в строке 3, вечер в строке 4 (с единицы, как в Sheets).
        self.assertEqual(
            by_date[date(2026, 9, 1)]["slots"],
            [
                {"shift": "morning", "name": "Булатов Иван Олегович", "row": 3, "col": 3},
                {"shift": "evening", "name": "Афонин Кирилл Борисович", "row": 4, "col": 3},
            ],
        )
        self.assertEqual(by_date[date(2026, 8, 31)]["slots"], [])

    def test_parse_duty_sheet_keeps_both_saturday_cells_as_one_shift(self) -> None:
        saturday = self.parse_fixture()[date(2026, 9, 5)]

        self.assertEqual(
            saturday["slots"],
            [
                {"shift": "saturday", "name": "Козлов Егор Евгеньевич", "row": 3, "col": 8},
                {"shift": "saturday", "name": "Козлов Данила Дмитриевич", "row": 4, "col": 8},
            ],
        )

    def test_api_payload_does_not_expose_cells(self) -> None:
        with patch.object(self.service, "get_current_datetime", return_value=self.reference):
            self.service.data_cache["schedule"] = self.service.parse_duty_sheet(FakeWorksheet(duty_sheet_fixture()))
            payload = self.service.build_api_payload()

        self.assertNotIn("slots", payload["weeks"][0][1])

    def test_parse_date_cell_picks_year_closest_to_reference(self) -> None:
        self.assertEqual(
            ScheduleService.parse_date_cell("04.01", reference_date=date(2026, 12, 29)),
            date(2027, 1, 4),
        )
        self.assertEqual(
            ScheduleService.parse_date_cell("29.12", reference_date=date(2027, 1, 4)),
            date(2026, 12, 29),
        )
        self.assertEqual(
            ScheduleService.parse_date_cell("02.09", reference_date=date(2026, 9, 2)),
            date(2026, 9, 2),
        )

    def test_clean_name_strips_full_time_range(self) -> None:
        self.assertEqual(
            ScheduleService.clean_name("с 8:00-16:00 Булатов Иван"),
            "Булатов Иван",
        )
        self.assertEqual(
            ScheduleService.clean_name("Толстогузов Никита\nЮртаев Дмитрий"),
            "Толстогузов Никита, Юртаев Дмитрий",
        )

    def test_shorten_name_drops_patronymics_only(self) -> None:
        self.assertEqual(
            ScheduleService.shorten_name("Козлов Данила Дмитриевич"),
            "Козлов Данила",
        )
        self.assertEqual(
            ScheduleService.shorten_name("Козлов Егор Евгеньевич, Козлов Данила Дмитриевич"),
            "Козлов Егор, Козлов Данила",
        )
        # Одно слово и пара «фамилия имя» остаются как есть.
        self.assertEqual(ScheduleService.shorten_name("Юрчик"), "Юрчик")
        self.assertEqual(ScheduleService.shorten_name("Иванович Пётр"), "Иванович Пётр")
        # Легаси-ячейка с двумя людьми без отчеств не должна обрезаться.
        self.assertEqual(
            ScheduleService.shorten_name("Толстогузов Никита Юртаев Дмитрий"),
            "Толстогузов Никита Юртаев Дмитрий",
        )

    def test_build_api_payload_shortens_names_but_cache_keeps_them_full(self) -> None:
        self.service.data_cache["schedule"] = [
            {
                "date": date(2026, 9, 5),
                "morning": "",
                "evening": "Козлов Егор Евгеньевич, Козлов Данила Дмитриевич",
                "date_str": "05.09",
                "weekday": "СБ",
            }
        ]

        with patch.object(self.service, "get_current_datetime", return_value=self.reference):
            payload = self.service.build_api_payload()

        saturday = payload["weeks"][0][5]
        self.assertEqual(saturday["evening"], "Козлов Егор, Козлов Данила")
        # В кэше остаются полные ФИО — их использует VK-нотифаер.
        self.assertEqual(
            self.service.get_schedule_entry_by_date(date(2026, 9, 5))["evening"],
            "Козлов Егор Евгеньевич, Козлов Данила Дмитриевич",
        )

    def test_build_api_payload_returns_expected_frontend_shape(self) -> None:
        self.service.data_cache["schedule"] = [
            {
                "date": date(2026, 9, 2),
                "morning": "Щербатых Кирилл Александрович",
                "evening": "Пичугин Максим Константинович",
                "date_str": "02.09",
                "weekday": "СР",
            }
        ]
        self.service.data_cache["last_update"] = 1234567890

        with patch.object(self.service, "get_current_datetime", return_value=self.reference):
            payload = self.service.build_api_payload()

        self.assertEqual(payload["today"], "2026-09-02")
        self.assertEqual(payload["today_duty"]["morning"], "Щербатых Кирилл")
        self.assertEqual(payload["today_duty"]["evening"], "Пичугин Максим")
        self.assertEqual(payload["weeks"][0][0]["date"], "2026-08-31")
        self.assertEqual(payload["weeks"][0][2]["date_str"], "02.09")


if __name__ == "__main__":
    unittest.main()
