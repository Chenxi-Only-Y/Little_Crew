"""Resolve an explicit local image request against validated canvas recipes."""
from __future__ import annotations

import re

from little_crew.runtime import comfy_plugin as plugin, director_capabilities


def _shape(item):
    w, h = item["width"], item["height"]
    return "landscape" if w > h else "portrait" if w < h else "square"


def _named(items, message):
    # A preset name often contains its parent name. Count only independent mentions.
    text = message.casefold()
    hits = []
    for item in sorted(items, key=lambda row: len(row["title"]), reverse=True):
        title = item["title"].casefold()
        if title and title in text:
            hits.append(item)
            text = text.replace(title, "\0")
    return hits


def choose(harness, intent, message, count, ask, *, layout=False, current=None):
    """Respect pins, then filter by input, canvas and live dependencies. No first-item fallback."""
    items = plugin.choices()
    if not items:
        return ask("请在设置中安装并启用 ComfyUI 插件。未切换到云端。")
    specified = intent.get("imageService")
    requested = director_capabilities.model_id(items, specified)
    ids = set(re.findall(r"comfyui:[a-zA-Z0-9-]+", message))
    if ids - {o["id"] for o in items}:
        return ask("指定工作流未安装或版本已变化，请重新选择。")
    matches = [o for o in items if o["id"] in ids] if ids else _named(items, message)
    if len(matches) > 1 or matches and specified and requested != matches[0]["id"]:
        return ask("请指定一个 ComfyUI 工作流版本。")
    if matches:
        items = matches
    elif specified:
        items = [o for o in items if o["id"] == requested]
        if not items:
            return ask("没有找到指定的 ComfyUI 工作流版本，请重新选择。")
    elif current and not re.search(r"krea[ -]?2|sdxl", message, re.I):
        items = [o for o in items if o["id"] == current]
        if not items:
            return ask("原工作流不可用，请重新选择版本。")
    if not ids and re.search(r"krea[ -]?2", message, re.I):
        items = [o for o in items if o.get("model") == "krea2-turbo"]
        if not items:
            return ask("请先导入并检查 Krea 2 工作流。")
    if not ids and re.search(r"sdxl", message, re.I):
        items = [o for o in items if o.get("model") == plugin.MODEL]
        if not items:
            return ask("请核对指定的 SDXL 工作流。")
    mode = "multi" if count > 1 else "image" if count else "text"
    if layout:
        mode = "multi" if count else "layout"
        items = [o for o in items if "layout" in o["inputModes"] and o["layoutReferences"] >= count]
        if not items:
            return ask("没有支持该画幅和参考图数量的分镜构图工作流。请调整输入或工作流版本。")
    items = [o for o in items if mode in o["inputModes"] and o["maxImages"] >= count]
    if not items:
        return ask(f"指定工作流无法同时使用 {count} 张图片。请换用支持多图的工作流，或减少素材。")
    shape = intent.get("comfyShape")
    if shape and (layout or not count):
        items = [o for o in items if _shape(o) == shape]
        if not items:
            return ask("没有符合指定画幅的 ComfyUI 工作流。请调整画幅或导入对应工作流。")
    def clarify(options):
        from little_crew.runtime.comfy_profiles import caution
        notes = [o["title"] + " · " + caution(o) for o in options[:3] if layout and o.get("layoutTrial")]
        return ask("\n".join(["有多个适用的工作流，请选择一个版本。", *notes]),
                   [(o["title"], f"用 ComfyUI 的 {o['id']} 继续") for o in options[:3]])
    if layout and len(items) > 1 and not (specified or matches or current):
        from little_crew.runtime.comfy_workflows import layout_preference
        preferred = layout_preference()
        if preferred and any(o["id"] == preferred for o in items):
            items = [o for o in items if o["id"] == preferred]
    from little_crew.runtime.comfy_profiles import continuity_candidates, reference_need
    if layout:
        items = continuity_candidates(items, intent)
    # Keep a conversation turn bounded even if the user has hundreds of versions.
    if len(items) > 8:
        return clarify(items)
    for_series = layout and reference_need(intent) > 0
    ready = []
    for item in items:
        probe = "multi" if for_series and item["layoutReferences"] else mode
        if harness.service_ready(plugin.probe_key(item["id"], probe)):
            ready.append(item)
    if not ready:
        return ask("当前没有可执行的匹配工作流，请检查 ComfyUI 连接、节点和权重。未改用其他模型。")
    if len(ready) > 1:
        return clarify(ready)
    return ready[0]


