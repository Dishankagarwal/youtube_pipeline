"""Edit approved narration into shots, without generating more dialogue."""
import hashlib
import json
import logging
from pathlib import Path
import re
import subprocess

from . import stage
from .visuals import SceneVisual

LOG = logging.getLogger(__name__)
FPS = 30
SIZE = (1280, 720)
# Legacy scripts have no cues. Prefer a matching object to an unrelated stock symbol.
MATCH = (
    ("compare", r"two (different |separate )?(readings|limits|numbers|capacities)"),
    ("receipt", r"\b(subscription|bill|costs?|fees?|receipt|price)\b"),
    ("payment", r"\b(buy|purchase|credit card|payment|pay)\b"),
    ("printer", r"\b(printers?|printing|ink|cartridges?)\b"),
    ("camera", r"\b(camera|lens|photos?|pictures?)\b"),
    ("servers", r"\b(cloud|icloud|servers?|data centers?|network|internet)\b"),
    ("wafer", r"\b(wafers?|euv|duv|lithography|semiconductors?|foundry|fabs?)\b"),
    ("transfer", r"make room|free up|delet|offload|backups?|sync"),
    ("screen", r"storage (is|bar|full)|storage warning"),
    ("handset", r"iphone|phone|handset"),
    ("chip", r"\b(ai|processor|chips?|silicon|cpu|gpu|memory|hardware)\b"),
)


def timeline(scene, duration, title):
    """Time cues by spoken word position, avoiding flash cuts and short tails."""
    words = re.findall(r"\w+", scene.narration.lower())
    line = " ".join(words)
    frames = max(1, round(duration * FPS))
    cuts = {}
    for beat in getattr(scene.direction, "beats", [])[:8]:
        cue = " ".join(re.findall(r"\w+", beat.cue.lower()))
        if not cue or not beat.subject.strip():
            continue
        pos = (" " + line + " ").find(" " + cue + " ")
        if pos >= 0:
            start = round(frames * len(line[:pos].split()) / max(1, len(words)))
            cuts[start] = (beat.shot, beat.subject[:90])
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
            elif re.search(r"\bpictures?\b", sentence):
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
    # Fill long holds only with other relevant shots.
    context = (scene.narration + " " + title).lower()
    options = [key for key, pattern in MATCH if re.search(pattern, context)]
    output = []
    for i, (start, kind, query) in enumerate(result):
        end = result[i+1][0] if i+1 < len(result) else frames
        output.append((start, kind, query))
        while end-start > 9*FPS:
            other = [k for k in options if k not in {kind, result[(i+1) % len(result)][1]}]
            if not other and end-start > 12*FPS:
                other = [k for k in options if k != kind]
            if not other:
                break
            start += min(6*FPS, (end-start)//2)
            kind = other[(scene.scene_id+i+len(output)) % len(other)]
            output.append((start, kind, ""))
    return output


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
    if scene.visual_type == "stock_video":
        if not re.search(r"\b(chart|graph|diagram|document|screenshot|table|map|sign|warning)\b", brief, re.I):
            return brief[:90]
    if scene.visual_type != "callout_card":
        return ""
    context = (scene.narration + " " + title).lower()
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


def edit(scene, title, duration, visual, folder, report, resolve=None):
    sid = scene.scene_id
    if scene.visual_type == "custom_chart":
        return visual
    cuts = []
    used = set()
    base = visual.media_path
    if base and base.stem.startswith(("stock_", "commons_")):
        available = [base]
    else:
        available = []
    options = [key for key, pattern in MATCH if re.search(pattern, scene.narration+" "+title, re.I)]
    for start, kind, query in timeline(scene, duration, title):
        asset = kind
        if kind in {"footage", "illustration"}:
            asset = available.pop() if available and kind=="footage" else None
            if not asset and resolve and query:
                asset = resolve(kind, query)
            if not asset or asset in used:
                asset = next((model for model in options if model not in used
                              and re.search(dict(MATCH)[model], query or scene.narration, re.I)), None)
            if not asset:
                continue
        if cuts and start-cuts[-1][0] < FPS:
            continue
        if asset in used and start-cuts[-1][0] < 4*FPS:
            continue
        if cuts and cuts[-1][1] == asset:
            continue
        used.add(asset)
        cuts.append((start if cuts else 0, asset))
    if available and not cuts:
        cuts = [(0, available[0])]
    if cuts == [(0, base)] and not visual.is_video:
        return visual
    if not cuts:
        report("No matching shots · using evidence artwork")
        return visual
    # Gemini sometimes supplies only a scene brief. Use the physical setting
    # for a single short insert, never a generated chart or source document.
    brief = physical_subject(scene, title)
    if (resolve and brief and duration >= 9
            and not any(b.shot == "illustration" for b in getattr(scene.direction, "beats", []))):
        start, end, original = max(
            ((f, cuts[i+1][0] if i+1 < len(cuts) else round(duration*FPS), a)
             for i,(f,a) in enumerate(cuts)), key=lambda span: span[1]-span[0])
        if end-start >= 5*FPS:
            insert = resolve("illustration", brief[:90])
            if insert:
                boundary = start + (end-start-3*FPS)//2
                cuts.extend([(boundary, insert), (boundary+3*FPS, original)])
                cuts.sort(key=lambda pair: pair[0])
    # Keep reviewed evidence and navigation steps visible once, without a slide loop.
    if base and (scene.visual_type == "primary_doc" or
                 (scene.key_takeaway or "").lower().startswith("settings /")):
        if duration < 7:
            return visual
        following = [cut for cut in cuts if cut[0] >= 7*FPS]
        first = next(cut[1] for cut in reversed(cuts) if cut[0] <= 5*FPS)
        cuts = [(0, base), (5*FPS, first)] + following
        cuts = [cut for i,cut in enumerate(cuts) if not i or cut[1] != cuts[i-1][1]]
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"edit_{sid}.mp4"
    frames = max(1, round(duration * FPS))
    plan = [{"frame": start, "shot": str(asset)} for start, asset in cuts]
    digest = hashlib.sha256(json.dumps([plan, frames, title]).encode())
    for file in (Path(__file__), Path(stage.__file__), Path(stage.__file__).with_suffix(".glsl"),
                 *(asset for _,asset in cuts if isinstance(asset, Path))):
        with file.open("rb") as handle:
            digest.update(hashlib.file_digest(handle, "sha256").digest())
    marker = path.with_suffix(".json")
    info = json.dumps(dict(key=digest.hexdigest(), shots=plan), indent=2)
    if not (marker.exists() and marker.read_text() == info and path.exists() and path.stat().st_size
            and _complete(path, frames)):
        marker.unlink(missing_ok=True)
        encode(path, cuts, frames, sid, report)
        marker.write_text(info)
    return SceneVisual(sid, path, True, edited=True)


def _complete(path, frames):
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                            "-show_entries", "stream=nb_frames", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True)
    return probe.returncode == 0 and probe.stdout.strip() == str(frames)


