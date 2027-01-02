"""Bounded background preparation. No YouTube access or release reservations."""
import json
import os
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from . import automation, db, director, ingest, job_control, research, script_gen, supervisor, team
from .evidence import UnsupportedStory
from .usage import RequestLimitReached

TARGETS = {"discovered": 12, "researched": 12, "ready": 10}
MINIMUMS = {"discovered": 10, "researched": 10, "ready": 7}
LEASE_SECONDS = 45 * 60


class PreparationPaused(RuntimeError):
    """Carry the HTTP status to the workflow without exposing provider text."""

    def __init__(self, message, code):
        super().__init__(message)
        self.code = code if type(code) is int and 400 <= code < 600 else None


def eligible_source(title, url):
    # A watch-page description is not a readable primary source.
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    return bool(parsed.scheme in ("http", "https") and host and not supervisor.requires_editorial_review(title)
                and host not in {"youtu.be", "youtube.com", "eprint.iacr.org"}
                and not host.endswith(".youtube.com"))


def _readable(row, output):
    try:
        sources = json.loads(row["excerpts_json"] or "[]")
        sources = [s for s in sources if s["text"].strip()]
        dossier = research.ResearchDossier.model_validate_json(row["dossier_json"] or "{}")
        research._verify_extractable_source(dossier, sources)
        path = Path(output) / str(row["id"]) / "dossier.json"
        return bool(dossier.claims and json.loads(path.read_text(encoding="utf8")) == json.loads(row["dossier_json"]))
    except (OSError, KeyError, TypeError, AttributeError, ValueError):
        return False


def inventory(database, output):
    """Only count usable, unreserved stories. A story belongs to one stage."""
    queues = {k: [] for k in (*TARGETS, "rendered", "held", "pending")}
    with db._connect(database) as con:
        rows = con.execute("""
            SELECT v.id,v.status,t.source_title,t.source_url,p.stage,d.dossier_json,e.excerpts_json,
                   s.video_id AS saved
            FROM videos v JOIN topics t ON t.id=v.topic_id
            JOIN audience_briefs b ON b.video_id=v.id
            LEFT JOIN preparation_items p ON p.video_id=v.id
            LEFT JOIN research_excerpts e ON e.video_id=v.id
            LEFT JOIN dossiers d ON d.video_id=v.id
            LEFT JOIN script_packages s ON s.video_id=v.id
            WHERE t.tier1_relevance_score>=7 AND v.id NOT IN (
                SELECT video_id FROM weekly_production WHERE phase!='repaired')
              AND v.status IN ('DISCOVERED','RESEARCHED','PACKAGED','SCRIPT_APPROVED','RENDERED','QA_APPROVED')
            ORDER BY t.tier1_relevance_score DESC, v.id
        """).fetchall()
    for row in rows:
        vid, state, stage = row["id"], row["status"], row["stage"]
        if stage == "consumed":
            continue
        if stage == "held":
            queues["held"].append(vid)
        elif not eligible_source(row["source_title"], row["source_url"]):
            continue
        elif state == "DISCOVERED":
            queues["discovered"].append(vid)
        elif state == "RESEARCHED" and _readable(row, output):
            queues["researched"].append(vid)
        elif state == "PACKAGED" and stage == "writing" and row["saved"]:
            queues["pending"].append(vid)
        elif stage == "ready" and row["saved"]:
            if state == "SCRIPT_APPROVED" and _readable(row, output):
                queues["ready"].append(vid)
            elif state in ("RENDERED", "QA_APPROVED"):
                master = Path(output) / str(vid) / "final.mp4"
                try:
                    if master.is_file() and master.stat().st_size:
                        queues["rendered"].append(vid)
                except OSError:
                    continue
    return queues


def preparation_stats(database):
    """Count work over the lifetime of this queue, including consumed and failed attempts."""
    with db._connect(database) as con:
        requests = con.execute("SELECT COUNT(*) FROM gemini_usage").fetchone()[0]
        approved = con.execute(
            "SELECT COUNT(*) FROM preparation_items WHERE stage IN ('ready','consumed')"
        ).fetchone()[0]
        holds = con.execute("""SELECT detail,COUNT(*) AS n FROM preparation_items
            WHERE stage='held' GROUP BY detail ORDER BY n DESC, detail""").fetchall()
    return dict(requests=requests, approved=approved,
                requests_per_approval=round(requests / approved, 1) if approved else None,
                holds={row["detail"]: row["n"] for row in holds})


def overview(database, output):
    queues = inventory(database, output)
    with db._connect(database) as con:
        worker = con.execute("SELECT * FROM preparation_worker WHERE id=1").fetchone()
    running = bool(worker and worker["owner"] and worker["expires"] > time.time())
    message = worker["message"] if worker else "Waiting for the first preparation run"
    if worker and worker["owner"] and not running:
        message = "Interrupted. Saved progress will resume on the next run."
    return dict(targets=TARGETS, counts={k: len(ids) for k, ids in queues.items()},
                ready=queues["ready"], rendered=queues["rendered"], running=running,
                message=message, updated_at=worker["updated_at"] if worker else None)


