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
from threading import BoundedSemaphore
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
# Originals are bounded independently of model-specific working copies.
MAX_FRAME_BYTES = 32 * 1024 * 1024
MAX_FRAME_PIXELS = 40_000_000
MAX_VIDEO_IMPORT_BYTES = 256 * 1024 * 1024
MAX_AUDIO_IMPORT_BYTES = 96 * 1024 * 1024
_FRAME_DECODERS = BoundedSemaphore(2)
MAX_IMAGE_REFERENCES = 8
MAX_REFERENCE_VIDEO_BYTES = 24 * 1024 * 1024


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


def upload_source(value: object, directory: Path, limit: int, label: str) -> Path:
    """Only the HTTP reader can supply a Path. JSON clients still provide base64."""
    error = f"{label}不能超过 {limit // 1024**2} MB"
    if isinstance(value, Path):
        source = value
    elif isinstance(value, bytes):
        source = directory / "upload"
        source.write_bytes(value)
    else:
        if not isinstance(value, str) or len(value) > (limit + 2) // 3 * 4:
            raise ValueError(error)
        try:
            data = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError(f"无法读取上传的{label}") from exc
        source = directory / "upload"
        source.write_bytes(data)
    size = source.stat().st_size
    if not size:
        raise ValueError(f"{label}为空，请重新选择文件")
    if size > limit:
        raise ValueError(error)
    return source


def save_reference_audio(root: Path, encoded: object) -> str:
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root) as directory:
        source = upload_source(encoded, Path(directory), MAX_AUDIO_IMPORT_BYTES, "音频")
        try:
            with wave.open(str(source), "rb") as audio:
                frames = audio.getnframes()
                if (not frames or audio.getnchannels() not in (1, 2) or
                        not 8000 <= audio.getframerate() <= 96000):
                    raise ValueError("请选择完整的单声道或双声道 PCM WAV 音频")
                while frames:
                    count = min(65536, frames)
                    if len(audio.readframes(count)) != count * audio.getnchannels() * audio.getsampwidth():
                        raise ValueError("音频文件不完整，请重新选择")
                    frames -= count
        except (EOFError, wave.Error) as exc:
            raise ValueError("请选择可读取的 PCM WAV 音频") from exc
        return publish_media(root, source, ".wav").rsplit("/", 1)[1]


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
        try:
            return media_path(root, frame)
        except ValueError:
            return None
    else:
        return None
    return candidate if candidate.is_file() else None


def save_frame(root: Path, encoded: object) -> str:
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError as exc:
        raise ValueError("上传图片需要安装 Pillow") from exc

    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root) as directory, _FRAME_DECODERS:
        source = upload_source(encoded, Path(directory), MAX_FRAME_BYTES, "图片")
        name = uuid4().hex + ".png"
        output = Path(directory) / name
        try:
            with Image.open(source, formats=("JPEG", "PNG", "WEBP")) as image:
                if image.width * image.height > MAX_FRAME_PIXELS:
                    raise ValueError("图片最多支持 4000 万像素，请缩小尺寸后重试")
                if getattr(image, "is_animated", False):
                    raise ValueError("请使用静态图片，动图请先提取一帧")
                ImageOps.exif_transpose(image, in_place=True)
                alpha = "A" in image.getbands() or "transparency" in image.info
                mode = "RGBA" if alpha else "RGB"
                pixels = image if image.mode == mode else image.convert(mode)
                # Keep the pixel grid and transparency, omit GPS, comments and other metadata.
                pixels.info.clear()
                pixels.save(output, "PNG")
        except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
            raise ValueError("请选择可读取的 JPG、PNG 或 WebP 图片") from exc
        output.replace(root / name)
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
        image.convert("RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB").save(png, "PNG")
        return publish_media(root, png, ".png")


