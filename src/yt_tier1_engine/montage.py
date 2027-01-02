"""Edit approved narration into shots, without generating more dialogue."""
import hashlib
import json
import logging
from pathlib import Path
import re
import subprocess

from . import director, stage
from .director import MATCH
from .visuals import SceneVisual

LOG = logging.getLogger(__name__)
FPS = 30
SIZE = (1280, 720)


def timeline(scene, duration, title):
    """Time cues by spoken word position, avoiding flash cuts and short tails."""
    words = re.findall(r"\w+", scene.narration.lower())
    line = " ".join(words)
    frames = max(1, round(duration * FPS))
    cuts = {}
    for beat in getattr(scene.direction, "beats", [])[:16]:
        cue = " ".join(re.findall(r"\w+", beat.cue.lower()))
        if not cue or not beat.subject.strip():
            continue
        pos = (" " + line + " ").find(" " + cue + " ")
        if pos >= 0:
            start = round(frames * len(line[:pos].split()) / max(1, len(words)))
            cuts[start] = (beat.shot, beat.subject[:200])
    if len(cuts) < 2:
        pos = 0
        for sentence in re.split(r"(?<=[.?!])\s+", scene.narration.lower()):
            start = round(frames * pos / max(1, len(words)))
            pos += len(re.findall(r"\w+", sentence))
            hits = [(m.start(), key) for key, pattern in MATCH if (m := re.search(pattern, sentence))]
            model = min(hits, default=(0, None))[1]
            if "storage is full" in sentence:
                model = "screen"
            elif "storage bar" in sentence:
                model = "phone"
            elif "make room" in sentence:
                model = "transfer"
            elif re.search(r"\b(?:pictures|a picture)\b", sentence):
                model = "camera"
            if model:
                cuts.setdefault(start, (model, ""))
    cuts.setdefault(0, ("footage", ""))
    result = []
    for start, (kind, query) in sorted(cuts.items()):
        if result and (start - result[-1][0] < 1.1 * FPS or frames-start < 2 * FPS):
            continue
        if result and result[-1][1:] == (kind, query):
            continue
        result.append((start, kind, query))
    return result


def encode(path, cuts, frames, seed, report):
    """Stream each shot once. FFmpeg decodes real assets and encodes the final edit."""
    raw = ["-f", "rawvideo", "-s", "1280x720", "-pix_fmt", "rgb24", "-r", str(FPS)]
    ffmpeg = ["ffmpeg", "-nostdin", "-loglevel", "error"]
    gpu = None
    temp = path.with_suffix(".part.mp4")
    try:
        if any(isinstance(asset, str) for _, asset in cuts):
            try:
                gpu = stage.Stage(*SIZE)
            except Exception as exc:
                raise RuntimeError(f"Local 3D stage unavailable: {exc}") from exc
        with subprocess.Popen([*ffmpeg, *raw, "-i", "pipe:0", "-an", "-c:v", "libx264",
                               "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p",
                               "-y", str(temp)], stdin=subprocess.PIPE) as writer:
            for i, (start, asset) in enumerate(cuts):
                count = (cuts[i+1][0] if i+1 < len(cuts) else frames) - start
                report(f"Shot {i+1}/{len(cuts)} · {asset.name if isinstance(asset, Path) else asset}")
                if isinstance(asset, str):
                    for f in range(count):
                        writer.stdin.write(gpu.frame(asset, f/max(1, count-1), seed+i))
                else:
                    vf = ("scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,"
                          "setsar=1,fps=30,tpad=stop_mode=clone:stop_duration=600")
                    with subprocess.Popen([*ffmpeg, "-i", str(asset), "-vf", vf, "-frames:v",
                                           str(count), "-an", *raw, "pipe:1"], stdout=subprocess.PIPE) as reader:
                        for _ in range(count):
                            buf = reader.stdout.read(SIZE[0]*SIZE[1]*3)
                            if len(buf) != SIZE[0]*SIZE[1]*3:
                                raise RuntimeError(f"Incomplete footage: {asset.name}")
                            writer.stdin.write(buf)
                    if reader.returncode:
                        raise RuntimeError(f"Could not decode {asset.name}")
        if writer.returncode:
            raise RuntimeError("Shot encoding failed")
        temp.replace(path)
    finally:
        if gpu:
            gpu.close()
        temp.unlink(missing_ok=True)


