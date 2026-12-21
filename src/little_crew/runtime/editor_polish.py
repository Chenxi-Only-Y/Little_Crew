"""Local, reversible cuts shared by both editors. Never invoke a supplier or a language model."""
from __future__ import annotations

from copy import deepcopy
from math import isfinite
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

from little_crew.runtime import editor_analysis, editor_takes, film_editor_mix, film_editor_story, shot_sound
from little_crew.runtime.edit_timeline import render_timeline, validate_timeline
from little_crew.runtime.node_workflow_media import ffmpeg_run, media_path, probe_media, publish_media
from little_crew.runtime.video import find_ffmpeg
from little_crew.runtime.video_inspection import measure


def _options(value):
    choices = {"story": ("auto", "hold", "drive", "off"), "pace": ("normal", "preserve", "brisk"),
               "split": ("off", "auto", "J", "L"), "transition": ("keep", "auto", "cut", "fade"),
               "speed": (1, .85, 1.15), "voice": ("keep", "fill", "replace"),
               "mix": ("soft", "strong", "off"), "captions": ("keep", "lines", "recognize"), "takes": ("keep", "best")}
    if not isinstance(value, dict) or value.keys() - choices.keys():
        raise ValueError("剪辑方案参数无效。")
    result = {k: value.get(k, v[0]) for k, v in choices.items()}
    if any(isinstance(v, bool) or v not in choices[k] for k, v in result.items()):
        raise ValueError("请检查节奏、变速和声音设置。")
    return result


def _cues(source, row):
    plan = source.get("soundPlan") or {}
    cues = []
    for line in plan.get("lines", []):
        a, b = line["startSec"], line["endSec"]
        if (not all(type(t) in (int, float) and isfinite(t) and 0 <= t <= 1800 for t in (a,b))
                or b <= a or not isinstance(line["speaker"], str) or not isinstance(line["line"], str)
                or not 1 <= len(line["line"].strip()) <= 300):
            raise ValueError("分镜对白时间或台词无效。")
        if b <= row["start"] or a >= row["end"]:
            continue
        if a < row["start"] - .001 or b > row["end"] + .001:
            raise ValueError(f"「{row['label']}」现有剪点截断了对白，请先调整。")
        cues.append(dict(line, startSec=round(a-row["start"], 4), endSec=round(b-row["start"], 4)))
    return cues


def _analyze(media, cache, ffmpeg, body, timeline, opts, work):
    clips = timeline["clips"]
    names = {c["source"].split("/")[-1] for c in clips}
    indexed = editor_takes._history(body, cache, names) if opts["takes"] == "best" else {}
    groups = []
    for pos, clip in enumerate(clips):
        path = media_path(media, clip["source"])
        group = editor_takes._group(clip, path, indexed.get(path.name, []), cache, media)
        span = clip["end"] - clip["start"]
        usable = []
        for i, take in enumerate(group["takes"]):
            try:
                length, video, audio = probe_media(ffmpeg, take["path"], formats="mov,mp4,m4a,3gp,3g2,mj2")
                if not video or clip["end"] > length + .08:
                    raise ValueError("原片时长与时间线不符。")
                if i and (clip.get("cutOnAction") or (pos and clips[pos-1].get("cutOnAction"))
                          or clip["volume"] and (audio or usable[0]["audio"])):
                    continue
                frames = editor_analysis._samples(ffmpeg, take["path"], clip["start"], span, work)
            except (OSError, ValueError):
                if not i:
                    raise
                continue
            take.update(editor_takes._technical(frames), audio=audio, length=length, id=f"{clip['id']}/{i}",
                        cut=editor_analysis._local(frames, span, opts["pace"]),
                        bounds=tuple(editor_analysis._local(frames, span, p)[:2] for p in ("preserve", "brisk")))
            usable.append(take)
        group["takes"] = usable
        groups.append(group)
    return editor_takes._choose(groups)


