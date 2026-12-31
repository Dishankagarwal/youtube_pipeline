import gzip
import json
from datetime import date, timedelta
from unittest.mock import MagicMock

import httpx
import pytest
from google.genai import errors, types

from yt_tier1_engine import (
    cloud_check, cloud_gateway, cloud_queue, cloud_store, cloud_sync, db, gemini_models,
    preparation, script_gen, team, usage, weekly_coaching, channel_analyst,
)


class Archive:
    def __init__(self, database):
        seed = cloud_store.snapshot(database, "Seed", {})
        self.files = {cloud_store.HISTORY: seed, cloud_check.CHECK: seed, cloud_store.RECEIPTS: b"[]"}
        self.writes = []

    def read(self, path):
        data = self.files[path]
        return data, hash(data)

    def write(self, path, data, version):
        assert self.read(path)[1] == version
        self.writes.append(path)
        self.files[path] = data
        return hash(data)


@pytest.fixture
def archive(tmp_path, monkeypatch):
    database = tmp_path / "origin.db"
    db.initialize_database(database)
    monkeypatch.setenv("GEMINI_API_KEY", gemini_models.GATEWAY_ONLY)
    monkeypatch.setattr(cloud_gateway.Gateway, "generate_content", MagicMock(side_effect=AssertionError))
    return Archive(database)


def test_hosted_checks_are_isolated(archive, tmp_path, monkeypatch):
    monkeypatch.setattr(cloud_check, "_probe", MagicMock())
    cloud_check.verify(archive, tmp_path / "first", "probe")
    cloud_check.verify(archive, tmp_path / "second", "resume")
    assert archive.writes == [cloud_check.CHECK]


def test_weekly_selection_guides_online_writer_and_follows_the_import(archive, tmp_path, monkeypatch):
    archive.files[weekly_coaching.PATH] = b"{}"
    weekly_coaching.share(archive, {"end": str(date.today() - timedelta(days=1)),
                                    "strategy": "opening", "lessons": ["thumbnail"]})
    monkeypatch.setattr(preparation.ingest, "ingest_topics", cloud_check._discover)
    monkeypatch.setattr(preparation.research, "research_video", cloud_check._research)

    def draft(video_id, **kwargs):
        assert channel_analyst.STRATEGIES["opening"] in team.brief("writer")
        assert weekly_coaching.LESSONS["thumbnail"][1] in team.brief("seo")
        assert weekly_coaching.LESSONS["thumbnail"][1] not in team.brief("writer")
        cloud_check._draft(video_id=video_id, **kwargs)
        team.record_trial(video_id)

    monkeypatch.setattr(script_gen, "prepare_video", draft)
    cloud_queue.run(archive, tmp_path / "host")
    database = tmp_path / "desktop.db"
    db.initialize_database(database)
    db.create_topic_video(database, "Existing", "https://example.org/other")
    assert cloud_sync.synchronize(database, tmp_path / "desktop", archive)["imported"] == 1
    with db._connect(database) as con:
        assert con.execute("SELECT strategy FROM coaching_trials WHERE video_id=2").fetchone()[0] == "opening"
    assert "weekly_reviews" not in cloud_store.TABLES


def test_hosted_timeout_falls_back_then_retries_last_busy_model_once(archive, tmp_path, monkeypatch):
    database = tmp_path / "origin.db"
    sleep = MagicMock()
    monkeypatch.setattr(gemini_models.time, "sleep", sleep)
    client = MagicMock(online_preparation=True)
    send = client.models.generate_content
    send.side_effect = [errors.APIError(524, {}), errors.APIError(503, {}), "ok"]
    with team.supervise(database):
        result = gemini_models.generate_content_with_fallback(
            client, model_chain=("slow", "busy"), task="script body", contents="test",
            config=types.GenerateContentConfig(), database_path=database)
    assert result == ("ok", "busy")
    assert [c.kwargs["model"] for c in send.call_args_list] == ["slow", "busy", "busy"]
    assert sleep.call_args.args == (5,)
    totals = usage.usage_summary(database)["today"]
    assert totals["requests"] == 3
    assert totals["fallbacks"] == totals["retries"] == 1


