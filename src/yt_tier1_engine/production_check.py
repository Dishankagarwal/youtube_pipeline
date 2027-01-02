"""Offline readiness for the dashboard. Never contacts a provider or authorizes a release."""
import csv
from datetime import date, timedelta
from importlib.util import find_spec
import json
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess

from . import channel_analyst, db, director, preparation, render, script_gen, team, upload_yt, visuals
from .job_control import checkpoint
from .supervisor import storyboard_reviews


def _present(path):
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def tools(output):
    media, voice, publishing, warnings = [], [], [], []
    engine = os.environ.get("RENDER_ENGINE", "ffmpeg").strip().lower()
    try:
        render._require_media_tools("kokoro")
    except (OSError, RuntimeError, subprocess.SubprocessError):
        media.append("Check FFmpeg, FFprobe and the H.264, MP3 and AAC encoders.")
    try:
        if os.environ.get("TTS_PROVIDER", "").strip().lower() != "kokoro":
            raise RuntimeError
        render._require_tts_credentials("kokoro")
        if not find_spec("torch"):
            raise RuntimeError
    except RuntimeError:
        voice.append("Select Kokoro and install its local voice dependencies.")
    try:
        if render._render_engine() == "remotion":
            _, root = render._require_remotion_tools()
            if not _present(root / "node_modules/@remotion/cli/package.json"):
                raise RuntimeError
    except (ValueError, RuntimeError):
        voice.append("Check the renderer selection and local Remotion installation.")
    if os.getenv("BG_MUSIC_PATH") and not _present(Path(os.environ["BG_MUSIC_PATH"])):
        voice.append("The configured background audio file is missing.")
    if os.getenv("STORYFOUNDRY_MOTION", "1") == "0":
        warnings.append("Motion editing is disabled. Static scenes may fail the visual review.")
    elif not find_spec("moderngl"):
        warnings.append("Local 3D shots are unavailable. Install the motion dependencies.")
    if not all(find_spec(m) for m in ("googleapiclient", "google_auth_oauthlib")):
        publishing.append("Install the YouTube dependencies.")
    client, token = upload_yt.youtube_credential_paths()
    if client.resolve() == token.resolve() or not (_present(client) or _present(token)):
        publishing.append("Check the YouTube desktop client and saved sign-in.")
    elif not _present(token):
        warnings.append("YouTube may ask you to sign in before scheduling.")
    free = None
    try:
        root = Path(output).resolve()
        volume = next(p for p in (root, *root.parents) if p.exists())
        free = shutil.disk_usage(volume).free
        if not volume.is_dir() or not os.access(volume, os.W_OK) or not free:
            raise OSError
        if free < 10 * 1024**3:
            warnings.append("Less than 10 GB free. Check storage before a long batch.")
    except OSError:
        media.append("The render drive is unavailable, full or read-only.")
    return dict(engine=engine, free_bytes=free, render_issues=media + voice,
                release_issues=media + publishing, warnings=warnings)


def _story(database, output, vid, status, engine):
    folder = Path(output) / str(vid)
    if folder.resolve() != Path(output).resolve() / str(vid):
        raise ValueError("Unexpected story folder.")
    raw = db.get_script_package(database, vid)
    if not raw or not _present(folder / "script.json"):
        raise ValueError("Missing approved script.")
    if json.loads(raw) != json.loads((folder / "script.json").read_text(encoding="utf8")):
        raise ValueError("The script file differs from the approved copy.")
    script = script_gen.ScriptArtifact.model_validate_json(raw)
    if not team.evaluate_script(vid, script):
        raise ValueError("The independent script review is incomplete.")
    dossier = json.loads(db.get_research_dossier(database, vid) or "{}")
    if not dossier or not _present(folder / "dossier.json") or (
            dossier != json.loads((folder / "dossier.json").read_text(encoding="utf8"))):
        raise ValueError("Research file missing or changed.")
    plan = director.prepare_shots(script, dossier)
    for asset in db.get_asset_licenses(database, vid):
        if not asset.commercial_ok or not asset.source_url or not asset.license_name or (
                asset.provider == "wikimedia_commons" and not asset.attribution):
            raise ValueError(f"Check the media credit for scene {asset.scene_id}.")
    if status == "SCRIPT_APPROVED":
        if engine == "ffmpeg" and any(s.fallback == "chart" for s in plan.shots) and not find_spec("matplotlib"):
            raise ValueError("Chart rendering needs Matplotlib.")
        visuals.prepare_art(script, folder)
    else:
        for name in ("final.mp4", "captions.srt", *(f"thumbnail_{i}.png" for i in (1, 2, 3))):
            if not _present(folder / name):
                raise ValueError(f"Missing or empty {name}.")
        if status == "QA_APPROVED":
            record = db.get_upload_record(database, vid)
            if record["synthetic_disclosure"] != 1 or record["made_for_kids"] != 0:
                raise ValueError("Audience or disclosure needs a manual release.")
    sparse = storyboard_reviews(script.scenes)
    return dict(scenes=len(plan.shots), local_cuts=sum(len(s.local_cuts) for s in plan.shots),
                sources=len({url for s in plan.shots for url in s.sources}),
                sparse=len(sparse), opening_sparse=1 in sparse, thumbnails=len(script.thumbnail_concepts))


