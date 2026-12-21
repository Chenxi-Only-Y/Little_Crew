"""Non-destructive, multi-track conform for Little Crew's OpenFilm documents."""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import html
import json
import re
import secrets
import threading
from time import monotonic

from little_crew.runtime import film_editor_audio, film_editor_mix, film_editor_story as story
from little_crew.runtime.edit_timeline import EXPORT_SIZES, MIN_SPAN, MAX_SECONDS, _probe, validate_timeline

_cache = OrderedDict()
_lock = threading.Lock()
_OPTIONS = {"order": ("keep", "motion", "model"), "transition": ("keep", "cut", "fade", "auto")}


def _file(folder, src):
    if not isinstance(src, str) or not re.fullmatch(r"assets/(?:[a-f0-9]{32}\.(?:mp4|wav)|captions\.vtt)", src):
        raise ValueError("精剪仅支持小剧组工程内的视频、对白、配乐和字幕。")
    path = folder / src
    if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("素材已移动或指向外部文件。")
    return path


def action_mark(left, right):
    return [left["source"], round(left["end"], 4), right["source"], round(right["start"], 4)]


def _action_marks(folder):
    path = folder / "action-cuts.json"
    if not path.exists():
        return []
    if path.resolve() != path or path.stat().st_nlink != 1 or path.stat().st_size > 32768:
        raise ValueError("无法核对动作切点文件")
    marks = json.loads(path.read_text(encoding="utf8"))
    if not isinstance(marks, list):
        raise ValueError("动作切点文件无效")
    return marks


def _stamp(doc, folder):
    stamps = []
    for track in doc["value"]["tracks"]:
        for clip in track.get("clips", []) + ([track["captions"]] if track.get("captions") else []):
            source = _file(folder, clip.get("src"))
            if source.suffix == ".wav":
                original = film_editor_mix.dry_source(source).stat()
                stamps.append((original.st_size, original.st_mtime_ns, original.st_ino))
            info = source.stat()
            stamps.append((info.st_size, info.st_mtime_ns, info.st_ino))
    return hashlib.sha256(json.dumps([doc["rev"], doc["value"], stamps, _action_marks(folder)], sort_keys=True).encode()).hexdigest()


def _captions(folder, info):
    if info != dict(src="assets/captions.vtt", srclang="zh", label="字幕", kind="captions"):
        raise ValueError("当前字幕样式无法无损迁移，请使用原工程。")
    path = _file(folder, info["src"])
    if path.stat().st_size > 512000:
        raise ValueError("字幕文件过大。")
    blocks = path.read_text("utf-8-sig").strip().split("\n\n")
    if blocks[0] != "WEBVTT":
        raise ValueError("字幕文件格式错误。")

    def seconds(ts):
        h, m, s = ts.split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)

    rows = []
    for block in blocks[1:]:
        match = re.fullmatch(r"(\d\d:\d\d:\d\d\.\d{3}) --> (\d\d:\d\d:\d\d\.\d{3})\n([^\n]+)", block)
        if not match:
            raise ValueError("仅支持小剧组生成的单行 WebVTT 字幕。")
        start, end, text = match.groups()
        rows.append(dict(id=f"cue-{len(rows)}", start=seconds(start), end=seconds(end), text=html.unescape(text)))
    return rows


