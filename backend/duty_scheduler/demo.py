from __future__ import annotations

import logging
import time

from .config import AppConfig
from .schedule_service import SATURDAY, ScheduleService


DEMO_NAMES = (
    "Рассветова Лада", "Светловский Ян", "Лазурина Мира", "Ручейников Лев",
    "Верескова Ника", "Янтарёв Марк", "Тихолесова Рада", "Искрин Савва",
    "Рябинова Эля", "Ветровский Тихон", "Зорянская Майя", "Северин Артём",
)


class DemoScheduleService(ScheduleService):
    """Заполняет обычный кэш расписания вымышленными сменами."""

    def __init__(self, config: AppConfig, logger: logging.Logger) -> None:
        super().__init__(config, logger)
        self._refresh_demo_schedule()

    def _refresh_demo_schedule(self) -> None:
        weeks = self.get_two_work_weeks([])
        first_date = weeks[0][0]["date"]
        with self.cache_lock:
            schedule = self.data_cache["schedule"]
            if schedule and schedule[0]["date"] == first_date:
                return

            schedule = []
            for week in weeks:
                for duty in week:
                    work_date = duty["date"]
                    is_saturday = work_date.weekday() == SATURDAY
                    shifts = ("evening",) if is_saturday else ("morning", "day", "evening")
                    offset = work_date.toordinal() // 7 if is_saturday else work_date.weekday() * 2
                    duty["groups"] = {
                        group: {
                            shift: DEMO_NAMES[(offset + group_index + shift_index * 3) % len(DEMO_NAMES)]
                            for shift_index, shift in enumerate(shifts)
                        }
                        for group_index, group in enumerate(("РТФ", "ИНЭУ"))
                    }
                    for shift in shifts:
                        duty[shift] = ", ".join(group[shift] for group in duty["groups"].values())
                    schedule.append(duty)

            self.data_cache["schedule"] = schedule
            self.data_cache["last_update"] = time.time()

    def build_api_payload(self) -> dict:
        self._refresh_demo_schedule()
        return super().build_api_payload()
