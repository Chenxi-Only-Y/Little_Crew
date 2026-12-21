"""88API video submission, temporary reference uploads and local output."""
from __future__ import annotations

import base64
import hashlib
import json
from http.client import HTTPException
from math import ceil
from pathlib import Path
import re
from socket import gaierror
from ssl import SSLError
from tempfile import TemporaryDirectory
from threading import Lock
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from little_crew import net
from little_crew.models.providers_builtin import API_88_AUDIO_MODELS, api_88_origin as origin_for
from little_crew.runtime.model_gateway import checkpoint, phase
from little_crew.agent.cancellation import cancelled, wait
from little_crew.runtime.node_workflow_media import ffmpeg_run, publish_media
from little_crew.runtime.video_operator import fit_video_frame
from little_crew.runtime.video_transfer import PartialVideo, TransferFailed as _TransferFailed

CHANNEL = "88api"
PROTOCOL = "88api-video/v2"

_ASSET_HOSTS = frozenset({"assets.88api.net", "assets.88api.ai"})
_ASSET_BASE = "https://assets.88api.net/"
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
_DOWNLOAD_LOCKS = tuple(Lock() for _ in range(128))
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


def _transfer_failure(stage: str, error: Exception) -> _TransferFailed:
    cause = error.reason if isinstance(error, URLError) else error
    if isinstance(cause, gaierror):
        detail = "域名解析失败"
    elif isinstance(cause, SSLError):
        detail = "TLS 连接失败"
    elif isinstance(cause, TimeoutError):
        detail = "连接或读取超时"
    else:
        detail = "连接中断或服务未返回完整数据"
    return _TransferFailed(f"88api {stage}传输失败（{detail}）")


def validate_inputs(title: str, modes: list[str], *, has_images: bool, has_video: bool) -> None:
    required = {mode for mode, present in ((IMAGE, has_images), (VIDEO, has_video)) if present} or {TEXT}
    if not required <= set(modes):
        purpose = "图片和视频混合参考" if has_images and has_video else "当前素材对应的视频模式"
        raise ValueError(f"{title} 不支持{purpose}")


def _check_cancelled() -> None:
    checkpoint()
    if cancelled():
        from little_crew.runtime.process_runner import ProcessCancelled
        raise ProcessCancelled("运行已停止")


def _wait(seconds: float) -> None:
    while seconds > 0:
        checkpoint()
        delay = min(seconds, 0.25)
        if not wait(delay):
            from little_crew.runtime.process_runner import ProcessCancelled
            raise ProcessCancelled("已停止等待，已提交的 88api 任务可按原编号核对")
        seconds -= delay


def _asset_base(origin: str) -> str:
    if urlsplit(origin).hostname in {"api.88api.ai", "us.88api.ai"}:
        return "https://assets.88api.ai/"
    return _ASSET_BASE


def _media_url(url: object, *, stage: str, download: bool = False, base: str = _ASSET_BASE) -> str:
    if isinstance(url, str):
        value = url.strip()
        if value and len(value) <= 8192 and not any(char.isspace() or char == "\\" or ord(char) < 32 for char in value):
            try:
                resolved = urlsplit(urljoin(base, value))
            except ValueError:
                pass
            else:
                host = resolved.netloc.lower()
                if resolved.scheme == "https" and not resolved.fragment:
                    asset = host in _ASSET_HOSTS and resolved.path.startswith("/media/")
                    object_storage = (download and re.fullmatch(r"[a-z0-9.-]+\.volces\.com", host)
                                      and resolved.path.lower().endswith((".mp4", ".mov", ".m4v")))
                    if asset or object_storage:
                        return resolved.geturl()
    raise ValueError(f"88api {stage}返回了未受支持的媒体地址，请核对供应商的素材域名和响应格式")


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
    except (OSError, HTTPException, ValueError):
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
    with _open(request, 10 if body is None else 90) as response:
        result = json.loads(response.read(1024 * 1024))
    if not isinstance(result, dict):
        raise ValueError("88api 返回了无效的任务响应")
    return result


def upload_spec(path: Path) -> tuple[str, int]:
    _check_cancelled()
    mime = _MIME.get(path.suffix.lower())
    size = path.stat().st_size
    if not mime or not 0 < size <= _MAX_UPLOAD:
        raise ValueError("88api 参考素材需为支持的图片或视频格式，单个文件不超过 50 MB")
    return mime, size


