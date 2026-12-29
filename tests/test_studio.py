import json
from types import SimpleNamespace as Object
from unittest.mock import MagicMock

import pytest
from PIL import Image

from yt_tier1_engine import db, experiments, shorts, studio


def test_cited_nonoverlapping_edits_and_local_captions(tmp_path):
    lines = ["Why?", "The answer is right here in plain sight.", "Another story.", "Uncited."]
    scenes = [Object(scene_id=i, narration=line, claim_refs=[1], source_urls=["source"] if i!=4 else [],
                     on_screen_text="Title") for i,line in enumerate(lines,1)]
    story = Object(scenes=scenes, creative_plan=None)
    srt = tmp_path/"master.srt"
    srt.write_text("\n".join(f"{i+1}\n00:0{i//2}:{i%2*30:02},000 --> "
                             f"00:0{i//2}:{i%2*30+28:02},000\n{line}\n"
                             for i,line in enumerate(lines)))
    edits = shorts.select(story,srt,3,"2.0")
    assert [scene.scene_id for scene,_ in edits] == [1,3]
    assert len(edits[0][1]) == 2
    scenes[2].visual_type = "custom_chart"
    assert [s.scene_id for s, _ in shorts.select(story, srt, 3, "2.0")] == [1]
    shorts._captions(edits[1][1], tmp_path/"clip.srt")
    assert "00:00:00,000 --> 00:00:28,000" in (tmp_path/"clip.srt").read_text()
    scenes[0].narration = "Changed?"
    with pytest.raises(ValueError, match="matching"):
        shorts.select(story,srt,2)


def test_quality_holds_frozen_frames_and_ranks_thumbnails(tmp_path,monkeypatch):
    script = Object(scenes=[],thumbnail_concepts=[Object(text_overlay="Hello")]*2,packaging_checks=[])
    Image.new("L",(160,90)).save(tmp_path/"thumbnail_1.png")
    Image.linear_gradient("L").save(tmp_path/"thumbnail_2.png")
    frame = bytes(range(256))*9
    output = Object(stdout=frame*11)
    monkeypatch.setattr(studio.subprocess,"run",lambda *a,**kw:output)
    report = studio.quality(tmp_path,script)
    assert report["choice"] == 2 and report["static_seconds"] == 30 and report["issues"]
    output.stdout = bytes(4608)
    assert studio.quality(tmp_path,script)["blank"] == 2
    output.stdout = frame + frame[::-1]
    assert not studio.quality(tmp_path,script)["issues"]


def test_selector_promotion_and_rollback(tmp_path,monkeypatch):
    database = tmp_path/"stories.db"
    db.initialize_database(database)
    for i in range(5):
        _, vid = db.create_topic_video(database,f"Story {i}",f"https://example.org/{i}")
        with db._connect(database) as con:
            for scene in [1,2]:
                con.execute("INSERT INTO story_shorts VALUES(?,?,?,'scheduled',?,'Title')",
                            (vid,scene,f"2026-01-0{i+1}T0{scene}:00:00+00:00",f"{i}_{scene}"))
    story = {"scenes":[{"scene_id":1,"narration":"Why?"},{"scene_id":2,"narration":"Hello."}]}
    monkeypatch.setattr(db,"get_script_package",lambda *a:json.dumps(story))
    service = MagicMock()
    question = 70
    market = 49
    def query(filters,metrics,**kw):
        rows = [["GB",market],["IN",100]] if metrics=="views" else [
            [200,question if filters.endswith("_1") else 50,1]]
        return Object(execute=lambda:{"rows":rows})
    service.reports.return_value.query.side_effect = query
    def refresh():
        return experiments.refresh(database,service,"2026-01-01","2026-01-30")[0]
    assert refresh()=="1.0"
    market = 50
    assert refresh()==experiments.active(database)=="2.0"
    question = 30
    assert refresh()=="1.0"
    with db._connect(database) as con:
        assert con.execute("SELECT COUNT(*) FROM strategy_changes").fetchone()[0]==2
