"""Workstation ComfyUI jobs. A receipt can only read its original local queue."""
from __future__ import annotations

from hashlib import sha256
from http.client import HTTPConnection, HTTPSConnection, HTTPException
from io import BytesIO
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from little_crew.config import local_service_setting
from little_crew.models.concurrency import local_model_slot
from little_crew.runtime import comfy_plugin as plugin, model_gateway as gateway
from little_crew.runtime.process_runner import ProcessCancelled


class _ConnectionLost(ValueError):
    """Transport failure only. A submission may already have been accepted."""


def _request(base, path, body=None, *, png=False, boundary=None):
    # No proxy, redirects, authorization headers or endpoint supplied by a receipt.
    url = urlsplit(base)
    conn = (HTTPSConnection if url.scheme == "https" else HTTPConnection)(
        url.hostname, url.port, timeout=20 if png or body else 5)
    try:
        if boundary:
            conn.request("POST", path, body, {"Content-Type": "multipart/form-data; boundary=" + boundary})
        else:
            conn.request("GET" if body is None else "POST", path,
                         None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json"})
        with conn.getresponse() as response:
            if response.status != 200:
                raise ValueError(f"ComfyUI 返回 HTTP {response.status}，请核对本机服务。")
            limit = 64 * 1024**2 if png else 8_000_000
            data = response.read(limit + 1)
            if len(data) > limit:
                raise ValueError("ComfyUI 响应过大。")
            if png:
                return data
            if path == "/queue" and body is not None and not data:
                return {}
            result = json.loads(data)
            if not isinstance(result, dict):
                raise ValueError("ComfyUI 响应格式异常。")
            return result
    except (OSError, HTTPException) as exc:
        raise _ConnectionLost("无法读取本机 ComfyUI，请核对端口和服务状态。") from exc
    except json.JSONDecodeError as exc:
        raise ValueError("本机 ComfyUI 响应格式异常。") from exc
    finally:
        conn.close()


def _check(base, graph, model=plugin.MODEL):
    from dataclasses import replace
    from little_crew.models.registry import build_default_registry
    from little_crew.models.routing import route_execution

    from little_crew.runtime import comfy_inputs, comfy_workflows as wf
    if model == wf.KREA:
        from little_crew.models.spec import Backend, BackendKind, Capability, ModelSpec, TaskKind
        backend = Backend(kind=BackendKind.COMFYUI, endpoint=base, clip_type="krea2",
                          weight_files=("krea2_turbo_fp8_scaled.safetensors",))
        spec = ModelSpec(model, "Krea 2 Turbo FP8", TaskKind.IMAGE_T2I, (backend,),
                         capability=Capability(supports_lora=True), license_id=model)
    else:
        spec = build_default_registry().get(model)
        backend = replace(spec.backends[0], endpoint=base)
    route_execution(replace(spec, backends=(backend,)), backend, spec.task, channel="local")
    for name in sorted({node["class_type"] for node in graph.values()}):
        info = _request(base, "/object_info/" + name).get(name)
        if not isinstance(info, dict):
            raise ValueError("ComfyUI 缺少工作流节点 " + name)
        if name == comfy_inputs.VISION_NODE:
            spec = info.get("input", {})
            if not ({"clip", "prompt"} <= set(spec.get("required", {}))
                    and {"image1", "image2"} <= set(spec.get("optional", {}))):
                raise ValueError("本机 ComfyUI 的视觉编码节点缺少多图输入端口。")
        if name == "KSampler":
            sampler = next(n["inputs"] for n in graph.values() if n["class_type"] == name)
            for param in ("sampler_name", "scheduler"):
                opt = info.get("input", {}).get("required", {}).get(param)
                if not opt:
                    continue  # Older local servers may omit choice lists.
                choices = opt[0] if isinstance(opt[0], list) else opt[1].get("options") if len(opt) > 1 and isinstance(opt[1], dict) else None
                if isinstance(choices, list) and sampler[param] not in choices:
                    raise ValueError("ComfyUI 不支持当前采样设置 " + sampler[param])
        if field := wf.WEIGHTS.get(name):
            try:
                options = info["input"]["required"][field]
                choices = options[0] if isinstance(options[0], list) else options[1]["options"]
            except (IndexError, KeyError, TypeError):
                raise ValueError("无法读取 ComfyUI 模型列表。") from None
            for node in graph.values():
                if node["class_type"] == name and node["inputs"][field] not in choices:
                    raise ValueError("ComfyUI 缺少模型 " + node["inputs"][field])
    home = local_service_setting("COMFYUI_HOME", "")[2]
    if home:
        folder = Path(home)
        if folder.is_file():
            folder = folder.parent
        if (folder / "ComfyUI/main.py").is_file():
            folder /= "ComfyUI"
        output = folder / "output"
        if folder.is_dir() and ((output.exists() and not output.is_dir())
                                or not os.access(output if output.exists() else folder, os.W_OK)):
            raise ValueError("ComfyUI 默认输出目录不可写，请检查 output 权限。")


def probe(choice=plugin.CHOICE, mode="text"):
    from little_crew.runtime import comfy_inputs, comfy_workflows
    with plugin.workflow() as original:
        graph, slots, info = comfy_workflows.resolve(choice, original)
        if mode not in info["inputModes"]:
            raise ValueError("当前工作流不支持所选取材方式。")
        if mode != "text":
            comfy_inputs.bind(graph, slots, "", 55, extras=int(mode == "multi"))
        _check(plugin.endpoint(), graph, info["model"])


def _read_task(base, path, *, png=False):
    # Polling and downloading existing receipts are safe to repeat. Never retry a POST.
    for attempt in range(3):
        gateway.checkpoint()
        try:
            return _request(base, path, png=True) if png else _request(base, path)
        except _ConnectionLost:
            if attempt == 2:
                raise _ConnectionLost("本机 ComfyUI 连接中断，可从任务中心取回原图，未重新提交。") from None
            time.sleep(0.5 * (attempt + 1))


def _binding(base):
    return sha256(base.encode()).hexdigest()


def _download(base, item, root):
    from PIL import Image
    from little_crew.runtime.node_workflow_media import MAX_FRAME_PIXELS, publish_image

    name = item.get("filename", "")
    if (item.get("type") != "output" or item.get("subfolder", "") or not isinstance(name, str)
            or not re.fullmatch(r"LittleCrew_[a-f0-9]{32}_[0-9]+_?\.png", name)):
        raise ValueError("ComfyUI 未返回当前工作流的 PNG 输出。")
    gateway.phase("downloading")
    data = _read_task(base, "/view?" + urlencode({"filename": name, "type": "output"}), png=True)
    gateway.checkpoint()
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / (uuid4().hex + ".tmp")
    try:
        with Image.open(BytesIO(data), formats=["PNG"]) as img:
            if img.width * img.height > MAX_FRAME_PIXELS:
                raise ValueError("ComfyUI 图片尺寸过大。")
            img.verify()
        tmp.write_bytes(data)
        return publish_image(root, tmp)
    finally:
        tmp.unlink(missing_ok=True)


def _wait(base, task, prefix, root, *, cancel_pending=False, output="7"):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", task):
        raise ValueError("ComfyUI 任务编号无效。")
    gateway.phase("polling", task_id=task)
    last = "polling"
    deadline = time.monotonic() + 1200
    try:
        while time.monotonic() < deadline:
            gateway.checkpoint()
            entry = _read_task(base, "/history/" + task).get(task)
            if entry:
                status = entry.get("status", {})
                if status.get("status_str") == "error":
                    gateway.phase("rejected")
                    raise ValueError("ComfyUI 执行失败，请检查模型、显存和输出目录。")
                images = entry.get("outputs", {}).get(output, {}).get("images", [])
                if images and status.get("completed") is True:
                    if (not isinstance(images, list) or not isinstance(images[0], dict)
                            or not isinstance(images[0].get("filename"), str)
                            or not images[0]["filename"].startswith(prefix + "_")):
                        raise ValueError("原任务与输出不匹配，未取回其他图片。")
                    return _download(base, images[0], root)
            else:
                queue = _read_task(base, "/queue")
                state = next((stage for field, stage in (("queue_running", "rendering"), ("queue_pending", "queued"))
                              if any(isinstance(row, list) and len(row) > 1 and row[1] == task
                                     for row in queue.get(field, []))), None)
                if state and state != last:
                    gateway.phase(state)
                    last = state
                if not state:
                    if task in _read_task(base, "/history/" + task):
                        continue
                    raise ValueError("ComfyUI 队列和历史中均未找到原任务，未重新提交。")
            time.sleep(1)
    except ProcessCancelled:
        if cancel_pending:
            try:
                pending = _request(base, "/queue").get("queue_pending", [])
                if any(isinstance(row, list) and len(row) > 1 and row[1] == task for row in pending):
                    _request(base, "/queue", {"delete": [task]})
                    # A queued task may start between inspection and deletion.
                    queue = _request(base, "/queue")
                    groups = [queue.get(k) for k in ("queue_pending", "queue_running")]
                    if (all(isinstance(group, list) for group in groups)
                            and all(isinstance(row, list) and len(row) > 1 and row[1] != task
                                    for group in groups for row in group)
                            and _request(base, "/history/" + task) == {}):
                        gateway.phase("cancelled")
            except ValueError:
                pass  # Preserve the ID for reconciliation. Never send a global interrupt.
        raise
    raise ValueError("ComfyUI 等待超时，可到任务中心查询原图。")


def render(request, root, *, media_root=None):
    from little_crew.runtime.node_workflow_media import media_path, render_references
    from little_crew.runtime import comfy_inputs
    from little_crew.runtime import comfy_workflows as wf
    with plugin.workflow() as graph:
        base = plugin.endpoint()
        choice = request["model"]
        graph, slots, info = wf.resolve(choice, graph)
        refs = render_references(request)
        mode = request.get("comfyInput", "text")
        if mode == "layout" and not refs:
            raise ValueError("缺少分镜构图底图。")
        comfy_inputs.validate(mode, len(refs) - int(mode == "layout"), True, info)
        if mode == "layout":
            # The generated guide is appended last; the sampler needs it as the base.
            refs = [refs[-1], *refs[:-1]]
        graph[slots["prompt"]]["inputs"]["text"] = request["prompt"]
        if slots["negative"]:
            if "negativePrompt" in request:
                graph[slots["negative"]]["inputs"]["text"] = request["negativePrompt"]
        elif request.get("negativePrompt"):
            raise ValueError("此工作流使用零负向条件，不支持负面提示词。")
        for key in ("width", "height", "steps", "seed"):
            if key not in request:
                continue
            value = request[key]
            if type(value) is not int or not (0 <= value <= 2**64-1 if key == "seed" else
                    1 <= value <= 100 if key == "steps" else 64 <= value <= 2048 and value % 8 == 0):
                raise ValueError(f"ComfyUI 参数 {key} 超出支持范围。")
            graph[slots["latent" if key in ("width", "height") else "sampler"]]["inputs"][key] = value
        if refs:
            if media_root is None:
                raise ValueError("缺少画布媒体目录。")
            dimensions = graph[slots["latent"]]["inputs"]
            images = []
            for i, ref in enumerate(refs):
                source = media_path(media_root, ref)
                size = (dimensions["width"], dimensions["height"]) if i == 0 else comfy_inputs.reference_size(source, 512, 512)
                images.append(comfy_inputs.prepare(source, *size))
            loaders = comfy_inputs.bind(graph, slots, "", request.get("comfyStrength"), extras=len(images) - 1)
        _check(base, graph, info["model"])
        if refs:
            for loader, data in zip(loaders, images, strict=True):
                gateway.checkpoint()
                graph[loader]["inputs"]["image"] = comfy_inputs.upload(base, data, _request)
        prefix = "LittleCrew_" + uuid4().hex
        request_hash = sha256(json.dumps(graph, sort_keys=True).encode()).hexdigest()
        graph[slots["save"]]["inputs"]["filename_prefix"] = prefix
        gateway.begin_local(plugin.PROTOCOL, "ComfyUI", info["model"], root, binding=_binding(base), prefix=prefix,
                            workflow=choice, output=slots["save"], requestHash=request_hash)
        with local_model_slot():
            gateway.checkpoint()
            gateway.phase("unverified")
            task = _request(base, "/prompt", {"prompt": graph, "client_id": uuid4().hex}).get("prompt_id")
            if not isinstance(task, str) or not task:
                raise ValueError("ComfyUI 未返回任务编号，请先核对队列。")
            media = _wait(base, task, prefix, root, cancel_pending=True, output=slots["save"])
        gateway.phase("processing")
        return media_path(root, media)


def retrieve(receipt, root):
    with plugin.workflow():
        base = plugin.endpoint()
        if _binding(base) != receipt.get("binding"):
            raise ValueError("本机地址已变化，请恢复原 ComfyUI 地址再取回。")
        prefix = receipt["prefix"]
        output = receipt.get("output", "7")
        gateway.begin_local(plugin.PROTOCOL, "ComfyUI", receipt.get("model", plugin.MODEL), root,
                            binding=receipt["binding"], prefix=prefix, output=output,
                            workflow=receipt.get("workflow", plugin.CHOICE), requestHash=receipt.get("requestHash"))
        media = _wait(base, receipt["taskId"], prefix, root, output=output)
        gateway.phase("ready", media=media)
        return media
