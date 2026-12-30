from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock
import io
import zipfile

import pytest

from yt_tier1_engine import weekly, db, vault


def test_week_and_dst():
    now = datetime.fromisoformat("2027-03-06T00:00:00+00:00")
    assert [d.hour for d in weekly.slots(now)] == [16, 22, 22]
    assert list(weekly.slots(now)) == list(weekly.slots(now + timedelta(days=4)))
    assert [d.hour for d in weekly.slots(now + timedelta(days=7))] == [15, 21, 21]


@pytest.fixture
def batch(tmp_path, monkeypatch):
    database = tmp_path / "test.db"
    db.initialize_database(database)
    for i in range(5):
        _, vid = db.create_topic_video(database, f"Story {i}", f"https://example.org/{i}",
                                       tier1_relevance_score=8)
        if i:
            with db._connect(database) as con:
                con.execute("INSERT INTO audience_briefs VALUES (?, '{}')", (vid,))
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(weekly, "slots", lambda _: [now + timedelta(days=i) for i in (1, 3, 5)])
    monkeypatch.setenv("TTS_PROVIDER", "kokoro")
    monkeypatch.delenv("STORYFOUNDRY_VAULT_REPO", raising=False)
    monkeypatch.delenv("STORYFOUNDRY_VAULT_TOKEN", raising=False)
    service = MagicMock()
    monkeypatch.setattr(weekly, "_connect_channel", lambda: (service, "channel"))
    monkeypatch.setattr(weekly.maintenance, "refresh_feedback", MagicMock(return_value="refreshed"))
    videos = service.videos.return_value
    videos.list.return_value.execute.return_value = {"items": [
        {"status": {"privacyStatus": "private", "uploadStatus": "processed"},
         "snippet": {"channelId": "channel", "title": "A technology story", "tags": ["A technology story"]}}]}
    service.captions.return_value.list.return_value.execute.return_value = {
        "items": [{"snippet": {"language": "en", "status": "serving"}}]}
    videos.update.side_effect = lambda part, body: SimpleNamespace(execute=lambda: body)
    script = MagicMock(selected_title="A technology story", originality_checks=[], packaging_checks=[])
    script.scenes = [MagicMock(scene_id=1)]
    script.editorial_review.status = "checked"
    script.editorial_review.findings = [SimpleNamespace(scene_id=i, verdict="supported") for i in (0, 1)]
    monkeypatch.setattr(weekly.script_gen.ScriptArtifact, "model_validate_json", lambda _: script)

    def prepare(video_id, **kwargs):
        with db._connect(database) as con:
            con.execute("UPDATE videos SET status='PACKAGED' WHERE id=?", (video_id,))

    def upload(database, vid, **kwargs):
        assert kwargs["require_attachments"] and kwargs["service"] is service
        return db.record_uploaded_video(database, vid, f"youtube{vid}")

    monkeypatch.setattr(weekly.script_gen, "prepare_video", prepare)
    monkeypatch.setattr(weekly.render, "build_approved_video",
                        lambda video_id, **kw: db.transition_video(database, video_id, "RENDERED"))
    monkeypatch.setattr(weekly.render, "_verify_outputs", MagicMock())
    monkeypatch.setattr(weekly.upload_yt, "_chapters", MagicMock(return_value=["Chapter"]))
    monkeypatch.setattr(weekly.upload_yt, "build_upload_plan", MagicMock())
    monkeypatch.setattr(weekly.upload_yt, "upload_video", MagicMock(side_effect=upload))
    return database, service, script


