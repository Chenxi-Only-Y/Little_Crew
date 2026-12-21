"""Finalise generated stills before publication, visual inspection and caching."""
from __future__ import annotations

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

from little_crew.runtime.node_workflow_media import media_path, publish_media, render_references


def frame_dimensions(node):
    """One requested size for professional stills, independent of optional references."""
    params = node.get("params", {})
    service = str(params.get("imageService", ""))
    if node.get("freeCreation") or node.get("output") != "shot.image" or service.startswith("comfyui:"):
        return {}
    # Keep the existing edit and local latent defaults. Never infer aspect from a reference.
    width = 1536 if service.startswith("registry-image:") else 768
    return {"width": params.get("width", width), "height": params.get("height", 1024)}


def _target(params, native):
    size = (params.get("width", native[0]), params.get("height", native[1]))
    if any(type(n) is not int or not 1 <= n <= 8192 for n in size) or size[0] * size[1] > 32_000_000:
        raise ValueError("首帧目标尺寸无效，请核对宽高。")
    return size


def validate_region(region):
    """Coordinates in thousandths of the immutable original, left/top/right/bottom."""
    if (not isinstance(region, list) or len(region) != 4 or
            any(type(n) is not int or not 0 <= n <= 1000 for n in region)):
        raise ValueError("请在原图上框选修复区域。")
    l, t, r, b = region
    if min(r - l, b - t) < 20 or (r - l) * (b - t) > 800000:
        raise ValueError("选区太小或超过画面八成，请重新框选或改用整图返工。")
    return region


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def bind_patch(node, source, root, revision, region):
    from PIL import Image

    if (node["output"] != "shot.image" or node.get("frame") or
            source["value"].get("frameSource", "generated") != "generated"):
        raise ValueError("框选修复仅适用于当前节点生成的图片。")
    validate_region(region)
    path = media_path(root, source["value"]["image"])
    with Image.open(path) as image:
        if image.size != _target(node["params"], image.size):
            raise ValueError("原版与请求画幅不同，请先将宽高设为原版尺寸或使用整图返工。")
        if min(image.size) < 32:
            raise ValueError("图片分辨率过低，无法框选修复。")
    return {"region": region, "revision": revision, "file": path.name, "sha256": _digest(path)}


def bind_anchor(source, root, revision):
    path = media_path(root, source["value"]["image"])
    anchor = {"file": path.name, "sha256": _digest(path), "revision": revision}
    review = source["value"].get("visualReview") or {}
    contract = review.get("contract") or {}
    cast = contract.get("cast") or []
    if len(cast) == 1 and any(
            row.get("checkId") == "identity" and row.get("fault") == "wrong_identity"
            and row.get("subject") == cast[0] and row.get("visibility") == "visible"
            and row.get("severity") in ("major", "critical", "blocker") and row.get("impact") != "U"
            for row in review.get("findings", [])):
        from little_crew.runtime.frame_character_evidence import targets
        refs = targets(contract).get(cast[0], []) if contract.get("references") else []
        images = (review.get("inputs") or {}).get("images") or []
        if (len(refs) == 1 and len(images) >= refs[0] and images[0].get("sha256") == anchor["sha256"]
                and (digest := images[refs[0] - 1].get("sha256")) and len(digest) == 64):
            anchor["rejectedIdentity"] = {"name": cast[0], "sha256": digest}
    return anchor


def correction_reference(anchor, cast, labels, paths):
    """Use a replacement portrait only when a saved, single-person mismatch has a new binding."""
    old = (anchor or {}).get("rejectedIdentity")
    if not old or cast != [old["name"]] or len(labels) != len(paths):
        return None
    from little_crew.runtime.frame_character_evidence import targets
    people = targets({"references": labels})
    refs = people.get(old["name"], [])
    if len(people) != 1 or len(refs) != 1:
        return None
    digest = _digest(paths[refs[0] - 2])
    if digest not in (old["sha256"], anchor["sha256"]):
        return dict(name=old["name"], ref=refs[0], sha256=digest)
    return None


