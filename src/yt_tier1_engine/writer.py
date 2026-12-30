"""Supervised writer contract and lossless recovery before independent review."""
import re

from pydantic import ValidationError

from . import director


INSTRUCTIONS = (
    "You are the documentary scriptwriter working with a separate creative director. "
    "Deliver the COMPLETE narration in a single scenes array. Do not return an outline, "
    "an act per item or a sample. Aim for 16 scenes. The array must contain 8 to 24 scenes "
    "even for a short story. Give each act at least two scenes. Act one shows the consequence "
    "and asks the central question. Act two explains the mechanism and demonstrates it. "
    "Act three tests a different explanation and its limits. Act four answers the question "
    "and gives the viewer a specific decision. Each scene advances one idea and leads into "
    "the next. If evidence is limited, divide existing ideas at sentence boundaries. "
    "Never pad the story, duplicate narration or invent facts to meet the length target. "
    "Number scenes consecutively from 1. Copy the entire supplied hook verbatim at the start "
    "of scene 1 and include hook_fact_ref among that scene's claim_refs. Cite only catalog IDs. "
    "Keep prices, ranges, percentages, dates and units exactly as given. Never convert a range "
    "into a single price or supply a calculated percentage. Omit an unsupported figure entirely. "
    "The visual_brief must name one filmable subject, action and setting connected to the line. "
    "Use a mix of stock_video and original visuals of comparable spoken duration. "
    "Only custom_chart gets a chart_dataset_ref. If the dataset catalog is empty, "
    "use no charts. Only stock_video gets a search phrase. Return null for unused fields. "
    "Leave detailed shot lists, transitions and audio direction to the creative director. "
    "Before returning, count scenes, verify the hook, citations and format_style. "
    "Check that each headline has 3 to 8 words and each takeaway has 1 to 20 words. "
)


def configure_schema(schema, *, body):
    """Describe the count. Even a single bounded scene array can exceed Gemini's state limit."""
    definitions = schema["$defs"]
    definitions["GeneratedScene"]["properties"].pop("direction", None)
    for name in ("Direction", "Beat"):
        definitions.pop(name, None)
    if body:
        schema["properties"]["scenes"]["description"] = (
            "Complete story in 8 to 24 separate scenes. Aim for 16 scenes numbered 1 to 16. "
            "Four acts, each with several scenes. Each item is one scene, never a whole act."
        )
    fields = definitions["GeneratedScene"]["properties"]
    fields["claim_refs"]["description"] = "One or more fact catalog IDs supporting this narration."
    fields["visual_search_terms"]["description"] = "2 to 4 search words for stock_video only, otherwise null."
    fields["chart_dataset_ref"]["description"] = "An available dataset ID for custom_chart only, otherwise null."
    fields["on_screen_text"]["description"] = "A specific 3 to 8 word headline."
    fields["key_takeaway"]["description"] = "One sentence of 1 to 20 words."


def tidy_direction(scene):
    """Bad optional stage notes must never discard otherwise usable narration."""
    notes = scene.get("direction")
    if not isinstance(notes, dict):
        if notes is not None:
            scene.pop("direction")
        return
    for field, limit, default in (("sound", 120, "Narration"), ("transition", 180, "Cut on action")):
        value = notes.get(field)
        if not isinstance(value, str) or not value.strip():
            notes[field] = default
        elif len(value) > limit:
            notes[field] = value[:limit+1].rsplit(" ", 1)[0][:limit].strip() or default
    try:
        director.Direction.model_validate(notes)
    except ValidationError:
        # The director replans missing notes after the script passes evidence review.
        scene.pop("direction")


def split_short_draft(scenes, hook):
    """Re-cut intact spoken sentences. Skip charts and never separate the hook."""
    if not 0 < len(scenes) < 8 or any(
        not isinstance(s, dict) or s.get("scene_id") != i or not isinstance(s.get("narration"), str)
        for i, s in enumerate(scenes, 1)
    ):
        return
    draft = scenes.copy()
    while len(draft) < 8:
        choices = []
        for i, scene in enumerate(draft):
            if scene.get("visual_type") == "custom_chart" or scene.get("chart_dataset_ref"):
                continue
            text = scene["narration"]
            for match in re.finditer(r'(?<=[.!?])\s+(?=[A-Z0-9“"])', text):
                if i == 0 and match.start() < len(hook):
                    continue
                left, right = text[:match.start()], text[match.end():]
                size = min(len(left.split()), len(right.split()))
                # A fragment would be a flash cut. Leave genuinely sparse drafts for the writer.
                if size >= 20 and not re.search(r"\b(?:Mr|Mrs|Dr|Ms|Prof|[A-Z])\.$", left):
                    choices.append((size, i, left, right))
        if not choices:
            return
        _, index, left, right = max(choices)
        original = draft[index]
        first = dict(original, narration=left, direction=None)
        second = dict(original, narration=right, direction=None)
        # Preserve claim_refs on both halves for the independent evidence pass.
        # Keep the original document in the first half, then cut to an illustration.
        if original.get("visual_type") == "primary_doc":
            second.update(visual_type="callout_card", visual_search_terms=None)
        takeaway = original.get("key_takeaway")
        if isinstance(takeaway, str) and 3 <= len(takeaway.split()) <= 8:
            second["on_screen_text"] = takeaway
        draft[index:index+1] = [first, second]
    scenes[:] = [dict(scene, scene_id=i) for i, scene in enumerate(draft, 1)]


def failure_code(error):
    """Only return fixed correction codes. Never forward provider messages to another prompt."""
    if isinstance(error, ValidationError):
        for item in error.errors(include_input=False, include_context=False, include_url=False):
            loc = item["loc"]
            if loc == ("scenes",) and item["type"] in ("too_short", "too_long"):
                return "scene_count"
            if "direction" in loc:
                return "direction_notes"
            if loc == ("format_style",):
                return "script_format"
            if "claim_refs" in loc:
                return "sources"
            if "scenes" in loc and len(loc) >= 2:
                return "scene_fields"
    text = str(error)
    if "opening hook" in text or "packaging hook" in text:
        return "opening_hook"
    if "references unknown" in text:
        return "sources"
    if text.startswith("Custom chart, callout"):
        return "visual_balance"
    if text.startswith("Expected rotating format"):
        return "script_format"
    return "structure"
