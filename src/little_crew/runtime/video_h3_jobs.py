"""Local H3 job receipts. Poll and download can run independently of submission."""
from __future__ import annotations

from hashlib import sha256
from http.client import HTTPException
from ipaddress import ip_address
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from little_crew import net
from little_crew.agent import cancellation
from little_crew.models.concurrency import local_model_slot
from little_crew.runtime import model_gateway as gateway, process_runner

PROTOCOL = "local-gen-h3/v1"
CHANNEL = "本机 H3"
MODEL = "minimax-h3"
_TASK = re.compile(r"[a-zA-Z0-9_-]{1,160}")
_LIMIT = 512 * 1024 * 1024


class _LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _open(req, timeout):
    return build_opener(ProxyHandler({}), _LocalOnly()).open(req, timeout=timeout)


def _checkpoint():
    gateway.checkpoint()
    if cancellation.cancelled():
        raise process_runner.ProcessCancelled("已停止本机 H3 处理")


def _endpoint():
    from little_crew.runtime.video_operator import _h3_url
    value = _h3_url()
    url = urlsplit(value)
    try:
        local = url.hostname == "localhost" or ip_address(url.hostname or "").is_loopback
    except ValueError:
        local = False
    if (not local or url.scheme not in {"https", "http"} or url.username is not None
            or url.fragment or url.query or "\\" in value):
        raise ValueError("请配置本机 H3 服务地址")
    return value


def _binding(endpoint):
    return sha256(endpoint.encode()).hexdigest()


def prepare(root: Path, *, identity, size, seconds, fps):
    gateway.begin_local(PROTOCOL, CHANNEL, MODEL, root, identity=identity, seconds=seconds,
                        size=list(size), fps=fps, binding=_binding(_endpoint()))


def _pending(root, digest):
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("本机 H3 回执无效")
    return root / "_h3_jobs" / (digest + ".txt")


def _forget(path, jid):
    if path and path.is_file() and path.read_text(encoding="ascii") == jid:
        path.unlink(missing_ok=True)


def _read_json(response):
    raw = response.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("H3 任务响应过大")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("H3 任务响应无效")
    return data


def submit_or_resume(body, out, duration, timeout):
    endpoint = _endpoint()
    scope = gateway.local_scope(PROTOCOL)
    path = None
    _checkpoint()
    if scope:
        job = scope.receipt
        if job["binding"] != _binding(endpoint):
            raise ValueError("本机 H3 服务地址已变化，请重新确认")
        digest = sha256(json.dumps([scope.board, scope.node_id, job], sort_keys=True).encode() + body).hexdigest()
        path = _pending(scope.media_root, digest)
        path.parent.mkdir(exist_ok=True)
    if path and path.is_file():
        gateway.phase("unverified", pending=digest)
        jid = path.read_text(encoding="ascii")
    else:
        request = Request(endpoint + "/v1/videos/generations", data=body, headers={"Content-Type": "application/json"})
        net.authorize_request(request)
        _checkpoint()
        if path:
            gateway.phase("unverified", pending=digest)
            with path.open("x", encoding="ascii") as marker:
                marker.write("!unverified")
        try:
            with _open(request, 120) as response:
                data = _read_json(response)
        except HTTPError as error:
            if error.code in (400, 401, 403, 404, 422, 429):
                _forget(path, "!unverified")
                gateway.phase("rejected")
            raise ValueError(f"H3 提交失败（HTTP {error.code}）") from error
        except (ConnectionRefusedError, URLError) as error:
            if isinstance(getattr(error, "reason", error), ConnectionRefusedError):
                _forget(path, "!unverified")
                gateway.phase("rejected")
                raise ValueError("本机 H3 未连接，启动服务后可重新提交。") from error
            raise
        jid = str(data.get("id") or data.get("job_id") or "")
        if path and _TASK.fullmatch(jid):
            temp = path.with_suffix(".tmp")
            temp.write_text(jid, encoding="ascii")
            temp.replace(path)
    return fetch_native(endpoint, jid, out, duration, timeout, path)


