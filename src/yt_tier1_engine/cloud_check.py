"""Two-run deployment smoke test. Fixtures can only touch the isolated check file."""
import json
from unittest.mock import patch

import httpx
from google.genai import types

from . import cloud_gateway, cloud_store as store, cloud_sync, db, preparation as prep, script_gen

CHECK = "preparation/check.json.gz"
URL = "https://example.org/storyfoundry-test"
TITLE = "StoryFoundry test only"
FACT = "A fictional computer was tested."


def _probe():
    client = cloud_gateway.Gateway()
    model = "gemini-3.1-flash-lite"
    path = f"{client.url}/v1beta/models/{model}:generateContent"
    if httpx.post(path, json={}, timeout=20).status_code != 401:
        raise RuntimeError("Unauthenticated request accepted.")
    print("Unauthenticated request rejected.", flush=True)
    result = client.generate_content(
        model=model, contents='Return the JSON object {"ok":true}.',
        config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0,
            max_output_tokens=256, response_json_schema={"type": "object",
                "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}))
    if json.loads(result.text).get("ok") is not True:
        raise RuntimeError("Unexpected probe result.")
    print("Private job identity and Gemini response verified.", flush=True)


def _discover(database_path, **kwargs):
    db.save_discovered_topics(database_path, [db.TopicCandidate(
        TITLE, URL, "rss", FACT, "evergreen", 8, {"country": "US"})])


def _research(database_path, video_id, output_dir, **kwargs):
    dossier = script_gen.ResearchDossier(topic_title=TITLE, core_thesis=FACT, source_urls=[URL],
        claims=[dict(claim=FACT, source_url=URL, corroborated=False, uncertainty_flag="Fixture")])
    raw = dossier.model_dump_json()
    folder = output_dir / str(video_id)
    folder.mkdir(parents=True)
    (folder / "dossier.json").write_text(raw, encoding="utf8")
    db.save_research_dossier(database_path, video_id, raw, excerpts=[{"url": URL, "text": FACT}])


def _draft(database_path, video_id, **kwargs):
    artifact = script_gen.ScriptArtifact(
        topic_title=TITLE, selected_title=TITLE, title_variants=[TITLE],
        thumbnail_concepts=[dict(text_overlay=word, visual_concept=TITLE, fact_ref="fact_1")
                            for word in ("Test", "Computer", "Result")],
        hook_30s_text=FACT, format_style="case_study", narration_word_count=5, custom_visual_ratio=0,
        description=FACT, source_urls=[URL], review_flags=[],
        scenes=[dict(scene_id=1, narration=FACT, visual_type="primary_doc", visual_brief=TITLE,
                     claim_refs=["fact_1"], source_urls=[URL])],
        editorial_review=dict(status="checked", message=TITLE, findings=[
            dict(scene_id=i, verdict="supported", reason=TITLE,
                 citations=[dict(fact_ref="fact_1", source_id=1, quote=FACT)]) for i in (0, 1)]))
    db.save_script_package(database_path, video_id, artifact.model_dump_json())


def verify(vault, root, mode):
    database = root / "test.db"
    raw, sha = vault.read(CHECK)
    config = "config/niche_config.yaml"
    if mode == "probe":
        db.initialize_database(database)
        with (patch.object(prep.ingest, "ingest_topics", _discover),
              patch.object(prep.research, "research_video", _research),
              patch.object(script_gen, "prepare_video", side_effect=RuntimeError("Simulated outage")) as writer):
            try:
                prep.refill(database, config, root)
            except RuntimeError:
                writer.assert_called_once()
            else:
                raise RuntimeError("Expected a provider failure.")
        if prep.inventory(database, root)["researched"] != [1]:
            raise RuntimeError("Expected saved research.")
        vault.write(CHECK, store.snapshot(database, "Simulated outage", {}), sha)
        print("Simulated outage checkpoint saved.", flush=True)
        _probe()
        return

    store.restore(raw, database, root)
    if prep.inventory(database, root)["researched"] != [1]:
        raise RuntimeError("Checkpoint missing.")
    with (patch.object(prep.ingest, "ingest_topics"),
          patch.object(prep.research, "research_video", side_effect=AssertionError("Repeated research")),
          patch.object(script_gen, "prepare_video", _draft)):
        prep.refill(database, config, root)
    if prep.inventory(database, root)["ready"] != [1]:
        raise RuntimeError("Did not resume the approved script.")
    ready = store.snapshot(database, "Fixture ready", {})

    class FixtureVault:
        def read(self, path):
            return (ready if path == store.HISTORY else b"[]"), "test"

    local = root / "local.db"
    db.initialize_database(local)
    imported = [cloud_sync.synchronize(local, root / "desktop", FixtureVault())["imported"] for _ in range(2)]
    if imported != [1, 0]:
        raise RuntimeError("Duplicate import.")
    full = {k: list(range(n)) for k, n in prep.TARGETS.items()}
    with (patch.object(prep, "inventory", return_value=full),
          patch.object(cloud_gateway.Gateway, "generate_content", side_effect=AssertionError("Unexpected call"))):
        prep.refill(database, config, root)
    print("Resumed saved research, imported once, full queues made zero calls.")
