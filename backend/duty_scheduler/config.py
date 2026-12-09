from dataclasses import dataclass
from pathlib import Path
import os

@dataclass(frozen=True)
class AppConfig:
    project_root: Path
    frontend_dir: Path
    google_sheet_url: str
    credentials_file: str
    duty_sheet_gid: int | None
    duty_sheet_name: str
    server_timezone: str
    vk_bot_token: str | None
    vk_peer_id: str | None
    vk_api_version: str
    vk_users_file: str
    vk_commands_enabled: bool
    vk_group_id: int | None
    console_log_level: str
    file_log_level: str
    log_dir: str
    google_update_interval: int
    ntp_update_interval: int
    app_version: str
    # Только для локальной разработки: False — подмены не объявляются в беседе.
    vk_swap_announce: bool = True


# config.py -> duty_scheduler -> backend -> корень проекта
PROJECT_ROOT = Path(__file__).resolve().parents[2]

DEFAULT_DUTY_SHEET_GID = 649853413
DEFAULT_DUTY_SHEET_NAME = "Дежурства НВК"
TRUE_VALUES = {"1", "true", "yes", "on", "да"}


def _load_bool(raw_value: str | None, default: bool) -> bool:
    if raw_value is None or not raw_value.strip():
        return default
    return raw_value.strip().casefold() in TRUE_VALUES


def _load_optional_int(name: str, raw_value: str | None) -> int | None:
    if raw_value is None or not raw_value.strip():
        return None
    try:
        return int(raw_value.strip())
    except ValueError:
        raise ValueError(f"{name} должен быть числом, получено: {raw_value!r}")


def _load_duty_sheet_gid(raw_gid: str | None) -> int | None:
    if raw_gid is None:
        return DEFAULT_DUTY_SHEET_GID
    raw_gid = raw_gid.strip()
    if not raw_gid:
        return None
    try:
        return int(raw_gid)
    except ValueError:
        raise ValueError(f"DUTY_SHEET_GID должен быть числом, получено: {raw_gid!r}")


def load_config(overrides: dict | None = None, *, demo: bool = False) -> AppConfig:
    """Конфиг из окружения, поверх которого ложатся настройки из `/settings`.

    Окружение остаётся источником дефолтов, но перекрывается для каждого ключа,
    который реально задан в файле настроек, — см. `settings_store`.

    Пустой `GOOGLE_SHEET_URL` больше не роняет запуск: без него приложение
    должно подняться хотя бы для того, чтобы ссылку можно было ввести
    в настройках. Отсутствие ссылки превращается в ошибку обновления данных.
    """
    env = {} if demo else os.environ
    overrides = {} if demo else (overrides or {})
    project_root = PROJECT_ROOT

    values = {
        "google_sheet_url": env.get("GOOGLE_SHEET_URL", ""),
        "duty_sheet_gid": _load_duty_sheet_gid(env.get("DUTY_SHEET_GID")),
        "duty_sheet_name": env.get("DUTY_SHEET_NAME", DEFAULT_DUTY_SHEET_NAME),
        "server_timezone": env.get("SERVER_TIMEZONE", "Asia/Yekaterinburg"),
        "vk_bot_token": env.get("VK_BOT_TOKEN"),
        "vk_peer_id": env.get("VK_PEER_ID"),
        "vk_api_version": env.get("VK_API_VERSION", "5.199"),
        "vk_commands_enabled": _load_bool(env.get("VK_COMMANDS_ENABLED"), not demo),
        "vk_group_id": _load_optional_int("VK_GROUP_ID", env.get("VK_GROUP_ID")),
        "console_log_level": env.get("CONSOLE_LOG_LEVEL", "INFO").upper(),
        "file_log_level": env.get("FILE_LOG_LEVEL", "WARNING").upper(),
        "google_update_interval": int(env.get("GOOGLE_UPDATE_INTERVAL", "60")),
        "ntp_update_interval": int(env.get("NTP_UPDATE_INTERVAL", "60")),
    }
    values.update({key: value for key, value in overrides.items() if key in values})

    return AppConfig(
        project_root=project_root,
        frontend_dir=Path(env.get("FRONTEND_DIR") or project_root / "frontend"),
        credentials_file=env.get("GOOGLE_CREDENTIALS_FILE", "credentials.json"),
        vk_users_file=env.get("VK_USERS_FILE", "vk_users.json"),
        log_dir=env.get("LOG_DIR", "/app/logs"),
        app_version="2.11.13",
        # Намеренно вне `values`: в настройках его нет, а в docker-compose он не
        # передаётся — на сервере объявления о подменах всегда включены.
        vk_swap_announce=_load_bool(env.get("VK_SWAP_ANNOUNCE"), not demo),
        **values,
    )
