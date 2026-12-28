"""Optional, private GitHub snapshot of small production deliverables."""
import base64
import hashlib
import io
import json
import os
import re
import subprocess
import urllib.request
import zipfile
from pathlib import Path

from . import db

BACKUP_SAVED = "Private GitHub backup saved"


def _archive(database, output, rows):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(zipfile.ZipInfo("schedule.json"), json.dumps(rows, indent=2))
        for row in rows:
            if row["phase"] != "scheduled":
                continue
            vid = row["video_id"]
            folder = Path(output) / str(vid)
            archive.writestr(zipfile.ZipInfo(f"{vid}/script.json"), db.get_script_package(database, vid))
            credits = [{k: v for k, v in item._asdict().items() if k != "local_path"}
                       for item in db.get_asset_licenses(database, vid)]
            archive.writestr(zipfile.ZipInfo(f"{vid}/credits.json"), json.dumps(credits, indent=2))
            for name in ("captions.srt", "thumbnail_1.png", "thumbnail_2.png", "thumbnail_3.png"):
                path = folder / name
                if path.resolve() != Path(output).resolve() / str(vid) / name or path.stat().st_size > 3_000_000:
                    raise ValueError("Unexpected weekly file.")
                archive.writestr(zipfile.ZipInfo(f"{vid}/{name}"), path.read_bytes())
    return buffer.getvalue()


def _git_token(owner):
    """Use the owner's existing GitHub sign-in without prompting a background job."""
    result = subprocess.run(
        ["git", "-c", "credential.interactive=false", "credential", "fill"],
        input=f"protocol=https\nhost=github.com\nusername={owner}\n\n",
        text=True, capture_output=True, timeout=20,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    if result.returncode:
        return None
    fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    if fields.get("username", "").lower() == owner.lower():
        return fields.get("password")
    return None


def backup(database, output, rows):
    repo = os.getenv("STORYFOUNDRY_VAULT_REPO")
    token = os.getenv("STORYFOUNDRY_VAULT_TOKEN")
    if not repo and not token:
        return "GitHub backup off"
    if not repo or not re.fullmatch(r"[\w-]+/[\w.-]+", repo, re.ASCII):
        return "Backup skipped. Check vault configuration."
    if not token and os.getenv("STORYFOUNDRY_VAULT_AUTH") == "git":
        try:
            token = _git_token(repo.split("/")[0])
        except (OSError, subprocess.TimeoutExpired):
            return "Backup failed. Check Git Credential Manager."
    if not token:
        return "Backup skipped. Check vault configuration and GitHub sign-in."

    def api(path="", body=None):
        request = urllib.request.Request(
            f"https://api.github.com/repos/{repo}{path}",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            data=json.dumps(body).encode() if body else None, method="PUT" if body else "GET",
        )
        with urllib.request.urlopen(request, timeout=45) as response:
            return json.load(response)

    try:
        info = api()
        if info.get("private") is not True or info["full_name"].lower() != repo.lower():
            return "Backup refused. Verify the private repository."
        data = _archive(database, output, rows)
        name = f"weekly/{rows[0]['slot'][:10]}-{hashlib.sha256(data).hexdigest()[:16]}.zip"
        from urllib.error import HTTPError
        try:
            api("/contents/" + name)
        except HTTPError as error:
            if error.code != 404:
                raise
            api("/contents/" + name, {"message": "Archive weekly production " + rows[0]["slot"][:10],
                                      "content": base64.b64encode(data).decode()})
        return BACKUP_SAVED
    except (OSError, ValueError, KeyError, TypeError):
        return "Backup failed. Verify vault access and local files."
