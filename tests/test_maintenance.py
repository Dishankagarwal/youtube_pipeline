from datetime import date, timedelta
from unittest.mock import MagicMock

import pytest

from yt_tier1_engine import db, maintenance


@pytest.fixture
def project(tmp_path, monkeypatch):
    database = tmp_path / "pipeline.db"
    db.initialize_database(database)
    _, vid = db.create_topic_video(database, "Example", "https://example.com")
    with db._connect(database) as con:
        con.execute("UPDATE videos SET status='UPLOADED', youtube_video_id='remote' WHERE id=?", (vid,))
    folder = tmp_path / str(vid)
    for name in ("segments", "audio", "visuals", "remotion_assets"):
        (folder / name).mkdir(parents=True)
    for name in ("final.mp4", "script.json", "captions.srt", "segments/scene_1.mp4",
                 "segments/scene_2.mp4", "audio/scene_1.mp3", "remotion_assets/audio_001.mp3",
                 "remotion_assets/visual_001.png", "visuals/chart.png"):
        (folder / name).write_bytes(b"media")
    (folder / "visuals/chart.png").write_bytes(b"other")
    (folder / "scene_segments.txt").write_text("file 'segments/scene_1.mp4'\nfile 'segments/../final.mp4'\n")
    monkeypatch.setattr(maintenance.render, "_verify_final_video", MagicMock())
    service = MagicMock()
    item = {"id": "remote", "snippet": {"channelId": "ours"},
            "status": {"uploadStatus": "processed", "privacyStatus": "public"}}
    service.videos.return_value.list.return_value.execute.return_value = {"items": [item]}
    return database, folder, service, item


def test_only_generated_files_removed(project):
    database, folder, service, _ = project
    preview = maintenance.cleanup(database, folder.parent, service, "ours", preview=True)
    assert preview["files"] == 2 and preview["bytes"] == 10
    assert maintenance.cleanup(database, folder.parent, service, "ours") == preview
    assert not (folder / "segments/scene_1.mp4").exists()
    assert not (folder / "remotion_assets/audio_001.mp3").exists()
    for name in ("final.mp4", "audio/scene_1.mp3", "script.json", "captions.srt", "segments/scene_2.mp4",
                 "remotion_assets/visual_001.png", "visuals/chart.png"):
        assert (folder / name).exists()
    assert not maintenance.cleanup(database, folder.parent, service, "ours")["files"]


@pytest.mark.parametrize("reason", ["private", "channel", "broken", "api", "processing", "unpublished"])
def test_keep_unverified(project, reason):
    database, folder, service, item = project
    if reason == "private":
        item["status"]["privacyStatus"] = "private"
    if reason == "channel":
        item["snippet"]["channelId"] = "other"
    if reason == "broken":
        maintenance.render._verify_final_video.side_effect = RuntimeError()
    if reason == "api":
        service.videos.side_effect = TimeoutError()
    if reason == "processing":
        with db._connect(database) as con:
            con.execute("INSERT INTO weekly_production(video_id,phase) VALUES (?, 'processing')", (folder.name,))
    if reason == "unpublished":
        with db._connect(database) as con:
            con.execute("UPDATE videos SET status='RENDERED'")
    assert maintenance.cleanup(database, folder.parent, service, "ours")["files"] == 0
    assert (folder / "segments/scene_1.mp4").exists()


def test_refresh_and_fallback(project, monkeypatch):
    database, _, _, _ = project
    report = database.with_name("weekly_feedback.md")
    report.write_text("prior")
    write = MagicMock(side_effect=TimeoutError())
    monkeypatch.setattr(maintenance.analytics_loop, "write_feedback", write)
    assert "saved" in maintenance.refresh_feedback(database, None)
    assert report.read_text() == "prior"
    write.assert_called_once_with(database, report, refresh=True, days=28, progress=None)
    write.side_effect = None
    assert "refreshed" in maintenance.refresh_feedback(database, None)
    today = date.today()
    report.write_text(f"# YouTube feedback\n\n{today-timedelta(days=28)} through {today-timedelta(days=1)} (inclusive)\n")
    database.with_name("youtube_performance.json").write_text("{}")
    assert "refreshed" in maintenance.refresh_feedback(database, None)
    database.with_name("youtube_performance.json").write_text('{"1": {}}')
    assert "today" in maintenance.refresh_feedback(database, None)
    assert write.call_count == 3
