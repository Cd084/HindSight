import datetime as dt
import os
import tempfile
import unittest

from hindsight.config import Config
from hindsight.engine import Pick, _summary
from hindsight.plex import Item
from hindsight.schedule import describe, next_run, parse_days


class ScheduleTests(unittest.TestCase):
    MON = dt.datetime(2026, 11, 30, 10, 0)  # a Monday

    def test_parse_days(self):
        self.assertEqual(parse_days("daily"), list(range(7)))
        self.assertEqual(parse_days("weekends"), [5, 6])
        self.assertEqual(parse_days("Sunday"), [6])
        self.assertEqual(parse_days("thu, mon"), [0, 3])
        with self.assertRaises(ValueError):
            parse_days("funday")

    def test_next_run_weekly(self):
        self.assertEqual(self.MON.weekday(), 0)
        self.assertEqual(next_run(self.MON, "03:00", "sun"), dt.datetime(2026, 12, 6, 3, 0))
        self.assertEqual(next_run(self.MON, "11:00", "mon"), dt.datetime(2026, 11, 30, 11, 0))  # later today
        self.assertEqual(next_run(self.MON, "09:00", "mon"), dt.datetime(2026, 12, 7, 9, 0))  # passed: next week
        self.assertEqual(next_run(self.MON, "03:00", "daily"), dt.datetime(2026, 12, 1, 3, 0))
        self.assertIsNone(next_run(self.MON, "", "daily"))

    def test_describe(self):
        self.assertEqual(describe("03:00", "daily"), "every night")
        self.assertEqual(describe("03:00", "sun"), "every Sunday")
        self.assertEqual(describe("03:00", "mon,thu"), "every Monday and Thursday")
        self.assertEqual(describe("03:00", "mon,wed,fri"), "every Monday, Wednesday and Friday")
        self.assertEqual(describe("", "daily"), "from time to time")

    def test_playlist_text_follows_schedule(self):
        it = Item("1", "movie", "Arrival")
        text = _summary("6 December 2026", [Pick(it, "Fits the sci-fi in your watch history.")],
                        "watch", refresh="every Sunday")
        self.assertIn("replaced with fresh picks every Sunday.", text)
        self.assertNotIn("every night", text.lower())


class SettingsApiTests(unittest.TestCase):
    def test_save_and_read_settings(self):
        from hindsight.web import create_app
        with tempfile.TemporaryDirectory() as d:
            # Missing Plex/Tautulli settings: no background threads are started.
            cfg = Config(plex_url="", plex_token="", data_dir=d, run_at="03:00", run_days="daily",
                         ollama_model="qwen3.5:9b", ollama_url="http://127.0.0.1:9")
            app = create_app(cfg)
            c = app.test_client()
            self.assertEqual(c.get("/api/settings").json["describe"], "every night")
            r = c.post("/api/settings", json={"run_at": "02:30", "run_days": "sun", "model": "qwen3.8:27b"})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json["describe"], "every Sunday")
            s = c.get("/api/settings").json
            self.assertEqual((s["run_at"], s["run_days"], s["model"]), ("02:30", "sun", "qwen3.8:27b"))
            self.assertEqual(c.get("/api/status").json["model"], "qwen3.8:27b")
            self.assertEqual(c.post("/api/settings", json={"run_at": "25:00", "run_days": "sun",
                                                           "model": "x"}).status_code, 400)
            runner = app.config["runner"]
            rc = runner.run_config()
            self.assertEqual((rc.ollama_model, rc.refresh_text), ("qwen3.8:27b", "every Sunday"))
            self.assertTrue(os.path.exists(os.path.join(d, "state.json")))


if __name__ == "__main__":
    unittest.main()
