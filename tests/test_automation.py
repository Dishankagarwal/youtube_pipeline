from types import SimpleNamespace as Obj
from unittest.mock import MagicMock

import pytest

from yt_tier1_engine import automation, ingest, research, review, studio, weekly, render
from yt_tier1_engine.job_control import Stopped


def test_partial_scoring_retries_only_ambiguous_ids(monkeypatch):
    calls = []
    def score(candidates, **kwargs):
        calls.append(candidates)
        indexes = [0,0,*range(2,12)] if len(calls)==1 else range(len(candidates))
        return Obj(scores=[Obj(candidate_index=i,score=8,rationale="Example") for i in indexes])
    monkeypatch.setattr(ingest, "_score_batch", score)
    topics = list(range(14))
    result = ingest.score_candidates(topics,api_key="test",model="test")
    assert calls == [topics[:12],[0,1],[12,13]]
    assert [r.candidate for r in result]==topics


def test_source_expansion_uses_related_same_publisher_articles_only():
    page = b"""<html><nav><a href='/settings'>Charging</a></nav>
        <a href='https://elsewhere.test/charging'>Charging costs</a>
        <a href='/charging-costs#table'>Charging costs</a>
        <a href='/logout?confirm=true'>Charging</a></html>"""
    assert research._related_pages(page,"https://example.org/home","Charging costs") == [
        {"title":"Charging costs","url":"https://example.org/charging-costs"}]


def test_retry_only_incomplete_reviews():
    quote = "A real source passage."
    items = [{"scene_id":i,"refs":["fact_1"],"narration":quote} for i in [1,2]]
    def finding(i):
        return review.Finding(scene_id=i,verdict="supported",reason="Complete",
            citations=[review.Citation(source_id=0,quote=quote,fact_ref="fact_1")])
    ask = MagicMock(side_effect=[review.ReviewResponse(findings=[finding(i)]) for i in [1,2]])
    result = automation.inspect(items,ask,{"fact_1":{"source_url":"https://example.org",
        "supporting_source_urls":[]}},[{"url":"https://example.org","text":quote}],"model",MagicMock())
    assert set(result)=={1,2}
    assert '"scene_id": 1' not in ask.call_args.args[1]


def test_recovery_is_bounded_and_stoppable(monkeypatch):
    monkeypatch.setattr(weekly.time,"sleep",MagicMock())
    stage = MagicMock(side_effect=[TimeoutError(), "done"])
    assert weekly.recover(stage,MagicMock())=="done"
    stage = MagicMock(side_effect=ValueError("invalid"))
    with pytest.raises(ValueError):
        weekly.recover(stage,MagicMock())
    assert stage.call_count==3
    with pytest.raises(Stopped):
        weekly.recover(MagicMock(side_effect=Stopped()),MagicMock())
    with pytest.raises(RuntimeError,match="Daily"):
        weekly.recover(MagicMock(side_effect=RuntimeError("Daily Gemini limit reached (0/0)")),MagicMock())


def test_review_never_accepts_a_missing_price():
    quote = "Only the plan name appears in the document."
    finding = review.Finding(scene_id=1,verdict="supported",reason="Incorrect model finding",
        citations=[review.Citation(source_id=0,quote=quote,fact_ref="fact_1")])
    ask = MagicMock(return_value=review.ReviewResponse(findings=[finding]))
    result = automation.inspect([{"scene_id":1,"refs":["fact_1"],"narration":"It costs $3.99."}],
        ask,{"fact_1":{"source_url":"https://example.org","supporting_source_urls":[]}},
        [{"url":"https://example.org","text":quote}],"model",MagicMock())
    assert result[1].verdict=="uncertain" and ask.call_count==3


def test_unresponsive_review_does_not_start_three_more_rounds():
    ask = MagicMock(return_value=review.ReviewResponse(findings=[]))
    def action():
        return automation.inspect([{"scene_id":1,"refs":[]}],ask,{},[],"model",MagicMock())
    with pytest.raises(automation.IncompleteReview):
        weekly.recover(action,MagicMock())
    assert ask.call_count==3


def test_cooldown_is_scoped_to_one_production(tmp_path):
    from yt_tier1_engine import db, team
    database=tmp_path/"test.db"
    db.initialize_database(database)
    with team.supervise(database):
        team.record_availability("slow",False)
        assert team.available_first(("slow","fast"))==("fast","slow")
    assert team.available_first(("slow","fast"))==("slow","fast")


def test_review_group_cache_does_not_overwrite_previous_group(tmp_path,monkeypatch):
    from yt_tier1_engine import db, team, script_gen
    database=tmp_path/"test.db"
    db.initialize_database(database)
    _,vid=db.create_topic_video(database,"Example","https://example.org")
    generate=MagicMock(return_value=(Obj(text='{"findings":[]}'),"test"))
    monkeypatch.setattr(script_gen,"generate_content_with_fallback",generate)
    with team.supervise(database):
        for prompt in ("first","second","first"):
            script_gen._structured_response(None,database_path=database,video_id=vid,
                model_chain=("test",),prompt=prompt,response_model=review.ReviewResponse,
                task="script review",validate=MagicMock(),report=MagicMock(),progress=1)
    assert generate.call_count==2


