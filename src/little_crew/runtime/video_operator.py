"""`camera_operator` 的接口层：**把"一镜"变成一段可播放的 video**（2026-11-06）。

## 为什么先做接口

名册里 `camera_operator` 的产物是 `shot.video`，而我们现在整集是**静帧 + 缓推**，
`shot.video` 根本不存在 —— 这个职位**没有输入可接**。

先定接口的好处：等云视频 API（Seedance 等）接上时，**链路不用改**，
只需在 `render()` 里换一个 backend。

## 现在能跑的后端

| backend | 说明 | 依赖 |
|---|---|---|
| **`kenburns`** | 静帧缓推成 mp4（**就是现在成片的做法，但按镜头切好**） | FFmpeg |
| `cloud` | 预留给云视频 API（Seedance / 可灵 / 即梦） | 待接 |

## 接口约定（换后端必须守住）

1 **输出时长 = 镜头时长**（`durationSec`），误差 < 0.1s
2 **分辨率与静帧一致**（不做二次缩放）
3 **失败要报**：返回 `ok=False` + `error`，不许产出 0 字节文件当成功
4 **产物可哈希**：返回 sha256，进证据链
"""
from __future__ import annotations

from little_crew.runtime import process_runner

import hashlib
import subprocess
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

from little_crew.models.concurrency import local_model_slot

#: 目前可用的后端（顺序即优先）
BACKENDS = ("kenburns", "h3", "cloud")

#: 兼容旧版 H3 地址覆盖。未指定时使用已配置的外置生成服务。
H3_URL_ENV = "LITTLE_CREW_H3_URL"
#: H3 单镜最长秒数的**兜底值**。真实上限以模型注册表 `capability.max_duration_s`
#: 为准（见 `backend_duration_limit`）；12s 在任何分辨率都 OOM 是实测事实。
H3_MAX_SECONDS = 10

#: 视频后端 -> 平台模型目录里的模型 id。单段时长上限由模型自己声明，
#: 不写死在后端代码里（2026-12-06）。
BACKEND_MODELS = {"h3": "minimax-h3"}

#: 云后端需要的环境变量名（留空 = 未配置）
CLOUD_ENV = "LITTLE_CREW_VIDEO_ENDPOINT"


@lru_cache(maxsize=8)
def backend_duration_limit(backend: str) -> float | None:
    """读取后端对应模型声明的单段时长上限（秒）；未声明时返回 None。"""
    model_id = BACKEND_MODELS.get(backend)
    if not model_id:
        return None
    try:
        from little_crew.models.registry import build_default_registry

        spec = build_default_registry(with_custom=False).get(model_id)
    except Exception:                                  # noqa: BLE001
        return None
    if spec is None or spec.capability is None:
        return None
    return spec.capability.max_duration_s


def duration_limit(backend: str) -> float | None:
    """对外：某后端当前的单段时长上限；H3 模型未注册时退回兜底值。"""
    limit = backend_duration_limit(backend)
    if limit is None and backend == "h3":
        return float(H3_MAX_SECONDS)
    return limit


def available_backends() -> list[str]:
    """真正能用的后端。`cloud` 只有在配置了端点时才算可用。"""
    import os

    out = ["kenburns"]
    if _h3_ready():
        out.append("h3")
    if os.environ.get(CLOUD_ENV):
        out.append("cloud")
    return out


def _h3_url() -> str:
    import os
    from little_crew.config import local_gen_endpoint

    return local_gen_endpoint(os.environ.get(H3_URL_ENV, ""))


def _h3_ready(timeout: float = 1.5) -> bool:
    """服务在不在（GET /health）。**不抛异常**。"""
    import json as _json
    import urllib.request

    endpoint = _h3_url()
    if not endpoint:
        return False
    try:
        with urllib.request.urlopen(f"{endpoint}/health", timeout=timeout) as r:
            _json.loads(r.read().decode("utf-8", "replace"))
        return True
    except Exception:                                         # noqa: BLE001
        return False


