"""Weekly production supervision. Only trusted code can dispatch an operation."""
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from pydantic import ValidationError

from . import db
from .job_control import Stopped
from .usage import usage_summary

# Version the behaviour independently of the underlying API model.
ROLES = {
    "manager": ("General manager", "Operations", "Rules", "1.1"),
    "performance": ("Performance analyst", "Research", "YouTube", "1.0"),
    "trends": ("Trend analyst", "Research", "Feeds", "1.0"),
    "audience": ("Audience analyst", "Research", "Gemini", "1.0"),
    "research": ("Researcher", "Research", "Gemini", "1.0"),
    "writer": ("Scriptwriter", "Creative", "Gemini", "1.0"),
    "evidence": ("Fact checker", "Research", "Gemini + local", "1.1"),
    "director": ("Creative director", "Creative", "Gemini + local", "1.0"),
    "visual": ("Visual designer", "Creative", "Local 3D + assets + optional FLUX", "1.1"),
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
    "manager": "Resume verified work. Respect budgets and both gates. Keep rehearsals local.",
    "performance": "Compare retention and US, GB, CA and AU audience share. Treat sparse results as uncertain.",
    "trends": "Prefer fresh, sourced stories with a visible mechanism and a real decision.",
    "audience": "Identify who in the target markets faces that decision. Never infer a regional impact from a global estimate.",
    "research": "Distinguish estimates from measurements. Capture dates, denominators and limitations. Look for a concrete process the viewer can see.",
    "writer": "Open on a consequence within 15 seconds. Connect each question to a sourced payoff. Preserve ranges, roles and uncertainty. Never invent local effects to target a country. Aim for 10–12 spoken minutes without padding.",
    "evidence": "Check the scope, dates and units of each comparison. Treat artwork and reenactments as illustrations, never evidence.",
    "director": "Match cuts to exact narration cues. Show a cause followed by its effect. Vary settings across the story. Avoid returning to the same device, server rack or visual metaphor in every scene.",
    "visual": "Prefer licensed footage and relevant 3D action. Plan one distinct illustration beat per suitable non-chart scene with a tangible subject and setting. Never invent evidence.",
    "sound": "Write short, natural spoken sentences. Leave room for pauses. Use measured narration as the edit clock.",
    "thumbnail": "Use one recognizable subject and a short readable overlay. Never show internal directions or imply an unsupported outcome.",
    "shorts": "Choose distinct cited moments with a standalone payoff. Keep captions aligned with the master.",
    "production": "Play each edited sequence once. Preserve source context and verified charts. Report missing shots.",
    "judge": "Check evidence coverage, timing, blank or frozen frames, visual variety and readable thumbnails before release.",
    "seo": "Make a specific promise the opening delivers. Keep claims qualified and descriptions consistent with the sources.",
    "publisher": "Verify metadata, disclosure, captions, thumbnail and destination. Never publish from a rehearsal.",
    "storage": "Preserve masters, source credits and shot lists. Only clean verified disposable files after successful delivery.",
}


def brief(*roles):
    """Share only the relevant editorial guidance with each model call."""
    return " ".join(BRIEFS[role] for role in roles) + " "


_current = ContextVar("production_manager", default=None)
_cooldowns = ContextVar("provider_cooldowns", default=None)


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
def supervise(database):
    # A new weekly run owns the single dashboard worker. Previous work can
    # remain open if the machine lost power in the middle of an assignment.
    with db._connect(database) as con:
        con.execute("""UPDATE agent_work SET status='interrupted', finished_at=?,
                       decision='Previous session ended before reporting completion'
                       WHERE status='running'""", (db._utc_now(),))
    token = _current.set((database, uuid.uuid4().hex))
    cooldowns = _cooldowns.set({})
    try:
        with assignment("manager", None, "Coordinate weekly production") as outcome:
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
        raise
    finally:
        with db._connect(database) as con:
            con.execute("""UPDATE agent_work SET status=?,decision=?,finished_at=?,elapsed_ms=?
                           WHERE id=?""", (outcome["status"], outcome["decision"], db._utc_now(),
                                          round(1000 * (time.monotonic()-start)), work))


def delegate(role, vid, task_label, action, /, *args, **kwargs):
    with assignment(role, vid, task_label):
        return action(*args, **kwargs)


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
        # Include the latest assignment for every role plus recent decisions.
        rows = con.execute("""
            SELECT * FROM agent_work WHERE id IN (
                SELECT max(id) FROM agent_work GROUP BY role
                UNION SELECT id FROM (SELECT id FROM agent_work ORDER BY id DESC LIMIT 60)
            ) ORDER BY id DESC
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
    return {"roster": roster, "history": history[:60],
            "experiment": experiments.summary(strategy["version"],json.loads(strategy["evidence"]))
                if strategy else "Shorts ranking awaits audience data.",
            "requests": usage["today"]["requests"], "limit": usage["daily_limit"]}
