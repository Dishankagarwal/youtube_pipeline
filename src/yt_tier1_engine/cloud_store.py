"""Private, revision-checked preparation storage, separate from weekly backups."""
import base64
import gzip
import hashlib
import io
import json
import re
from pathlib import Path

import httpx

from . import db

REPO = "Dishankagarwal/storyfoundry-vault"
REPO_ID = 1514814264
HISTORY = "preparation/queue.json.gz"
RECEIPTS = "preparation/consumed.json"
MAX_BYTES = 8 * 1024 * 1024
# Only ephemeral runner data. No uploaded media, desktop credentials or release tables.
TABLES = ("topics", "videos", "audience_briefs", "dossiers", "research_excerpts",
          "script_packages", "draft_checkpoints", "preparation_items", "preparation_refills",
          "gemini_usage", "agent_work", "supervisor_reviews", "coaching_trials")
VIDEO_FIELDS = "id,topic_id,status,created_at,updated_at"


class Vault:
    def __init__(self, token):
        if not token:
            raise RuntimeError("Missing GitHub access.")
        self.headers = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"}
        info = self.api("")
        if (info["private"] is not True or info["id"] != REPO_ID
                or info["full_name"] != REPO or info["default_branch"] != "main"):
            raise RuntimeError("Expected the private StoryFoundry vault on main.")
        owner = info["owner"]
        self.author = {"name": "Dishank Mittal",
                       "email": f"{owner['id']}+{owner['login']}@users.noreply.github.com"}

    def api(self, path, method="GET", body=None):
        res = httpx.request(method, f"https://api.github.com/repos/{REPO}{path}",
                            headers=self.headers, json=body, timeout=30, follow_redirects=False)
        res.raise_for_status()
        return res.json() if res.content else {}

    def read(self, path):
        # A missing file is a failure, never permission to regenerate the history.
        meta = self.api("/contents/" + path + "?ref=main")
        if meta["type"] != "file" or meta["size"] > MAX_BYTES:
            raise ValueError("Invalid preparation file.")
        sha = meta["sha"]
        data = meta if meta["encoding"] == "base64" else self.api("/git/blobs/" + sha)
        raw = base64.b64decode(data["content"].replace("\n", ""), validate=True)
        if len(raw) != meta["size"]:
            raise ValueError("Incomplete preparation file.")
        return raw, sha

    def write(self, path, raw, sha):
        if len(raw) > MAX_BYTES:
            raise ValueError("Preparation file exceeds storage limit.")
        result = self.api("/contents/" + path, "PUT", {
            "message": "Save StoryFoundry preparation progress", "author": self.author,
            "committer": self.author, "branch": "main", "sha": sha,
            "content": base64.b64encode(raw).decode("ascii"),
        })
        return result["content"]["sha"]


def story_id(source):
    return hashlib.sha256(source.encode("utf8")).hexdigest()


def receipts(raw):
    values = json.loads(raw)
    if not isinstance(values, list) or not all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v)
                                                for v in values):
        raise ValueError("Invalid preparation receipts.")
    return set(values)


def snapshot(database, message, budget):
    """Versioned JSON rows. Only locally defined SQL is used to reconstruct the queue."""
    tables = {}
    with db._connect(database) as con:
        for name in TABLES:
            fields = VIDEO_FIELDS if name == "videos" else "*"
            rows = con.execute(f"SELECT {fields} FROM {name}")
            tables[name] = [list(r) for r in rows]
    state = {"version": 1, "updated_at": db._utc_now(), "message": message,
             "budget": budget, "tables": tables}
    return gzip.compress(json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode(), mtime=0)


def restore(raw, database, output):
    if Path(database).exists():
        raise ValueError("Preparation restore requires a fresh database.")
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as file:
        data = file.read(MAX_BYTES * 6 + 1)
    if len(data) > MAX_BYTES * 6:
        raise ValueError("Preparation history exceeds storage limit.")
    state = json.loads(data)
    tables = state.pop("tables")
    if (state["version"] != 1 or set(tables) != set(TABLES)
            or not isinstance(state["message"], str) or not isinstance(state["updated_at"], str)
            or not isinstance(state["budget"], dict)):
        raise ValueError("Invalid preparation history.")
    db.initialize_database(database)
    with db._connect(database) as con:
        for name in TABLES:
            fields = VIDEO_FIELDS if name == "videos" else "*"
            columns = con.execute(f"SELECT {fields} FROM {name} LIMIT 0").description
            marks = ",".join("?" for _ in columns)
            target = "videos(" + VIDEO_FIELDS + ")" if name == "videos" else name
            if not isinstance(tables[name], list) or not all(isinstance(r, list) for r in tables[name]):
                raise ValueError("Invalid preparation records.")
            con.executemany(f"INSERT INTO {target} VALUES ({marks})", tables[name])
        con.execute("UPDATE agent_work SET status='interrupted' WHERE status='running'")
        for vid, raw_json in con.execute("SELECT video_id,dossier_json FROM dossiers"):
            folder = Path(output) / str(vid)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "dossier.json").write_text(raw_json, encoding="utf8")
    return state


def consume(database, consumed):
    with db._connect(database) as con:
        rows = con.execute("""SELECT p.video_id,t.source_url FROM preparation_items p
            JOIN videos v ON v.id=p.video_id JOIN topics t ON t.id=v.topic_id
            WHERE p.stage='ready' AND v.status='SCRIPT_APPROVED'""").fetchall()
        for vid, url in rows:
            if story_id(url) in consumed:
                con.execute("UPDATE preparation_items SET stage='consumed',updated_at=? WHERE video_id=?",
                            (db._utc_now(), vid))
                # Keep the URL for deduplication. Older versions remain in private history.
                for name in ("script_packages", "draft_checkpoints", "research_excerpts", "dossiers"):
                    con.execute(f"DELETE FROM {name} WHERE video_id=?", (vid,))
        con.execute("DELETE FROM draft_checkpoints WHERE video_id IN "
                    "(SELECT video_id FROM preparation_items WHERE stage IN ('ready','held'))")