def _read(doc, snapshot, videos, folder):
    value = doc["value"]
    stage = value.get("stage", {})
    resolution, ratio = next(((preset, k) for preset, sizes in EXPORT_SIZES.items()
                              for k, (w, h) in sizes.items() if stage == {"w": w, "h": h}), (None, None))
    unsupported = "暂不能完整保留这条时间线的效果或布局，请在原工程调整。"
    if not ratio or set(value) != {"stage", "tracks"}:
        raise ValueError(unsupported)
    timeline = dict(ratio=ratio, clips=[], audio=[], captions=[])
    if resolution != "720p":
        timeline["resolution"] = resolution
    by_id = {c["id"]: c for c in snapshot["clips"]}
    cursor = 0
    for clip in videos:
        if abs(clip["at"] - cursor) > .0001:
            raise ValueError("精剪需要连续视频轨，请先处理留白或叠画。")
        cursor = clip["at"] + clip["end"] - clip["start"]
    captions = False
    for track in value["tracks"]:
        if "captions" in track:
            if captions or track.get("clips") or set(track) - {"captions", "clips"}:
                raise ValueError(unsupported)
            timeline["captions"] = _captions(folder, track["captions"])
            captions = True
            continue
        title = track.get("attrs", {}).get("title")
        kind = {"视频": "video", "配乐": "music", "对白": "voice"}.get(title)
        if not kind or set(track) - {"attrs", "clips"} or set(track["attrs"]) != {"title"}:
            raise ValueError(unsupported)
        if kind == "video" and timeline["clips"]:
            raise ValueError(unsupported)
        for item in track.get("clips", []):
            cid = item["id"]
            if (cid not in by_id or not re.fullmatch(("video" if kind == "video" else "audio") + r"-\d+", cid)
                    or set(item) - {"id", "at", "time", "src", "volume", "attrs", "overrides"}
                    or set(item.get("attrs") or {}) - {"title"}):
                raise ValueError(unsupported)
            c = by_id[cid]
            span = c["end"] - c["start"]
            row = dict(id=cid, label=c["label"], source="/v1/workflow-media/" + _file(folder, item["src"]).name,
                       start=c["start"], end=c["end"], volume=c["volume"])
            if kind == "video":
                fade = round(min(.25, span / 3), 3)
                if item.get("overrides") and item["overrides"] != [{"fade": [fade, fade]}]:
                    raise ValueError(unsupported)
                timeline["clips"].append(dict(**row, fade=bool(item.get("overrides"))))
            else:
                if item.get("overrides") or c["at"] >= cursor or (kind == "voice" and c["at"] + span > cursor + .001):
                    raise ValueError("对白越过画面结尾或音轨包含额外效果，请先调整。")
                timeline["audio"].append(dict(**row, track=kind, at=c["at"]))
    if any(row["end"] > cursor + .001 for row in timeline["captions"]):
        raise ValueError("字幕超出视频范围，请先调整。")
    marks = _action_marks(folder)
    for a, b in zip(timeline["clips"], timeline["clips"][1:]):
        if action_mark(a, b) in marks:
            a["cutOnAction"] = True
    validate_timeline(timeline)
    return timeline


def prepare(doc, snapshot, videos, folder, body, ffmpeg):
    opts = body["deep"]
    if (not isinstance(opts, dict) or set(opts) - {"story", "mix"} != {"order", "transition", "beats", "speech"}
            or opts.get("story", "off") not in ("off", "auto", "drive", "hold")
            or opts.get("mix", "off") not in ("off", "soft", "strong")
            or any(opts[k] not in values for k, values in _OPTIONS.items())
            or any(type(opts[k]) is not bool for k in ("beats", "speech"))
            or opts["order"] == "model" and not body.get("model")):
        raise ValueError("请检查精剪选项，叙事重排需要选择视觉模型。")
    stamp = _stamp(doc, folder)
    timeline = _read(doc, snapshot, videos, folder)
    audio = timeline["audio"]
    voices, beats, warnings = [], [], []
    for row in audio:
        path = _file(folder, "assets/" + row["source"].split("/")[-1])
        duration, _, sound = _probe(ffmpeg, path, formats="wav")
        if not sound or row["end"] > duration + .05:
            raise ValueError("请核对音频时长。")
        if row["volume"] and row["track"] == "voice":
            voices.append((row, path))
        if row["volume"] and row["track"] == "music" and opts["beats"]:
            beats.extend(film_editor_audio.onsets(ffmpeg, path, row))
    if opts["beats"] and not beats:
        warnings.append("配乐中未找到清晰重拍，保留原剪点建议。")
    return dict(stamp=stamp, timeline=timeline, voices=voices, beats=sorted(beats), warnings=warnings,
                opts=opts, motion={}, originalAudio=set(), roles={}, bounds={}, pace=body["pace"])


def _span(c):
    return c["end"] - c["start"]