def test_chart_detects_changed_price():
    point = {"label":"Small","value":0.99,"source_url":"https://example.org"}
    chart = {"unit":"USD","points":[point]}
    scene = Obj(chart_dataset_ref="chart_1",chart_spec=chart)
    studio.verify_chart(scene,{"chart_datasets":[chart]})
    with pytest.raises(ValueError):
        studio.verify_chart(scene,{"chart_datasets":[dict(chart,points=[dict(point,value=1)])]})


def test_duplicate_media_and_product_art(tmp_path):
    seen = set()
    for index in range(2):
        f = tmp_path/f"{index}.jpg"
        f.write_bytes(b"identical")
        assert studio.repeated_media(f,seen)==bool(index)
    for name in ("EV charging","iCloud storage"):
        images = [studio.best_poster("Which one?",i,name) for i in range(3)]
        assert len({image.tobytes() for image in images})==3


def test_reuse_only_verified_unchanged_segments(tmp_path,monkeypatch):
    source = tmp_path/"image"
    source.write_bytes(b"image")
    target = tmp_path/"output.mp4"
    def create(**kwargs):
        target.write_bytes(b"video")
        return target
    encode = MagicMock(side_effect=create)
    monkeypatch.setattr(render.team,"supervised",lambda: True)
    monkeypatch.setattr(render,"render_scene_segment",encode)
    monkeypatch.setattr(render,"_verify_final_video",MagicMock())
    def run():
        return render._resume_segment(visual=Obj(media_path=source,cutaway=None,is_video=False),
            audio=Obj(audio_path=source),duration=10,output_path=target)
    assert run()==run()==target
    assert encode.call_count==1
    source.write_bytes(b"new")
    run()
    assert encode.call_count==2


@pytest.mark.parametrize("duration,expected", [(540,650),(620,620)])
def test_measured_expansion_reviews_only_new_content(monkeypatch,duration,expected):
    from yt_tier1_engine import script_gen as sg
    from test_script_gen import body_payload,package_payload,dossier_payload
    dossier = sg.ResearchDossier.model_validate(dossier_payload())
    facts, models = sg._claim_catalog(dossier)
    charts = sg._chart_catalog(dossier)
    package = sg.PackagingPass.model_validate(package_payload("Opening."))
    body = sg.BodyPass.model_validate(body_payload("Opening."))
    body.format_style = sg._format_style_for_video(1)
    def build(draft,pack):
        return sg._build_script_artifact(video_id=1,dossier=dossier,package=pack,body=draft,
                                         claim_catalog=facts,claim_models=models,chart_catalog=charts)
    def check(items,*args):
        return {i["scene_id"]:review.Finding(scene_id=i["scene_id"],verdict="supported",
                                            reason="verified",citations=[]) for i in items}
    expanded = body.model_copy(deep=True)
    extra = body.scenes[-1].model_copy(update={"narration":"New evidence."})
    expanded.scenes.insert(6,extra)
    for index,scene in enumerate(expanded.scenes,1):
        scene.scene_id=index
    verify = MagicMock(side_effect=check)
    monkeypatch.setattr(automation,"inspect",verify)
    monkeypatch.setattr(automation,"measured_seconds",MagicMock(side_effect=[duration,650]))
    monkeypatch.setattr(sg,"_expand_short_body",MagicMock(return_value=expanded))
    monkeypatch.setenv("TTS_PROVIDER","kokoro")
    script,seconds=automation.finish(body=body,package=package,facts=facts,charts=charts,
        excerpts=[],reviewer="test",build=build,client=None,database=None,vid=1,output=None,
        report=MagicMock(),model_chain=("test",),expand=True,correct=True,adjustments=[])
    assert seconds==expected
    assert len(script.editorial_review.findings)==len(script.scenes)+1
    if duration<600:
        assert [item["scene_id"] for item in verify.call_args.args[0]]==[7]
    else:
        sg._expand_short_body.assert_not_called()


def test_revised_opening_must_be_reviewed_again(monkeypatch):
    from yt_tier1_engine import script_gen as sg
    from test_script_gen import body_payload, package_payload, dossier_payload
    dossier = sg.ResearchDossier.model_validate(dossier_payload())
    facts, models = sg._claim_catalog(dossier)
    charts = sg._chart_catalog(dossier)
    original = sg.PackagingPass.model_validate(package_payload("Original hook."))
    revised = sg.PackagingPass.model_validate(package_payload("Revised hook."))
    body = sg.BodyPass.model_validate(body_payload(original.hook_30s_text))
    body.format_style = sg._format_style_for_video(1)
    def build(draft, pack):
        return sg._build_script_artifact(video_id=1,dossier=dossier,package=pack,body=draft,
            claim_catalog=facts,claim_models=models,chart_catalog=charts)
    def check(items,*args):
        return {i["scene_id"]:review.Finding(scene_id=i["scene_id"],
            verdict="uncertain" if i.get("hook")=="Original hook." else "supported",
            reason="test",citations=[]) for i in items}
    verify = MagicMock(side_effect=check)
    monkeypatch.setattr(automation,"inspect",verify)
    monkeypatch.delenv("TTS_PROVIDER",raising=False)
    monkeypatch.setattr(sg,"_structured_response",MagicMock(return_value=revised))
    script,_=automation.finish(body=body,package=original,facts=facts,charts=charts,
        excerpts=[],reviewer="test",build=build,client=None,database=None,vid=1,output=None,
        report=MagicMock(),model_chain=("test",),expand=False,correct=True,adjustments=[])
    assert [item["scene_id"] for item in verify.call_args.args[0]]==[0,1]
    assert script.scenes[0].narration.startswith("Revised hook.")
    assert script.editorial_review.status=="checked"


