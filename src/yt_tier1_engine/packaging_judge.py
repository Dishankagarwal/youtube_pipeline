"""Advisory checks for title, thumbnail and opening alignment, without model calls."""

import re


_COMMON = set("""
a an and are at be bigger buy can could did do does for fight from harder has have how
i in is it its keep more of on one or our so still that the their them they this to
was what when where which who why will with would you your new really these through
""".split())


def _terms(text: str) -> set[str]:
    text = re.sub(r"\b(?:large )?language models?\b", "llm", text.lower())
    text = re.sub(r"\bartificial intelligence\b", "ai", text)
    words = re.findall(r"[a-z0-9]+", text)
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w
            for w in words if w not in _COMMON and len(w) > 1}


def packaging_checks(script: dict) -> list[str]:
    title = script.get("selected_title", "")
    scenes = script.get("scenes") or []
    hook = (scenes[0].get("narration") if scenes else None) or script.get("hook_30s_text", "")
    topics = _terms(title)
    flags = []
    if topics and hook and not topics.intersection(_terms(" ".join(hook.split()[:35]))):
        flags.append("The first 35 words share no key title terms. Open directly on the promised subject.")
    seen = set()
    for index, concept in enumerate(script.get("thumbnail_concepts") or [], 1):
        overlay = concept.get("text_overlay", "").strip()
        label = f"Thumbnail {index}"
        if len(overlay.split()) > 4 or len(overlay) > 26:
            flags.append(f"{label} may be hard to read on mobile. Try a shorter phrase.")
        if overlay.casefold() in seen:
            flags.append(f"{label} repeats another option. Test a different idea.")
        seen.add(overlay.casefold())
        if re.search(r"\d", overlay):
            flags.append(f"{label} uses a number. Verify its unit, scope and meaning without the narration.")
        if topics and not topics.intersection(_terms(overlay)):
            flags.append(f"{label} shares no key title terms. Check that the image makes the subject obvious.")
    return flags


def originality_checks(scenes: list[dict], sources: list[dict],
                       prior: list[tuple[int, str]]) -> list[str]:
    """Surface matching passages for review. A match may be a legitimate quotation."""
    def passages(text: str):
        words = re.findall(r"\w+", text.casefold())
        for start in range(len(words) - 15):
            yield " ".join(words[start:start + 16])

    matches = {}
    for source in sources:
        for phrase in passages(source["text"]):
            matches.setdefault(phrase, source["url"])
    for video_id, narration in prior:
        for phrase in passages(narration):
            matches.setdefault(phrase, f"video #{video_id}")
    flags = []
    for scene in scenes:
        label = f"Scene {scene['scene_id']}"
        phrases = list(passages(scene["narration"]))
        repeated = next((phrase for phrase in phrases if phrase in matches), None)
        if repeated:
            flags.append(f"{label} shares wording with {matches[repeated]} beginning “{repeated}”. "
                         "Check quotation and attribution or explain the idea in your own words.")
        for phrase in phrases:
            matches.setdefault(phrase, label)
    return flags
