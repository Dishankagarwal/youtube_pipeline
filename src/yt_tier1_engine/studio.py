"""StoryFoundry artwork and offline quality checks."""
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, ImageDraw, ImageStat, ImageOps

from .visuals import _font, _wrap_pixels, _illustration

INK = "#091722"
PAPER = "#fff6df"
LIME = "#c5fb63"
GOLD = "#ffbd56"


def canvas(size, tint="#19444a"):
    gradient = Image.radial_gradient("L").resize((size[0]*2, size[1]*2))
    left, top = size[0]//5, size[1]//2
    return ImageOps.colorize(gradient.crop((left,top,left+size[0],top+size[1])), tint, INK)


def mark(draw, x, y, scale=1):
    for j, color in enumerate((PAPER, LIME)):
        draw.polygon([(x+(i+14*j)*scale, y+k*scale) for i,k in
                      [(0,0),(10,0),(26,18),(10,36),(0,36),(16,18)]], color)


def copy(draw, text, box, maximum, color=PAPER):
    x, y, width, height = box
    for size in range(maximum, 19, -3):
        font = _font(size, True)
        lines = _wrap_pixels(draw, text, font, width)
        if lines and len(lines)*size*1.24 <= height and all(draw.textlength(line, font=font)<=width for line in lines):
            for i,line in enumerate(lines):
                draw.text((x, y+i*size*1.24), line, font=font, fill=color, anchor="lt")
            return size
    raise ValueError("Text does not fit within the safe artwork area.")


def brand(folder):
    folder.mkdir(parents=True, exist_ok=True)
    for name, size in (("avatar",(800,800)), ("banner",(2560,1440))):
        image = canvas(size)
        draw = ImageDraw.Draw(image)
        if name == "avatar":
            mark(draw,180,202,11)
        else:
            for i in range(16):
                draw.arc((1200+i*42,-300,3300+i*42,1740),90,270,"#245456",3)
            mark(draw,638,622,5)
            draw.text((900,590),"StoryFoundry",font=_font(132,True),fill=PAPER)
            draw.text((908,784),"TECHNOLOGY    /    MONEY    /    POWER",font=_font(39,True),fill=LIME)
        image.save(folder / (name+".png"))
    (folder/"description.txt").write_text(
        "StoryFoundry investigates the hidden costs, choices and trade-offs behind everyday technology. "
        "Explore company decisions, AI and the products you pay for, with sources in every documentary.",
        encoding="utf8")


def subject(text):
    for label, pattern in (
        ("charging", r"evs?|electric (?:cars?|vehicles?)|chargers?|charging"),
        ("storage", r"icloud|iphone|cloud storage|phone storage"),
        ("printing", r"ink|printer|cartridge"),
        ("shopping", r"temu|amazon|delivery|shipping|retail|commerce|packages?"),
        ("camera", r"cameras?"), ("ai", r"ai|llms?|language models?"),
    ):
        if re.search(r"\b(" + pattern + r")\b", text, re.I):
            return label
    return None