def _speech(state, ffmpeg):
    entries = state["voices"]
    original = state["originalAudio"]
    speech = film_editor_audio.transcribe(ffmpeg, entries) if state["opts"]["speech"] else {}
    cues = []
    for row, _ in entries:
        for start, end, text in speech.get(row["id"], []):
            cues.append(dict(id=f"asr-{len(cues)}", start=round(row["at"] + start, 3),
                             end=round(row["at"] + end, 3), text=text))
    if state["opts"]["speech"] and not cues:
        state["warnings"].append("未识别到清晰对白，不新增字幕。")
    if original:
        state["warnings"].append("带原声的镜头按识别区间保护对白，未识别到对白的有声镜头保持全长。")
    return speech, cues


def _pair_limits(clip, cut, headroom, tailroom):
    """Keep at least a quarter second on either side of a probable internal cut."""
    if not cut or not clip["start"] < cut < clip["end"]:
        return headroom, tailroom
    return min(headroom, max(0, cut - clip["start"] - .25)), min(tailroom, max(0, clip["end"] - cut - .25))


def _protect(videos, protected, speech, original):
    # Reserve dialogue plus a short handle. Every span crossing a cut locks that cut.
    limits = {}
    crossing = False
    for c in videos:
        start, end = c["at"], c["at"] + _span(c)
        head = tail = min(2, .35 * _span(c))
        if c["id"] in original and not speech.get(c["id"]):
            head = tail = 0
        for left, right in protected:
            if right <= start or left >= end:
                continue
            crossing |= left < start - .0001 or right > end + .0001
            head = min(head, max(0, left - start - .08))
            tail = min(tail, max(0, end - right - .08))
        limits[c["id"]] = head, tail
    return limits, crossing


def _shift(t, videos, shifts):
    return shifts[next(c["id"] for c in reversed(videos) if c["at"] <= t + .000001)]


def _conform(timeline, videos, shifts, seconds, cues, warnings):
    captions = timeline["captions"]
    if not captions and cues:
        captions.extend(cues)
    elif cues:
        warnings.append("保留已有字幕，识别文本仅用于保护剪点和核对。")
    for cue in captions:
        delta = _shift(cue["start"], videos, shifts)
        cue.update(start=round(cue["start"] + delta, 6), end=round(cue["end"] + delta, 6))
    captions.sort(key=lambda c: c["start"])
    for row in timeline["audio"]:
        if row["track"] == "voice":
            row["at"] = round(row["at"] + _shift(row["at"], videos, shifts), 6)
        else:
            row["end"] = min(row["end"], round(row["start"] + seconds - row["at"], 6))
            if _span(row) < MIN_SPAN:
                raise ValueError("精剪会移除整段配乐，请先将配乐起点前移。")
    validate_timeline(timeline)


