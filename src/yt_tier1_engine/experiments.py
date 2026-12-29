"""Bounded strategy selection. Only the order of eligible excerpts can change."""
import json
from collections import defaultdict
from statistics import median

from . import db


def active(database):
    with db._connect(database) as con:
        row = con.execute("SELECT version FROM agent_versions WHERE role='shorts'").fetchone()
    return row[0] if row else "1.0"


def choose(samples, current):
    # Compare sibling edits to reduce topic bias. Only count one pair per parent.
    pairs = defaultdict(dict)
    for sample in samples:
        if sample["views"] >= 100 and sample["market_views"] >= 50:
            pairs[sample["video_id"]].setdefault(sample["question"], sample["retention"])
    gaps = [pair[True]-pair[False] for pair in pairs.values() if len(pair)==2]
    delta = round(median(gaps), 2) if gaps else None
    version = current
    if len(gaps) >= 5:
        if delta >= 8 and sum(g > 0 for g in gaps) >= .8*len(gaps):
            version = "2.0"
        elif delta <= -8 and sum(g < 0 for g in gaps) >= .8*len(gaps):
            version = "1.0"
    return version, {"paired_stories":len(gaps), "median_gap":delta}


def refresh(database, service, start, end):
    with db._connect(database) as con:
        records = con.execute("""SELECT video_id,scene,youtube_id FROM story_shorts
            WHERE phase='scheduled' AND substr(slot,1,10)<=? ORDER BY slot DESC LIMIT 60""",
            (str(end),)).fetchall()
    samples = []
    for vid, scene, remote in records:
        from .job_control import checkpoint
        checkpoint()
        story = json.loads(db.get_script_package(database, vid))
        source = next(s for s in story["scenes"] if s["scene_id"] == scene)
        def query(**kwargs):
            return service.reports().query(ids="channel==MINE", startDate=str(start), endDate=str(end),
                filters="video="+remote, **kwargs).execute().get("rows") or []
        totals = query(metrics="views,averageViewPercentage,subscribersGained")
        if not totals or not totals[0][0]:
            continue
        views, percentage, subscribers = totals[0]
        countries = query(dimensions="country",metrics="views")
        samples.append(dict(video_id=vid,scene=scene,views=views,retention=percentage,
            subscribers=subscribers,question="?" in source["narration"],
            market_views=sum(n for code,n in countries if code in ("US","GB","CA","AU"))))
    with db._connect(database) as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT version FROM agent_versions WHERE role='shorts'").fetchone()
        current = row[0] if row else "1.0"
        version, evidence = choose(samples,current)
        evidence.update(start=str(start), end=str(end), samples=samples)
        if version != current:
            con.execute("""INSERT INTO strategy_changes(role,previous,version,evidence,changed_at)
                VALUES('shorts',?,?,?,?)""", (current, version, json.dumps(evidence), db._utc_now()))
        con.execute("""INSERT INTO agent_versions(role,version,previous,evidence,updated_at)
            VALUES('shorts',?,?,?,?) ON CONFLICT(role) DO UPDATE SET
            previous=CASE WHEN version!=excluded.version THEN version ELSE previous END,
            version=excluded.version,evidence=excluded.evidence,updated_at=excluded.updated_at""",
            (version,current if version != current else None,json.dumps(evidence),db._utc_now()))
    return version, evidence


def summary(version, evidence):
    gap = evidence["median_gap"]
    detail = f" Median difference for question scenes {gap:+.1f} percentage points." if gap is not None else ""
    return (f"Shorts selector v{version} · {evidence['paired_stories']} comparable stories."
            + detail + " " + ("Prioritize question scenes." if version=="2.0" else "Keep standard ranking."))
