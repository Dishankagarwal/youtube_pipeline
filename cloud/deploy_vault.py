"""Deploy only reviewed preparation modules to the private vault in one fast-forward."""
import argparse
import base64
import re
import tempfile
from pathlib import Path

import yaml

from yt_tier1_engine import cloud_check, cloud_store as store, db, vault, weekly_coaching

ROOT = Path(__file__).resolve().parents[1]
MODULES = """
__init__ automation channel_analyst cloud_check cloud_gateway cloud_queue cloud_store cloud_sync
db director evidence experiments gemini_models gemini_schema ingest job_control packaging_judge
preparation research review script_gen stage supervisor team usage visual_manager weekly_coaching writer
""".split()
WORKFLOW = ".github/workflows/storyfoundry.yml"


def files():
    paths = [f"src/yt_tier1_engine/{name}.py" for name in MODULES]
    paths += ["cloud/requirements.txt", "config/niche_config.yaml"]
    sources = {path: (ROOT / path).read_text(encoding="utf8") for path in paths}
    sources[WORKFLOW] = (ROOT / "cloud/storyfoundry.yml").read_text(encoding="utf8")
    yaml.safe_load(sources[WORKFLOW])
    for source in sources.values():
        if re.search(r"AIza[\w-]{30}|gh[pousr]_\w{30}|-----BEGIN .*PRIVATE KEY|github_pat_", source):
            raise RuntimeError("Unexpected credential in deployment.")
    return sources


def variable(repo, name, value):
    if any(item["name"] == name for item in repo.api("/actions/variables")["variables"]):
        repo.api("/actions/variables/" + name, "PATCH", {"name": name, "value": value})
    else:
        repo.api("/actions/variables", "POST", {"name": name, "value": value})


def deploy(repo):
    endpoint = (ROOT / "data/cloud/endpoint.txt").read_text(encoding="ascii").strip()
    if not re.fullmatch(r"https://storyfoundry-gemini\.[a-z0-9-]+\.workers\.dev", endpoint):
        raise RuntimeError("Check gateway endpoint.")
    head = repo.api("/git/ref/heads/main")["object"]["sha"]
    base = repo.api("/git/commits/" + head)["tree"]["sha"]
    current = repo.api("/git/trees/" + base + "?recursive=1")
    if current.get("truncated"):
        raise RuntimeError("Cannot verify vault tree.")
    existing = {r["path"] for r in current["tree"]}
    tree = [{"path": path, "mode": "100644", "type": "blob", "content": source}
            for path, source in files().items()]
    required = {store.HISTORY, store.RECEIPTS, cloud_check.CHECK}
    if WORKFLOW not in existing and not any(p.startswith("preparation/") for p in existing):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "seed.db"
            db.initialize_database(database)
            seed = store.snapshot(database, "Awaiting online preparation", {})
        blob = repo.api("/git/blobs", "POST", {"encoding": "base64",
                        "content": base64.b64encode(seed).decode()})["sha"]
        tree.extend({"path": p, "mode": "100644", "type": "blob", "sha": blob}
                    for p in (store.HISTORY, cloud_check.CHECK))
        tree.append({"path": store.RECEIPTS, "mode": "100644", "type": "blob", "content": "[]"})
    elif not required.issubset(existing):
        raise RuntimeError("Incomplete vault history. Repair it before updating.")
    if weekly_coaching.PATH not in existing:
        tree.append({"path": weekly_coaching.PATH, "mode": "100644", "type": "blob", "content": "{}"})
    new = repo.api("/git/trees", "POST", {"base_tree": base, "tree": tree})["sha"]
    variable(repo, "STORYFOUNDRY_GATEWAY", endpoint)
    if new == base:
        print("Vault already up to date.")
        return
    commit = repo.api("/git/commits", "POST", {
        "message": "Prepare reviewed StoryFoundry stories online", "tree": new,
        "parents": [head], "author": repo.author, "committer": repo.author})
    repo.api("/git/refs/heads/main", "PATCH", {"sha": commit["sha"], "force": False})
    print("Private vault updated", commit["sha"][:10])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["deploy", "probe", "resume", "status", "enable", "disable"])
    action = parser.parse_args().action
    repo = store.Vault(vault._git_token(store.REPO.split("/")[0]))
    path = "/actions/workflows/storyfoundry.yml"
    if action == "deploy":
        deploy(repo)
    elif action in ("probe", "resume"):
        repo.api(path + "/dispatches", "POST", {"ref": "main", "inputs": {"mode": action}})
        print("Dispatched", action)
    elif action == "status":
        for run in repo.api(path + "/runs?per_page=4")["workflow_runs"]:
            print(run["id"], run["status"], run["conclusion"], run["html_url"])
    else:
        variable(repo, "STORYFOUNDRY_ONLINE", "true" if action == "enable" else "false")


if __name__ == "__main__":
    main()