def physical_subject(scene, title):
    """Old card copy is editorial text. Give the illustrator a physical scene instead."""
    brief = getattr(scene, "visual_brief", "").strip()
    context = (scene.narration + " " + title).lower()
    if re.search(r"\b(google docs|word processor|collaborative editing|document editing)\b", context):
        return ("side profile of two editors comparing revisions at a shared workstation",
                "night shift in an editorial office, rows of laptop backs beyond glass",
                "macro view of a worn delete key beside a moving cursor control wheel",
                "remote collaborator wearing headphones at a sunlit home workstation",
                "overhead view of colleagues working around a long table, laptops angled away",
                "close detail of ethernet cables connecting office workstations")[scene.scene_id % 6]
    if re.search(r"\b(dating apps?|hinge dating|online dating|dating profiles?)\b", context):
        return ("two adults meeting outside a cafe, candid street photography",
                "portrait session for a dating profile, photographer seen from behind",
                "quiet restaurant table for two, one empty chair, dusk",
                "commuter checking a dating app, reflection in a train window from behind",
                "two friends choosing profile photos together, seated on a couch")[scene.scene_id % 5]
    if scene.visual_type == "stock_video":
        if not re.search(r"\b(chart|graph|diagram|document|screenshot|table|map|sign|warning)\b", brief, re.I):
            return brief[:90]
    if scene.visual_type != "callout_card":
        return ""
    if re.search(r"\b(phone|iphone|icloud|smartphone)\b", context):
        if "concert" in scene.narration.lower():
            return "silhouettes holding smartphones at a concert, stage spotlights in purple haze"
        if "kitchen" in scene.narration.lower():
            return "family gathered around a kitchen table with phones, overhead view, warm evening light"
        if re.search(r"\b(price|prices|cost|costs|subscriptions?)\b", brief, re.I):
            return "a phone face down and groups of stacked coins on a walnut desk, macro side view"
        return ("traveler holding a smartphone facing away from camera, night train window reflections",
                "back of smartphone framing an alpine lake, hands in foreground, early mist",
                "overhead view of a smartphone face down among printed landscape photos and camera gear"
                )[scene.scene_id % 3]
    return ""


def edit(scene, title, duration, visual, folder, report, resolve=None, manager=None, shot=None):
    from .visual_manager import VisualManager

    sid = scene.scene_id
    if scene.visual_type == "custom_chart":
        return SceneVisual(sid, visual.media_path, visual.is_video) if visual.cutaway else visual
    manager = manager or VisualManager(1)
    planned = timeline(scene, duration, title)
    text = scene.narration.casefold()
    beats = shot.local_cuts if shot and shot.fallback else director.local_cuts(scene)
    local = [(round(duration * FPS * text.index(b.cue) / max(1, len(text))), b.shot, "")
             for b in beats if b.cue in text and b.shot in stage.MODELS]
    cuts = manager.plan(scene, duration, visual, planned, sorted(local),
                        physical_subject(scene, title), resolve or (lambda *_: None), FPS)
    if not cuts or (len(cuts) == 1 and cuts[0][1] == visual.media_path and not visual.is_video):
        report("No matching shots · retaining evidence artwork")
        return visual
    return encode_edit(folder, sid, cuts, duration, title, report, manager)


