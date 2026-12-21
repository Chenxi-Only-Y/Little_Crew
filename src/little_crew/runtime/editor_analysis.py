"""Shared offline shot analysis for the OpenFilm and Jianying adapters."""
import math

from little_crew.runtime.node_workflow_media import ffmpeg_run

_PACE = {"preserve": None, "normal": .6, "brisk": .32}


def _samples(ffmpeg, source, start, seconds, directory):
    from PIL import Image

    count = min(96, max(2, math.ceil(seconds * 12)))
    fps = count / seconds
    filters = (f"fps={fps:.8f},scale=192:108:force_original_aspect_ratio=decrease,"
               "pad=192:108:(ow-iw)/2:(oh-ih)/2,setsar=1")
    ffmpeg_run(ffmpeg, ["-protocol_whitelist", "file", "-f", "mov", "-ss", str(start),
                        "-i", str(source), "-t", str(seconds), "-map", "0:v:0", "-an",
                        "-vf", filters, "-frames:v", str(count), str(directory / "%03d.png")])
    frames = []
    for path in sorted(directory.glob("*.png")):
        with Image.open(path) as image:
            frames.append(image.convert("RGB"))
        path.unlink()
    if len(frames) < max(1, count - 2):
        raise ValueError("片段范围超出可读画面，请检查素材和出入点。")
    return frames


def _black(frame):
    from PIL import ImageStat

    stats = ImageStat.Stat(frame.convert("L"))
    return stats.mean[0] < 7 and stats.stddev[0] < 6


def _edge(frames, step, pace):
    from PIL import ImageChops, ImageStat

    dark = next((i for i, frame in enumerate(frames) if not _black(frame)), len(frames))
    if dark:
        return (round(dark * step, 3), "黑场") if dark * step >= .12 else (0, "")
    if _PACE[pace] is not None:
        for i, frame in enumerate(frames[1:], 1):
            if ImageStat.Stat(ImageChops.difference(frame, frames[0])).mean[0] > 3:
                if i * step > _PACE[pace]:
                    return round(i * step - _PACE[pace], 3), "静止"
                break
    return 0, ""


def _local(frames, seconds, pace):
    if seconds < .6 or len(frames) < 4:
        return 0, 0, "短镜头保留"
    gray = [f.convert("L").resize((64, 36)) for f in frames]
    step = seconds / len(gray)
    # An otherwise still image adjoining black is a hold, not a redundant pause.
    if _black(gray[0]) or _black(gray[-1]):
        pace = "preserve"
    head, left = _edge(gray, step, pace)
    tail, right = _edge(gray[::-1], step, pace)
    if head + tail > seconds * .35 or max(head, tail) > 2:
        return 0, 0, "黑场或静止过长，保留并复核"
    evidence = [f"{side}{kind} {t:g} 秒" for side, kind, t in
                (("开头", left, head), ("结尾", right, tail)) if t]
    return head, tail, "，".join(evidence) or "保留原节奏"
