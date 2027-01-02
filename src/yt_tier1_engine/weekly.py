"""Opt-in local production. YouTube owns the clock after scheduling."""
import ctypes
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db, maintenance, render, script_gen, upload_yt, team, supervisor
from .ingest import ingest_topics
from .evidence import UnsupportedStory
from .job_control import checkpoint, Stopped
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
            if row and row["phase"] == "scheduled":
                result[-1]["shorts"] = [dict(item) for item in con.execute(
                    "SELECT * FROM story_shorts WHERE video_id=? ORDER BY slot", (row["video_id"],))]
    return result


def _candidates(database):
    with db._connect(database) as con:
        return [row[0] for row in con.execute("""
            SELECT v.id FROM videos v JOIN topics t ON v.topic_id=t.id
            JOIN audience_briefs b ON b.video_id=v.id
            WHERE v.status IN ('DISCOVERED','RESEARCHED') AND t.tier1_relevance_score >= 7
            AND v.id NOT IN (SELECT video_id FROM weekly_production)
            AND v.id NOT IN (SELECT video_id FROM preparation_items)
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


def _remote_video(service, channel, youtube_id, title, *, require_id):
    if not youtube_id:
        raise RuntimeError("Missing saved YouTube ID. Check Studio before continuing.")
    items = service.videos().list(part="snippet,status", id=youtube_id).execute()["items"]
    if len(items) != 1 or items[0].get("id", None if require_id else youtube_id) != youtube_id:
        raise RuntimeError("YouTube video ID differs from the saved upload. Check Studio.")
    video = items[0]
    status = video["status"]
    if video["snippet"]["channelId"] != channel or status["privacyStatus"] != "private":
        raise RuntimeError("Channel or visibility changed. Check Studio.")
    if video["snippet"].get("title") != title or title not in video["snippet"].get("tags", []):
        raise RuntimeError("Title or tags differ from the approved upload. Check Studio.")
    if status.get("containsSyntheticMedia") is False or status.get("selfDeclaredMadeForKids") is True:
        raise RuntimeError("Audience or synthetic disclosure changed. Check Studio.")
    return status


def _schedule(service, channel, youtube_id, slot, title, *, read_back=False):
    for attempt in range(21):
        checkpoint()
        status = _remote_video(service, channel, youtube_id, title, require_id=read_back)
        if status.get("publishAt"):
            if datetime.fromisoformat(status["publishAt"]) != datetime.fromisoformat(slot):
                raise RuntimeError("Studio has a different release time. Check it manually.")
        if status["uploadStatus"] in {"failed", "rejected", "deleted"}:
            raise RuntimeError("Video processing failed. Check Studio.")
        if status["uploadStatus"] == "processed":
            tracks = service.captions().list(part="snippet", videoId=youtube_id).execute()["items"]
            if any(t["snippet"].get("language") == "en" and t["snippet"].get("status") == "serving"
                   and t["snippet"].get("trackKind") != "ASR"
                   and not t["snippet"].get("isDraft") for t in tracks):
                if status.get("publishAt"):
                    return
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
    if read_back:
        confirmed = _remote_video(service, channel, youtube_id, title, require_id=True)
        if not confirmed.get("publishAt") or datetime.fromisoformat(confirmed["publishAt"]) != datetime.fromisoformat(slot):
            raise RuntimeError("YouTube did not confirm the release time. Resume to check the same upload.")


def _produce(database, config, output, vid, report, *, from_reserve=False):
    state = db.get_upload_record(database, vid)["status"]
    if from_reserve:
        if state not in {"SCRIPT_APPROVED", "RENDERED", "QA_APPROVED"}:
            raise RuntimeError("Production requires a reviewed reserve story.")
        config = None  # The saved storyboard is final. No writing or visual model calls.
    if state in {"DISCOVERED", "RESEARCHED"}:
        if supervisor.requires_editorial_review(db.get_dashboard_video(database, vid).topic_title):
            reason = "Attack research excluded from automatic production."
            team.decision(vid, "Topic review", reason, "held", "judge")
            _mark(database, vid, "held", reason)
            report(1, reason)
            return None
        script_gen.prepare_video(database_path=database, video_id=vid, config_path=config,
                                 api_key=os.getenv("GEMINI_API_KEY"), output_dir=output, require_excerpts=True,
                                 progress_callback=lambda p, m: report(p * .35, m))
        state = db.get_upload_record(database, vid)["status"]
    script = script_gen.ScriptArtifact.model_validate_json(db.get_script_package(database, vid))
    if not team.evaluate_script(vid, script):
        _mark(database, vid, "held", "Needs evidence or originality review")
        return None
    if state == "PACKAGED":
        checkpoint()
        db.transition_video(database, vid, "SCRIPT_APPROVED")
        state = "SCRIPT_APPROVED"
    if state == "SCRIPT_APPROVED":
        _mark(database, vid, "rendering")
        models = script_gen.load_config(config)["models"] if config else {}
        team.delegate("production", vid, "Assemble documentary", render.build_approved_video,
                      database_path=database, video_id=vid, output_dir=output,
                      visual_models=(script_gen.configured_model_chain(models["visual"], task="visual")
                                     if models.get("visual") else ()),
                      progress_callback=lambda p, m: report(35 + p * .45, m))
        state = db.get_upload_record(database, vid)["status"]
    if state not in {"RENDERED", "QA_APPROVED"}:
        raise RuntimeError(f"Review video #{vid} in state {state}.")
    report(81, "Checking final video, captions and thumbnails")
    folder = Path(output) / str(vid)
    captions = folder / "captions.srt"
    team.delegate("judge", vid, "Verify streams, captions and thumbnails", render._verify_outputs,
                  folder / "final.mp4", captions, [folder / f"thumbnail_{i}.png" for i in (1, 2, 3)])
    if from_reserve:
        report(82, "Checking caption coverage, loudness and peak audio")
        media = team.delegate("sound", vid, "Measure and correct the finished mix",
                              render.check_release_media, folder / "final.mp4", captions,
                              repair=state == "RENDERED")
        team.decision(vid, "Audio QA", media, role="judge")
    if not upload_yt._chapters([s.model_dump() for s in script.scenes], captions):
        team.decision(vid, "Gate 2", "Hold for caption or chapter timing review.", "held", "judge")
        _mark(database, vid, "held", "Review caption alignment or chapter timing")
        return None
    if (folder / "final.mp4").is_file():
        from .studio import quality
        audit = team.delegate("judge", vid, "Inspect rendered frames and thumbnail readability", quality, folder, script)
        if state == "RENDERED" and audit["issues"]:
            from . import visual_repair
            if visual_repair.fixable(", ".join(audit["issues"])) and (folder/"motion_scenes.json").exists():
                audit = visual_repair.attempt(database, folder, vid, script, audit,
                                              lambda msg, value=None: report(83, msg))
        if audit.get("shots"):
            counts = audit["shots"]
            team.decision(vid, "Visual mix", f"{counts.get('animated', 0)} 3D shots, "
                          f"{counts.get('illustrated', 0)} AI inserts, {counts.get('licensed', 0)} licensed shots",
                          role="judge")
        if audit["issues"]:
            reason = ", ".join(audit["issues"])
            team.decision(vid, "Visual quality", reason, "held", "judge")
            _mark(database, vid, "held", reason)
            return None
        team.decision(vid, "Visual quality", ", ".join(audit["warnings"]) or "Frame checks passed",
                      "warning" if audit["warnings"] else "completed", "judge")
    else:
        audit = None
    if state == "RENDERED":
        checkpoint()
        choice = audit["choice"] if audit else 1
        db.approve_rendered_video(database, vid, notes="Weekly automatic evidence and media checks",
                                  synthetic_disclosure=True, made_for_kids=False, thumbnail_index=choice)
        team.decision(vid, "Gate 2", f"Media checks passed. Selected thumbnail {choice}.", role="judge")
    return script


def recover(action, report, vid=None, *, slot=None):
    """Retry resumable stages only. Never wrap a YouTube or vault write."""
    import subprocess
    from .automation import IncompleteReview
    for attempt in range(3):
        checkpoint()
        try:
            return action()
        except (ValueError, RuntimeError, TimeoutError, subprocess.TimeoutExpired,
                script_gen.HTTPError, script_gen.genai.errors.APIError) as error:
            cause = error.__cause__ or error
            temporary = (isinstance(cause, (TimeoutError, subprocess.TimeoutExpired, script_gen.HTTPError))
                         or getattr(cause, "code", None) in (408, 429, 500, 502, 503, 504)
                         or "timed out" in str(error).lower())
            daily = str(error).startswith("Daily Gemini limit reached") and "(0/0)" not in str(error)
            if isinstance(error, (IncompleteReview, UnsupportedStory, render.MediaHold)) or attempt == 2 or not (
                    temporary or isinstance(error, ValueError) or (daily and slot)):
                raise
            delay = (30, 120)[attempt] if temporary else 1
            if daily:
                now = datetime.now()
                reset = (now+timedelta(days=1)).replace(hour=0, minute=0, second=2)
                delay = int((reset-now).total_seconds())
            if slot and datetime.now(UTC)+timedelta(seconds=delay, minutes=10) >= datetime.fromisoformat(slot):
                raise
            message = f"Retry {attempt+2}/3 in {delay}s from saved work ({team.failure_summary(error)})"
            team.decision(vid, "Recovery", message, "warning")
            report(message)
            for _ in range(delay):
                checkpoint()
                time.sleep(1)


def produce_one(database, config, output, vid, report, *, slot=None, from_reserve=False):
    try:
        return recover(lambda: _produce(database, config, output, vid, report, from_reserve=from_reserve),
                       lambda message: report(1, message), vid, slot=slot)
    except (render.MediaHold, UnsupportedStory) as exc:
        team.decision(vid, "Automatic review", str(exc), "held", "judge")
        _mark(database, vid, "held", str(exc))
        return None
    except script_gen.MissingSourceText:
        reason = "No readable source excerpts for Gate 1. Skipped packaging and writing."
        team.decision(vid, "Gate 1", reason, "held", "judge")
        _mark(database, vid, "held", reason)
        report(1, reason)
        return None
    except ValueError:
        team.decision(vid, "Production hold", "Validation failed after three attempts", "held")
        _mark(database, vid, "held", "Validation failed after three attempts")
        return None


def local_test(database, config, output, vid, report):
    """Exercise the production gates without reserving a slot or accessing YouTube."""
    from . import shorts
    if os.getenv("TTS_PROVIDER","").strip().lower() != "kokoro":
        raise RuntimeError("Local production testing requires Kokoro narration.")
    with db._connect(database) as con:
        if con.execute("SELECT 1 FROM weekly_production WHERE video_id=?", (vid,)).fetchone():
            raise ValueError("Use a story outside the weekly schedule.")
    record = db.get_upload_record(database, vid)
    if not record or record["status"] == "UPLOADED":
        raise ValueError("Choose a local, unpublished story.")
    with team.supervise(database) as outcome:
        script = produce_one(database, config, output, vid, report)
        if not script:
            outcome.update(status="held", decision="Check production team findings")
            return None
        folder = Path(output)/str(vid)
        report(88, "Checking a private upload without YouTube access")
        plan = team.delegate("publisher", vid, "Validate private upload locally without YouTube",
                             upload_yt.build_upload_plan, database, vid, output_dir=output, privacy="private")
        report(92, "Exporting up to three captioned Shorts")
        edits = recover(lambda: team.delegate("shorts", vid, "Export local Shorts", shorts.preview,
                                              folder, folder/"shorts", script, 3),
                        lambda message: report(92, message), vid)
        outcome["decision"] = f"Local rehearsal #{vid}, {len(edits)} Shorts. No upload or schedule."
        report(100, f"{plan.video_path} and {len(edits)} Shorts. No upload or schedule.")
        return plan


def run_weekly(database, config, output, progress=None, *, week=None, shorts_count=0,
               rendered_only=False, from_reserve=False, check_local=False):
    if from_reserve and (rendered_only or not week):
        raise ValueError("Confirm a specific production week for the reserve.")
    if type(shorts_count) is not int or shorts_count not in (0,2,3):
        raise ValueError("Select 0, 2 or 3 Shorts per documentary.")
    if week and week != overview(database)[0]["slot"]:
        raise RuntimeError("The production week changed. Refresh the schedule before starting.")
    # Request Windows idle-sleep prevention only while this worker is busy.
    awake = ctypes.windll.kernel32.SetThreadExecutionState if os.name == "nt" else None
    previous = awake(0x80000001) if awake else None
    try:
        inspection = None
        if check_local and (rendered_only or from_reserve):
            from . import production_check
            if progress:
                progress(0, "Checking local files, artwork and release tools")
            inspection = production_check.inspect(database, output)
        with team.supervise(database) as outcome:
            result = _run(database, config, output, progress, shorts_count,
                          rendered_only=rendered_only, from_reserve=from_reserve, inspection=inspection)
            outcome["decision"] = f"{len(result['held'])} held for review. {result['backup']}"
            if result["shorts_review"]:
                outcome["decision"] += f" Review Shorts for {result['shorts_review']}."
            if result["held"] or result["shorts_review"] or result["backup"] != BACKUP_SAVED:
                outcome["status"] = "warning"
            return result
    finally:
        if previous:
            awake(previous)


def _run(database, config, output, progress, shorts_count=0, *, rendered_only=False, from_reserve=False,
         inspection=None):
    progress = progress or (lambda p, m: None)
    rows = overview(database)
    pending = [row for row in rows if row["phase"] not in {"scheduled", "closed"}]
    reserve_mode = rendered_only or from_reserve
    if reserve_mode:
        from .preparation import inventory
        queues = inventory(database, output)
        candidates = queues["rendered"] + (queues["ready"] if from_reserve else [])
        reserved = [r for r in pending if r["video_id"] is not None]
        if reserved:
            team.decision(None, "Operator intervention", "Resuming an unfinished production.")
        for row in reserved:
            if row["phase"] == "uploading":
                raise RuntimeError(f"Check #{row['video_id']} in Studio. Previous upload unconfirmed. No duplicate sent.")
            if from_reserve and row["phase"] != "processing":
                with db._connect(database) as con:
                    if not con.execute("SELECT 1 FROM preparation_items WHERE video_id=? AND stage='ready'",
                                       (row["video_id"],)).fetchone():
                        raise RuntimeError("Earlier release requires separate review before this batch.")
                continue
            if row["phase"] not in {"uploading", "processing"} and (
                db.get_upload_record(database, row["video_id"])["status"] not in {"RENDERED", "QA_APPROVED"}
            ):
                raise RuntimeError("An earlier release still needs production. No new work started.")
        if inspection is not None:
            from . import production_check
            allowed = production_check.eligible(inspection, schedule=True, reserved=reserved)
            candidates = [vid for vid in allowed if vid in candidates]
        pending = reserved + [r for r in pending if r["video_id"] is None][:len(candidates)]
        pending.sort(key=lambda row: row["slot"])
        if not pending and not (shorts_count and any(r["phase"] == "scheduled" for r in rows)):
            if from_reserve:
                raise ValueError("No approved reserve stories with available release slots.")
            raise ValueError("No rendered videos with available release slots.")
    held = []
    discovered = False
    analytics = ""
    if pending:
        if not reserve_mode and os.getenv("TTS_PROVIDER", "").strip().lower() != "kokoro":
            raise RuntimeError("Weekly production requires local Kokoro narration.")
        progress(1, "Checking StoryFoundry authorization")
        service, channel = _connect_channel()
        progress(2, "Checking the last 28 days of YouTube performance")
        analytics = team.delegate("performance", None, "Refresh the 28-day audience report", maintenance.refresh_feedback,
            database, lambda p, m: progress(2 + round(p / 100), m))
        team.decision(None, "Performance feedback", analytics or "No analytics returned",
                      "warning" if not analytics or "unavailable" in analytics else "completed")
        progress(4, analytics)
        if not reserve_mode:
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
                if from_reserve and (not candidates or len(held) >= 3):
                    row.update(video_id=None, phase="open", detail="")
                    break
                if not reserve_mode and not candidates and not discovered and len(held) < 3:
                    discovered = True
                    recover(lambda: team.delegate("trends", None, "Discover new topics", ingest_topics,
                                  database_path=database, config_path=config, limit=10,
                                  gemini_api_key=os.getenv("GEMINI_API_KEY"),
                                  youtube_api_key=os.getenv("YOUTUBE_API_KEY"),
                                  sec_user_agent=os.getenv("SEC_USER_AGENT"),
                                  progress_callback=lambda p, m: progress(
                                      round(4 + index * 95 / len(pending)), m)),
                            lambda message: report(1, message), slot=slot)
                    candidates = _candidates(database)
                if not candidates or len(held) >= 3:
                    raise RuntimeError(f"No more eligible topics this run. Review held videos {held} or discover more.")
                vid = candidates.pop(0)
                with db._connect(database) as con:
                    if not con.execute("""INSERT INTO weekly_production(video_id,slot,phase)
                            VALUES(?,?,'preparing') ON CONFLICT(video_id) DO UPDATE
                            SET slot=excluded.slot,phase='preparing',detail=''
                            WHERE phase='repaired' AND slot IS NULL""", (vid, slot)).rowcount:
                        raise RuntimeError("Story already assigned. Refresh the production queue.")
            team.decision(vid, "Assign production", f"Prepare release for {slot}.")
            if rendered_only and db.get_upload_record(database, vid)["status"] not in {"RENDERED", "QA_APPROVED"}:
                raise RuntimeError("Rendered video state changed. No new production started.")
            if from_reserve and db.get_upload_record(database, vid)["status"] == "SCRIPT_APPROVED" and (
                    os.getenv("TTS_PROVIDER", "").strip().lower() != "kokoro"):
                raise RuntimeError("Weekly production requires local Kokoro narration.")
            script = produce_one(database, config, output, vid, report, slot=slot,
                                 from_reserve=from_reserve or inspection is not None)
            if script is None:
                if from_reserve:
                    from . import preparation
                    preparation._mark(database, vid, "held", "Automatic release checks failed")
                held.append(vid)
                vid = None
                continue
            report(84, "Uploading privately with thumbnail and English captions")
            team.delegate("seo", vid, "Validate metadata, citations and chapters",
                          upload_yt.build_upload_plan, database, vid, output_dir=output, privacy="private")
            checkpoint()
            _future(slot)
            with db._connect(database) as con:
                if not con.execute("""UPDATE weekly_production SET phase='uploading'
                        WHERE video_id=? AND slot=? AND phase IN ('preparing','rendering')""", (vid, slot)).rowcount:
                    raise RuntimeError("Another upload already started.")
            team.delegate("publisher", vid, "Upload privately with captions and thumbnail",
                          upload_yt.upload_video, database, vid, output_dir=output, service=service,
                                   tags=[script.selected_title, "technology", "documentary"], require_attachments=True)
            _mark(database, vid, "processing")
            break
        if vid is None:
            continue
        report(94, "Waiting for YouTube processing and English captions")
        youtube_id = db.get_upload_record(database, vid)["youtube_video_id"]
        title = script_gen.ScriptArtifact.model_validate_json(db.get_script_package(database, vid)).selected_title
        team.delegate("publisher", vid, "Confirm processing and schedule release",
                      _schedule, service, channel, youtube_id, slot, title, read_back=inspection is not None)
        _mark(database, vid, "scheduled", youtube_id)
        row.update(video_id=vid, phase="scheduled", detail=youtube_id)
    completed = [row for row in pending if row["phase"] == "scheduled"]
    if completed:
        with team.assignment("judge", None, "Reconcile the manager's release slots") as check:
            count = supervisor.verify_schedule(database, completed)
            check["decision"] = f"Verified {count} distinct scheduled YouTube IDs against the manager's plan."
    short_total = 0
    shorts_review = []
    if shorts_count:
        from .shorts import publish, records
        if not pending:
            service = None
        for row in rows:
            if row["phase"] != "scheduled" or datetime.fromisoformat(row["slot"]) <= datetime.now(UTC):
                continue
            progress(99, f"Creating and scheduling vertical edits for #{row['video_id']}")
            try:
                if service is None:
                    service, channel = _connect_channel()
                team.delegate("shorts", row["video_id"], "Edit and schedule vertical stories",
                    publish, database, output, row, shorts_count, service, channel)
            except Stopped:
                raise
            except Exception:
                # The documentary is scheduled. Preserve its backup even if an edit fails.
                shorts_review.append(row["video_id"])
            row["shorts"] = records(database,row["video_id"])
            scheduled = sum(item["phase"]=="scheduled" for item in row["shorts"])
            short_total += scheduled
            if scheduled < shorts_count and row["video_id"] not in shorts_review:
                shorts_review.append(row["video_id"])
    progress(99, "Saving the private backup")
    with team.assignment("storage", None, "Archive weekly deliverables") as archive:
        saved = backup(database, output, rows)
        archive.update(status="completed" if saved == BACKUP_SAVED else "warning", decision=saved)
    result = {"held": held, "scheduled": [row["video_id"] for row in completed],
              "backup": saved, "analytics": analytics, "shorts": short_total,
              "shorts_review": shorts_review}
    if completed and saved == BACKUP_SAVED:
        progress(99, "Verifying finished videos and clearing temporary clips")
        try:
            result["cleanup"] = team.delegate("storage", None, "Clean verified temporary files",
                                              maintenance.cleanup, database, output, service, channel)
        except Exception:
            result["cleanup"] = {"files": 0, "bytes": 0, "skipped": 1}
    return result