def _upload(origin: str, key: str, path: Path) -> str:
    mime, size = upload_spec(path)
    with path.open("rb") as source:
        digest = base64.urlsafe_b64encode(hashlib.file_digest(source, "sha256").digest()).decode().rstrip("=")
        try:
            ticket = _json_request(origin, "/v1/media/uploads", key, {"size": size, "mime_type": mime, "sha256": digest})
        except HTTPError as error:
            raise _http_failure("申请参考素材上传凭证", error, key) from error
        except (OSError, HTTPException) as error:
            raise _transfer_failure("申请参考素材上传凭证", error) from error
        raw_headers = ticket.get("headers")
        if not isinstance(raw_headers, dict):
            raise ValueError("88api 返回了无效的上传凭证")
        headers = {str(k).lower(): v for k, v in raw_headers.items()}
        token = headers.get("x-media-upload-token")
        if ticket.get("method") != "PUT" or headers.get("content-type") != mime or not isinstance(token, str) or not token:
            raise ValueError("88api 返回了无效的上传凭证")
        _check_cancelled()
        source.seek(0)
        upload_url = _media_url(ticket.get("upload_url"), stage="上传凭证", base=_asset_base(origin))
        request = Request(upload_url, data=source, method="PUT", headers={
            "Content-Type": mime, "Content-Length": str(size), "X-Media-Upload-Token": token,
        })
        try:
            with _open(request, 120) as response:
                result = json.loads(response.read(1024 * 1024))
        except HTTPError as error:
            raise _http_failure("上传参考素材", error, key, token) from error
        except (OSError, HTTPException) as error:
            raise _transfer_failure("上传参考素材", error) from error
    if not isinstance(result, dict):
        raise ValueError("88api 返回了无效的上传结果")
    return _media_url(result.get("url") or ticket.get("url"), stage="参考素材上传",
                      base=urljoin(upload_url, "/"))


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


def uses_first_frame(model: str, count: int, has_video: bool, reference_images: bool) -> bool:
    return count == 1 and not has_video and not reference_images and model != "magi-2"


def submission_duration(seconds: float) -> int:
    return max(4, ceil(seconds))


def _request_body(model: str, prompt: str, seconds: float, height: int | tuple[int, int], *,
                  image_count: int, generate_audio: bool | None = None) -> dict:
    maximum, resolutions, _ = PROFILES[model]
    duration = submission_duration(seconds)
    if duration > maximum:
        raise ValueError(f"{model} 单镜最多 {maximum} 秒，请在镜头表拆分后再运行")
    short_edge = min(int(height[0]), int(height[1])) if isinstance(height, (tuple, list)) else int(height)
    resolution = _resolution_tier(short_edge)
    if model == "minimax-h3":
        resolution = "768p" if image_count == 1 or image_count > 6 or short_edge < 1080 else "1080p" if short_edge == 1080 else "2k"
    elif resolution not in resolutions:
        resolution = resolutions[-1]
    body = {"model": model, "prompt": prompt, "duration": duration, "ratio": "16:9", "resolution": resolution}
    if model in API_88_AUDIO_MODELS and generate_audio is not None:
        body["generate_audio"] = generate_audio
    return body


request_body = _request_body


def _failure_reason(result: dict) -> str:
    """Map provider messages to safe UI copy. Do not echo prompts, signed URLs or keys."""
    error = result.get("error")
    fields = [result.get(k) for k in ("message", "error_message", "failure_reason", "fail_reason", "error_code")]
    if isinstance(error, dict):
        fields.extend(error.get(k) for k in ("code", "message", "reason"))
    else:
        fields.append(error)
    text = " ".join(v[:1024] for v in fields if isinstance(v, str)).lower()
    if any(word in text for word in ("版权限制", "版权风险", "copyright")):
        return "供应商提示可能涉及版权限制，已拦截生成。请核对素材授权或联系供应商复核。"
    if any(word in text for word in ("内容安全", "content_policy", "content moderation", "safety_filter")):
        return "供应商的内容安全审核未通过，请核对素材及平台要求。"
    if any(word in text for word in ("insufficient_quota", "余额不足", "额度不足")):
        return "供应商提示余额或额度不足，请检查渠道账户。"
    return ""