def inspect(database, output, *, progress=None):
    result = tools(output)
    queues = preparation.inventory(database, output)
    with db._connect(database) as con:
        rows = con.execute("""SELECT v.id,v.status,w.phase FROM preparation_items p
            JOIN videos v ON v.id=p.video_id LEFT JOIN weekly_production w ON w.video_id=p.video_id
            WHERE p.stage='ready' AND v.status IN ('SCRIPT_APPROVED','RENDERED','QA_APPROVED')
              AND (w.phase IS NULL OR w.phase IN ('preparing','rendering','repaired'))
            ORDER BY v.id""").fetchall()
    stories, valid = [], set()
    for index, (vid, status, phase) in enumerate(rows):
        checkpoint()
        if progress:
            progress(round(95 * index / len(rows)), f"Checking local visuals and credits for #{vid}")
        story = dict(id=vid, title=db.get_dashboard_video(database, vid).topic_title, status=status)
        try:
            story.update(_story(database, output, vid, status, result["engine"]))
            if phase in (None, "repaired") and vid not in queues["ready"] + queues["rendered"]:
                raise ValueError("No usable research excerpts or eligible audience brief.")
            valid.add(vid)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            # Never forward model payloads, file paths or credentials.
            story["issue"] = (str(exc) if type(exc) is ValueError and len(str(exc)) < 120 else
                              "Check the local script, research and artwork files.")
        stories.append(story)
    tip = improvement(database)
    by_id = {row["id"]: row for row in stories}
    ready = [vid for vid in queues["ready"] if vid in valid]
    # Preserve the audience ranking for equally covered stories and all reserved releases.
    ready.sort(key=lambda vid: (tip["strategy"] == "opening" and by_id[vid]["opening_sparse"],
                                by_id[vid]["sparse"] / by_id[vid]["scenes"]))
    return dict(**result, stories=stories, checked_at=db._utc_now(),
                history=history(database), improvement=tip, ready=ready,
                rendered=[vid for vid in queues["rendered"] if vid in valid])


def eligible(report, *, schedule, reserved=()):
    if schedule and report["release_issues"]:
        raise RuntimeError(" ".join(report["release_issues"]))
    for row in reserved:
        if row["phase"] in {"preparing", "rendering"}:
            story = next((s for s in report["stories"] if s["id"] == row["video_id"]), None)
            if not story or story.get("issue"):
                raise RuntimeError("Repair the reserved story before resuming production.")
            if story["status"] == "SCRIPT_APPROVED" and report["render_issues"]:
                raise RuntimeError(" ".join(report["render_issues"]))
    ready = [] if report["render_issues"] else report["ready"]
    finished = report["rendered"] if schedule else []
    if not ready and not finished and not reserved and report["render_issues"]:
        raise RuntimeError(" ".join(report["render_issues"]))
    return finished + ready


def history(database):
    """Summarize completed local production work without counting rehearsals or cloud drafts."""
    with db._connect(database) as con:
        runs = con.execute("""SELECT batch,started_at,status,elapsed_ms FROM agent_work
            WHERE role='manager' AND assignment IN ('Coordinate weekly production','Render approved scripts only')
            AND status != 'running' ORDER BY id DESC LIMIT 3""").fetchall()
        result = []
        for run in runs:
            rows = con.execute("SELECT video_id,role,assignment,status FROM agent_work WHERE batch=?",
                               (run["batch"],)).fetchall()
            result.append(dict(start=run["started_at"], status=run["status"],
                seconds=round((run["elapsed_ms"] or 0) / 1000),
                rendered=len({vid for vid, role, task, status in rows if role == "production"
                              and status == "completed" and task in ("Assemble documentary", "Render from local approved script")}),
                scheduled=len({vid for vid, _, task, status in rows if task == "Confirm processing and schedule release"
                               and status == "completed"}),
                holds=len({vid for vid, _, _, status in rows if vid and status == "held"}),
                failed=sum(bool(vid) and status == "failed" for vid, _, _, status in rows),
                interventions=sum(task == "Operator intervention" for _, _, task, _ in rows)))
    return result


def _studio_rates(database):
    """Optional Studio CSV. Compare known documentaries only, with adequate exposure."""
    path = Path(database).with_name("studio_ctr.csv")
    rates = {}
    try:
        if date.fromtimestamp(path.stat().st_mtime) < date.today() - timedelta(days=14):
            return {}
        known = {key for _, key in db.uploaded_videos(database) if key}
        with path.open(encoding="utf-8-sig", newline="") as file:
            for row in csv.DictReader(file):
                key = row.get("Content")
                if key not in known:
                    continue
                try:
                    impressions = int(row["Impressions"].replace(",", ""))
                    rate = float(row["Impressions click-through rate (%)"].strip().rstrip("%"))
                except (KeyError, AttributeError, ValueError):
                    continue
                if impressions >= 500 and 0 <= rate <= 100:
                    rates[key] = rate
    except (OSError, ValueError, csv.Error):
        return {}
    return rates


def improvement(database):
    """One local experiment. Do not send viewer or revenue data to the preparation worker."""
    with db._connect(database) as con:
        review = channel_analyst.status(con)
    rates = _studio_rates(database)
    choice = dict(strategy=review["strategy"], reason=review["reason"],
                  instruction=review["instruction"], ctr_films=len(rates))
    if (len(rates) >= 3 and review["strategy"] == "baseline" and
            not review["reason"].startswith("Pause ") and median(rates.values()) - min(rates.values()) >= 1):
        choice.update(strategy="thumbnail",
                      reason="One documentary trails the channel sample median by at least one CTR point.",
                      instruction="Test a thumbnail with one clear subject and fewer words. Keep the title unchanged.")
    return choice
