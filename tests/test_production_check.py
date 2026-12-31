"""Exercise the Saturday workflow without Google, GitHub, Gemini or live rendering."""
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from yt_tier1_engine import (
    db, director, preparation, production_check as checks, render, script_gen, studio,
    visuals, weekly,
)
from test_preparation import save_sources, topic, write_script


@pytest.fixture
def database(tmp_path, monkeypatch):
    database = tmp_path / "pipeline.db"
    db.initialize_database(database)
    monkeypatch.setenv("TTS_PROVIDER", "kokoro")
    monkeypatch.setattr(preparation.ingest, "load_config", lambda _: {"models": {}})
    monkeypatch.setattr(checks, "tools", lambda _: dict(engine="remotion", free_bytes=40_000_000_000,
                                                        warnings=[], render_issues=[], release_issues=[]))
    for module, name in [(weekly, "ingest_topics"), (script_gen, "prepare_video"),
                         (visuals, "fetch_stock_clip"), (script_gen, "gemini_client")]:
        monkeypatch.setattr(module, name, MagicMock(side_effect=AssertionError("Online generation")))
    return database


def ready(database, name):
    vid = topic(database, name)
    save_sources(database, vid)
    write_script(database, vid)
    preparation._mark(database, vid, "writing")
    preparation._finish(database, None, database.parent, vid, lambda *args: None)
    assert db.get_upload_record(database, vid)["status"] == "SCRIPT_APPROVED"
    return vid


def test_shot_pack_and_cached_artwork(database, tmp_path, monkeypatch):
    vid = ready(database, "first")
    folder = tmp_path / str(vid)
    script = script_gen.ScriptArtifact.model_validate_json(db.get_script_package(database, vid))
    assert all(shot.sources and shot.fallback for shot in script.creative_plan.shots)
    assert director.local_cuts(SimpleNamespace(visual_type="stock_video", narration="A camera lens."))[0].shot == "camera"
    report = checks.inspect(database, tmp_path)
    assert report["ready"] == [vid], report
    cache = visuals.prepared_art(script, folder)
    assert cache and (cache / "credits.json").exists()
    with monkeypatch.context() as m:
        m.setattr(studio, "best_poster", MagicMock(side_effect=AssertionError("Unnecessary redraw")))
        assert checks.inspect(database, tmp_path)["ready"] == [vid]
        paths = visuals.generate_thumbnails(script=script, output_dir=folder)
        assert len(paths) == 3 and all(visuals._is_valid_image(path) for path in paths)
    (cache / "thumbnail_1.png").write_bytes(b"damaged")
    assert visuals.prepared_art(script, folder) is None
    assert checks.inspect(database, tmp_path)["ready"] == [vid]
    assert visuals.prepared_art(script, folder) == cache
    script.selected_title += " changed"
    assert visuals.prepared_art(script, folder) is None


def test_missing_file_cannot_take_a_slot_or_change_script(database, tmp_path):
    vid = ready(database, "broken")
    (tmp_path / str(vid) / "dossier.json").unlink()
    report = checks.inspect(database, tmp_path)
    assert report["ready"] == []
    assert "Research file" in report["stories"][0]["issue"]
    assert db.get_upload_record(database, vid)["status"] == "SCRIPT_APPROVED"
    assert not any(row["video_id"] for row in weekly.overview(database))


def test_sparse_coverage_repaired_with_unique_spoken_cues(database):
    vid = ready(database, "servers")
    script = script_gen.ScriptArtifact.model_validate_json(db.get_script_package(database, vid))
    scene = script.scenes[-1]
    scene.narration = ("The server racks fill this data center. Each row fits more equipment than before. "
                       "The network carries messages from the local machine to the next building. "
                       "A technician can replace one unit while the others keep processing requests.")
    original = scene.narration
    dossier = json.loads(db.get_research_dossier(database, vid))
    director.prepare_shots(script, dossier)
    assert len(scene.direction.beats) == 3
    assert all(b.shot == "illustration" for b in scene.direction.beats)
    assert scene.direction.beats == director.usable(scene.direction.beats, original)
    assert script.creative_plan.shots[-1].local_cuts[0].shot == "servers"
    first = script.model_dump_json()
    director.prepare_shots(script, dossier)
    assert scene.narration == original and first == script.model_dump_json()


def test_tool_checks_separate_local_and_youtube_failures():
    data = dict(ready=[2], rendered=[1], release_issues=["YouTube"], render_issues=[])
    assert checks.eligible(data, schedule=False) == [2]
    with pytest.raises(RuntimeError, match="YouTube"):
        checks.eligible(data, schedule=True)
    data.update(render_issues=["Kokoro"], release_issues=[])
    assert checks.eligible(data, schedule=True) == [1]
    with pytest.raises(RuntimeError, match="Kokoro"):
        checks.eligible(data, schedule=False)


