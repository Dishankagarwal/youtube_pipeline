"""Independent production oversight. Only fixed coaching rules can enter a prompt."""
import re
from dataclasses import dataclass
from datetime import date, timedelta

from . import channel_analyst, db


def requires_editorial_review(title):
    """Keep attack research out of automated documentary production."""
    return bool(re.search(
        r"\b(?:cryptanalysis|cryptanalytic|(?:collision|preimage|key[- ]recovery) attacks?|"
        r"encryption paper|privilege escalation|remote code execution|memory corruption|"
        r"unauthorized exfiltration|root without a password)\b",
        title, re.IGNORECASE,
    ))


@dataclass(frozen=True)
class Lesson:
    roles: tuple[str, ...]
    instruction: str


LESSONS = {
    "scene_count": Lesson(("writer",),
        "The previous draft had the wrong scene count. Return 8–24 separate scene objects. "
        "Use four acts with four scenes each. Count them again before returning. "
        "Split explanations at sentence boundaries. Keep every claim supported."),
    "direction_notes": Lesson(("writer",),
        "Leave direction out of the script response. The creative director will supply the shot list "
        "and stage notes after approval. If present, sound must fit 120 characters and transition 180."),
    "scene_fields": Lesson(("writer",),
        "Check each scene. Include spoken narration, a visual_brief, a 3–8 word headline and a 1–20 word takeaway. "
        "Use a single 2–4 word search phrase for stock_video and null for other types. "
        "Only custom_chart takes a chart_dataset_ref and it must exist in the catalog."),
    "opening_hook": Lesson(("writer",),
        "Start scene 1 with the exact hook_30s_text including punctuation, without a preamble, "
        "and include its hook_fact_ref. Continue the story immediately after that sentence."),
    "visual_balance": Lesson(("writer",),
        "Balance spoken duration, not the number of shots. Allocate 40–60% of the words to stock_video "
        "and the rest to the other visual types. Preserve all chart evidence."),
    "script_format": Lesson(("writer",),
        "Copy the requested format_style exactly. Do not choose a different format for this story."),
    "sources": Lesson(("trends", "audience", "research", "writer", "evidence"),
        "A prior evidence check failed. Prefer a narrow decision with primary excerpts. "
        "For each claim preserve the original units, date, denominator and forecast status. "
        "Drop any clause that its own citation cannot support."),
    "packaging": Lesson(("seo", "thumbnail", "writer"),
        "The packaging needs revision. Give the title, opening sentence and thumbnail the same "
        "specific subject. Remove unsupported numbers, scope changes and invented consequences."),
    "structure": Lesson(("writer",),
        "A draft failed validation. Audit the requested schema before submission, use sequential scene "
        "IDs, preserve the exact approved hook and check every reference against the supplied catalog."),
    "coverage": Lesson(("director", "visual", "production"),
        "A visual review found thin or repetitive coverage. Start each scene with a different action. "
        "Give five independently filmable moments spread through the narration, including a change "
        "of location or scale and a visible consequence. Avoid reused device poses and generic symbols."),
    "duration": Lesson(("sound", "writer"),
        "A measured cut missed the length target. Budget the acts before writing and develop one "
        "more sourced mechanism or example when the evidence permits. Do not pad or alter speech speed."),
    "chart": Lesson(("research", "writer", "director", "evidence"),
        "A chart needed correction. Verify every plotted point and label against its exact source. "
        "If a point is uncertain, use an attributed verbal explanation instead."),
    "timing": Lesson(("production", "shorts", "sound"),
        "Caption or chapter alignment failed. Keep complete sentences, preserve scene boundaries "
        "and revalidate timings against measured audio before export."),
    "discovery": Lesson(("trends", "audience", "research"),
        "Discovery returned no usable stories. Look for an undercovered decision with primary data "
        "and a concrete consequence for viewers in the target markets. Keep the evidence bar unchanged."),
    "release": Lesson(("publisher", "manager"),
        "Check the saved upload ID, destination, caption state and reservation. Do not replay a remote write."),
    "storage": Lesson(("storage", "manager"),
        "Check the archive result and preserve local masters. Do not clean up unverified deliverables."),
}