def fetch_native(endpoint, jid, out, duration, timeout, path):
    if not _TASK.fullmatch(jid):
        raise ValueError("本机 H3 未返回有效任务编号，请先核对原任务")
    gateway.phase("polling", task_id=jid)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        _checkpoint()
        try:
            with _open(endpoint + "/v1/videos/generations/" + jid, 10) as response:
                state = _read_json(response)
        except (OSError, HTTPException):
            state = {}
        status = str(state.get("status", "")).lower()
        if status in ("failed", "error", "cancelled", "canceled", "expired"):
            gateway.phase("rejected")
            _forget(path, jid)
            raise ValueError(f"本机 H3 任务 {jid} 未完成（{status}）")
        if status in ("succeeded", "success", "done", "completed"):
            data = state.get("data") or state.get("output") or {}
            item = data[0] if isinstance(data, list) else data
            url = (item.get("url") if isinstance(item, dict) else item) or state.get("url")
            break
        for _ in range(20):
            _checkpoint()
            if not cancellation.wait(.25):
                raise process_runner.ProcessCancelled("已停止等待本机 H3")
    else:
        raise ValueError("本机 H3 任务仍未完成，可稍后取回")
    if not isinstance(url, str) or not url or "\\" in url or any(c.isspace() for c in url):
        raise ValueError("本机 H3 未返回有效视频地址")
    full = urljoin(endpoint + "/", url)
    base, target = urlsplit(endpoint), urlsplit(full)
    if (target.scheme, target.netloc) != (base.scheme, base.netloc) or target.fragment:
        raise ValueError("本机 H3 产物地址与原服务不一致")
    gateway.phase("downloading")
    _checkpoint()
    out.parent.mkdir(parents=True, exist_ok=True)
    checksum = sha256()
    n = 0
    with _open(full, 300) as stream, out.open("wb") as dest:
        while block := stream.read(256 * 1024):
            _checkpoint()
            n += len(block)
            if n > _LIMIT:
                raise ValueError("本机 H3 产物超过单镜大小限制")
            checksum.update(block)
            dest.write(block)
        length = stream.headers.get("Content-Length")
        if not n or length is not None and n != int(length):
            raise ValueError("本机 H3 视频下载不完整，请取回原视频")
    gateway.phase("processing")
    return {"ok": True, "seconds": round(duration, 3), "bytes": n, "sha256": checksum.hexdigest()[:16],
            "backend": "h3", "error": "", "jobId": jid}


def complete(media: str):
    scope = gateway.local_scope(PROTOCOL)
    if scope and scope.receipt.get("taskId"):
        gateway.phase("ready", media=media)
        _forget(_pending(scope.media_root, scope.receipt["pending"]), scope.receipt["taskId"])


def retrieve_video(receipt: dict, root: Path, ffmpeg: str) -> str:
    from little_crew.runtime.video_operator import _export_h3_clip
    from little_crew.runtime.node_workflow_media import publish_media

    with local_model_slot(), TemporaryDirectory(dir=root) as directory:
        endpoint = _endpoint()
        if receipt["binding"] != _binding(endpoint) or receipt["model"] != MODEL:
            raise ValueError("本机 H3 服务已变更，未提交新任务")
        path = _pending(root, receipt["pending"])
        out = Path(directory) / "recovered.mp4"
        result = _export_h3_clip(None, out, duration=receipt["seconds"], size=tuple(receipt["size"]),
                                 fps=receipt["fps"], prompt="", ffmpeg=ffmpeg, timeout=300,
                                 resume=(endpoint, receipt["taskId"], path))
        if not result["ok"]:
            raise ValueError(result["error"])
        media = publish_media(root, out, ".mp4")
        complete(media)
        return media
