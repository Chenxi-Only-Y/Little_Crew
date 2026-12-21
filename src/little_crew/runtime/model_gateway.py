"""Model gateway for asynchronous media jobs. Provider-specific requests stay in adapters."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Callable

from little_crew.config import env_value
from little_crew.models.concurrency import backend_slot, observe_requests
from little_crew.runtime.process_runner import ProcessCancelled


@dataclass
class JobScope:
    node_id: str
    save: Callable[[str, dict], None] | None
    boundary: Callable[[str], bool | None] | None
    board: str = ""
    receipt: dict | None = None
    media_root: Path | None = None
    frame: dict | None = None


_scope: ContextVar[JobScope | None] = ContextVar("provider_job", default=None)


@contextmanager
def job_scope(node_id: str, save=None, boundary=None, on_model=None, *, board=""):
    token = _scope.set(JobScope(node_id, save, boundary, board))

    def observe(model):
        checkpoint()
        if on_model and model:
            on_model(node_id, model)

    try:
        with observe_requests(observe if boundary or on_model else None):
            yield
    finally:
        _scope.reset(token)


def checkpoint() -> None:
    job = _scope.get()
    if job and job.boundary and not job.boundary(job.node_id):
        raise ProcessCancelled("已停止本地处理，云端已受理的任务仍可能继续")


def phase(stage: str, *, task_id: str = "", pending: str = "", media: str = "") -> None:
    job = _scope.get()
    if not job or not job.save or job.receipt is None:
        return
    receipt = {**job.receipt, "phase": stage}
    if task_id:
        receipt["taskId"] = task_id
    if pending:
        receipt["pending"] = pending
    if media:
        receipt["media"] = media
    job.receipt = receipt
    job.save(job.node_id, receipt)


def bind_frame(metadata: dict) -> None:
    """Keep the original shot identity for download-only recovery, never a review verdict."""
    if job := _scope.get():
        job.frame = metadata


def begin_local(protocol, channel, model, root, **parameters):
    job = _scope.get()
    if job and job.save:
        job.media_root = root
        job.receipt = {"adapter": protocol, "channel": channel, "model": model, **parameters}
        if job.frame:
            job.receipt["frame"] = job.frame
        phase("waiting")


def local_scope(protocol):
    job = _scope.get()
    if job and job.media_root and job.receipt and job.receipt.get("adapter") == protocol:
        return job
    return None


def local_adapters():
    from little_crew.runtime import video_h3_jobs
    return (video_h3_jobs,)


def video_adapters():
    from little_crew.runtime import video_88api
    return (video_88api,)


def video_profile_adapter(model_id: str):
    """Resolve a pure request profile without credentials. Never used for dispatch."""
    matches = [adapter for adapter in video_adapters() if model_id in adapter.PROFILES]
    if len(matches) != 1:
        raise ValueError("请指定视频模型的通道后再预览")
    return matches[0]


def video_adapter(model, backend):
    from little_crew.models.native_protocols import FAMILIES
    wire = getattr(backend, "wire_protocol", "")
    if wire in FAMILIES:
        from little_crew.runtime.native_video import Video
        return Video(wire, backend.request_model, minimum=model.capability.min_duration_s,
                     maximum=model.capability.max_duration_s)
    for adapter in video_adapters():
        if adapter.origin_for(backend.endpoint) and model.model_id in adapter.PROFILES:
            return adapter
    raise ValueError("该渠道没有匹配的视频协议")


def _binding(adapter, backend) -> tuple[str, str, str]:
    origin = adapter.origin_for(backend.endpoint)
    key = env_value(backend.api_key_env)
    if not origin or not key:
        raise ValueError("原渠道不可用，请检查模型连接")
    # The fingerprint is private. Never let recovery redirect a task to another account.
    binding = sha256(f"{origin}\0{backend.api_key_env}\0{key}".encode()).hexdigest()
    return origin, key, binding


def render_video(model, backend, *, selection: str, identity: dict, root: Path, ffmpeg: str,
                 node_id: str, prompt: str, seconds: float, size: tuple[int, int], fps: int,
                 images: tuple, video: Path | None, reference_images: bool, silent: bool,
                 request_seconds: float | None = None) -> str:
    adapter = video_adapter(model, backend)
    submitted = request_seconds if request_seconds is not None else seconds
    if submitted < seconds:
        raise ValueError("提交时长不足以容纳本镜")
    origin, key, binding = _binding(adapter, backend)
    job = _scope.get()
    if job:
        job.receipt = {
            "adapter": adapter.PROTOCOL, "channel": adapter.CHANNEL, "binding": binding,
            "model": model.model_id, "selection": selection, "hasImages": bool(images),
            "hasVideo": bool(video), "seconds": seconds, "size": list(size), "fps": fps,
            "requestSeconds": submitted,
            "silent": silent, "identity": identity,
        }
    phase("waiting")
    with backend_slot(backend, model.model_id):
        checkpoint()
        return adapter.render_video(root, ffmpeg, origin=origin, key=key, model=model.model_id,
                                    prompt=prompt, seconds=seconds, size=size, fps=fps, images=images,
                                    video=video, silent=silent, node_id=node_id,
                                    native_audio=model.capability.native_audio is True,
                                    reference_images=reference_images, board=job.board if job else "",
                                    **({"request_seconds": submitted} if submitted != seconds else {}))


def can_retrieve(receipt: dict) -> bool:
    from little_crew.runtime import comfy_plugin
    from little_crew.runtime.native_video import protocols
    if receipt.get("adapter") == comfy_plugin.PROTOCOL:
        return bool(receipt.get("taskId") and receipt.get("phase") in {"polling", "queued", "rendering", "downloading", "processing", "ready"}
                    and receipt.get("binding") and receipt.get("prefix"))
    return bool(receipt.get("taskId") and receipt.get("phase") in {"polling", "downloading", "processing", "ready"}
                and (receipt.get("adapter") in protocols() or any(a.PROTOCOL == receipt.get("adapter") and hasattr(a, "retrieve_video")
                        for a in (*video_adapters(), *local_adapters()))))


def retrieve(receipt: dict, root: Path, ffmpeg: str) -> str:
    """Read the original job. This entry point has no prompt, uploads or submit fallback."""
    from little_crew.runtime.canvas_models import registered_video_backend

    if not can_retrieve(receipt):
        raise ValueError("此任务不支持取回")
    from little_crew.runtime import comfy_plugin
    if receipt.get("adapter") == comfy_plugin.PROTOCOL:
        from little_crew.runtime import comfy_jobs
        return comfy_jobs.retrieve(receipt, root)
    for local in local_adapters():
        if local.PROTOCOL == receipt["adapter"]:
            begin_local(local.PROTOCOL, local.CHANNEL, local.MODEL, root,
                        **{k: v for k, v in receipt.items() if k not in {"adapter", "channel", "model", "phase"}})
            return local.retrieve_video(receipt, root, ffmpeg)
    model, backend, _ = registered_video_backend(receipt["selection"], has_images=receipt["hasImages"],
                                                 has_video=receipt["hasVideo"])
    adapter = video_adapter(model, backend)
    origin, key, binding = _binding(adapter, backend)
    if (adapter.PROTOCOL != receipt["adapter"] or model.model_id != receipt["model"]
            or binding != receipt["binding"]):
        raise ValueError("原模型、渠道或账号已变更，未提交新任务")
    job = _scope.get()
    if job:
        job.receipt = dict(receipt)
    with backend_slot(backend, model.model_id):
        checkpoint()
        return adapter.retrieve_video(root, ffmpeg, origin=origin, key=key, task_id=receipt["taskId"],
                                      seconds=receipt["seconds"], size=tuple(receipt["size"]),
                                      fps=receipt["fps"], silent=receipt["silent"],
                                      pending_digest=receipt.get("pending", ""),
                                      **({"has_images": receipt["hasImages"]} if hasattr(adapter, "wire") else {}))