def _speed(media, ffmpeg, work, clip, speed):
    src = media_path(media, clip["source"])
    dst = work / (uuid4().hex + ".mp4")
    frames = max(2, round((clip["end"] - clip["start"]) * 24 / speed))
    ffmpeg_run(ffmpeg, ["-protocol_whitelist", "file", "-f", "mov", "-ss", str(clip["start"]),
                        "-t", str(clip["end"]-clip["start"]), "-i", str(src), "-map", "0:V:0", "-an",
                        "-vf", f"setpts=(PTS-STARTPTS)/{speed},fps=24,tpad=stop_mode=clone:stop_duration=0.1",
                        "-frames:v", str(frames), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(dst)])
    clip.update(source=publish_media(media, dst, ".mp4"), start=0, end=round(frames/24, 6))


def _split(media, ffmpeg, work, timeline, spans, mode, notes):
    """Use only real sound handles. Picture and dialogue clocks do not move."""
    bridges = []
    if mode == "off":
        return bridges
    if any(row["label"].startswith(("J-cut ·", "L-cut ·")) for row in timeline["audio"]):
        notes.append("时间线已有原声衔接，未重复叠加。")
        return bridges
    for left, right in zip(spans, spans[1:]):
        if (left["row"].get("cutOnAction") or left["row"]["fade"] or right["row"]["fade"]
                or left["lines"] or right["lines"] or min(left["duration"], right["duration"]) < .5):
            continue
        for kind in (("J", "L") if mode == "auto" else (mode,)):
            owner = right if kind == "J" else left
            row = owner["row"]
            if not owner["audible"]:
                continue
            room = row["start"] if kind == "J" else owner["length"] - row["end"]
            width = min(.28, room)
            if width < .12:
                continue
            a = row["start"] - width if kind == "J" else row["end"]
            at = right["at"] - width if kind == "J" else right["at"]
            if any(r["start"] < at+width and r["end"] > at for r in timeline["captions"]) or any(
                    r["track"] == "voice" and r["at"] < at+width and r["at"]+r["end"]-r["start"] > at
                    for r in timeline["audio"]):
                continue
            wav = work / (uuid4().hex + ".wav")
            fade = "afade=t=in:d=0.10" if kind == "J" else f"afade=t=out:st={width-.1}:d=0.10"
            ffmpeg_run(ffmpeg, ["-protocol_whitelist", "file", "-f", "mov", "-ss", str(a),
                                "-t", str(width), "-i", str(media_path(media, row["source"])),
                                "-map", "0:a:0", "-af", fade, "-ar", "48000", "-c:a", "pcm_s16le", str(wav)])
            bridges.append(dict(id=uuid4().hex, source=publish_media(media, wav, ".wav"), label=kind+"-cut · 环境声",
                                volume=row["volume"], start=0, end=round(width, 5), at=round(at, 5), track="music"))
            notes.append(f"{right['at']:g} 秒 · {kind}-cut，{'后镜声音提前' if kind=='J' else '前镜声音延续'} {width:.2f} 秒")
            break
    if not bridges:
        notes.append("没有可用的前后原声余量，或切点有对白和动作，保留原声切点。")
    return bridges


def _voice(timeline, sources, dialogue, opts, notes):
    voices = [s for s in sources.values() if s.get("track") == "voice" and s.get("lineRanges")]
    if opts["voice"] == "keep" or not dialogue:
        return
    if len(voices) != 1:
        notes.append("缺少唯一的逐句配音，请先在对白节点生成或导入配音，已保留现有音轨。")
        return
    voice = voices[0]
    placement = shot_sound.voice_placement(voice, dialogue)
    if not placement:
        return
    if any(r["track"] == "voice" and r["source"] != voice["source"] for r in timeline["audio"]):
        raise ValueError("有其他手动对白轨，先选保留现有音轨。")
    timeline["audio"] = [r for r in timeline["audio"] if r["track"] != "voice"]
    for line, (a, b, at) in zip(dialogue, placement, strict=True):
        row = line["row"]
        if opts["voice"] == "fill" and line["signal"]:
            notes.append(f"{at:g} 秒 · 已有原声信号，保留原声，请试听确认台词。")
            continue
        if opts["voice"] == "replace":
            row["volume"] = 0
        timeline["audio"].append(dict(id=uuid4().hex, source=voice["source"], label=line["speaker"]+" · 补配音",
                                      at=at, start=a, end=b, track="voice", volume=1))
        notes.append(f"{at:g} 秒 · {line['speaker']} 对白对齐至分镜，保留完整尾音。")