def _mark(database, vid, stage, detail=""):
    with db._connect(database) as con:
        con.execute("INSERT OR REPLACE INTO preparation_items VALUES (?,?,?,?)",
                    (vid, stage, detail, db._utc_now()))


def _hold(database, vid, reason):
    _mark(database, vid, "held", reason)
    team.decision(vid, "Preparation hold", reason, "held")


def _finish(database, config, output, vid, report):
    """Only a managed package with a complete independent review can enter the ready queue."""
    original = db.get_script_package(database, vid)
    script = script_gen.ScriptArtifact.model_validate_json(original)
    if not team.evaluate_script(vid, script):
        _hold(database, vid, "Gate 1 needs review")
        return
    models = ingest.load_config(config)["models"].get("visual")
    if models and script.creative_plan:
        chain = script_gen.configured_model_chain(models, task="visual")
        script = team.delegate("director", vid, "Prepare shot lists before rendering",
                               director.complete_storyboard, script, database, vid, chain, report)
    try:
        director.prepare_shots(script, json.loads(db.get_research_dossier(database, vid)))
    except (ValueError, TypeError, KeyError):
        _hold(database, vid, "Incomplete shot list, chart evidence or thumbnail concepts")
        return
    raw = script.model_dump_json(indent=2)
    path = Path(output) / str(vid) / "script.json"
    temporary = path.with_suffix(".ready.tmp")
    temporary.write_text(raw + "\n", encoding="utf8")
    with db._connect(database) as con:
        con.execute("BEGIN IMMEDIATE")
        if not con.execute("""
            UPDATE videos SET status='SCRIPT_APPROVED', updated_at=?
            WHERE id=? AND status='PACKAGED' AND id NOT IN (SELECT video_id FROM weekly_production)
            AND id IN (SELECT video_id FROM preparation_items WHERE stage='writing')
        """, (db._utc_now(), vid)).rowcount:
            raise RuntimeError("Script state changed during review.")
        if not con.execute("UPDATE script_packages SET script_json=? WHERE video_id=? AND script_json=?",
                           (raw, vid, original)).rowcount:
            raise RuntimeError("Script changed during review.")
        con.execute("UPDATE preparation_items SET stage='ready',detail='',updated_at=? WHERE video_id=?",
                    (db._utc_now(), vid))
        temporary.replace(path)


def _refills(database, queues):
    """Once below the minimum, keep working to the target across bounded passes."""
    with db._connect(database) as con:
        for key, target in TARGETS.items():
            if len(queues[key]) < MINIMUMS[key]:
                con.execute("INSERT OR IGNORE INTO preparation_refills VALUES (?)", (key,))
            elif len(queues[key]) >= target:
                con.execute("DELETE FROM preparation_refills WHERE queue=?", (key,))
        return {r[0] for r in con.execute("SELECT queue FROM preparation_refills")}


def _replenish(database, config, output, notify, persist):
    queues = inventory(database, output)
    if not _refills(database, queues):
        return "All three queues are stocked"
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is required for background preparation.")
    common = dict(database_path=database, config_path=config, output_dir=output, api_key=key,
                  require_excerpts=True)
    discovered = False

    def discover():
        nonlocal discovered
        current = inventory(database, output)
        need = TARGETS["discovered"] - len(current["discovered"])
        if discovered or "discovered" not in _refills(database, current):
            return
        discovered = True
        notify("Finding new Tier-1 topics")
        team.delegate("trends", None, "Replenish discovered topics", ingest.ingest_topics,
                      database_path=database, config_path=config, limit=need, gemini_api_key=key,
                      youtube_api_key=None, sec_user_agent=os.getenv("SEC_USER_AGENT"),
                      source_filter=lambda c: eligible_source(c.title, c.url))
        _refills(database, inventory(database, output))
        persist()

    if len(queues["discovered"]) < 3 and not queues["researched"] and not queues["pending"]:
        discover()
    # One pass is bounded. A provider outage stops the pass, not the next scheduled attempt.
    research_attempts = 0
    script_attempts = 0
    prepared = 0
    while True:
        job_control.checkpoint()
        queues = inventory(database, output)
        active = _refills(database, queues)
        needs_script = "ready" in active and prepared < 2 and script_attempts < 6
        if needs_script and (queues["pending"] or queues["researched"]):
            vid = (queues["pending"] or queues["researched"])[0]
            script_attempts += 1
            notify(f"Writing and reviewing #{vid}")
            _mark(database, vid, "writing")

            def report(percent, message):
                job_control.checkpoint()
                notify(f"Script #{vid} · {int(percent)}%")

            try:
                if not queues["pending"]:
                    for attempt in range(3):
                        try:
                            script_gen.prepare_video(video_id=vid, progress_callback=report, **common)
                            persist()
                            break
                        except (UnsupportedStory, automation.IncompleteReview):
                            raise
                        except ValueError:
                            if attempt == 2:
                                raise
                _finish(database, config, output, vid, report)
                prepared += vid in inventory(database, output)["ready"]
            except UnsupportedStory as error:
                _hold(database, vid, str(error))
            except (ValueError, research.MissingSourceText) as error:
                _hold(database, vid, team.failure_summary(error))
        elif ("researched" in active
              and queues["discovered"] and research_attempts < 6):
            vid = queues["discovered"][0]
            research_attempts += 1
            notify(f"Checking sources for #{vid}")
            _mark(database, vid, "research")
            try:
                team.delegate("research", vid, "Gather readable primary sources", research.research_video,
                              video_id=vid, **common)
                if vid not in inventory(database, output)["researched"]:
                    _hold(database, vid, "No usable research dossier")
            except (research.MissingSourceText, ValueError) as error:
                _hold(database, vid, team.failure_summary(error))
        else:
            break
        persist()
    discover()
    return "Preparation pass complete. Any shortages carry over to the next run."


