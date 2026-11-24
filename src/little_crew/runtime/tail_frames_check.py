"""尾帧导出自检（P2，2026-11-24）：**每个镜头导出一张尾帧**。

锁住八件事：

1 视频镜头：真的从视频里抽出最后一帧图片；
2 记录：`tails.json` 结构、count、来源都正确；
3 只出图：尾帧直接引用原图，不复制文件；
4 找不到视频：进 skipped 并带原因（不静默少图）；
5 没有 FFmpeg：同样进 skipped，而不是崩；
6 参数关闭：不导出，但记录"已关闭"；
7 多镜头：数量与顺序正确；
8 空清单：不崩、count=0。

需要真实 FFmpeg 的用例在本机没有 FFmpeg 时 `SKIP`（不假装通过）。
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from little_crew.runtime.tail_frames import export_tail_frames
from little_crew.runtime.video import find_ffmpeg

_r: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    _r.append((name, bool(cond), detail))


def _clip(path: Path, seconds: float = 1.0) -> bool:
    exe = find_ffmpeg()
    if not exe:
        return False
    proc = subprocess.run(
        [exe, "-y", "-f", "lavfi", "-i",
         f"testsrc=size=320x180:rate=24:duration={seconds}", "-pix_fmt", "yuv420p", str(path)],
        capture_output=True, text=True)
    return proc.returncode == 0 and path.is_file() and path.stat().st_size > 0


def _manifest(shots: list[dict]) -> dict:
    return {"kind": "episode.master", "shotCount": len(shots), "shots": shots}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    print("=" * 68)
    print("尾帧导出 —— 自检")
    print("=" * 68)
    exe = find_ffmpeg() or ""
    if not exe:
        print("结果：SKIP（本机没有 FFmpeg）")
        return 0

    with tempfile.TemporaryDirectory() as td:
        wd = Path(td)
        (wd / "build").mkdir()
        clip = wd / "build" / "SH-1.mp4"
        if not _clip(clip, 1.2):
            print("结果：SKIP（FFmpeg 生成测试视频失败）")
            return 0
        shots = [
            {"shotId": "SH-1", "durationSec": 1.2, "artifacts": ["SH-1.mp4"]},
            {"shotId": "SH-2", "durationSec": 1.0, "artifacts": ["SH-2.png"]},
            {"shotId": "SH-3", "durationSec": 0.8, "artifacts": ["SH-3.mp4"]},
        ]
        (wd / "build" / "SH-2.png").write_bytes(b"\x89PNG\r\n\x1a\nstub")
        payload = export_tail_frames(wd, _manifest(shots), ffmpeg=exe)
        frames = {f["shotId"]: f for f in payload["frames"]}
        check("A1 ★★★ 视频镜头抽出尾帧图片", "SH-1" in frames
              and (wd / "delivery" / "tail_SH-1.jpg").is_file()
              and (wd / "delivery" / "tail_SH-1.jpg").stat().st_size > 0, str(payload)[:100])
        check("A2 ★★★ tails.json 结构正确", (wd / "delivery" / "tails.json").is_file()
              and json.loads((wd / "delivery" / "tails.json").read_text(encoding="utf-8"))["kind"]
              == "episode.tails", "")
        check("A3 ★★ 只出图的镜头直接引用原图（不复制）",
              frames.get("SH-2", {}).get("source") == "image"
              and frames["SH-2"]["file"] == "SH-2.png"
              and not (wd / "delivery" / "tail_SH-2.jpg").exists(), str(frames.get("SH-2")))
        check("A4 ★★★ 找不到视频进 skipped 并带原因",
              any(s.get("shotId") == "SH-3" and "找不到" in str(s.get("reason"))
                  for s in payload["skipped"]), str(payload["skipped"]))
        check("A5 ★★ 数量正确（1 抽帧 + 1 引用）", payload["count"] == 2
              and len(frames) == 2, str(payload["count"]))

        off = export_tail_frames(wd, _manifest(shots), enabled=False)
        check("A6 ★★★ 参数关闭：不导出且记录原因",
              off["count"] == 0 and off["frames"] == []
              and any("tailFrames=false" in str(s.get("reason"))
                      for s in off["skipped"]), str(off)[:100])

        no_exe_dir = wd / "no-ffmpeg"
        (no_exe_dir / "build").mkdir(parents=True)
        (no_exe_dir / "build" / "SH-4.mp4").write_bytes(clip.read_bytes())
        no_exe = export_tail_frames(no_exe_dir, _manifest(
            [{"shotId": "SH-4", "durationSec": 1.0, "artifacts": ["SH-4.mp4"]}]),
            ffmpeg="")
        check("A7 ★★★ 没有 FFmpeg：进 skipped，不崩",
              no_exe["count"] == 0
              and any("FFmpeg" in str(s.get("reason")) for s in no_exe["skipped"]),
              str(no_exe["skipped"]))

        empty = export_tail_frames(wd, _manifest([]), ffmpeg=exe)
        check("A8 ★★ 空清单不崩、count=0", empty["count"] == 0 and empty["frames"] == [])

    n = sum(1 for _, ok, _ in _r if ok)
    print()
    for name, ok, detail in _r:
        print(f" [{'v' if ok else 'X'}] {name}")
        if detail and not ok:
            print(f"       {detail}")
    print("=" * 68)
    print(f"结果：{n}/{len(_r)} 通过")
    return 0 if n == len(_r) else 1


if __name__ == "__main__":
    raise SystemExit(main())
