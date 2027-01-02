"""One bounded recut of a held documentary. Never schedules or uploads."""
import json
import math
from pathlib import Path
import re
import shutil
import tempfile

from . import db, illustrations, job_control, montage, production_check, render, script_gen, studio, team, upload_yt
from .tts import SceneAudio
from .visual_manager import VisualManager, alternatives


def fixable(detail):
    return all(re.fullmatch(r"Only \d+ of \d+ non-chart scenes have multiple distinct shots|"
                            r"Still image held for [\d.]+ seconds \(maximum 16\)", part)
               for part in detail.split(", "))


def eligible(database):
    with db._connect(database) as con:
        rows = con.execute("""SELECT v.id, w.detail FROM videos v
            JOIN weekly_production w ON w.video_id=v.id
            JOIN preparation_items p ON p.video_id=v.id
            WHERE w.phase='held' AND w.slot IS NULL AND p.stage='held'
            AND v.status IN ('RENDERED','QA_APPROVED') AND v.youtube_video_id IS NULL
            ORDER BY v.id""")
        return [dict(row) for row in rows if fixable(row["detail"])]


def validate(database, ids):
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 3 or any(type(i) != int for i in ids)
            or len(set(ids)) != len(ids) or not set(ids) <= {r["id"] for r in eligible(database)}):
        raise ValueError("Select up to three videos currently held for visual repair.")


def _targets(folder, script, edited):
    for scene in script.scenes:
        if scene.visual_type == "custom_chart":
            continue
        sid = scene.scene_id
        shots = []
        if sid in edited:
            record = json.loads((folder/"visuals"/f"edit_{sid}.json").read_bytes())
            shots = record["shots"]
            ends = [cut["frame"] for cut in shots[1:]] + [record["frames"]]
            if len(shots) >= 2 and not any(
                end - cut["frame"] > 16 * record["fps"] and cut["shot"] not in montage.stage.MODELS
                and Path(cut["shot"]).suffix.lower() != ".mp4" for cut, end in zip(shots, ends)
            ):
                continue
        yield scene, shots


def _recut(folder, active, script, report):
    visuals = folder/"visuals"
    manifest = folder/"motion_scenes.json"
    edited = set(json.loads(manifest.read_bytes()))
    targets = list(_targets(folder, script, edited))
    manager = VisualManager(len(targets))
    manager.remember_recent(active/"visuals")
    saved = json.loads((visuals/"shot_signatures.json").read_bytes())
    manager.stills.extend(saved["stills"])
    manager.clips.update(saved["clips"])
    manager.unresolved.update(saved["unresolved"])
    calls = failures = changed = 0
    for index, (scene, shots) in enumerate(targets, 1):
        job_control.checkpoint()
        sid = scene.scene_id
        report(f"Repairing scene {sid} ({index}/{len(targets)})", 5 + 75*(index-1)/len(targets))
        sound = folder/"audio"/f"scene_{sid}.mp3"
        seconds = render._probe_duration(sound)
        assets = []
        for shot in shots:
            name = shot["shot"]
            if name in montage.stage.MODELS:
                assets.append(name)
            else:
                path = Path(name)
                if not path.is_absolute() and not path.is_relative_to(active/"visuals"):
                    path = active/"visuals"/path
                assets.append(visuals/path.resolve().relative_to((active/"visuals").resolve()))
        if not assets:
            for stem, ext in (("stock","mp4"), ("commons","png"), ("scene","png"), ("illustrated","png")):
                base = visuals/f"{stem}_{sid}.{ext}"
                if base.is_file() and manager.fresh(base):
                    assets.append(base)
                    break
        needed = max(2, math.ceil(seconds/15))
        queries = [q for _, kind, q in montage.timeline(scene, seconds, script.selected_title)
                   if kind in ("illustration", "footage")]
        queries += [montage.physical_subject(scene, script.selected_title), *alternatives(scene.narration)]
        attempts = 0
        for query in queries:
            if len(assets) >= needed or calls >= 12 or attempts >= 2 or failures >= 3:
                break
            if not manager.new_subject(query, sid):
                continue
            job_control.checkpoint()
            calls += 1
            attempts += 1
            path = illustrations.generate(query, visuals)
            failures = 0 if path else failures + 1
            if path and path not in assets and manager.fresh(path):
                assets.append(path)
        insert = visuals/f"cutaway_{sid}.png"
        if len(assets) < needed and insert not in assets and insert.is_file() and manager.fresh(insert):
            assets.append(insert)
        if len(assets) < needed or seconds < 2 * len(assets):
            continue
        cuts = [(round(i*seconds*montage.FPS/len(assets)), asset) for i, asset in enumerate(assets)]
        visual = montage.encode_edit(visuals, sid, cuts, seconds, script.selected_title, report, manager)
        audio = SceneAudio(sid, sound, scene.narration, len(scene.narration), "cached")
        render._resume_segment(audio=audio, visual=visual, duration=seconds,
                               output_path=folder/"segments"/f"scene_{sid}.mp4")
        edited.add(sid)
        changed += 1
    if not changed:
        raise ValueError("No usable replacement shots")
    manifest.write_text(json.dumps(sorted(edited)), encoding="utf8")
    manager.save_signatures(visuals)
    issues = studio.check_mix(studio.shot_summary(folder),
                              sum(s.visual_type != "custom_chart" for s in script.scenes))
    if issues:
        return {"issues": issues}
    report("Rebuilding the master and verifying picture, audio and captions", 82)
    master, captions = folder/"final.mp4", folder/"captions.srt"
    render._concat_segments([folder/"segments"/f"scene_{s.scene_id}.mp4" for s in script.scenes], folder, master)
    report("Checking audio levels and captions", 90)
    render.check_release_media(master, captions, repair=True)
    render._verify_outputs(master, captions, [folder/f"thumbnail_{i}.png" for i in (1, 2, 3)])
    if not upload_yt._chapters([s.model_dump() for s in script.scenes], captions):
        raise ValueError("Caption timing needs review")
    report("Reviewing the repaired picture and thumbnail", 96)
    return studio.quality(folder, script)


