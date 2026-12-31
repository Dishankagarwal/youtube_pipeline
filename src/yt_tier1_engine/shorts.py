"""Local vertical edits and separately authorized scheduled uploads."""
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from PIL import ImageDraw

from . import db, render, studio, team
from .job_control import checkpoint


def select(script, captions, count, version="1.0"):
    cues = render._read_srt_captions(captions, fps=1000)
    scenes, index = [], 0
    for scene in script.scenes:
        first = index
        words = []
        expected = scene.narration.split()
        while index < len(cues) and len(words) < len(expected):
            words.extend(cues[index]["text"].split())
            index += 1
        if not expected or words != expected:
            raise ValueError("Shorts require captions matching each narrated scene.")
        scenes.append((scene, cues[first:index]))
    if index != len(cues):
        raise ValueError("Unexpected trailing captions.")
    preferred = script.creative_plan.shorts if script.creative_plan else []
    candidates = []
    for i, (scene, group) in enumerate(scenes):
        if not scene.source_urls or not scene.claim_refs or not scene.on_screen_text:
            continue
        end = i
        start = group[0]["startFrame"]
        while end + 1 < len(scenes) and (
            group[-1]["text"].endswith("?") or group[-1]["endFrame"] - start < 24000
        ):
            following, more = scenes[end+1]
            if more[-1]["endFrame"] - start > 59000 or not following.source_urls:
                break
            group = group + more
            end += 1
        duration = (group[-1]["endFrame"] - start) / 1000
        # A useful reference in the documentary can become a static vertical clip.
        # Keep a chart when the excerpt also contains an explanatory scene.
        if all(getattr(s, "visual_type", None) == "custom_chart" for s, _ in scenes[i:end+1]):
            continue
        if not 15 <= duration <= 59 or not re.search(r'[.!]["”]?$' , group[-1]["text"]):
            continue
        score = 3*(scene.scene_id in preferred) + 2*(25 <= duration <= 50) + (
            6 if version=="2.0" else 1)*("?" in scene.narration)
        candidates.append((-score, i, end, group))
    used, result = set(), []
    for _, first, last, group in sorted(candidates):
        ids = set(range(first,last+1))
        if used & ids:
            continue
        used.update(ids)
        result.append((scenes[first][0], group))
        if len(result) == count:
            break
    return result


def _captions(group, path):
    start = group[0]["startFrame"]
    blocks = []
    for cue in group:
        words = cue["text"].split()
        offset = cue["startFrame"] - start
        duration = cue["endFrame"] - cue["startFrame"]
        groups = (len(words)+4)//5
        for n in range(groups):
            i = n*len(words)//groups
            stop = (n+1)*len(words)//groups
            left = (offset + duration*i/len(words))/1000
            right = (offset + duration*stop/len(words))/1000
            text = " ".join(words[i:stop])
            blocks.append(f"{len(blocks)+1}\n{render._timestamp(left)} --> {render._timestamp(right)}\n{text}\n")
    path.write_text("\n".join(blocks),encoding="utf8")


def create(master, scene, group, folder):
    folder.mkdir(parents=True,exist_ok=True)
    image = studio.canvas((1080,1920))
    d = ImageDraw.Draw(image)
    studio.mark(d,90,190,1.3)
    d.text((170,194),"STORYFOUNDRY",fill=studio.PAPER,font=studio._font(33,True))
    studio.copy(d,scene.on_screen_text.upper(),(90,295,865,274),92,studio.LIME)
    d.rectangle((0,584,1079,590),studio.LIME)
    image.save(folder/"frame.png")
    _captions(group, folder/"captions.srt")
    start = group[0]["startFrame"]/1000
    duration = group[-1]["endFrame"]/1000 - start
    graph = (
        "[0:v]scale=1080:608,setsar=1[clip];[1:v][clip]overlay=0:592:shortest=1,"
        "subtitles=captions.srt:force_style='FontName=Arial,FontSize=15,Bold=1,Outline=1,"
        "Shadow=0,Alignment=2,MarginV=62,MarginL=22,MarginR=28',"
        f"format=yuv420p[base];color=c=0xc5fb63:s=1080x8:r=30[bar];"
        f"[base][bar]overlay=x='-1080+1080*t/{duration}':y=1200:shortest=1[v]"
    )
    render._run(["ffmpeg","-hide_banner","-loglevel","error","-y","-ss",str(start),"-i",str(master.resolve()),
                 "-loop","1","-framerate","30","-i","frame.png","-filter_complex",graph,
                 "-map","[v]","-map","0:a:0","-t",str(duration),"-r","30","-c:v","libx264",
                 "-preset","veryfast","-crf","19","-c:a","aac","-movflags","+faststart","edit.mp4"],cwd=folder)
    file = folder/"edit.mp4"
    info = json.loads(render._run(["ffprobe","-v","error","-show_streams","-of","json",str(file)]).stdout)
    if not any(s.get("width")==1080 and s.get("height")==1920 for s in info["streams"]) or not any(
            s["codec_type"]=="audio" for s in info["streams"]) or abs(render._probe_duration(file)-duration)>.3:
        raise RuntimeError("Vertical video failed validation.")
    file.replace(folder/"short.mp4")