def propose(state, ffmpeg, snapshot, videos, decisions, model, calls):
    timeline, opts, warnings = state["timeline"], state["opts"], state["warnings"]
    speech, cues = _speech(state, ffmpeg)
    protected = [(c["start"], c["end"]) for c in timeline["captions"] + cues]
    protected.extend((r["at"], r["at"] + _span(r)) for r in timeline["audio"] if r["track"] == "voice")
    limits, crossing = _protect(videos, protected, speech, state["originalAudio"])
    locked = set()
    for a, b in zip(timeline["clips"], timeline["clips"][1:]):
        if a.get("cutOnAction"):
            left, right = a["id"], b["id"]
            locked.update((left, right))
            limits[left] = limits[left][0], 0
            limits[right] = 0, limits[right][1]
    order = videos
    if locked:
        warnings.append("保留动作衔接处的原始切点和镜头顺序。")
    elif crossing and opts["order"] != "keep":
        warnings.append("存在跨镜对白或字幕，已锁定镜头顺序，避免断句。")
    elif opts["order"] == "motion":
        order = sorted(videos, key=lambda c: state["motion"][c["id"]])
    elif opts["order"] == "model":
        ranks = {key: n for n, key in enumerate(decisions)}
        order = sorted(videos, key=lambda c: ranks[c["id"]])
    clips = {c["id"]: c for c in timeline["clips"]}
    shifts, items = {}, []
    cursor = hits = 0
    for index, c in enumerate(order):
        cid = c["id"]
        duration = _span(c)
        role = story.role(state, c, index, len(order), protected)
        head, tail, reason = story.adjust(state, c, role, decisions[cid], protected)
        headroom, tailroom = _pair_limits(c, state.get("pairedCuts", {}).get(cid), *limits[cid])
        if head > headroom or tail > tailroom:
            head, tail = min(head, headroom), min(tail, tailroom)
            if (headroom, tailroom) != limits[cid]:
                reason += " · 保留合镜切点两侧的画面"
            else:
                reason += " · 保留动作切点" if cid in locked else " · 已保护对白或字幕"
        head, tail = round(head, 6), round(tail, 6)
        beat = None
        window = story.beat_window(role, opts.get("story", "off"))
        if window and state["beats"] and index + 1 < len(order) and duration >= .6:
            intended = cursor + duration - head - tail
            # Only shorten, never reintroduce stripped black or dialogue.
            eligible = [t for t in state["beats"] if -.00001 <= intended - t <= window
                        and tail + intended - t <= tailroom and head + tail + intended - t <= duration * .35]
            if eligible:
                beat = max(eligible)
                tail = max(0, round(tail + intended - beat, 6))
                hits += 1
        clip = clips[cid]
        shifts[cid] = cursor - c["at"] - head
        clip.update(start=round(c["start"] + head, 6), end=round(c["end"] - tail, 6))
        if opts["transition"] != "keep":
            fade = opts["transition"] == "fade" or (
                opts["transition"] == "auto" and role not in ("dialogue", "action") and _span(clip) >= 2 and state["motion"][cid] < 3
                and min(headroom - head, tailroom - tail) >= .25 and beat is None)
            clip.update(fade=fade and cid not in locked)
        items.append(dict(id=cid, label=c["label"], head=head, tail=tail, reason=reason, at=cursor,
                          fade=clip["fade"], beat=beat, position=videos.index(c) + 1, role=story.LABELS.get(role)))
        cursor = round(cursor + _span(clip), 6)
    timeline["clips"] = [clips[c["id"]] for c in order]
    transcript = [dict(at=round(c["start"] + _shift(c["start"], videos, shifts), 3),
                       text=c["text"]) for c in cues]
    speech_times = [(c["start"] + _shift(c["start"], videos, shifts),
                     c["end"] + _shift(c["start"], videos, shifts)) for c in cues]
    _conform(timeline, videos, shifts, cursor, cues, warnings)
    mode = opts.get("mix", "off")
    state["mix"] = film_editor_mix.envelopes(timeline["audio"], speech_times, mode)
    if mode != "off" and not state["mix"]:
        warnings.append("未找到与配乐重叠的对白。对白在视频原声中时，请开启离线识别。")
    return dict(rev=snapshot["rev"], model=model, calls=calls, items=items, changes=[], undo=[],
                before=round(sum(map(_span, videos)), 3), after=round(cursor, 3), warnings=warnings,
                deep=dict(hits=hits, beats=len(state["beats"]),
                          mix=[dict(label=row["label"], db=state["mix"][row["id"]]["db"],
                                    regions=len(state["mix"][row["id"]]["spans"]))
                               for row in timeline["audio"] if row["id"] in state["mix"]], captions=len(timeline["captions"]),
                          transcript=sorted(transcript, key=lambda row: row["at"]),
                          audio=len(timeline["audio"]), moved=sum(i != c["position"] for i, c in enumerate(items, 1))))


def remember(folder, doc, state):
    if _stamp(doc, folder) != state["stamp"]:
        raise ValueError("分析期间素材发生变化，请重新分析。")
    ticket = secrets.token_hex(16)
    with _lock:
        while len(_cache) >= 32:
            _cache.popitem(last=False)
        _cache[ticket] = monotonic(), folder, state["stamp"], state["timeline"], state.get("mix", {}), state.get("imports", {})
    return ticket


def consume(folder, doc, ticket, *, with_mix=False):
    with _lock:
        item = _cache.get(ticket) if isinstance(ticket, str) else None
        if (not item or monotonic() - item[0] > 1800 or folder != item[1]
                or item[2] != _stamp(doc, folder)):
            raise ValueError("精剪方案过期或素材已变化，请重新分析。")
        del _cache[ticket]
    return (item[3], item[2], item[4], item[5]) if with_mix else (item[3], item[2])


def verify_copy(doc, folder, stamp):
    if _stamp(doc, folder) != stamp:
        raise ValueError("复制期间素材发生变化，请重新分析。")
