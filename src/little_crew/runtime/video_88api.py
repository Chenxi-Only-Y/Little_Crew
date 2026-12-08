"""88API video submission, temporary reference uploads and local output."""
from __future__ import annotations

import base64
import hashlib
import json
from math import ceil
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Lock
import time
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from little_crew import net
from little_crew.agent.cancellation import cancelled
from little_crew.runtime.node_workflow_media import ffmpeg_run, publish_media
from little_crew.runtime.video_operator import fit_video_frame

ASSET_HOST = "assets.88api.ai"
TEXT, IMAGE, VIDEO = "video.t2v", "video.i2v", "video.r2v"
_ALL_MODES = (TEXT, IMAGE, VIDEO)
# Supported native requests. Canvas export is scaled independently afterwards.
PROFILES = {
    "doubao-seedance-2.0": (15, ("480p", "720p", "1080p", "4k"), _ALL_MODES),
    "doubao-seedance-2.0-fast": (15, ("480p", "720p"), _ALL_MODES),
    "doubao-seedance-2.0-mini": (15, ("480p", "720p"), _ALL_MODES),
    "doubao-seedance-2.5": (30, ("480p", "720p", "1080p", "4k"), _ALL_MODES),
    "magi-2": (30, ("1080p",), _ALL_MODES),
    "minimax-h3": (15, ("768p", "1080p", "2k"), (TEXT, IMAGE)),
}
_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
         ".mp4": "video/mp4", ".mov": "video/quicktime"}
_MAX_UPLOAD = 50_000_000
_MAX_DOWNLOAD = 250_000_000
_SUBMISSION_LOCKS = tuple(Lock() for _ in range(32))
_TASK_ID = re.compile(r"[a-zA-Z0-9_-]{1,160}")

#: 88api 的 `assets.88api.ai`（Cloudflare 前置）会对 **Python-urllib 的默认 UA**
#: 直接返回 403，响应体是 HTML 的 `error code: 1010`。实测同一 URL 只把 UA 换成
#: 常见浏览器 UA 就恢复：参考图 PUT 从 403 变 201、成片 GET 从 403 变 206。
#: 本项目的真实故障（交接记录里的「参考图预上传 403」「成片下载 403」）就是它，
#: 与账号/下载权限无关。统一在 `_open` 补默认 UA，API 与资产请求都覆盖。
_BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


class _TaskFailed(ValueError):
    pass


def validate_inputs(title: str, modes: list[str], *, has_images: bool, has_video: bool) -> None:
    required = {mode for mode, present in ((IMAGE, has_images), (VIDEO, has_video)) if present} or {TEXT}
    if not required <= set(modes):
        purpose = "图片和视频混合参考" if has_images and has_video else "当前素材对应的视频模式"
        raise ValueError(f"{title} 不支持{purpose}")


def _check_cancelled() -> None:
    if cancelled():
        from little_crew.runtime.process_runner import ProcessCancelled
        raise ProcessCancelled("运行已停止")


def _asset_url(url: object) -> str:
    if isinstance(url, str) and len(url) <= 8192 and not any(char.isspace() or char == "\\" for char in url):
        parsed = urlsplit(url)
        if parsed.scheme == "https" and parsed.netloc == ASSET_HOST and parsed.path.startswith("/media/"):
            return url
    raise ValueError("88api 返回了未受支持的媒体地址")


def _download_url(url: object) -> str:
    """88api 的产物会落在供应商的对象存储（火山 TOS 签名地址），不限于 assets 域名。"""
    try:
        return _asset_url(url)
    except ValueError:
        pass
    if isinstance(url, str) and len(url) <= 8192 and not any(char.isspace() or char == "\\" for char in url):
        parsed = urlsplit(url)
        if (parsed.scheme == "https" and parsed.netloc.endswith(".volces.com")
                and parsed.path.lower().endswith((".mp4", ".mov", ".m4v"))):
            return url
    raise ValueError("88api 返回了未受支持的媒体地址")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open(request: Request, timeout: int):
    if not request.get_header("User-agent"):
        request.add_unredirected_header("User-Agent", _BROWSER_UA)
    return build_opener(_NoRedirect(), HTTPSHandler(context=net.ssl_context())).open(request, timeout=timeout)


