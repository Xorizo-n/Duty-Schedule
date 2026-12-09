import threading

from dotenv import load_dotenv
from flask import Flask

from .api import api_bp
from .config import PROJECT_ROOT, AppConfig, load_config
from .demo import DemoScheduleService
from .views import views_bp
from .logging_utils import setup_logging
from .runtime import apply_runtime_config
from .schedule_service import ScheduleService
from .settings_api import settings_api_bp
from .settings_store import SettingsStore, default_settings_path
from .swaps import SwapService, swaps_path_for
from .vk_bot import VkNotifier


_worker_lock = threading.Lock()
_workers_started = False


def create_app(*, demo: bool = False) -> Flask:
    settings_store = None
    if not demo:
        load_dotenv()
        # Настройки из файла перекрывают окружение, поэтому читаем их до конфига.
        settings_store = SettingsStore(default_settings_path(PROJECT_ROOT))
    config = load_config(settings_store.overrides() if settings_store is not None else None, demo=demo)

    app = Flask(
        __name__,
        template_folder=str(config.frontend_dir / "templates"),
        static_folder=str(config.frontend_dir / "static"),
    )
    app.config.update(APP_VERSION=config.app_version, DEMO_MODE=demo)
    app.extensions["config"] = config
    app.register_blueprint(api_bp)
    app.register_blueprint(views_bp)
    if settings_store is None:
        app.extensions["schedule_service"] = DemoScheduleService(config, app.logger)
        return app

    logger = setup_logging(config)
    settings_store.logger = logger
    app.secret_key = settings_store.secret_key()
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")

    schedule_service = ScheduleService(config, logger)
    swap_service = SwapService(config, logger, schedule_service, swaps_path_for(settings_store.path))
    schedule_service.swap_service = swap_service
    vk_notifier = VkNotifier(config, logger, schedule_service, swap_service)

    app.extensions["logger"] = logger
    app.extensions["schedule_service"] = schedule_service
    app.extensions["vk_notifier"] = vk_notifier
    app.extensions["swap_service"] = swap_service
    app.extensions["settings_store"] = settings_store

    app.register_blueprint(settings_api_bp)
    return app


def start_background_workers(app: Flask) -> None:
    global _workers_started
    if app.config["DEMO_MODE"]:
        return


    with _worker_lock:
        if _workers_started:
            return

        schedule_service: ScheduleService = app.extensions["schedule_service"]
        vk_notifier: VkNotifier = app.extensions["vk_notifier"]
        schedule_service.start()
        vk_notifier.start()
        _workers_started = True


def get_config(app: Flask) -> AppConfig:
    return app.extensions["config"]


__all__ = [
    "AppConfig",
    "apply_runtime_config",
    "create_app",
    "get_config",
    "start_background_workers",
]