def _product(draw, kind, index, accent):
    """Illustrative silhouettes. No simulated usage levels or made-up figures."""
    d = draw
    d.ellipse((686,85,1226,625), "#173648", outline="#355367", width=4)
    if kind == "storage":
        if index != 1:
            d.rounded_rectangle((704,135,948,587),40,INK,accent,8)
            d.rounded_rectangle((775,162,877,176),7,PAPER)
            for i in range(9):
                x,y = 738+(i%3)*63,220+(i//3)*68
                d.rounded_rectangle((x,y,x+46,y+46),10,(PAPER,accent,GOLD)[i//3])
        if index != 2:
            for x,y,r in ((994,382,87),(1083,329,102),(1167,392,77)):
                d.ellipse((x-r,y-r,x+r,y+r),accent)
            d.rectangle((990,376,1170,469),accent)
            d.line((1080,417,1080,324),INK,15)
            d.line((1036,365,1080,322,1124,365),INK,15)
        if index:
            d.rounded_rectangle((789,403,1135,582),18,PAPER)
            d.text((963,480),"$" if index==1 else "?",font=_font(138,True),fill=INK,anchor="mm")
    elif index == 1:
        d.rounded_rectangle((697,236,1180,485),36,INK,accent,13)
        d.rounded_rectangle((1180,307,1216,414),9,accent)
        d.polygon([(970,264),(859,392),(928,392),(894,466),(1023,338),(949,338)],accent)
    elif index == 2:
        d.ellipse((739,123,1173,557),INK,accent,18)
        for a in range(0,360,30):
            d.arc((764,148,1148,532),a-1,a+1,PAPER,21)
        d.line((956,201,956,340,1059,402),PAPER,19)
        d.ellipse((937,321,975,359),accent)
    else:
        d.rounded_rectangle((1064,154,1194,496),19,accent)
        d.rounded_rectangle((1082,176,1176,275),10,INK)
        d.polygon([(1138,184),(1101,230),(1125,230),(1115,264),(1159,214),(1135,214)],accent)
        d.line((1190,249,1221,288,1221,512,1186,544,1045,544,1020,504,1020,440),PAPER,12)
        d.polygon([(673,406),(746,374),(815,283),(958,283),(1035,381),(1052,407),
                   (1052,481),(668,481)],PAPER)
        d.polygon([(781,371),(832,304),(876,304),(876,371)],INK)
        d.polygon([(892,304),(946,304),(1002,371),(892,371)],INK)
        for x in (750,971):
            d.ellipse((x-51,425,x+51,527),INK,accent,9)
            d.ellipse((x-16,460,x+16,492),PAPER)


def poster(text, index, title):
    image = _illustration(index, title)
    accent = (LIME, GOLD, "#85eaff")[index%3]
    draw = ImageDraw.Draw(image)
    if subject(title) in ("charging", "storage"):
        image = canvas((1280,720), ("#163c4b","#522e2b","#133c52")[index%3])
        _product(ImageDraw.Draw(image),subject(title),index%3,accent)
    elif subject(title) == "shopping":
        image = canvas((1280,720),("#264046","#4b2522","#1d3656")[index%3])
        draw = ImageDraw.Draw(image)
        def parcel(x,y,s):
            def face(points, color):
                draw.polygon([(x+px*s,y+py*s) for px,py in points],color)
            face([(0,0),(200,-86),(400,0),(200,92)],"#ffe4aa")
            face([(0,0),(200,92),(200,320),(0,216)],"#d9914b")
            face([(400,0),(200,92),(200,320),(400,216)],"#92552e")
            face([(68,-29),(119,-51),(319,36),(268,60)],accent)
            face([(268,60),(319,36),(319,135),(268,160)],accent)
            face([(36,79),(140,125),(140,195),(36,149)],PAPER)
            for n in range(12):
                a = 48+n*6
                face([(a,98+n*3),(a+3,100+n*3),(a+3,132+n*3),(a,130+n*3)],INK)
        if index==1:
            for i in range(3):
                parcel(650+120*i,365-95*i,.85)
        else:
            draw.arc((655,90,1235,642),190,505,accent,6)
            parcel(713,224,1.16)
            if index==2:
                draw.ellipse((972,356,1216,600),accent)
                draw.text((1094,454),"?",anchor="mm",font=_font(170,True),fill=INK)
    elif re.search(r"\b(ink|printer|cartridge)\b", title, re.I):
        image = canvas((1280,720))
        draw = ImageDraw.Draw(image)
        if index == 1 or index == 2:
            for i in range(3):
                x,y=710+28*i,124-25*i
                draw.rounded_rectangle((x,y,x+385,y+477),20, PAPER,INK,6)
                for line in range(6):
                    draw.line((x+46,y+70+line*47,x+305,y+70+line*47),INK,9)
            if index == 1:
                draw.ellipse((925,350,1190,615),GOLD)
                draw.text((1056,457),"+1",font=_font(122,True),fill=INK,anchor="mm")
            else:
                draw.polygon([(990,150),(875,371),(1105,371)],INK)
                draw.ellipse((864,295,1116,542),INK)
                draw.text((990,395),"$",anchor="mm",fill=accent,font=_font(164,True))
        else:
            for x,y,w,c in [(680,268,201,PAPER),(905,110,270,accent)]:
                draw.rounded_rectangle((x,y,x+w,600),24,"#1b3343",c,6)
                draw.rounded_rectangle((x-7,y-14,x+w+7,y+39),13,c)
                draw.polygon([(x+w//2,y+65),(x+w//2-48,y+149),(x+w//2+48,y+149)],c)
                draw.ellipse((x+w//2-49,y+120,x+w//2+49,y+218),c)
                for i in range(4):
                    draw.rectangle((x+38+i*23,550,x+50+i*23,578),GOLD)
    draw = ImageDraw.Draw(image)
    start = 64
    mark(draw,start,66,1.25)
    draw.text((start+66,68),"STORYFOUNDRY",font=_font(26,True),fill=PAPER)
    width = 552 if subject(title) else 1120
    size = copy(draw,text.upper(),(start,182,width,440),134,accent)
    return image, size


def scene_art(scene, title, index, total):
    """Use the takeaway on the main plate and a different cue on the cutaway."""
    image = canvas((1920,1080),("#23475c","#41293b","#113e34")[index%3])
    d = ImageDraw.Draw(image)
    accent = (LIME,GOLD,"#8de8ff")[index%3]
    heading = scene.on_screen_text or title
    detail = scene.key_takeaway or heading
    host = urlsplit(scene.source_urls[0]).hostname if scene.source_urls else None
    mark(d,170,142,1.6)
    d.text((267,154),f"STORYFOUNDRY     /     {index+1:02}  OF  {total:02}",font=_font(32,True),fill=PAPER)
    steps = [s.strip() for s in detail.split("/")]
    if 2 <= len(steps) <= 4 and all(steps) and steps[0].casefold()=="settings":
        # Use the reviewed navigation path itself instead of inventing a device UI.
        copy(d, heading, (170,259,1520,117),83,accent)
        width = 1490//len(steps)
        for n, step in enumerate(steps):
            x = 170 + n*(width+32)
            d.rounded_rectangle((x,431,x+width,710),30,
                                accent if n==len(steps)-1 else PAPER)
            d.text((x+35,467),f"{n+1:02}",font=_font(34,True),fill="#325767")
            copy(d,step,(x+35,543,width-70,137),56,INK)
    elif index%3 == 2:
        d.rounded_rectangle((169,302,1750,784),38,PAPER)
        copy(d,detail,(232,376,1445,340),106,INK)
    else:
        left, right = (170,1130) if index%3==0 else (870,160)
        variant = (index + index//3) % 3
        if subject(title)=="charging":
            if re.search(r"\b(hours?|time|night|overnight)\b",detail,re.I):
                variant = 2
            elif re.search(r"\b(battery|power|capacity)\b",detail,re.I):
                variant = 1
        elif subject(title)=="storage":
            if re.search(r"bill|cost|price|subscription",detail,re.I):
                variant = 1
            elif re.search(r"photos?|cloud",detail,re.I):
                variant = 0
        art = poster("SF",variant,title)[0].crop((640,0,1280,720))
        mask = Image.new("L",art.size)
        ImageDraw.Draw(mask).rounded_rectangle((4,64,636,660),radius=90,fill=255)
        image.paste(art,(right,209),mask)
        copy(d,detail,(left,314,874,493),89,PAPER)
    d.line((172,868,1744,868),"#395464",8)
    d.line((172,868,172+round(1572*(index+1)/total),868),accent,8)
    d.text((174,898),host or "StoryFoundry",font=_font(32,True),fill=accent)
    return image


def cutaway(scene, title, index, total):
    image = canvas((1920,1080), ("#19444a","#512947","#193462")[index%3])
    d = ImageDraw.Draw(image)
    accent = (LIME,GOLD,"#8de8ff")[index%3]
    mark(d,126,104,1.5)
    d.text((223,111),"STORYFOUNDRY     /     FIELD NOTES",font=_font(30,True),fill=PAPER)
    headline = scene.on_screen_text or title
    detail = scene.key_takeaway
    if not detail or detail.casefold() == headline.casefold():
        sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", scene.narration.strip())
        detail = next((line for line in sentences if 44 <= len(line) <= 155), sentences[0])
    source = urlsplit(scene.source_urls[0]).hostname if scene.source_urls else None
    if index%3 == 0:
        # A narrative timeline, with the current chapter highlighted.
        for i in range(total):
            x = 142 + round(i*1600/max(total-1,1))
            d.line((x,704,x,826 if i==index else 758),accent if i<=index else "#556379",12)
        copy(d,headline,(130,249,900,383),116)
        image.paste(poster("SF",index//3%3,title)[0].crop((640,0,1280,720)).resize((540,608)),(1180,58))
        d.text((130,850),f"CHAPTER   {index+1:02}   /   {total:02}",font=_font(40,True),fill=accent)
    elif index%3 == 1:
        d.rounded_rectangle((125,220,1760,846),32,PAPER)
        d.rectangle((125,220,152,846),accent)
        copy(d,headline.upper(),(218,285,1420,88),52,"#315e60")
        d.line((218,392,1590,392),"#99a7a3",4)
        line = next((s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", scene.narration)
                     if 45 <= len(s) <= 145 and s.casefold()!=detail.casefold()),detail)
        copy(d,line,(218,441,1440,351),86,INK)
        d.text((131,903),source or "StoryFoundry analysis",font=_font(37,True),fill=accent)
    else:
        art = poster("SF",index//3%3,title)[0].crop((640,0,1280,720)).resize((800,900))
        image.paste(art,(1080,110), Image.radial_gradient("L").resize(art.size).point(lambda v: min(255, 500-2*v)))
        copy(d, headline,(125,298,875,510),104,accent)
    return image


def best_poster(text, index, title):
    """Test alternate compositions at phone scale without changing approved copy."""
    def score(candidate):
        image, size = candidate
        contrast = ImageStat.Stat(image.convert("L").resize((160,90))).stddev[0]
        return min(size,100) + min(contrast,80)
    base = poster(text,index,title)
    if score(base) >= 115:
        return base[0]
    return max([base, *(poster(text,(index+n)%3,title) for n in (1,2))], key=score)[0]


def used_fallback(folder, sid):
    if not (folder/"visuals"/f"scene_{sid}_fallback.png").is_file():
        return False
    try:
        edited = json.loads((folder/"motion_scenes.json").read_text(encoding="utf8"))
        return not isinstance(edited, list) or sid not in edited
    except (OSError, ValueError):
        return True


def repeated_media(path, seen):
    import hashlib
    with Path(path).open("rb") as source:
        key = hashlib.file_digest(source, "sha256").digest()
    if key in seen:
        return True
    seen.add(key)
    return False


def verify_chart(scene, dossier):
    """Validate plotted data against the saved research before rasterizing."""
    charts = {f"chart_{i}": value for i, value in enumerate(dossier.get("chart_datasets", []),1)}
    expected = charts.get(scene.chart_dataset_ref)
    chart = scene.chart_spec
    def values(data):
        return [(p["label"],p["value"],p["source_url"]) for p in data["points"]]
    if (not expected or not chart or expected["unit"] != chart["unit"]
            or values(expected) != values(chart)):
        raise ValueError("Chart labels, units, sources or values differ from the research dossier.")


def shot_summary(folder):
    """Count only clips actually selected for the master, never unused downloads."""
    from .stage import MODELS
    from .visual_manager import GAP
    from collections import Counter
    counts = Counter()
    animations = Counter()
    last = {}
    sources = set()
    try:
        ids = json.loads((folder/"motion_scenes.json").read_text(encoding="utf8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(ids, list):
        return {}
    for sid in ids:
        if type(sid) != int:
            counts["missing_lists"] += 1
            continue
        try:
            record = json.loads((folder/"visuals"/f"edit_{sid}.json").read_text(encoding="utf8"))
            names = [Path(cut["shot"]).name for cut in record["shots"]]
            if not names:
                raise ValueError("Empty shot list")
            if "frames" in record:
                starts = [cut["frame"] for cut in record["shots"]] + [record["frames"]]
                if (starts[0] != 0 or record["fps"] <= 0
                        or any(end <= start for start, end in zip(starts, starts[1:]))):
                    raise ValueError("Invalid shot timing")
                for name, start, end in zip(names, starts, starts[1:]):
                    if name not in MODELS and Path(name).suffix.lower() != ".mp4":
                        counts["longest_still_seconds"] = max(
                            counts["longest_still_seconds"], round((end-start)/record["fps"], 1))
        except (OSError, ValueError, TypeError, KeyError):
            counts["missing_lists"] += 1
            continue
        counts["edited_scenes"] += 1
        if len(set(names)) < 2:
            counts["single_asset_scenes"] += 1
        for cut in record["shots"]:
            asset = cut["shot"]
            if asset not in MODELS:
                if asset in sources:
                    counts["reused_assets"] += 1
                sources.add(asset)
        for name in names:
            if name in MODELS:
                counts["animated"] += 1
                animations[name] += 1
                if sid - last.get(name, -GAP) < GAP:
                    counts["close_repeats"] += 1
                last[name] = sid
            elif name.startswith("flux_"):
                counts["illustrated"] += 1
            elif name.startswith(("commons_", "stock_")):
                counts["licensed"] += 1
            else:
                counts["other"] += 1
    return {**counts, "animation_uses": dict(animations)}


def check_mix(shots, eligible):
    """A full-length automated release must have varied, auditable coverage."""
    from .visual_manager import MAX_APPEARANCES

    issues = []
    if shots.get("missing_lists"):
        issues.append("The manager could not verify every edited shot list")
    if shots.get("reused_assets"):
        issues.append("Identical media appears multiple times in the cut")
    if shots.get("close_repeats"):
        issues.append("A 3D model returns before two intervening scenes")
    if shots.get("longest_still_seconds", 0) > 16:
        issues.append(f"Still image held for {shots['longest_still_seconds']} seconds (maximum 16)")
    for model, uses in shots.get("animation_uses", {}).items():
        if uses > MAX_APPEARANCES:
            issues.append(f"Repeated {model} animation {uses} times (maximum {MAX_APPEARANCES})")
    varied = shots.get("edited_scenes", 0) - shots.get("single_asset_scenes", 0)
    if eligible >= 3 and varied * 3 < eligible * 2:
        issues.append(f"Only {varied} of {eligible} non-chart scenes have multiple distinct shots")
    return issues


def quality(folder, script, master=None):
    """Sample decoded pixels and measure mobile thumbnail contrast."""
    folder = Path(folder)
    command = ["ffmpeg","-v","error","-i",str(master or folder/"final.mp4"),"-an","-vf",
               "fps=1/3:start_time=0,scale=64:36,format=gray","-f","rawvideo","-"]
    raw = subprocess.run(command, capture_output=True, check=True, timeout=240).stdout
    frames = [Image.frombytes("L",(64,36),raw[i:i+2304]) for i in range(0,len(raw),2304)]
    from PIL import ImageChops
    longest = streak = blank = 0
    issues, warnings = [], []
    shots = shot_summary(folder)
    signatures = folder / "visuals" / "shot_signatures.json"
    if signatures.exists():
        try:
            rejected = json.loads(signatures.read_text(encoding="utf8")).get("unresolved", [])
            if rejected:
                issues.append("Repeated or unusable footage remains in scenes " + ", ".join(map(str, rejected)))
        except (OSError, ValueError, TypeError, AttributeError):
            issues.append("Could not verify replacement shots")
    if shots.get("single_asset_scenes"):
        warnings.append(f"{shots['single_asset_scenes']} edited scenes use only one visual asset")
    if getattr(script, "creative_plan", None):
        issues.extend(check_mix(shots, sum(s.visual_type != "custom_chart" for s in script.scenes)))
    for i,frame in enumerate(frames):
        if ImageStat.Stat(frame).stddev[0] < 4:
            blank += 1
        if i and ImageStat.Stat(ImageChops.difference(frame,frames[i-1])).mean[0] < 1:
            streak += 3
        else:
            streak = 0
        longest = max(streak,longest)
    if not frames or blank >= max(2,len(frames)*.1):
        issues.append("Too many blank or nearly blank samples")
    if longest >= 30:
        issues.append("Unchanged visual for at least 30 seconds")
    fallback = sum(used_fallback(folder, s.scene_id) for s in script.scenes)
    if fallback:
        warnings.append(f"{fallback} stock scenes used fallback artwork")
    if fallback * 2 > len(script.scenes):
        issues.append("Most scenes use fallback artwork")
    scores = []
    if getattr(script, "creative_plan", None) and not subject(
            script.selected_title + " " + script.topic_title):
        warnings.append("Generic illustration. Check subject relevance before release.")
    for i, concept in enumerate(script.thumbnail_concepts,1):
        with Image.open(folder/f"thumbnail_{i}.png") as image:
            contrast = ImageStat.Stat(image.convert("L").resize((160,90))).stddev[0]
        count = len(concept.text_overlay.split())
        flags = sum(f"Thumbnail {i} " in item and "uses a number" not in item
                    for item in script.packaging_checks)
        if getattr(script, "selected_title", ""):
            from .packaging_judge import _terms
            if _terms(script.selected_title) & _terms(concept.text_overlay):
                contrast += 8
        scores.append(round(min(contrast,80) - max(0,count-4)*8 - flags*15,1))
    if max(scores)<12:
        issues.append("No readable thumbnail candidate")
    report = dict(samples=len(frames),blank=blank,static_seconds=longest,thumbnail_scores=scores, shots=shots,
                  issues=issues,warnings=warnings,choice=scores.index(max(scores))+1)
    (folder/"visual_quality.json").write_text(json.dumps(report,indent=2),encoding="utf8")
    return report