def frame_inputs(plan, key, edit):
    from little_crew.runtime import comfy_inputs
    labels = [] if edit.get("inputMode") == "manual" else [
        edge["label"] for edge in plan["edges"] if edge["to"] == key]
    return comfy_inputs.reference_count(edit, labels), "shot.list" in labels


def configure_frame(harness, context, plan, operations, targets, attachments, message, ask):
    """Offer a reversible settings change to exactly one selected frame. Never dispatch."""
    from little_crew.runtime import comfy_inputs
    if (not operations or len(operations) != 1 or operations[0].get("op") != "edit"
            or set(operations[0]) - {"op", "nodeId", "patch"}
            or any(a.get("kind") != "node" for a in attachments)):
        return ask("请选中一个已有图片或镜头首帧，只调整该节点的 ComfyUI 工作流与取材。")
    op = operations[0]
    key = op.get("nodeId")
    node = next((n for n in plan["nodes"] if n["id"] == key), None)
    if not node or node["artifact"] != "shot.image" or set(targets or [context.get("selected")]) != {key}:
        return ask("请选中或 @ 要调整的一个图片或镜头首帧。")
    patch = op.get("patch")
    if not isinstance(patch, dict) or not patch or set(patch) - {"imageService", "comfyInput", "comfyStrength"}:
        return ask("只支持调整工作流、取材方式和底图强度。")
    edit = (context.get("edits") or {}).get(key, {})
    if edit.get("adoptReference") or edit.get("mediaRevision"):
        return ask("这个节点正在直接使用已有产物，请先切回生成模式。")
    count, storyboard = frame_inputs(plan, key, edit)
    mode = patch.get("comfyInput", edit.get("comfyInput")) or (
        "multi" if count > 1 else "image" if count else "text")
    intent = {"imageService": patch.get("imageService")}
    current = edit.get("imageService")
    choice = choose(harness, intent, message, count, ask, layout=mode == "layout",
                    current=current if plugin.selected(current) else None)
    if choice.get("kind") == "clarification":
        return choice
    update = {"imageService": choice["id"], "comfyInput": mode if mode != "text" else None}
    if "comfyStrength" in patch:
        update["comfyStrength"] = patch["comfyStrength"]
    elif edit.get("comfyInput") == mode and "comfyStrength" in edit:
        update["comfyStrength"] = edit["comfyStrength"]
    try:
        comfy_inputs.validate(mode, count, storyboard, choice)
        comfy_inputs.options({**update, "comfyInput": mode}, professional=not node.get("freeCreation"))
        comfy_inputs.validate_size({**edit, "comfyInput": mode}, choice)
    except ValueError as exc:
        return ask(str(exc))
    return [dict(op, patch=update)]


def collect(harness, context, plan, attachments, targets, intent, ask):
    """Pin only media actually attached in this turn, in the user's order."""
    if not 2 <= len(attachments) <= 3 or intent.get("sourceKind") not in (None, "image"):
        return ask("多图参考需要 2–3 张图片。第一张用作底图，其余图片引导外观。")
    nodes = {n["id"]: n for n in plan["nodes"]}
    refs = []
    for item in attachments:
        if item.get("kind") == "node":
            key = item.get("nodeId")
            if key not in targets or nodes.get(key, {}).get("engine") != "image":
                return ask("请只引用要用于本轮重绘的图片节点。")
            item = harness.current_media(context, plan, nodes[key])
        if (not item or item.get("kind") != "image"
                or not re.fullmatch(r"/v1/workflow-media/[a-f0-9]{32}\.png", item.get("url", ""))):
            return ask("有参考图尚未就绪或已过期，请核对引用或重新上传。")
        refs.append(item)
    if intent.get("sourceId") and intent["sourceId"] != attachments[0].get("nodeId"):
        return ask("底图与第一份素材不一致，请把底图排在第一位。")
    if len({r["url"] for r in refs}) != len(refs):
        return ask("多图参考中存在重复图片，请保留不同的素材。")
    return {**refs[0], "auxiliary": refs[1:]}