@pytest.mark.parametrize("lost_response",[True,False])
def test_shorts_schedule_once_and_verify_parent(batch, tmp_path, monkeypatch, lost_response):
    import sys
    from yt_tier1_engine import shorts
    database, service, script = batch
    weekly.run_weekly(database,None,tmp_path)
    row = weekly.overview(database)[0]
    script.source_urls = ["https://example.org"]
    monkeypatch.setitem(sys.modules,"googleapiclient.http",MagicMock())
    monkeypatch.setattr(weekly.upload_yt,"_prepare_metadata",MagicMock())
    monkeypatch.setattr(shorts,"preview",MagicMock(return_value=[
        {"scene":1,"headline":"One"},{"scene":2,"headline":"Two"}]))
    schedule = MagicMock()
    monkeypatch.setattr(weekly,"_schedule",schedule)
    videos = service.videos.return_value
    videos.insert.return_value.execute.side_effect = [{"id":"one"},{"id":"two"}]
    def publish():
        return shorts.publish(database,tmp_path,row,2,service,"channel")
    with pytest.raises(RuntimeError,match="Parent schedule"):
        publish()
    videos.list.return_value.execute.return_value["items"][0]["status"]["publishAt"]=row["slot"]
    if lost_response:
        videos.insert.return_value.execute.side_effect = TimeoutError()
        with pytest.raises(TimeoutError):
            publish()
        with pytest.raises(RuntimeError,match="unconfirmed"):
            publish()
        assert videos.insert.call_count == 1
        schedule.assert_not_called()
        return
    assert publish()==publish()==2
    assert schedule.call_count == videos.insert.call_count == service.captions.return_value.insert.call_count == 2
    assert videos.insert.call_args.kwargs["body"]["status"]["privacyStatus"]=="private"
    assert datetime.fromisoformat(schedule.call_args.args[3]) == datetime.fromisoformat(row["slot"])+timedelta(hours=21)
    assert weekly.overview(database)[0]["shorts"][0]["youtube_id"]=="one"


def test_visual_hold_selects_a_new_story_before_upload(batch, tmp_path, monkeypatch):
    from yt_tier1_engine import studio

    database, service, _ = batch
    first = weekly._candidates(database)[0]

    def render(video_id, output_dir, **kwargs):
        folder = output_dir / str(video_id)
        folder.mkdir(exist_ok=True)
        (folder / "final.mp4").write_bytes(b"render")
        db.transition_video(database, video_id, "RENDERED")

    def inspect(folder, script):
        uses = 19 if folder.name == str(first) else 2
        shots = dict(edited_scenes=14, animation_uses={"handset": uses})
        return dict(shots=shots, issues=studio.check_mix(shots, 14), warnings=[], choice=2)

    monkeypatch.setattr(weekly.render, "build_approved_video", render)
    monkeypatch.setattr(studio, "quality", inspect)
    result = weekly.run_weekly(database, None, tmp_path)
    assert result["held"] == [first]
    assert db.get_upload_record(database, first)["status"] == "RENDERED"
    sent = [c.args[1] for c in weekly.upload_yt.upload_video.call_args_list]
    assert first not in sent and len(set(sent)) == len(sent) == 3
    assert service.videos.return_value.update.call_count == 3


def test_every_specialist_has_a_visible_brief(batch):
    database, _, _ = batch
    team = weekly.team
    assert team.BRIEFS.keys() == team.ROLES.keys()
    assert len(team.ROLES.keys() - {"manager"}) == 16
    for member in team.overview(database)["roster"]:
        assert member["brief"] == team.brief(member["role"]).strip()
    assert team.BRIEFS["publisher"] not in team.brief("writer", "visual")


def test_local_export_never_schedules(batch,tmp_path,monkeypatch):
    from yt_tier1_engine import shorts
    database,service,_=batch
    vid=weekly._candidates(database)[0]
    monkeypatch.setenv("TTS_PROVIDER","kokoro")
    monkeypatch.setattr(shorts,"preview",MagicMock(return_value=[]))
    assert weekly.local_test(database,None,tmp_path,vid,MagicMock())
    history = weekly.team.overview(database)["history"]
    assert any(job["role"] == "publisher" and job["status"] == "completed" for job in history)
    assert any(job["role"] == "manager" and "No upload" in job["decision"] for job in history)
    assert db.get_upload_record(database,vid)["status"]=="QA_APPROVED"
    assert all(row["video_id"] is None for row in weekly.overview(database))
    weekly.upload_yt.upload_video.assert_not_called()
    assert not service.mock_calls


def test_shorts_failure_keeps_backup(batch,tmp_path,monkeypatch):
    from yt_tier1_engine import shorts
    database,_,_ = batch
    monkeypatch.setattr(shorts,"publish",MagicMock(side_effect=RuntimeError("failed")))
    monkeypatch.setattr(weekly,"backup",MagicMock(return_value="saved"))
    with pytest.raises(ValueError):
        weekly.run_weekly(database,None,tmp_path,shorts_count=1)
    result = weekly.run_weekly(database,None,tmp_path,shorts_count=2)
    assert len(result["shorts_review"])==3 and result["backup"]=="saved"


