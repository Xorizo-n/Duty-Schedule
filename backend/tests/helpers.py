from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from duty_scheduler.config import AppConfig


def make_config(project_root: Path) -> AppConfig:
    return AppConfig(
        project_root=project_root,
        frontend_dir=project_root / "frontend",
        google_sheet_url="https://example.com/sheet",
        credentials_file="credentials.json",
        duty_sheet_gid=1262048925,
        duty_sheet_name="Новое Дежуство",
        server_timezone="Asia/Yekaterinburg",
        vk_bot_token="token",
        vk_peer_id="123",
        vk_api_version="5.199",
        vk_users_file="vk_users.json",
        vk_commands_enabled=True,
        vk_group_id=None,
        console_log_level="INFO",
        file_log_level="WARNING",
        log_dir=str(project_root / "logs"),
        google_update_interval=60,
        ntp_update_interval=60,
        app_version="2.2.2",
    )


class FakeWorksheet:
    """Заглушка листа Google Sheets: отдает заранее заданную матрицу значений."""

    def __init__(self, values: list[list[str]], title: str = "Новое Дежуство ") -> None:
        self._values = values
        self.title = title
        self.updates: list[tuple[int, int, str]] = []

    def get_all_values(self) -> list[list[str]]:
        return [list(row) for row in self._values]

    def cell(self, row: int, col: int) -> SimpleNamespace:
        # Как в gspread: строки и колонки с единицы, у ячейки есть .value.
        values_row = self._values[row - 1] if row <= len(self._values) else []
        return SimpleNamespace(value=values_row[col - 1] if col <= len(values_row) else "")

    def update_cell(self, row: int, col: int, value: str) -> None:
        while len(self._values) < row:
            self._values.append([])
        values_row = self._values[row - 1]
        while len(values_row) < col:
            values_row.append("")
        values_row[col - 1] = value
        self.updates.append((row, col, value))


def duty_sheet_fixture() -> list[list[str]]:
    """Фрагмент реального листа 'Новое Дежуство ' (две недели, ПН-СБ)."""
    return [
        ["Столбец 1", "пн", "вт", "ср", "чт", "пт", "Время", "сб", "", "", "", "Луговский Кирилл Игоревич"],
        ["дата", "31.08", "01.09", "02.09", "03.09", "04.09", "", "05.09", "", "", "", "Ручейников Лев Антонович"],
        [
            "утро", "", "Ручейников Лев Антонович", "Снегирёв Платон Олегович", "Огонёк",
            "Янтарёв Марк Романович", "с 8:00 до 10:00", "Янтарёв Егор Львович",
            "с 8:00 до 16:00", "", "", "Сосновский Антон Юрьевич",
        ],
        [
            "вечер", "", "Луговский Кирилл Игоревич", "Зеленцов Матвей Павлович",
            "Луговский Кирилл Игоревич", "Дождев Степан Андреевич", "с 17:00 до 20:00",
            "Янтарёв Марк Романович", "", "", "", "мистер х",
        ],
        ["дата", "07.09", "08.09", "09.09", "10.09", "11.09", "", "12.09"],
        [
            "утро", "Буревестников Роман Сергеевич", "Ветровский Тихон Петрович",
            "Дождев Степан Андреевич", "Зеленцов Матвей Павлович",
            "Светловский Ян Евгеньевич", "с 8:00 до 10:00", "Леснов Филипп Андреевич",
            "с 8:00 до 16:00",
        ],
        [
            "вечер", "Янтарёв Егор Львович", "Буревестников Роман Сергеевич",
            "Ветровский Тихон Петрович", "Дождев Степан Андреевич",
            "Ручейников Лев Антонович", "с 17:00 до 20:00", "Светловский Ян Евгеньевич",
        ],
    ]
