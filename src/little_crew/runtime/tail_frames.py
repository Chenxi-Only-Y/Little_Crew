"""尾帧导出（P2，2026-11-24）：**每个镜头导出一张"最后一帧"**。

为什么需要：部分镜头衔接（淡入淡出/叠化/续接）要拿上一镜的结尾画面，
而视频通道只回视频文件、画布只回首帧。把尾帧单独导出成图片，
剪辑/衔接方可以直接取用，不必再自己从视频里截。

## 三条纪律

1 **不复制已有图片**：镜头本身是图片（只出图模式）时，尾帧就是那张图 ——
   记录里直接引用文件名，不复制一份占空间。
2 **失败要能被看见**：没 FFmpeg、视频读不到、截图失败都写进 `skipped`
   并带原因，不静默少几张。
3 **开关默认开**：`tailFrames` 项目参数可关（关掉不写文件，但记录"已关闭"）。

产物（都在 `<workdir>/delivery/` 下，顶层便于 artifacts 列表）：
- `tail_<shotId>.jpg` —— 视频镜头抽出的尾帧；
- `tails.json` —— `{kind:"episode.tails", enabled, count, frames:[…], skipped:[…]}`。
"""
from __future__ import annotations

from little_crew.runtime import process_runner

import json
import subprocess
from pathlib import Path
from typing import Any, Iterable, Mapping

__all__ = ["export_tail_frames", "TAILS_KIND"]

TAILS_KIND = "episode.tails"

_VIDEO_SUFFIXES = (".mp4", ".webm", ".mov", ".mkv")
_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")


def _ffmpeg() -> str:
    try:
        from little_crew.runtime.video import find_ffmpeg

        return find_ffmpeg() or ""
    except Exception:                                       # noqa: BLE001
        return ""


def _shots(manifest: Any) -> list[Mapping[str, Any]]:
    if manifest is None:
        return []
    data = manifest.as_dict() if hasattr(manifest, "as_dict") else manifest
    if not isinstance(data, Mapping):
        return []
    shots = data.get("shots") or ()
    return [s for s in shots if isinstance(s, Mapping)]


def _resolve(workdir: Path, name: str) -> Path | None:
    """按文件名在工作目录里找（manifest 只存文件名，不存绝对路径）。"""
    name = str(name or "").strip()
    if not name:
        return None
    direct = workdir / name
    if direct.is_file():
        return direct
    for hit in workdir.rglob(Path(name).name):
        if hit.is_file():
            return hit
    return None


def _extract(ffmpeg: str, clip: Path, out: Path, duration: float) -> str:
    """抽最后一帧；返回空串表示成功，否则返回失败原因。"""
    attempts: list[list[str]] = [
        [ffmpeg, "-y", "-sseof", "-0.15", "-i", str(clip), "-frames:v", "1", "-q:v", "3", str(out)],
    ]
    seek = max(0.0, float(duration or 0.0) - 0.1)
    if seek > 0:
        attempts.append([ffmpeg, "-y", "-ss", f"{seek:.3f}", "-i", str(clip),
                         "-frames:v", "1", "-q:v", "3", str(out)])
    last = "未知错误"
    for cmd in attempts:
        try:
            proc = process_runner.run(cmd, capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as exc:  # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"
            continue
        if proc.returncode == 0 and out.is_file() and out.stat().st_size > 0:
            return ""
        last = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or ["ffmpeg 失败"]
        last = str(last[0])[:200]
    out.unlink(missing_ok=True)
    return last


def export_tail_frames(workdir: Any, manifest: Any, *, ffmpeg: str | None = None,
                       enabled: bool = True) -> dict[str, Any]:
    """导出本集每个镜头的尾帧；返回写入 `tails.json` 的同一份结构。"""
    root = Path(str(workdir))
    delivery = root / "delivery"
    delivery.mkdir(parents=True, exist_ok=True)
    shots = _shots(manifest)
    payload: dict[str, Any] = {"kind": TAILS_KIND, "enabled": bool(enabled),
                               "count": 0, "frames": [], "skipped": []}
    if not enabled:
        payload["skipped"].append({"shotId": "", "reason": "参数 tailFrames=false，本次不导出"})
        (delivery / "tails.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return payload

    exe = _ffmpeg() if ffmpeg is None else str(ffmpeg)
    for shot in shots:
        sid = str(shot.get("shotId") or shot.get("shot_id") or "")
        if not sid:
            continue
        names = [str(a) for a in (shot.get("artifacts") or ()) if str(a)]
        video = next((n for n in names if n.lower().endswith(_VIDEO_SUFFIXES)), "")
        image = next((n for n in names if n.lower().endswith(_IMAGE_SUFFIXES)), "")
        if image and not video:
            # 只出图模式：尾帧就是那张图，直接引用（不复制）
            payload["frames"].append({"shotId": sid, "file": image, "source": "image",
                                      "seconds": float(shot.get("durationSec") or 0.0)})
            continue
        if not video:
            payload["skipped"].append({"shotId": sid, "reason": "没有视频/图片产物"})
            continue
        clip = _resolve(root, video)
        if clip is None:
            payload["skipped"].append({"shotId": sid, "reason": f"找不到视频文件 {video}"})
            continue
        if not exe:
            payload["skipped"].append({"shotId": sid, "reason": "没有可用的 FFmpeg"})
            continue
        out_name = f"tail_{sid}.jpg"
        why = _extract(exe, clip, delivery / out_name, float(shot.get("durationSec") or 0.0))
        if why:
            payload["skipped"].append({"shotId": sid, "reason": why})
        else:
            payload["frames"].append({"shotId": sid, "file": out_name,
                                      "source": "video",
                                      "seconds": float(shot.get("durationSec") or 0.0)})

    payload["count"] = len(payload["frames"])
    (delivery / "tails.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload

