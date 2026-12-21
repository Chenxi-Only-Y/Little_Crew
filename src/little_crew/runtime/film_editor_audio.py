"""Offline edit cues. Decode only managed, bounded media ranges with FFmpeg."""
from __future__ import annotations

from array import array
import json
import math
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import wave

from little_crew.runtime import process_runner
from little_crew.runtime.node_workflow_media import ffmpeg_run


def _extract(ffmpeg, source, clip, target):
    ffmpeg_run(ffmpeg, ["-protocol_whitelist", "file", "-f", "mov" if source.suffix == ".mp4" else "wav",
                        "-ss", str(clip["start"]), "-i", str(source),
                        "-t", str(clip["end"] - clip["start"]), "-map", "0:a:0",
                        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(target)])


def onsets(ffmpeg, source, clip):
    """Energy attacks at 20 ms resolution. Do not assume a constant tempo."""
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "music.wav"
        _extract(ffmpeg, source, clip, path)
        levels = []
        with wave.open(str(path), "rb") as audio:
            while data := audio.readframes(320):
                samples = array("h", data)
                levels.append(math.sqrt(sum(x*x for x in samples) / len(samples)))
    peaks = []
    floor = max(180, max(levels, default=0) * .12)
    for i in range(1, len(levels)):
        recent = levels[max(0, i-7):i]
        if (levels[i] >= floor and levels[i] > 1.65 * sum(recent) / len(recent)
                and levels[i] > levels[i-1] * 1.2 and (not peaks or i - peaks[-1] >= 10)):
            peaks.append(i)
    return [round(clip["at"] + i * .02, 3) for i in peaks]


# A fixed worker in an isolated interpreter keeps optional ASR weights and native
# dependencies out of the desktop bundle. Neither executable nor code comes from HTTP.
_WORKER = """
import json, sys
from faster_whisper import WhisperModel
model = WhisperModel(sys.argv[1], device='cpu', compute_type='int8', local_files_only=True, cpu_threads=4)
output = []
for path in sys.argv[2:]:
    segments, _ = model.transcribe(path, language=None, beam_size=2, vad_filter=True,
                                   condition_on_previous_text=False)
    output.append([[s.start, s.end, s.text.strip()] for s in segments if s.text.strip()])
print(json.dumps(output, ensure_ascii=True))
"""


def _backend():
    explicit = os.environ.get("LITTLE_CREW_ASR_PYTHON")
    paths = [Path(explicit)] if explicit else [Path(d) / ("python.exe" if os.name == "nt" else "python3")
            for d in os.get_exec_path() if d and Path(d).is_absolute()]
    python = next((p for p in paths if p.is_absolute() and p.is_file() and "windowsapps" not in str(p).lower()), None)
    model = os.environ.get("LITTLE_CREW_WHISPER_MODEL")
    hub = Path.home() / ".cache/huggingface/hub"
    candidates = [Path(model)] if model else [p for size in ("small", "medium", "base", "tiny")
                  for p in sorted((hub / ("models--Systran--faster-whisper-" + size) / "snapshots").glob("*"))]
    weights = next((p for p in candidates if p.is_absolute() and all((p / n).is_file() for n in
                    ("model.bin", "config.json", "tokenizer.json"))), None)
    if not python or not weights:
        raise ValueError("未检测到本地 Faster Whisper 模型或 Python，请配置后重试，或关闭对白识别。")
    return python, weights


def transcribe(ffmpeg, entries):
    if not entries:
        return {}
    python, weights = _backend()
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "PATH", "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "WINDIR"}}
    env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
    with TemporaryDirectory() as tmp:
        paths = []
        for idx, (clip, source) in enumerate(entries):
            path = Path(tmp) / f"voice-{idx}.wav"
            _extract(ffmpeg, source, clip, path)
            paths.append(str(path))
        try:
            result = process_runner.run([str(python), "-I", "-B", "-c", _WORKER, str(weights), *paths],
                                        env=env, cwd=tmp, capture_output=True, timeout=600)
            rows = json.loads(result.stdout) if not result.returncode else []
        except (OSError, ValueError, subprocess.TimeoutExpired):
            rows = []
    if not isinstance(rows, list) or len(rows) != len(entries):
        raise ValueError("本机对白识别失败，请检查 Python、faster-whisper 及本地模型。未更改工程。")
    speech = {}
    for (clip, _), segments in zip(entries, rows):
        cues = []
        span = clip["end"] - clip["start"]
        for start, end, text in segments:
            start, end = round(max(0, start), 3), round(min(span, end), 3)
            if end - start >= .05 and text.strip():
                cues.append((start, end, " ".join(text.split())))
        speech[clip["id"]] = cues
    return speech