def _selected(source, finding):
    if not finding or finding["report"] != "visualReview":
        return []
    rows = source["value"]["visualReview"]["findings"]
    index = finding["index"]
    selected = rows if index == "all" else [rows[i] for i in index] if isinstance(index, list) else [rows[index]]
    return [row for row in selected if row.get("severity") != "uncertain"
            and row.get("impact") != "U" and row.get("visibility") not in ("unknown", "hidden")]


def repair_scope(source, finding):
    """Only saved, selected checks can change the generation constraints."""
    labels = {"camera":"景别与机位", "gaze":"视线", "identity":"人物外貌", "setting":"空间关系", "occlusion":"前景遮挡",
              "wardrobe":"服装造型", "anatomy":"肢体", "opening":"开场动作", "light":"光照",
              "style":"画风", "detail":"局部细节", "user":"指定要求"}
    cues = {("camera","too_wide"):"收紧取景至原分镜景别", ("camera","too_tight"):"拉开取景至原分镜景别",
            ("setting","reversed"):"恢复开场指定的前后遮挡", ("gaze","reversed"):"只校正头部和眼睛朝向",
            ("light","on"):"恢复分镜指定的开场光源状态", ("light","off"):"恢复分镜指定的开场光源状态"}
    rows = _selected(source, finding)
    report = source["value"].get("visualReview") or {}
    layout = ((report.get("contract") or {}).get("direction") or {}).get("layout") or {}
    from little_crew.runtime.frame_layout import gate_defect, zoom_issue
    if layout.get("kind") == "overlap":
        from little_crew.runtime.frame_occlusion import correction
        from little_crew.runtime.frame_acceptance import evidence_issue
        if issue := evidence_issue(report, report["contract"]):
            return dict(targets=[], corrections=[], reframe=False, repairBlocked=issue)
        for fault in ("reversed", "wrong_pose", "missing", "distorted"):
            cues["occlusion", fault] = correction(layout)
    if "geometry" in report and (issue := zoom_issue(report, layout, rows)):
        return dict(targets=[], corrections=[], reframe=False, repairBlocked=issue)
    if layout.get("gatePattern") == "regular/v1" and any(gate_defect(row) for row in rows):
        cues["setting", "distorted"] = "沿同一门扇补齐错位或缺失的竖杆，延续相邻杆距与透视，保持人物站位和自然遮挡"
    targets = [labels[row["checkId"]] for row in rows if row.get("checkId") in labels]
    changes = [cues[key] for row in rows if (key := (row.get("checkId"),row.get("fault"))) in cues]
    scope = dict(targets=list(dict.fromkeys(targets)), corrections=list(dict.fromkeys(changes)),
                 reframe=reframe_requested(source, finding))
    if scope["reframe"]:
        from little_crew.runtime.frame_layout import adjustment
        if change := adjustment(source["value"]["visualReview"], rows):
            scope["adjustment"] = change
    return scope


def reframe_requested(source, finding):
    """Only confirmed camera corrections from the saved review can release framing."""
    import re
    for row in _selected(source, finding):
        if row.get("checkId"):
            if (row["checkId"] == "camera" and row.get("visibility") == "visible"
                    and row.get("fault") in ("too_wide", "too_tight")):
                return True
            contract = source["value"]["visualReview"].get("contract") or {}
            if (contract.get("direction") or {}).get("layout") and row["checkId"] not in ("camera", "user"):
                continue
        for clause in re.split(r"[，。；,;\n]", row.get("suggestion") or ""):
            if re.search(r"不改|不变|保持|保留|锁定|维持|沿用|不要|无需|不得|不应|禁止", clause):
                continue
            if (re.search(r"调整|更改|改为|换成|改成|改用|重新|改回|切换|变为|拉近|推近|拉远|移至|纠正|重构", clause)
                    and re.search(r"构图|机位|焦距|景别|特写|远景|近景|中景|全景|仰拍|俯拍|平拍|镜头角度", clause)):
                return True
    return False


