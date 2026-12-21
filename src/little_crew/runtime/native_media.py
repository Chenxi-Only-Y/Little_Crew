"""Per-task payloads for imported native image and audio connections."""
from __future__ import annotations

import base64
from io import BytesIO
from math import gcd
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import quote
import wave

from little_crew.config import env_value
from little_crew.models.concurrency import backend_slot
from little_crew.models.native_protocols import FAMILIES
from little_crew.runtime import native_http as http


def _download(value):
    if not isinstance(value, str) or not value:
        raise ValueError("模型未返回可读取的媒体")
    if value.startswith("https://"):
        return http.transfer(value)
    return base64.b64decode(value.split(",", 1)[-1], validate=True)


def _async_image(kind, endpoint, head, model, submit):
    if kind == "bfl":
        task = http.token(submit["id"])
    elif kind == "kling":
        task = http.token(submit["data"]["task_id"])
    elif kind == "fal":
        task = http.token(submit["request_id"])
    else:
        task = http.token(submit["id"])
    for _ in range(180):
        http.wait(2)
        if kind == "kling":
            row = http.call(endpoint + "/images/generations/" + task, head)["data"]
            state = row["task_status"]
            if state == "succeed":
                return row["task_result"]["images"][0]["url"]
        elif kind == "bfl":
            row = http.call(endpoint + "/get_result?id=" + task, head)
            state = row["status"]
            if state == "Ready":
                return row["result"]["sample"]
        elif kind == "fal":
            path = endpoint + "/" + "/".join(model.split("/")[:2]) + "/requests/" + task
            state = http.call(path + "/status", head)["status"]
            if state == "COMPLETED":
                return http.call(path, head)["images"][0]["url"]
        else:
            row = http.call(endpoint + "/predictions/" + task, head)
            state = row["status"]
            if state == "succeeded":
                output = row["output"]
                return output[0] if isinstance(output, list) else output
        if state.lower() in ("error", "failed", "canceled", "cancelled", "content moderated", "request moderated"):
            raise ValueError(f"生成图片失败，任务号 {task}")
    raise ValueError(f"请到供应商控制台核对任务 {task}，未重复提交")