def test_maintenance_order(batch, tmp_path, monkeypatch):
    database, _, _ = batch
    events = []
    weekly.maintenance.refresh_feedback.side_effect = lambda *a: events.append("analytics")
    monkeypatch.setattr(weekly, "backup", lambda *a: events.append("backup") or vault.BACKUP_SAVED)
    monkeypatch.setattr(weekly.maintenance, "cleanup", lambda *a: events.append("cleanup") or {"files": 3})
    weekly.upload_yt.build_upload_plan.side_effect = lambda *a, **kw: events.append("plan")
    result = weekly.run_weekly(database, None, tmp_path)
    assert events == ["analytics", "plan", "plan", "plan", "backup", "cleanup"]
    assert result["cleanup"]["files"] == 3


def test_failed_backup_keeps_intermediates(batch, tmp_path, monkeypatch):
    database, _, _ = batch
    monkeypatch.setattr(weekly, "backup", lambda *a: "Backup failed")
    monkeypatch.setattr(weekly.maintenance, "cleanup", MagicMock())
    weekly.run_weekly(database, None, tmp_path)
    weekly.maintenance.cleanup.assert_not_called()


def test_stop_before_upload_then_resume(batch, tmp_path):
    from yt_tier1_engine.job_control import Stopped
    database, _, _ = batch
    def stop(percent, message):
        if "Uploading privately" in message:
            raise Stopped()
    with pytest.raises(Stopped):
        weekly.run_weekly(database, None, tmp_path, stop)
    vid = weekly.overview(database)[0]["video_id"]
    assert db.get_upload_record(database, vid)["status"] == "QA_APPROVED"
    weekly.upload_yt.upload_video.assert_not_called()
    weekly.run_weekly(database, None, tmp_path)
    assert weekly.upload_yt.upload_video.call_count == 3
    assert weekly.overview(database)[0]["video_id"] == vid


def test_manager_records_routing_and_versions(batch, tmp_path):
    database, _, _ = batch
    weekly.run_weekly(database, None, tmp_path)
    db.initialize_database(database)
    history = weekly.team.overview(database)
    by_role = {row["role"]: row for row in history["roster"]}
    assert by_role["publisher"]["totals"]["completed"] == 6
    assert by_role["judge"]["totals"]["held"] == 0
    assert all(row["finished_at"] and row["version"] for row in history["history"])
    assert any(row["assignment"] == "Gate 2" for row in history["history"])
    assert len({row["batch"] for row in history["history"]}) == 1


def test_manager_remembers_holds_and_never_logs_secrets(batch, tmp_path):
    database, _, script = batch
    script.editorial_review.findings.append(script.editorial_review.findings[0])
    with pytest.raises(RuntimeError):
        weekly.run_weekly(database, None, tmp_path)
    weekly.upload_yt.upload_video.assert_not_called()
    assert "narrower thesis" in weekly.team.editorial_memory(database, 1)
    with pytest.raises(ValueError):
        with weekly.team.supervise(database):
            raise ValueError("secret-credential")
    history = weekly.team.overview(database)["history"]
    assert history[0]["status"] == "failed"
    assert "secret-credential" not in str(history)
    assert sum(row["status"] == "held" for row in history) == 3


def test_once_per_slot(batch, tmp_path):
    database, service, _ = batch
    for _ in range(2):
        assert weekly.run_weekly(database, None, tmp_path)["backup"] == "GitHub backup off"
    assert weekly.upload_yt.upload_video.call_count == 3
    calls = service.videos.return_value.update.call_args_list
    assert len(calls) == 3
    for row, call in zip(weekly.overview(database), calls):
        status = call.kwargs["body"]["status"]
        assert status["privacyStatus"] == "private" and status["publishAt"] == row["slot"]
        assert status["containsSyntheticMedia"] and not status["selfDeclaredMadeForKids"]
        assert row["phase"] == "scheduled" and row["video_id"] != 1


