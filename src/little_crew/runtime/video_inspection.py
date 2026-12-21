"""Clip-clock sampling, local signal evidence and conservative motion review."""
from __future__ import annotations

import os
import re
from array import array
from math import isfinite
from pathlib import Path
from subprocess import TimeoutExpired

from little_crew.runtime import process_runner
from little_crew.runtime.node_workflow_media import media_path

VERSION = "motion-audit/v2"
BLOCKING = {"penetration", "anatomy", "teleport", "identity", "continuity", "story"}
OBSERVATIONS = {"camera", "timing", "expression", "stiffness", "other"}
GUIDE = (
    "核对接触前、接触、承重与离开时的肢体路径，肩肘腕能否连通，座面、椅背缝隙和人物遮挡次序是否稳定。"
    "区分正常遮挡、借位与穿模。核对人物位置、表情反应、机位和关键道具。"
    "每条 finding 增加 kind（penetration 穿插、anatomy 肢体、teleport 跳位、identity 换人、continuity 状态、"
    "story 关键剧情错误、camera 运镜、timing 节奏、expression 表情、stiffness 僵硬、other），"
    "visibility（clear/occluded/unknown），evidenceImages（同镜可对照的视频帧图号数组，含 image），"
    "evidence（两帧实际变化）。跨切点、遮住或看不清用 uncertain，轻微偏差用 minor。"
)


def contract(clip, count):
    parts = (clip.get("motionPlan") or {}).get("segments") or []
    return dict(videoMotion=True, lastFrame=count, endCast=parts[-1]["characters"] if parts else [])


def observed_end(report, spec):
    """Only keep typed, attributed observations about a named person in the final video sample."""
    rows = report.get("observedEnd")
    if not isinstance(rows, list):
        return {}
    out = {}
    for row in rows[:12]:
        if (not isinstance(row, dict) or row.get("visibility") != "clear" or type(row.get("image")) is not int
                or row["image"] != spec.get("lastFrame") or not isinstance(row.get("actor"), str)
                or row["actor"] not in spec.get("endCast", [])):
            continue
        facts = {k: row[k] for k, allowed in (
            ("support", ("seat", "floor", "partner")), ("hand", ("left", "right", "both", "empty")),
            ("side", ("left", "right", "center")), ("expression", ("neutral", "smile", "tense", "eyes_closed")))
            if row.get(k) in allowed}
        if facts:
            out[row["actor"]] = dict(facts, image=row["image"])
    return out


def targets(meta, seconds, fps, positions, cuts=(), peaks=()):
    """Spend the additional images only around physical events, never add a model call."""
    parts = (meta.get("task") or {}).get("segments", [])
    exchanges = [window for p in parts if len(parts) == 2 and (window := p.get("shot", {}).get("recovery"))]
    events = [e for b in meta.get("blocking", []) for e in b["events"]
              if e["kind"] != "exchange" or len(meta["task"]["segments"]) > 1]
    if not (events or peaks or exchanges) or not fps or not seconds or seconds * fps < 10:
        return positions
    last = round(seconds * fps) - 1
    frames = {0, last}
    def put(t):
        if len(frames) < 8:
            frames.add(max(0, min(last, round(t * fps))))
    if len(parts) == 2:
        cut = trusted_cut(cuts, parts[0]["endSec"], seconds) or parts[0]["endSec"]
        put(cut-.12)
        put(cut+.12)
        for key in ("targetSec", "responseSec", "releaseSec"):
            for window in exchanges:
                put(window[key])
    events.sort(key=lambda e: e["kind"] == "screen")
    for peak in peaks:
        put(peak["atSec"])
    if len(peaks) == 1:
        put(peaks[0]["responseSec"])
        put(peaks[0]["afterSec"])
    for part in parts:
        spoken = next((b for b in part["taskBeats"] if b.get("line")), None)
        if spoken:
            put((spoken["startSec"]+spoken["endSec"])/2)
    if peaks:
        put(peaks[-1]["afterSec"])
        for e in events:
            if e["kind"] == "screen":
                put((e["startSec"]+e["endSec"])/2)
    for e in events:
        put((e["startSec"]+e["endSec"])/2)
    for e in events:
        duration = e["endSec"]-e["startSec"]
        put(e["startSec"]+.25*duration)
        put(e["endSec"]-min(.08, duration*.1))
    for p in positions:
        put(p*seconds)
    return tuple(i/(fps*seconds) for i in sorted(frames))


def trusted_cut(cuts, planned, seconds):
    """Only an isolated nearby peak can guide alignment. Never overwrite an authored cut."""
    if type(planned) not in (int, float) or not 0 < planned < seconds or len(cuts) != 1:
        return None
    t = cuts[0]
    return t if abs(t-planned) <= min(.65, .30 * min(planned, seconds-planned)) else None


