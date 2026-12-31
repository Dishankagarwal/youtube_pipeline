"""Evidence checks run without Gemini, web access or a desktop database."""
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from yt_tier1_engine import db, evidence, ingest, research, review, script_gen as sg, team
from test_script_gen import body_payload, dossier_payload, package_payload


def challenge(dossier, sources, *, consequential=False):
    facts, models = sg._claim_catalog(dossier)
    data = evidence.Challenge(thesis="supported", central_ref="fact_1", decisions=[
        evidence.Decision(fact_ref=ref, verdict="supported" if ref == "fact_1" else "uncertain",
                          kind="fact", consequential=consequential, date="2024", scope="US",
                          caveat="", unit="", passages=[evidence.Passage(source_id=n,
                            quote=s["text"], origin=f"report {n}") for n, s in enumerate(sources)]
                          if ref == "fact_1" else []) for ref in facts])
    return data, lambda: evidence.verified(dossier, facts, models, sg._chart_catalog(dossier), sources, data)


@pytest.fixture
def sources():
    return [{"url": "https://example.org/filing", "text": "The company disclosed this decision in its filing."},
            {"url": "https://other.test/news", "text": "We independently confirmed the decision through a public filing."}]


@pytest.mark.parametrize("copy,source", [
    ("The price is £4.", "The price is $4."), ("£4", "£4 to £7"), ("£4", "£3.50–£7.50"),
    ("4%", "4 percentage points"), ("$4 billion", "$4 million"),
    ("50%", "40–50%"), ("£4", "between £4 and £6"), ("£4", "There are 4 phones.")])
def test_number_cannot_change_currency_unit_or_range(copy, source):
    assert review.unmatched_figures(copy, source)
    assert not review.unmatched_figures("GBP 3.50 to £7.50", "£3.5–£7.50")
    assert not review.unmatched_figures("4 percent", "4%")


def test_verified_brief_is_pruned_without_changing_source_dossier(sources):
    original = sg.ResearchDossier.model_validate(dossier_payload())
    _, apply = challenge(original, sources[:1])
    brief, facts, models, charts = apply()
    assert original.chart_datasets and not charts and not brief.chart_datasets
    assert set(facts) == set(models) == {"fact_1"}
    assert not facts["fact_1"]["corroborated"]
    assert facts["fact_1"]["passages"][0]["quote"] == sources[0]["text"]
    assert facts["fact_1"]["reported_date"] == "2024"
    assert "other.test" not in brief.model_dump_json()
    package = sg.PackagingPass.model_validate(package_payload("The decision changed the company."))
    assert not sg._opening_issue(package, facts)
    package.hook_30s_text = "The company promised a £4 discount."
    assert "figures" in sg._opening_issue(package, facts)
    package.hook_30s_text = "Once upon a time, everything was quiet."
    assert "subject" in sg._opening_issue(package, facts)


def test_syndicated_or_contradictory_coverage_cannot_confirm_a_disputed_story(sources):
    dossier = sg.ResearchDossier.model_validate(dossier_payload())
    decision, apply = challenge(dossier, sources, consequential=True)
    assert apply()[1]["fact_1"]["corroborated"]
    decision.decisions[0].passages[1].origin = "REPORT 0"
    with pytest.raises(evidence.UnsupportedStory):
        apply()
    decision.decisions[0].passages[1].origin = "report 1"
    sources[1]["url"] = "https://news.example.org/filing"
    with pytest.raises(evidence.UnsupportedStory):
        apply()
    sources[1] = {"url": "https://separate.test/reprint", "text": sources[0]["text"]}
    decision, apply = challenge(dossier, sources, consequential=True)
    with pytest.raises(evidence.UnsupportedStory):
        apply()
    decision.thesis = "contradicted"
    with pytest.raises(evidence.UnsupportedStory):
        apply()


def test_disputed_thesis_prevents_packaging_and_script(tmp_path, monkeypatch, sources):
    database = tmp_path / "story.db"
    db.initialize_database(database)
    _, vid = db.create_topic_video(database, "Example", sources[0]["url"])
    dossier = sg.ResearchDossier.model_validate(dossier_payload())
    db.save_research_dossier(database, vid, dossier.model_dump_json(), excerpts=sources)
    decision, _ = challenge(dossier, sources)
    decision.thesis = "contradicted"
    generate = MagicMock(return_value=decision)
    monkeypatch.setattr(sg, "gemini_client", MagicMock())
    monkeypatch.setattr(sg, "_structured_response", generate)
    with team.supervise(database), pytest.raises(evidence.UnsupportedStory):
        sg.prepare_video(database_path=database, video_id=vid, config_path="config/niche_config.yaml",
                         api_key="test", output_dir=tmp_path, require_excerpts=True)
    assert [c.kwargs["task"] for c in generate.call_args_list] == ["evidence challenge"]
    assert db.get_script_package(database, vid) is None


