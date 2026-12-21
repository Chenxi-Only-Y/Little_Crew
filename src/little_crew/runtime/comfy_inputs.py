"""Trusted local canvas images only. Keep base latents and auxiliary references distinct."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from uuid import uuid4

from little_crew.runtime import comfy_plugin


def options(edit, *, professional):
    mode = edit.get("comfyInput", "text")
    if mode not in ("text", "image", "layout", "multi") or not comfy_plugin.selected(edit.get("imageService")):
        raise ValueError("请先选择 ComfyUI 工作流和有效的输入方式。")
    if mode == "text":
        if "comfyStrength" in edit:
            raise ValueError("纯文生图不使用底图强度。")
        return {}
    if mode == "layout" and (not professional or edit.get("inputMode") == "manual"):
        raise ValueError("分镜构图需要连接镜头表的专业首帧节点。")
    strength = edit.get("comfyStrength", 42 if mode == "layout" else 55)
    if type(strength) is not int or not 5 <= strength <= 90:
        raise ValueError("底图保留强度需在 5% 到 90% 之间。")
    return {"comfyInput": mode, "comfyStrength": strength}


def reference_count(edit, labels):
    from little_crew.runtime.node_workflow_media import uploaded_images
    images = {"character.anchor_set", "scene.image", "prop.image", "shot.image"}
    return (len(uploaded_images(edit)) + len(edit.get("seriesReferenceIds", ()))
            + sum(label in images for label in labels))


def validate(mode, count, storyboard, recipe):
    if mode not in recipe["inputModes"]:
        if mode == "multi":
            raise ValueError("此工作流不支持多图参考，请选择支持多图的 Krea 2 工作流。")
        raise ValueError("此工作流不支持所选取材方式，请检查画幅和输入类型。")
    if mode == "multi" and not 2 <= count <= recipe["maxImages"]:
        raise ValueError("多图参考需要 2–3 张不同的图片，第一张作底图，其余作辅助参考。")
    if mode == "layout" and count > recipe["layoutReferences"]:
        raise ValueError(f"此工作流的分镜构图最多可带 {recipe['layoutReferences']} 张参考图，请调整输入。")
    if count and mode == "text":
        raise ValueError("当前取材方式无法使用参考图，请切换为「参考图重绘」或调整连线。")
    if mode == "image" and count != 1:
        raise ValueError("参考图重绘需要恰好一张图片，请在上传、系列资产或上游连线中保留一张。")
    if mode == "layout" and not storyboard:
        raise ValueError("分镜构图需要接入镜头表。")


def capacity(mode, recipe):
    return {"text": 0, "image": 1, "multi": recipe["maxImages"],
            "layout": 1 + recipe["layoutReferences"]}[mode]


def validate_size(params, recipe):
    if params.get("comfyInput") == "layout" or (
            params.get("comfyInput") in ("image", "multi") and {"width", "height"}.intersection(params)):
        if any(params.get(key, recipe[key]) % 16 for key in ("width", "height")):
            raise ValueError("ComfyUI 底图宽高需为 16 的倍数，请调整工作流尺寸。")


def reference_size(path, width, height):
    """Keep the source framing within the workflow's pixel budget and long edge."""
    from math import sqrt
    from PIL import Image

    with Image.open(path, formats=["PNG", "JPEG", "WEBP"]) as src:
        w, h = src.size
        if src.getexif().get(274) in (5, 6, 7, 8):
            w, h = h, w
    scale = min(max(width, height) / max(w, h), sqrt(width * height / (w * h)))
    # Quantize the long edge first to avoid introducing a large matte on wide or tall frames.
    long = int(max(w, h) * scale) // 16 * 16
    short = round(long * min(w, h) / max(w, h) / 16) * 16
    if long * short > width * height:
        short -= 16
    if short < 64:
        raise ValueError("参考图比例过窄，请换用适合镜头画幅的图片。")
    return (long, short) if w >= h else (short, long)


def prepare(path, width, height):
    """Normalize untrusted, already published media without stretching or clipping it."""
    from PIL import Image, ImageOps
    from little_crew.runtime.node_workflow_media import MAX_FRAME_PIXELS

    if width % 16 or height % 16:
        raise ValueError("ComfyUI 底图宽高需为 16 的倍数，请调整工作流尺寸。")
    with Image.open(path, formats=["PNG", "JPEG", "WEBP"]) as src:
        if src.width * src.height > MAX_FRAME_PIXELS or getattr(src, "is_animated", False):
            raise ValueError("请使用不超过 4000 万像素的静态底图。")
        oriented = ImageOps.exif_transpose(src).convert("RGBA")
        if not round(min(width / oriented.width, height / oriented.height) * min(oriented.size)):
            raise ValueError("参考图比例过窄，请换用适合镜头画幅的图片。")
        resized = ImageOps.contain(oriented, (width, height), method=Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", (width, height), (180, 180, 180))
        canvas.paste(resized, ((width - resized.width) // 2, (height - resized.height) // 2), resized)
        data = BytesIO()
        canvas.save(data, format="PNG")
        return data.getvalue()


def upload(base, data, request):
    digest = sha256(data).hexdigest()
    name = digest + ".png"
    boundary = uuid4().hex
    parts = []
    for key, value in (("type", "input"), ("subfolder", "LittleCrew"), ("overwrite", "false")):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{name}"\r\nContent-Type: image/png\r\n\r\n'.encode())
    parts.extend((data, f"\r\n--{boundary}--\r\n".encode()))
    ack = request(base, "/upload/image", b"".join(parts), boundary=boundary)
    if ack.get("type") != "input" or ack.get("name") != name or ack.get("subfolder") != "LittleCrew":
        raise ValueError("ComfyUI 返回的底图路径不匹配，未提交出图。")
    return "LittleCrew/" + name


VISION_NODE = "TextEncodeQwenImageEditPlus"


def bind(graph, slots, filename, strength, *, extras=0):
    """Replace just the empty latent. Reuse the exact VAE used by the decoder."""
    if type(strength) is not int or not 5 <= strength <= 90:
        raise ValueError("底图保留强度无效。")
    load = str(1 + max(int(k) for k in graph))
    decode = graph[slots["save"]]["inputs"]["images"][0]
    vae = graph[decode]["inputs"]["vae"]
    graph[load] = {"class_type": "LoadImage", "inputs": {"image": filename}}
    graph[slots["latent"]] = {"class_type": "VAEEncode", "inputs": {"pixels": [load, 0], "vae": vae}}
    sampler = graph[slots["sampler"]]["inputs"]
    sampler["denoise"] = (100 - strength) / 100
    loaders = [load]
    # Keep base geometry in the VAE. Encode auxiliary images through the Krea 2
    # visual encoder without injecting their spatial latents into the output.
    if extras:
        loaders.extend(bind_visual(graph, slots, extras))
    return loaders


def bind_visual(graph, slots, count):
    """Attach auxiliary images to the visual encoder without changing the initial latent."""
    if type(count) is not int or count not in (1, 2):
        raise ValueError("视觉参考需要一至两张图片。")
    text = graph[slots["prompt"]]["inputs"]
    links = {"clip": text["clip"], "prompt": text["text"]}
    loaders = []
    for i in range(count):
        key = str(1 + max(map(int, graph)))
        graph[key] = {"class_type": "LoadImage", "inputs": {"image": ""}}
        loaders.append(key)
        links[f"image{i + 1}"] = [key, 0]
    graph[slots["prompt"]] = {"class_type": VISION_NODE, "inputs": links}
    return loaders