def _promote(database, active, vid, history, candidate, manual):
    original = history/"original"
    with db._connect(database) as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("""SELECT v.status,v.qa_notes,v.qa_approved_at,v.synthetic_disclosure,
            v.made_for_kids,v.thumbnail_index,w.phase,w.detail,w.slot,p.stage,p.detail AS preparation_detail
            FROM videos v JOIN weekly_production w ON w.video_id=v.id
            LEFT JOIN preparation_items p ON p.video_id=v.id
            WHERE v.id=? AND v.youtube_video_id IS NULL""", (vid,)).fetchone()
        if not row or not (
            (manual and row["phase"] == "held" and row["stage"] == "held" and row["slot"] is None
             and fixable(row["detail"]) and row["status"] in ("RENDERED", "QA_APPROVED"))
            or (not manual and row["status"] == "RENDERED" and row["phase"] in ("rendering","preparing"))
        ):
            raise ValueError("Production state changed")
        (history/"before.json").write_text(json.dumps(dict(row)), encoding="utf8")
        if manual:
            con.execute("""UPDATE videos SET status='RENDERED',qa_notes='',qa_approved_at=NULL,
                synthetic_disclosure=NULL,made_for_kids=NULL,thumbnail_index=NULL,updated_at=?
                WHERE id=?""", (db._utc_now(), vid))
            con.execute("UPDATE weekly_production SET phase='repaired' WHERE video_id=?", (vid,))
            con.execute("""UPDATE preparation_items SET stage='ready',detail='Visual repair passed',
                        updated_at=? WHERE video_id=?""", (db._utc_now(), vid))
        active.rename(original)
        try:
            candidate.rename(active)
            con.commit()
        except BaseException:
            if active.exists():
                active.rename(candidate)
            original.rename(active)
            raise


def attempt(database, active, vid, script, audit, report, *, manual=False):
    try:
        if not (active/"segments").is_dir() or render._render_engine() != "ffmpeg":
            raise ValueError("FFmpeg segments required")
        root = active.parent/".repair_history"/str(vid)
        if not root.resolve().is_relative_to(active.parent.resolve()) or any(
                p.is_symlink() or getattr(p, "is_junction", lambda: False)() for p in active.rglob("*")):
            raise ValueError("Unexpected media path")
        root.mkdir(parents=True, exist_ok=True)
        history = Path(tempfile.mkdtemp(dir=root))
        with tempfile.TemporaryDirectory(dir=history) as temp:
            candidate = shutil.copytree(active, Path(temp)/"candidate")
            result = _recut(candidate, active, script, report)
            job_control.checkpoint()
            if not result["issues"]:
                _promote(database, active, vid, history, candidate, manual)
                team.decision(vid, "Visual repair", "Replacement passed release checks", role="judge")
                return result
            reason = ", ".join(result["issues"])
    except job_control.Stopped:
        raise
    except Exception as exc:
        reason = team.failure_summary(exc)
    team.decision(vid, "Visual repair", reason, "held", "judge")
    return audit


def retry(database, output, ids, progress):
    validate(database, ids)
    repaired, held = [], []
    with team.supervise(database, task="Retry held visuals") as outcome:
        for i, vid in enumerate(ids):
            job_control.checkpoint()
            percent = 0

            def report(message, value=None):
                nonlocal percent
                if value is not None:
                    percent = value
                progress(round((100*i + percent)/len(ids)), f"#{vid} · {message}")
            report("Verifying saved story and sources")
            try:
                validate(database, [vid])
                production_check._story(database, output, vid, db.get_upload_record(database, vid)["status"], "ffmpeg")
                script = script_gen.ScriptArtifact.model_validate_json(db.get_script_package(database, vid))
                audit = attempt(database, Path(output)/str(vid), vid, script, {"issues":["Held"]}, report, manual=True)
                (held if audit["issues"] else repaired).append(vid)
            except job_control.Stopped:
                raise
            except Exception as exc:
                team.decision(vid, "Visual retry", team.failure_summary(exc), "held", "judge")
                held.append(vid)
        if held:
            outcome["status"] = "warning"
        outcome["decision"] = f"Repaired {repaired}. Still held {held}."
    return dict(repaired=repaired, held=held)
