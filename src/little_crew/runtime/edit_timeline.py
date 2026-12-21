"""Non-destructive episode edits and the matching FFmpeg export."""

from __future__ import annotations

import math
import re
from pathlib import Path
from sys import platform
from tempfile import TemporaryDirectory
from typing import Any

from little_crew.runtime.node_workflow_media import (
    MAX_AUDIO_IMPORT_BYTES, MAX_VIDEO_IMPORT_BYTES, ffmpeg_run, media_path, publish_media, upload_source,
    probe_media as _probe,
)

# Timelines without a preset retain their historical dimensions on re-export.
SIZES = {"16:9": (1280, 720), "9:16": (720, 1280), "1:1": (960, 960)}
EXPORT_SIZES = {"720p": SIZES, **{
    preset: {"16:9": (w, h), "9:16": (h, w), "1:1": (h, h)}
    for preset, w, h in (("1080p", 1920, 1080), ("1440p", 2560, 1440), ("2160p", 3840, 2160))
}}
EXPORT_FPS = (24, 25, 30, 50, 60)


def export_size(timeline: dict) -> tuple[int, int]:
    return EXPORT_SIZES[timeline.get("resolution", "720p")][timeline["ratio"]]


MEDIA_URL = re.compile(r"/v1/workflow-media/[a-f0-9]{32}\.(mp4|wav)")
MAX_SECONDS = 1800
MAX_CLIPS = 256
MAX_AUDIO_CLIPS = 96
MAX_CAPTIONS = 600
MIN_SPAN = 1 / 24