def _http_failure(stage: str, error: HTTPError, *secrets: str) -> ValueError:
    detail = ""
    try:
        with error:
            payload = json.loads(error.read(16 * 1024))
        if isinstance(payload, dict):
            info = payload.get("error")
            detail = info.get("message", "") if isinstance(info, dict) else payload.get("message") or info
    except (OSError, ValueError):
        pass
    message = f"88api {stage}失败（HTTP {error.code}）"
    if isinstance(detail, str) and detail.strip():
        for secret in filter(None, secrets):
            detail = detail.replace(secret, "[已隐藏]")
        detail = re.sub(r"(?i)https?://[^\s\"'<>]+|\bBearer\s+\S+|\bsk-[A-Za-z0-9_-]+", "[已隐藏]", detail)
        message += "。" + " ".join(detail.split())[:190]
    elif error.code == 403:
        message += "。服务端拒绝请求，请在 88api 使用日志查看原因。"
    headers = error.headers or {}
    request_id = headers.get("x-request-id") or headers.get("x-new-api-request-id")
    if request_id and _TASK_ID.fullmatch(request_id) and request_id not in message and request_id not in secrets:
        message += f"（请求编号 {request_id[:64]}）"
    return ValueError(message)


def _json_request(origin: str, path: str, key: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = Request(origin + path, data=data, headers={"Content-Type": "application/json", "Accept": "application/json"})
    request.add_unredirected_header("Authorization", "Bearer " + key)
    with _open(request, 90) as response:
        result = json.loads(response.read(1024 * 1024))
    if not isinstance(result, dict):
        raise ValueError("88api 返回了无效的任务响应")
    return result


def _upload(origin: str, key: str, path: Path) -> str:
    mime = _MIME.get(path.suffix.lower())
    size = path.stat().st_size
    if not mime or not 0 < size <= _MAX_UPLOAD:
        raise ValueError("88api 参考素材需为支持的图片或视频格式，单个文件不超过 50 MB")
    with path.open("rb") as source:
        digest = base64.urlsafe_b64encode(hashlib.file_digest(source, "sha256").digest()).decode().rstrip("=")
        try:
            ticket = _json_request(origin, "/v1/media/uploads", key, {"size": size, "mime_type": mime, "sha256": digest})
        except HTTPError as error:
            raise _http_failure("申请参考素材上传凭证", error, key) from error
        raw_headers = ticket.get("headers")
        if not isinstance(raw_headers, dict):
            raise ValueError("88api 返回了无效的上传凭证")
        headers = {str(k).lower(): v for k, v in raw_headers.items()}
        token = headers.get("x-media-upload-token")
        if ticket.get("method") != "PUT" or headers.get("content-type") != mime or not isinstance(token, str) or not token:
            raise ValueError("88api 返回了无效的上传凭证")
        source.seek(0)
        request = Request(_asset_url(ticket.get("upload_url")), data=source, method="PUT", headers={
            "Content-Type": mime, "Content-Length": str(size), "X-Media-Upload-Token": token,
        })
        try:
            with _open(request, 120) as response:
                result = json.loads(response.read(1024 * 1024))
        except HTTPError as error:
            raise _http_failure("上传参考素材", error, key, token) from error
    if not isinstance(result, dict):
        raise ValueError("88api 返回了无效的上传结果")
    return _asset_url(result.get("url") or ticket.get("url"))


def _resolution_tier(short_edge: int) -> str:
    if short_edge <= 0:
        raise ValueError(f"分辨率边长无效: {short_edge}")
    exact = {480: "480p", 720: "720p", 1080: "1080p", 2160: "4k"}
    if short_edge in exact:
        return exact[short_edge]
    if short_edge <= 540:
        return "480p"
    if short_edge <= 860:
        return "720p"
    if short_edge <= 1440:
        return "1080p"
    return "4k"


def _request_body(model: str, prompt: str, seconds: float, height: int | tuple[int, int], *, image_count: int) -> dict:
    maximum, resolutions, _ = PROFILES[model]
    duration = max(4, ceil(seconds))
    if duration > maximum:
        raise ValueError(f"{model} 单镜最多 {maximum} 秒，请在镜头表拆分后再运行")
    short_edge = min(int(height[0]), int(height[1])) if isinstance(height, (tuple, list)) else int(height)
    resolution = _resolution_tier(short_edge)
    if model == "minimax-h3":
        resolution = "768p" if image_count == 1 or image_count > 6 or short_edge < 1080 else "1080p" if short_edge == 1080 else "2k"
    elif resolution not in resolutions:
        resolution = resolutions[-1]
    return {"model": model, "prompt": prompt, "duration": duration, "ratio": "16:9", "resolution": resolution}


def _poll(origin: str, key: str, task_id: str) -> str:
    deadline = time.monotonic() + 3600
    _check_cancelled()
    time.sleep(4)
    while time.monotonic() < deadline:
        _check_cancelled()
        try:
            result = _json_request(origin, "/v1/videos/" + quote(task_id, safe=""), key)
        except HTTPError as error:
            if error.code != 429 and error.code < 500:
                raise _http_failure(f"查询视频任务 {task_id}", error, key) from error
            error.close()
        except OSError:
            pass
        else:
            status = str(result.get("status") or "").lower()
            if status == "completed":
                return _download_url(result.get("url") or result.get("video_url") or result.get("result_url"))
            if status in {"failed", "cancelled", "canceled", "expired"}:
                raise _TaskFailed(f"88api 视频任务 {task_id} 未完成（{status}）")
        time.sleep(15)
    raise ValueError(f"88api 任务 {task_id} 已提交但等待超时，请在供应商查询原任务状态")


def _download(url: str, path: Path) -> None:
    parsed = urlsplit(_download_url(url))
    request = Request(parsed.geturl())
    _check_cancelled()
    with _open(request, 120) as response, path.open("wb") as destination:
        size = 0
        while data := response.read(1024 * 1024):
            _check_cancelled()
            size += len(data)
            if size > _MAX_DOWNLOAD:
                raise ValueError("88api 返回的视频超过工作台下载上限")
            destination.write(data)


def _submit(origin: str, key: str, body: dict, images: tuple[Path, ...], video: Path | None, pending: Path) -> str:
    _check_cancelled()
    lock = _SUBMISSION_LOCKS[int(pending.stem[:2], 16) % len(_SUBMISSION_LOCKS)]
    with lock:
        if pending.is_file():
            task_id = pending.read_text(encoding="ascii").strip()
            if _TASK_ID.fullmatch(task_id):
                return task_id
        if video:
            body["videos"] = [_upload(origin, key, video)]
        if images:
            urls = [_upload(origin, key, image) for image in images]
            if len(urls) == 1 and not video and body["model"] != "magi-2":
                body["metadata"] = {"firstFrame": urls[0]}
            elif body["model"] == "minimax-h3":
                body["metadata"] = {"referenceImages": urls}
            else:
                body["images"] = urls
        try:
            task_id = _json_request(origin, "/v1/videos", key, body).get("id")
        except HTTPError as error:
            raise _http_failure("提交视频任务", error, key) from error
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            raise ValueError("88api 未返回可查询的视频任务 ID")
        temporary = pending.with_suffix(".tmp")
        temporary.write_text(task_id, encoding="ascii")
        temporary.replace(pending)
        return task_id


def render_video(root: Path, ffmpeg: str, *, origin: str, key: str, model: str, prompt: str,
                 seconds: float, size: tuple[int, int], fps: int, images: tuple[Path, ...] = (),
                 video: Path | None = None, node_id: str) -> str:
    body = _request_body(model, prompt, seconds, size, image_count=len(images))
    # Keep the pending task key stable for previously submitted one-file jobs.
    media_identity = ([list(map(str, images)), str(video or "")] if len(images) > 1 or images and video
                      else str(next(iter(images), video) or ""))
    identity = [origin, key, node_id, body, media_identity, seconds, size, fps]
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    pending = root / "_88api_jobs" / f"{digest}.txt"
    pending.parent.mkdir(exist_ok=True)
    try:
        task_id = _submit(origin, key, body, images, video, pending)
        with TemporaryDirectory(dir=root) as directory:
            source = Path(directory) / "native.mp4"
            export = Path(directory) / "export.mp4"
            try:
                _download(_poll(origin, key, task_id), source)
            except HTTPError as error:
                raise _http_failure(f"下载视频任务 {task_id} 的产物", error, key) from error
            filters = f"{fit_video_frame(size)},fps={fps},tpad=stop_mode=clone:stop_duration={seconds}"
            ffmpeg_run(ffmpeg, ["-protocol_whitelist", "file", "-f", "mov", "-i", str(source),
                                "-map", "0:V:0", "-map", "0:a:0?", "-vf", filters, "-af", "apad",
                                "-t", str(seconds), "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                                "-c:a", "aac", "-movflags", "+faststart", str(export)])
            result = publish_media(root, export, ".mp4")
            pending.unlink(missing_ok=True)
            return result
    except _TaskFailed:
        pending.unlink(missing_ok=True)
        raise
    except OSError as error:
        raise ValueError("88api 视频传输失败，请检查连接和已提交的任务状态") from error
