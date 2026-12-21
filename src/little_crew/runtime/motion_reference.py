"""An explicit reference clip, with source times in milliseconds and one optional sync point."""
from __future__ import annotations

from pathlib import Path


MODES = {
    "action": ("只借动作", "只借人物的重心转移和肢体轨迹，快慢按本镜"),
    "performance": ("动作与节奏", "借人物动作、发力和停顿的相对节奏"),
    "timing": ("只借节奏", "只借快慢与停顿，人物做本镜指定的动作"),
}


def validate(value: object) -> dict:
    if (not isinstance(value, dict) or set(value) - {"mode", "startMs", "endMs", "beatMs"}
            or not isinstance(value.get("mode"), str) or value["mode"] not in MODES):
        raise ValueError("请选择动作参考的取材范围")
    start, end = value.get("startMs"), value.get("endMs")
    if (type(start) is not int or type(end) is not int or not 0 <= start < end <= 86_400_000
            or not 2000 <= end - start <= 15000):
        raise ValueError("动作参考请选择连续的 2–15 秒")
    if "beatMs" in value and (type(value["beatMs"]) is not int or not start <= value["beatMs"] < end):
        raise ValueError("动作落点必须在所选片段内")
    return value


def validate_binding(value, params, video, adopt):
    from little_crew.runtime.canvas_models import REGISTRY_VIDEO

    validate(value)
    if not video or adopt or params.get("videoInput") == "text":
        raise ValueError("动作参考需要视频素材，请使用按素材生成，不能直接作为产物")
    if not str(params.get("videoModel", "")).startswith(REGISTRY_VIDEO):
        raise ValueError("动作参考需要选择支持参考视频的模型")


def cut(source: Path, ffmpeg: str, value: dict) -> Path:
    """Never publish the original, its audio, or frozen padding past the end."""
    from little_crew.runtime.node_workflow_media import ffmpeg_run, MAX_REFERENCE_VIDEO_BYTES

    value = validate(value)
    clip = source.with_name("motion.mp4")
    count = source.with_name("frames.raw")
    duration = (value["endMs"] - value["startMs"]) / 1000
    # A second, tiny output counts the same decoded frames, including for VFR input.
    graph = ("[0:V:0]fps=24,split[clip][check];"
             "[clip]scale=1280:1280:force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1[v];"
             "[check]scale=1:1,format=gray[n]")
    ffmpeg_run(ffmpeg, [
        "-xerror", "-protocol_whitelist", "file", "-f", "mov", "-ss", str(value["startMs"] / 1000),
        "-t", str(duration), "-i", str(source), "-filter_complex", graph,
        "-map", "[v]", "-an", "-map_metadata", "-1", "-map_chapters", "-1",
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(clip),
        "-map", "[n]", "-f", "rawvideo", str(count),
    ])
    # Browser duration can include a short AAC tail. Allow up to two frames of
    # rounding/tail, but never pad or map a sync point into missing footage.
    frames = count.stat().st_size if count.is_file() else 0
    if (not 48 <= frames <= 360 or abs(frames - duration * 24) > 2
            or (value.get("beatMs", value["startMs"]) - value["startMs"]) * 24 >= frames * 1000):
        raise ValueError("动作参考片段不完整，请核对原片长度和入出点")
    if not clip.is_file() or not 0 < clip.stat().st_size <= MAX_REFERENCE_VIDEO_BYTES:
        raise ValueError("动作参考转码失败或超过 24 MB，请缩短片段")
    return clip


def describe(value: dict, seconds: float, beats: list) -> dict:
    """The marker is editorial input, never evidence that a visible hit occurred."""
    label, scope = MODES[value["mode"]]
    start, end = value["startMs"], value["endMs"]
    span = (end - start) / 1000
    info = {"mode": value["mode"], "label": f"视频 1 · {label} · 原片 {start / 1000:g}–{end / 1000:g} 秒",
            "prompt": f"视频 1 {scope}。人物外观、场景、机位与结局以本镜为准。"}
    if "beatMs" in value:
        offset = (value["beatMs"] - start) / 1000
        keys = [b for b in beats if b.get("keyAction") and b.get("action")]
        target = seconds * offset / span
        if len(keys) == 1:
            target = (keys[0]["startSec"] + keys[0]["endSec"]) / 2
        info["targetSec"] = round(target, 3)
        sync = f"片段 {offset:g} 秒落点对应本镜 {info['targetSec']:g} 秒"
        info["label"] += " · " + sync
        info["prompt"] += sync + "。"
    return info
