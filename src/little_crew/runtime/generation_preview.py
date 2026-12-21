"""Read-only projection of a confirmed graph. No engine execution or media uploads."""
from __future__ import annotations

from math import isfinite

from little_crew.runtime.shot_handoff import resolve_opening
from little_crew.runtime.canvas_models import (
    REGISTRY_IMAGE, REGISTRY_VIDEO, REFERENCE_PROMPT_PRODUCTS, registered_image_backend, registered_video_backend,
)
from little_crew.runtime.engine_canvas import engine_workflow, video_render_profile
from little_crew.runtime.generation_intent import ShotIntent, check_mentions
from little_crew.runtime.node_workflow_media import uploaded_images
from little_crew.runtime.workflow_engines.video import cloud_detail, prepare_shot


def generation_preview(body: dict) -> dict:
    plan, workflow = engine_workflow(body, validate_dispatch=False)
    target = workflow["target"]
    node = next((n for n in workflow["nodes"] if n["id"] == target), None)
    if not node or node.get("engine") not in ("image", "video") or node.get("adoptReference"):
        raise ValueError("请选择需要生成的图片或视频节点")
    params = node["params"]
    inputs = [edge for edge in workflow["edges"] if edge["to"] == target]
    labels = {edge["label"] for edge in inputs}
    titles = {row["id"]: row["title"] for row in plan["nodes"]}
    shot = body.get("shot") or {}
    if not isinstance(shot, dict):
        raise ValueError("镜头信息无效")
    if not labels.intersection({"shot.list", "shot.image"}):
        shot = {}
    if shot and (identity := node.get("shotIdentity")) and shot.get("shotId") != identity["id"]:
        raise ValueError("镜头表与节点不匹配，请更新分镜")
    number = params.get("shotNumber", 1)
    previous = body.get("previousShot") if shot and "shot.list" in labels and number > 1 else None
    for row in (shot, previous):
        if row is not None and (not isinstance(row, dict) or not isinstance(row.get("direction", {}), dict)
                                or not isinstance(row.get("characters", []), list)
                                or not all(isinstance(n, str) for n in row.get("characters", []))):
            raise ValueError("镜头状态格式无效，请检查镜头表")
    layout = plan.get("shotLayout") or []
    if previous and layout and (number > len(layout) or layout[number - 2]["id"] != previous.get("shotId")):
        raise ValueError("上一镜与当前编排不匹配，请更新分镜")
    paired = None
    if node.get("pairedShot"):
        from little_crew.runtime.workflow_engines.video import prepare_pair
        # Use the same defaults as engine_node_cache._restore for older storyboards.
        defaults = dict(cameraAngle="eye_level", lensMm=50, motionAmplitude="medium", transition="cut")
        shot = {**defaults, **shot}
        following = body.get("nextShot")
        if not str(params.get("videoModel", "")).startswith(REGISTRY_VIDEO):
            raise ValueError("两镜一条需要选择云端文生视频模型")
        paired = prepare_pair(node, shot, {**defaults, **following} if isinstance(following, dict) else None)
    shot = resolve_opening(node, shot, previous)
    if shot and not (node.get("freeCreation") or node.get("frame") or node.get("inputMode") == "manual"):
        from little_crew.runtime.episode_continuity import preflight
        preflight(shot)
        if paired:
            preflight(paired[0])
    seconds = shot.get("durationSec", node.get("seconds", 4))
    if type(seconds) not in (int, float) or not isfinite(seconds) or not 0 < seconds <= 3600:
        raise ValueError("镜头时长无效")
    if paired:
        seconds = round(seconds + paired[0]["durationSec"], 3)
    images = (["系列资产"] if node.get("seriesAssetId") else []) + ["上传"] * len(uploaded_images(node))
    images.extend("系列定妆" for _ in node.get("seriesReferenceIds", ()))
    video = bool(node.get("referenceVideo"))
    direct = False
    is_clip = node["output"] == "shot.video"
    if is_clip and params.get("videoInput") == "text" and (images or video):
        raise ValueError("文生视频只接收文本，请移除上传素材或切换为按素材生成")
    if is_clip and not images and "shot.image" in labels:
        images.append("镜头首帧")
    if not is_clip and node.get("freeCreation"):
        images.extend(titles[e["from"]] for e in inputs if e["label"] == "shot.image")
    if not images or not is_clip:
        for product in ("character.anchor_set", "prop.image", "scene.image"):
            images.extend(titles[edge["from"]] for edge in inputs if edge["label"] == product)
        direct = bool(images)
    move = body.get("movement") if "previs.layouts" in labels else None
    edits = node.get("previsReferenceEdits", {}).get(shot.get("shotId")) or {}
    move = edits.get("camera_movement", move)
    warnings = []
    edit = body.get("edits", {}).get(target, {})
    active_ids = {edge["from"] for edge in inputs}
    ignored = [titles[edge["from"]] for edge in plan["edges"]
               if edge["to"] == target and edge["from"] not in active_ids]
    if ignored:
        reason = ("仅使用本节点输入" if edit.get("inputMode") == "manual" else
                  "文生视频不使用图片" if params.get("videoInput") == "text" else
                  "优先使用上传素材" if uploaded_images(node) or video else
                  "优先使用镜头首帧" if "shot.image" in labels else "当前取材设置")
        warnings.append(f"{reason}，未采用「{'、'.join(ignored)}」")
    states = body.get("inputStates")
    if isinstance(states, dict):
        for edge in inputs:
            source = edge["from"]
            if states.get(source) in ("missing", "stale"):
                message = "内容已变更" if states[source] == "stale" else "尚未就绪"
                warnings.append(f"「{titles[source]}」{message}，请核对上游产物")
    if node.get("freeCreation") and not (node.get("sourceText") or params.get("prompt") or images or video or inputs):
        warnings.append("请填写描述或添加参考素材")
    if is_clip and not str(params.get("videoModel")).startswith(REGISTRY_VIDEO) and not images and not video:
        warnings.append("缺少起始画面，运行时会先调用出图引擎")
    if node.get("freeCreation") and "script.draft" in labels:
        linked = body.get("linkedText")
        if isinstance(linked, str) and linked.strip():
            node = {**node, "sourceText": "\n".join(filter(None, (linked, node.get("sourceText"))))}
        else:
            warnings.append("上游文字尚未就绪，运行时将读取最新正文")
    if node["output"] in {"shot.image", "shot.video"}:
        from little_crew.runtime.opening_continuity import prepare_opening
        shot, notes = prepare_opening(node, shot)
        warnings.extend(notes)
    state = None
    if node["output"] == "shot.image" and shot and "shot.list" in labels:
        from little_crew.runtime.frame_state import prepare
        shot, state = prepare(shot, node, previous)
        if state:
            warnings.extend(state["warnings"])
    prepared, text = prepare_shot(node, shot, move)
    if node["output"] == "shot.image" and shot and not node.get("freeCreation"):
        from little_crew.runtime.frame_direction import compile_frame, frame_brief
        prepared["frameDecision"] = compile_frame(prepared, node, previs=bool(move))
        if node.get("firstInstant"):
            prepared["firstInstant"] = True
        from little_crew.runtime.frame_state import attach
        attach(prepared, node, state, number == 1)
        from little_crew.runtime import prompt_compiler
        brief, decisions = prompt_compiler.resolve_brief(node, frame_brief(node, prepared["frameDecision"]))
    if "shot.list" in labels and not shot:
        warnings.append("分镜尚未就绪，时间与动作将在运行时重新核对")
    if "previs.layouts" in labels and not move:
        warnings.append("白模运镜将在运行时核对")
    if params.get("promptModel") or node.get("visionModel") and node["output"] in REFERENCE_PROMPT_PRODUCTS:
        warnings.append("运行后补入模型优化内容")
    from little_crew.runtime import comfy_plugin, comfy_workflows
    recipe = None
    if not is_clip and comfy_plugin.selected(params.get("imageService")):
        from little_crew.runtime import comfy_inputs
        if node["output"] != "shot.image":
            raise ValueError("此 ComfyUI 工作流只支持图片或镜头首帧。")
        mode = params.get("comfyInput", "text")
        if mode == "layout" and shot and prepared["frameDecision"].get("layout", {}).get("mode") != "guide":
            raise ValueError("此分镜无法自动绘制底图，请调整分镜或选择参考图重绘。")
        with comfy_plugin.workflow() as default:
            _, _, recipe = comfy_workflows.resolve(params["imageService"], default)
        comfy_inputs.validate(mode, len(images), "shot.list" in labels, recipe)
        comfy_inputs.validate_size(params, recipe)
        if mode == "multi" or mode == "layout" and images:
            warnings.append("辅助图用于引导外观，不保证人物身份或服装完全一致。")
        if params.get("negativePrompt") and not recipe["negativePrompt"]:
            raise ValueError("此工作流使用零负向条件，不支持负面提示词。")
        node = {**node, "executionModel": recipe["model"], "frameGuideLimit": comfy_inputs.capacity(mode, recipe)}
    if not is_clip and str(params.get("imageService")).startswith(REGISTRY_IMAGE):
        backend = registered_image_backend(params["imageService"], node["role"], len(images))
        if getattr(backend, "request_model", None):
            node = {**node, "executionModel": backend.request_model}
            if node["output"] == "shot.image" and not node.get("freeCreation"):
                from little_crew.runtime.canvas_models import frame_reference_limit
                capacity = frame_reference_limit(backend)
                if len(images) > capacity:
                    warnings.append(f"预计使用 {len(images)} 张素材，超出当前模型的 {capacity} 张参考图上限。")
                elif len(images) == capacity and prepared["frameDecision"].get("layout", {}).get("mode") == "guide":
                    warnings.append("当前模型没有空余参考位，预计采用文字构图。")
    if is_clip and params.get("videoInput") == "text" and not str(params.get("videoModel")).startswith(REGISTRY_VIDEO):
        raise ValueError("请为文生视频节点选择支持文生视频的云端模型")
    if node["output"] in REFERENCE_PROMPT_PRODUCTS:
        for raw in (node.get("sourceText"), params.get("prompt")):
            check_mentions(raw or "", len(images), False)
    if is_clip and str(params.get("videoModel")).startswith(REGISTRY_VIDEO):
        for raw in (node.get("sourceText"), params.get("prompt")):
            check_mentions(raw or "", len(images), video)
        model, connection, _ = registered_video_backend(params["videoModel"], has_images=bool(images), has_video=video)
        size, fps = video_render_profile(node)
        data = cloud_detail(model, params, prepared, text, seconds, size, fps, tuple(images), video, direct,
                            shot.get("cameraMovement", "") if move else "", connection=connection, paired=paired,
                            auto_pair=node.get("autoPairShort", False),
                            structured=not node.get("freeCreation"))
    else:
        intent = ShotIntent(prepared, seconds, tuple(images), video)
        data = {**intent.summary(), "stage": "视频" if is_clip else "图片",
                "prompt": intent.still(text, previs=bool(move)) if node["output"] == "shot.image"
                and "frameDecision" not in prepared else text,
                "parameters": {k: params[k] for k in ("width", "height", "seed", "steps", "negativePrompt") if k in params},
                "warnings": intent.warnings()}
        if is_clip:
            from little_crew.runtime.shot_sound import plan_sound
            data["soundPlan"] = plan_sound(prepared, data["beats"], native=params.get("videoModel") == "h3")
            if params.get("videoModel") == "h3":
                from little_crew.runtime.workflow_engines.video import video_text
                prompt, compilation = video_text(ShotIntent(prepared, seconds, ("起始帧",), first_frame=True),
                    text, "h3", duration=seconds, audio=True, structured=not node.get("freeCreation"))
                data.update(stage="首帧生视频", model="MiniMax H3 · 本机", prompt=prompt)
                if compilation:
                    data["compilation"] = compilation
                    warnings.extend(note for b in compilation.get("blocking", []) for note in b["warnings"])
            else:
                data.update(stage="静帧运镜", model="FFmpeg · 本机", prompt="")
        else:
            data.pop("seconds")
            if node.get("freeCreation"):
                from little_crew.runtime.node_workflow_roles import build_image_prompt
                data.update(stage="参考图生图" if images else "文生图",
                            prompt=build_image_prompt(node, ""))
            else:
                warnings.append("生成时按资产版本和产物版式补全")
    if node["output"] == "shot.image" and not node.get("freeCreation") and not recipe:
        from little_crew.runtime.frame_finish import frame_dimensions
        data["parameters"].update(frame_dimensions(node))
    if node["output"] == "shot.image" and shot and not node.get("freeCreation"):
        from little_crew.runtime.frame_acceptance import contract
        from little_crew.runtime.generation_intent import original_brief
        from little_crew.runtime.frame_direction import opening_description
        context = [opening_description(prepared), "、".join(prepared.get("characters") or [])]
        heading = body.get("sceneHeading")
        if (recipe and "script.final" in labels and "shot.list" in labels and not node.get("sceneBinding")
                and isinstance(heading, str) and heading.strip() and not any(heading.strip() in x for x in context)):
            context.insert(0, heading.strip())
        data["prompt"], data["compilation"] = prompt_compiler.still(
            intent, node, context,
            brief, decisions, previs=bool(move))
        manual = "\n".join(x for x in (brief, node.get("sourceText"), original_brief((params.get("prompt") or "").strip())) if x)
        explicit = "\n".join(x for x in (node.get("sourceText"), original_brief((params.get("prompt") or "").strip())) if x)
        if state:
            data["continuityState"] = state
        data["acceptance"] = contract(prepared, prepared["frameDecision"], manual, images,
                                      mode=node.get("frameReviewMode", "production"), explicit=explicit, visible_only=True)
    if recipe:
        defaults = comfy_workflows.parameters(recipe, params)
        if mode != "text":
            if mode in ("image", "multi") and not {"width", "height"}.intersection(params):
                defaults.pop("width")
                defaults.pop("height")
                warnings.append("重绘跟随参考图比例，最长边不超过工作流设置。")
            if mode in ("multi", "layout"):
                data["references"] = [f"图片 {i} · " + ("底图" if mode == "multi" and i == 1 else "辅助参考")
                                      + " · " + name for i, name in enumerate(images, 1)]
                if mode == "layout":
                    data["references"].append("底图 · 分镜构图")
            defaults["comfyStrength"] = params["comfyStrength"]
            data["stage"] = {"layout": "分镜构图", "multi": "多图参考", "image": "参考图重绘"}[mode]
        data.update(model="ComfyUI · " + recipe["name"], workflow=recipe["id"],
                    parameters={**defaults, **data.get("parameters", {})})
    data["warnings"].extend(warnings)
    return data
