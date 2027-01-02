from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from PIL import Image

from yt_tier1_engine import db, director, script_gen, studio, visuals
from yt_tier1_engine.visual_manager import VisualManager


def test_episode_wide_spacing_and_limit():
    manager = VisualManager(15)
    shown = []
    for sid in range(1, 16):
        scene = SimpleNamespace(scene_id=sid, visual_type="callout_card", key_takeaway="")
        cuts = manager.plan(scene, 18, visuals.SceneVisual(sid, None, False),
                            [(0, "handset", ""), (270, "handset", "")], [], "", None, 30)
        manager.commit(sid, cuts)
        shown.extend(sid for _, asset in cuts if asset == "handset")
    assert shown == [1, 4, 7]
    assert manager.can_show("printer", 8)


def test_recent_media_dedup_survives_renames_and_ignores_self(tmp_path):
    first = tmp_path / "1/visuals"
    first.mkdir(parents=True)
    second = tmp_path / "2/visuals"
    second.mkdir(parents=True)
    Image.radial_gradient("L").save(first / "shot.png")
    (first / "clip.mp4").write_bytes(b"clip A")
    manager = VisualManager(1)
    assert manager.fresh(first / "shot.png")
    assert manager.fresh(first / "clip.mp4")
    manager.save_signatures(first)
    resume = VisualManager(1)
    resume.remember_recent(first)
    assert resume.fresh(first / "clip.mp4")
    other = VisualManager(1)
    other.remember_recent(second)
    (second / "renamed.mp4").write_bytes(b"clip A")
    assert not other.fresh(second / "renamed.mp4")
    assert not other.fresh(first / "shot.png")
    (second / "alternative.mp4").write_bytes(b"clip B")
    assert other.fresh(second / "alternative.mp4")
    clip = second / "stock_previous.mp4"
    clip.write_bytes(b"clip A")
    scene = SimpleNamespace(scene_id=7, visual_type="stock", key_takeaway="")
    assert not other.plan(scene, 10, visuals.SceneVisual(7, clip, True), [], [], "", None, 30)
    other.save_signatures(second)
    assert json.loads((second / "shot_signatures.json").read_text())["unresolved"] == [7]
    other.commit(7, [(0, second / "alternative.mp4")])
    assert not other.unresolved


def test_blank_duplicate_and_reworded_subject(tmp_path):
    manager = VisualManager(8)
    original = Image.radial_gradient("L").resize((700, 400))
    original.save(tmp_path / "one.png")
    original.resize((620, 360)).save(tmp_path / "two.jpg")
    Image.new("RGB", (32, 32)).save(tmp_path / "empty.png")
    assert manager.fresh(tmp_path / "one.png")
    assert not manager.fresh(tmp_path / "two.jpg")
    assert not manager.fresh(tmp_path / "empty.png")
    assert manager.new_subject("Wide shot of a factory molding silicon wafers")
    assert not manager.new_subject("Close shot, factory molding silicon wafers")
    assert not manager.new_subject("A fake alert on a phone screen")
    assert manager.new_subject("Technician seals crates on the loading dock")


def test_failed_provider_stops_after_three_calls():
    manager = VisualManager(12)
    fetch = MagicMock(return_value=None)
    for sid, topic in enumerate(["school", "factory", "theatre", "street", "library"], 1):
        scene = SimpleNamespace(scene_id=sid, visual_type="stock_video", key_takeaway="")
        manager.plan(scene, 28, visuals.SceneVisual(sid, None, False),
                     [(0, "illustration", topic)], [], "", fetch, 30)
    assert fetch.call_count == 3


def test_provider_recovers_after_cooldown(tmp_path):
    path = tmp_path/"original.png"
    Image.radial_gradient("L").save(path)
    manager = VisualManager(12)
    fetch = MagicMock(side_effect=[None, None, None, path])
    for sid, topic in enumerate(["school", "factory", "theatre", "street", "library", "station"], 1):
        scene = SimpleNamespace(scene_id=sid, visual_type="stock_video", key_takeaway="")
        cuts = manager.plan(scene, 28, visuals.SceneVisual(sid, None, False),
                            [(0, "illustration", topic)], [], "", fetch, 30)
    assert cuts == [(0, path)]
    assert manager.failures == 0