def test_packaging_retry_removes_unquoted_prices_before_another_review(monkeypatch):
    from yt_tier1_engine import script_gen as sg
    from test_script_gen import body_payload, package_payload, dossier_payload
    dossier = sg.ResearchDossier.model_validate(dossier_payload())
    facts, models = sg._claim_catalog(dossier)
    charts = sg._chart_catalog(dossier)
    original = sg.PackagingPass.model_validate(package_payload("A £4 purchase."))
    body = sg.BodyPass.model_validate(body_payload(original.hook_30s_text))
    body.format_style = sg._format_style_for_video(1)
    repeated = package_payload("A purchase decision.")
    repeated["title_variants"][0] = "A £4 Device"
    ask = MagicMock(side_effect=[sg.PackagingPass.model_validate(repeated),
                                 sg.PackagingPass.model_validate(package_payload("A purchase decision."))])

    def build(draft, pack):
        return sg._build_script_artifact(video_id=1, dossier=dossier, package=pack, body=draft,
            claim_catalog=facts, claim_models=models, chart_catalog=charts)

    def check(items, *args):
        return {item["scene_id"]: review.Finding(scene_id=item["scene_id"],
                verdict="uncertain" if item.get("hook") == original.hook_30s_text else "supported",
                reason="Unsupported fixed price", citations=[]) for item in items}

    verify = MagicMock(side_effect=check)
    monkeypatch.setattr(automation, "inspect", verify)
    monkeypatch.setattr(sg, "_structured_response", ask)
    monkeypatch.delenv("TTS_PROVIDER", raising=False)
    script, _ = automation.finish(body=body, package=original, facts=facts, charts=charts,
        excerpts=[{"text": "Prices range from £3.50 to £7.50.", "url": "https://example.org"}],
        reviewer="test", build=build, client=None, database=None, vid=1, output=None,
        report=MagicMock(), model_chain=("test",), expand=False, correct=True, adjustments=[])
    assert ask.call_count == 2
    assert '"omit_figures": ["4"]' in ask.call_args.kwargs["prompt"]
    assert "A £4 Device" in ask.call_args.kwargs["prompt"]
    assert verify.call_count == 2  # original and the corrected version
    assert [i["scene_id"] for i in verify.call_args.args[0]] == [0, 1]
    assert script.editorial_review.status == "checked"
    assert script.scenes[0].narration.startswith("A purchase decision.")


def test_overlap_rewrite_rechecks_the_changed_scene(monkeypatch):
    from yt_tier1_engine import script_gen as sg
    from test_script_gen import body_payload, package_payload, dossier_payload
    dossier = sg.ResearchDossier.model_validate(dossier_payload())
    facts, models = sg._claim_catalog(dossier)
    charts = sg._chart_catalog(dossier)
    package = sg.PackagingPass.model_validate(package_payload("Opening."))
    body = sg.BodyPass.model_validate(body_payload("Opening."))
    body.format_style = sg._format_style_for_video(1)
    def build(draft, pack):
        return sg._build_script_artifact(video_id=1,dossier=dossier,package=pack,body=draft,
            claim_catalog=facts,claim_models=models,chart_catalog=charts)
    def check(items,*args):
        return {i["scene_id"]:review.Finding(scene_id=i["scene_id"],verdict="supported",
                 reason="test",citations=[]) for i in items}
    verify = MagicMock(side_effect=check)
    monkeypatch.setattr(automation,"inspect",verify)
    monkeypatch.delenv("TTS_PROVIDER",raising=False)
    replacement = automation.Revision(**(body.scenes[6].model_dump() | {"narration":"An original explanation."}))
    monkeypatch.setattr(sg,"_structured_response",MagicMock(return_value=automation.Repairs(scenes=[replacement])))
    script,_=automation.finish(body=body,package=package,facts=facts,charts=charts,
        excerpts=[],reviewer="test",build=build,client=None,database=None,vid=1,output=None,
        report=MagicMock(),model_chain=("test",),expand=False,correct=True,adjustments=[],
        prior=[(42,body.scenes[6].narration)])
    assert [item["scene_id"] for item in verify.call_args.args[0]]==[7]
    assert script.scenes[6].narration=="An original explanation."