def test_blocked_source_tries_matching_publisher_only(tmp_path, monkeypatch, sources):
    database = tmp_path / "story.db"
    db.initialize_database(database)
    topic = SimpleNamespace(video_id=1, topic_title="Acme launches lighter camera", source_url=sources[0]["url"])
    fetch = MagicMock(side_effect=[RuntimeError("blocked"), [sources[1]]])
    monkeypatch.setattr(research, "_extract_grounded_text", fetch)
    monkeypatch.setattr(ingest, "_fetch_feed_candidates", lambda *a, **kw: [
        SimpleNamespace(title="Acme launches lighter camera", url=sources[1]["url"]),
        SimpleNamespace(title="Another camera company", url="https://unrelated.test/camera"),
        SimpleNamespace(title=topic.topic_title, url="https://news.example.org/same")])
    result = research._automatic_sources(topic, {"feeds": [{"type": "rss", "url": "https://other.test/rss"}]},
                                         database, 4)
    assert result == [sources[1]]
    assert [c["url"] for c in fetch.call_args.args[0]] == [sources[1]["url"]]


def test_verified_brief_and_repaired_hook_reach_writer_once(tmp_path, monkeypatch, sources):
    from yt_tier1_engine import automation

    database = tmp_path / "stories.db"
    db.initialize_database(database)
    _, vid = db.create_topic_video(database, "Company decision", sources[0]["url"])
    dossier = sg.ResearchDossier.model_validate(dossier_payload())
    db.save_research_dossier(database, vid, dossier.model_dump_json(), excerpts=sources)
    decision, _ = challenge(dossier, sources[:1])
    bad = package_payload("The company decision cost £4.")
    hook = "The company disclosed a decision in its filing."
    body = body_payload(hook)
    for item in body["scenes"][:5]:
        item.update(visual_type="primary_doc", chart_dataset_ref=None)
    outcomes = {"evidence challenge": decision.model_dump(), "script packaging": bad,
                "opening revision": package_payload(hook), "script body": body}
    tasks = []

    def response(client, *, task, contents, **kwargs):
        tasks.append(task)
        if task == "script body":
            assert "£4" not in contents and "Reported annual revenue" not in contents
            assert hook in contents
        return SimpleNamespace(text=json.dumps(outcomes[task])), "test"

    def inspect(items, *args):
        return {item["scene_id"]: review.Finding(scene_id=item["scene_id"], verdict="supported",
                    reason="Checked", citations=[]) for item in items}

    monkeypatch.setattr(sg, "gemini_client", MagicMock())
    monkeypatch.setattr(sg, "generate_content_with_fallback", response)
    monkeypatch.setattr(automation, "inspect", inspect)
    monkeypatch.setenv("TTS_PROVIDER", "mock")
    with team.supervise(database):
        path = sg.prepare_video(database_path=database, video_id=vid, config_path="config/niche_config.yaml",
                                api_key="test", output_dir=tmp_path, require_excerpts=True)
    artifact = sg.ScriptArtifact.model_validate_json(path.read_text(encoding="utf8"))
    assert list(outcomes) == tasks
    assert artifact.scenes[0].narration.startswith(hook)
    assert artifact.source_urls == [sources[0]["url"]]
    assert artifact.verified_evidence["fact_1"]["passages"][0]["quote"] == sources[0]["text"]


def test_cropped_quote_cannot_hide_a_price_range():
    url = "https://pricing.test/list"
    source = {"url": url, "text": "Monthly plans cost £4–£7 depending on region."}
    item = dict(scene_id=1, narration="Monthly plans cost £4.", refs=["fact_1"])
    finding = review.Finding(scene_id=1, verdict="supported", reason="Price", citations=[
        review.Citation(source_id=0, fact_ref="fact_1", quote="Monthly plans cost £4")])
    report = review.check_review(review.ReviewResponse(findings=[finding]), [item],
        {"fact_1": dict(source_url=url, supporting_source_urls=[])}, [source], "test")
    assert report.status == "needs_review"
