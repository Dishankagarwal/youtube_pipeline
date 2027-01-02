"""Allocate the visual budget over a complete documentary, before encoding."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

from PIL import Image, ImageStat

from . import stage
from .job_control import checkpoint

MAX_APPEARANCES = 3
GAP = 3
MAX_IMAGES = 42
MAX_IMAGES_PER_SCENE = 5
# These belong in the validated chart / evidence renderer, never the image prompt.
UNSAFE_COPY = re.compile(
    r"\b(?:signs?|logos?|charts?|graphs?|diagram|screenshot|notification|watermark|"
    r"typography|writing|writes?|labeled|labelled|alerts?|split.screen|"
    r"headlines?|icons?|interface|text|UI|progress bar|warning|displaying|pen|notebook|screens?|"
    r"gestures?|tapping|points? to|looking thoughtful|paperwork|notepads?|paper|folders?|"
    r"staplers?|binder|whiteboards?|index cards?|handshake|shakes hands|taps? (?:a |the )?(?:glass|rear)|"
    r"rests? (?:their |one )?(?:elbow|palm))\b", re.I)

DEVICE = re.compile(r"\b(?:smartphones?|phones?|handheld devices?|mobile devices?|handsets?)\b", re.I)
HAND = re.compile(r"\b(?:hands?|fingers?|thumbs?)\b", re.I)


def alternatives(narration):
    """Narration-specific cutaways when the proposed shot is a repeat or unfilmable."""
    text = narration.casefold()
    if re.search(r"\b(data centers?|server racks?|server rooms?)\b", text):
        yield "Wide reverse angle down a working data center aisle, cool daylight cutting across the perforated cabinets"
        yield "Low tracking view behind a server rack, bundled optical fibers bending into rows of unmarked metal ports"
        yield "Rear view of a technician sliding a server tray back into its rail beneath overhead cable runs"
    if re.search(r"\b(semiconductors?|lithography|silicon wafers?|chip manufacturing)\b", text):
        yield "Wide high angle inside a semiconductor cleanroom, ceiling carriers passing above sealed fabrication machines"
        yield "Macro side view through a chamber window, a robotic gripper moving a round silicon wafer into position"
        yield "Raking reflected light separating silicon dies across a polished wafer during inspection under a microscope"
    if re.search(r"\b(camera lenses|camera lens|digital cameras?|mirrorless|optical zoom)\b", text):
        yield "Over a photographer's shoulder on a rainy street, a compact digital camera framing a passing cyclist"
        yield "Side view of a camera lens extending, blue twilight reflected in concentric rings of optical glass"
        yield "Wide view from behind a wildlife photographer composing a shot beside a lake in the morning mist"
    if "concert" in text:
        yield "Audience perspective, silhouettes settling into a packed auditorium as the stage lights come up"
        yield "Side stage, young orchestra playing violins together under warm footlights, shallow focus"
        yield "High balcony view, proud families rise applauding a school performance, amber stage haze"
    if re.search(r"\b(backup|backups|sync|icloud photos)\b", text):
        yield "Dusk at home, a traveler unpacking camera equipment and vacation mementos next to a laptop"
        yield "Close detail of storage chips inside an opened handset on a repair mat, raking light"
        yield "Side view down a row of family devices charging overnight, soft blue moonlight, blank surfaces"
        yield "Wide view down a home hallway, parent gathering family keepsakes to photograph, diffuse window light"
        yield "Overhead view of three generations together examining an old holiday photograph, afternoon sun"
        yield "Past a row of framed portraits, an adult transferring a collection of home videos at a laptop"
    if re.search(r"\b(photos?|photographs?|icloud|camera roll|pictures?)\b", text):
        yield "A family spreading vacation photographs across a bright living room rug, candid wide view"
        yield "Overhead photo album with seaside snapshots tucked into sleeves, angled afternoon light"
        yield "Rear view, parents recording a child riding a bicycle in the park, low sunset"
        yield "Side view of a photographer importing vacation pictures from a camera to a laptop, soft morning light"
        yield "Tight profile of a compact camera lens catching the reflection of a mountain lake"
    if re.search(r"\b(phone|iphone|icloud|mobile device)\b", text):
        yield "Macro of a mobile camera module, glass lens array and aluminum chassis, studio lighting"
        yield "Over the shoulder of a couple comparing vacation pictures on a tablet at home, afternoon glow"
        yield "A parent crouching to photograph a birthday cake in a family kitchen, natural candlelight"
    if re.search(r"\b(family|household|relatives|parents?)\b", text):
        yield "Two generations gathering around an open laptop, back of the laptop towards camera, home kitchen"
        yield "Over the shoulder, parent and adult daughter comparing their tablets on the sofa, natural evening light"
        yield "Distant view through kitchen window, family talking at dinner, warm light against dusk"
        yield "Parent and teenager reviewing separate photo albums in a sunlit living room, side profile"
    if re.search(r"\b(prices?|payments?|costs?|subscription|paying|bill|savings)\b", text):
        yield "High angle over a household budget discussion, couple comparing expenses at a breakfast counter"
        yield "Macro edge view, two uneven stacks of coins reflecting a warm reading lamp"
        yield "Customer weighing a purchase with a card halfway out of a worn wallet, side angle"
        yield "Late evening, couple closing a laptop together after a decision, quiet dining room"


def fingerprint(path):
    """A compact difference hash catches re-encoded versions of one still."""
    with Image.open(path) as image:
        pixels = image.convert("L").resize((17, 16), Image.Resampling.LANCZOS)
        if ImageStat.Stat(pixels).stddev[0] < 4:
            return None
        return sum((pixels.getpixel((x, y)) > pixels.getpixel((x+1, y))) << (16*y+x)
                   for y in range(16) for x in range(16))


class VisualManager:
    def __init__(self, scene_count, total_seconds=0):
        self.counts = Counter()
        self.last = {}
        self.subjects = []
        self.stills = []
        self.previous_stills = []
        self.previous_clips = set()
        self.clips = set()
        self.unresolved = set()
        self.remaining = MAX_IMAGES
        self.scene_count = scene_count
        self.total_seconds = total_seconds
        self.last_motif = {}
        self.failures = 0
        self.retry_after = 0

    def can_show(self, model, sid):
        return (model in stage.MODELS and self.counts[model] < MAX_APPEARANCES
                and sid - self.last.get(model, -GAP) >= GAP)

    def remember_recent(self, folder):
        """Compare against the last three other productions, including rejected cuts."""
        history = [p for p in folder.parent.parent.glob("*/visuals/shot_signatures.json")
                   if p.parent != folder and p.parent.parent.name.isdecimal()]
        for path in sorted(history, key=lambda p: p.stat().st_mtime, reverse=True)[:3]:
            try:
                saved = json.loads(path.read_text(encoding="utf8"))
                self.previous_stills.extend(int(s) for s in saved["stills"])
                self.previous_clips.update(saved["clips"])
            except (OSError, ValueError, KeyError, TypeError):
                continue

    def save_signatures(self, folder):
        folder.mkdir(parents=True, exist_ok=True)
        temp = folder / "shot_signatures.tmp"
        temp.write_text(json.dumps({"stills": self.stills, "clips": sorted(self.clips),
                                    "unresolved": sorted(self.unresolved)}), encoding="utf8")
        temp.replace(folder / "shot_signatures.json")

    def commit(self, sid, cuts):
        # An alternative only counts once the edit has actually been encoded.
        self.unresolved.discard(sid)
        for _, asset in cuts:
            if isinstance(asset, str):
                self.counts[asset] += 1
                self.last[asset] = sid

    def fresh(self, path):
        if path.suffix.lower() == ".mp4":
            with Path(path).open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            if digest in self.previous_clips or digest in self.clips:
                return False
            self.clips.add(digest)
            return True
        try:
            signature = fingerprint(path)
        except (OSError, ValueError):
            return False
        if signature is None or any((signature ^ old).bit_count() <= 14
                                    for old in self.stills + self.previous_stills):
            return False
        self.stills.append(signature)
        return True

    def new_subject(self, subject, sid=1):
        if not subject or UNSAFE_COPY.search(subject):
            return False
        motifs = [pattern for pattern in (DEVICE, HAND) if pattern.search(subject)]
        if any(sid - self.last_motif.get(pattern, -GAP) < GAP for pattern in motifs):
            return False
        tokens = frozenset(re.findall(r"[a-z]{4,}", subject.casefold())) - {
            "view", "person", "with", "from", "close", "shot", "light", "wide", "camera"}
        if not tokens or any(len(tokens & prior) >= .65 * len(tokens | prior) for prior in self.subjects):
            return False
        self.subjects.append(tokens)
        self.last_motif.update(dict.fromkeys(motifs, sid))
        return True

    def allowance(self, duration, existing):
        """Reserve coverage for the rest of the film. Favor long, sparse scenes."""
        if self.total_seconds:
            share = round(self.remaining * duration / self.total_seconds)
            if existing < 2 and duration >= 40:
                share += 1
            if existing >= 3 and duration > 30:
                share -= 1
            if not self.subjects and duration >= 20:
                share = max(3, share)
            slots = max(2, share)
            self.total_seconds = max(0, self.total_seconds - duration)
        else:
            slots = (self.remaining + self.scene_count - 1) // max(1, self.scene_count)
        self.scene_count = max(0, self.scene_count-1)
        # Even at 24 scenes, leave at least one opportunity for the closing payoff.
        available = max(0, self.remaining - self.scene_count)
        return min(MAX_IMAGES_PER_SCENE, available, slots)

    def plan(self, scene, duration, visual, timeline, local, subject, resolve, fps):
        """Prefer narrated cuts. Substitute a fresh setup when a model is over budget."""
        sid, frames = scene.scene_id, max(1, round(duration*fps))
        base = visual.media_path
        assets = []
        used = set()
        def add(start, asset):
            if asset is None or asset in used:
                return
            used.add(asset)
            assets.append((start, asset))

        actions = []
        reframed = False
        if base and (scene.visual_type == "primary_doc" or
                     (scene.key_takeaway or "").lower().startswith("settings /")):
            add(0, base)
        elif base and base.stem.startswith(("stock_", "commons_")):
            if self.fresh(base):
                add(0, base)
            else:
                self.unresolved.add(sid)
                base = None
                if subject:
                    actions.append((0, subject))
        # A device should illustrate a specific mechanism, never fill every silence.
        for start, kind, query in timeline + local:
            if kind == "illustration":
                actions.append((start, query))
            elif kind == "footage":
                if query and len(assets) < 6:
                    checkpoint()
                    path = resolve(kind, query)
                    if path and self.fresh(path):
                        add(start, path)
                    else:
                        actions.append((start, query))
            elif (self.can_show(kind, sid)
                  and len(used.intersection(stage.MODELS)) < (3 if sid == 1 else 2)
                  and all(abs(start-other) >= 2*fps for other, _ in assets)):
                add(start, kind)
            elif query:
                actions.append((start, query))

        if subject and not any(q and not UNSAFE_COPY.search(q) for _,q in actions):
            actions.append((frames//2, subject))
        # Spend scarce image calls on the largest uncovered intervals first.
        slots = self.allowance(duration, len(assets))
        backups = list(alternatives(getattr(scene, "narration", ""))) if duration >= 20 else []
        if subject and duration >= 20 and not any(query == subject for _, query in actions):
            backups.insert(0, subject)
        target = min(8, max(2, round(duration/5)))
        if self.failures >= 3 and sid >= self.retry_after:
            self.failures = 2  # Probe once after two intervening scenes.
        while (actions or backups) and slots and self.failures < 3 and len(assets) < target:
            checkpoint()
            def distance(action):
                return min((abs(action[0]-start) for start,_ in assets), default=frames-action[0])
            if actions:
                start, query = max(actions, key=distance)
                actions.remove((start, query))
            else:
                query = backups.pop(0)
                start = max(range(0, frames, fps), key=lambda n: distance((n, query)))
            if not self.new_subject(query, sid):
                continue
            slots -= 1
            self.remaining -= 1
            path = resolve("illustration", query)
            if path and self.fresh(path):
                add(start, path)
                self.failures = 0
            elif path and slots and not backups and not actions and not reframed:
                # Use one remaining shot allocation to change framing without changing the subject.
                reframed = True
                backups.append("Wide establishing view from the opposite side, foreground in silhouette, " + query)
            elif not path:
                self.failures += 1
                if self.failures >= 3:
                    self.retry_after = sid + 3

        if (len(assets) < 2 or duration > 13 * len(assets)) and base and not visual.is_video and duration >= 8:
            add(frames*2//3, base)
        cutaway = getattr(visual, "cutaway", None)
        if (cutaway and cutaway != base and duration >= 8 and
                (len(assets) < 2 or duration > 15 * len(assets)) and self.fresh(cutaway)):
            add(frames//2, cutaway)
        # Drop cuts too short to perceive. Never repeat the old A/B artwork loop.
        assets.sort(key=lambda cut: cut[0])
        assets = assets[:max(1, frames//(2*fps))]
        if not assets:
            return []
        # Keep the cue when practical. Bound the gap left by rejected duplicates.
        spacing = frames/len(assets)
        drift = min(.25*spacing, max(0, (10*fps-spacing)/2))
        output = []
        for index,(start,asset) in enumerate(assets):
            center = index*spacing
            boundary = round(min(center+drift, max(center-drift, start)))
            output.append((boundary if index else 0, asset))
        return output
