"""Bounded, recoverable online preparation. Invoked exclusively by the vault workflow."""
import logging
import os
import tempfile
import time
from datetime import date
from pathlib import Path

from . import cloud_store as store, db, gemini_models, job_control, preparation, usage, weekly_coaching

DAILY_LIMIT = 48
PASS_LIMIT = 24
PASS_SECONDS = 10 * 60


def run(vault, root, *, config=Path("config/niche_config.yaml"), history=store.HISTORY):
    """Reserve the pass before spending. A killed runner forfeits its unused allowance."""
    database = root / "queue.db"
    output = root / "runs"
    raw, sha = vault.read(history)
    status = store.restore(raw, database, output)
    consumed, _ = vault.read(store.RECEIPTS)
    store.consume(database, store.receipts(consumed))
    today = date.today().isoformat()
    budget = status["budget"]
    if budget and (set(budget) != {"day", "reserved"} or type(budget["reserved"]) is not int
                   or not 0 <= budget["reserved"] <= DAILY_LIMIT or not isinstance(budget["day"], str)):
        raise ValueError("Invalid preparation budget.")
    used = usage.usage_summary(database)["today"]["requests"]
    prior = max(used, budget["reserved"] if budget.get("day") == today else 0)
    allowance = min(DAILY_LIMIT - prior, PASS_LIMIT)

    def save(message, reserved):
        nonlocal sha
        data = store.snapshot(database, message, {"day": today, "reserved": reserved})
        sha = vault.write(history, data, sha)

    if not preparation._refills(database, preparation.inventory(database, output)):
        save("All three queues are stocked", prior)
        return
    if allowance <= 0:
        save("Daily Gemini allowance reached. Retrying tomorrow.", prior)
        return

    weekly_coaching.install(vault, database)
    usage.set_daily_limit(database, used + allowance)
    deadline = time.monotonic() + PASS_SECONDS

    def check(**details):
        if time.monotonic() >= deadline or date.today().isoformat() != today:
            raise job_control.Stopped()

    def persist():
        # A GitHub conflict must stop this run, never become a story-level editorial hold.
        try:
            save("Preparation checkpoint saved", prior + allowance)
        except Exception:
            raise RuntimeError("Preparation checkpoint failed.") from None

    persist()
    marker = job_control.current.set(check)
    try:
        preparation.refill(database, config, output, persist=persist, bounded_pass=True)
    finally:
        job_control.current.reset(marker)
        spent = usage.usage_summary(database)["today"]["requests"] - used
        reserved = prior + max(0, spent) if date.today().isoformat() == today else prior + allowance
        message = preparation.overview(database, output)["message"]
        save(message, reserved)


def main():
    if (os.getenv("GITHUB_ACTIONS") != "true" or os.getenv("GITHUB_REPOSITORY") != store.REPO
            or os.getenv("GITHUB_REF") != "refs/heads/main"
            or os.getenv("GITHUB_EVENT_NAME") not in ("schedule", "workflow_dispatch")):
        raise RuntimeError("This command requires the private workflow.")
    logging.disable(logging.CRITICAL)
    os.environ["GEMINI_API_KEY"] = gemini_models.GATEWAY_ONLY
    os.environ["TTS_PROVIDER"] = "mock"
    vault = store.Vault(os.environ.pop("GITHUB_TOKEN"))
    mode = os.environ.get("STORYFOUNDRY_MODE")
    with tempfile.TemporaryDirectory() as name:
        if mode == "prepare":
            run(vault, Path(name))
        elif mode in ("probe", "resume"):
            from .cloud_check import verify
            verify(vault, Path(name), mode)
        else:
            raise RuntimeError("Invalid preparation operation.")
    print("StoryFoundry preparation check complete.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        code = getattr(exc, "code", None) or getattr(getattr(exc, "response", None), "status_code", None)
        suffix = f" (HTTP {code})" if type(code) is int else ""
        raise SystemExit(f"Preparation stopped: {type(exc).__name__}{suffix}. See saved queue status.") from None
