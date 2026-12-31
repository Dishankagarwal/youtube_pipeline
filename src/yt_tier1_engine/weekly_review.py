"""Manual seven-day review. Only an allowlisted coaching selection leaves this laptop."""
from datetime import date, timedelta
import json
import os
from pathlib import Path

from . import analytics_loop, channel_analyst, cloud_sync, db, experiments, weekly_coaching
from .job_control import Stopped
from .packaging_judge import packaging_checks


def latest(database):
    with db._connect(database) as con:
        row = con.execute("""SELECT end_date,summary,shared FROM weekly_reviews
            WHERE summary IS NOT NULL ORDER BY end_date DESC LIMIT 1""").fetchone()
    if row:
        return dict(json.loads(row["summary"]), shared=bool(row["shared"]),
                    stale=row["end_date"] < (date.today() - timedelta(days=14)).isoformat())


def _film(database, vid, record, lessons):
    script = json.loads(db.get_script_package(database, vid) or "{}")
    title = script.get("selected_title", f"Video #{vid}")
    item, runtime = record["analytics"], record["counts"].get("runtime")
    if not item:
        return f"#{vid} {title} · No views reported yet."
    # A packaging audit is independent of audience size. Never infer clicks from views.
    choice = db.get_upload_record(database, vid)["thumbnail_index"]
    concepts = script.get("thumbnail_concepts") or []
    if choice and 0 < choice <= len(concepts):
        script["thumbnail_concepts"] = [concepts[choice - 1]]
    flags = packaging_checks(script)
    if any(flag.startswith("The first") for flag in flags):
        lessons.add("subject")
    if any(flag.startswith("Thumbnail") for flag in flags):
        lessons.add("thumbnail")
    if runtime and runtime < 600:
        lessons.add("depth")
    notes = [f"#{vid} {title}", f"{item['views']} views", f"{item['percentage']:.1f}% watched"]
    if choice:
        notes.append(f"thumbnail {choice}")
    if item["intro"] is not None:
        notes.append(f"{item['intro']:.1f}% at 30 seconds")
    if item["drop"]:
        gap, left, right = item["drop"]
        where = f"{left:.0f}–{right:.0f}% of runtime"
        if runtime:
            where = f"{round(runtime * left / 100)}–{round(runtime * right / 100)} seconds"
        notes.append(f"largest drop of {gap:.1f} points at {where}")
    if record["sources"]:
        source, views, *_ = record["sources"][0]
        notes.append(f"leading source {source.replace('_', ' ').lower()} ({views} views)")
    return " · ".join(notes)


def _publish(database, brief, report_progress):
    if os.getenv("STORYFOUNDRY_CLOUD_SYNC") == "1":
        report_progress(97, "Sharing approved lessons with the private preparation queue")
        try:
            weekly_coaching.share(cloud_sync.local_vault(), brief)
        except Stopped:
            raise
        except Exception:
            # The report is safe locally. Retry just the transfer on the next click.
            raise RuntimeError("Review saved locally. Could not share lessons. Click Review last week to retry.") from None
        with db._connect(database) as con:
            con.execute("UPDATE weekly_reviews SET shared=1 WHERE end_date=? AND brief=?",
                        (brief["end"], json.dumps(brief)))
    return latest(database)


def review(database, progress=None):
    database = Path(database)
    report_progress = progress or (lambda *args: None)
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=6)
    if not db.uploaded_videos(database):
        raise ValueError("No uploaded documentaries to review yet.")
    with db._connect(database) as con:
        pending = con.execute("SELECT brief FROM weekly_reviews WHERE end_date=? AND shared=0",
                              (end.isoformat(),)).fetchone()
        trials = dict(con.execute("SELECT video_id,strategy FROM coaching_trials"))
        previous = con.execute("SELECT summary FROM weekly_reviews WHERE end_date<=? "
                               "ORDER BY end_date DESC LIMIT 1", (str(start - timedelta(days=1)),)).fetchone()
    if pending and os.getenv("STORYFOUNDRY_CLOUD_SYNC") == "1":
        return _publish(database, weekly_coaching.decode(pending[0]), report_progress)
    try:
        service, captured, rows, missing, unavailable, snapshot = analytics_loop.collect(
            database, start, end, refresh=True, report_progress=report_progress, allow_partial=True)
    except Stopped:
        raise
    except Exception:
        raise RuntimeError("Could not read YouTube analytics. Previous guidance is unchanged.") from None
    if not rows:
        if unavailable:
            raise RuntimeError("YouTube reports are unavailable. Previous guidance is unchanged.")
        raise ValueError("YouTube has no reported views for these seven days yet. Previous guidance is unchanged.")

    report_progress(91, "Comparing documentaries and checking opening and thumbnail choices")
    analysis = channel_analyst.experiment(snapshot, trials)
    lessons = set()
    films = [_film(database, int(vid), record, lessons) for vid, record in snapshot.items()]
    brief = dict(end=str(end), strategy=analysis["strategy"], lessons=sorted(lessons))
    tips = weekly_coaching.instructions(brief)
    report_progress(93, "Checking Shorts and previous calendar month earnings when available")
    try:
        version, evidence = experiments.refresh(database, service, start, end)
        shorts = experiments.summary(version, evidence)
    except Stopped:
        raise
    except Exception:
        shorts = "Shorts metrics unavailable. Ranking unchanged."
    income = channel_analyst.revenue(service, end + timedelta(days=1))
    comparison = ""
    if previous and previous[0]:
        before = json.loads(previous[0])
        comparison = (f"{analysis['views'] - before['views']:+d} views compared with the seven days "
                      f"ending {before['end']}.")
    reported = sum(r.views - r.unknown_geography for r in rows if r.unknown_geography is not None)
    summary = dict(start=str(start), end=str(end), captured=captured, views=analysis["views"],
                   minutes=round(sum(r.minutes for r in rows), 1), subscribers=sum(r.subscribers for r in rows),
                   market_views=analysis["target_views"] if reported else None, measured=analysis["measured"],
                   strategy=brief["strategy"], reason=analysis["reason"], tips=tips, films=films,
                   comparison=comparison, shorts=shorts, income=income, goal=channel_analyst.goal(),
                   unavailable=unavailable)
    report_progress(95, "Saving the seven-day report on this laptop")
    report = analytics_loop._report(rows, missing, start, end, False)
    report += "\n## Weekly review\n\n" + analysis["reason"] + "\n\n"
    report += "".join(f"- {line}\n" for line in [*tips, *films, shorts, comparison] if line)
    if unavailable:
        report += "\nMissing data for " + ", ".join(unavailable) + ".\n"
    output = database.parent / "audience_reviews" / f"{end}.md"
    output.parent.mkdir(exist_ok=True)
    temporary = output.with_suffix(".tmp")
    temporary.write_text(report, encoding="utf8")
    temporary.replace(output)
    with db._connect(database) as con:
        con.execute("INSERT OR REPLACE INTO weekly_reviews(end_date,brief,summary,shared) VALUES(?,?,?,0)",
                    (str(end), json.dumps(brief), json.dumps(summary)))
    return _publish(database, brief, report_progress)
