"""No live API, media or YouTube calls in queue tests."""
import json
import time
from unittest.mock import MagicMock

import pytest

from yt_tier1_engine import db, preparation as prep, render, review, script_gen as sg, weekly
from test_script_gen import body_payload, dossier_payload, package_payload


@pytest.fixture
def database(tmp_path, monkeypatch):
    database = tmp_path / "pipeline.db"
    db.initialize_database(database)
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")
    monkeypatch.setenv("TTS_PROVIDER", "kokoro")
    monkeypatch.setattr(prep.ingest, "ingest_topics", MagicMock())
    monkeypatch.setattr(weekly, "_connect_channel", MagicMock(side_effect=AssertionError("YouTube")))
    return database


def topic(database, name, score=8):
    return db.save_discovered_topics(database, [db.TopicCandidate(
        name, f"https://example.org/{name}", "rss", "summary", "evergreen", score, {"country": "US"})])[0]


def test_preparation_history_counts_failures_and_consumed_scripts(database):
    assert prep.preparation_stats(database)["requests_per_approval"] is None
    for name, stage in (("old", "consumed"), ("current", "ready"), ("failed", "held")):
        vid = topic(database, name)
        prep._mark(database, vid, stage, "MissingSourceText" if stage == "held" else "")
        with db._connect(database) as con:
            con.execute("""INSERT INTO gemini_usage(day,task,model,video_id,retry,fallback,status)
                        VALUES ('2026-01-01','draft','mock',?,0,0,?)""",
                        (vid, "failed" if stage == "held" else "success"))
    assert prep.preparation_stats(database) == dict(
        requests=3, approved=2, requests_per_approval=1.5, holds={"MissingSourceText": 1})


def save_sources(database, vid, *, readable=True):
    folder = database.parent / str(vid)
    folder.mkdir()
    raw = json.dumps(dossier_payload())
    (folder / "dossier.json").write_text(raw, encoding="utf8")
    sources = [{"url": "https://example.org/filing", "text": "The report."}] if readable else []
    db.save_research_dossier(database, vid, raw, excerpts=sources)


def write_script(database, vid, supported=True):
    dossier = sg.ResearchDossier.model_validate(dossier_payload())
    facts, models = sg._claim_catalog(dossier)
    package = sg.PackagingPass.model_validate(package_payload("Opening."))
    body = sg.BodyPass.model_validate(body_payload("Opening."))
    body.format_style = sg._format_style_for_video(vid)
    script = sg._build_script_artifact(video_id=vid, dossier=dossier, package=package, body=body,
        claim_catalog=facts, claim_models=models, chart_catalog=sg._chart_catalog(dossier))
    script.editorial_review = review.EditorialReview(status="checked", message="test", findings=[
        review.Finding(scene_id=i, verdict="supported" if supported or i else "uncertain",
                       reason="test", citations=[]) for i in range(len(body.scenes)+1)])
    db.save_script_package(database, vid, script.model_dump_json())


def test_replenish_distinct_stages_and_skip_blocked_sources(database, tmp_path, monkeypatch):
    blocked, good, needs_review = [topic(database, s) for s in ["blocked", "good", "unverified"]]
    topic(database, "low", score=5)
    no_text = topic(database, "summary")
    save_sources(database, no_text, readable=False)
    assert prep.inventory(database, tmp_path)["researched"] == []

    def fetch(video_id, **kw):
        assert kw["require_excerpts"]
        if video_id == blocked:
            raise prep.research.MissingSourceText()
        save_sources(database, video_id)

    def draft(video_id, **kw):
        assert kw["require_excerpts"]
        write_script(database, video_id, supported=video_id == good)

    monkeypatch.setattr(prep.research, "research_video", MagicMock(side_effect=fetch))
    monkeypatch.setattr(sg, "prepare_video", MagicMock(side_effect=draft))
    monkeypatch.setattr(prep.ingest, "load_config", lambda _: {"models": {}})
    assert prep.refill(database, None, tmp_path)
    queues = prep.inventory(database, tmp_path)
    assert queues["ready"] == [good]
    assert queues["held"] == [blocked, needs_review]
    assert not queues["researched"] and not queues["discovered"]
    assert db.get_dashboard_video(database, good).status == "SCRIPT_APPROVED"
    assert db.get_dashboard_video(database, needs_review).status == "PACKAGED"
    assert sg.prepare_video.call_count == 2
    prep.ingest.ingest_topics.assert_called_once()
    assert prep.ingest.ingest_topics.call_args.kwargs["limit"] == 12
    assert not prep.overview(database, tmp_path)["running"]
    assert weekly._candidates(database) == [no_text]
    assert weekly._connect_channel.call_count == 0


