import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from google.genai import errors, types

from yt_tier1_engine.db import initialize_database
from yt_tier1_engine.gemini_models import generate_content_with_fallback
from yt_tier1_engine.usage import set_daily_limit, usage_summary


class UsageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "db.sqlite"
        initialize_database(self.path)
        self.client = Mock()
        self.generate = self.client.models.generate_content
        self.success = SimpleNamespace(
            usage_metadata=SimpleNamespace(prompt_token_count=75, total_token_count=100),
        )
        self.generate.return_value = self.success
        self.error = errors.APIError(503, {"error": {"status": "UNAVAILABLE"}})

    def call(self):
        return generate_content_with_fallback(
            self.client, model_chain=("one", "two"), task="script body", contents="secret prompt",
            config=types.GenerateContentConfig(), database_path=self.path, video_id=7,
        )

    @patch("yt_tier1_engine.gemini_models.time.sleep")
    def test_supervised_skips_failed_endpoint_and_logs_only_categories(self, sleep):
        from yt_tier1_engine import team
        self.generate.side_effect = [self.error, self.success, self.success]
        with team.supervise(self.path):
            self.call()
            self.call()
        self.assertEqual([c.kwargs["model"] for c in self.generate.call_args_list], ["one","two","two"])
        summary = usage_summary(self.path)
        self.assertEqual(summary["failures"], [
            {"model":"one", "reason":"Service unavailable (503)", "attempts":1}])
        self.assertEqual(summary["today"]["retries"], 0)
        self.assertIsNotNone(summary["breakdown"][0]["mean_seconds"])

    @patch("yt_tier1_engine.gemini_models.time.sleep")
    def test_search_quota_is_separate_from_text_and_resets(self, sleep):
        from yt_tier1_engine import team
        from yt_tier1_engine.gemini_models import SearchUnavailable
        busy = errors.APIError(429, {"error":{"status":"RESOURCE_EXHAUSTED","message":"secret detail"}})
        self.generate.side_effect = [busy, busy, self.success]
        def search():
            generate_content_with_fallback(self.client, model_chain=("one","two"),
                task="grounded research", contents="private text", database_path=self.path,
                config=types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())]))
        with team.supervise(self.path):
            with self.assertRaises(errors.APIError):
                search()
            with self.assertRaises(SearchUnavailable):
                search()
            self.assertEqual(self.call()[1], "one")
        self.assertEqual(team.ready_models(("one","two"),search=True), ("one","two"))
        summary = usage_summary(self.path)
        self.assertEqual(summary["today"]["requests"],3)
        self.assertEqual(len(summary["failures"]),2)
        self.assertNotIn("secret detail",str(summary))
        self.assertNotIn("private text",str(summary))

    def test_legacy_rows_have_no_invented_error_reason(self):
        import sqlite3
        from contextlib import closing
        path = self.path.with_name("old.db")
        with closing(sqlite3.connect(path)) as con, con:
            con.execute("""CREATE TABLE gemini_usage (id INTEGER PRIMARY KEY, day TEXT, task TEXT,
                model TEXT, video_id INTEGER, retry INTEGER, fallback INTEGER,
                status TEXT, tokens INTEGER, estimated_inr REAL)""")
            con.execute("INSERT INTO gemini_usage VALUES (1,?,'test','old',1,0,0,'failed',NULL,NULL)",
                        (date.today().isoformat(),))
        initialize_database(path)
        initialize_database(path)
        summary = usage_summary(path)
        self.assertEqual(summary["failures"][0]["reason"],"Cause not recorded")
        self.assertIsNone(summary["breakdown"][0]["mean_seconds"])

    def test_only_earliest_text_model_probed_until_cooldown_expires(self):
        from yt_tier1_engine import team
        with team.supervise(self.path), patch("yt_tier1_engine.team.time.monotonic") as clock:
            clock.return_value = 1
            team.record_availability("two", False)
            clock.return_value = 30
            team.record_availability("one", False)
            self.assertEqual(team.ready_models(("one", "two")), ("two",))
            clock.return_value = 631
            self.assertEqual(team.ready_models(("one", "two")), ("one", "two"))

    @patch.dict("os.environ", {"GEMINI_RATES_INR": '{"two":[100,200]}'})
    @patch("yt_tier1_engine.gemini_models.time.sleep")
    def test_retry_switch_and_token_estimates(self, sleep):
        self.generate.side_effect = [self.error, self.error, self.success]
        self.call()
        summary = usage_summary(self.path)
        stats = summary["today"]
        self.assertEqual(stats["requests"], 3)
        self.assertEqual(stats["failed"], 2)
        self.assertEqual(stats["fallbacks"], 1)
        self.assertEqual(stats["retries"], 1)
        self.assertEqual(stats["tokens"], 100)
        self.assertEqual(stats["measured"], 1)
        self.assertAlmostEqual(stats["estimated_inr"], 0.0125)
        self.assertEqual(summary["breakdown"][0]["video_id"], 7)
        self.assertNotIn("secret prompt", str(summary))

    @patch("yt_tier1_engine.gemini_models.time.sleep")
    def test_retry_is_blocked_at_limit(self, sleep):
        set_daily_limit(self.path, 1)
        self.generate.side_effect = self.error
        with self.assertRaisesRegex(RuntimeError, "Daily Gemini limit"):
            self.call()
        self.assertEqual(self.generate.call_count, 1)
        self.assertEqual(usage_summary(self.path)["today"]["requests"], 1)

    def test_parallel_limit_and_reset(self):
        set_daily_limit(self.path, 1)
        def attempt(_):
            try:
                self.call()
                return True
            except RuntimeError as error:
                self.assertIn("Daily Gemini limit", str(error))
                return False

        with patch("yt_tier1_engine.usage.date") as clock:
            clock.today.return_value = date(2026, 12, 1)
            with ThreadPoolExecutor(max_workers=6) as pool:
                self.assertEqual(sum(pool.map(attempt, range(6))), 1)
            self.assertEqual(self.generate.call_count, 1)
            clock.today.return_value = date(2026, 12, 2)
            self.call()
            self.assertEqual(usage_summary(self.path)["month"]["requests"], 2)
            clock.today.return_value = date(2027, 1, 1)
            self.assertEqual(usage_summary(self.path)["month"]["requests"], 0)

    def test_zero_pauses_and_missing_metadata_is_unknown(self):
        set_daily_limit(self.path, 0)
        with self.assertRaisesRegex(RuntimeError, "Daily Gemini limit"):
            self.call()
        self.generate.assert_not_called()
        set_daily_limit(self.path, None)
        self.generate.return_value = SimpleNamespace()
        self.call()
        stats = usage_summary(self.path)["today"]
        self.assertEqual(stats["measured"], 0)
        self.assertIsNone(stats["estimated_inr"])
