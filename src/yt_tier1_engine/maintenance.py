"""Weekly feedback and cleanup of disposable render intermediates."""
import filecmp
import json
import re
from datetime import date, timedelta
from pathlib import Path

from . import analytics_loop, db, render
from .job_control import Stopped


def refresh_feedback(database, progress):
    database = Path(database)
    report = database.with_name("weekly_feedback.md")
    uploads = db.uploaded_videos(database)
    if not uploads:
        return "Analytics waiting for first upload"
    # Reuse today's report only when it covers every saved upload.
    try:
        today = date.today()
        period = f"{today - timedelta(days=28)} through {today - timedelta(days=1)} (inclusive)"
        snapshot = json.loads(database.with_name("youtube_performance.json").read_text(encoding="utf8"))
        if (isinstance(snapshot, dict) and all(str(vid) in snapshot for vid, _ in uploads)
                and report.read_text(encoding="utf8").startswith(f"# YouTube feedback\n\n{period}\n")):
            return "Using today's 28-day report"
    except (OSError, ValueError):
        pass
    try:
        analytics_loop.write_feedback(database, report, days=28, refresh=True, progress=progress)
    except Stopped:
        raise
    except Exception:
        # A quota error or an unavailable Analytics API must not stop production.
        return "Analytics unavailable · using saved feedback" if report.is_file() else "Analytics unavailable · no feedback"
    return "28-day report refreshed"


def _regular(path):
    return path.is_file() and not path.is_symlink() and path.resolve() == path and path.stat().st_nlink == 1


def _disposable(folder):
    # Only read generated filenames from the manifest, never arbitrary paths.
    manifest = folder / "scene_segments.txt"
    if _regular(manifest):
        for name in set(re.findall(r"^file 'segments/(scene_[0-9]+\.mp4)'$",
                                   manifest.read_text(encoding="utf8"), re.MULTILINE)):
            path = folder / "segments" / name
            if _regular(path):
                yield path
                marker = path.with_suffix(".sha256")
                if _regular(marker) and marker.stat().st_size == 64 and re.fullmatch(
                        rb"[a-f0-9]{64}", marker.read_bytes()):
                    yield marker
    staged = folder / "remotion_assets"
    originals = folder / "visuals"
    if originals.is_dir() and originals.resolve() == originals:
        for path in originals.glob("edit_*.mp4"):
            marker = path.with_suffix(".json")
            if re.fullmatch(r"edit_[0-9]+\.mp4", path.name) and _regular(path) and _regular(marker):
                info = json.loads(marker.read_text(encoding="utf8"))
                if isinstance(info, dict) and re.fullmatch("[a-f0-9]{64}", str(info.get("key"))) and info.get("shots"):
                    yield path
    if not staged.is_dir() or staged.resolve() != staged:
        return
    for path in staged.iterdir():
        match = re.fullmatch(r"(audio|visual|cutaway|edit)_[0-9]+\.(mp3|wav|mp4|png|jpg|jpeg|webp)", path.name)
        if not match or not _regular(path):
            continue
        originals = folder / ("audio" if match[1] == "audio" else "visuals")
        if originals.is_dir() and originals.resolve() == originals and any(
            _regular(source) and filecmp.cmp(source, path, shallow=False)
            for source in originals.glob("*" + path.suffix)
        ):
            yield path


def cleanup(database, output, service, channel, *, preview=False):
    """Check local masters and remote ownership before removing individual files."""
    root = Path(output).resolve()
    result = {"files": 0, "bytes": 0, "skipped": 0, "videos": []}
    with db._connect(database) as con:
        uploads = con.execute("""
            SELECT v.id, v.youtube_video_id FROM videos v
            LEFT JOIN weekly_production w ON w.video_id=v.id
            WHERE v.status='UPLOADED' AND v.youtube_video_id <> ''
            AND (w.video_id IS NULL OR w.phase='scheduled')
        """).fetchall()
    pending = []
    for vid, remote in uploads:
        folder = root / str(vid)
        try:
            if folder.resolve() != folder or not _regular(folder / "final.mp4"):
                continue
            files = list(_disposable(folder))
            if files:
                render._verify_final_video(folder / "final.mp4")
                pending.append((vid, remote, files))
        except (OSError, RuntimeError, ValueError):
            result["skipped"] += 1
    for index in range(0, len(pending), 50):
        group = pending[index:index + 50]
        try:
            items = service.videos().list(
                part="snippet,status", id=",".join(remote for _, remote, _ in group),
                fields="items(id,snippet(channelId),status(uploadStatus,privacyStatus,publishAt))",
            ).execute()["items"]
            verified = {item["id"] for item in items if item["snippet"]["channelId"] == channel
                        and item["status"]["uploadStatus"] == "processed"
                        and (item["status"]["privacyStatus"] == "public" or item["status"].get("publishAt"))}
        except Exception:
            result["skipped"] += len(group)
            continue
        for vid, remote, files in group:
            if remote not in verified:
                result["skipped"] += 1
                continue
            for path in files:
                try:
                    if not _regular(path):
                        continue
                    size = path.stat().st_size
                    if not preview:
                        path.unlink()
                    result["files"] += 1
                    result["bytes"] += size
                    if vid not in result["videos"]:
                        result["videos"].append(vid)
                except (OSError, RuntimeError):
                    result["skipped"] += 1
    return result
