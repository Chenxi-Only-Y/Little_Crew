"""Replay the four-shot Rain Corridor rehearsal. Local files and FFmpeg only."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from little_crew.runtime.generation_intent import ShotIntent
from little_crew.runtime.node_workflow_media import sample_video_frames
from little_crew.runtime.prompt_compiler import video
from little_crew.runtime.workflow_engines.video import _review_plan


def compile_shot(row):
    return video(ShotIntent(row, 4, ()), row["description"], "doubao-seedance-2.0", duration=4, audio=False)


def replay(study, output, ffmpeg):
    rows = json.loads((study / "main.json").read_text(encoding="utf-8-sig"))["shots"]
    if len(rows) != 4 or any(r["durationSec"] != 4 for r in rows):
        raise ValueError("需要《雨廊》四镜版，每镜四秒")
    output.mkdir(parents=True, exist_ok=False)
    results = []
    with TemporaryDirectory(dir=output) as scratch:
        root = Path(scratch).resolve()
        name = "0" * 32 + ".mp4"
        copyfile(study / "rain.mp4", root / name)
        for index, (row, event) in enumerate(zip(rows, ("chase", "contact", "evade", None))):
            if event:
                row["direction"]["actionIntent"] = event
            before, plain = compile_shot(row)
            if event:
                row["direction"]["beats"][1]["keyAction"] = True
            after, marked = compile_shot(row)
            samples, _ = _review_plan(marked, 4, 24)
            baseline, _ = _review_plan(plain, 4, 24)
            # Map each independent four-second plan into the single rehearsal file.
            frames, issues = sample_video_frames(
                root, ffmpeg, dict(video=name, seconds=16), output, f"shot{index + 1}",
                tuple((index + t) / 4 for t in samples))
            if issues or len(frames) != 5:
                raise RuntimeError(f"第 {index + 1} 镜抽帧失败 {issues}")
            results.append(dict(shot=index + 1, action=event, plainChars=len(before), markedChars=len(after),
                                plainSec=[t * 4 for t in baseline], markedSec=[t * 4 for t in samples],
                                frames={k: Path(v).name for k, v in frames.items()}))
    report = json.dumps(results, ensure_ascii=False, indent=2)
    (output / "report.json").write_text(report, encoding="utf-8")
    print(report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", type=Path, default=Path("outputs/acceptance/skill-preview-05"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    args = parser.parse_args()
    replay(args.study, args.output, args.ffmpeg)