@pytest.mark.parametrize("code,single,expected", [(503, False, 2), (429, False, 1), (503, True, 1)])
def test_hosted_pause_reports_status_without_disclosing_provider_text(
        archive, tmp_path, monkeypatch, code, single, expected):
    monkeypatch.setattr(gemini_models.time, "sleep", MagicMock())
    client = MagicMock(online_preparation=True)
    client.models.generate_content.side_effect = errors.APIError(code, {"error": {"message": "private text"}})

    def unavailable(database, *args):
        team.record_availability("cooling", False)
        gemini_models.generate_content_with_fallback(
            client, model_chain=("cooling", "busy"), task="direct-source research", contents="private text",
            config=types.GenerateContentConfig(), database_path=database, single_attempt=single)

    monkeypatch.setattr(preparation, "_replenish", unavailable)
    with pytest.raises(preparation.PreparationPaused) as failure:
        cloud_queue.run(archive, tmp_path / "failed")
    assert failure.value.code == code
    assert client.models.generate_content.call_count == expected
    saved = archive.files[cloud_store.HISTORY]
    assert b"private text" not in gzip.decompress(saved)
    state = cloud_store.restore(saved, tmp_path / "restarted.db", tmp_path / "runs")
    assert state["budget"]["reserved"] == expected
    assert "Retrying next run" in state["message"]


def test_restart_review_import_and_consume(archive, tmp_path, monkeypatch):
    monkeypatch.setattr(preparation.ingest, "ingest_topics", cloud_check._discover)
    monkeypatch.setattr(preparation.research, "research_video", cloud_check._research)
    monkeypatch.setattr(script_gen, "prepare_video", MagicMock(side_effect=RuntimeError("never print this")))
    with pytest.raises(RuntimeError, match="paused"):
        cloud_queue.run(archive, tmp_path / "first")
    assert b"never print this" not in gzip.decompress(archive.files[cloud_store.HISTORY])
    monkeypatch.setattr(preparation.research, "research_video", MagicMock(side_effect=AssertionError))
    monkeypatch.setattr(script_gen, "prepare_video", cloud_check._draft)
    cloud_queue.run(archive, tmp_path / "second")
    desktop = tmp_path / "desktop.db"
    db.initialize_database(desktop)
    previous = db.create_topic_video(desktop, "Existing topic", "https://example.org/unrelated")
    output = tmp_path / "local"
    assert cloud_sync.synchronize(desktop, output, archive)["imported"] == 1
    assert cloud_sync.synchronize(desktop, output, archive)["imported"] == 0
    assert preparation.inventory(desktop, output)["ready"] == [2]
    assert (output / "2" / "script.json").is_file()
    assert not (output / "1").exists()
    assert archive.files[cloud_store.RECEIPTS] == b"[]"
    db.transition_video(desktop, 2, "RENDERED")
    assert cloud_sync.synchronize(desktop, output, archive)["counts"]["ready"] == 0
    assert json.loads(archive.files[cloud_store.RECEIPTS]) == [cloud_store.story_id(cloud_check.URL)]
    cloud_queue.run(archive, tmp_path / "third")
    assert not preparation.inventory(tmp_path / "third/queue.db", tmp_path / "third/runs")["ready"]
    assert previous and db.get_dashboard_video(desktop, 2).status == "RENDERED"


def test_hosted_pass_keeps_research_when_the_request_budget_runs_out(archive, tmp_path, monkeypatch):
    monkeypatch.setattr(cloud_queue, "PASS_LIMIT", 1)
    monkeypatch.setattr(preparation.ingest, "ingest_topics", cloud_check._discover)
    monkeypatch.setattr(preparation.research, "research_video", cloud_check._research)

    def draft(database_path, video_id, **kwargs):
        for i in range(2):
            with usage.track_request(database_path, model="test", task="test", video_id=video_id,
                                     retry=False, fallback=False):
                assert i == 0

    monkeypatch.setattr(script_gen, "prepare_video", draft)
    cloud_queue.run(archive, tmp_path / "limited")
    status = cloud_store.restore(archive.files[cloud_store.HISTORY], tmp_path / "saved.db", tmp_path / "runs")
    assert "Gemini request limit reached" in status["message"]
    assert status["budget"]["reserved"] == 1
    assert preparation.inventory(tmp_path / "saved.db", tmp_path / "runs")["researched"]
    monkeypatch.setattr(preparation.research, "research_video", MagicMock(side_effect=AssertionError))
    monkeypatch.setattr(script_gen, "prepare_video", cloud_check._draft)
    cloud_queue.run(archive, tmp_path / "next")
    assert preparation.inventory(tmp_path / "next/queue.db", tmp_path / "next/runs")["ready"]