def refill(database, config, output, *, persist=lambda: None, bounded_pass=False):
    """Claim a time-limited lease so two checks cannot overlap."""
    owner = uuid.uuid4().hex
    with db._connect(database) as con:
        if not con.execute("""
            INSERT INTO preparation_worker VALUES(1,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET owner=excluded.owner, expires=excluded.expires,
                message=excluded.message, updated_at=excluded.updated_at
            WHERE preparation_worker.expires<=?
        """, (owner, time.time()+LEASE_SECONDS, "Checking queues", db._utc_now(), time.time())).rowcount:
            return False

    def notify(message):
        with db._connect(database) as con:
            if not con.execute("""UPDATE preparation_worker SET expires=?,message=?,updated_at=?
                                  WHERE id=1 AND owner=?""",
                               (time.time()+LEASE_SECONDS, message, db._utc_now(), owner)).rowcount:
                raise job_control.Stopped()

    message = "Interrupted. Saved progress will resume on the next run."
    try:
        with team.supervise(database, task="Prepare the script reserve", batch=owner) as outcome:
            try:
                message = _replenish(database, config, output, notify, persist)
            except (RequestLimitReached, job_control.Stopped) as error:
                if not bounded_pass:
                    raise
                limit = "Gemini request" if isinstance(error, RequestLimitReached) else "Time"
                message = f"{limit} limit reached. Saved progress will resume next run."
                outcome["status"] = "warning"
            outcome["decision"] = message
        return True
    except Exception as exc:
        # Provider exceptions can contain URLs, headers or credentials.
        cause = exc.__cause__ or exc
        code = getattr(cause, "code", None)
        detail = {
            429: "Gemini quota reached", 500: "Gemini service error", 502: "Gateway unavailable",
            503: "Gemini temporarily busy", 504: "Gateway timed out", 524: "Gateway timed out",
        }.get(code, team.failure_summary(exc))
        if str(exc).startswith("Daily Gemini limit reached"):
            detail = "Local Gemini limit reached"
        message = f"Preparation paused ({detail}). Retrying next run."
        raise PreparationPaused(message, code) from None
    finally:
        with db._connect(database) as con:
            con.execute("""UPDATE preparation_worker SET owner=NULL, expires=0, message=?,updated_at=?
                           WHERE id=1 AND owner=?""", (message, db._utc_now(), owner))


def render_ready(database, output, progress, limit=3, *, check_local=False):
    """Use the ready reserve only. Never call research, writing, analytics or publishing."""
    from . import render

    if os.getenv("TTS_PROVIDER", "").strip().lower() != "kokoro":
        raise RuntimeError("Ready-script rendering requires the local Kokoro voice.")
    if check_local:
        from . import production_check
        progress(0, "Verifying artwork, storage and local renderer")
        ready = production_check.eligible(production_check.inspect(database, output), schedule=False)
    else:
        ready = inventory(database, output)["ready"]
    ids = ready[:limit]
    if not ids:
        raise ValueError("No reviewed scripts are ready to render.")
    completed, failed = [], []
    with team.supervise(database, task="Render approved scripts only") as outcome:
        for i, vid in enumerate(ids):
            job_control.checkpoint()

            def report(percent, message):
                progress(round((100*i + percent)/len(ids)), f"#{vid} · {message}")

            try:
                team.delegate("production", vid, "Render from local approved script",
                              render.build_approved_video, database_path=database, video_id=vid,
                              output_dir=output, visual_models=(), progress_callback=report)
                completed.append(vid)
            except job_control.Stopped:
                raise
            except Exception as error:
                failed.append(vid)
                team.decision(vid, "Render issue", team.failure_summary(error), "warning")
        outcome.update(status="warning" if failed else "completed",
                       decision=f"Rendered {completed}. Failed {failed}. No uploads.")
        if not completed:
            raise RuntimeError(f"Rendering failed for {failed}. See the production team log.")
    return {"rendered": completed, "failed": failed}
