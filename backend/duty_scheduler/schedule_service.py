from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import logging
import re
import socket
import threading
import time

import gspread
from google.oauth2.service_account import Credentials
import ntplib
import pytz

from .config import AppConfig


SATURDAY = 5
SUNDAY = 6
MIRA_SHEET_GID = 1388510572

# Отчество: последнее слово ФИО. Используется и здесь, и в vk_bot.
PATRONYMIC_PATTERN = re.compile(r"(?:ович|евич|ьевич|овна|евна|ична|инична)$", re.IGNORECASE)


class ScheduleService:
    def __init__(self, config: AppConfig, logger: logging.Logger) -> None:
        self.config = config
        self.logger = logger
        self.server_tz = pytz.timezone(config.server_timezone)
        self.cache_lock = threading.Lock()
        self.start_lock = threading.Lock()
        self.started = False
        self.data_cache = {
            "schedule": None,
            "mira_schedule": {},
            "last_update": 0,
            "error": None,
            "ntp_time": None,
            "ntp_last_sync": 0,
        }
        # SwapService (swaps.py) — подставляется в create_app; тут без импорта,
        # чтобы не было цикла: swaps.py сам зависит от этого модуля.
        self.swap_service = None

    def start(self) -> None:
        with self.start_lock:
            if self.started:
                return

            updater_thread = threading.Thread(target=self._background_updater, daemon=True)
            updater_thread.start()
            self.logger.info("Фоновый обновитель backend запущен")
            self.started = True

    def apply_config(self, config: AppConfig) -> None:
        """Подхватывает новый конфиг из настроек без перезапуска процесса."""
        self.config = config
        self.server_tz = pytz.timezone(config.server_timezone)

    def _background_updater(self) -> None:
        self.logger.info("Старт фонового обновителя расписания")
        self.update_ntp_time()
        self.update_google_sheets()

        last_google_update = time.time()
        last_ntp_update = time.time()

        while True:
            try:
                current_time = time.time()

                if current_time - last_google_update >= self.config.google_update_interval:
                    self.update_google_sheets()
                    last_google_update = current_time

                if current_time - last_ntp_update >= self.config.ntp_update_interval:
                    self.update_ntp_time()
                    last_ntp_update = current_time

                time.sleep(10)
            except Exception as exc:
                self.logger.error(f"Ошибка фонового обновителя: {exc}")
                time.sleep(10)

    def get_ntp_time(self) -> datetime:
        ntp_servers = [
            "time.google.com",
            "time.windows.com",
            "pool.ntp.org",
            "time.apple.com",
            "ntp1.stratum2.ru",
            "ntp2.stratum2.ru",
        ]

        for ntp_server in ntp_servers:
            try:
                self.logger.info(f"Попытка синхронизации с {ntp_server}...")
                client = ntplib.NTPClient()
                response = client.request(ntp_server, version=3, timeout=5)
                ntp_time = datetime.fromtimestamp(response.tx_time, tz=timezone.utc)
                ntp_time = ntp_time.astimezone(self.server_tz)

                self.logger.info(f"Время синхронизировано с {ntp_server}: {ntp_time.strftime('%H:%M:%S')}")
                self.logger.info(
                    f"Задержка: {response.delay:.3f} сек, Расхождение: {response.offset:.3f} сек"
                )
                return ntp_time
            except (ntplib.NTPException, socket.timeout, socket.gaierror, ConnectionRefusedError) as exc:
                self.logger.warning(f"Не удалось получить время с {ntp_server}: {exc}")
            except Exception as exc:
                self.logger.error(f"Ошибка при запросе к {ntp_server}: {exc}")

        self.logger.error("Не удалось синхронизироваться ни с одним NTP сервером")
        return datetime.now(self.server_tz)

    def update_ntp_time(self) -> None:
        try:
            ntp_time = self.get_ntp_time()
            with self.cache_lock:
                self.data_cache["ntp_time"] = ntp_time
                self.data_cache["ntp_last_sync"] = time.time()
            self.logger.info(f"NTP время обновлено: {ntp_time.strftime('%H:%M:%S')}")
        except Exception as exc:
            self.logger.error(f"Ошибка обновления NTP времени: {exc}")
            with self.cache_lock:
                self.data_cache["ntp_time"] = datetime.now(self.server_tz)
                self.data_cache["ntp_last_sync"] = time.time()

    def get_google_sheets_client(self):
        try:
            # Запись нужна подменам из VK-бота (см. swaps.py). Scope — только
            # таблицы: полный drive дал бы сервисному аккаунту доступ ко всему Drive.
            # Что именно можно менять, решает роль аккаунта в самой таблице.
            scope = ["https://www.googleapis.com/auth/spreadsheets"]
            credentials_path = self.config.project_root / self.config.credentials_file
            if not credentials_path.exists():
                self.logger.error(f"Файл учетных данных не найден: {credentials_path}")
                return None

            creds = Credentials.from_service_account_file(str(credentials_path), scopes=scope)
            return gspread.authorize(creds)
        except Exception as exc:
            self.logger.error(f"Ошибка при инициализации клиента Google Sheets: {exc}")
            return None

    @staticmethod
    def clean_name(name: str) -> str:
        if not name:
            return ""

        name = re.sub(r"\([^)]*\)", "", name)
        # Диапазон времени целиком: "с 8:00 до 16:00", "с 8:00-16:00", "с 17:00".
        name = re.sub(
            r"с\s*\d{1,2}:\d{2}(\s*(?:до|-|–|—)\s*\d{1,2}:\d{2})?",
            "",
            name,
            flags=re.IGNORECASE,
        )
        name = name.replace("<br>", ", ")
        name = re.sub(r"[\r\n]+", ", ", name)
        name = re.sub(r"\s+", " ", name).strip()
        name = re.sub(r"\s*,\s*", ", ", name)
        return name.strip(" ,")

    @staticmethod
    def is_date_cell(cell_value: str) -> bool:
        if not cell_value:
            return False

        cell_value = str(cell_value).strip()
        date_pattern_full = r"^\d{1,2}\.\d{1,2}\.(?:\d{2}|\d{4})$"
        date_pattern_short = r"^\d{1,2}\.\d{1,2}$"
        return bool(re.match(date_pattern_full, cell_value) or re.match(date_pattern_short, cell_value))

    @staticmethod
    def parse_date_cell(date_str: str, reference_date: date | None = None) -> date | None:
        date_str = str(date_str).strip()

        if re.match(r"^\d{1,2}\.\d{1,2}\.(?:\d{2}|\d{4})$", date_str):
            try:
                year_format = "%y" if len(date_str.rsplit(".", 1)[1]) == 2 else "%Y"
                return datetime.strptime(date_str, f"%d.%m.{year_format}").date()
            except ValueError:
                return None

        if not re.match(r"^\d{1,2}\.\d{1,2}$", date_str):
            return None

        # Год в таблице не указан: выбираем тот, при котором дата ближе всего
        # к текущей. Иначе неделя на стыке декабря и января разъезжается на год.
        reference = reference_date or date.today()
        day, month = (int(part) for part in date_str.split("."))
        candidates = []
        for year in (reference.year - 1, reference.year, reference.year + 1):
            try:
                candidates.append(date(year, month, day))
            except ValueError:
                continue

        if not candidates:
            return None
        return min(candidates, key=lambda candidate: abs((candidate - reference).days))

    @staticmethod
    def shorten_name(name: str) -> str:
        """Убирает отчества: на табло достаточно фамилии и имени.

        Отсекается только слово, похожее на отчество, и только начиная с
        третьего — иначе фамилия вида «Иванович» потерялась бы вместе с ним.
        """
        if not name:
            return ""

        chunks = []
        for chunk in name.split(","):
            words = chunk.split()
            if len(words) >= 3:
                words = [
                    word
                    for index, word in enumerate(words)
                    if index < 2 or not PATRONYMIC_PATTERN.search(word)
                ]
            shortened = " ".join(words)
            if shortened:
                chunks.append(shortened)

        return ", ".join(chunks)

    @classmethod
    def split_names(cls, value: str) -> list[str]:
        """Разбивает ячейку на отдельных людей.

        По запятой; если запятых нет — по отчествам; если и их нет — по парам
        слов при чётном количестве слов > 2 («Иванов Иван Петров Пётр» → двое).
        Эвристика ломается на одиночных фамилиях — учитывайте при правках.
        """
        normalized_name = cls.clean_name(value)
        if not normalized_name:
            return []

        if "," in normalized_name:
            return [part.strip() for part in normalized_name.split(",") if part.strip()]

        words = normalized_name.split()

        # ФИО с отчествами: "Иванов Иван Иванович Петров Петр Петрович" -> двое.
        groups: list[str] = []
        current: list[str] = []
        for word in words:
            current.append(word)
            if len(current) >= 2 and PATRONYMIC_PATTERN.search(word):
                groups.append(" ".join(current))
                current = []
        if groups and not current:
            return groups

        if len(words) > 2 and len(words) % 2 == 0:
            return [" ".join(words[index:index + 2]) for index in range(0, len(words), 2)]

        return [normalized_name]

    @staticmethod
    def person_key(name: str) -> str:
        """Ключ для сравнения людей: «фамилия имя» в нижнем регистре.

        В таблице полные ФИО, в vk_users.json — «Фамилия Имя»; сравниваем без
        отчества, чтобы оба формата указывали на одного человека.
        """
        return " ".join(re.sub(r"\s+", " ", str(name)).strip().casefold().split()[:2])

    @staticmethod
    def get_weekday_name(date_obj: date) -> str:
        weekdays = {
            0: "ПН",
            1: "ВТ",
            2: "СР",
            3: "ЧТ",
            4: "ПТ",
            5: "СБ",
            6: "ВС",
        }
        return weekdays[date_obj.weekday()]

    @staticmethod
    def _cell(row: list[str] | None, col_idx: int) -> str:
        if row is None or col_idx >= len(row):
            return ""
        return row[col_idx]

    @classmethod
    def _duty_row(cls, all_values: list[list[str]], row_idx: int, date_rows: set[int]) -> list[str] | None:
        # Строка дежурных существует, только если она не является следующей строкой дат.
        if row_idx >= len(all_values) or row_idx in date_rows:
            return None
        return all_values[row_idx]

    def parse_duty_sheet(self, worksheet) -> list[dict]:
        """Разбирает лист блочной структуры: строка дат, под ней 'утро' и 'вечер'.

        Колонки со временем и справочные колонки отсеиваются сами собой: в строке
        дат у них пусто, поэтому такая колонка просто не попадает в разбор.

        Кроме строк morning/evening у записи есть `slots` — по одному на
        дежурного, с номером строки и колонки его ячейки (с единицы, как в
        Google Sheets). По ним подмены пишут в таблицу; наружу в API они не
        уходят. shift = morning / evening, а в субботу — saturday для обоих.
        """
        all_values = worksheet.get_all_values()
        reference_date = self.get_current_datetime().date()

        if len(all_values) >= 2 and any(
            str(cell).strip().casefold() == "понедельник" for cell in all_values[0]
        ):
            return self._parse_weekly_duty_sheet(all_values, reference_date)

        if any(any(str(cell).strip().casefold() == "понедельник" for cell in row)
               for row in all_values[1:]):
            return self._parse_dated_weekly_sheet(all_values, reference_date)

        date_row_indexes = [
            row_idx
            for row_idx, row in enumerate(all_values)
            if any(self.is_date_cell(cell) for cell in row)
        ]
        date_rows = set(date_row_indexes)

        schedule: dict[date, dict] = {}
        for row_idx in date_row_indexes:
            morning_row = self._duty_row(all_values, row_idx + 1, date_rows)
            evening_row = self._duty_row(all_values, row_idx + 2, date_rows)

            for col_idx, cell_value in enumerate(all_values[row_idx]):
                if not self.is_date_cell(cell_value):
                    continue

                date_value = self.parse_date_cell(cell_value, reference_date)
                if not date_value:
                    continue

                morning = self.clean_name(self._cell(morning_row, col_idx))
                evening = self.clean_name(self._cell(evening_row, col_idx))
                is_weekend = date_value.weekday() >= SATURDAY
                # (смена, номер строки листа с единицы, дежурные из ячейки)
                cells = [
                    ("saturday" if is_weekend else "morning", row_idx + 2, morning),
                    ("saturday" if is_weekend else "evening", row_idx + 3, evening),
                ]

                if is_weekend:
                    # По субботам смена одна (с 8:00 до 16:00), но людей может быть
                    # двое — в таблице они разнесены по строкам 'утро' и 'вечер'.
                    names = [name for name in (morning, evening) if name]
                    morning, evening = "", ", ".join(names)

                record = schedule.setdefault(
                    date_value,
                    {
                        "date": date_value,
                        "morning": "",
                        "evening": "",
                        "date_str": cell_value.strip(),
                        "weekday": self.get_weekday_name(date_value),
                        "slots": [],
                    },
                )
                # Дубль даты дозаполняет только пустые поля — ячейки берём оттуда же.
                fill_morning = not record["morning"] and bool(morning)
                fill_evening = not record["evening"] and bool(evening)
                record["morning"] = record["morning"] or morning
                record["evening"] = record["evening"] or evening

                for shift, sheet_row, value in cells:
                    field = "morning" if shift == "morning" else "evening"
                    if not (fill_morning if field == "morning" else fill_evening):
                        continue
                    for name in self.split_names(value):
                        record["slots"].append(
                            {"shift": shift, "name": name, "row": sheet_row, "col": col_idx + 1}
                        )

        parsed = [schedule[date_key] for date_key in sorted(schedule)]
        self.logger.info(f"Разобран лист '{worksheet.title}': {len(parsed)} дат")
        return parsed

    def _parse_dated_weekly_sheet(self, rows: list[list[str]], reference_date: date) -> list[dict]:
        """Разбирает датированные недели с субботой в блоке или отдельным списком."""
        weekdays = {"понедельник": 0, "вторник": 1, "среда": 2, "четверг": 3, "пятница": 4}
        shifts = {"утро": "morning", "день": "day", "вечер": "evening"}
        headers = [i for i, row in enumerate(rows) if any(
            str(cell).strip().casefold() == "понедельник" for cell in row)]
        schedule = {}
        saturday_columns = None
        inline_saturdays = False
        for header_index in headers:
            header = rows[header_index]
            if header_index + 1 >= len(rows):
                raise ValueError("Не найдены подразделения в блоке недели")
            group_row = rows[header_index + 1]
            dates_row = rows[header_index - 1] if header_index else []
            saturday_col = next((i for i, cell in enumerate(header)
                                 if str(cell).split("(", 1)[0].strip().casefold() == "суббота"), None)
            saturday_date = None
            if saturday_col is not None and saturday_col > 0:
                saturday_groups = {
                    str(value).strip().upper(): col for col, value in enumerate(group_row)
                    if col >= saturday_col and str(value).strip().upper() in ("РТФ", "ИНЭУ")}
                saturday_date = self.parse_date_cell(self._cell(dates_row, saturday_col), reference_date)
                if saturday_date is None:
                    saturday_columns = (saturday_col - 1, saturday_groups)

            columns = {}
            current_weekday = None
            for col, cell in enumerate(header):
                label = str(cell).strip().casefold()
                if label in weekdays:
                    current_weekday = weekdays[label]
                    columns[current_weekday] = {"date": self.parse_date_cell(self._cell(dates_row, col), reference_date),
                                                "groups": {}}
                elif col == saturday_col:
                    current_weekday = None
                group = str(self._cell(group_row, col)).strip().upper()
                if current_weekday is not None and group in ("РТФ", "ИНЭУ"):
                    columns[current_weekday]["groups"][group] = col

            # Пустые шаблоны недель ниже заполненных блоков не задают расписание.
            if not any(item["date"] for item in columns.values()):
                continue
            if (set(columns) != set(range(5)) or any(
                not item["date"] or item["date"].weekday() != weekday
                or set(item["groups"]) != {"РТФ", "ИНЭУ"}
                for weekday, item in columns.items())):
                raise ValueError("Не удалось распознать даты или подразделения недели")

            next_header = next((i for i in headers if i > header_index), len(rows))
            shift_rows = {}
            for row_index in range(header_index + 2, next_header):
                label = str(self._cell(rows[row_index], 0)).strip().casefold()
                for prefix, shift in shifts.items():
                    if label.startswith(prefix):
                        shift_rows[shift] = row_index
            if set(shift_rows) != set(shifts.values()):
                raise ValueError("Не удалось распознать смены недели")
            for item in columns.values():
                duty_date = item["date"]
                if duty_date in schedule:
                    raise ValueError(f"Дата {duty_date} повторяется в блоках недель")
                record = {"date": duty_date, "date_str": duty_date.strftime("%d.%m"),
                          "weekday": self.get_weekday_name(duty_date), "groups": {}, "slots": []}
                for group, col in item["groups"].items():
                    record["groups"][group] = {}
                    for shift, row_index in shift_rows.items():
                        value = self.clean_name(self._cell(rows[row_index], col))
                        value = "" if value in ("-", "—") else value
                        record["groups"][group][shift] = value
                        for name in self.split_names(value):
                            # Будничные подмены по-прежнему действуют только локально на одну дату.
                            record["slots"].append({"shift": shift, "name": name, "row": row_index + 1,
                                                    "col": col + 1, "group": group, "recurring": True})
                for shift in shifts.values():
                    record[shift] = ", ".join(group[shift] for group in record["groups"].values() if group[shift])
                schedule[duty_date] = record

            if saturday_date is not None:
                if saturday_date.weekday() != SATURDAY or set(saturday_groups) != {"РТФ", "ИНЭУ"}:
                    raise ValueError(f"Не удалось распознать субботу {saturday_date}")
                row_index = shift_rows["morning"]
                schedule[saturday_date] = self._saturday_record(saturday_date, rows[row_index], row_index, saturday_groups)
                inline_saturdays = True

        if not schedule or (not inline_saturdays and
                            (saturday_columns is None or set(saturday_columns[1]) != {"РТФ", "ИНЭУ"})):
            raise ValueError("Не удалось распознать датированные недели и субботы")
        if saturday_columns is not None and set(saturday_columns[1]) == {"РТФ", "ИНЭУ"}:
            date_col, groups = saturday_columns
            for row_index, row in enumerate(rows):
                duty_date = self.parse_date_cell(self._cell(row, date_col), reference_date)
                if duty_date and duty_date.weekday() == SATURDAY and duty_date not in schedule:
                    schedule[duty_date] = self._saturday_record(duty_date, row, row_index, groups)
        return [schedule[key] for key in sorted(schedule)]

    def _saturday_record(self, duty_date: date, row: list[str], row_index: int, columns: dict[str, int]) -> dict:
        groups = {}
        slots = []
        for group, col in columns.items():
            names = self.clean_name(self._cell(row, col))
            names = "" if names in ("-", "—", "–") else names
            groups[group] = {"evening": names}
            slots.extend({"shift": "saturday", "name": name, "row": row_index + 1, "col": col + 1, "group": group}
                         for name in self.split_names(names))
        return {
            "date": duty_date, "date_str": duty_date.strftime("%d.%m"), "weekday": self.get_weekday_name(duty_date),
            "groups": groups, "slots": slots, "morning": "", "day": "",
            "evening": ", ".join(values["evening"] for values in groups.values() if values["evening"]),
        }

    def _parse_weekly_duty_sheet(self, rows: list[list[str]], reference_date: date) -> list[dict]:
        """Разбирает повторяющиеся будни и отдельно перечисленные субботы."""
        weekdays = {"понедельник": 0, "вторник": 1, "среда": 2, "четверг": 3, "пятница": 4}
        shifts = {"утро": "morning", "день": "day", "вечер": "evening"}
        columns: dict[int, dict[str, int]] = {}
        current_weekday = None
        for col, heading in enumerate(rows[0]):
            heading = str(heading).strip().casefold()
            if heading in weekdays:
                current_weekday = weekdays[heading]
            elif heading == "суббота":
                current_weekday = None
            group = str(self._cell(rows[1], col)).strip().upper()
            if current_weekday is not None and group in ("РТФ", "ИНЭУ"):
                columns.setdefault(current_weekday, {})[group] = col

        shift_rows = {}
        for index, row in enumerate(rows[2:], start=2):
            label = str(self._cell(row, 0)).strip().casefold()
            for prefix, shift in shifts.items():
                if label.startswith(prefix):
                    shift_rows[shift] = index

        if (set(columns) != set(range(5)) or any(set(groups) != {"РТФ", "ИНЭУ"} for groups in columns.values())
                or set(shift_rows) != set(shifts.values())):
            raise ValueError("Не удалось распознать будние дни и смены листа дежурств")

        week_start = reference_date - timedelta(days=reference_date.weekday())
        if reference_date.weekday() == SUNDAY:
            week_start += timedelta(weeks=1)
        schedule = {}
        for week in range(2):
            for weekday, groups in columns.items():
                duty_date = week_start + timedelta(weeks=week, days=weekday)
                record = {"date": duty_date, "date_str": duty_date.strftime("%d.%m"),
                          "weekday": self.get_weekday_name(duty_date), "groups": {}, "slots": []}
                for group, col in groups.items():
                    record["groups"][group] = {}
                    for shift, row_index in shift_rows.items():
                        value = self.clean_name(self._cell(rows[row_index], col))
                        record["groups"][group][shift] = "" if value in ("-", "—") else value
                        for name in self.split_names(record["groups"][group][shift]):
                            record["slots"].append({"shift": shift, "name": name, "row": row_index + 1,
                                                    "col": col + 1, "group": group, "recurring": True})
                for shift in shifts.values():
                    record[shift] = ", ".join(group[shift] for group in record["groups"].values() if group[shift])
                schedule[duty_date] = record

        saturday_col = next((i for i, value in enumerate(rows[0]) if str(value).strip().casefold() == "суббота"), None)
        if saturday_col is None or saturday_col == 0:
            raise ValueError("Не удалось распознать субботние дежурства")
        if saturday_col is not None and saturday_col > 0:
            groups = {str(value).strip().upper(): i for i, value in enumerate(rows[1])
                      if i >= saturday_col and str(value).strip().upper() in ("РТФ", "ИНЭУ")}
            if set(groups) != {"РТФ", "ИНЭУ"}:
                raise ValueError("Не удалось распознать подразделения субботних дежурств")
            for row_index, row in enumerate(rows[2:], start=3):
                raw_date = self._cell(row, saturday_col - 1)
                duty_date = self.parse_date_cell(raw_date, reference_date) if self.is_date_cell(raw_date) else None
                if not duty_date or duty_date.weekday() != SATURDAY:
                    continue
                values = {group: {"evening": self.clean_name(self._cell(row, col))} for group, col in groups.items()}
                slots = [{"shift": "saturday", "name": name, "row": row_index, "col": groups[group],
                          "group": group} for group, value in values.items()
                         for name in self.split_names(value["evening"])]
                for slot in slots:
                    slot["col"] += 1
                schedule[duty_date] = {"date": duty_date, "date_str": str(raw_date).strip(),
                    "weekday": self.get_weekday_name(duty_date), "groups": values, "slots": slots,
                    "morning": "", "day": "", "evening": ", ".join(
                        value["evening"] for value in values.values() if value["evening"])}
        return [schedule[key] for key in sorted(schedule)]

    def parse_mira_schedule(self, rows: list[list[str]], reference_date: date) -> dict[date, str]:
        """Разбирает одну смену в день из недельных блоков и прежнего формата."""
        schedule = {}
        for index, row in enumerate(rows):
            if (index + 3 < len(rows) and
                    any(cell.strip().casefold() == "понедельник" for cell in rows[index + 1])):
                for col, raw_date in enumerate(row):
                    if self._cell(rows[index + 2], col).strip().casefold() != "ртф":
                        continue
                    duty_date = self.parse_date_cell(raw_date, reference_date)
                    names = self.clean_name(self._cell(rows[index + 3], col))
                    if duty_date and duty_date.weekday() <= SATURDAY and names and names not in ("-", "—", "–"):
                        schedule[duty_date] = names
                continue
            if self._cell(row, 0).strip().casefold() == "дата" and index + 1 < len(rows):
                for col in range(1, 6):
                    duty_date = self.parse_date_cell(self._cell(row, col), reference_date)
                    if duty_date and duty_date.weekday() == col - 1:
                        names = self.clean_name(self._cell(rows[index + 1], col))
                        if names and names not in ("-", "—", "–"):
                            schedule[duty_date] = names
            duty_date = self.parse_date_cell(self._cell(row, 8), reference_date)
            if duty_date and duty_date.weekday() == SATURDAY:
                names = self.clean_name(self._cell(row, 9))
                if names and names not in ("-", "—", "–"):
                    schedule[duty_date] = names
        return schedule

    def get_mira_duty(self, target_date: date) -> str:
        with self.cache_lock:
            return self.data_cache["mira_schedule"].get(target_date, "")

    def open_duty_worksheet(self, sheet):
        gid = self.config.duty_sheet_gid
        if gid is not None:
            try:
                return sheet.get_worksheet_by_id(gid)
            except Exception as exc:
                self.logger.warning(f"Лист дежурств с gid={gid} не найден ({exc}), ищу по имени")

        target_title = self.config.duty_sheet_name.strip().casefold()
        for worksheet in sheet.worksheets():
            if worksheet.title.strip().casefold() == target_title:
                return worksheet

        raise ValueError(
            f"Лист дежурств не найден: gid={gid}, имя={self.config.duty_sheet_name!r}"
        )

    def open_worksheet(self):
        """Лист дежурств по текущему конфигу. Бросает исключение, если не вышло."""
        if not self.config.google_sheet_url:
            raise ValueError("Не задана ссылка на Google-таблицу")
        client = self.get_google_sheets_client()
        if not client:
            raise ValueError("Не удалось инициализировать клиент Google Sheets")
        return self.open_duty_worksheet(client.open_by_url(self.config.google_sheet_url))

    def update_google_sheets(self) -> None:
        if not self.config.google_sheet_url:
            message = "Не задана ссылка на Google-таблицу — укажите её в настройках"
            with self.cache_lock:
                self.data_cache["error"] = message
            self.logger.error(message)
            return

        try:
            self.logger.info("Обновление данных из Google Sheets...")
            client = self.get_google_sheets_client()
            if not client:
                with self.cache_lock:
                    self.data_cache["error"] = "Не удалось инициализировать клиент Google Sheets"
                return

            sheet = client.open_by_url(self.config.google_sheet_url)
            try:
                mira_sheet = sheet.get_worksheet_by_id(MIRA_SHEET_GID)
                mira_schedule = self.parse_mira_schedule(mira_sheet.get_all_values(), self.get_current_datetime().date())
                with self.cache_lock:
                    self.data_cache["mira_schedule"] = mira_schedule
            except Exception as exc:
                self.logger.warning(f"Не удалось обновить дежурства на Мира, 32: {exc}")

            worksheet = self.open_duty_worksheet(sheet)
            schedule = self.parse_duty_sheet(worksheet)

            if not schedule:
                raise ValueError(f"В листе '{worksheet.title}' не найдено ни одной даты")

            if self.swap_service is not None:
                # Подмены, которые таблица ещё не подтвердила, накладываются
                # поверх свежих данных — иначе синхронизация вернула бы прежнего.
                # Сбой подмен не должен останавливать обновление табло.
                try:
                    schedule = self.swap_service.reconcile(schedule, worksheet)
                except Exception as exc:
                    self.logger.error(f"Ошибка сверки подмен, показываю таблицу как есть: {exc}")

            with self.cache_lock:
                self.data_cache["schedule"] = schedule
                self.data_cache["last_update"] = time.time()
                self.data_cache["error"] = None

            self.logger.info(f"Данные успешно обновлены. Всего записей: {len(schedule)}")

        except Exception as exc:
            error_message = f"Ошибка при обновлении данных: {exc}"
            with self.cache_lock:
                self.data_cache["error"] = error_message
            self.logger.error(error_message)

    def get_current_datetime(self) -> datetime:
        with self.cache_lock:
            ntp_time = self.data_cache.get("ntp_time")
            ntp_last_sync = self.data_cache.get("ntp_last_sync", 0)

        if ntp_time:
            elapsed_seconds = max(0, time.time() - ntp_last_sync)
            return (ntp_time + timedelta(seconds=elapsed_seconds)).astimezone(self.server_tz)
        return datetime.now(self.server_tz)

    def get_schedule_snapshot(self) -> list[dict]:
        with self.cache_lock:
            schedule = self.data_cache.get("schedule") or []
        return [duty.copy() for duty in schedule]

    def replace_schedule(self, transform) -> None:
        """Пересобирает закэшированное расписание функцией transform под локом.

        Нужна, чтобы подмена сразу была видна на табло и в боте, не дожидаясь
        следующего чтения таблицы. Время обновления и ошибку не трогает.
        """
        with self.cache_lock:
            schedule = self.data_cache.get("schedule")
            if schedule:
                self.data_cache["schedule"] = transform(schedule)

    def get_schedule_entry_by_date(self, target_date: date) -> dict | None:
        for duty in self.get_schedule_snapshot():
            if duty.get("date") == target_date:
                return duty
        return None

    def get_today_duty(self, schedule_data: list[dict]) -> dict | None:
        today = self.get_current_datetime().date()
        for duty in schedule_data:
            if duty["date"] == today:
                return duty
        return None

    def get_two_work_weeks(self, schedule_data: list[dict]) -> list[list[dict]]:
        today = self.get_current_datetime().date()
        current_week_start = today - timedelta(days=today.weekday())
        if today.weekday() == 6:
            current_week_start = today + timedelta(days=1)

        all_work_days = []
        for week_offset in range(2):
            week_start = current_week_start + timedelta(weeks=week_offset)
            for day_offset in range(6):
                all_work_days.append(week_start + timedelta(days=day_offset))

        schedule_dict = {duty["date"]: duty for duty in schedule_data}
        display_weeks = []
        current_week_data = []

        for work_date in all_work_days:
            duty = schedule_dict.get(work_date)
            display_duty = duty.copy() if duty else {
                "date": work_date,
                "morning": "",
                "evening": "",
                "date_str": work_date.strftime("%d.%m.%Y"),
                "weekday": self.get_weekday_name(work_date),
            }

            current_week_data.append(display_duty)
            if len(current_week_data) == 6:
                display_weeks.append(current_week_data)
                current_week_data = []

        if current_week_data:
            display_weeks.append(current_week_data)

        return display_weeks

    def get_display_weeks(self) -> list[list[dict]]:
        """Две рабочие недели из кэша — то же окно, что уходит на табло."""
        return self.get_two_work_weeks(self.get_schedule_snapshot())

    def build_api_payload(self) -> dict:
        with self.cache_lock:
            schedule = self.data_cache.get("schedule") or []
            error = self.data_cache.get("error")
            last_update = self.data_cache.get("last_update", 0)

        today_duty = self.get_today_duty(schedule)
        weeks = self.get_two_work_weeks(schedule)

        weeks_json = []
        for week in weeks:
            week_json = []
            for duty in week:
                item = {
                        "date": duty["date"].strftime("%Y-%m-%d"),
                        "morning": self.shorten_name(duty.get("morning", "")),
                        "evening": self.shorten_name(duty.get("evening", "")),
                        "date_str": duty["date"].strftime("%d.%m"),
                        "weekday": duty["weekday"],
                    }
                if "groups" in duty:
                    item["groups"] = {
                        group: {shift: self.shorten_name(values.get(shift, ""))
                                for shift in ("morning", "evening")}
                        for group, values in duty["groups"].items()
                    }
                week_json.append(item)
            weeks_json.append(week_json)

        current_dt = self.get_current_datetime()
        return {
            "today": current_dt.date().strftime("%Y-%m-%d"),
            "today_duty": {
                "morning": self.shorten_name(today_duty.get("morning", "")) if today_duty else "",
                "evening": self.shorten_name(today_duty.get("evening", "")) if today_duty else "",
                "date": today_duty["date"].strftime("%Y-%m-%d") if today_duty else "",
            } if today_duty else None,
            "weeks": weeks_json,
            "error": error,
            "server_time": current_dt.isoformat(),
            "last_updated": last_update,
        }

    def build_health_payload(self) -> dict:
        with self.cache_lock:
            return {
                "status": "healthy",
                "ntp_synced": self.data_cache.get("ntp_time") is not None,
                "data_loaded": self.data_cache.get("schedule") is not None,
                "last_data_update": self.data_cache.get("last_update", 0),
                "last_ntp_sync": self.data_cache.get("ntp_last_sync", 0),
                "timestamp": time.time(),
            }
