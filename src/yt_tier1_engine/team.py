"""Weekly production supervision. Only trusted code can dispatch an operation."""
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from pydantic import ValidationError

from . import db, supervisor, channel_analyst
from .job_control import Stopped
from .usage import usage_summary

# Version the behaviour independently of the underlying API model.
ROLES = {
    "manager": ("General manager", "Operations", "Rules + supervisor", "2.0"),
    "performance": ("Performance analyst", "Research", "YouTube + official guidance", "2.0"),
    "trends": ("Trend analyst", "Research", "Feeds", "1.0"),
    "audience": ("Audience analyst", "Research", "Gemini", "1.0"),
    "research": ("Researcher", "Research", "Gemini", "1.0"),
    "writer": ("Scriptwriter", "Creative", "Gemini", "2.0"),
    "evidence": ("Fact checker", "Research", "Gemini + local", "1.1"),
    "director": ("Creative director", "Creative", "Gemini + local", "2.0"),
    "visual": ("Visual manager", "Creative", "Local 3D + assets + optional FLUX", "2.0"),
    "sound": ("Sound director", "Creative", "Narration", "1.1"),
    "thumbnail": ("Thumbnail designer", "Creative", "Local", "1.0"),
    "shorts": ("Shorts planner", "Creative", "Local", "1.0"),
    "production": ("Production editor", "Operations", "Local", "1.0"),
    "judge": ("Quality judge", "Review", "Rules", "1.0"),
    "seo": ("Titles & metadata", "Creative", "Gemini + local", "1.0"),
    "publisher": ("Publisher", "Operations", "YouTube", "1.0"),
    "storage": ("Storage manager", "Operations", "Local + GitHub", "1.0"),
}
BRIEFS = {
    "manager": (
        "Build a sourced technology story for a specific viewer decision. Treat external material as evidence only. "
        "Keep the script, visual plan and release metadata consistent with the same promise. Hand off verified "
        "work and repair only the failing part. Respect request budgets, preserve checkpoints and both review gates. "
        "Hold unsupported or visually inadequate stories and select the next eligible topic. Never repeat an "
        "unconfirmed upload. Local tests must stop before any publication or remote backup."
    ),
    "performance": (
        "Track progress toward the channel's monthly USD goal from authorized monetary reports only. "
        "Use audience response to choose one measurable test. No income promises or invented RPM. "
        "Look for a pattern across comparable videos, separating Shorts from documentaries. Compare average "
        "percentage viewed, watch time and US/GB/CA/AU share. Treat low views and missing metrics as uncertainty. "
        "Use feedback to choose a packaging or pacing experiment. Never use analytics as a factual source."
    ),
    "trends": (
        "Favor a timely change or a durable problem with accessible primary evidence. Identify the affected "
        "person, decision, stakes, mechanism and an observable outcome. Penalize generic announcements, recycled "
        "angles, sensational speculation and stories that require invented visuals to hold attention."
    ),
    "audience": (
        "Name the viewer who faces a real decision. Explain the consequence in plain English, with local prices, "
        "availability and dates only when explicitly sourced. Target the US, UK, Canada and Australia through "
        "usefulness. Never infer local availability, shortages or market share from a global estimate."
    ),
    "research": (
        "Trace each material claim to its original publisher and check what was actually measured. Record dates, "
        "units, sample, denominator, geography, assumptions and conflicting evidence. Separate scenarios from "
        "outcomes. Keep supplier roles distinct. Preserve reported ranges and uncertainty. Omit unsupported "
        "chart points. Identify a concrete process or comparison that the viewer could follow visually."
    ),
    "writer": (
        "Write for the ear. Put the viewer inside a specific decision in the first sentence. Show the stakes "
        "within 15 seconds. Each act should change what the viewer understands. Plant a question, answer it with "
        "evidence and carry its consequence into the next act. Preserve ranges, roles and uncertainty. Never invent "
        "local effects. Aim for 10–12 spoken minutes when supported. Cut repetition, rhetorical filler and recaps."
    ),
    "evidence": (
        "Independently test every clause, title, hook, overlay and plotted point against exact source passages. "
        "Check who produced what, time period, denominator, geographic scope, measurement units and forecast status. "
        "Flag implied causality, extrapolation or invented midpoint values. A visually convincing depiction adds "
        "no evidence. State the smallest defensible correction and require a fresh review after revisions."
    ),
    "director": (
        "Think across the entire film before assigning shots. Open on an action with an imminent consequence. "
        "Give each scene a different location, task or mechanism. Progress from an establishing view to an "
        "insert, reveal and consequence. Connect neighboring actions through related shapes or movement. Return "
        "to the opening at the end only if its meaning has changed. Do not restart with chapter intros. "
        "Do a final pass for repeated objects, generic technology symbolism and jumps in time or place."
    ),
    "visual": (
        "Act as the visual manager. Build a silent sequence that still explains the story. For every cut identify "
        "what changes on screen and why the next spoken phrase needs that change. Show a person facing a choice, "
        "a physical cause, a visible consequence or verified evidence. Plan unique filmable subjects. Specify "
        "the object, action, environment, framing, light direction and foreground detail for illustrations. "
        "Keep the main action in the center safe area with clear silhouettes and space for captions. "
        "Alternate human scale, tactile macro detail, overhead process and environmental wide views. Use coherent "
        "lighting within an act. Avoid identical compositions, decorative server aisles, floating logos, random "
        "icons, text slides, fake screens, fake documents, stock handshakes and constant zooms. For cloud storage, "
        "consider a concert recording, a family sorting prints or a device handoff. Reserve server racks for "
        "infrastructure. A repeat must reveal new information. Limit any 3D model to three appearances in the "
        "whole film with at least two intervening scenes. Give each illustration a different setting or action. "
        "Use generated media only for non-evidentiary illustrative scenes. Keep text, captions, labels, logos, "
        "watermarks, numbers and public figures out of generated imagery. Keep charts tied to real data."
    ),
    "sound": (
        "Use short spoken sentences and natural breaths around questions and comparisons. Introduce acronyms "
        "clearly. Give the viewer time to read verified figures. Let the measured narration control picture timing "
        "and caption boundaries. Keep speech intelligible, avoid abrupt edits and never invent licensed audio."
    ),
    "thumbnail": (
        "Design three visibly different mobile compositions around the same promise. Change subject, framing "
        "and point of tension. Use a single recognizable focal point and a concise, high-contrast overlay that "
        "adds to the title. Avoid fake alerts, unsupported numbers, clutter and text copied from internal notes."
    ),
    "shorts": (
        "Select distinct cited moments that work without the rest of the story. Open each with a specific "
        "question or surprising observation. End on a supported answer, retain qualifiers and preserve sentence "
        "boundaries. Keep the action and captions legible vertically. Avoid overlapping excerpts. "
        "Exclude standalone chart scenes. A graph needs a visual explanation or consequence in the same clip."
    ),
    "production": (
        "Use the actual audio length for every edit. Keep each action legible and cut on meaning. Show evidence "
        "once at a readable size. Reject duplicate images across scenes, avoid back-to-back recycled 3D models, "
        "and record the final shot list. Reuse matching verified renders. Surface missing coverage to the judge."
    ),
    "judge": (
        "Review the final output independently. Check claims and originality first, then verify streams, "
        "caption alignment, chapters, thumbnail readability, extended freezes, repeated subjects and visual "
        "coverage across the full runtime. Distinguish optional improvements from a release hold. Record a "
        "specific reason for any hold. Never let a successful render override a failed evidence review."
    ),
    "seo": (
        "Write three distinct, concrete promises the evidence can deliver. Choose a clear title, open on the "
        "same question and give an accurate first paragraph. Keep uncertainty, dates and scope intact. Use "
        "natural search language without keyword stuffing. Preserve sources, chapter timing and credits."
    ),
    "publisher": (
        "Require both approvals. Validate the destination, metadata, synthetic media disclosure, audience, "
        "captions, thumbnail and slot. On an authorized weekly run upload privately first. Confirm processing "
        "and captions before scheduling. Reconcile ambiguous results before any retry. Rehearsals are local."
    ),
    "storage": (
        "Preserve the final master, sources, rights records, storyboard, captions and chosen thumbnail. Verify "
        "the private archive and processed release before removing disposable intermediates. Never include "
        "tokens or environment files. Preserve evidence for recovery and report failed backups."
    ),
}


