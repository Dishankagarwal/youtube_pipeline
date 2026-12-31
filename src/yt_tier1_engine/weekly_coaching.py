"""Only fixed editorial choices cross from a desktop review to the preparation worker."""
from datetime import date, timedelta
import json

from . import channel_analyst, db

PATH = "preparation/coaching.json"
LESSONS = {
    "subject": (
        {"writer", "seo", "director"},
        "Name the subject promised in the title in the first 35 words. Show it in the opening shot.",
    ),
    "thumbnail": (
        {"thumbnail", "seo", "director"},
        "Show one recognizable subject and its consequence. Keep each thumbnail phrase distinct, "
        "legible on a phone and clear about the scope of any figure.",
    ),
    "depth": (
        {"trends", "research", "writer"},
        "Choose stories with enough evidence for four acts. Build toward 10–12 minutes through "
        "a worked example, a competing explanation and a sourced outcome. Stop when evidence runs out.",
    ),
}


def decode(raw):
    if len(raw) > 1024:
        raise ValueError("Oversized coaching selection.")
    brief = json.loads(raw)
    if (not isinstance(brief, dict) or set(brief) != {"end", "strategy", "lessons"}
            or brief["strategy"] not in channel_analyst.STRATEGIES
            or not isinstance(brief["lessons"], list)
            or any(key not in LESSONS for key in brief["lessons"])
            or len(set(brief["lessons"])) != len(brief["lessons"])
            or date.fromisoformat(brief["end"]).isoformat() != brief["end"]
            or brief["end"] > date.today().isoformat()):
        raise ValueError("Invalid coaching selection.")
    return brief


def current(con):
    cutoff = (date.today() - timedelta(days=14)).isoformat()
    row = con.execute("SELECT brief FROM weekly_reviews WHERE end_date>=? ORDER BY end_date DESC LIMIT 1",
                      (cutoff,)).fetchone()
    return decode(row[0]) if row else None


def instructions(brief, roles=None):
    tips = [channel_analyst.STRATEGIES[brief["strategy"]]]
    for code in brief["lessons"]:
        recipients, tip = LESSONS[code]
        if roles is None or recipients.intersection(roles):
            tips.append(tip)
    return tips


def install(vault, database):
    """Optional input for a fresh runner. Never import arbitrary text into a prompt."""
    try:
        raw, _ = vault.read(PATH)
        if raw == b"{}":
            return
        brief = decode(raw)
    except Exception:
        print("Weekly guidance unavailable. Using standard preparation rules.")
        return
    with db._connect(database) as con:
        con.execute("INSERT OR IGNORE INTO weekly_reviews(end_date,brief) VALUES(?,?)",
                    (brief["end"], json.dumps(brief)))


def share(vault, brief):
    """Compare revisions so an old desktop cannot silently roll back a newer review."""
    raw = json.dumps(brief, sort_keys=True).encode()
    decode(raw)
    previous, sha = vault.read(PATH)
    if previous != b"{}":
        saved = decode(previous)
        if saved == brief:
            return
        if saved["end"] > brief["end"]:
            raise ValueError("A more recent review is already shared.")
    vault.write(PATH, raw, sha)