def _recognized(ffmpeg, media, spans, timeline, sources, notes):
    from little_crew.runtime.film_editor_audio import transcribe

    entries, planned = [], {}
    for span in spans:
        row = span["row"]
        if not span["audio"] or not row["volume"]:
            continue
        source = sources.get(row["source"], {})
        if isinstance(source.get("soundPlan"), dict) and "lines" in source["soundPlan"]:
            if not span["lines"]:
                notes.append(f"「{row['label']}」分镜无对白，保留环境声，不自动加字幕。")
                continue
            planned[row["id"]] = span["lines"]
        entries.append((dict(row, at=span["at"]), media_path(media, row["source"])))
    entries.extend((r, media_path(media, r["source"])) for r in timeline["audio"]
                   if r["track"] == "voice" and r["volume"])
    heard = transcribe(ffmpeg, entries)
    lines = []
    for row, _ in entries:
        expected = planned.get(row["id"])
        for a, b, text in heard.get(row["id"], []):
            if expected:
                def normalized(value):
                    return re.sub(r"[\W_]+", "", value).casefold()
                matched = [line for line in expected if a < line["endSec"] and b > line["startSec"]
                           and normalized(text) and normalized(text) == normalized(line["line"])]
                if len(matched) != 1:
                    notes.append(f"「{row['label']}」转写与分镜时段或台词不一致，未写入该句，请试听。")
                    continue
                a = max(a, matched[0]["startSec"])
                b = min(b, matched[0]["endSec"])
            if b-a >= .05:
                lines.append(dict(startSec=round(row["at"]+a, 3), endSec=round(row["at"]+b, 3), line=text))
    notes.append(f"本机转写匹配 {len(lines)} 段对白，请校对人名和短应声。")
    return lines


def _finish_audio(media, ffmpeg, timeline, spans, sources, opts, notes, work):
    dialogue = []
    for entry in spans:
        row, lines = entry["row"], entry["lines"]
        if not lines:
            continue
        original = [dict(line, startSec=line["startSec"]+row["start"], endSec=line["endSec"]+row["start"]) for line in lines]
        signals = []
        if entry["audio"]:
            check = measure(media, ffmpeg, dict(video=row["source"], seconds=entry["length"], fps=24,
                            soundPlan=dict(mode="native", lines=original)))
            signals = check.get("dialogue") or []
            if len(signals) != len(lines):
                notes.append(f"「{row['label']}」原声检测不完整，请试听。")
        if opts["voice"] == "fill" and entry["native"] and entry["audio"] and entry["autoVoice"]:
            row["volume"] = 1
        for i, line in enumerate(lines):
            sensed = signals[i] if i < len(signals) else {}
            audible = bool(entry["audio"] and row["volume"] and sensed.get("signal", True))
            a, b = (round(line[k]+entry["at"], 4) for k in ("startSec", "endSec"))
            dialogue.append(dict(line, startSec=a, endSec=b, signal=audible, row=row))
            if sensed.get("matched") is False:
                notes.append(f"{a:g} 秒 · 转写未匹配原句，请试听。")
            elif not audible:
                notes.append(f"{a:g} 秒 · 没有可听原声或原声已静音。")
    _voice(timeline, sources, dialogue, opts, notes)
    if opts["captions"] in ("lines", "recognize"):
        lines = dialogue
        if opts["captions"] == "recognize":
            lines = _recognized(ffmpeg, media, spans, timeline, sources, notes)
        for line in lines:
            a, b = line["startSec"], line["endSec"]
            if any(c["start"] < b and c["end"] > a for c in timeline["captions"]):
                continue
            timeline["captions"].append(dict(id=uuid4().hex, start=a, end=b, text=line["line"]))
        timeline["captions"].sort(key=lambda c: c["start"])
        if not lines and opts["captions"] == "lines":
            notes.append("未找到带时间的分镜对白，未推测字幕。")
    windows = [(line["startSec"], line["endSec"]) for line in dialogue]
    windows.extend((cue["start"], cue["end"]) for cue in timeline["captions"])
    mixes = film_editor_mix.envelopes(timeline["audio"], windows, opts["mix"])
    for row in timeline["audio"]:
        if row["id"] in mixes and not row["label"].startswith(("J-cut ·", "L-cut ·", "对白避让 ·")):
            gain = mixes[row["id"]]
            name = film_editor_mix.render(media_path(media, row["source"]), work, row, gain)
            row["source"] = publish_media(media, work / name, ".wav")
            row["label"] = ("对白避让 · " + row["label"])[:240]
            notes.append(f"「{row['label']}」对白区间配乐压低 {gain['db']} dB，句尾渐回。")
    timeline["audio"].extend(_split(media, ffmpeg, work, timeline, spans, opts["split"], notes))