def test_subject_spacing_and_duration_budget():
    manager = VisualManager(14, total_seconds=500)
    assert manager.new_subject("A commuter recording a parade with a smartphone", 1)
    assert not manager.new_subject("Phone on a breakfast table", 3)
    assert manager.new_subject("Phone on a breakfast table", 4)
    assert not manager.new_subject("Hand shuffling paper in an office", 5)
    assert manager.allowance(18, 3) < manager.allowance(52, 0) == 5
    manager.remaining = 1
    manager.scene_count = 2
    assert manager.allowance(58, 1) == 0
    assert manager.allowance(25, 1) == 1


def test_storyboard_failure_keeps_approved_script(monkeypatch):
    scene = SimpleNamespace(scene_id=1, visual_type="primary_doc", narration="Verified.", direction=None)
    script = SimpleNamespace(selected_title="Test", scenes=[scene])
    report = MagicMock()
    monkeypatch.setenv("GEMINI_API_KEY", "local-test")
    monkeypatch.setattr(script_gen, "gemini_client", MagicMock(side_effect=ValueError("unavailable")))
    assert director.complete_storyboard(script, None, 1, ("mock",), report) is script
    assert "local narration cues" in report.call_args.args[1]


def test_judge_measures_still_duration_and_model_spacing(tmp_path):
    folder = tmp_path / "visuals"
    folder.mkdir()
    (tmp_path / "motion_scenes.json").write_text("[1,2,3]")
    for sid in (1, 2):
        record = dict(frames=900, fps=30, shots=[dict(frame=0, shot="handset"),
                                                 dict(frame=270, shot="flux_same.jpg")])
        (folder / f"edit_{sid}.json").write_text(json.dumps(record))
    shots = studio.shot_summary(tmp_path)
    assert shots["longest_still_seconds"] == 21
    assert shots["reused_assets"] == shots["missing_lists"] == shots["close_repeats"] == 1
    assert len(studio.check_mix(shots, 3)) == 4


def test_release_mix_rejects_old_repetitive_edit_and_missing_coverage():
    issues = studio.check_mix(dict(edited_scenes=14, animation_uses={"servers": 20, "handset": 19}), 14)
    assert len(issues) == 2 and "servers" in issues[0]
    assert studio.check_mix(dict(edited_scenes=14, animation_uses={"handset": 3}), 14) == []
    for bad in [dict(edited_scenes=14, single_asset_scenes=5), dict(missing_lists=1),
                dict(edited_scenes=14, reused_assets=1), {}]:
        assert studio.check_mix(bad, 14)


def test_visual_recovery_uses_one_cached_call_and_only_spoken_cues(tmp_path, monkeypatch):
    database = tmp_path / "story.db"
    db.initialize_database(database)
    _, vid = db.create_topic_video(database, "Story", "https://example.org/story", tier1_relevance_score=8)
    narration = "The hall fills up. The lights go down. The curtain rises."
    scene = SimpleNamespace(scene_id=1, visual_type="callout_card", narration=narration, direction=None)
    chart = SimpleNamespace(scene_id=2, visual_type="custom_chart", direction=None)
    script = SimpleNamespace(selected_title="Theatre", scenes=[scene, chart])
    script.model_copy = lambda deep: deepcopy(script)
    setups = [director.Setup(cue=cue, framing="wide", location="stage", physical_action=cue)
              for cue in ["The hall fills up", "unspoken", "The lights go down", "The hall fills up",
                          "The curtain rises"]]
    board = director.Storyboard(scenes=[director.Coverage(scene_id=1, beats=setups),
                                       director.Coverage(scene_id=2, beats=setups)])
    send = MagicMock(return_value=(SimpleNamespace(text=board.model_dump_json()), "mock"))
    monkeypatch.setenv("GEMINI_API_KEY", "local-test")
    monkeypatch.setattr(script_gen, "gemini_client", MagicMock())
    monkeypatch.setattr(script_gen, "generate_content_with_fallback", send)
    for _ in range(2):
        result = director.complete_storyboard(script, database, vid, ("mock",), MagicMock())
        assert [b.cue for b in result.scenes[0].direction.beats] == narration[:-1].split(". ")
        assert result.scenes[0].narration == narration
        assert scene.direction is result.scenes[1].direction is None
    assert send.call_count == 1
    assert director.complete_storyboard(result, database, vid, ("mock",), MagicMock()) is result