def _poll(origin: str, key: str, task_id: str) -> str:
    deadline = time.monotonic() + 3600
    _check_cancelled()
    _wait(4)
    while time.monotonic() < deadline:
        _check_cancelled()
        try:
            result = _json_request(origin, "/v1/videos/" + quote(task_id, safe=""), key)
        except HTTPError as error:
            if error.code != 429 and error.code < 500:
                raise _http_failure(f"查询视频任务 {task_id}", error, key) from error
            error.close()
        except (OSError, HTTPException):
            pass
        else:
            status = str(result.get("status") or "").lower()
            if status == "completed":
                return _media_url(result.get("url") or result.get("video_url") or result.get("result_url"),
                                  stage="视频任务", download=True, base=_asset_base(origin))
            if status in {"failed", "cancelled", "canceled", "expired"}:
                reason = _failure_reason(result) if status == "failed" else ""
                raise _TaskFailed(f"88api 视频任务 {task_id} 未完成（{status}）" + (f"。{reason}" if reason else ""))
        _wait(15)
    raise ValueError(f"88api 任务 {task_id} 已提交但等待超时，请在供应商查询原任务状态")


def _download(url: str, path: Path) -> None:
    url = _media_url(url, stage="下载", download=True)
    partial = PartialVideo(path, url, _MAX_DOWNLOAD)
    for _ in range(4):
        _check_cancelled()
        try:
            response = _open(Request(url, headers=partial.headers()), 120)
        except HTTPError as error:
            if error.code == 416 and partial.offset:
                error.close()
                partial.reject()
            if error.code not in {301, 302, 303, 307, 308}:
                raise
            with error:
                url = _media_url(error.headers.get("Location") if error.headers else None,
                                 stage="下载跳转", download=True, base=url)
            continue
        except (OSError, HTTPException) as error:
            raise _transfer_failure("下载视频", error) from error
        with response:
            try:
                partial.receive(response, _check_cancelled)
            except (OSError, HTTPException) as error:
                if isinstance(error, OSError) and error.filename:
                    raise
                raise _transfer_failure("下载视频", error) from error
        return
    raise ValueError("88api 视频下载跳转过多")


def _submit(origin: str, key: str, body: dict, images: tuple[Path, ...], video: Path | None, pending: Path,
            *, reference_images: bool) -> str:
    _check_cancelled()
    lock = _SUBMISSION_LOCKS[int(pending.stem[:2], 16) % len(_SUBMISSION_LOCKS)]
    with lock:
        _check_cancelled()
        if pending.is_file():
            phase("unverified", pending=pending.stem)
            task_id = pending.read_text(encoding="ascii").strip()
            if _TASK_ID.fullmatch(task_id):
                return task_id
            raise ValueError("88api 上次提交未取得任务编号，请先核对供应商记录，避免重复计费")
        from little_crew.models.registry import require_model_execution

        require_model_execution(body["model"])
        if video:
            body["videos"] = [_upload(origin, key, video)]
        if images:
            urls = [_upload(origin, key, image) for image in images]
            if uses_first_frame(body["model"], len(urls), bool(video), reference_images):
                body["metadata"] = {"firstFrame": urls[0]}
            elif body["model"] == "minimax-h3":
                body["metadata"] = {"referenceImages": urls}
            else:
                body["images"] = urls
        _check_cancelled()
        temporary = pending.with_suffix(".tmp")
        phase("unverified", pending=pending.stem)
        temporary.write_text("!unverified", encoding="ascii")
        temporary.replace(pending)
        try:
            task_id = _json_request(origin, "/v1/videos", key, body).get("id")
        except HTTPError as error:
            if error.code in (400, 401, 403, 404, 422, 429):
                pending.unlink(missing_ok=True)
                phase("rejected")
            raise _http_failure("提交视频任务", error, key) from error
        except (OSError, HTTPException) as error:
            failure = _transfer_failure("提交视频任务", error)
            raise _TransferFailed(f"{failure}。服务商可能已接单，请先核对供应商记录。") from error
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            raise ValueError("88api 未返回可查询的视频任务 ID")
        temporary.write_text(task_id, encoding="ascii")
        temporary.replace(pending)
        return task_id