def _movement(ffmpeg, path, seconds, windows, cuts):
    """Locate local changes, ignoring global brightness jumps and cut transitions."""
    from PIL import Image, ImageChops, ImageStat

    rate, size = 12, (96, 54)
    width = size[0] * size[1]
    raw = _extract(ffmpeg, path, seconds, ["-an", "-vf", "fps=12,scale=96:54,format=gray",
                                           "-f", "rawvideo", "pipe:1"])
    scores, prev = [], None
    for index in range(len(raw)//width):
        cur = Image.frombytes("L", size, raw[index*width:(index+1)*width])
        t = index / rate
        if prev is not None and all(abs(t-c) > .13 for c in cuts):
            delta = ImageChops.difference(prev, cur)
            scores.append((ImageStat.Stat(delta).stddev[0], t))
        prev = cur
    peaks = []
    for kind, a, b in windows:
        # Skip the endpoints: those are already sampled as boundary states.
        margin = (b-a)*.12
        mid = (a+b)/2
        start = max(((v, t) for v, t in scores if a+margin <= t <= mid), default=(0, a+2*margin))
        response = max(((v, t) for v, t in scores if mid+margin <= t <= b-2*margin), default=(0, b-3*margin))
        if max(start[0], response[0]) < 1.5:
            continue
        peaks.append(dict(kind=kind, atSec=round(start[1], 3), responseSec=round(response[1], 3),
                          afterSec=round(b-min(.08, margin), 3)))
    return peaks[:2]


def _extract(ffmpeg, path, seconds, args):
    proc = process_runner.run([ffmpeg, "-v", "error", "-nostdin", "-protocol_whitelist", "file",
                               "-f", "mov", "-i", str(path), "-t", str(seconds), *args],
                              capture_output=True, timeout=25)
    if proc.returncode:
        raise ValueError("本地解码失败")
    return proc.stdout


def _transcribe(model, audio, window):
    def read(samples, offset):
        segments, _ = model.transcribe(samples, language="zh", beam_size=3, temperature=0.,
                                       condition_on_previous_text=False, word_timestamps=True, vad_filter=False)
        return [(float(w.start) + offset, float(w.end) + offset, w.word)
                for seg in segments for w in (seg.words or [])]

    words = read(audio, 0)
    # A quiet lead-in can suppress a short utterance. Never prompt with the expected words
    # or replace existing conflicting speech with a more favorable transcript.
    if words or not window:
        return words
    start, end = window
    left, right = max(0, round((start - .25) * 16000)), min(len(audio), round((end + .25) * 16000))
    if not (0 <= left < right <= len(audio)) or right - left == len(audio):
        return words
    return read(audio[left:right], left / 16000)


def _local_words(directory, pcm, window=None):
    """Optional local recognizer. Never pass a registry identifier or fall back to a download."""
    if not Path(directory).is_absolute() or not all((Path(directory) / name).is_file()
                                                    for name in ("model.bin", "tokenizer.json")):
        raise ValueError("缺少本地语音模型")
    import numpy as np
    from faster_whisper import WhisperModel

    model = WhisperModel(directory, device="cpu", compute_type="int8", cpu_threads=4, local_files_only=True)
    return _transcribe(model, np.asarray(pcm, dtype=np.float32) / 32768., window)


def _check_lines(result, lines, pcm):
    def clean(text):
        return re.sub(r"[\W_]+", "", text).casefold()

    words = None
    if directory := os.environ.get("LITTLE_CREW_ASR_DIR"):
        try:
            window = None
            if len(lines) == 1:
                start, end = lines[0]["startSec"], lines[0]["endSec"]
                if 0 < end - start <= 3 and max(map(abs, pcm[round(start * 16000):round(end * 16000)]), default=0) > 32:
                    window = start, end
            words = _local_words(directory, pcm, window)
        except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError):
            result["notes"].append("本地语音识别不可用，已保留音量检测。")
    spans = []
    for line in lines:
        a, b = line["startSec"], line["endSec"]
        samples = pcm[round(16000*a):round(16000*b)]
        audible = bool(samples and max(map(abs, samples)) > 32)
        entry = dict(startSec=a, endSec=b, signal=audible)
        spans.append(entry)
        if not audible:
            result["notes"].append(f"{a:g}–{b:g} 秒对白区间接近静音，请试听或补配音。")
        elif words is not None:
            heard = "".join(w for start, end, w in words if a <= (start + end) / 2 < b)
            expected = clean(line["line"])
            entry.update(heard=heard[:160], matched=bool(expected and expected in clean(heard)))
            if not entry["matched"]:
                result["notes"].append(f"{a:g}–{b:g} 秒未识别到完整台词，短语气词可能漏识别，请试听。")
    result["dialogue"] = spans
    result["notes"].append("转写仅供参考，请复核说话人和口型。" if words is not None else
                           "音量检测不能确认台词、说话人和口型，请试听核对。")


