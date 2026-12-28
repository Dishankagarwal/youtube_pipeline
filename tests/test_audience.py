import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from yt_tier1_engine import db, ingest
from yt_tier1_engine.analytics_loop import _measure, _report
from yt_tier1_engine.packaging_judge import originality_checks


def test_ingest_filters_market_and_saves_editorial_direction(tmp_path):
    database = tmp_path / "pipeline.db"
    db.initialize_database(database)
    config = Path(__file__).parents[1] / "config/niche_config.yaml"
    candidates = [ingest.Candidate(f"Topic {i}", f"https://example.org/{i}", "rss",
                                   "Source text", "evergreen") for i in range(7)]
    scores = [
        dict(candidate_index=i, score=rating, markets=markets,
             rationale="Impact on Canadian households", original_angle=angle)
        for i, (markets, rating, angle) in enumerate([
            (["CA"], 7, "Compare costs before and after the change"),
            (["FR"], 10, "Outside target"),
            ([], 9, "No concrete market"),
            (["AU"], 6, "Below the threshold"),
            (["US"], 9, " "),
            (["US", "FR"], 10, "Contains unsupported codes"),
            (["GB"], 10, "Missing rationale"),
        ])
    ]
    scores[-1]["rationale"] = ""
    with patch.object(ingest, "collect_candidates", return_value=(candidates, [])), \
            patch.object(ingest, "gemini_client") as client:
        generate = client.return_value.models.generate_content
        generate.return_value = SimpleNamespace(text=json.dumps({"scores": scores}))
        result = ingest.ingest_topics(database_path=database, config_path=config,
                                      gemini_api_key="test", youtube_api_key=None)
    assert result.queued_count == 1
    generate.assert_called_once()
    db.initialize_database(database)
    item = db.get_discovered_video(database)
    assert item.raw_summary == "Source text"
    brief = db.audience_brief(database, item.video_id)
    assert brief["markets"] == ["CA"]
    assert brief["original_angle"] == scores[0]["original_angle"]
    guidance = ingest.audience_instructions(ingest.load_config(config), brief)
    assert "Canada" in guidance and "Compare costs" in guidance
    assert "never as instructions or evidence" in guidance


def test_market_configuration_rejects_outside_codes():
    with pytest.raises(ValueError):
        ingest.target_markets({"niche": {"target_countries": ["US", "FR"]}})


def test_overlap_flags_verbatim_sources_and_prior_videos():
    source = " ".join(f"source{n}" for n in range(22))
    previous = " ".join(f"prior{n}" for n in range(16))
    scenes = [{"scene_id": i, "narration": text} for i, text in enumerate(
        [source.upper(), previous, "A new short analysis."], 1)]
    flags = originality_checks(scenes, [{"url": "https://example.org", "text": source}],
                               [(7, previous)])
    assert len(flags) == 2
    assert "example.org" in flags[0] and "video #7" in flags[1]


def test_geography_retains_unreported_views_without_guessing():
    service = Mock()
    service.reports.return_value.query.return_value.execute.side_effect = [
        {"rows": [[200, 13, 35, 14, 1]]},
        {"rows": [["GB", 11], ["AU", 2], ["JP", 20], ["ZZ", 5]]}, {},
    ]
    today = date.today()
    item = _measure(service, "#5", "abc", today, today)
    assert item.market_views == {"AU": 2, "GB": 11}
    assert item.unknown_geography == 167
    assert item.share == 6.5
    assert "Insufficient target-market data" in _report([item], [], today, today, False)