def validate_timeline(value: Any) -> None:
    if (not isinstance(value, dict) or set(value) - {"resolution", "fps"} != {"ratio", "clips", "audio", "captions"}
            or not isinstance(value.get("resolution", "720p"), str) or value.get("resolution", "720p") not in EXPORT_SIZES
            or type(value.get("fps", 24)) is not int or value.get("fps", 24) not in EXPORT_FPS
            or not isinstance(value["ratio"], str) or value["ratio"] not in SIZES):
        raise ValueError("剪辑时间线格式无效")

    def number(raw: Any, minimum: float, maximum: float) -> bool:
        return type(raw) in (int, float) and minimum <= raw <= maximum and math.isfinite(raw)

    ids = set()
    common = {"id", "start", "end"}
    media = {"source", "label", "volume"}
    fields = {"clips": common | media | {"fade"}, "audio": common | media | {"track", "at"}, "captions": common | {"text"}}
    shot_fields = {"shotId", "sceneId", "shotNumber", "cutOnAction"}
    for track, required in fields.items():
        rows = value[track]
        if not isinstance(rows, list) or len(rows) > {"clips": MAX_CLIPS, "audio": MAX_AUDIO_CLIPS, "captions": MAX_CAPTIONS}[track]:
            raise ValueError("时间线片段过多，请分集处理")
        for row in rows:
            if not isinstance(row, dict) or not required <= row.keys() or row.keys() - required - (shot_fields if track == "clips" else set()):
                raise ValueError("剪辑片段字段无效")
            key = row["id"]
            if not isinstance(key, str) or not re.fullmatch(r"[\w-]{1,100}", key) or key in ids:
                raise ValueError("剪辑片段标识无效或重复")
            ids.add(key)
            if (not number(row["start"], 0, MAX_SECONDS) or not number(row["end"], 0, MAX_SECONDS)
                    or row["end"] - row["start"] < MIN_SPAN - 1e-6):
                raise ValueError("时间线片段至少需要一帧，时间须在 30 分钟内")
            if track == "captions":
                if not isinstance(row["text"], str) or not row["text"].strip() or len(row["text"]) > 300:
                    raise ValueError("字幕须包含 1–300 字")
                continue
            source = row["source"]
            suffix = ".mp4" if track == "clips" else ".wav"
            if not isinstance(source, str) or not MEDIA_URL.fullmatch(source) or not source.endswith(suffix):
                raise ValueError("请从工作台选用有效的剪辑素材")
            if not isinstance(row["label"], str) or not 1 <= len(row["label"]) <= 240 or not number(row["volume"], 0, 1):
                raise ValueError("片段名称或音量无效")
            if track == "audio":
                if row["track"] not in ("voice", "music") or not number(row["at"], 0, MAX_SECONDS):
                    raise ValueError("音轨或起点无效")
                continue
            if type(row.get("cutOnAction", False)) is not bool:
                raise ValueError("动作切点设置无效")
            if type(row["fade"]) is not bool:
                raise ValueError("淡入淡出设置无效")
            if any(not isinstance(row[key], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", row[key])
                   for key in ("shotId", "sceneId") if key in row):
                raise ValueError("剪辑镜头标识无效")
            if "shotNumber" in row and (type(row["shotNumber"]) is not int or not 1 <= row["shotNumber"] <= 999):
                raise ValueError("剪辑镜头序号无效")
    if sum(row["end"] - row["start"] for row in value["clips"]) > MAX_SECONDS + 1e-6:
        raise ValueError("剪辑台单次剪辑最多 30 分钟")


def save_timeline_media(root: Path, encoded: object, ffmpeg: str | None, *, kind: str, mute: bool = False) -> dict:
    if not ffmpeg:
        raise ValueError("导入剪辑素材需要本地 FFmpeg")
    video = kind == "video"
    limit = MAX_VIDEO_IMPORT_BYTES if video else MAX_AUDIO_IMPORT_BYTES
    formats = "mov,mp4,m4a,3gp,3g2,mj2" if video else "wav,mp3,mov,mp4,m4a,3gp,3g2,mj2,aac,flac,ogg"
    suffix = ".mp4" if video else ".wav"
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root) as directory:
        source = upload_source(encoded, Path(directory), limit, "视频" if video else "音频")
        seconds, has_video, has_audio = _probe(ffmpeg, source, formats=formats)
        if not MIN_SPAN <= seconds <= MAX_SECONDS or not (has_video if video else has_audio):
            raise ValueError("素材轨道无效或时长超过 30 分钟")
        destination = Path(directory) / ("normalized" + suffix)
        audio_mapping = ["-an"] if mute else ["-map", "0:a:0?", "-c:a", "aac"]
        options = ["-map", "0:V:0", *audio_mapping, "-c:v", "libx264", "-preset", "veryfast", "-threads", "2",
                   "-vf", "scale=min(iw\\,4096):min(ih\\,4096):force_original_aspect_ratio=decrease:force_divisible_by=2,format=yuv420p",
                   "-map_metadata", "-1", "-movflags", "+faststart"] if video else ["-map", "0:a:0", "-vn", "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2"]
        ffmpeg_run(ffmpeg, ["-protocol_whitelist", "file", "-format_whitelist", formats, "-i", str(source), *options, str(destination)])
        return {kind: publish_media(root, destination, suffix).rsplit("/", 1)[1], "seconds": seconds}