def preview(source, destination, script, count=2, version="1.0"):
    if count not in (2,3):
        raise ValueError("Select two or three Shorts.")
    edits = []
    for scene, group in select(script, source/"captions.srt",count,version):
        checkpoint()
        folder = destination / str(scene.scene_id)
        create(source/"final.mp4",scene,group,folder)
        edits.append({"scene":scene.scene_id, "headline":scene.on_screen_text,
                      "start":group[0]["startFrame"]/1000,"end":group[-1]["endFrame"]/1000})
    destination.mkdir(parents=True,exist_ok=True)
    (destination/"index.json").write_text(json.dumps(edits,indent=2),encoding="utf8")
    return edits


def records(database, vid):
    with db._connect(database) as con:
        return [dict(row) for row in con.execute(
            "SELECT * FROM story_shorts WHERE video_id=? ORDER BY slot", (vid,))]


def publish(database, output, row, count, service, channel):
    """Only called for explicitly opted-in weekly releases. Never repeat an uncertain insert."""
    from . import weekly, upload_yt
    from .script_gen import ScriptArtifact
    from googleapiclient.http import MediaFileUpload

    if type(count) is not int or count not in (2, 3):
        raise ValueError("Select two or three Shorts.")
    vid = row["video_id"]
    record = db.get_upload_record(database, vid)
    if row["phase"] != "scheduled" or record["status"] != "UPLOADED" or record["youtube_video_id"] != row["detail"]:
        raise ValueError("Shorts require a confirmed weekly parent.")
    weekly._future(row["slot"])
    parent = service.videos().list(part="snippet,status", id=row["detail"]).execute()["items"][0]
    status = parent["status"]
    if (parent["snippet"]["channelId"] != channel or status["privacyStatus"] != "private"
            or not status.get("publishAt")
            or datetime.fromisoformat(status["publishAt"]) != datetime.fromisoformat(row["slot"])):
        raise RuntimeError("Parent schedule changed. Check Studio before scheduling Shorts.")
    script = ScriptArtifact.model_validate_json(db.get_script_package(database,vid))
    if not team.evaluate_script(vid,script):
        raise ValueError("Source review required before publishing Shorts.")
    source = Path(output)/str(vid)
    folder = source/"shorts"
    metadata = upload_yt._prepare_metadata(database,vid,output,"private",script.selected_title).metadata
    credits = metadata.description.partition("Media attributions:\n")[2]
    description = "Full documentary " + str(record["youtube_url"]) + "\n\nSources\n" + "\n".join(script.source_urls)
    if credits:
        description += "\n\nMedia attributions\n" + credits
    if len(description.encode()) > 5000 or any(c in description for c in "<>"):
        raise ValueError("Review Shorts credits before uploading.")
    prior = records(database,vid)
    if any(item["phase"] in {"uploading","captions"} for item in prior):
        raise RuntimeError("Short upload or captions unconfirmed. Check Studio before retrying.")
    if not prior:
        from .experiments import active
        edits = preview(source,folder,script,count,active(database))
        with db._connect(database) as con:
            for edit, offset in zip(edits,(4,21,27)):
                slot = (datetime.fromisoformat(row["slot"])+timedelta(hours=offset)).isoformat()
                title = (edit["headline"]+" | "+script.selected_title)[:100].strip()
                if any(c in title for c in "<>\r\n"):
                    raise ValueError("Invalid Short title.")
                con.execute("INSERT INTO story_shorts(video_id,scene,slot,phase,title) VALUES(?,?,?,'ready',?)",
                            (vid, edit["scene"], slot, title))
    for item in records(database,vid)[:count]:
        checkpoint()
        if item["phase"] == "scheduled":
            continue
        weekly._future(item["slot"])
        scene = item["scene"]
        title = item["title"]
        remote = item["youtube_id"]
        if item["phase"] == "ready":
            path = folder/str(scene)
            video = MediaFileUpload(str(path/"short.mp4"),mimetype="video/mp4",resumable=True)
            captions = MediaFileUpload(str(path/"captions.srt"),mimetype="application/octet-stream")
            with db._connect(database) as con:
                if not con.execute("""UPDATE story_shorts SET phase='uploading'
                        WHERE video_id=? AND scene=? AND phase='ready'""",(vid,scene)).rowcount:
                    raise RuntimeError("Short upload already started.")
            body = {"snippet":{"title":title,"description":description,"tags":[title,"technology","Shorts"],
                               "categoryId":"28","defaultLanguage":"en-US","defaultAudioLanguage":"en-US"},
                    "status":{"privacyStatus":"private","selfDeclaredMadeForKids":False,"containsSyntheticMedia":True}}
            remote = service.videos().insert(part="snippet,status",body=body,media_body=video).execute()["id"]
            if not remote:
                raise RuntimeError("Missing Short identity. Check Studio before retrying.")
            with db._connect(database) as con:
                con.execute("UPDATE story_shorts SET phase='captions',youtube_id=? WHERE video_id=? AND scene=?",
                            (remote,vid,scene))
            service.captions().insert(part="snippet",media_body=captions,
                body={"snippet":{"videoId":remote,"language":"en","name":"English","isDraft":False}}).execute()
            with db._connect(database) as con:
                con.execute("UPDATE story_shorts SET phase='processing' WHERE youtube_id=?",(remote,))
        if not remote:
            raise RuntimeError("Short identity missing. Check Studio.")
        weekly._schedule(service,channel,remote,item["slot"],title)
        with db._connect(database) as con:
            con.execute("UPDATE story_shorts SET phase='scheduled' WHERE youtube_id=?",(remote,))
    return sum(item["phase"]=="scheduled" for item in records(database,vid))
