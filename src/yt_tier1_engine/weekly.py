"""Opt-in local production. YouTube owns the clock after scheduling."""
import ctypes
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db, maintenance, render, script_gen, upload_yt
from .ingest import ingest_topics
from .job_control import checkpoint
from .vault import BACKUP_SAVED, backup

UTC = timezone.utc


def slots(now):
    local = now.astimezone(ZoneInfo("Asia/Kolkata")).date()
    saturday = local - timedelta(days=(local.weekday() - 5) % 7)
    eastern = ZoneInfo("America/New_York")
    for offset, hour in ((1, 11), (3, 17), (5, 17)):
        day = saturday + timedelta(days=offset)
        yield datetime(day.year, day.month, day.day, hour, tzinfo=eastern).astimezone(UTC)


def overview(database, now=None):
    now = now or datetime.now(UTC)
    result = []
    with db._connect(database) as con:
        for release in slots(now):
            slot = release.isoformat()
            row = con.execute("SELECT * FROM weekly_production WHERE slot=?", (slot,)).fetchone()
            if row and row["phase"] != "scheduled" and release <= now + timedelta(minutes=10):
                result.append(dict(row) | {"phase": "closed"})
                continue
            result.append(dict(row) if row else {
                "slot": slot, "phase": "open" if release > now + timedelta(minutes=10) else "closed",
                "video_id": None, "detail": "",
            })
    return result


def _candidates(database):
    with db._connect(database) as con:
        return [row[0] for row in con.execute("""
            SELECT v.id FROM videos v JOIN topics t ON v.topic_id=t.id
            JOIN audience_briefs b ON b.video_id=v.id
            WHERE v.status IN ('DISCOVERED','RESEARCHED') AND t.tier1_relevance_score >= 7
            AND v.id NOT IN (SELECT video_id FROM weekly_production)
            ORDER BY v.status='RESEARCHED' DESC, t.tier1_relevance_score DESC, v.id DESC
        """)]


def _mark(database, vid, phase, detail=""):
    with db._connect(database) as con:
        con.execute("""UPDATE weekly_production SET phase=?, detail=?,
                    slot=CASE WHEN ?='held' THEN NULL ELSE slot END WHERE video_id=?""",
                    (phase, detail, phase, vid))


def _connect_channel():
    from googleapiclient.discovery import build

    service = build("youtube", "v3", credentials=upload_yt.youtube_credentials(captions=True))
    channels = service.channels().list(part="snippet", mine=True).execute()["items"]
    if len(channels) != 1 or channels[0]["snippet"]["title"].casefold() != "storyfoundry":
        raise RuntimeError("Connect the StoryFoundry channel before starting weekly production.")
    return service, channels[0]["id"]


def _future(slot):
    if datetime.fromisoformat(slot) <= datetime.now(UTC) + timedelta(minutes=10):
        raise RuntimeError("Release time too close or past. Check Studio manually.")


def _schedule(service, channel, youtube_id, slot, title):
    for attempt in range(21):
        checkpoint()
        video = service.videos().list(part="snippet,status", id=youtube_id).execute()["items"][0]
        status = video["status"]
        if video["snippet"]["channelId"] != channel or status["privacyStatus"] != "private":
            raise RuntimeError("Channel or visibility changed. Check Studio.")
        if video["snippet"].get("title") != title or title not in video["snippet"].get("tags", []):
            raise RuntimeError("Title or tags differ from the approved upload. Check Studio.")
        if status.get("publishAt"):
            if datetime.fromisoformat(status["publishAt"]) != datetime.fromisoformat(slot):
                raise RuntimeError("Studio has a different release time. Check it manually.")
            return
        if status["uploadStatus"] in {"failed", "rejected", "deleted"}:
            raise RuntimeError("Video processing failed. Check Studio.")
        if status["uploadStatus"] == "processed":
            tracks = service.captions().list(part="snippet", videoId=youtube_id).execute()["items"]
            if any(t["snippet"].get("language") == "en" and t["snippet"].get("status") == "serving"
                   and t["snippet"].get("trackKind") != "ASR"
                   and not t["snippet"].get("isDraft") for t in tracks):
                break
        if attempt == 20:
            raise RuntimeError("Still processing privately. Resume later to verify captions and schedule.")
        for _ in range(15):
            checkpoint()
            time.sleep(1)
    checkpoint()
    _future(slot)
    updated = service.videos().update(part="status", body={
        "id": youtube_id, "status": {
            "privacyStatus": "private", "publishAt": slot,
            "selfDeclaredMadeForKids": False, "containsSyntheticMedia": True,
            **{key: status[key] for key in ("license", "embeddable", "publicStatsViewable") if key in status},
        },
    }).execute()["status"]
    if updated["privacyStatus"] != "private" or datetime.fromisoformat(updated["publishAt"]) != datetime.fromisoformat(slot):
        raise RuntimeError("Schedule unconfirmed. Check Studio.")


def _supported(script):
    review = script.editorial_review
    return (review and review.status == "checked" and not script.originality_checks
            and script.scenes and script.source_urls
            and all(f.verdict == "supported" for f in review.findings)
            and {f.scene_id for f in review.findings} == {0, *(s.scene_id for s in script.scenes)})