def encode_edit(folder, sid, cuts, duration, title, report, manager):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"edit_{sid}.mp4"
    frames = max(1, round(duration * FPS))
    plan = [{"frame": start, "shot": str(asset.relative_to(folder))
             if isinstance(asset, Path) and asset.is_relative_to(folder) else str(asset)}
            for start, asset in cuts]
    digest = hashlib.sha256(json.dumps([plan, frames, title]).encode())
    for file in (Path(__file__), Path(stage.__file__), Path(stage.__file__).with_suffix(".glsl"),
                 *(asset for _,asset in cuts if isinstance(asset, Path))):
        with file.open("rb") as handle:
            digest.update(hashlib.file_digest(handle, "sha256").digest())
    marker = path.with_suffix(".json")
    info = json.dumps(dict(key=digest.hexdigest(), frames=frames, fps=FPS, shots=plan), indent=2)
    if not (marker.exists() and marker.read_text() == info and path.exists() and path.stat().st_size
            and _complete(path, frames)):
        marker.unlink(missing_ok=True)
        encode(path, cuts, frames, sid, report)
        marker.write_text(info)
    manager.commit(sid, cuts)
    return SceneVisual(sid, path, True, edited=True)


def _complete(path, frames):
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                            "-show_entries", "stream=nb_frames", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True)
    return probe.returncode == 0 and probe.stdout.strip() == str(frames)


def assemble(script, visuals, durations, folder, database, video_id, report):
    from . import illustrations, studio
    from .visual_manager import VisualManager
    from .visuals import fetch_stock_clip

    lengths = [durations[s.scene_id] for s in script.scenes if s.visual_type != "custom_chart"]
    manager = VisualManager(len(lengths), sum(lengths))
    manager.remember_recent(folder)
    plan = {shot.scene_id: shot for shot in getattr(getattr(script, "creative_plan", None), "shots", [])}
    seen = set()
    for visual in visuals.values():
        if visual.media_path and visual.media_path.stem.startswith(("stock_", "commons_")):
            studio.repeated_media(visual.media_path, seen)
    for index, scene in enumerate(script.scenes):
        sid = scene.scene_id
        searches = 0

        def progress(message):
            report(59 + round(7*index/len(script.scenes)), f"Scene {sid} · {message}")

        def resolve(kind, query):
            nonlocal searches
            if kind == "illustration":
                progress("Preparing original scene artwork")
                path = illustrations.generate(query, folder)
            else:
                if searches >= 2:
                    return None
                searches += 1
                progress("Sourcing " + query)
                key = hashlib.sha256(query.encode()).hexdigest()[:16]
                path = fetch_stock_clip(database_path=database, video_id=video_id, scene_id=sid,
                                        query=query, output_dir=folder/key)
            if path and not studio.repeated_media(path, seen):
                return path
            return None

        try:
            visuals[sid] = edit(scene, script.selected_title, durations[sid], visuals[sid],
                                folder, progress, resolve, manager, plan.get(sid))
        except (RuntimeError, BrokenPipeError) as exc:
            LOG.warning("Scene %s retaining original visual: %s", sid, exc)
            progress("Motion unavailable · retaining original visual")
    manager.save_signatures(folder)


def preview(run, sid):
    from .render import _probe_duration, render_scene_segment
    from .script_gen import ScriptArtifact
    from .tts import SceneAudio

    story = ScriptArtifact.model_validate_json((run/"script.json").read_bytes())
    scene = next((s for s in story.scenes if s.scene_id == sid), None)
    if not scene:
        raise ValueError(f"No scene {sid}")
    folder = run.parent.parent/"motion-preview"/run.name
    source = run/"audio"/f"scene_{sid}.mp3"
    duration = _probe_duration(source)
    cached = next((p for p in (run/"visuals"/f"stock_{sid}.mp4", run/"visuals"/f"commons_{sid}.png",
                               run/"visuals"/f"scene_{sid}.png") if p.exists()), None)
    visual = edit(scene, story.selected_title, duration, SceneVisual(sid, cached, bool(cached and cached.suffix == ".mp4")),
                  folder, lambda msg: print(msg, flush=True))
    if not visual.edited:
        raise ValueError("No local 3D sequence available for this scene.")
    return render_scene_segment(audio=SceneAudio(sid, source, scene.narration, len(scene.narration), "cached"),
                                visual=visual, duration=duration, output_path=folder/f"scene_{sid}.mp4")