def measure(root, ffmpeg, clip, windows=()):
    """Bounded local scan. A scene-score peak is only a candidate edit, not a verdict."""
    seconds, fps = clip.get("seconds"), clip.get("fps")
    if not ffmpeg or not clip.get("video") or not all(type(x) in (float, int) and isfinite(x) and 0 < x <= 120
                                                      for x in (seconds, fps)):
        return {}
    sound = clip.get("soundPlan") or {}
    lines = sound.get("lines") if sound.get("mode") == "native" else []
    result = {"version": VERSION, "notes": [], "cuts": []}
    try:
        path = media_path(root.resolve(), clip["video"])
        data = _extract(ffmpeg, path, seconds, ["-an", "-vf",
            "scale=320:-2,select='gte(scene,0.24)',metadata=mode=print:key=lavfi.scene_score:file=-",
            "-f", "null", "-"])
        cuts = [float(t) for t in re.findall(rb"pts_time:([\d.]+)", data)]
        result["cuts"] = [round(t, 3) for t in cuts if 0 < t < seconds][:24]
        planned = clip.get("plannedCutSec")
        if type(planned) in (float, int) and 0 < planned < seconds:
            result["plannedCutSec"] = planned
            if result["cuts"]:
                candidate = min(result["cuts"], key=lambda t: abs(t-planned))
                delta = round((candidate-planned)*fps)
                result.update(candidateSec=candidate, offsetFrames=delta)
                if abs(delta) > 2:
                    result["notes"].append(f"疑似切点在 {candidate:g} 秒，比计划{'早' if delta < 0 else '晚'} {abs(delta)} 帧。")
            else:
                result["notes"].append("未定位到明显硬切，请核对两镜衔接。")
        if windows:
            try:
                result["motionPeaks"] = _movement(ffmpeg, path, seconds, windows, result["cuts"])
            except (OSError, ValueError, TimeoutExpired):
                result["notes"].append("运动采样不可用，沿用分镜时间。")
        if lines:
            pcm = array("h", _extract(ffmpeg, path, seconds, ["-vn", "-ac", "1", "-ar", "16000",
                                                              "-f", "s16le", "pipe:1"]))
            _check_lines(result, lines, pcm)
    except (ValueError, KeyError, OSError, TimeoutExpired):
        result["notes"].append("未能完成本地音画核验，请检查原片与音轨。")
    return result


def classify(report, frames, cuts):
    """Only explicit major defects corroborated by distinct same-take frames can stop delivery."""
    rows = report.get("findings", [])
    raw = report.get("verdict")
    if not rows or raw not in ("reject", "revise"):
        return report
    for row in rows:
        ids = row.pop("evidenceImages", [])
        if not isinstance(ids, list) or not all(type(i) is int and 1 <= i <= len(frames) for i in ids):
            ids = []
        stamps = [s for i, s in enumerate(frames, 1) if i in ids]
        supported = (len(set(stamps)) >= 2 and row.get("sample") in stamps
                     and row.get("visibility") == "clear" and bool(row.get("evidence")))
        if supported:
            times = [float(m[1]) for s in stamps if (m := re.search(r" (\d+(?:\.\d+)?)s$", s))]
            supported = len(times) == len(stamps) and len(set(times)) > 1 and not any(
                min(times) < round(t, 2) <= max(times) for t in cuts)
        row["evidenceFrames"] = stamps
        kind = row.get("kind")
        if row.get("severity") == "uncertain" or row.get("visibility") in ("unknown", "occluded"):
            row["severity"] = "uncertain"
        elif row.get("severity") == "minor" or kind in OBSERVATIONS:
            row["severity"] = "minor"
        elif not (supported and kind in BLOCKING and row.get("severity") == "major"):
            row["severity"] = "uncertain"
    levels = {r["severity"] for r in rows}
    verdict = "reject" if "major" in levels else "unverified" if "uncertain" in levels else "pass"
    return {**report, "reportedVerdict": raw, "verdict": verdict, "motionPolicy": VERSION}


def blocking_issue(clip):
    review = clip.get("visualReview") or {}
    if review.get("motionPolicy") in ("motion-audit/v1", VERSION) and review.get("verdict") == "reject":
        return next((f["problem"] for f in review.get("findings", []) if f.get("severity") == "major"), "")
    return ""
