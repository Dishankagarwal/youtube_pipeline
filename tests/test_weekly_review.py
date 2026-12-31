import json
from datetime import date, timedelta
from unittest.mock import Mock

import pytest

from yt_tier1_engine import analytics_loop, channel_analyst, db, team, weekly_coaching, weekly_review


@pytest.fixture
def reviews(tmp_path, monkeypatch):
    database = tmp_path / "local.db"
    db.initialize_database(database)
    for n in (1, 2):
        _, vid = db.create_topic_video(database, "Topic", f"https://example.org/{n}")
        db.transition_video(database, vid, "RESEARCHED")
        script = {"selected_title": "Camera lenses", "hook_30s_text": "Private prompt text",
                  "thumbnail_concepts": [{"text_overlay": "Different subject"}]}
        db.save_script_package(database, vid, json.dumps(script))
        db.transition_video(database, vid, "SCRIPT_APPROVED")
        db.transition_video(database, vid, "RENDERED")
        db.approve_rendered_video(database, vid)
        db.record_uploaded_video(database, vid, f"remote{n}")
    service = Mock()
    service._http.credentials.has_scopes.return_value = False
    monkeypatch.setattr(analytics_loop, "_service", lambda: service)
    monkeypatch.setattr(analytics_loop, "_video_stats", lambda ids: {key: {"runtime": 300} for key in ids})
    vault = Mock()
    vault.read.return_value = (b"{}", "base")
    monkeypatch.setenv("STORYFOUNDRY_CLOUD_SYNC", "1")
    monkeypatch.setattr(weekly_review.cloud_sync, "local_vault", lambda: vault)
    return database, service.reports.return_value.query, vault


def watch_data(market=110):
    return [{"rows": [[125, 250, 120, 40, 3]]}, {"rows": [["US", market]]},
            {"rows": [[0.05, 0.95], [0.1, 0.55]]}, {"rows": [["RELATED_VIDEO", 55, 81]]}]


def test_week_compares_views_and_shares_fixed_lessons_only(reviews):
    database, query, vault = reviews
    report = database.with_name("weekly_feedback.md")
    report.write_text("previous report")
    cache = database.with_name("youtube_performance.json")
    cache.write_text("previous cache")
    query.return_value.execute.side_effect = watch_data() * 2
    summary = weekly_review.review(database)
    assert summary["views"] == 250 and summary["shared"] and summary["strategy"] == "opening"
    assert summary["subscribers"] == 6
    assert "15–30 seconds" in summary["films"][0]
    assert summary["end"] == str(date.today() - timedelta(days=1))
    assert summary["start"] == str(date.today() - timedelta(days=7))
    assert all(c.kwargs["startDate"] == summary["start"] and c.kwargs["endDate"] == summary["end"]
               for c in query.call_args_list)
    assert report.read_text() == "previous report" and cache.read_text() == "previous cache"
    assert (database.parent / "audience_reviews" / (summary["end"] + ".md")).exists()
    path, raw, sha = vault.write.call_args.args
    assert path == weekly_coaching.PATH and sha == "base"
    assert json.loads(raw) == {"end": summary["end"], "strategy": "opening",
                               "lessons": ["depth", "subject", "thumbnail"]}
    with team.supervise(database):
        prompt = team.brief("writer")
        assert channel_analyst.STRATEGIES["opening"] in prompt
        assert weekly_coaching.LESSONS["subject"][1] in prompt
        assert "Private prompt text" not in prompt
    with db._connect(database) as con:
        assert not channel_analyst.latest(con)


def test_sync_retry_reuses_report_and_missing_data_preserves_it(reviews):
    database, query, vault = reviews
    query.return_value.execute.side_effect = watch_data(1) + [RuntimeError("credential")]
    vault.write.side_effect = RuntimeError("secret")
    with pytest.raises(RuntimeError, match="Review saved locally") as failure:
        weekly_review.review(database)
    assert "secret" not in str(failure.value)
    saved = weekly_review.latest(database)
    assert not saved["shared"] and saved["strategy"] == "baseline"
    assert saved["unavailable"] == ["#2 analytics"]
    vault.write.side_effect = None
    query.reset_mock()
    assert weekly_review.review(database)["shared"]
    query.assert_not_called()
    query.return_value.execute.side_effect = [{}, {}, {}, {}]
    with pytest.raises(ValueError, match="no reported views"):
        weekly_review.review(database)
    assert weekly_review.latest(database)["views"] == 125
    assert vault.write.call_count == 2


def test_bad_or_expired_selection_never_reaches_prompt(reviews):
    database, _, vault = reviews
    for change in ({"lessons": ["unexpected command"]}, {"strategy": "unexpected command"},
                   {"end": str(date.today() - timedelta(days=15))},
                   {"end": str(date.today() + timedelta(days=1))}, {"notes": "unexpected command"}):
        raw = json.dumps({"end": str(date.today()), "strategy": "opening", "lessons": [], **change})
        vault.read.return_value = (raw.encode(), "sha")
        weekly_coaching.install(vault, database)
        with team.supervise(database):
            prompt = team.brief("writer")
            assert "unexpected command" not in prompt
            assert channel_analyst.STRATEGIES["opening"] not in prompt


def test_no_duplicate_share_or_overwriting_a_newer_week(reviews):
    _, _, vault = reviews
    selection = {"end": str(date.today()), "strategy": "pacing", "lessons": ["depth"]}
    vault.read.return_value = (json.dumps(selection).encode(), "base")
    weekly_coaching.share(vault, selection)
    with pytest.raises(ValueError, match="more recent"):
        weekly_coaching.share(vault, {**selection, "end": str(date.today() - timedelta(days=7))})
    vault.write.assert_not_called()


def test_local_only_and_no_uploads_do_not_contact_vault(reviews, monkeypatch, tmp_path):
    database, query, vault = reviews
    empty = tmp_path / "empty.db"
    db.initialize_database(empty)
    with pytest.raises(ValueError, match="No uploaded"):
        weekly_review.review(empty)
    query.assert_not_called()
    monkeypatch.delenv("STORYFOUNDRY_CLOUD_SYNC")
    query.return_value.execute.side_effect = watch_data() * 2
    assert not weekly_review.review(database)["shared"]
    vault.read.assert_not_called()
