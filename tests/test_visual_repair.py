import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PIL import Image

from yt_tier1_engine import db, visual_repair as repair


@pytest.mark.parametrize("passed", [False, True])
def test_retry_preserves_history_and_requires_new_approval(tmp_path, monkeypatch, passed):
    database = tmp_path/"test.db"
    db.initialize_database(database)
    _, vid = db.create_topic_video(database, "Example story", "https://example.org/news")
    detail = "Only 2 of 8 non-chart scenes have multiple distinct shots"
    with db._connect(database) as con:
        con.execute("UPDATE videos SET status='QA_APPROVED',qa_notes='Original' WHERE id=?", (vid,))
        con.execute("INSERT INTO weekly_production VALUES(?,NULL,'held',?)", (vid, detail))
        con.execute("INSERT INTO preparation_items VALUES(?,'held','review','now')", (vid,))
    folder = tmp_path/str(vid)
    (folder/"segments").mkdir(parents=True)
    master = folder/"final.mp4"
    master.write_bytes(b"old")
    monkeypatch.setenv("RENDER_ENGINE", "ffmpeg")

    def recut(candidate, *args):
        (candidate/"final.mp4").write_bytes(b"new")
        return {"issues": [] if passed else ["Still failed"]}

    monkeypatch.setattr(repair, "_recut", recut)
    repair.validate(database, [vid])
    result = repair.attempt(database, folder, vid, None, {"issues":[detail]}, print, manual=True)
    assert bool(result["issues"]) != passed
    assert master.read_bytes() == (b"new" if passed else b"old")
    assert db.get_upload_record(database, vid)["status"] == ("RENDERED" if passed else "QA_APPROVED")
    if passed:
        history = next((tmp_path/".repair_history"/str(vid)).iterdir())
        assert (history/"original"/"final.mp4").read_bytes() == b"old"
        assert json.loads((history/"before.json").read_bytes())["qa_notes"] == "Original"
        assert not repair.eligible(database)
    else:
        repair.validate(database, [vid])


def test_repair_only_targets_sparse_and_long_stills(tmp_path):
    folder = tmp_path/"visuals"
    folder.mkdir()
    for sid, frames in [(1, 960), (2, 1140)]:
        (folder/f"edit_{sid}.json").write_text(json.dumps(dict(fps=30, frames=frames,
            shots=[dict(frame=0, shot="a.png"), dict(frame=frames//2, shot="b.png")])))
    script = SimpleNamespace(scenes=[SimpleNamespace(scene_id=i,
        visual_type="custom_chart" if i == 4 else "stock_video") for i in range(1, 5)])
    assert [s.scene_id for s, _ in repair._targets(tmp_path, script, {1, 2})] == [2, 3]


def test_automatic_recut_checks_master_before_replacing(tmp_path, monkeypatch):
    database = tmp_path/"test.db"
    db.initialize_database(database)
    _, vid = db.create_topic_video(database, "Example story", "https://example.org/news")
    with db._connect(database) as con:
        con.execute("UPDATE videos SET status='RENDERED' WHERE id=?", (vid,))
        con.execute("INSERT INTO weekly_production VALUES(?,'slot','rendering','')", (vid,))
    active = tmp_path/str(vid)
    visuals = active/"visuals"
    visuals.mkdir(parents=True)
    (active/"segments").mkdir()
    (active/"motion_scenes.json").write_text("[]")
    repair.VisualManager(1).save_signatures(visuals)
    Image.radial_gradient("L").save(visuals/"scene_1.png")
    Image.linear_gradient("L").rotate(90).save(visuals/"cutaway_1.png")
    scene = MagicMock(scene_id=1, visual_type="primary_doc", narration="A story.", direction=None)
    script = SimpleNamespace(selected_title="Story", scenes=[scene])
    monkeypatch.setenv("RENDER_ENGINE", "ffmpeg")
    monkeypatch.setattr(repair.illustrations, "generate", MagicMock(return_value=None))
    monkeypatch.setattr(repair.montage, "encode", MagicMock())
    monkeypatch.setattr(repair.render, "_probe_duration", lambda _: 24)
    for method in ("_resume_segment", "_concat_segments", "check_release_media", "_verify_outputs"):
        monkeypatch.setattr(repair.render, method, MagicMock())
    monkeypatch.setattr(repair.upload_yt, "_chapters", MagicMock(return_value=["chapter"]))
    monkeypatch.setattr(repair.studio, "quality", MagicMock(return_value={"issues":[]}))
    result = repair.attempt(database, active, vid, script, {"issues":["held"]}, MagicMock())
    assert not result["issues"]
    assert repair.studio.shot_summary(active)["longest_still_seconds"] == 12
    repair.render._resume_segment.assert_called_once()
    repair.render.check_release_media.assert_called_once()
    repair.studio.quality.assert_called_once()
    assert db.get_upload_record(database, vid)["status"] == "RENDERED"
