"""Local media I/O for the canvas workflow."""

from __future__ import annotations

import base64
import binascii
import io
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4

FRAME_ID = re.compile(r"[a-f0-9]{32}\.png")
MEDIA_TYPES = {".png": "image/png", ".mp4": "video/mp4", ".wav": "audio/wav"}
MEDIA_NAME = re.compile(r"[a-f0-9]{32}\.(png|mp4|wav)")
DEMO_FRAMES = {"demo:a": "shot-01.jpg", "demo:b": "shot-02.jpg"}
MAX_FRAME_BYTES = 6 * 1024 * 1024


def _demo_frames_dir() -> Path:
    """演示帧的落点：**后端自己的样例素材**（仓库根 `assets/demo/`）。

    ⚠️ 0.9.0 之前这里读的是 `frontend/public/demo/` —— 后端伸手去前端目录
    拿文件，是"前后端分离"里最后一条反向依赖。样例素材两端各有一份用途不同的
    副本：前端那份供浏览器展示 demo 卡片，这份供画布执行器当输入帧。
    边界由 `tests/test_architecture.py` 的「前后端边界守卫」强制。
    """
    from little_crew.config import repo_root

    return repo_root() / "assets" / "demo"


def frame_path(root: Path, frame: str) -> Path | None:
    if frame in DEMO_FRAMES:
        candidate = _demo_frames_dir() / DEMO_FRAMES[frame]
    elif FRAME_ID.fullmatch(frame):
        candidate = (root / frame).resolve()
        if not candidate.is_relative_to(root):
            return None
    else:
        return None
    return candidate if candidate.is_file() else None


def save_frame(root: Path, encoded: object) -> str:
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError as exc:
        raise ValueError("上传首帧需要安装 Pillow") from exc

    if not isinstance(encoded, str) or len(encoded) > (MAX_FRAME_BYTES + 2) // 3 * 4:
        raise ValueError("首帧文件须小于 6 MB")
    try:
        data = base64.b64decode(encoded, validate=True)
        if len(data) > MAX_FRAME_BYTES:
            raise ValueError("首帧文件须小于 6 MB")
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as source:
            if source.width * source.height > 16_000_000:
                raise ValueError("首帧最多支持 1600 万像素")
            image = ImageOps.exif_transpose(source).convert("RGB")
    except (binascii.Error, UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("请选择可读取的 JPG、PNG 或 WebP 图片") from exc
    image.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
    root.mkdir(parents=True, exist_ok=True)
    name = uuid4().hex + ".png"
    with (root / name).open("xb") as file:
        image.save(file, "PNG")
    return name


def camera_payload(root: Path, image: Path, seconds: float) -> tuple[dict, str]:
    clip_id = uuid4().hex
    return {
        "shot.list": [SimpleNamespace(shot_id=clip_id, duration_sec=seconds)],
        "images": {clip_id: str(image)},
        "outDir": str(root),
    }, clip_id + ".mp4"


def publish_media(root: Path, path: Path, suffix: str) -> str:
    if suffix not in MEDIA_TYPES or not path.is_file() or not path.stat().st_size:
        raise ValueError("没有可保存的媒体文件")
    name = uuid4().hex + suffix
    temporary = root / (name + ".tmp")
    try:
        shutil.copyfile(path, temporary)
        temporary.replace(root / name)
    finally:
        temporary.unlink(missing_ok=True)
    return f"/v1/workflow-media/{name}"


def publish_image(root: Path, path: Path) -> str:
    from PIL import Image

    with TemporaryDirectory(dir=root) as directory, Image.open(path) as image:
        png = Path(directory) / "image.png"
        image.convert("RGB").save(png, "PNG")
        return publish_media(root, png, ".png")


def media_path(root: Path, url: str) -> Path:
    name = url.removeprefix("/v1/workflow-media/")
    path = (root / name).resolve()
    if not MEDIA_NAME.fullmatch(name) or not path.is_relative_to(root) or not path.is_file():
        raise ValueError("工作流媒体文件已不存在")
    return path


def ffmpeg_run(ffmpeg: str, args: list[str]) -> None:
    result = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args],
                            capture_output=True, timeout=180, check=False)
    if result.returncode != 0:
        raise ValueError("FFmpeg 处理媒体失败，请检查源文件和编码器")


def assemble_clips(root: Path, ffmpeg: str, clips: list[dict],
                   music: dict | None, voice: dict | None, music_plan: dict | None = None,
                   *, transition: str = "") -> dict:
    seconds = round(sum(clip["seconds"] for clip in clips), 3)
    timeline = []
    offset = 0.0
    for clip in clips:
        end = round(offset + clip["seconds"], 3)
        timeline.append({"shotId": clip.get("shotId"), "shotNumber": clip.get("shotNumber"),
                         "sceneId": clip.get("sceneId"), "start": offset, "end": end})
        offset = end
    # 转场（P1，2026-11-24）：cut = 直接拼接；fade = 镜头之间交叉淡入淡出。
    # 用 xfade 串联（每段短 fade 秒），成片时长会缩短 fade×(段数-1)。
    kind = str(transition or "").strip().lower()
    fade = 0.4 if kind in ("fade", "dissolve") and len(clips) >= 2 else 0.0
    with TemporaryDirectory(dir=root) as directory:
        output = Path(directory) / "episode.mp4"
        args: list[str] = []
        filters: list[str] = []
        for i, clip in enumerate(clips):
            args.extend(["-i", str(media_path(root, clip["video"]))])
            filters.append(f"[{i}:v]fps=24,setsar=1,setpts=PTS-STARTPTS[v{i}]")
        if fade:
            durations = [float(clip["seconds"]) for clip in clips]
            merged_seconds = durations[0]
            stream = "[v0]"
            for i in range(1, len(clips)):
                label = "[video]" if i == len(clips) - 1 else f"[x{i}]"
                filters.append(
                    f"{stream}[v{i}]xfade=transition=fade:duration={fade}"
                    f":offset={round(merged_seconds - fade, 3)}{label}")
                merged_seconds = round(merged_seconds + durations[i] - fade, 3)
                stream = label
            seconds = merged_seconds
        else:
            inputs = "".join(f"[v{i}]" for i in range(len(clips)))
            filters.append(f"{inputs}concat=n={len(clips)}:v=1:a=0[video]")
        audio_inputs = []
        music_gain = 10 ** (float(music_plan["gainDb"]) / 20) if music_plan else 0.25
        for audio, gain in ((music, music_gain), (voice, 1)):
            if audio:
                index = len(clips) + len(audio_inputs)
                args.extend(["-i", str(media_path(root, audio["audio"]))])
                filters.append(f"[{index}:a]volume={gain},apad[a{index}]")
                audio_inputs.append(f"[a{index}]")
        if len(audio_inputs) == 2:
            filters.append("".join(audio_inputs) + "amix=inputs=2:normalize=0[audio]")
            audio_inputs = ["[audio]"]
        args.extend(["-filter_complex", ";".join(filters), "-map", "[video]"])
        if audio_inputs:
            args.extend(["-map", audio_inputs[0], "-c:a", "aac"])
        ffmpeg_run(ffmpeg, [*args, "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-movflags", "+faststart", str(output)])
        return {"video": publish_media(root, output, ".mp4"), "fps": 24, "seconds": seconds,
                "clipCount": len(clips), "timeline": timeline,
                "transition": kind or "cut", "fadeSeconds": fade,
                "audioTracks": [key for key, item in (("music", music), ("voice", voice)) if item]}
