from datetime import datetime
import os
import unittest
from unittest.mock import patch

from duty_scheduler import create_app, start_background_workers
from duty_scheduler.demo import DemoScheduleService


class DemoTestCase(unittest.TestCase):
    def test_demo_ignores_working_settings_and_disables_network_workers(self) -> None:
        with (
            patch.dict(os.environ, {"DUTY_SHEET_GID": "не число", "VK_BOT_TOKEN": "рабочий токен"}),
            patch("duty_scheduler.load_dotenv") as load_env,
            patch("duty_scheduler.SettingsStore") as settings_store,
            patch("duty_scheduler.setup_logging") as setup_logging,
            patch("duty_scheduler.ScheduleService.start") as schedule_start,
            patch("duty_scheduler.VkNotifier") as vk_notifier,
        ):
            app = create_app(demo=True)
            start_background_workers(app)
            client = app.test_client()

            self.assertIn("Демо-режим", client.get("/").get_data(as_text=True))
            self.assertNotIn('href="/settings"', client.get("/").get_data(as_text=True))
            self.assertTrue(client.get("/health").get_json()["data_loaded"])
            self.assertEqual(client.get("/settings").status_code, 404)
            self.assertEqual(client.post("/api/settings/password", json={}).status_code, 404)
            for dependency in (load_env, settings_store, setup_logging, schedule_start, vk_notifier):
                dependency.assert_not_called()

    def test_demo_populates_two_weeks_and_rolls_over_on_sunday(self) -> None:
        with patch.object(DemoScheduleService, "get_current_datetime") as clock:
            clock.return_value = datetime.fromisoformat("2026-12-12T10:00:00+05:00")
            client = create_app(demo=True).test_client()

            saturday = client.get("/api/data").get_json()["data"]
            self.assertEqual(saturday["today_duty"]["date"], "2026-12-12")
            self.assertEqual([len(week) for week in saturday["weeks"]], [6, 6])
            self.assertGreater(saturday["last_updated"], 0)
            self.assertIsNone(saturday["error"])
            for week in saturday["weeks"]:
                for duty in week:
                    self.assertEqual(set(duty["groups"]), {"РТФ", "ИНЭУ"})
                    for shifts in duty["groups"].values():
                        self.assertTrue(shifts["evening"])
                        self.assertEqual(bool(shifts["morning"]), duty["weekday"] != "СБ")

            clock.return_value = datetime.fromisoformat("2026-12-13T10:00:00+05:00")
            sunday = client.get("/api/data").get_json()["data"]
            self.assertIsNone(sunday["today_duty"])
            self.assertEqual(sunday["weeks"][0][0]["date"], "2026-12-14")
            self.assertTrue(sunday["weeks"][1][-1]["evening"])
