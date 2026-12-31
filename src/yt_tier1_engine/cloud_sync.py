"""Desktop story import. Its receipt contains only hashes of consumed stories."""
import json
import os
import tempfile
from pathlib import Path

from . import channel_analyst, cloud_store as store, db, preparation, script_gen, team


def local_vault():
    from .vault import _git_token

    if os.getenv("STORYFOUNDRY_VAULT_REPO") != store.REPO:
        raise RuntimeError("Check the configured preparation vault.")
    token = os.getenv("STORYFOUNDRY_VAULT_TOKEN")
    if not token and os.getenv("STORYFOUNDRY_VAULT_AUTH") == "git":
        token = _git_token(store.REPO.split("/")[0])
    return store.Vault(token)


def _import(database, output, row, story):
    """Map by source URL, never by the runner's integer video ID."""
    script = script_gen.ScriptArtifact.model_validate_json(row["script_json"])
    if not team.evaluate_script(row["video_id"], script):
        raise ValueError("Incomplete independent review.")
    now = db._utc_now()
    with db._connect(database) as con:
        con.execute("BEGIN IMMEDIATE")
        fields = {k: row[k] for k in ("source_title", "source_url", "source_type", "raw_summary",
                                      "tier1_relevance_score", "content_horizon", "created_at")}
        saved = db._insert_topic_video(con, **fields, ignore_duplicate=True)
        if not saved:
            # Never change a local draft, manual approval, reservation or upload.
            existing = con.execute("""SELECT v.status,p.stage,i.story FROM topics t
                JOIN videos v ON v.topic_id=t.id LEFT JOIN preparation_items p ON p.video_id=v.id
                LEFT JOIN preparation_imports i ON i.video_id=v.id WHERE t.source_url=?""",
                                   (row["source_url"],)).fetchall()
            if any(r["story"] == story and r["status"] == "SCRIPT_APPROVED"
                   and r["stage"] == "ready" for r in existing):
                return "present"
            return "consumed"

        _, vid = saved
        folder = Path(output) / str(vid)
        written = []
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if folder.resolve() != Path(output).resolve() / str(vid):
                raise ValueError("Unexpected local story directory.")
            for name in ("dossier", "script"):
                path = folder / (name + ".json")
                with path.open("x", encoding="utf8") as file:
                    written.append(path)
                    file.write(row[name + "_json"] + "\n")
            con.execute("INSERT INTO audience_briefs VALUES (?,?)", (vid, row["brief_json"]))
            con.execute("INSERT INTO dossiers(video_id,dossier_json,created_at) VALUES (?,?,?)",
                        (vid, row["dossier_json"], now))
            con.execute("INSERT INTO research_excerpts VALUES (?,?)", (vid, row["excerpts_json"]))
            con.execute("INSERT INTO script_packages VALUES (?,?,?)", (vid, row["script_json"], now))
            con.execute("INSERT INTO preparation_items VALUES (?, 'ready', '', ?)", (vid, now))
            con.execute("INSERT INTO preparation_imports VALUES (?,?)", (story, vid))
            if row["strategy"] in channel_analyst.STRATEGIES:
                con.execute("INSERT INTO coaching_trials VALUES (?,?,?)", (vid, row["strategy"], now))
            con.execute("UPDATE videos SET status='SCRIPT_APPROVED',updated_at=? WHERE id=?", (now, vid))
            con.commit()
        except Exception:
            for path in written:
                path.unlink(missing_ok=True)
            raise
        return "imported"


def synchronize(database, output, vault=None):
    vault = vault or local_vault()
    raw, _ = vault.read(store.HISTORY)
    previous, sha = vault.read(store.RECEIPTS)
    already = store.receipts(previous)
    consumed = set(already)
    imported = 0
    with tempfile.TemporaryDirectory() as name:
        root = Path(name)
        remote = root / "queue.db"
        state = store.restore(raw, remote, root)
        queues = preparation.inventory(remote, root)
        with db._connect(remote) as con:
            for vid in queues["ready"]:
                row = con.execute("""SELECT t.*,v.id AS video_id,b.brief_json,d.dossier_json,
                    e.excerpts_json,s.script_json,c.strategy FROM videos v JOIN topics t ON t.id=v.topic_id
                    LEFT JOIN coaching_trials c ON c.video_id=v.id
                    JOIN audience_briefs b ON b.video_id=v.id JOIN dossiers d ON d.video_id=v.id
                    JOIN research_excerpts e ON e.video_id=v.id JOIN script_packages s ON s.video_id=v.id
                    WHERE v.id=?""", (vid,)).fetchone()
                story = store.story_id(row["source_url"])
                if story in already:
                    continue
                result = _import(database, output, row, story)
                if result == "consumed":
                    consumed.add(story)
                elif result == "imported":
                    imported += 1
        if consumed != already:
            vault.write(store.RECEIPTS, json.dumps(sorted(consumed)).encode(), sha)
        store.consume(remote, consumed)
        counts = {k: len(v) for k, v in preparation.inventory(remote, root).items()}
        stats = preparation.preparation_stats(remote)
    return {"counts": counts, "imported": imported, "updated_at": state["updated_at"],
            "message": state["message"], "stats": stats}


def dashboard_sync(database, output):
    try:
        return synchronize(database, output)
    except Exception:
        # No provider payload, auth headers, database rows or prompts in job errors.
        raise RuntimeError("Online sync failed. Check private vault access and history. "
                           "Local scripts remain available.") from None
