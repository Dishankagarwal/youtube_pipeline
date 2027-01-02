import json
import sqlite3
import tempfile
import threading
import time
import unittest
from functools import partial
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

from yt_tier1_engine.dashboard import DashboardHandler, DashboardServer, DashboardState, JobManager, _backup_database
from yt_tier1_engine.db import (
    create_topic_video,
    get_dashboard_video,
    initialize_database,
    transition_video,
)


class DashboardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "pipeline.db"
        initialize_database(self.database_path)
        self.topic_id, self.video_id = create_topic_video(
            self.database_path,
            "Example technology story",
            "https://example.org/story",
        )
        self.jobs = JobManager()
        self.output_dir = Path(self.temp_dir.name) / "runs"
        state = DashboardState(
            database_path=self.database_path,
            config_path=Path("config/niche_config.yaml"),
            output_dir=self.output_dir,
            jobs=self.jobs,
        )
        self.server = DashboardServer(
            ("127.0.0.1", 0),
            partial(DashboardHandler, state=state),
        )
        self.server_thread = threading.Thread(
            target=self.server.serve_forever,
            daemon=True,
        )
        self.server_thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=2)
        self.jobs.close()
        self.temp_dir.cleanup()

    def _request(
        self,
        path: str,
        *,
        method: str = "GET",
        payload: dict | None = None,
        local_origin: bool = True,
    ) -> tuple[int, dict | str, dict[str, str]]:
        headers = {}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode("utf-8")
        if method == "POST" and local_origin:
            headers["Origin"] = self.base_url
            headers["X-Requested-With"] = "YT-Tier1-Dashboard"
        request = Request(
            self.base_url + path,
            data=body,
            headers=headers,
            method=method,
        )
        try:
            response = urlopen(request, timeout=3)
        except HTTPError as error:
            response = error
        raw_body = response.read().decode("utf-8")
        content_type = response.headers.get("Content-Type", "")
        parsed_body = json.loads(raw_body) if "application/json" in content_type else raw_body
        return response.status, parsed_body, dict(response.headers.items())

    @patch("yt_tier1_engine.cloud_sync.dashboard_sync")
    def test_stories_sync_is_opt_in_and_same_origin(self, sync):
        path = "/api/actions/sync-stories"
        with patch.dict("os.environ", STORYFOUNDRY_CLOUD_SYNC="0"):
            self.assertEqual(self._request(path, method="POST", payload={})[0], 400)
        with patch.dict("os.environ", STORYFOUNDRY_CLOUD_SYNC="1"):
            self.assertEqual(self._request(path, method="POST", payload={}, local_origin=False)[0], 403)
            self._request("/api/overview")
            sync.assert_not_called()
            sync.return_value = {"imported": 1, "message": "Ready"}
            self.assertEqual(self._request(path, method="POST", payload={})[0], 202)
            for _ in range(20):
                online = self._request("/api/overview")[1]["reserve"]["online"]
                if online == sync.return_value:
                    break
                time.sleep(0.05)
            self.assertEqual(online, sync.return_value)
            sync.assert_called_once_with(self.database_path, self.output_dir)

    def test_health_checks_only_local_presence_and_never_echoes_secrets(self):
        client = self.database_path.parent / "private-client.json"
        client.write_text("secret-value")
        self.output_dir.mkdir()
        (self.output_dir / "test.mp4").write_bytes(b"abc")
        with patch.dict("os.environ", {
            "GEMINI_API_KEY": "secret-value",
            "YOUTUBE_CLIENT_SECRETS_PATH": str(client),
            "YOUTUBE_TOKEN_PATH": str(client.with_suffix(".missing")),
            "PEXELS_API_KEY": " ",
        }):
            status, data, _ = self._request("/api/health")
        self.assertEqual(status, 200)
        self.assertNotIn("secret-value", json.dumps(data))
        self.assertNotIn(client.name, json.dumps(data))
        self.assertTrue(data["keys"]["GEMINI_API_KEY"])
        self.assertFalse(data["keys"]["PEXELS_API_KEY"])
        self.assertEqual(data["oauth"], {"Desktop client": True, "Saved token": False})
        self.assertEqual(data["storage"]["Run files"], 3)
        self.assertIsNone(data["latest_backup"])

    def test_local_limit_controls_and_usage(self):
        endpoint = "/api/settings/gemini"
        payload = {"daily_limit": 0}
        self.assertEqual(self._request(endpoint, method="POST", payload=payload, local_origin=False)[0], 403)
        for invalid in ({}, {"daily_limit": -1}, {"daily_limit": True}, {"daily_limit": 1.25}):
            self.assertEqual(self._request(endpoint, method="POST", payload=invalid)[0], 400)
        for limit in (0, 10, None):
            status, usage, _ = self._request(endpoint, method="POST", payload={"daily_limit": limit})
            self.assertEqual(status, 200)
            self.assertEqual(usage["daily_limit"], limit)
            self.assertEqual(usage["today"]["requests"], 0)
            self.assertEqual(self._request("/api/health")[1]["gemini"], usage)

    def test_daily_backup_is_once_per_day_and_keeps_manual_snapshot(self):
        _backup_database(self.database_path)
        _backup_database(self.database_path, daily=True)
        snapshots = self.database_path.parent / "backups"
        first = next(snapshots.glob("daily-*"))
        self.assertIsNotNone(get_dashboard_video(first, self.video_id))
        self.assertTrue(self._request("/api/health")[1]["daily_backup"])
        with patch("yt_tier1_engine.dashboard.sqlite3.connect") as connect:
            _backup_database(self.database_path, daily=True)
            connect.assert_not_called()
        with patch("yt_tier1_engine.dashboard.date") as date:
            date.today.return_value.isoformat.return_value = "2099-12-31"
            _backup_database(self.database_path, daily=True)
        self.assertEqual(len(list(snapshots.glob("daily-*"))), 2)
        self.assertEqual(len(list(snapshots.glob("pipeline-*"))), 1)

    def test_backup_requires_local_origin_and_creates_readable_snapshot(self):
        endpoint = "/api/actions/backup"
        status, _, _ = self._request(endpoint, method="POST", payload={}, local_origin=False)
        self.assertEqual(status, 403)
        backups = self.database_path.parent / "backups"
        self.assertFalse(backups.exists())
        status, data, _ = self._request(endpoint, method="POST", payload={})
        self.assertEqual(status, 201)
        self.assertTrue(data["verified"])
        _, health, _ = self._request("/api/health")
        snapshot = backups / health["latest_backup"]
        self.assertEqual(get_dashboard_video(snapshot, self.video_id),
                         get_dashboard_video(self.database_path, self.video_id))
        with patch("yt_tier1_engine.dashboard.sqlite3.connect", side_effect=sqlite3.Error()):
            status, _, _ = self._request(endpoint, method="POST", payload={})
        self.assertEqual(status, 500)
        self.assertEqual(list(backups.iterdir()), [snapshot])

    def _request_bytes(
        self,
        path: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, bytes, dict[str, str]]:
        request = Request(self.base_url + path, headers=headers or {})
        try:
            response = urlopen(request, timeout=3)
        except HTTPError as error:
            response = error
        return response.status, response.read(), dict(response.headers.items())

    def test_team_history_read_only(self):
        status, team, _ = self._request("/api/team")
        self.assertEqual(status, 200)
        self.assertEqual(team["history"], [])
        self.assertIn("director", {row["role"] for row in team["roster"]})

    def test_second_server_cannot_receive_jobs_on_the_same_port(self):
        with self.assertRaises(OSError):
            with DashboardServer(self.server.server_address, DashboardHandler):
                self.fail("Two dashboard servers are sharing the production port")

    def test_dashboard_assets_and_overview_are_served(self) -> None:
        status, page, headers = self._request("/")
        self.assertEqual(status, 200)
        self.assertIn("Find your next story.", page)
        self.assertIn('data-step="video"', page)
        self.assertIn("Connections & tools", page)
        self.assertIn("Wikimedia Commons fallback", page)
        self.assertIn("Content-Security-Policy", headers)

        status, app_script, _ = self._request("/app.js")
        self.assertEqual(status, 200)
        self.assertIn("Draft with uncorroborated facts", app_script)
        self.assertIn("Gate 1 fact-check required", app_script)
        self.assertIn("Build 1080p video", app_script)
        self.assertIn("Retry task", app_script)
        self.assertIn("/api/jobs/", app_script)

        status, overview, _ = self._request("/api/overview")
        self.assertEqual(status, 200)
        self.assertEqual(overview["total"], 1)
        self.assertEqual(overview["videos"][0]["video_id"], self.video_id)

    def test_visual_retry_refuses_unheld_video(self):
        status, _, _ = self._request("/api/actions/retry-visuals", method="POST",
                                     payload={"video_ids": [self.video_id]})
        self.assertEqual(status, 400)

    def test_write_requires_same_origin_and_validates_topic(self) -> None:
        status, response, _ = self._request(
            "/api/topics",
            method="POST",
            payload={"title": "External origin", "url": "https://example.org/new"},
            local_origin=False,
        )
        self.assertEqual(status, 403)
        self.assertIn("origin required", response["error"])

        status, response, _ = self._request(
            "/api/topics",
            method="POST",
            payload={"title": "Bad URL", "url": "javascript:alert(1)"},
        )
        self.assertEqual(status, 400)
        self.assertIn("absolute http", response["error"])

        status, created, _ = self._request(
            "/api/topics",
            method="POST",
            payload={
                "title": "  A new investigation  ",
                "url": "https://example.org/new",
                "content_horizon": "trending",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(created["status"], "DISCOVERED")
        video = get_dashboard_video(self.database_path, created["video_id"])
        self.assertEqual(video.topic_title, "A new investigation")
        self.assertEqual(video.content_horizon, "trending")

    def test_script_approval_requires_packaged_status(self) -> None:
        status, response, _ = self._request(
            f"/api/videos/{self.video_id}/approve-script",
            method="POST",
            payload={},
        )
        self.assertEqual(status, 409)
        self.assertIn("Only PACKAGED", response["error"])

        transition_video(self.database_path, self.video_id, "RESEARCHED")
        transition_video(self.database_path, self.video_id, "PACKAGED")
        status, response, _ = self._request(
            f"/api/videos/{self.video_id}/approve-script",
            method="POST",
            payload={},
        )
        self.assertEqual(status, 200)
        self.assertEqual(response["status"], "SCRIPT_APPROVED")

    def test_workflow_action_rejects_video_in_wrong_state(self) -> None:
        transition_video(self.database_path, self.video_id, "RESEARCHED")
        status, response, _ = self._request(
            f"/api/videos/{self.video_id}/research",
            method="POST",
            payload={},
        )
        self.assertEqual(status, 409)
        self.assertIn("requires DISCOVERED status", response["error"])
        self.assertEqual(self.jobs.list(), [])

    @patch(
        "yt_tier1_engine.render.build_approved_video",
        return_value={"final_video": Path("runs/1/final.mp4")},
    )
    def test_video_build_is_gated_and_runs_as_a_job(self, build_mock) -> None:
        status, response, _ = self._request(
            f"/api/videos/{self.video_id}/build",
            method="POST",
            payload={},
        )
        self.assertEqual(status, 409)
        self.assertIn("SCRIPT_APPROVED", response["error"])
        self.assertEqual(self.jobs.list(), [])

        transition_video(self.database_path, self.video_id, "RESEARCHED")
        transition_video(self.database_path, self.video_id, "PACKAGED")
        transition_video(self.database_path, self.video_id, "SCRIPT_APPROVED")
        status, response, _ = self._request(
            f"/api/videos/{self.video_id}/build",
            method="POST",
            payload={},
        )
        self.assertEqual(status, 202)
        job_id = response["job"]["job_id"]
        for _ in range(100):
            job = self.jobs.get(job_id)
            if job["status"] in {"succeeded", "failed"}:
                break
            time.sleep(0.01)
        self.assertEqual(job["status"], "succeeded")
        self.assertEqual(
            job["result"]["final_video"]["path"],
            str(Path("runs/1/final.mp4")),
        )
        build_mock.assert_called_once()

    def test_review_preview_and_thumbnail_selection(self):
        from yt_tier1_engine.db import get_upload_record, save_research_dossier, save_script_package
        save_research_dossier(self.database_path, self.video_id, '{"source_urls":[]}')
        save_script_package(self.database_path, self.video_id, '{"selected_title":"Camera tradeoffs"}')
        transition_video(self.database_path, self.video_id, "SCRIPT_APPROVED")
        run = self.output_dir / str(self.video_id)
        run.mkdir(parents=True)
        (run / "final.mp4").write_bytes(b"video")
        (run / "thumbnail_3.png").write_bytes(b"image")
        url = f"/media/{self.video_id}/thumbnail_3.png"
        self.assertEqual(self._request_bytes(url)[0], 404)
        transition_video(self.database_path, self.video_id, "RENDERED")
        endpoint = f"/api/videos/{self.video_id}"
        detail = self._request(endpoint)[1]
        self.assertEqual(detail["thumbnails"], [{"index": 3, "url": url}])
        self.assertEqual(detail["upload_preview"]["title"], "Camera tradeoffs")
        self.assertEqual(self._request_bytes(url)[2]["Content-Type"], "image/png")
        for index, expected in ((1, 400), (3, 200)):
            status, _, _ = self._request(endpoint + "/approve-video", method="POST",
                payload={"thumbnail_index": index, "made_for_kids": True})
            self.assertEqual(status, expected)
        record = get_upload_record(self.database_path, self.video_id)
        self.assertEqual(record["thumbnail_index"], 3)
        self.assertEqual(record["made_for_kids"], 1)

    def test_rendered_media_is_only_served_after_render_and_supports_ranges(self) -> None:
        status, detail, _ = self._request(f"/api/videos/{self.video_id}")
        self.assertEqual(status, 200)
        self.assertIsNone(detail["video_url"])
        status, response, _ = self._request_bytes(
            f"/media/{self.video_id}/final.mp4",
        )
        self.assertEqual(status, 404)

        for next_status in ("RESEARCHED", "PACKAGED", "SCRIPT_APPROVED", "RENDERED"):
            transition_video(self.database_path, self.video_id, next_status)
        run_directory = self.output_dir / str(self.video_id)
        run_directory.mkdir(parents=True)
        (run_directory / "final.mp4").write_bytes(b"0123456789")
        (run_directory / "captions.srt").write_text("caption", encoding="utf-8")

        status, detail, _ = self._request(f"/api/videos/{self.video_id}")
        self.assertEqual(status, 200)
        self.assertEqual(detail["video_url"], f"/media/{self.video_id}/final.mp4")
        self.assertEqual(detail["captions_url"], f"/media/{self.video_id}/captions.srt")

        status, body, headers = self._request_bytes(
            detail["video_url"],
            headers={"Range": "bytes=2-5"},
        )
        self.assertEqual(status, 206)
        self.assertEqual(body, b"2345")
        self.assertEqual(headers["Content-Range"], "bytes 2-5/10")

    @patch(
        "yt_tier1_engine.dashboard.generate_script",
        return_value=Path("script.json"),
    )
    def test_dashboard_draft_enables_uncorroborated_facts(
        self, generate_script_mock
    ) -> None:
        transition_video(self.database_path, self.video_id, "RESEARCHED")
        status, response, _ = self._request(
            f"/api/videos/{self.video_id}/draft",
            method="POST",
            payload={},
        )

        self.assertEqual(status, 202)
        job_id = response["job"]["job_id"]
        for _ in range(100):
            job = self.jobs.get(job_id)
            if job["status"] in {"succeeded", "failed"}:
                break
            time.sleep(0.01)
        self.assertEqual(job["status"], "succeeded")
        self.assertTrue(
            generate_script_mock.call_args.kwargs["allow_uncorroborated"]
        )

    @patch("yt_tier1_engine.dashboard.prepare_video", return_value=Path("script.json"))
    def test_prepare_job_and_state_guard(self, prepare):
        endpoint = f"/api/videos/{self.video_id}/prepare"
        status, response, _ = self._request(endpoint, method="POST", payload={})
        self.assertEqual(status, 202)
        for _ in range(100):
            job = self.jobs.get(response["job"]["job_id"])
            if job["status"] in {"succeeded", "failed"}:
                break
            time.sleep(0.01)
        self.assertEqual(job["status"], "succeeded")
        self.assertEqual(prepare.call_args.kwargs["video_id"], self.video_id)
        transition_video(self.database_path, self.video_id, "RESEARCHED")
        transition_video(self.database_path, self.video_id, "PACKAGED")
        self.assertEqual(self._request(endpoint, method="POST", payload={})[0], 409)
        prepare.assert_called_once()

    @patch("yt_tier1_engine.dashboard.weekly_review.review")
    def test_review_week_only_runs_on_explicit_local_click(self, review):
        endpoint = "/api/actions/review-week"
        self.assertIsNone(self._request("/api/overview")[1]["reserve"]["review"])
        self.assertEqual(self._request(endpoint, method="POST", payload={}, local_origin=False)[0], 403)
        review.assert_not_called()
        review.return_value = {"shared": True}
        status, data, _ = self._request(endpoint, method="POST", payload={})
        self.assertEqual(status, 202)
        self.assertEqual(data["job"]["operation"], "review-week")
        for _ in range(100):
            job = self.jobs.get(data["job"]["job_id"])
            if job["status"] in ("succeeded", "failed"):
                break
            time.sleep(0.01)
        self.assertEqual(job["result"], {"shared": True})
        review.assert_called_once()

    @patch("yt_tier1_engine.dashboard.write_feedback")
    def test_refresh_analytics_is_an_explicit_local_job(self, feedback):
        endpoint = "/api/actions/analytics"
        self.assertEqual(self._request(endpoint, method="POST", payload={}, local_origin=False)[0], 403)
        feedback.assert_not_called()
        feedback.return_value = self.database_path.with_name("weekly_feedback.md")
        status, response, _ = self._request(endpoint, method="POST", payload={})
        self.assertEqual(status, 202)
        for _ in range(100):
            job = self.jobs.get(response["job"]["job_id"])
            if job["status"] in {"succeeded", "failed"}:
                break
            time.sleep(0.01)
        self.assertEqual(job["status"], "succeeded")
        self.assertTrue(feedback.call_args.kwargs["refresh"])

    @patch("yt_tier1_engine.dashboard.preparation.render_ready")
    def test_reserve_render_guard(self, run):
        overview = self._request("/api/overview")[1]["reserve"]
        self.assertTrue(overview["can_produce_week"])
        self.assertEqual(overview["targets"], {"discovered": 12, "researched": 12, "ready": 10})
        endpoint = "/api/actions/render-ready"
        self.assertEqual(self._request(endpoint, method="POST", payload={}, local_origin=False)[0], 403)
        self.assertEqual(self._request(endpoint, method="POST", payload={})[0], 400)
        run.assert_not_called()
        run.return_value = {"rendered": [3], "failed": []}
        with patch("yt_tier1_engine.dashboard.preparation.inventory", return_value={"ready": [3]}):
            status, data, _ = self._request(endpoint, method="POST", payload={})
        self.assertEqual(status, 202)
        self.assertEqual(data["job"]["operation"], "render-ready")
        self.assertFalse(data["job"]["retryable"])

    @patch("yt_tier1_engine.dashboard.weekly.run_weekly")
    def test_weekly_requires_explicit_local_request(self, run):
        endpoint = "/api/actions/weekly"
        run.return_value = {"held": [], "backup": "off"}
        payload = {"schedule": True}
        self.assertEqual(self._request(endpoint, method="POST", payload=payload, local_origin=False)[0], 403)
        self.assertEqual(self._request(endpoint, method="POST", payload={})[0], 400)
        self.assertEqual(self._request(endpoint, method="POST", payload=payload)[0], 400)
        payload["week"] = self._request("/api/overview")[1]["weekly"][0]["slot"]
        run.assert_not_called()
        status, data, _ = self._request(endpoint, method="POST", payload=payload)
        self.assertEqual(status, 202)
        self.assertFalse(data["job"]["retryable"])

    @patch("yt_tier1_engine.dashboard.weekly.run_weekly")
    def test_produce_week_is_explicit_and_bound_to_one_week(self, run):
        endpoint = "/api/actions/produce-week"
        current = self._request("/api/overview")[1]["weekly"][0]["slot"]
        payload = {"schedule": True, "render": True, "week": current}
        for wrong in ({"schedule": False}, {"render": False}, {"week": "old"}, {"shorts": 5}):
            self.assertEqual(self._request(endpoint, method="POST", payload=payload | wrong)[0], 400)
        self.assertEqual(self._request(endpoint, method="POST", payload=payload, local_origin=False)[0], 403)
        run.assert_not_called()
        run.return_value = {"scheduled": []}
        self.assertEqual(self._request(endpoint, method="POST", payload=payload)[0], 202)
        self.jobs.close()
        self.assertTrue(run.call_args.kwargs["from_reserve"])
        self.assertEqual(run.call_args.kwargs["week"], current)

    def test_manual_topic_duplicate_is_reported_as_conflict(self) -> None:
        status, response, _ = self._request(
            "/api/topics",
            method="POST",
            payload={
                "title": "Duplicate topic",
                "url": "https://example.org/story",
            },
        )
        self.assertEqual(status, 409)
        self.assertIn("already exists", response["error"])

    def test_credentials_report_presence_without_exposing_values(self) -> None:
        secret = "never-return-this-key"
        with patch.dict("os.environ", {"GEMINI_API_KEY": secret}, clear=True):
            status, overview, _ = self._request("/api/overview")
        self.assertEqual(status, 200)
        self.assertTrue(overview["credentials"]["gemini"])
        self.assertNotIn(secret, json.dumps(overview))

    def test_weekly_pause_resume_and_stop(self):
        entered, release, resumed = threading.Event(), threading.Event(), threading.Event()

        def batch(report):
            entered.set()
            release.wait(3)
            report(10, "Preparing")
            resumed.set()
            for _ in range(400):
                time.sleep(.01)
                report(11, "Waiting")
            self.fail("Stop was ignored")

        job = self.jobs.submit("weekly", None, lambda: None, progress_action=batch)
        jid = job["job_id"]
        def post(command, local=True):
            return self._request(f"/api/jobs/{jid}/{command}", method="POST", payload={}, local_origin=local)[0]

        self.assertTrue(entered.wait(2))
        self.assertEqual(post("stop", False), 403)
        self.assertEqual(post("pause"), 200)
        release.set()
        for _ in range(100):
            if self.jobs.get(jid)["control"] == "paused":
                break
            time.sleep(.01)
        self.assertEqual(self.jobs.get(jid)["control"], "paused")
        self.assertFalse(resumed.is_set())
        self.assertEqual(post("resume"), 200)
        self.assertTrue(resumed.wait(2))
        self.assertEqual(post("stop"), 200)
        for _ in range(100):
            if self.jobs.get(jid)["status"] == "stopped":
                break
            time.sleep(.01)
        self.assertEqual(self.jobs.get(jid)["status"], "stopped")
        self.assertEqual(post("resume"), 409)

    def test_background_jobs_retain_success_and_failure_status(self) -> None:
        completed = threading.Event()
        success_job = self.jobs.submit("test", None, lambda: {"queued_count": 2})
        for _ in range(100):
            success_job = self.jobs.get(success_job["job_id"])
            if success_job["status"] in {"succeeded", "failed"}:
                break
            time.sleep(0.01)
        self.assertEqual(success_job["status"], "succeeded")
        self.assertEqual(success_job["result"]["queued_count"], 2)
        with self.assertRaisesRegex(RuntimeError, "Only failed jobs"):
            self.jobs.retry(success_job["job_id"])

        def fail() -> None:
            completed.set()
            raise RuntimeError("expected test failure")

        failed_job = self.jobs.submit("failure-test", None, fail)
        self.assertTrue(completed.wait(timeout=2))
        for _ in range(100):
            failed_job = self.jobs.get(failed_job["job_id"])
            if failed_job["status"] in {"succeeded", "failed"}:
                break
            time.sleep(0.01)
        self.assertEqual(failed_job["status"], "failed")
        self.assertIn("expected test failure", failed_job["error"])

    def test_background_job_exposes_live_progress_and_latest_stage(self) -> None:
        reported = threading.Event()
        release = threading.Event()

        def long_task(report):
            report(47, "Encoding scene 3/6")
            reported.set()
            release.wait(timeout=2)
            return {"ok": True}

        job = self.jobs.submit("build", self.video_id, lambda: None, progress_action=long_task)
        try:
            self.assertTrue(reported.wait(timeout=2))
            current = self.jobs.get(job["job_id"])
            self.assertEqual(current["status"], "running")
            self.assertEqual(current["progress"], 47)
            self.assertEqual(current["progress_message"], "Encoding scene 3/6")
        finally:
            release.set()
        for _ in range(100):
            current = self.jobs.get(job["job_id"])
            if current["status"] in {"succeeded", "failed"}:
                break
            time.sleep(0.01)
        self.assertEqual(current["status"], "succeeded")
        self.assertEqual(current["progress"], 100)

    def test_failed_job_can_be_retried_with_the_same_operation_and_video(self) -> None:
        attempts = 0

        def fail_once():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("temporary service error")
            return {"attempt": attempts}

        failed_job = self.jobs.submit("draft", self.video_id, fail_once)
        for _ in range(100):
            failed_job = self.jobs.get(failed_job["job_id"])
            if failed_job["status"] in {"succeeded", "failed"}:
                break
            time.sleep(0.01)
        self.assertEqual(failed_job["status"], "failed")
        self.assertTrue(failed_job["retryable"])

        status, response, _ = self._request(
            f"/api/jobs/{failed_job['job_id']}/retry",
            method="POST",
            payload={},
        )

        self.assertEqual(status, 202)
        retried_job = response["job"]
        self.assertEqual(retried_job["retry_of"], failed_job["job_id"])
        self.assertEqual(retried_job["operation"], failed_job["operation"])
        self.assertEqual(retried_job["video_id"], self.video_id)
        self.assertFalse(self.jobs.get(failed_job["job_id"])["retryable"])
        for _ in range(100):
            retried_job = self.jobs.get(retried_job["job_id"])
            if retried_job["status"] in {"succeeded", "failed"}:
                break
            time.sleep(0.01)
        self.assertEqual(retried_job["status"], "succeeded")
        self.assertEqual(retried_job["result"], {"attempt": 2})


if __name__ == "__main__":
    unittest.main()