def frame_filter(duration: float, *, size=(768, 1024), fps: int = 24,
                 zoom_max: float = 1.12, fade: float = 0.12,
                 blur: int = 18, camera_motion: str = "", focus_x: float = 0.5) -> str:
    """**模糊填充**：背景是放大模糊的同图，前景保持原比例居中。

    为什么不直接 crop：源素材 1216×832（宽幅）对 768×1024（竖幅），
    硬裁只留中间 44% 宽度 —— 人脸被放大、构图全丢（2026-11-08 实测截图确认）。
    为什么不留黑边：用户直接指出「黑边」难看。

    模糊填充既填满画幅、又保住构图，是短视频/竖屏的标准做法。
    """
    W, H = int(size[0]), int(size[1])
    frames = max(1, int(round(float(duration) * fps)))
    zoom = f"min(zoom+0.0009,{zoom_max})"
    crop = ""
    if camera_motion:
        progress = f"on/{max(1, frames - 1)}"
        zoom = "1"
        focus = f"{focus_x:.4f}"
        if camera_motion in {"dolly_out", "pull_out", "zoom_out"}:
            zoom = f"1+{zoom_max - 1:.6f}*(1-{progress})"
        elif camera_motion in {"dolly_in", "push_in", "zoom_in", "truck_left", "truck_right", "pan_left", "pan_right"}:
            zoom = f"1+{zoom_max - 1:.6f}*{progress}"
            if camera_motion in {"truck_left", "truck_right", "pan_left", "pan_right"}:
                direction = "-" if camera_motion.endswith("left") else "+"
                focus = f"clip({focus}{direction}0.4*{progress},0,1)"
        crop = f"x='(iw-iw/zoom)*({focus})':y='(ih-ih/zoom)/2':"
    fade_part = ""
    if float(fade) > 0:
        fade_part = (f"fade=t=in:st=0:d={fade},"
                     f"fade=t=out:st={max(0.0, float(duration) - float(fade)):.2f}:d={fade},")
    return (
        f"[0:v]split=2[bga][fga];"
        f"[bga]scale={W}:{H}:force_original_aspect_ratio=increase,"
        f"crop={W}:{H},gblur=sigma={int(blur)}[bg];"
        f"[fga]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];"
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2,"
        f"zoompan=z='{zoom}':{crop}d={frames}:"
        f"s={W}x{H}:fps={fps},"
        f"{fade_part}"
        f"format=yuv420p[v]"
    )



def fit_video_frame(size: tuple[int, int]) -> str:
    width, height = size
    return (f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1")


def render(image, out_path, *, duration: float, size=(768, 1024), fps: int = 24,
           backend: str = "kenburns", ffmpeg: str = "ffmpeg", prompt: str = "",
           h3_steps: int = 8, export_h3: bool = False,
           zoom_max: float = 1.12, timeout: float = 300.0,
           camera_motion: str = "", focus_x: float = 0.5, fade: float = 0.12) -> dict:
    """把一张静帧渲成一段 mp4。返回 `{ok, seconds, bytes, sha256, backend, error}`。"""
    if backend == "h3":
        if export_h3:
            return _export_h3_clip(image, Path(str(out_path)), duration=duration, fps=fps,
                                   size=size, prompt=prompt, steps=h3_steps,
                                   ffmpeg=ffmpeg, timeout=timeout)
        return _render_h3(image, out_path, duration=duration, fps=fps,
                          prompt=prompt, steps=h3_steps, timeout=timeout)
    if backend == "cloud":
        return {"ok": False, "seconds": 0.0, "bytes": 0, "sha256": "",
                "backend": "cloud",
                "error": f"cloud 后端未接入（等视频 API）；配置 {CLOUD_ENV} 后可扩展"}
    if backend != "kenburns":
        return {"ok": False, "seconds": 0.0, "bytes": 0, "sha256": "",
                "backend": str(backend), "error": f"未知后端 {backend!r}"}
    img = Path(str(image))
    if not img.is_file():
        return {"ok": False, "seconds": 0.0, "bytes": 0, "sha256": "",
                "backend": backend, "error": f"静帧不存在：{img.name}"}
    dur = float(duration or 0)
    if dur <= 0:
        return {"ok": False, "seconds": 0.0, "bytes": 0, "sha256": "",
                "backend": backend, "error": "durationSec 必须 > 0"}

    out = Path(str(out_path))
    out.parent.mkdir(parents=True, exist_ok=True)
    W, H = int(size[0]), int(size[1])
    frames = max(1, int(round(dur * fps)))
    # 模糊填充 + 淡入淡出（2026-11-08）：既填满画幅又不裁掉构图。
    # 详见 `frame_filter()` 的注释（crop 会把构图切没、pad 会留黑边）。
    # `fade=0` 供画布片段使用：片段要按 cut 拼接，边缘淡变会在接缝处变成单帧纯黑。
    vf = frame_filter(dur, size=(W, H), fps=fps, zoom_max=zoom_max, camera_motion=camera_motion,
                      focus_x=focus_x, fade=fade)
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
           "-loop", "1", "-i", str(img), "-t", f"{dur:.3f}",
           "-filter_complex", vf, "-map", "[v]",
           "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
           str(out)]
    try:
        p = process_runner.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
    except Exception as e:                                    # noqa: BLE001
        return {"ok": False, "seconds": 0.0, "bytes": 0, "sha256": "",
                "backend": backend, "error": f"{type(e).__name__}: {e}"}
    if p.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
        tail = [x for x in (p.stderr or "").splitlines() if x.strip()]
        return {"ok": False, "seconds": 0.0, "bytes": 0, "sha256": "",
                "backend": backend,
                "error": (tail[-1] if tail else f"exit {p.returncode}")[:200]}
    data = out.read_bytes()
    return {"ok": True, "seconds": _seconds(out, ffmpeg), "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest()[:16],
            "backend": backend, "error": ""}


