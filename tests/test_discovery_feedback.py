from unittest.mock import Mock, patch

from yt_tier1_engine import analytics_loop as analytics
from yt_tier1_engine.packaging_judge import packaging_checks
from yt_tier1_engine.visuals import CommonsCandidate, _query_commons_image, _illustration


def test_late_topic_vague_and_numeric_overlay():
    script = {
        "selected_title": "Why Buy a Camera When Your Phone Has One?",
        "scenes": [{"narration": "Car apps share data. " * 10 + "Consider a camera."}],
        "thumbnail_concepts": [{"text_overlay": "The Convenience Trade"}, {"text_overlay": "92%"}],
    }
    flags = packaging_checks(script)
    assert any("first 35" in flag for flag in flags)
    assert any("Thumbnail 1" in flag for flag in flags)
    assert any("unit" in flag for flag in flags)
    script.update(scenes=[{"narration": "Cameras have changed."}],
                  thumbnail_concepts=[{"text_overlay": "Phone or camera?"}])
    assert packaging_checks(script) == []
    assert packaging_checks({"selected_title": "Why Bigger LLMs Resist",
                             "hook_30s_text": "Tell a language model to stop."}) == []


def test_illustrations_and_commons_relevance():
    assert _illustration(0, "Why buy a camera?").tobytes() != _illustration(0, "How AI works").tobytes()
    unrelated = CommonsCandidate("a", "b", "cc", "url", "artist", 1920, 1080, "Thomas feels home")
    relevant = CommonsCandidate("a", "b", "cc", "url", "artist", 1920, 1080, "Server training cluster")
    with patch("yt_tier1_engine.visuals._http_json"), patch("yt_tier1_engine.visuals._commons_candidates") as media:
        media.return_value = [unrelated, relevant]
        assert _query_commons_image("server cluster") == relevant
        media.return_value = [unrelated]
        assert _query_commons_image("server cluster") is None


def test_refresh_keeps_missing_analytics_distinct_from_counts(tmp_path, monkeypatch):
    service = Mock()
    monkeypatch.setattr(analytics, "_service", lambda: service)
    monkeypatch.setattr(analytics, "uploaded_videos", lambda _: [(5, "ai"), (7, "camera")])
    monkeypatch.setattr(analytics, "get_script_package", lambda *args: None)
    monkeypatch.setattr(analytics, "_video_stats", lambda ids: {
        "ai": {"viewCount": 21, "runtime": 300}, "camera": {"viewCount": 2, "runtime": 180},
    })
    query = service.reports.return_value.query
    query.return_value.execute.side_effect = [
        {"rows": [[10, 20, 120, 40, 0]]}, {}, {"rows": [[.1, .8], [.2, .6]]},
        {"rows": [["YT_SEARCH", 3, 4], ["RELATED_VIDEO", 7, 16]]}, {}, {},
    ]
    db = tmp_path / "pipeline.db"
    output = analytics.write_feedback(db, tmp_path / "feedback.md", refresh=True)
    first = analytics.saved_performance(db, 5)
    assert first["counts"]["viewCount"] == 21
    assert first["analytics"]["views"] == 10
    assert first["analytics"]["intro"] == 80
    assert first["sources"][0][0] == "RELATED_VIDEO"
    assert query.call_args.kwargs["dimensions"] == "insightTrafficSourceType"
    assert analytics.saved_performance(db, 7)["analytics"] is None
    assert "from #5 with a title" not in output.read_text(encoding="utf8")
    analytics.write_feedback(db, tmp_path / "example.md", refresh=True, dry_run=True)
    assert analytics.saved_performance(db, 5) == first
