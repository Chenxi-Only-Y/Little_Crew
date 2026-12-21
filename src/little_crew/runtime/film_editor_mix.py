"""Dialogue-aware music envelopes rendered only in the confirmed project copy."""
from __future__ import annotations

from array import array
from pathlib import Path
import secrets
import shutil
from tempfile import TemporaryDirectory
import wave

from little_crew.runtime.node_workflow_media import ffmpeg_run
from little_crew.runtime.video import find_ffmpeg


def dry_source(source: Path):
    original = source.parent / "dry" / source.name
    if original.resolve() != original:
        raise ValueError("原始配乐目录无效。")
    if not original.exists():
        return source
    if not original.is_file() or original.stat().st_nlink != 1:
        raise ValueError("原始配乐文件无效。")
    return original


def _merge(spans):
    merged = []
    for left, right in sorted(spans):
        if right <= left:
            continue
        if merged and left <= merged[-1][1] + .48:
            merged[-1][1] = max(merged[-1][1], right)
        else:
            merged.append([left, right])
    return merged


def envelopes(audio, dialogue, mode):
    """Convert timeline positions back to each music file's own source time."""
    if mode == "off":
        return {}
    intervals = list(dialogue)
    intervals.extend((r["at"], r["at"] + r["end"] - r["start"]) for r in audio
                     if r["track"] == "voice" and r["volume"])
    merged = _merge(intervals)
    plans = {}
    for row in audio:
        if row["track"] != "music" or not row["volume"]:
            continue
        offset = row["start"] - row["at"]
        spans = [(round(max(row["start"], a + offset), 4), round(min(row["end"], b + offset), 4))
                 for a, b in merged if b + offset > row["start"] and a + offset < row["end"]]
        if spans:
            plans[row["id"]] = dict(spans=spans, db=9 if mode == "soft" else 15)
    return plans


def _curve(spans, db, end):
    # One sample per millisecond. Resample in FFmpeg for a continuous gain signal.
    full = 32767
    quiet = round(full * 10 ** (-db / 20))
    values = array("h", [full]) * (round(end * 1000) + 200)
    for start, stop in spans:
        a, b = round(start * 1000), round(stop * 1000)
        values[a:b] = array("h", [quiet]) * (b - a)
        for t in range(max(0, a - 120), a):
            values[t] = round(quiet + (full - quiet) * (a - t) / 120)
        for t in range(b, min(len(values), b + 360)):
            values[t] = round(quiet + (full - quiet) * (t - b) / 360)
    return values


def render(source, assets, row, plan):
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise ValueError("配乐处理需要 FFmpeg。")
    name = secrets.token_hex(16) + ".wav"
    dry = assets / "dry"
    dry.mkdir(exist_ok=True)
    shutil.copyfile(dry_source(source), dry / name)
    with TemporaryDirectory(dir=assets) as tmp:
        envelope = Path(tmp) / "control.wav"
        with wave.open(str(envelope), "wb") as stream:
            stream.setparams((1, 2, 1000, 0, "NONE", ""))
            stream.writeframes(_curve(plan["spans"], plan["db"], row["end"]).tobytes())
        graph = ("[0:a]aformat=sample_rates=48000:channel_layouts=stereo[bed];"
                 "[1:a]aresample=48000,pan=stereo|c0=c0|c1=c0[gain];"
                 "[bed][gain]amultiply[mix]")
        ffmpeg_run(ffmpeg, ["-protocol_whitelist", "file", "-f", "wav", "-i", str(dry / name),
                            "-f", "wav", "-i", str(envelope), "-filter_complex", graph, "-map", "[mix]",
                            "-t", str(row["end"]), "-c:a", "pcm_s16le", str(assets / name)])
    return name