def storyboard_reviews(scenes):
    """Identify missing, stale or reused setups before spending the image budget."""
    from .director import usable
    from .visual_manager import VisualManager

    manager = VisualManager(len(scenes))
    issues = {}
    for scene in scenes:
        if scene.visual_type == "custom_chart":
            continue
        beats = usable(scene.direction.beats if scene.direction else [], scene.narration)
        candidates = [b for b in beats if b.shot in {"footage", "illustration"}]
        distinct = sum(manager.new_subject(b.subject, scene.scene_id) for b in candidates)
        if distinct < 3:
            issues[scene.scene_id] = (
                f"Only {distinct} fresh, filmable setups have valid spoken cues. "
                + ("Replace repeated compositions, device poses and text-dependent shots."
                   if len(candidates) >= 3 else "Add missing cues across the beginning, middle and end.")
            )
    return issues


def verify_schedule(database, pending):
    """Reconcile the manager's completed slots locally. No external writes or retries."""
    confirmed = set()
    with db._connect(database) as con:
        for row in pending:
            saved = con.execute("""
                SELECT v.youtube_video_id FROM weekly_production w JOIN videos v ON v.id=w.video_id
                WHERE w.slot=? AND w.video_id=? AND w.phase='scheduled' AND v.status='UPLOADED'
                AND w.detail=v.youtube_video_id AND v.youtube_video_id != ''
            """, (row["slot"], row["video_id"])).fetchone()
            if not saved or saved[0] in confirmed:
                raise RuntimeError("Schedule reconciliation failed. Check Studio before another upload.")
            confirmed.add(saved[0])
    return len(confirmed)


def assess(role, result):
    """Check structured returns as well as exceptions. A completed call can require revision."""
    if role == "evidence" and isinstance(result, dict):
        rejected = [k for k, v in result.items() if getattr(v, "verdict", None) != "supported"]
        if rejected:
            return "packaging" if 0 in rejected else "sources"
    if role == "judge" and isinstance(result, dict) and result.get("issues"):
        return "packaging" if all("thumbnail" in i.lower() for i in result["issues"]) else "coverage"
    if role == "trends" and getattr(result, "queued_count", None) == 0:
        return "discovery"
    if role == "audience" and isinstance(result, list) and not result:
        return "discovery"
    if role == "shorts" and isinstance(result, list) and not result:
        return "timing"
    if role == "storage" and isinstance(result, dict) and result.get("skipped"):
        return "storage"
    return ""


def classify(role, task, status, detail):
    if task == "Chart correction" or task == "Chart evidence":
        return "chart"
    if status not in {"held", "warning", "failed"}:
        return ""
    if role == "judge":
        if task == "Gate 1":
            return "sources"
        if task == "Gate 2":
            return "timing"
        if task == "Visual quality":
            return "packaging" if "thumbnail" in detail.lower() else "coverage"
    if role == "sound" and task == "Spoken duration":
        return "duration"
    if role == "storage" and status == "warning" and "off" in detail.lower():
        return ""
    if role in ("publisher", "storage"):
        return "release" if role == "publisher" else "storage"
    if role in ("visual", "director"):
        return "coverage"
    if "ValueError" in detail or "ValidationError" in detail or "IncompleteReview" in detail:
        if role == "writer" and ("scenes (too_short)" in detail or "scenes (too_long)" in detail):
            return "scene_count"
        if role == "writer" and ".direction." in detail:
            return "direction_notes"
        return {"writer": "structure", "seo": "packaging", "evidence": "sources",
                "research": "sources", "audience": "discovery"}.get(role, "")
    return ""