def test_invalid_state_cannot_overwrite_queue_or_local_files(archive, tmp_path, monkeypatch):
    monkeypatch.setattr(preparation, "refill", MagicMock(side_effect=AssertionError))
    archive.files[cloud_store.HISTORY] = b"unreadable"
    with pytest.raises(gzip.BadGzipFile):
        cloud_queue.run(archive, tmp_path)
    with pytest.raises(gzip.BadGzipFile):
        cloud_sync.synchronize(tmp_path / "local.db", tmp_path, archive)
    assert not (tmp_path / "local.db").exists()
    assert not archive.writes


def test_refill_thresholds_stick_until_target(archive, tmp_path, monkeypatch):
    db_path = tmp_path / "origin.db"
    queues = {k: list(range(n)) for k, n in preparation.MINIMUMS.items()}
    monkeypatch.setattr(preparation, "inventory", lambda *_: queues)
    monkeypatch.delenv("GEMINI_API_KEY")
    cloud_queue.run(archive, tmp_path / "idle")
    assert len(archive.writes) == 1
    for key in queues:
        queues[key].pop()
    assert preparation._refills(db_path, queues) == set(queues)
    for key in queues:
        queues[key].append(0)
    assert preparation._refills(db_path, queues) == set(queues)
    full = {k: list(range(n)) for k, n in preparation.TARGETS.items()}
    assert not preparation._refills(db_path, full)


def test_interrupted_reservation_limits_next_attempt(archive, tmp_path, monkeypatch):
    archive.files[cloud_store.HISTORY] = cloud_store.snapshot(tmp_path / "origin.db", "paused",
        {"day": date.today().isoformat(), "reserved": cloud_queue.DAILY_LIMIT - 1})

    def run(database, *args, **kwargs):
        for i in range(2):
            with usage.track_request(database, model="test", task="test", video_id=None,
                                     retry=False, fallback=False):
                assert i == 0

    monkeypatch.setattr(preparation, "refill", run)
    with pytest.raises(RuntimeError, match="Daily Gemini limit"):
        cloud_queue.run(archive, tmp_path / "attempt")
    monkeypatch.setattr(preparation, "refill", MagicMock(side_effect=AssertionError))
    cloud_queue.run(archive, tmp_path / "paused")


def test_only_private_identity_and_structured_text_go_to_gateway(monkeypatch):
    monkeypatch.setenv("STORYFOUNDRY_GATEWAY", "https://storyfoundry-gemini.test.workers.dev")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://example.actions.githubusercontent.com/job?a=1")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "runner-only")
    get = MagicMock(return_value=httpx.Response(200, json={"value": "short-lived"}))
    post = MagicMock(return_value=httpx.Response(200, json={
        "candidates": [{"content": {"parts": [{"text": "ok"}]}}]}))
    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(httpx, "post", post)
    client = gemini_models.gemini_client(gemini_models.GATEWAY_ONLY)
    cfg = types.GenerateContentConfig(response_json_schema={"type": "object"}, temperature=0)
    assert client.generate_content(model="gemini-3.1-flash-lite", contents="test", config=cfg).text == "ok"
    assert get.call_args.args[0].params["audience"] == cloud_gateway.AUDIENCE
    assert post.call_args.kwargs["headers"] == {"X-StoryFoundry-Identity": "short-lived"}
    assert post.call_args.kwargs["json"]["generationConfig"]["responseJsonSchema"] == {"type": "object"}
    assert not post.call_args.kwargs["follow_redirects"]
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://untrusted.example/")
    with pytest.raises(RuntimeError):
        cloud_gateway.identity()
    assert get.call_count == 1