def _image(backend, prompt, size, refs):
    wire, base, model = backend.wire_protocol, backend.endpoint, backend.request_model
    kind = wire.split(".")[0]
    head = http.auth(wire, env_value(backend.api_key_env))
    if len(refs) > FAMILIES[wire].refs:
        raise ValueError("当前协议不支持这些参考图，请减少数量或更换模型")
    if sum(p.stat().st_size for p in refs) > 64 * 1024**2:
        raise ValueError("单次参考图合计超过 64 MB，请减少素材")
    w, h = map(int, size.lower().replace("*", "x").split("x"))
    ratio = f"{w//gcd(w,h)}:{h//gcd(w,h)}"
    def send(path, data, extra=None):
        return http.call(base + path, {**head, **(extra or {})}, data)
    if kind == "bailian-image":
        task = send("/services/aigc/text2image/image-synthesis", dict(model=model, input={"prompt": prompt},
                    parameters={"size": f"{w}*{h}", "n": 1}), {"X-DashScope-Async": "enable"})
        task_id = http.token(task["output"]["task_id"])
        for _ in range(180):
            http.wait(2)
            row = http.call(base+"/tasks/"+task_id, head)["output"]
            if row.get("task_status") == "SUCCEEDED":
                return _download(row["results"][0]["url"])
            if row.get("task_status") in ("FAILED", "CANCELED", "UNKNOWN"):
                raise ValueError("百炼异步图片任务失败，请检查原任务 " + task_id)
        raise ValueError("百炼任务仍在处理中，请查询原任务 " + task_id)
    if kind == "imagen":
        obj = send(f"/models/{model}:predict", {"instances": [{"prompt": prompt}],
                   "parameters": {"sampleCount": 1, "aspectRatio": ratio}})
        return _download(obj["predictions"][0]["bytesBase64Encoded"])
    if kind == "bailian":
        media = [{"image": http.data_uri(path) if path.stat().st_size <= 5 * 1024**2 else
                  http.oss(base, head, model, path)} for path in refs]
        headers = {"X-DashScope-OssResourceResolve": "enable"} if any(
            part["image"].startswith("oss://") for part in media) else {}
        content = [*media, {"text": prompt}]
        data = send("/services/aigc/multimodal-generation/generation",
                    dict(model=model, input={"messages": [{"role": "user", "content": content}]},
                         parameters={"size": f"{w}*{h}", "n": 1}), headers)
        parts = data["output"]["choices"][0]["message"]["content"]
        return _download(next(p["image"] for p in parts if p.get("image")))
    if kind == "google":
        parts = [{"inlineData": {"mimeType": "image/png", "data": http.data_uri(p).split(",")[1]}} for p in refs]
        parts.append({"text": prompt})
        cfg = {"responseModalities": ["TEXT", "IMAGE"], "imageConfig": {"aspectRatio": ratio}}
        obj = send(f"/models/{model}:generateContent", {"contents": [{"parts": parts}], "generationConfig": cfg})
        return _download(next(p["inlineData"]["data"] for p in obj["candidates"][0]["content"]["parts"]
                              if "inlineData" in p and not p.get("thought")))
    if kind == "minimax":
        payload = dict(model=model, prompt=prompt, aspect_ratio=ratio, n=1, response_format="url")
        if refs:
            payload["subject_reference"] = [{"type": "character", "image_file": http.data_uri(refs[0])}]
        return _download(send("/image_generation", payload)["data"]["image_urls"][0])
    if kind in ("kling", "bfl", "replicate", "fal"):
        if kind == "kling":
            job = send("/images/generations", dict(model_name=model, prompt=prompt, aspect_ratio=ratio, n=1,
                       **({"image": http.data_uri(refs[0]).split(",")[1]} if refs else {})))
        elif kind == "bfl":
            job = send("/" + model, dict(prompt=prompt, width=w, height=h))
        elif kind == "replicate":
            job = send(f"/models/{model}/predictions", {"input": {"prompt": prompt}})
        else:
            job = send("/" + model, {"prompt": prompt})
        return _download(_async_image(kind, base, head, model, job))
    if kind == "stability":
        data, hdr = http.multipart({"prompt": prompt, "aspect_ratio": ratio, "output_format": "png"})
        return http.transfer(base + "/generate/" + model, {**head, **hdr, "Accept": "image/*"}, data)
    if kind == "ideogram":
        data, hdr = http.multipart({"prompt": prompt, "aspect_ratio": ratio.replace(":", "x")})
        obj = send("/" + model + "/generate", data, hdr)
    elif kind in ("openai", "azure") and refs:
        field = "image" if len(refs) == 1 else "image[]"
        data, hdr = http.multipart(dict(model=model, prompt=prompt, size=size, n=1), [(field,p) for p in refs])
        obj = send("/images/edits", data, hdr)
    elif kind == "xai":
        body = dict(model=model, prompt=prompt, aspect_ratio=ratio)
        if refs:
            body["image"] = {"url": http.data_uri(refs[0]), "type": "image_url"}
        obj = send("/images/edits" if refs else "/images/generations", body)
    elif kind == "siliconflow":
        obj = send("/images/generations", dict(model=model, prompt=prompt, image_size=size,
                   **({"image": http.data_uri(refs[0])} if refs else {})))
        return _download(obj["images"][0]["url"])
    else:
        data = dict(model=model, prompt=prompt, size=size, n=1)
        if kind == "ark":
            data.pop("n")
            data.update(watermark=False, response_format="url")
            if refs:
                data["image"] = [http.data_uri(p) for p in refs]
        obj = send("/images/generations", data)
    row = obj["data"][0]
    return _download(row.get("b64_json") or row.get("url"))


def image(backend, prompt, size, refs, destination):
    from PIL import Image, ImageOps
    from little_crew.runtime.node_workflow_media import MAX_FRAME_PIXELS
    try:
        data = _image(backend, prompt, size, refs)
        http.checkpoint()
        with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as result:
            if result.width * result.height > MAX_FRAME_PIXELS or getattr(result, "is_animated", False):
                raise ValueError("返回的图片尺寸过大或不是静图")
            destination.parent.mkdir(exist_ok=True, parents=True)
            with TemporaryDirectory(dir=destination.parent) as folder:
                path = Path(folder) / "frame.png"
                ImageOps.exif_transpose(result).save(path, "PNG")
                path.replace(destination)
        return destination
    except (OSError, KeyError, TypeError, IndexError, StopIteration) as exc:
        raise ValueError("原生图片接口未返回可用图片，请核对模型类型和尺寸") from exc