def review(con, work_id, role, task, status, detail, lesson=""):
    code = lesson or classify(role, task, status, detail)
    verdict = {"held": "hold", "stopped": "stopped", "failed": "failed",
               "warning": "warning", "interrupted": "interrupted"}.get(status, "observed")
    if code and status in {"completed", "warning"}:
        verdict = "revise"
    elif role == "judge" and task in ("Gate 1", "Gate 2") and status == "completed":
        verdict = "passed"
    con.execute("INSERT OR IGNORE INTO supervisor_reviews VALUES (?,?,?,?)",
                (work_id, verdict, code, db._utc_now()))


def backfill(con):
    """Classify recorded decisions without copying their free text into model instructions."""
    for row in con.execute("""
        SELECT w.id,w.role,w.assignment,w.status,w.decision FROM agent_work w
        LEFT JOIN supervisor_reviews s ON w.id=s.work_id
        WHERE w.finished_at IS NOT NULL AND s.work_id IS NULL ORDER BY w.id
    """):
        review(con, *row)


def active_lessons(con, *, exclude_video=None):
    """Retire lessons after three clean subsequent runs of that stage or 30 days."""
    active = {}
    passes = {}
    since = (date.today() - timedelta(days=30)).isoformat()
    rows = con.execute("""
        SELECT w.role,w.assignment,w.batch,w.video_id,r.verdict,r.lesson FROM supervisor_reviews r
        JOIN agent_work w ON w.id=r.work_id
        WHERE w.finished_at>=? ORDER BY w.id DESC LIMIT 500
    """, (since,))
    for role, task, batch, vid, verdict, code in rows:
        if exclude_video is not None and vid == exclude_video:
            continue
        if code in LESSONS and len(passes.get(code, ())) < 3:
            active.setdefault(code, vid)
        if verdict == "passed":
            cleared = ("sources", "packaging", "structure", "chart", "scene_count", "direction_notes",
                       "scene_fields", "opening_hook", "visual_balance", "script_format") if task == "Gate 1" else (
                "coverage", "timing", "duration")
        elif verdict == "observed":
            cleared = {"storage": ("storage",), "publisher": ("release",),
                       "trends": ("discovery",)}.get(role, ())
        else:
            continue
        for cleared_code in cleared:
            passes.setdefault(cleared_code, set()).add((batch, vid))
    return active


def guidance(con, roles, *, exclude_video=None):
    """Bound context, keep operational detail local, never quote raw web or model outputs."""
    notes = []
    for code in active_lessons(con, exclude_video=exclude_video):
        lesson = LESSONS[code]
        if code not in {"release", "storage"} and set(roles).intersection(lesson.roles):
            notes.append(lesson.instruction)
    result = notes[:2]
    editorial = {"performance", "audience", "trends", "research", "seo", "writer", "director", "thumbnail", "visual"}
    if editorial.intersection(roles):
        from . import weekly_coaching
        analysis = channel_analyst.status(con)
        week = weekly_coaching.current(con)
        if week:
            result.extend(weekly_coaching.instructions(week, roles))
        else:
            result.append(analysis["instruction"])
        if not week and analysis.get("strategy") == "pacing":
            # Calculated from numeric retention points. No source text enters a prompt.
            result.append(analysis["reason"])
        for src in analysis["sources"]:
            if (src["code"] == "original" and {"trends", "writer", "visual"}.intersection(roles)
                    or src["code"] == "promise" and {"seo", "thumbnail"}.intersection(roles)
                    or src["code"] == "intro" and {"writer", "director"}.intersection(roles)):
                result.append(src["tip"])
    return result


def overview(con):
    analysis = channel_analyst.status(con)
    totals = dict(con.execute("SELECT verdict,count(*) FROM supervisor_reviews GROUP BY verdict"))
    lessons = [dict(code=code, roles=LESSONS[code].roles, instruction=LESSONS[code].instruction,
                    video_id=vid) for code, vid in active_lessons(con).items()]
    return dict(name="Production supervisor", reviewed=sum(totals.values()),
                totals=totals, lessons=lessons, analyst=analysis)
