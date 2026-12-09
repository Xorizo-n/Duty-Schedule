import argparse

from duty_scheduler import create_app, get_config, start_background_workers


def main() -> None:
    parser = argparse.ArgumentParser(description="Запуск табло дежурств")
    parser.add_argument("--demo", action="store_true", help="показать вымышленное расписание")
    args = parser.parse_args()
    app = create_app(demo=args.demo)
    if args.demo:
        print("Демо-режим. Откройте http://127.0.0.1:5000")
        app.run(debug=False, host="127.0.0.1", port=5000, load_dotenv=False)
        return

    config = get_config(app)
    print("=" * 60)
    print("Запуск Duty Schedule App")
    print("=" * 60)
    print(f"Часовой пояс сервера: {config.server_timezone}")
    sheet_url = config.google_sheet_url
    print(f"Google Sheet URL: {sheet_url[:50] + '...' if sheet_url else 'не задан, укажите в /settings'}")
    print(f"VK уведомления: {'включены' if config.vk_bot_token and config.vk_peer_id else 'отключены'}")
    print(f"Версия: {config.app_version}")
    print("=" * 60)

    start_background_workers(app)
    app.run(debug=False, host="0.0.0.0", port=5000)


if __name__ == "__main__":
    main()
else:
    app = create_app()