def _ass_time(value: float) -> str:
    whole, fraction = divmod(round(value * 100), 100)
    minutes, seconds = divmod(whole, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{fraction:02d}"


def _subtitles(path: Path, captions: list[dict], size: tuple[int, int], duration: float) -> None:
    width, height = size
    font = "Microsoft YaHei" if platform == "win32" else "Noto Sans CJK SC"
    content = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Subtitle,{font},{round(height * .048)},&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,0,0,0,0,100,100,0,0,1,2,1,2,48,48,{round(height * .08)},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    for row in captions:
        if row["start"] >= duration:
            continue
        text = row["text"].replace("\\", "＼").replace("{", "｛").replace("}", "｝").replace("\r", "").replace("\n", r"\N")
        content += f"Dialogue: 0,{_ass_time(row['start'])},{_ass_time(min(duration, row['end']))},Subtitle,,0,0,0,,{text}\n"
    path.write_text(content, encoding="utf-8")


def render_timeline(root: Path, ffmpeg: str, value: dict) -> dict:
    validate_timeline(value)
    if not value["clips"]:
        raise ValueError("请先向剪辑台的视频轨添加片段")
    timeline = []
    seconds = 0.0
    sizes = export_size(value)
    fps = value.get("fps", 24)
    width, height = sizes
    geometry = (f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps},format=yuv420p")
    probes = {}

    def check(row, *, video):
        path = media_path(root, row["source"])
        if path not in probes:
            probes[path] = _probe(ffmpeg, path, formats="mov,mp4,m4a,3gp,3g2,mj2" if video else "wav")
        length, has_video, has_audio = probes[path]
        if not (has_video if video else has_audio) or row["end"] > length + .08:
            raise ValueError(f"「{row['label']}」的剪辑出点超过素材有效时长")
        return path, has_audio

    with TemporaryDirectory(dir=root) as work:
        directory = Path(work)
        manifest = []
        for index, row in enumerate(value["clips"]):
            source, has_audio = check(row, video=True)
            duration = round(row["end"] - row["start"], 6)
            # Keep an exact zero-based clock through concatenation. AAC priming in each
            # intermediate file can otherwise push the first picture forward a frame.
            name = f"clip-{index:03}.mov"
            visual = geometry
            audio = f"aresample=48000,aformat=channel_layouts=stereo,volume={row['volume']},apad,atrim=duration={duration}"
            if row["fade"]:
                fade = round(min(.25, duration / 3), 6)
                tail = round(duration - fade, 6)
                visual += f",fade=t=in:d={fade},fade=t=out:st={tail}:d={fade}"
                audio += f",afade=t=in:d={fade},afade=t=out:st={tail}:d={fade}"
            silence = [] if has_audio else ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
            ffmpeg_run(ffmpeg, ["-ss", str(row["start"]), "-i", str(source), *silence, "-map", "0:v:0",
                              "-map", "0:a:0" if has_audio else "1:a:0", "-t", str(duration), "-vf", visual, "-af", audio,
                              "-c:v", "libx264", "-preset", "veryfast", "-threads", "2", "-c:a", "pcm_s16le", str(directory / name)])
            manifest.extend((f"file '{name}'", f"duration {duration}"))
            end = round(seconds + duration, 6)
            timeline.append({**{key: row[key] for key in ("shotId", "shotNumber", "sceneId") if key in row},
                             "start": seconds, "end": end, "sourceIn": row["start"], "sourceOut": row["end"]})
            seconds = end
        (directory / "clips.ffconcat").write_text("\n".join(manifest) + "\n", encoding="ascii")
        args = ["-f", "concat", "-safe", "1", "-i", "clips.ffconcat"]
        filters = []
        audio_tracks = set()
        audible = [row for row in value["audio"] if row["at"] < seconds]
        for index, row in enumerate(audible, start=1):
            source, _ = check(row, video=False)
            args.extend(["-i", str(source)])
            offset = round(row["at"] * 1000)
            filters.append(f"[{index}:a]atrim=start={row['start']}:end={row['end']},asetpts=PTS-STARTPTS,"
                           f"aresample=48000,aformat=channel_layouts=stereo,volume={row['volume']},adelay={offset}:all=1[a{index}]")
            audio_tracks.add(row["track"])
        if audible:
            filters.append("[0:a]" + "".join(f"[a{index}]" for index in range(1, len(audible) + 1))
                           + f"amix=inputs={len(audible) + 1}:duration=first:normalize=0,alimiter=limit=0.95:latency=1[mix]")
            args.extend(["-filter_complex", ";".join(filters), "-map", "0:v:0", "-map", "[mix]"])
        else:
            args.extend(["-map", "0:v:0", "-map", "0:a:0"])
        if value["captions"]:
            _subtitles(directory / "timeline.ass", value["captions"], sizes, seconds)
            args.extend(["-vf", "setpts=PTS-STARTPTS,ass=timeline.ass", "-c:v", "libx264", "-preset", "veryfast", "-threads", "2"])
        else:
            args.extend(["-c:v", "copy"])
        output = directory / "episode.mp4"
        ffmpeg_run(ffmpeg, [*args, "-t", str(seconds), "-c:a", "aac", "-movflags", "+faststart", str(output)], cwd=directory)
        return {"video": publish_media(root, output, ".mp4"), "fps": fps, "seconds": seconds, "width": width, "height": height,
                "clipCount": len(timeline), "timeline": timeline, "ratio": value["ratio"],
                "audioTracks": ["source", *sorted(audio_tracks)]}

