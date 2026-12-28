import threading
import time
from unittest.mock import Mock

import pytest
from google.genai import types, errors

from yt_tier1_engine import db, gemini_models as gm
from yt_tier1_engine.dashboard import JobManager
from yt_tier1_engine.usage import usage_summary


def generate(client, database=None, **options):
    return gm.generate_content_with_fallback(
        client, model_chain=("first", "second"), task="script body", contents="test",
        config=types.GenerateContentConfig(), database_path=database, **options)


def test_wall_deadline_falls_back_once_and_ignores_late_answer(monkeypatch, tmp_path):
    database = tmp_path / "test.db"
    db.initialize_database(database)
    release = threading.Event()
    client = Mock()
    def reply(model, **kwargs):
        if model == "first":
            release.wait(4)
            return "late"
        return "ok"
    client.models.generate_content.side_effect = reply
    monkeypatch.setattr(gm, "REQUEST_SECONDS", .2)
    try:
        assert generate(client, database) == ("ok", "second")
        stats = usage_summary(database)["today"]
        assert stats["failed"] == stats["fallbacks"] == 1
        assert stats["pending"] == 0
    finally:
        release.set()


@pytest.mark.parametrize("error", [TimeoutError(), gm.TimeoutException("timeout"),
                                   errors.APIError(504, {"error": {"status": "DEADLINE_EXCEEDED"}})])
def test_single_attempt_deadline(error):
    client = Mock()
    client.models.generate_content.side_effect = error
    with pytest.raises(RuntimeError, match="timed out"):
        generate(client, single_attempt=True)
    assert client.models.generate_content.call_count == 1


def test_stop_during_request_and_cancel_queued_job():
    manager = JobManager()
    release, started = threading.Event(), threading.Event()
    client = Mock()
    def block(**kwargs):
        started.set()
        release.wait(5)
    client.models.generate_content.side_effect = block
    try:
        jid = manager.submit("weekly", None, lambda: generate(client))["job_id"]
        assert started.wait(2)
        request = manager.get(jid)["request"]
        assert request["model"] == "first" and request["attempt"] == 1
        manager.control(jid, "stop")
        for _ in range(200):
            if manager.get(jid)["status"] == "stopped":
                break
            time.sleep(.01)
        assert manager.get(jid)["status"] == "stopped"
        assert client.models.generate_content.call_count == 1
        manager.submit("other", None, lambda: release.wait(3))
        action = Mock()
        queued = manager.submit("weekly", None, action)["job_id"]
        assert manager.control(queued, "stop")["status"] == "stopped"
    finally:
        release.set()
        manager.close()
    action.assert_not_called()