def test_two_rejected_stories_do_not_exhaust_approval_target(database, tmp_path, monkeypatch):
    ids = [topic(database, f"candidate{i}") for i in range(5)]
    for vid in ids:
        save_sources(database, vid)

    def draft(video_id, **kw):
        if video_id in ids[:2]:
            raise prep.UnsupportedStory("Unsupported evidence")
        write_script(database, video_id)

    monkeypatch.setattr(sg, "prepare_video", draft)
    monkeypatch.setattr(prep.ingest, "load_config", lambda _: {"models": {}})
    assert prep.refill(database, None, tmp_path)
    queues = prep.inventory(database, tmp_path)
    assert queues["held"] == ids[:2]
    assert queues["ready"] == ids[2:4]
    assert queues["researched"] == ids[4:]


def test_full_queues_and_overlapping_worker_spend_nothing(database, tmp_path, monkeypatch):
    full = {key: list(range(target)) for key, target in prep.TARGETS.items()}
    monkeypatch.setattr(prep, "inventory", lambda *_: full)
    monkeypatch.delenv("GEMINI_API_KEY")
    assert prep.refill(database, None, tmp_path)
    with db._connect(database) as con:
        con.execute("UPDATE preparation_worker SET owner='active',expires=?", (time.time()+120,))
    assert not prep.refill(database, None, tmp_path)
    assert not prep.ingest.ingest_topics.called


def test_transient_failure_resumes_without_research_or_secret_in_status(database, tmp_path, monkeypatch):
    vid = topic(database, "retry")
    save_sources(database, vid)
    fail = MagicMock(side_effect=RuntimeError("secret provider text"))
    monkeypatch.setattr(sg, "prepare_video", fail)
    with pytest.raises(RuntimeError, match="paused"):
        prep.refill(database, None, tmp_path)
    status = prep.overview(database, tmp_path)
    assert not status["running"] and "secret" not in status["message"]
    assert status["counts"]["researched"] == 1
    assert not weekly._candidates(database)
    assert not weekly._connect_channel.called


def test_render_only_is_independent_of_online_preparation_and_publishing(database, tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY")
    with pytest.raises(ValueError, match="No reviewed"):
        prep.render_ready(database, tmp_path, MagicMock())
    for i in range(4):
        vid = topic(database, f"ready{i}")
        save_sources(database, vid)
        write_script(database, vid)
        db.transition_video(database, vid, "SCRIPT_APPROVED")
        prep._mark(database, vid, "ready")
    monkeypatch.setattr(sg, "prepare_video", MagicMock(side_effect=AssertionError("Writing")))

    def run(video_id, visual_models, **kwargs):
        assert visual_models == ()
        if video_id == 2:
            raise RuntimeError("local media problem")
        (tmp_path / str(video_id) / "final.mp4").write_bytes(b"video")
        db.transition_video(database, video_id, "RENDERED")

    monkeypatch.setattr(render, "build_approved_video", run)
    assert prep.render_ready(database, tmp_path, MagicMock()) == {"rendered": [1, 3], "failed": [2]}
    assert prep.inventory(database, tmp_path)["rendered"] == [1, 3]
    assert prep.inventory(database, tmp_path)["ready"] == [2, 4]
    assert not sg.prepare_video.called and not prep.ingest.ingest_topics.called
    assert not weekly._connect_channel.called
    with db._connect(database) as con:
        assert not con.execute("SELECT * FROM weekly_production").fetchall()


def test_scheduling_never_falls_through_to_writing(database, tmp_path):
    topic(database, "unprepared")
    with pytest.raises(ValueError, match="No rendered"):
        weekly.run_weekly(database, None, tmp_path, rendered_only=True)
    assert not prep.ingest.ingest_topics.called and not weekly._connect_channel.called