def attach_anchor(request, anchor, root):
    """Append without renumbering identity, location or prop references."""
    path = media_path(root, anchor["file"])
    if _digest(path) != anchor["sha256"]:
        raise ValueError("返工原图发生变化，请重新选择版本。")
    order = render_references(request)
    # Reframing is the only operation where the old composition is negative
    # evidence. Keep the source for comparison, never take a guide slot with it.
    if not anchor.get("reframe") and path.name not in order and len(order) < anchor.get("limit", 0):
        request["linkedReferenceImages"] = [*request.get("linkedReferenceImages", []), path.name]
        request["requireReferenceImages"] = True
        order = render_references(request)
    linked = path.name in order
    label = f"图片 {order.index(path.name) + 1} 是返工原图，按此图锁定构图。" if linked else ""
    if anchor.get("reframe") and linked:
        label = f"图片 {order.index(path.name) + 1} 是返工原图，按已选意见修正构图，人物身份必须一致。"
    scope = "、".join(anchor.get("targets", []))
    direction = "；".join(anchor.get("corrections", []))
    if anchor.get("reframe"):
        request["prompt"] += ("\n重新取景：" + label + (f"仅调整{scope}。" if scope else "")
                              + (direction or "按分镜调整景别与机位")
                              + "。保留人物身份、开场动作、空间前后关系和光照。")
        return order
    restriction = "保持原机位、焦距、景别、人物在画面中的位置和大小。"
    request["prompt"] += (
        "\n返工范围：" + label + ("仅调整" + scope + "。" if scope else "仅修正指定问题。")
        + (direction + "。" if direction else "") + restriction +
        "除明确要求修改的部分外，保持地平线、背景布局与光照。人物五官、脸型、年龄和体型沿用对应人物参考。"
        "穿戴、动作、持物以本镜开场为准，不照搬原图中的错误。不得添加拼图、边框或文字。"
    )
    return order


def attach_source(request, patch, root):
    path = media_path(root, patch["file"])
    if _digest(path) != patch["sha256"]:
        raise ValueError("返工原图已更改，请重新选择版本。")
    order = render_references(request)
    if path.name not in order:
        request["linkedReferenceImages"] = [*request.get("linkedReferenceImages", []), path.name]
    request["requireReferenceImages"] = True
    order = render_references(request)
    coords = "、".join(f"{n / 10:g}%" for n in patch["region"])
    request["prompt"] += (
        f"\n图片 {order.index(path.name) + 1} 是本次返工原图。严格沿用原图的机位、构图、比例和主体位置。"
        f"只修复矩形内的问题，左、上、右、下边界分别为 {coords}，从左上角起算。"
        "输出与原图对齐的完整单幅画面，不裁切、不放大、不绘制框线。"
    )
    return order


def fit_mode(source, size):
    """Keep the whole composition when a centre crop would discard over 20%."""
    w, h = source
    tw, th = size
    a, b = w * th, h * tw
    if abs(a - b) <= max(w, h):
        return "resize" if tuple(source) != tuple(size) else "native"
    return "cover" if min(a, b) * 5 >= max(a, b) * 4 else "contain"


def format_receipt(received, output, requested=None):
    """Compare wire size separately from area changed by the final canvas fit."""
    mode = fit_mode(received, output)
    info = dict(received=list(received), output=list(output), fit=mode,
                adjusted=tuple(received) != tuple(output))
    if requested:
        info.update(requested=list(requested), requestMatched=tuple(received) == tuple(requested))
    if mode in ("contain", "cover"):
        a, b = received[0] * output[1], received[1] * output[0]
        info["paddingPercent" if mode == "contain" else "cropPercent"] = round(100 * abs(a - b) / max(a, b), 1)
    return info


def padded_format(fmt):
    """Older receipts used padded contain for every aspect mismatch."""
    if not fmt.get("adjusted") or fmt.get("region"):
        return False
    if "fit" in fmt:
        return fmt if fmt["fit"] == "contain" else False
    w, h = fmt["received"]
    tw, th = fmt["output"]
    return fmt if abs(w * th - h * tw) > max(w, h) else False


