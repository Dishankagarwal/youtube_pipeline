import base64
from io import BytesIO
from types import SimpleNamespace

from PIL import Image

from yt_tier1_engine import director, illustrations, montage, render, visuals
from yt_tier1_engine.tts import SceneAudio


def test_missing_beats_use_brief_once_and_audit_actual_shots(tmp_path, monkeypatch):
    from yt_tier1_engine import studio
    folder = tmp_path / "visuals"
    folder.mkdir()
    image = folder / "flux_demo.jpg"
    Image.linear_gradient("L").save(image)
    calls = []
    def resolve(kind, query):
        calls.append((kind, query))
        return image
    monkeypatch.setattr(montage, "encode", lambda path, *args: path.write_bytes(b"clip"))
    sample = scene(visual_type="stock_video", visual_brief="Silicon wafer factory",
                   narration="A processor starts as a silicon wafer.")
    result = montage.edit(sample, "Processors", 18, visuals.SceneVisual(1,None,False),
                          folder, print, resolve)
    assert result.edited and calls == [("illustration", "Silicon wafer factory")]
    (folder / "flux_unused.jpg").write_bytes(b"unused")
    (tmp_path / "motion_scenes.json").write_text("[1]")
    summary = studio.shot_summary(tmp_path)
    assert summary["illustrated"] == 1 and summary["animated"] >= 2
    assert sum(summary["animation_uses"].values()) == summary["animated"]
    assert studio.shot_summary(tmp_path/"other") == {}


def test_visual_tidy_preserves_narration_and_claims():
    from yt_tier1_engine.script_gen import _tidy_visual_fields
    draft = dict(visual_type="stock_video", visual_search_terms="inside a silicon wafer factory",
                 on_screen_text="Chip fabrication", key_takeaway="A wafer holds many chips",
                 narration="The process starts here.", claim_refs=["fact_1"])
    result = _tidy_visual_fields({"scenes": [draft.copy()]})["scenes"][0]
    assert result["visual_search_terms"] == "inside a silicon wafer"
    assert len(result["on_screen_text"].split()) == 3
    for field in ("narration", "claim_refs", "key_takeaway"):
        assert result[field] == draft[field]


def test_agent_failure_does_not_echo_model_output():
    from pydantic import ValidationError
    from yt_tier1_engine import team
    try:
        director.Beat(cue="cue", shot="sensitive payload", subject="test")
    except ValidationError as error:
        detail = team.failure_summary(error)
        assert "sensitive" not in detail and "shot" in detail
    else:
        raise AssertionError("invalid shot accepted")


def scene(**changes):
    values = dict(scene_id=1, direction=None, visual_type="callout_card", key_takeaway="",
                  narration="Your phone storage is full. You buy more space. The storage bar still looks full.")
    return SimpleNamespace(**{**values, **changes})


def test_legacy_story_follows_the_action():
    shots = montage.timeline(scene(), 12, "iPhone")
    assert [model for _, model, _ in shots] == ["screen", "payment", "phone"]
    assert shots[0][0] == 0
    assert all(b[0] > a[0] for a,b in zip(shots, shots[1:]))


def test_legacy_card_directions_are_never_sent_as_image_copy():
    sample = scene(visual_brief="Read the warning before you pay.")
    subject = montage.physical_subject(sample, "Phone storage")
    assert "warning" not in subject and "smartphone" in subject
    assert not montage.physical_subject(scene(visual_type="primary_doc"), "Phone")
    assert not montage.physical_subject(scene(visual_type="stock_video", visual_brief="Bar chart"), "EUV")


def test_gemini_cues_drive_both_assets_and_timing():
    direction = director.Direction(layout="left", zoom="in", transition="Cut", sound="Pause",
        beats=[dict(cue="Your phone", shot="footage", subject="commuter checking phone"),
               dict(cue="not in the script", shot="printer", subject="printer"),
               dict(cue="The storage bar", shot="phone", subject="phone with full storage")])
    assert montage.timeline(scene(direction=direction), 15, "") == [
        (0, "footage", "commuter checking phone"), (270, "phone", "phone with full storage")]


def test_no_generic_objects_for_unrelated_narration(tmp_path):
    original = visuals.SceneVisual(1, tmp_path/"scene_1.png", False)
    for sample in [scene(narration="The river rises."), scene(visual_type="custom_chart")]:
        assert montage.edit(sample, "Floods", 12, original, tmp_path, print) is original


def test_preserve_evidence_and_cache_only_complete_edits(tmp_path, monkeypatch):
    calls = []
    def encode(path, cuts, *args):
        calls.append(cuts)
        path.write_bytes(b"video")
    monkeypatch.setattr(montage, "encode", encode)
    monkeypatch.setattr(montage, "_complete", lambda *args: True)
    path = tmp_path/"scene_1.png"
    path.write_bytes(b"evidence")
    original = visuals.SceneVisual(1, path, False)
    def run():
        return montage.edit(scene(visual_type="primary_doc"), "Phone", 15, original, tmp_path, print)
    assert run().edited
    assert calls[0][0] == (0, path)
    assert run().cutaway is None and len(calls) == 1
    monkeypatch.setattr(montage, "_complete", lambda *args: False)
    run()
    assert len(calls) == 2


def test_cloud_images_disabled_by_default_and_cached(tmp_path, monkeypatch):
    monkeypatch.delenv("STORYFOUNDRY_FLUX", raising=False)
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "a"*32)
    monkeypatch.setenv("CLOUDFLARE_AI_TOKEN", "secret")
    buf = BytesIO()
    Image.new("RGB", (100,100)).save(buf, format="PNG")
    calls = []
    def post(url, **kwargs):
        calls.append(kwargs["json"])
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {
            "result": {"image": base64.b64encode(buf.getvalue()).decode()}})
    monkeypatch.setattr(illustrations.httpx, "post", post)
    assert illustrations.generate("desk", tmp_path) is None and not calls
    monkeypatch.setenv("STORYFOUNDRY_FLUX", "1")
    path = illustrations.generate("desk", tmp_path)
    assert path == illustrations.generate("desk", tmp_path)
    assert len(calls) == 1 and "secret" not in str(calls)
    with Image.open(path) as image:
        assert image.size == (1280,720)
        # A solid black provider response stays black, including the former label area.
        assert image.getextrema() == ((0, 0),) * 3


def test_edit_plays_once_in_both_engines(tmp_path, monkeypatch):
    media = tmp_path/"edit.mp4"
    media.write_bytes(b"video")
    audio = SceneAudio(1, media, "Voice", 5, "mock")
    asset = visuals.SceneVisual(1, media, True, edited=True)
    output = tmp_path/"result.mp4"
    def check(command):
        assert "-stream_loop" not in command
        assert "zoompan" not in " ".join(command)
        output.write_bytes(b"result")
    monkeypatch.setattr(render, "_run", check)
    render.render_scene_segment(audio=audio, visual=asset, duration=22, output_path=output)
    captions = tmp_path/"captions.srt"
    captions.write_text("1\n00:00:00,000 --> 00:00:01,000\nVoice.\n")
    script = SimpleNamespace(selected_title="Phone", scenes=[
        scene(chart_spec=None, source_urls=[], visual_brief="Phone")])
    manifest = render.build_remotion_manifest(script=script, audio_tracks=[audio],
        durations={1:22}, visuals={1:asset}, captions_path=captions, public_dir=tmp_path/"assets")
    assert len(manifest["visualBeats"]) == 1
    assert manifest["visualBeats"][0]["edited"]