def test_schedule_only_takes_existing_render_and_leaves_other_slots_free(batch, tmp_path, monkeypatch):
    from yt_tier1_engine import preparation
    database, service, _ = batch
    vid = weekly._candidates(database)[0]
    with db._connect(database) as con:
        con.execute("UPDATE videos SET status='RENDERED' WHERE id=?", (vid,))
        con.execute("INSERT INTO script_packages (video_id,script_json,created_at) VALUES (?, '{}', ?)",
                    (vid, db._utc_now()))
    preparation._mark(database, vid, "ready")
    (tmp_path / str(vid)).mkdir()
    (tmp_path / str(vid) / "final.mp4").write_bytes(b"movie")
    monkeypatch.setattr("yt_tier1_engine.studio.quality", lambda *_: dict(issues=[], warnings=[], choice=1))
    monkeypatch.setattr(weekly, "ingest_topics", MagicMock(side_effect=AssertionError("Discovery")))
    monkeypatch.setattr(weekly.script_gen, "prepare_video", MagicMock(side_effect=AssertionError("Writing")))
    monkeypatch.setattr(weekly.render, "build_approved_video", MagicMock(side_effect=AssertionError("Render")))
    weekly.run_weekly(database, None, tmp_path, rendered_only=True)
    assert [r["phase"] for r in weekly.overview(database)] == ["scheduled", "open", "open"]
    assert service.videos.return_value.update.call_count == 1


def test_manager_skips_attack_research_before_generating_or_uploading(batch, tmp_path):
    database, _, _ = batch
    first = weekly._candidates(database)[0]
    with db._connect(database) as con:
        con.execute("UPDATE topics SET source_title=? WHERE id=(SELECT topic_id FROM videos WHERE id=?)",
                    ("Cryptanalysis research", first))
    result = weekly.run_weekly(database, None, tmp_path)
    assert result["held"] == [first]
    assert db.get_upload_record(database, first)["status"] == "DISCOVERED"
    assert first not in [call.args[1] for call in weekly.upload_yt.upload_video.call_args_list]


def test_unsupported_held(batch, tmp_path):
    database, _, script = batch
    script.editorial_review.findings[0].verdict = "uncertain"
    with pytest.raises(RuntimeError, match="eligible"):
        weekly.run_weekly(database, None, tmp_path)
    weekly.upload_yt.upload_video.assert_not_called()
    assert len(weekly._candidates(database)) == 1


def test_processing_resume(batch, tmp_path):
    database, service, _ = batch
    videos = service.videos.return_value
    videos.list.return_value.execute.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        weekly.run_weekly(database, None, tmp_path)
    videos.list.return_value.execute.side_effect = None
    weekly.run_weekly(database, None, tmp_path)
    assert weekly.upload_yt.upload_video.call_count == 3


def test_uncertain_upload_never_repeated(batch, tmp_path):
    database, _, _ = batch
    weekly.upload_yt.upload_video.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        weekly.run_weekly(database, None, tmp_path)
    with pytest.raises(RuntimeError, match="unconfirmed"):
        weekly.run_weekly(database, None, tmp_path)
    assert weekly.upload_yt.upload_video.call_count == 1


def test_one_click_uses_only_ready_backups_and_skips_failed_audio(batch, tmp_path, monkeypatch):
    from yt_tier1_engine import preparation, studio
    database, service, _ = batch
    ready = weekly._candidates(database)
    with db._connect(database) as con:
        con.execute("UPDATE videos SET status='SCRIPT_APPROVED' WHERE id>1")
        for vid in ready:
            con.execute("INSERT INTO preparation_items VALUES (?, 'ready', '', ?)", (vid, db._utc_now()))
    monkeypatch.setattr(preparation, "inventory", lambda *a: {"rendered": [], "ready": ready})
    monkeypatch.setattr(weekly, "ingest_topics", MagicMock(side_effect=AssertionError("discovery")))
    monkeypatch.setattr(weekly.script_gen, "prepare_video", MagicMock(side_effect=AssertionError("writing")))
    monkeypatch.setattr(studio, "quality", lambda *a: dict(issues=[], warnings=[], choice=2))
    monkeypatch.setattr(weekly.render, "check_release_media", MagicMock(
        side_effect=[weekly.render.MediaHold("Bad audio"), "OK", "OK", "OK"]))
    def build(video_id, visual_models, **kwargs):
        assert not visual_models
        folder = tmp_path / str(video_id)
        folder.mkdir()
        (folder / "final.mp4").write_bytes(b"render")
        db.transition_video(database, video_id, "RENDERED")
    monkeypatch.setattr(weekly.render, "build_approved_video", build)
    week = weekly.overview(database)[0]["slot"]
    result = weekly.run_weekly(database, None, tmp_path, from_reserve=True, week=week)
    assert result["scheduled"] == ready[1:]
    assert result["held"] == [ready[0]]
    assert service.videos.return_value.update.call_count == 3
    assert [c.args[1] for c in weekly.upload_yt.upload_video.call_args_list] == ready[1:]
    assert all(row["phase"] == "scheduled" for row in weekly.overview(database))
    with pytest.raises(ValueError, match="No approved"):
        weekly.run_weekly(database, None, tmp_path, from_reserve=True, week=week)
    assert weekly.upload_yt.upload_video.call_count == 3