def assemble(script, visuals, durations, folder, database, video_id, report):
    from . import illustrations, studio
    from .visuals import fetch_stock_clip

    seen = set()
    for visual in visuals.values():
        if visual.media_path and visual.media_path.stem.startswith(("stock_", "commons_")):
            studio.repeated_media(visual.media_path, seen)
    for index, scene in enumerate(script.scenes):
        sid = scene.scene_id
        attempts = {"footage": 2, "illustration": 1}

        def progress(message):
            report(59 + round(7*index/len(script.scenes)), f"Scene {sid} · {message}")

        def resolve(kind, query):
            if not attempts[kind]:
                return None
            attempts[kind] -= 1
            if kind == "illustration":
                progress("Preparing labeled illustration")
                path = illustrations.generate(query, folder)
            else:
                progress("Sourcing " + query)
                key = hashlib.sha256(query.encode()).hexdigest()[:16]
                path = fetch_stock_clip(database_path=database, video_id=video_id, scene_id=sid,
                                        query=query, output_dir=folder/key)
            if path and not studio.repeated_media(path, seen):
                return path
            return None

        try:
            visuals[sid] = edit(scene, script.selected_title, durations[sid], visuals[sid],
                                folder, progress, resolve)
        except (RuntimeError, BrokenPipeError) as exc:
            LOG.warning("Scene %s retaining original visual: %s", sid, exc)
            progress("Motion unavailable · retaining original visual")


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