def _produce(database, config, output, vid, report):
    state = db.get_upload_record(database, vid)["status"]
    if state in {"DISCOVERED", "RESEARCHED"}:
        script_gen.prepare_video(database_path=database, video_id=vid, config_path=config,
                                 api_key=os.getenv("GEMINI_API_KEY"), output_dir=output,
                                 progress_callback=lambda p, m: report(p * .35, m))
        state = db.get_upload_record(database, vid)["status"]
    script = script_gen.ScriptArtifact.model_validate_json(db.get_script_package(database, vid))
    if not _supported(script):
        _mark(database, vid, "held", "Needs evidence or originality review")
        return None
    if state == "PACKAGED":
        checkpoint()
        db.transition_video(database, vid, "SCRIPT_APPROVED")
        state = "SCRIPT_APPROVED"
    if state == "SCRIPT_APPROVED":
        _mark(database, vid, "rendering")
        render.build_approved_video(database_path=database, video_id=vid, output_dir=output,
                                    progress_callback=lambda p, m: report(35 + p * .45, m))
        state = db.get_upload_record(database, vid)["status"]
    if state not in {"RENDERED", "QA_APPROVED"}:
        raise RuntimeError(f"Review video #{vid} in state {state}.")
    report(81, "Checking final video, captions and thumbnails")
    folder = Path(output) / str(vid)
    captions = folder / "captions.srt"
    render._verify_outputs(folder / "final.mp4", captions, [folder / f"thumbnail_{i}.png" for i in (1, 2, 3)])
    if not upload_yt._chapters([s.model_dump() for s in script.scenes], captions):
        _mark(database, vid, "held", "Review caption alignment or chapter timing")
        return None
    if state == "RENDERED":
        checkpoint()
        choice = min((1, 2, 3), key=lambda i: sum(f"Thumbnail {i} " in flag for flag in script.packaging_checks))
        db.approve_rendered_video(database, vid, notes="Weekly automatic evidence and media checks",
                                  synthetic_disclosure=True, made_for_kids=False, thumbnail_index=choice)
    return script


def run_weekly(database, config, output, progress=None, *, week=None):
    if week and week != overview(database)[0]["slot"]:
        raise RuntimeError("The production week changed. Refresh the schedule before starting.")
    # Request Windows idle-sleep prevention only while this worker is busy.
    awake = ctypes.windll.kernel32.SetThreadExecutionState if os.name == "nt" else None
    previous = awake(0x80000001) if awake else None
    try:
        return _run(database, config, output, progress)
    finally:
        if previous:
            awake(previous)


def _run(database, config, output, progress):
    progress = progress or (lambda p, m: None)
    rows = overview(database)
    pending = [row for row in rows if row["phase"] not in {"scheduled", "closed"}]
    held = []
    discovered = False
    analytics = ""
    if pending:
        if os.getenv("TTS_PROVIDER", "").strip().lower() != "kokoro":
            raise RuntimeError("Weekly production requires local Kokoro narration.")
        progress(1, "Checking StoryFoundry authorization")
        service, channel = _connect_channel()
        progress(2, "Checking the last 28 days of YouTube performance")
        analytics = maintenance.refresh_feedback(
            database, lambda p, m: progress(2 + round(p / 100), m))
        progress(4, analytics)
        candidates = _candidates(database)
    for index, row in enumerate(pending):
        checkpoint()
        slot, vid = row["slot"], row["video_id"]
        _future(slot)
        if row["phase"] == "uploading":
            raise RuntimeError(f"Check #{vid} in Studio. Previous upload unconfirmed. No duplicate sent.")

        def report(percent, message):
            progress(round(4 + (index * 95 + percent * .95) / len(pending)), f"#{vid} · {message}")

        while row["phase"] != "processing":
            checkpoint()
            if vid is None:
                if not candidates and not discovered and len(held) < 3:
                    discovered = True
                    ingest_topics(database_path=database, config_path=config, limit=10,
                                  gemini_api_key=os.getenv("GEMINI_API_KEY"),
                                  youtube_api_key=os.getenv("YOUTUBE_API_KEY"),
                                  sec_user_agent=os.getenv("SEC_USER_AGENT"),
                                  progress_callback=lambda p, m: progress(
                                      round(4 + index * 95 / len(pending)), m))
                    candidates = _candidates(database)
                if not candidates or len(held) >= 3:
                    raise RuntimeError(f"No more eligible topics this run. Review held videos {held} or discover more.")
                vid = candidates.pop(0)
                with db._connect(database) as con:
                    con.execute("INSERT INTO weekly_production(video_id,slot,phase) VALUES(?,?,'preparing')",
                                (vid, slot))
            script = _produce(database, config, output, vid, report)
            if script is None:
                held.append(vid)
                vid = None
                continue
            report(84, "Uploading privately with thumbnail and English captions")
            upload_yt.build_upload_plan(database, vid, output_dir=output, privacy="private")
            checkpoint()
            _future(slot)
            with db._connect(database) as con:
                if not con.execute("""UPDATE weekly_production SET phase='uploading'
                        WHERE video_id=? AND slot=? AND phase IN ('preparing','rendering')""", (vid, slot)).rowcount:
                    raise RuntimeError("Another upload already started.")
            upload_yt.upload_video(database, vid, output_dir=output, service=service,
                                   tags=[script.selected_title, "technology", "documentary"], require_attachments=True)
            _mark(database, vid, "processing")
            break
        report(94, "Waiting for YouTube processing and English captions")
        youtube_id = db.get_upload_record(database, vid)["youtube_video_id"]
        title = script_gen.ScriptArtifact.model_validate_json(db.get_script_package(database, vid)).selected_title
        _schedule(service, channel, youtube_id, slot, title)
        _mark(database, vid, "scheduled", youtube_id)
        row.update(video_id=vid, phase="scheduled", detail=youtube_id)
    progress(99, "Saving the private backup")
    saved = backup(database, output, rows)
    result = {"held": held, "backup": saved, "analytics": analytics}
    if pending and saved == BACKUP_SAVED:
        progress(99, "Verifying finished videos and clearing temporary clips")
        try:
            result["cleanup"] = maintenance.cleanup(database, output, service, channel)
        except Exception:
            result["cleanup"] = {"files": 0, "bytes": 0, "skipped": 1}
    return result