def audio_bytes(backend, text, voice, *, music=False):
    wire, model, base = backend.wire_protocol, backend.request_model, backend.endpoint
    kind = wire.split(".")[0]
    head = http.auth(wire, env_value(backend.api_key_env))
    if kind == "azure-speech":
        from xml.sax.saxutils import escape
        selected = voice or model
        if not re.fullmatch(r"[A-Za-z0-9._-]+", selected):
            raise ValueError("Azure 音色短名无效")
        language = "-".join(selected.split("-")[:2])
        payload = f'<speak version="1.0" xml:lang="{language}"><voice name="{selected}">{escape(text)}</voice></speak>'
        return http.transfer(base+"/cognitiveservices/v1", {**head, "Content-Type": "application/ssml+xml",
            "X-Microsoft-OutputFormat": "riff-24khz-16bit-mono-pcm", "User-Agent": "LittleCrew"}, payload.encode())
    if not music and not voice and kind not in ("fish",):
        raise ValueError("请在声音参数中填写该模型的音色 ID")
    if kind == "volc-tts":
        from uuid import uuid4
        import json
        body = {"user": {"uid": "littlecrew"}, "req_params": {"text": text, "speaker": voice,
                "audio_params": {"format": "mp3", "sample_rate": 24000}}}
        raw = http.transfer(base+"/tts/unidirectional", {**head, "X-Api-Resource-Id": model,
                            "X-Api-Request-Id": str(uuid4())}, body)
        parts = []
        for line in raw.splitlines():
            if not line.strip() or line.startswith(b"event:"):
                continue
            item = json.loads(line.removeprefix(b"data:").strip())
            if item.get("code") not in (0, 20000000):
                raise ValueError("豆包语音合成失败，请核对资源 ID 与音色")
            if item.get("data"):
                parts.append(base64.b64decode(item["data"], validate=True))
        return b"".join(parts)
    if kind == "bailian":
        payload = {"model": model, "input": {"text": text, "voice": voice, "language_type": "Auto"}}
        data = http.call(base+"/services/aigc/multimodal-generation/generation", head, payload)
        return _download(data["output"]["audio"]["url"])
    if kind == "minimax":
        if music:
            data = http.call(base+"/music_generation", head, dict(model=model, prompt=text, is_instrumental=True,
                            output_format="hex"))
        else:
            data = http.call(base+"/t2a_v2", head, dict(model=model, text=text, stream=False,
                            voice_setting={"voice_id":voice}, output_format="hex"))
        return bytes.fromhex(data["data"]["audio"])
    if kind == "elevenlabs":
        if not re.fullmatch("[A-Za-z0-9_-]+", voice):
            raise ValueError("音色 ID 无效")
        return http.transfer(base+"/text-to-speech/"+voice, head, dict(text=text, model_id=model))
    if kind == "fish":
        return http.transfer(base+"/tts", {**head, "model":model}, dict(text=text, reference_id=voice or None))
    return http.transfer(base+"/audio/speech", head, dict(model=model, input=text, voice=voice, response_format="wav"))


def audio_file(backend, ffmpeg, path, text, voice="", *, music=False):
    from little_crew.runtime.node_workflow_media import ffmpeg_run
    if not ffmpeg:
        raise ValueError("原生音频需要本机 FFmpeg 解码")
    with backend_slot(backend, backend.request_model):
        try:
            data = audio_bytes(backend, text, voice, music=music)
        except (KeyError, TypeError, IndexError) as exc:
            raise ValueError("音频响应格式异常") from exc
    with TemporaryDirectory(dir=Path(path).parent) as directory:
        source = Path(directory) / "sound"
        source.write_bytes(data)
        http.checkpoint()
        ffmpeg_run(ffmpeg, ["-protocol_whitelist", "file", "-format_whitelist", "wav,mp3,flac,ogg,aac,mov,mp4,m4a,3gp,3g2,mj2",
                            "-i", str(source), "-vn", "-ac", "1", "-ar", "48000", str(path)])
    with wave.open(str(path), "rb") as result:
        duration = result.getnframes()/result.getframerate()
    return dict(ok=True, seconds=duration, path=str(path), source=backend.request_model)