def probe_media(ffmpeg: str, path: Path, *, formats: str) -> tuple[float, bool, bool]:
    """Duration and stream presence only. An audio stream does not prove speech."""
    result = process_runner.run([ffmpeg, "-hide_banner", "-nostdin", "-format_whitelist", formats, "-i", str(path)],
                                capture_output=True, text=True, errors="replace", timeout=12, check=False)
    details = result.stderr
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", details)
    if not match:
        raise ValueError("无法读取剪辑素材时长")
    hours, minutes, seconds = map(float, match.groups())
    return (hours * 3600 + minutes * 60 + seconds,
            bool(re.search(r"Stream .*?: Video:", details)), bool(re.search(r"Stream .*?: Audio:", details)))


def media_path(root: Path, url: str) -> Path:
    name = url.removeprefix("/v1/workflow-media/")
    path = (root / name).resolve()
    if not MEDIA_NAME.fullmatch(name) or not path.is_relative_to(root):
        raise ValueError("工作流媒体文件已不存在")
    if not path.is_file():
        from little_crew.runtime.storage_cleanup import read_media

        path = read_media(root, name)
        if path is None:
            raise ValueError("工作流媒体文件已不存在")
    return path


def ffmpeg_run(ffmpeg: str, args: list[str], *, cwd: Path | None = None) -> None:
    result = process_runner.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args],
                            capture_output=True, timeout=180, check=False, cwd=cwd)
    if result.returncode != 0:
        detail = ""
        if isinstance(result.stderr, bytes) and result.stderr.strip():
            detail = result.stderr.decode("utf-8", "replace").strip().splitlines()[-1][:300]
        raise ValueError("FFmpeg 处理媒体失败，请检查源文件和编码器" + (f"：{detail}" if detail else ""))


def video_tail(root: Path, ffmpeg: str, video: str) -> str | None:
    """Read the last decoded picture, not the nominal final timestamp or a review sample."""
    from hashlib import sha256

    try:
        if not isinstance(video, str) or not VIDEO_ID.fullmatch(video.removeprefix("/v1/workflow-media/")):
            return None
        source = media_path(root.resolve(), video)
        stat = source.stat()
        stamp = f"video-tail/v1:{source.name}:{stat.st_size}:{stat.st_mtime_ns}"
        name = sha256(stamp.encode()).hexdigest()[:32] + ".png"
        target = root / name
        if not target.exists():
            with TemporaryDirectory(dir=root) as folder:
                temp = Path(folder) / "last.png"
                ffmpeg_run(ffmpeg, ["-protocol_whitelist", "file", "-sseof", "-1", "-f", "mov", "-i", str(source),
                                    "-map", "0:V:0", "-an", "-vf", "reverse", "-frames:v", "1", str(temp)])
                if not temp.is_file() or not temp.stat().st_size:
                    return None
                temp.replace(target)
        if target.is_file() and not target.is_symlink() and target.stat().st_size:
            return "/v1/workflow-media/" + name
    except (ValueError, OSError, subprocess.TimeoutExpired):
        # Optional preview failure never changes the outcome of the paid job.
        return None