def render_video(root: Path, ffmpeg: str, *, origin: str, key: str, model: str, prompt: str,
                 seconds: float, size: tuple[int, int], fps: int, images: tuple[Path, ...] = (),
                 video: Path | None = None, node_id: str, reference_images: bool = False, silent: bool = False,
                 board: str = "", request_seconds: float | None = None, native_audio: bool = True) -> str:
    # Keep seconds as the edit clock, including for a later download of this job.
    body = _request_body(model, prompt, request_seconds if request_seconds is not None else seconds,
                         size, image_count=len(images), generate_audio=False if silent else True if native_audio else None)
    # Keep the pending task key stable for previously submitted one-file jobs.
    media_identity = ([list(map(str, images)), str(video or "")] if len(images) > 1 or images and video
                      else str(next(iter(images), video) or ""))
    # True is the historical API default. Preserve prior receipts for the same request.
    identity_body = {k: v for k, v in body.items() if k != "generate_audio"}
    identity = [origin, key, node_id, identity_body, media_identity, seconds, size, fps]
    if reference_images:
        identity.append("reference-images")
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    pending = root / "_88api_jobs" / f"{digest}.txt"
    # Keep pre-upgrade pending receipts usable, but isolate new jobs by canvas.
    if board:
        scoped = hashlib.sha256(f"{board}:{digest}".encode()).hexdigest()
        scoped_path = pending.with_name(scoped + ".txt")
        if scoped_path.is_file() or not pending.is_file():
            digest, pending = scoped, scoped_path
    if body.get("generate_audio") is False:
        silent_digest = hashlib.sha256(f"silent:{digest}".encode()).hexdigest()
        silent_path = pending.with_name(silent_digest + ".txt")
        if silent_path.is_file() or not pending.is_file():
            digest, pending = silent_digest, silent_path
    pending.parent.mkdir(exist_ok=True)
    phase("preparing")
    try:
        task_id = _submit(origin, key, body, images, video, pending, reference_images=reference_images)
    except OSError as error:
        raise ValueError("88api 本地回执保存失败，请核对原任务") from error
    return retrieve_video(root, ffmpeg, origin=origin, key=key, task_id=task_id, seconds=seconds,
                          size=size, fps=fps, silent=silent, pending_digest=digest)


def retrieve_video(root: Path, ffmpeg: str, *, origin: str, key: str, task_id: str,
                   seconds: float, size: tuple[int, int], fps: int, silent: bool, pending_digest: str) -> str:
    """Only query and download a previously accepted job. No upload or generation request."""
    if not _TASK_ID.fullmatch(task_id) or not re.fullmatch(r"[a-f0-9]{64}", pending_digest):
        raise ValueError("原视频回执不完整，未重新生成")
    pending = root / "_88api_jobs" / (pending_digest + ".txt")

    def forget() -> None:
        # An old receipt must not remove a newer generation's pending record.
        with _SUBMISSION_LOCKS[int(pending_digest[:2], 16) % len(_SUBMISSION_LOCKS)]:
            if pending.is_file() and pending.read_text(encoding="ascii").strip() == task_id:
                pending.unlink(missing_ok=True)

    phase("polling", task_id=task_id, pending=pending_digest)
    try:
        with TemporaryDirectory(dir=root) as directory:
            source = Path(directory) / "native.mp4"
            export = Path(directory) / "export.mp4"
            url = _poll(origin, key, task_id)
            phase("downloading")
            pending.parent.mkdir(exist_ok=True)
            job = hashlib.sha256(f"{pending_digest}:{task_id}".encode()).hexdigest()
            partial = pending.parent / (job + ".part")
            lock = _DOWNLOAD_LOCKS[int(job[:4], 16) % len(_DOWNLOAD_LOCKS)]
            while not lock.acquire(timeout=.25):
                _check_cancelled()
            try:
                for attempt in range(3):
                    try:
                        _download(url, partial)
                        partial.replace(source)
                        break
                    except HTTPError as error:
                        if attempt == 2 or error.code != 429 and error.code < 500:
                            raise _http_failure(f"下载视频任务 {task_id} 的产物", error, key) from error
                        error.close()
                    except _TransferFailed as error:
                        if attempt == 2:
                            raise ValueError(f"{error}。任务 {task_id} 已生成，请在任务中心取回原视频。") from error
                    _wait(1 + attempt)
            finally:
                lock.release()
            _check_cancelled()
            phase("processing")
            filters = f"{fit_video_frame(size)},fps={fps},tpad=stop_mode=clone:stop_duration={seconds}"
            ffmpeg_run(ffmpeg, ["-xerror", "-abort_on", "empty_output_stream", "-protocol_whitelist", "file", "-f", "mov", "-i", str(source),
                                "-map", "0:V:0", "-vf", filters,
                                *(["-an"] if silent else ["-map", "0:a:0?", "-af", "apad"]),
                                "-t", str(seconds), "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                                "-c:a", "aac", "-movflags", "+faststart", str(export)])
            result = publish_media(root, export, ".mp4")
            phase("ready", media=result)
            forget()
            return result
    except _TaskFailed:
        phase("rejected")
        forget()
        raise
    except OSError as error:
        raise ValueError("88api 本地视频处理失败，请检查工作区磁盘和 FFmpeg") from error