def polish(body, media, cache):
    from little_crew.runtime.editor_backend import require_enabled
    require_enabled()
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise ValueError("精剪预览需要本机 FFmpeg。")
    timeline = deepcopy(body.get("timeline"))
    validate_timeline(timeline)
    if not timeline["clips"]:
        raise ValueError("请先添加视频片段。")
    opts = _options(body.get("options", {}))
    inputs = body.get("sources", [])
    if not isinstance(inputs, list) or len(inputs) > 256 or any(not isinstance(s, dict) for s in inputs):
        raise ValueError("时间线来源无效。")
    sources = {s["source"]: s for s in inputs}
    notes, spans = [], []
    media = media.resolve()
    with TemporaryDirectory(dir=media) as folder:
        work = Path(folder)
        comparison, picks = _analyze(media, cache, ffmpeg, body, timeline, opts, work)
        state = dict(opts=opts, pace=opts["pace"], roles={}, bounds={}, motion={})
        locked = bool(timeline["audio"] or timeline["captions"])
        offset = 0.
        for i, row in enumerate(timeline["clips"]):
            cid, pick = row["id"], picks[row["id"]]
            if comparison[i]["retake"]:
                raise ValueError(f"「{row['label']}」没有可用的同镜素材，请检查黑场或退回意见。")
            source = sources.get(row["source"], {})
            lines = _cues(source, row)
            if pick.get("url") and pick["url"] != row["source"]:
                row["source"] = pick["url"]
                notes.append(f"「{row['label']}」选用同镜版本 {pick['version'][:8]}。")
            state["motion"][cid] = pick["motion"]
            state["bounds"][cid] = pick["bounds"]
            positioned = dict(row, at=offset)
            role = film_editor_story.role(state, positioned, i, len(timeline["clips"]), [])
            action = row.get("cutOnAction") or i > 0 and timeline["clips"][i-1].get("cutOnAction")
            if action:
                role = "action"
            if lines:
                role = "dialogue"
            head, tail, why = film_editor_story.adjust(state, positioned, role, pick["cut"], [])
            audible = bool(row["volume"] and pick["audio"])
            if locked or lines or action or audible:
                head = tail = 0
                why = "保留动作切点" if action else "保留对白和音轨同步" if lines or audible else "已有多轨，保留剪点"
            row.update(start=round(row["start"]+head, 6), end=round(row["end"]-tail, 6))
            if opts["speed"] != 1:
                if not (locked or lines or action or audible):
                    _speed(media, ffmpeg, work, row, opts["speed"])
                    why += f" · {opts['speed']:g} 倍速"
                else:
                    why += " · 锁定原速"
            if opts["transition"] != "keep":
                row["fade"] = bool(not (action or lines or audible) and
                    (opts["transition"] == "fade" or opts["transition"] == "auto" and
                     role in ("establish", "resolve") and pick["motion"] < 3 and row["end"]-row["start"] >= 2))
            notes.append(f"{row['label']} · {film_editor_story.LABELS.get(role,'原节奏')} · {why}")
            span = row["end"] - row["start"]
            spans.append(dict(row=row, duration=span, at=offset, length=pick["length"], audio=pick["audio"],
                              native=(source.get("soundPlan") or {}).get("mode") == "native",
                              autoVoice=body.get("initial") is True, audible=audible, lines=lines))
            offset = round(offset+span, 6)
        _finish_audio(media, ffmpeg, timeline, spans, sources, opts, notes, work)
        validate_timeline(timeline)
        preview = render_timeline(media, ffmpeg, timeline)
    return dict(timeline=timeline, notes=notes, seconds=preview["seconds"], video=preview["video"],
                captions=len(timeline["captions"]), comparison=comparison)