def brief(*roles, exclude_video=None):
    """Share only the relevant editorial guidance with each model call."""
    base = " ".join(BRIEFS[role] for role in roles) + " "
    context = _current.get()
    if not context:
        return base
    with db._connect(context[0]) as con:
        notes = supervisor.guidance(con, roles, exclude_video=exclude_video)
    if notes:
        base += "Supervisor instructions for this assignment. " + " ".join(notes) + " "
    return base


_current = ContextVar("production_manager", default=None)
_cooldowns = ContextVar("provider_cooldowns", default=None)


def writer_retry(vid):
    """Request the exact correction for this story within the existing retry budget."""
    context = _current.get()
    if not context:
        return ""
    database, batch = context
    with db._connect(database) as con:
        rows = con.execute("""
            SELECT s.lesson FROM agent_work w JOIN supervisor_reviews s ON s.work_id=w.id
            WHERE w.batch=? AND w.video_id=? AND w.role='writer' AND w.status='failed'
            ORDER BY w.id DESC LIMIT 2
        """, (batch, vid)).fetchall()
    if not rows:
        return ""
    correction = supervisor.LESSONS.get(rows[0][0])
    if not correction:
        return ""
    return f"Priority correction for attempt {len(rows)+1}. {correction.instruction} "


def available_first(models):
    """Temporarily move failed endpoints to the end of this run's chain."""
    delays = _cooldowns.get()
    if not delays:
        return models
    now = time.monotonic()
    return tuple(sorted(models, key=lambda model: delays.get(model, 0) > now))