def _fit(image, size):
    from PIL import Image, ImageFilter, ImageOps

    if image.size == size:
        return image
    mode = fit_mode(image.size, size)
    if mode == "cover":
        return ImageOps.fit(image, size, Image.Resampling.LANCZOS)
    if mode == "resize":
        return image.resize(size, Image.Resampling.LANCZOS)
    bg = ImageOps.fit(image, size, Image.Resampling.LANCZOS).filter(
        ImageFilter.GaussianBlur(max(2, min(size) / 40)))
    fg = ImageOps.contain(image, size, Image.Resampling.LANCZOS)
    bg.paste(fg, ((size[0] - fg.width) // 2, (size[1] - fg.height) // 2))
    return bg


def _blend(original, candidate, region):
    from PIL import Image, ImageDraw, ImageFilter

    box = tuple(round(n * original.size[i % 2] / 1000) for i, n in enumerate(region))
    w, h = box[2] - box[0], box[3] - box[1]
    if min(w, h) < 1:
        raise ValueError("选区没有可用像素。")
    margin = min(16, min(w, h) // 12)
    alpha = Image.new("L", (w, h), 255)
    if margin:
        ImageDraw.Draw(alpha).rectangle((0, 0, w-1, h-1), outline=0, width=margin)
        alpha = alpha.filter(ImageFilter.GaussianBlur(margin / 2))
    # Crop the alpha too. Feathering must never change even one pixel outside the box.
    original.paste(candidate.crop(box), box, alpha)
    return original


def _outside_digest(image, region):
    """Hash the four non-overlapping strips outside the authorized rectangle."""
    x, y, right, bottom = (round(n * image.size[i % 2] / 1000) for i, n in enumerate(region))
    w, h = image.size
    digest = hashlib.sha256()
    for box in ((0, 0, w, y), (0, bottom, w, h), (0, y, x, bottom), (right, y, w, bottom)):
        digest.update(image.crop(box).tobytes())
    return digest.hexdigest()


def publish_frame(run, path: Path):
    from PIL import Image, ImageOps

    root = run.directory()
    patch = run.frame_patch
    try:
        with Image.open(path) as image:
            raw = ImageOps.exif_transpose(image).convert("RGB")
        parameters = run.generation_details[-1]["parameters"] if run.generation_details else run.params
        size = _target(parameters, raw.size)
        info = {"received": list(raw.size), "output": list(size), "adjusted": size != raw.size}
        if patch:
            source = media_path(root, patch["file"])
            if _digest(source) != patch["sha256"]:
                raise ValueError("返工期间原图发生变化，请核实原版本。")
            with Image.open(source) as original:
                canvas = original.convert("RGB")
            size = _target(run.params, canvas.size)
            if canvas.size != size:
                raise ValueError("原版画幅已变化，无法安全合并。")
            info.update(output=list(size), adjusted=size != raw.size, region=patch["region"],
                        sourceRevision=patch["revision"])
            # The candidate is aligned to the original coordinate grid. Only the requested area is read.
            before = _outside_digest(canvas, patch["region"])
            result = _blend(canvas, raw.resize(size, Image.Resampling.LANCZOS), patch["region"])
        else:
            requested = (parameters["width"], parameters["height"]) if "width" in parameters and "height" in parameters else None
            info = format_receipt(raw.size, size, requested)
            result = _fit(raw, size)
        if result.size != size:
            raise ValueError("首帧画幅校验失败。")
        with TemporaryDirectory(dir=root) as directory:
            file = Path(directory) / "frame.png"
            result.save(file, "PNG")
            if patch:
                with Image.open(file) as saved:
                    if _outside_digest(saved, patch["region"]) != before:
                        raise ValueError("选区外像素发生变化，已中止保存。")
                info["outsideSha256"] = before
            url = publish_media(root, file, ".png")
        if run.generation_details:
            run.generation_details[-1]["frameFormat"] = info
        return url
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("无法读取或保存首帧，请核对出图结果。") from exc