def render_all(shots, images, out_dir, **kw) -> dict:
    """逐镜出片。`shots`: 有 `shot_id` / `duration_sec` 的对象序列。

    某一镜失败**不中断整批** —— 返回里逐条记，上层决定是"补渲"还是"降级"。
    """
    import tempfile

    out = Path(str(out_dir))
    out.mkdir(parents=True, exist_ok=True)
    clips, failed = [], []
    for i, s in enumerate(shots or ()):
        sid = str(getattr(s, "shot_id", f"shot{i}"))
        dur = float(getattr(s, "duration_sec", 0) or 0)
        img = (images or [])
        src = img[i] if i < len(img) else (img[0] if img else "")
        path = out / f"{sid}.mp4"
        r = render(src, path, duration=dur, **kw)
        row = {"shotId": sid, **r, "path": str(path) if r["ok"] else ""}
        if r["ok"]:
            clips.append(row)
        else:
            failed.append(row)
    total = round(sum(c["seconds"] for c in clips), 2)
    return {"kind": "shot.video", "clips": clips, "failed": failed,
            "totalSeconds": total, "count": len(clips),
            "failureRate": round(len(failed) / len(shots), 3) if shots else 0.0}


def _seconds(path: Path, ffmpeg: str) -> float:
    try:
        p = process_runner.run([ffmpeg, "-hide_banner", "-i", str(path)],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60)
    except Exception:                                         # noqa: BLE001
        return 0.0
    for line in (p.stderr or "").splitlines():
        if "Duration:" in line:
            try:
                h, m, sec = line.split("Duration:")[1].split(",")[0].strip().split(":")
                return round(int(h) * 3600 + int(m) * 60 + float(sec), 3)
            except (IndexError, ValueError):
                return 0.0
    return 0.0


def _export_h3_clip(image, out: Path, *, duration: float, fps: int, size: tuple[int, int],
                    prompt: str, ffmpeg: str, timeout: float, steps: int = 8) -> dict:
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as directory:
        source = Path(directory) / "native.mp4"
        result = _render_h3(image, source, duration=duration, fps=fps, prompt=prompt, steps=steps)
        if not result["ok"]:
            return result
        exported = Path(directory) / "export.mp4"
        filters = f"{fit_video_frame(size)},fps={fps},tpad=stop_mode=clone:stop_duration={duration}"
        try:
            process = process_runner.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                 "-protocol_whitelist", "file", "-f", "mov", "-i", str(source),
                 "-map", "0:V:0", "-map", "0:a:0?", "-vf", filters, "-af", "apad",
                 "-t", str(duration), "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                 "-c:a", "aac", "-movflags", "+faststart", str(exported)],
                capture_output=True, timeout=timeout, check=False,
            )
            if process.returncode or not exported.is_file() or not exported.stat().st_size:
                return _err("H3 产物转为所选分辨率失败")
            exported.replace(out)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return _err(f"H3 产物导出失败：{type(exc).__name__}")
    data = out.read_bytes()
    return {**result, "seconds": _seconds(out, ffmpeg), "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest()[:16]}


def _render_h3(image, out_path, *, duration: float, fps: int = 24,
               prompt: str = "", steps: int = 8, timeout: float = 1800.0) -> dict:
    with local_model_slot():
        return _render_h3_job(image, out_path, duration=duration, fps=fps, prompt=prompt, steps=steps, timeout=timeout)


def _render_h3_job(image, out_path, *, duration: float, fps: int = 24,
               prompt: str = "", steps: int = 8, timeout: float = 1800.0) -> dict:
    """本机 H3 图生视频（**真运动**，不是缓推）。

    为什么值得接：缓推只让「镜头」动，H3 让**人物动**（呼吸、抬手、转头）。

    三条实测约束（来自 local-gen 技能文档，别再试）：
      1 单镜 **≤10 秒**，12s/15s 在任何分辨率都 OOM
      2 尺寸必须是 **32 的倍数**（原生生成固定 480×640）
      3 每步约 54 秒 —— 8 步 ≈ 7 分钟/镜，**不要用在整集**
    """
    import base64
    import json as _json
    import time
    from urllib.parse import urljoin
    import urllib.request
    from pathlib import Path
    from little_crew.agent import cancellation as _canc
    from little_crew import net as _net

    img = Path(str(image))
    if not img.is_file():
        return _err(f"静帧不存在：{img.name}")
    dur = float(duration or 0)
    if dur <= 0:
        return _err("duration 必须 > 0")
    limit = duration_limit("h3")
    if limit is not None and dur > limit:
        return _err(f"H3 单镜最多 {limit:g}s（模型声明上限；实测 12s 必 OOM），收到 {dur}s")
    if not _h3_ready():
        return _err(f"H3 服务不可达（{_h3_url()}）；先启动 local-ai/media 服务")

    body = _json.dumps({
        "prompt": str(prompt or "镜头缓慢推近，人物自然呼吸"),
        "image_base64": base64.b64encode(img.read_bytes()).decode("ascii"),
        "width": 480, "height": 640, "seconds": dur,
        "num_inference_steps": int(steps), "fps": int(fps),
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{_h3_url()}/v1/videos/generations", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        from little_crew import net

        with net.urlopen(req, timeout=120) as r:
            job = _json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:                                    # noqa: BLE001
        return _err(f"提交失败：{type(e).__name__}: {e}")

    jid = str(job.get("id") or job.get("job_id") or "")
    if not jid:
        return _err(f"提交后拿不到任务 id：{str(job)[:120]}")
    deadline = time.time() + timeout
    url = ""
    while time.time() < deadline:
        if _canc.cancelled():
            return _err("H3 任务已被取消")
        time.sleep(min(1.0, max(0.2, deadline - time.time())))
        if _canc.cancelled():
            return _err("H3 任务已被取消")
        # 再分段等待剩余时间，确保 1s 内响应取消
        for _ in range(4):
            if time.time() >= deadline or _canc.cancelled():
                break
            time.sleep(min(1.0, max(0.0, deadline - time.time())))
        if _canc.cancelled():
            return _err("H3 任务已被取消")
        try:
            with _net.urlopen(
                    f"{_h3_url()}/v1/videos/generations/{jid}", timeout=60) as r:
                st = _json.loads(r.read().decode("utf-8", "replace"))
        except Exception:                                     # noqa: BLE001
            continue
        status = str(st.get("status") or "").lower()
        if status in ("succeeded", "success", "done", "completed"):
            data = st.get("data") or st.get("output") or []
            if isinstance(data, dict):
                url = str(data.get("url") or "")
            elif isinstance(data, list) and data:
                first = data[0]
                url = str(first.get("url") if isinstance(first, dict) else first or "")
            url = url or str(st.get("url") or "")
            break
        if status in ("failed", "error", "cancelled"):
            return _err(f"任务失败：{str(st.get('error') or st)[:160]}")
    if not url:
        return _err(f"H3 超时（{timeout:.0f}s）仍有没结果")

    out = Path(str(out_path))
    out.parent.mkdir(parents=True, exist_ok=True)
    full_url = url if url.startswith(("http://", "https://")) else urljoin(_h3_url().rstrip("/") + "/", url)
    try:
        with _net.urlopen(full_url, timeout=300) as r:
            out.write_bytes(r.read())
    except Exception as e:                                    # noqa: BLE001
        return _err(f"下载产物失败：{type(e).__name__}: {e}")
    if not out.is_file() or out.stat().st_size == 0:
        return _err("下载下来是空文件")
    data = out.read_bytes()
    return {"ok": True, "seconds": round(dur, 3), "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest()[:16],
            "backend": "h3", "error": "", "jobId": jid}


def _err(msg: str) -> dict:
    return {"ok": False, "seconds": 0.0, "bytes": 0, "sha256": "",
            "backend": "h3", "error": str(msg)[:220]}