def render_reference_clip(root: Path, ffmpeg: str, source: Path, seconds: float, fps: int = 24,
                          *, size: tuple[int, int] = (640, 360), keep_audio: bool = False) -> str:
    with TemporaryDirectory(dir=root) as directory:
        output = Path(directory) / "reference.mp4"
        filters = f"{fit_video_frame(size)},fps={fps},tpad=stop_mode=clone:stop_duration={seconds}"
        audio = ["-map", "0:a:0?", "-c:a", "aac"] if keep_audio else ["-an"]
        ffmpeg_run(ffmpeg, ["-protocol_whitelist", "file", "-f", "mov", "-i", str(source), "-map", "0:V:0", *audio,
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


def save_reference_video(root: Path, encoded: object, ffmpeg: str | None, *, motion=None) -> str:
    if not ffmpeg:
        raise ValueError("上传视频需要配置本地 FFmpeg")
    if motion is None:
        # Explicit clip selection belongs to the motion editor. A plain video reference
        # retains its full time range and aspect ratio, without disclosing source audio.
        from little_crew.runtime.edit_timeline import save_timeline_media
        try:
            return save_timeline_media(root, encoded, ffmpeg, kind="video", mute=True)["video"]
        except subprocess.TimeoutExpired as exc:
            raise ValueError("视频处理超时，请缩短原片或在动作参考中选段") from exc
    from little_crew.runtime.motion_reference import cut
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root) as directory:
        source = upload_source(encoded, Path(directory), MAX_VIDEO_IMPORT_BYTES, "视频")
        try:
            clip = cut(source, ffmpeg, motion)
        except subprocess.TimeoutExpired as exc:
            raise ValueError("动作片段处理超时，请缩短原片") from exc
        return publish_media(root, clip, ".mp4").rsplit("/", 1)[1]


def assemble_clips(root: Path, ffmpeg: str, clips: list[dict],
                   music: dict | None, voice: dict | None, music_plan: dict | None = None,
                   *, transition: str = "", color_preset: str = "") -> dict:
    kinds = [str(clip.get("transition") or transition or "cut").strip().lower() for clip in clips[:-1]]
    xfade_kinds = {"fade": "fade", "dissolve": "dissolve", "wipe": "wipeleft"}
    fade_seconds = 0.4
    from little_crew.runtime.shot_sound import edit_clock, mix_sources, voice_placement
    timeline, dialogue = edit_clock(clips, kinds, fade_seconds)
    seconds = timeline[-1]["end"]
    spans = voice_placement(voice, dialogue) if voice else []
    first = clips[0] if clips else {}
    target = (int(first.get("width") or 854), int(first.get("height") or 480))
    grade = str(color_preset or next((clip.get("colorPreset") for clip in clips if clip.get("colorPreset")), "")).strip().lower()
    with TemporaryDirectory(dir=root) as directory:
        output = Path(directory) / "episode.mp4"
        args: list[str] = []
        filters: list[str] = []
        present = []
        for i, clip in enumerate(clips):
            path = media_path(root, clip["video"])
            args.extend(["-i", str(path)])
            present.append(probe_media(ffmpeg, path, formats="mov,mp4,m4a,3gp,3g2,mj2")[2])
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
        audio_inputs = mix_sources(filters, clips, timeline, present, voice, dialogue, fade_seconds)
        tracks = ["source"] if audio_inputs else []
        music_gain = 10 ** (float(music_plan["gainDb"]) / 20) if music_plan else 0.25
        if music:
            tracks.append("music")
            args.extend(["-i", str(media_path(root, music["audio"]))])
            bed = f"[{len(clips)}:a]volume={music_gain},apad"
            if dialogue:
                windows = "+".join(f"between(t,{max(0, b['startSec']-.12):.3f},{b['endSec']+.2:.3f})" for b in dialogue)
                bed += f",volume=0.4:enable='{windows}'"
            filters.append(bed + "[bed]")
            audio_inputs.append("[bed]")
        if voice:
            tracks.append("voice")
            index = len(clips) + int(bool(music))
            args.extend(["-i", str(media_path(root, voice["audio"]))])
            if spans:
                for n, (start, end, at) in enumerate(spans):
                    filters.append(f"[{index}:a]atrim=start={start}:end={end},asetpts=PTS-STARTPTS,"
                                   f"adelay={round(at * 1000)}:all=1[line{n}]")
                    audio_inputs.append(f"[line{n}]")
            else:
                filters.append(f"[{index}:a]apad[voice]")
                audio_inputs.append("[voice]")
        if audio_inputs:
            mix = f"amix=inputs={len(audio_inputs)}:normalize=0," if len(audio_inputs) > 1 else ""
            filters.append("".join(audio_inputs) + mix + "apad,alimiter=limit=0.97:latency=1:level=0[audio]")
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
                "audioTracks": tracks, "dialogue": dialogue}

