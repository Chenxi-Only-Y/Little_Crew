"""Local media I/O for the canvas workflow."""

from __future__ import annotations

from little_crew.runtime import process_runner

import base64
import binascii
import io
import re
import shutil
import subprocess
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, Mapping
from uuid import uuid4

from little_crew.runtime.video_operator import fit_video_frame

FRAME_ID = re.compile(r"[a-f0-9]{32}\.png")
VIDEO_ID = re.compile(r"[a-f0-9]{32}\.mp4")
AUDIO_ID = re.compile(r"[a-f0-9]{32}\.wav")
MEDIA_TYPES = {".png": "image/png", ".mp4": "video/mp4", ".wav": "audio/wav"}
MEDIA_NAME = re.compile(r"[a-f0-9]{32}\.(png|mp4|wav)")
DEMO_FRAMES = {"demo:a": "shot-01.jpg", "demo:b": "shot-02.jpg"}
MAX_FRAME_BYTES = 6 * 1024 * 1024
MAX_IMAGE_REFERENCES = 8
MAX_REFERENCE_VIDEO_BYTES = 24 * 1024 * 1024
MAX_REFERENCE_AUDIO_BYTES = 16 * 1024 * 1024


def reference_ids(node: dict) -> list[str]:
    keys = []
    for key, pattern in (("referenceImage", FRAME_ID), ("referenceVideo", VIDEO_ID), ("referenceAudio", AUDIO_ID)):
        if key in node:
            value = node[key]
            if not isinstance(value, str) or not pattern.fullmatch(value):
                raise ValueError("请从画布上传参考素材")
            keys.append(key)
    if "referenceImages" in node:
        values = node["referenceImages"]
        if (not isinstance(values, list) or not 1 <= len(values) <= MAX_IMAGE_REFERENCES
                or any(not isinstance(value, str) or not FRAME_ID.fullmatch(value) for value in values)
                or len(set(values)) != len(values) or "referenceImage" in node):
            raise ValueError(f"请上传 1–{MAX_IMAGE_REFERENCES} 张不同的参考图")
        keys.append("referenceImages")
    return keys


def uploaded_images(node: dict) -> list[str]:
    return node.get("referenceImages") or ([node["referenceImage"]] if node.get("referenceImage") else [])


def render_references(request: Mapping[str, Any]) -> list[str]:
    uploaded = request.get("referenceImages", [])
    linked = request.get("linkedReferenceImages", [])
    if not isinstance(uploaded, list) or not isinstance(linked, list):
        raise ValueError("参考图连线无效")
    single = request.get("referenceImage")
    refs = ([single] if single is not None else []) + uploaded + linked
    if any(not isinstance(ref, str) or not FRAME_ID.fullmatch(ref) for ref in refs):
        raise ValueError("请从画布上传参考图")
    refs = list(dict.fromkeys(refs))
    if len(refs) > MAX_IMAGE_REFERENCES:
        raise ValueError(f"单次出图最多使用 {MAX_IMAGE_REFERENCES} 张参考图（含连线素材）")
    return refs


def save_reference_audio(root: Path, encoded: object) -> str:
    if not isinstance(encoded, str) or len(encoded) > (MAX_REFERENCE_AUDIO_BYTES + 2) // 3 * 4:
        raise ValueError("音频文件须小于 16 MB")
    try:
        data = base64.b64decode(encoded, validate=True)
        if len(data) > MAX_REFERENCE_AUDIO_BYTES:
            raise ValueError("音频文件须小于 16 MB")
        with wave.open(io.BytesIO(data), "rb") as audio:
            frames = audio.getnframes()
            if (not frames or audio.getnchannels() not in (1, 2) or
                    not 8000 <= audio.getframerate() <= 96000 or
                    len(audio.readframes(frames)) != frames * audio.getnchannels() * audio.getsampwidth()):
                raise ValueError("请选择完整的单声道或双声道 PCM WAV 音频")
    except (binascii.Error, EOFError, wave.Error) as exc:
        raise ValueError("请选择可读取的 PCM WAV 音频") from exc
    root.mkdir(parents=True, exist_ok=True)
    name = uuid4().hex + ".wav"
    with (root / name).open("xb") as file:
        file.write(data)
    return name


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


def ffmpeg_run(ffmpeg: str, args: list[str], *, cwd: Path | None = None) -> None:
    result = process_runner.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args],
                            capture_output=True, timeout=180, check=False, cwd=cwd)
    if result.returncode != 0:
        detail = ""
        if isinstance(result.stderr, bytes):
            detail = result.stderr.decode("utf-8", "replace").strip().splitlines()[-1][:300]
        raise ValueError("FFmpeg 处理媒体失败，请检查源文件和编码器" + (f"：{detail}" if detail else ""))


def render_reference_clip(root: Path, ffmpeg: str, source: Path, seconds: float, fps: int = 24,
                          *, size: tuple[int, int] = (640, 360)) -> str:
    with TemporaryDirectory(dir=root) as directory:
        output = Path(directory) / "reference.mp4"
        filters = f"{fit_video_frame(size)},fps={fps},tpad=stop_mode=clone:stop_duration={seconds}"
        ffmpeg_run(ffmpeg, ["-protocol_whitelist", "file", "-f", "mov", "-i", str(source), "-map", "0:V:0", "-an",
                            "-vf", filters, "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-movflags", "+faststart", str(output)])
        return publish_media(root, output, ".mp4")


def sample_video_frames(root: Path, ffmpeg: str, clip: dict, directory: Path, label: str,
                        positions: tuple[float, ...]) -> tuple[dict[str, str], list[dict]]:
    """Decode stills at relative positions inside a workflow video."""
    frames, issues = {}, []
    for index, position in enumerate(positions):
        stamp = max(0, float(clip.get("seconds") or 0) * position)
        name = f"{label} {stamp:.2f}s"
        frame = directory / f"{label}-{index}.png"
        try:
            source = media_path(root, clip["video"])
            ffmpeg_run(ffmpeg, ["-ss", f"{stamp:.3f}", "-i", str(source), "-map", "0:v:0", "-frames:v", "1", str(frame)])
            if not frame.is_file() or not frame.stat().st_size:
                raise ValueError("没有解码画面")
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
            issues.append({"problem": f"{name} 无法解码", "severity": "blocker"})
        else:
            frames[name] = str(frame)
    return frames, issues


def save_reference_video(root: Path, encoded: object, ffmpeg: str | None) -> str:
    if not ffmpeg:
        raise ValueError("上传视频需要配置本地 FFmpeg")
    if not isinstance(encoded, str) or len(encoded) > (MAX_REFERENCE_VIDEO_BYTES + 2) // 3 * 4:
        raise ValueError("视频文件须小于 24 MB")
    try:
        data = base64.b64decode(encoded, validate=True)
    except binascii.Error as exc:
        raise ValueError("无法读取上传的视频") from exc
    if len(data) > MAX_REFERENCE_VIDEO_BYTES:
        raise ValueError("视频文件须小于 24 MB")
    if not data:
        raise ValueError("请选择 MP4 或 MOV 视频")
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root) as directory:
        source = Path(directory) / "upload.mov"
        source.write_bytes(data)
        try:
            return render_reference_clip(root, ffmpeg, source, 6).rsplit("/", 1)[1]
        except (ValueError, subprocess.TimeoutExpired) as exc:
            raise ValueError("请选择可读取的 MP4 或 MOV 视频") from exc


def assemble_clips(root: Path, ffmpeg: str, clips: list[dict],
                   music: dict | None, voice: dict | None, music_plan: dict | None = None,
                   *, transition: str = "", color_preset: str = "") -> dict:
    kinds = [str(clip.get("transition") or transition or "cut").strip().lower() for clip in clips[:-1]]
    xfade_kinds = {"fade": "fade", "dissolve": "dissolve", "wipe": "wipeleft"}
    fade_seconds = 0.4
    timeline = []
    offset = 0.0
    for index, clip in enumerate(clips):
        start = round(offset, 3)
        end = round(start + float(clip["seconds"]), 3)
        timeline.append({"shotId": clip.get("shotId"), "shotNumber": clip.get("shotNumber"),
                         "sceneId": clip.get("sceneId"), "start": start, "end": end,
                         "transition": kinds[index] if index < len(kinds) else "cut"})
        overlap = fade_seconds if index < len(kinds) and kinds[index] in xfade_kinds else 0.0
        offset = end - overlap
    seconds = round(offset, 3)
    first = clips[0] if clips else {}
    target = (int(first.get("width") or 854), int(first.get("height") or 480))
    grade = str(color_preset or next((clip.get("colorPreset") for clip in clips if clip.get("colorPreset")), "")).strip().lower()
    with TemporaryDirectory(dir=root) as directory:
        output = Path(directory) / "episode.mp4"
        args: list[str] = []
        filters: list[str] = []
        for i, clip in enumerate(clips):
            args.extend(["-i", str(media_path(root, clip["video"]))])
            # 不同视频模型/分辨率生成的片段不能直接 concat/xfade；先统一画幅。
            # 注意：xfade 需要保留帧率元数据，不能在这里加 setpts=PTS-STARTPTS。
            filters.append(f"[{i}:v]{fit_video_frame(target)},fps=24,settb=AVTB[v{i}]")
        if len(clips) == 1:
            filters.append("[v0]null[merged]")
        elif clips:
            stream = "[v0]"
            stream_seconds = float(clips[0]["seconds"])
            for i in range(1, len(clips)):
                kind = kinds[i - 1]
                label = "[merged]" if i == len(clips) - 1 else f"[s{i}]"
                clip_seconds = float(clips[i]["seconds"])
                if kind in xfade_kinds:
                    fade = min(fade_seconds, stream_seconds, clip_seconds)
                    filters.append(
                        f"{stream}[v{i}]xfade=transition={xfade_kinds[kind]}:duration={fade}"
                        f":offset={round(stream_seconds - fade, 3)}{label}")
                    stream_seconds = round(stream_seconds + clip_seconds - fade, 3)
                else:
                    filters.append(f"{stream}[v{i}]concat=n=2:v=1:a=0{label}")
                    stream_seconds = round(stream_seconds + clip_seconds, 3)
                stream = label
        if grade and grade != "neutral":
            from little_crew.runtime.color_lut import write_cube
            write_cube(Path(directory) / "grade.cube", grade)
            filters.append("[merged]lut3d=file=grade.cube:interp=trilinear[video]")
        else:
            filters.append("[merged]null[video]")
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
                            "-movflags", "+faststart", str(output)], cwd=directory)
        return {"video": publish_media(root, output, ".mp4"), "fps": 24, "seconds": seconds,
                "clipCount": len(clips), "timeline": timeline,
                "transition": "mixed" if len(set(kinds)) > 1 else (kinds[0] if kinds else "cut"),
                "transitions": kinds,
                "colorGrade": grade or "none",
                "fadeSeconds": fade_seconds if any(kind in xfade_kinds for kind in kinds) else 0.0,
                "audioTracks": [key for key, item in (("music", music), ("voice", voice)) if item]}

