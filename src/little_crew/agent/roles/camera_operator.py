"""摄影（职位实现）：`shot.image` -> `shot.video`（2026-11-08）。

## 名册声明

```
camera_operator: requires=shot.image  produces=shot.video
```

## 它做什么

```
{shotId: 图片路径} + 每镜时长
  -> video_operator.render（kenburns 静帧缓推 / h3 真运动 / cloud）
  -> shot.video {clips:[{shotId, path, seconds}], backend, ok, failed}
```

**抽成职位的好处**：视频阶段从 `episode.py` 里的一段代码，变成
**有契约、可替换、可审计**的产物 —— 换后端（本地/云端）不改主流程。

## 纪律

- **一镜失败不影响其它**（记录 `failed`，不整体抛）
- **时长必须与镜头表一致**（片段比镜头短 = 后面黑屏）
- `h3` 的单段上限来自模型声明（`capability.max_duration_s`，见 `models/registry.py`），超了如实报，不偷偷截断
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from little_crew.agent.protocol import CallResult
from little_crew.agent.crew_spec import AgentSpec, Department, ExecutionKind, Stage
from little_crew.agent.shot_direction import video_prompt


class CameraOperatorAgent:
    """名册里的 `camera_operator`。"""

    agent_id = "camera_operator"

    def __init__(self, *, render_clip: Callable[..., Any], backend: str = "kenburns", ffmpeg: str = "ffmpeg",
                 size: tuple[int, int] = (768, 1024), fps: int = 24) -> None:
        self.render_clip = render_clip
        self.backend = str(backend or "kenburns")
        self.ffmpeg = str(ffmpeg or "ffmpeg")
        self.size = size
        self.fps = int(fps)
        self.calls = 0

    def __call__(self, *, envelope, runtime=None) -> CallResult:
        self.calls += 1
        p = dict(envelope.payload or {})
        shots = list(p.get("shot.list") or ())
        images = dict(p.get("images") or {})
        out_dir = Path(str(p.get("outDir") or "outputs/_clips"))
        backend = str(p.get("backend") or self.backend)
        if not shots:
            return CallResult.fail("F-INPUT", "摄影未收到镜头表")

        clips: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        for s in shots:
            sid = str(getattr(s, "shot_id", "") or "")
            img = images.get(sid, "")
            secs = float(getattr(s, "duration_sec", 0) or 0)
            if not img or not Path(str(img)).is_file():
                failed.append({"shotId": sid, "error": "没有图片"})
                continue
            out = out_dir / f"{sid}.mp4"
            extra = {}
            if backend == "h3" and hasattr(s, "as_dict"):
                spec = s.as_dict()
                extra["prompt"] = video_prompt(spec.get("description", ""), spec, seconds=secs, native_audio=True)
            r = self.render_clip(img, out, duration=secs, size=self.size,
                          fps=self.fps, backend=backend,
                          ffmpeg=self.ffmpeg, **extra)
            if r.get("ok"):
                clips.append({"shotId": sid, "path": str(out),
                              "seconds": float(r.get("seconds") or secs),
                              "backend": backend})
            else:
                failed.append({"shotId": sid, "error": str(r.get("error") or "")[:120]})

        payload = {
            "kind": "shot.video",
            "backend": backend,
            "clips": clips,
            "failed": failed,
            "clipCount": len(clips),
            "totalSeconds": round(sum(c["seconds"] for c in clips), 2),
            "notDone": ["口型同步", "镜头语言的语义正确性（只保证时长与构图）"],
        }
        return CallResult.success({"shot.video": payload},
                                  evidence=[{"kind": "clips",
                                             "count": len(clips),
                                             "backend": backend}])


SPEC = AgentSpec(
    agent_id="camera_operator",
    crew_title="摄影师",
    crew_title_en="Camera Operator",
    department=Department.CAMERA,
    stage=Stage.RENDER,
    execution=ExecutionKind.VIDEO_GEN,
    capabilities=("shot.video",),
    produces=("shot.video",),
    requires=("shot.image",),
    tools=("qc.tech_check",),
    task_profile="shot.video.identity_locked",
    prompt_template="crew.camera_operator.v1",
    max_reasoning_steps=2,
    real_world_duty="机位与光学执行 + 特殊镜头（手持/航拍/长镜头）；\n"
                    "景别/运镜由分镜师定，默认机位由导演 `cameraDefaults` 给",
    notes=("图生视频。本机 H3 实测 442~518 秒/5 秒片段 —— "
           "**渲染时间是真正的瓶颈**。"),
)

IMPLEMENTATIONS = {"rules": CameraOperatorAgent}