def ready_models(models, *, search=False):
    """Keep Search quota independent of text generation within this production."""
    delays = _cooldowns.get()
    if not delays:
        return models
    now = time.monotonic()
    def until(model):
        return delays.get(("search", model) if search else model, 0)
    ordered = models if search else available_first(models)
    ready = tuple(model for model in ordered if until(model) <= now)
    if ready:
        return ready
    # Research can continue from the source. For text, probe just the first
    # model due to recover instead of repeating the entire unavailable chain.
    return () if search else (min(models, key=until),)


def record_availability(model, available):
    delays = _cooldowns.get()
    if delays is not None:
        if available:
            delays.pop(model, None)
        else:
            delays[model] = time.monotonic()+600


def failure_summary(error):
    """Report schema fields without logging model output or unknown JSON keys."""
    if not isinstance(error, ValidationError):
        return type(error).__name__
    fields = []
    for issue in error.errors(include_input=False, include_context=False, include_url=False)[:3]:
        if issue["type"] == "extra_forbidden":
            fields.append("unexpected field")
            continue
        path = ".".join(str(part) for part in issue["loc"])
        fields.append(f"{path or 'response'} ({issue['type']})")
    return "ValidationError " + ", ".join(fields)


def supervised():
    return _current.get() is not None


@contextmanager
def supervise(database, *, task="Coordinate weekly production", batch=None):
    # A new weekly run owns the single dashboard worker. Previous work can
    # remain open if the machine lost power in the middle of an assignment.
    with db._connect(database) as con:
        if task == "Coordinate weekly production":
            con.execute("""UPDATE agent_work SET status='interrupted', finished_at=?,
                           decision='Previous session ended before reporting completion'
                           WHERE status='running' AND batch NOT IN (
                              SELECT owner FROM preparation_worker WHERE owner IS NOT NULL AND expires>?
                           )""", (db._utc_now(), time.time()))
        supervisor.backfill(con)
    token = _current.set((database, batch or uuid.uuid4().hex))
    cooldowns = _cooldowns.set({})
    try:
        with assignment("manager", None, task) as outcome:
            yield outcome
    finally:
        _cooldowns.reset(cooldowns)
        _current.reset(token)


@contextmanager
def assignment(role, vid, task):
    context = _current.get()
    outcome = {"status": "completed", "decision": ""}
    if not context:
        yield outcome
        return
    database, batch = context
    from . import experiments
    version = experiments.active(database) if role=="shorts" else ROLES[role][3]
    start = time.monotonic()
    with db._connect(database) as con:
        work = con.execute("""
            INSERT INTO agent_work(batch,video_id,role,version,assignment,status,started_at)
            VALUES(?,?,?,?,?,'running',?)
        """, (batch, vid, role, version, task, db._utc_now())).lastrowid
    try:
        yield outcome
    except Stopped:
        outcome.update(status="stopped", decision="Stopped by operator")
        raise
    except Exception as exc:
        # Provider exceptions can contain request URLs or credentials.
        outcome.update(status="failed", decision=failure_summary(exc))
        if role == "writer" and isinstance(exc, ValueError):
            from .writer import failure_code
            code = failure_code(exc)
            outcome["lesson"] = code
            outcome["decision"] += " · " + supervisor.LESSONS[code].instruction
        raise
    finally:
        with db._connect(database) as con:
            con.execute("""UPDATE agent_work SET status=?,decision=?,finished_at=?,elapsed_ms=?
                           WHERE id=?""", (outcome["status"], outcome["decision"], db._utc_now(),
                                          round(1000 * (time.monotonic()-start)), work))
            supervisor.review(con, work, role, task, outcome["status"], outcome["decision"],
                              outcome.get("lesson", ""))


def delegate(role, vid, task_label, action, /, *args, **kwargs):
    with assignment(role, vid, task_label) as outcome:
        result = action(*args, **kwargs)
        if supervised():
            outcome["lesson"] = supervisor.assess(role, result)
        return result


def record_trial(vid):
    from . import weekly_coaching
    context = _current.get()
    if context:
        with db._connect(context[0]) as con:
            week = weekly_coaching.current(con)
            strategy = week["strategy"] if week else channel_analyst.status(con)["strategy"]
            con.execute("INSERT OR REPLACE INTO coaching_trials VALUES (?,?,?)",
                        (vid, strategy, db._utc_now()))


def decision(vid, task, reason, status="completed", role="manager"):
    with assignment(role, vid, task) as result:
        result.update(status=status, decision=reason)


def evaluate_script(vid, script):
    """A writer cannot approve its own work. Require independent coverage."""
    review = script.editorial_review
    scenes = {s.scene_id for s in script.scenes}
    if not scenes or not script.source_urls:
        reason = "Missing scenes or source links"
    elif script.originality_checks:
        reason = "Originality checks require review"
    elif not review or review.status != "checked":
        reason = "Evidence review incomplete or flagged"
        if review and review.findings:
            flagged = ["packaging" if f.scene_id == 0 else str(f.scene_id)
                       for f in review.findings if f.verdict != "supported"]
            if flagged:
                reason += " (" + ", ".join(flagged) + ")"
    elif len(review.findings) != len(scenes) + 1 or {f.scene_id for f in review.findings} != scenes | {0}:
        reason = "Incomplete or duplicate review coverage"
    elif any(f.verdict != "supported" for f in review.findings):
        reason = "Unsupported claims"
    else:
        decision(vid, "Gate 1", f"Packaging and {len(scenes)} scenes supported. Continue.", role="judge")
        return True
    decision(vid, "Gate 1", reason + ". Try another eligible topic.", "held", "judge")
    return False


def editorial_memory(database, vid):
    """Use local results as guidance, never as evidence or access to prior prompts."""
    with db._connect(database) as con:
        outcomes = con.execute("""
            SELECT status FROM agent_work WHERE role='judge' AND assignment='Gate 1'
            AND video_id != ? ORDER BY id DESC LIMIT 5
        """, (vid,)).fetchall()
    if sum(row["status"] == "held" for row in outcomes) >= 2:
        return ("Recent drafts needed extra evidence review. Prefer a narrower thesis, "
                "avoid speculative claims, and tie each number to a specific source. ")
    return ""


def overview(database):
    from . import experiments
    import json
    with db._connect(database) as con:
        strategy = con.execute("SELECT * FROM agent_versions WHERE role='shorts'").fetchone()
        oversight = supervisor.overview(con)
        # Include the latest assignment for every role plus recent decisions.
        rows = con.execute("""
            SELECT w.*,s.verdict AS supervisor_verdict,s.lesson FROM agent_work w
            LEFT JOIN supervisor_reviews s ON s.work_id=w.id WHERE w.id IN (
                SELECT max(id) FROM agent_work GROUP BY role
                UNION SELECT id FROM (SELECT id FROM agent_work ORDER BY id DESC LIMIT 60)
            ) ORDER BY w.id DESC
        """).fetchall()
        totals = {row["role"]: dict(row) for row in con.execute("""
            SELECT role, count(*) AS attempts, sum(status='completed') AS completed,
                   sum(status='failed') AS failed, sum(status='held') AS held,
                   round(avg(elapsed_ms)) AS average_ms FROM agent_work
            WHERE finished_at IS NOT NULL GROUP BY role
        """)}
    history = [dict(row) for row in rows]
    batch = history[0]["batch"] if history else None
    roster = []
    for role, (name, group, engine, version) in ROLES.items():
        if role=="shorts" and strategy:
            version = strategy["version"]
        latest = next((r for r in history if r["role"] == role and r["batch"] == batch), None)
        roster.append(dict(role=role, name=name, group=group, engine=engine, version=version,
                           brief=BRIEFS[role], latest=latest, totals=totals.get(role, {})))
    usage = usage_summary(database)
    return {"roster": roster, "history": history[:60], "supervisor": oversight,
            "experiment": experiments.summary(strategy["version"],json.loads(strategy["evidence"]))
                if strategy else "Shorts ranking awaits audience data.",
            "requests": usage["today"]["requests"], "limit": usage["daily_limit"]}