def test_insufficient_exposure_and_studio_export(database, tmp_path):
    ids = [ready(database, f"topic-{i}") for i in range(3)]
    with db._connect(database) as con:
        for vid in ids:
            con.execute("UPDATE videos SET status='UPLOADED',youtube_video_id=? WHERE id=?", (f"remote{vid}", vid))
    path = tmp_path / "studio_ctr.csv"
    path.write_text("Content,Impressions,Impressions click-through rate (%)\n"
                    "Total,6000,4\nremote1,800,1.5\nremote2,1200,4%\nremote3,12,5\n")
    assert checks.improvement(database)["strategy"] == "baseline"
    path.write_text(path.read_text().replace("remote3,12,", "remote3,800,"))
    assert checks.improvement(database)["strategy"] == "thumbnail"


def test_two_weeks_reuse_prepared_stories_and_recover_schedule(database, tmp_path, monkeypatch):
    ids = [ready(database, f"week-{i}") for i in range(6)]
    now = datetime.now(timezone.utc)
    dates = [now + timedelta(days=i) for i in (1, 3, 5)]
    monkeypatch.setattr(weekly, "slots", lambda _: dates)
    monkeypatch.setattr(visuals, "prepare_art", MagicMock())
    monkeypatch.setattr(weekly, "backup", MagicMock(return_value=weekly.BACKUP_SAVED))
    monkeypatch.setattr(weekly.maintenance, "cleanup", MagicMock(return_value={}))
    monkeypatch.setattr(weekly.maintenance, "refresh_feedback", MagicMock(return_value="cached"))
    monkeypatch.setattr(render, "_verify_outputs", MagicMock())
    monkeypatch.setattr(render, "check_release_media", MagicMock(return_value="Checked"))
    monkeypatch.setattr(studio, "quality", lambda *_: dict(issues=[], warnings=[], choice=1))
    monkeypatch.setattr(weekly.upload_yt, "_chapters", MagicMock(return_value=["Chapter"]))
    monkeypatch.setattr(weekly.upload_yt, "build_upload_plan", MagicMock())
    service = MagicMock()
    monkeypatch.setattr(weekly, "_connect_channel", lambda: (service, "channel"))
    uploaded, rendered, schedule = [], [], {}
    title = script_gen.ScriptArtifact.model_validate_json(db.get_script_package(database, ids[0])).selected_title

    def build(video_id, visual_models, **kwargs):
        assert not visual_models
        rendered.append(video_id)
        folder = tmp_path / str(video_id)
        for name in ("final.mp4", "captions.srt", "thumbnail_1.png", "thumbnail_2.png", "thumbnail_3.png"):
            (folder / name).write_bytes(b"fixture")
        db.transition_video(database, video_id, "RENDERED")

    def upload(database, vid, **kwargs):
        assert kwargs["require_attachments"]
        uploaded.append(vid)
        return db.record_uploaded_video(database, vid, f"upload{vid}")

    def remote(part, id):
        status = dict(privacyStatus="private", uploadStatus="processed", containsSyntheticMedia=True)
        if id in schedule:
            status["publishAt"] = schedule[id]
        video = dict(id=id, status=status, snippet=dict(channelId="channel", title=title, tags=[title]))
        return SimpleNamespace(execute=lambda: {"items": [video]})

    def update(part, body):
        def execute():
            assert body["id"] not in schedule
            schedule[body["id"]] = body["status"]["publishAt"]
            if len(schedule) == 1:
                raise TimeoutError("response lost")
            return body
        return SimpleNamespace(execute=execute)

    monkeypatch.setattr(render, "build_approved_video", build)
    monkeypatch.setattr(weekly.upload_yt, "upload_video", upload)
    service.videos.return_value.list.side_effect = remote
    service.videos.return_value.update.side_effect = update
    service.captions.return_value.list.return_value.execute.return_value = {
        "items": [{"snippet": {"language": "en", "status": "serving"}}]}

    def start():
        return weekly.run_weekly(database, None, tmp_path, from_reserve=True, check_local=True,
                                 week=weekly.overview(database)[0]["slot"])

    with pytest.raises(TimeoutError):
        start()
    assert uploaded == ids[:1] and weekly.overview(database)[0]["phase"] == "processing"
    assert start()["scheduled"] == ids[:3]
    assert checks.history(database)[0]["interventions"] == 1
    dates[:] = [day + timedelta(days=7) for day in dates]
    assert start()["scheduled"] == ids[3:]
    assert rendered == uploaded == ids
    assert len(set(schedule.values())) == len(schedule) == 6
    history = checks.history(database)
    assert sum(r["rendered"] for r in history) == sum(r["scheduled"] for r in history) == 6
    assert weekly.maintenance.cleanup.call_count == 2


def test_mismatched_youtube_id_or_time_stops_the_release():
    service = MagicMock()
    slot = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
    item = {"id": "different", "status": {"privacyStatus": "private", "publishAt": slot},
            "snippet": {"channelId": "channel", "title": "film", "tags": ["film"]}}
    service.videos.return_value.list.return_value.execute.return_value = {"items": [item]}
    with pytest.raises(RuntimeError, match="ID"):
        weekly._schedule(service, "channel", "expected", slot, "film", read_back=True)
    item["id"] = "expected"
    item["status"]["publishAt"] = datetime.now(timezone.utc).isoformat()
    with pytest.raises(RuntimeError, match="release time"):
        weekly._schedule(service, "channel", "expected", slot, "film", read_back=True)
    service.videos.return_value.update.assert_not_called()
