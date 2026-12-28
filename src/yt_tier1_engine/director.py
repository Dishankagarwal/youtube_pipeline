"""Turn reviewed scenes into a timed visual plan without rewriting the story."""
import re
from typing import Literal

from pydantic import BaseModel, Field

from . import team


class Direction(BaseModel):
    layout: Literal["left", "right", "center"]
    zoom: Literal["in", "out"]
    transition: str = Field(min_length=1, max_length=180)
    sound: str = Field(min_length=1, max_length=120)


class Shot(Direction):
    scene_id: int
    start: int
    seconds: int
    purpose: str
    visual: str


class Plan(BaseModel):
    version: str
    title: str
    shots: list[Shot]
    shorts: list[int]
    notes: list[str]


INSTRUCTIONS = (
    "Act as the creative director alongside the writer. Design a distinct visual sequence "
    "for this story. In visual_brief specify a concrete subject, framing, action and a "
    "second view revealing evidence. Carry a recognisable object or idea across cuts. "
    "Avoid repeating title cards or illustrating speculation as documentary footage. "
    "For each scene supply direction with layout (left/right/center for the text), "
    "zoom (in/out), transition (a short specific visual bridge to the next shot), "
    "and sound (a short narration or ambience cue). Do not request copyrighted music. "
)


def shortlist(shots, scenes):
    """Select distinct, cited moments for later vertical editing."""
    options = []
    for shot, scene in zip(shots, scenes):
        if not scene.get("source_urls") or not scene.get("claim_refs"):
            continue
        text = scene["narration"]
        score = (2 * (20 <= shot.seconds <= 50) + ("?" in text)
                 + bool(re.search(r"\d|\b(?:more|less|cost|instead|but)\b", text, re.I)))
        options.append((-score, shot.scene_id, set(scene["claim_refs"])))
    chosen, used = [], set()
    for _, sid, refs in sorted(options):
        if refs - used:
            chosen.append(sid)
            used.update(refs)
        if len(chosen) == 3:
            break
    return chosen


def plan(script, wpm=165, vid=None):
    scenes = script["scenes"]
    shots, notes = [], []
    words = 0
    for i, scene in enumerate(scenes):
        start = round(words * 60 / wpm)
        words += len(scene["narration"].split())
        seconds = round(words * 60 / wpm) - start
        kind = scene["visual_type"]
        last = i == len(scenes) - 1
        purpose = ("Opening stakes" if not i else "Payoff" if last else
                   {"custom_chart": "Compare the numbers", "primary_doc": "Show the source",
                    "stock_video": "Show the setting", "callout_card": "Explain the choice"}[kind])
        next_text = "" if last else scenes[i+1].get("on_screen_text")
        cues = dict(scene.get("direction") or {})
        layout = cues.get("layout", "center" if kind == "custom_chart" else "left" if i % 2 == 0 else "right")
        if shots and shots[-1].layout == layout and kind != "custom_chart":
            layout = "left" if layout == "right" else "right"
        visual = scene["visual_brief"]
        if shots and shots[-1].visual.strip().casefold() == visual.strip().casefold():
            notes.append(f"Scene {scene['scene_id']} repeats the preceding visual brief.")
        shots.append(Shot(
            scene_id=scene["scene_id"], start=start, seconds=seconds, purpose=purpose,
            visual=visual, layout=layout, zoom=cues.get("zoom", "out" if i % 2 else "in"),
            transition=("Hold the final takeaway" if last else cues.get("transition")
                        or ("Cut to " + next_text if next_text else "Continue into the next scene")),
            sound=cues.get("sound") or ("Pause before the comparison" if kind == "custom_chart"
                                         else "Keep the narration clear"),
        ))
    candidates = team.delegate("shorts", vid, "Rank distinct cited moments", shortlist, shots, scenes)
    return Plan(version=team.ROLES["director"][3], title=script["selected_title"],
                shots=shots, shorts=candidates, notes=notes)
