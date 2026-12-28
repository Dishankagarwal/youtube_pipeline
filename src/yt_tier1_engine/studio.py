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


def poster(text, index, title):
    image = _illustration(index, title)
    accent = (LIME, GOLD, "#85eaff")[index%3]
    draw = ImageDraw.Draw(image)
    if re.search(r"\b(temu|amazon|delivery|shipping|retail|commerce|packages?)\b", title, re.I):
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
    size = copy(draw,text.upper(),(start,182,552,440),134,accent)
    return image, size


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
        copy(d,detail,(218,441,1440,351),86,INK)
        d.text((131,903),source or "StoryFoundry analysis",font=_font(37,True),fill=accent)
    else:
        art = poster("SF",index//3%3,title)[0].crop((640,0,1280,720)).resize((800,900))
        image.paste(art,(1080,110), Image.radial_gradient("L").resize(art.size).point(lambda v: min(255, 500-2*v)))
        copy(d, headline,(125,298,875,510),104,accent)
    return image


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
    fallback = sum((folder/"visuals"/f"scene_{s.scene_id}_fallback.png").exists() for s in script.scenes)
    if fallback:
        warnings.append(f"{fallback} stock scenes used fallback artwork")
    if fallback * 2 > len(script.scenes):
        issues.append("Most scenes use fallback artwork")
    scores = []
    for i, concept in enumerate(script.thumbnail_concepts,1):
        with Image.open(folder/f"thumbnail_{i}.png") as image:
            contrast = ImageStat.Stat(image.convert("L").resize((160,90))).stddev[0]
        count = len(concept.text_overlay.split())
        flags = sum(f"Thumbnail {i} " in item for item in script.packaging_checks)
        scores.append(round(min(contrast,80) - max(0,count-4)*8 - flags*15,1))
    if max(scores)<12:
        issues.append("No readable thumbnail candidate")
    report = dict(samples=len(frames),blank=blank,static_seconds=longest,thumbnail_scores=scores,
                  issues=issues,warnings=warnings,choice=scores.index(max(scores))+1)
    (folder/"visual_quality.json").write_text(json.dumps(report,indent=2),encoding="utf8")
    return report
