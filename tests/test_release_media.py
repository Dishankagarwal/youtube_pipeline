import shutil
import subprocess
from unittest.mock import MagicMock

import pytest

from yt_tier1_engine import render


@pytest.mark.skipif(not all(shutil.which(t) for t in ("ffmpeg", "ffprobe")), reason="Media tools missing")
def test_quiet_mix_repaired_without_changing_video(tmp_path):
    master, srt = tmp_path / "final.mp4", tmp_path / "captions.srt"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "color=green:size=1920x1080:rate=30:duration=3", "-f", "lavfi", "-i",
                    "sine=frequency=410:duration=3", "-af", "volume=-20dB", "-c:a", "aac",
                    "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast", str(master)],
                   check=True, timeout=30)
    srt.write_text("1\n00:00:00,000 --> 00:00:03,000\nTest tone\n")
    def video_hash():
        return subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(master), "-an",
                                        "-c:v", "copy", "-f", "hash", "-"], timeout=20)
    video = video_hash()
    with pytest.raises(render.MediaHold):
        render.check_release_media(master, srt, repair=False)
    assert "Corrected" in render.check_release_media(master, srt, repair=True)
    assert video_hash() == video
    assert "aligned" in render.check_release_media(master, srt, repair=False)


def test_bad_remix_preserves_original_and_bad_captions_block_processing(tmp_path, monkeypatch):
    master, srt = tmp_path / "final.mp4", tmp_path / "captions.srt"
    master.write_bytes(b"original")
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nTest\n")
    monkeypatch.setattr(render, "_probe_duration", lambda path: 15.0)
    levels = MagicMock(return_value=(-30, -4))
    monkeypatch.setattr(render, "_audio_levels", levels)
    monkeypatch.setattr(render, "_run", MagicMock())
    monkeypatch.setattr(render, "_verify_final_video", MagicMock())
    with pytest.raises(render.MediaHold, match="Caption"):
        render.check_release_media(master, srt, repair=True)
    assert not levels.called
    srt.write_text("1\n00:00:00,000 --> 00:00:15,000\nTest\n")
    with pytest.raises(render.MediaHold, match="recheck"):
        render.check_release_media(master, srt, repair=True)
    assert levels.call_count == 2 and render._run.call_count == 1
    assert master.read_bytes() == b"original"


def test_long_mid_video_caption_gap_holds_the_story(tmp_path, monkeypatch):
    srt = tmp_path / "captions.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:03,000\nStart\n\n"
                   "2\n00:00:57,000 --> 00:01:00,000\nEnd\n")
    monkeypatch.setattr(render, "_probe_duration", lambda _: 60)
    with pytest.raises(render.MediaHold, match="Caption timing"):
        render.check_release_media(tmp_path / "final.mp4", srt, repair=True)