def test_no_late_release(batch):
    _, service, _ = batch
    with pytest.raises(RuntimeError, match="past"):
        weekly._schedule(service, "channel", "x", "2000-01-01T11:00:00Z", "A technology story")
    service.videos.return_value.update.assert_not_called()


def test_vault_allowlist(tmp_path, monkeypatch):
    folder = tmp_path / "1"
    folder.mkdir()
    for name in (".env", "final.mp4", "captions.srt", "thumbnail_1.png", "thumbnail_2.png", "thumbnail_3.png"):
        (folder / name).write_text("example")
    monkeypatch.setattr(db, "get_script_package", lambda *a: "{}")
    monkeypatch.setattr(db, "get_asset_licenses", lambda *a: [])
    data = vault._archive(None, tmp_path, [{"video_id": 1, "phase": "scheduled"}])
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert set(archive.namelist()) == {"schedule.json", "1/script.json", "1/credits.json", "1/captions.srt",
                                          "1/thumbnail_1.png", "1/thumbnail_2.png", "1/thumbnail_3.png"}


def test_discovery_once_when_inventory_empty(batch, tmp_path, monkeypatch):
    database, _, _ = batch
    original = weekly._candidates(database)
    monkeypatch.setattr(weekly, "_candidates", MagicMock(side_effect=[[], original]))
    discover = MagicMock()
    monkeypatch.setattr(weekly, "ingest_topics", discover)
    weekly.run_weekly(database, None, tmp_path)
    discover.assert_called_once()
    assert len(db.uploaded_videos(database)) == 3


def test_private_snapshot_put(monkeypatch):
    from urllib.error import HTTPError
    monkeypatch.setenv("STORYFOUNDRY_VAULT_REPO", "owner/repo")
    monkeypatch.setenv("STORYFOUNDRY_VAULT_TOKEN", "fake")
    monkeypatch.setattr(vault, "_archive", lambda *a: b"snapshot")
    request = MagicMock(side_effect=[
        io.BytesIO(b'{"private":true,"full_name":"owner/repo"}'),
        HTTPError("url", 404, "missing", {}, None),
        io.BytesIO(b'{}'),
    ])
    monkeypatch.setattr(vault.urllib.request, "urlopen", request)
    assert "saved" in vault.backup(None, None, [{"slot": "2027-01-03"}])
    put = request.call_args.args[0]
    assert put.method == "PUT"
    assert put.full_url.startswith("https://api.github.com/repos/owner/repo/contents/weekly/2027-01-03-")


def test_git_login_requires_opt_in_and_matching_owner(monkeypatch):
    monkeypatch.setenv("STORYFOUNDRY_VAULT_REPO", "owner/repo")
    monkeypatch.delenv("STORYFOUNDRY_VAULT_TOKEN", raising=False)
    monkeypatch.delenv("STORYFOUNDRY_VAULT_AUTH", raising=False)
    run = MagicMock(return_value=SimpleNamespace(returncode=0, stdout="username=other\npassword=fake\n"))
    monkeypatch.setattr(vault.subprocess, "run", run)
    assert "skipped" in vault.backup(None, None, [])
    run.assert_not_called()
    monkeypatch.setenv("STORYFOUNDRY_VAULT_AUTH", "git")
    assert "skipped" in vault.backup(None, None, [])
    assert "username=owner" in run.call_args.kwargs["input"]
    run.return_value.stdout = "username=owner\npassword=fake\n"
    assert vault._git_token("owner") == "fake"


def test_public_backup_refused(monkeypatch):
    monkeypatch.setenv("STORYFOUNDRY_VAULT_REPO", "owner/repo")
    monkeypatch.setenv("STORYFOUNDRY_VAULT_TOKEN", "fake")
    request = MagicMock()
    request.return_value.__enter__.return_value = io.BytesIO(b'{"private":false}')
    monkeypatch.setattr(vault.urllib.request, "urlopen", request)
    assert "refused" in vault.backup(None, None, [])
    assert request.call_count == 1
