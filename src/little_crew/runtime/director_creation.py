"""Compile model-selected creative constraints into normal, reviewable canvas edits."""
from __future__ import annotations

import math
import re

from little_crew.runtime import canvas_models, director_batch, role_overrides
from little_crew.runtime import director_capabilities as capabilities
from little_crew.runtime.director_capabilities import video_options
from little_crew.runtime.engine_canvas import CATALOG, STORYBOARD_CAPACITY, _selection


_VIDEO_LABELS = {"video.r2v": "参考视频生成", "video.i2v": "图生视频", "video.t2v": "文生视频"}


def _matching_videos(model, mode, duration=None):
    return [row for row in video_options() if mode in row["videoModes"]
            and (not model or row["id"] == model)
            and (duration is None or row["minDurationS"] <= duration <= row["maxDurationS"])]


def _video(intent, request, mode, duration=None):
    model = intent.get("videoModel") or request.get("videoModel")
    options = _matching_videos(model, mode, duration)
    if not options:
        kind = _VIDEO_LABELS[mode]
        span = f"{duration} 秒" if duration else ""
        raise ValueError(f"没有匹配的已配置{span}{kind}模型。请核对视频模型、密钥和时长，不能改用静帧推拉。")
    return options[0]


def _ask(text, choices=()):
    return {"kind": "clarification", "risk": "low", "reply": text,
            "awaiting": {"kind": "workflow", "question": text},
            "choices": [{"label": label, "message": msg} for label, msg in choices]}


def _source(harness, context, plan, intent, targets):
    """Resolve a declared reference only. Selection alone is not a request to reuse it."""
    wanted = intent.get("sourceKind")
    source = intent.get("sourceId")
    if targets:
        if len(targets) != 1 or source and source not in targets:
            raise ValueError("请只引用这次要使用的一个源节点。")
        source = next(iter(targets))
    output = intent["output"]
    allowed = CATALOG["freeCreation"][output]["inputs"]

    def compatible(node):
        return node["artifact"] in allowed or output == node["engine"] and output in ("image", "video")

    nodes = {node["id"]: node for node in plan["nodes"]}
    if not (source or wanted):
        return None
    live = harness.observe(context, plan)
    busy = {key for run in live["runs"] if run["state"] in {"running", "pending"} for key in run["activeNodeIds"]}

    def direct_input(node):
        key = node["id"]
        record = live["nodes"].get(key)
        if key in busy or (record and (record.get("previousPlan") or record.get("staleInputs")
                                       or record.get("status") != "ready")):
            return _ask("这份素材仍在运行、未完成或已过期。请核对后再引用，未重跑上游。")
        if not record:
            # A port can be wired before it has a result. It cannot authorize a paid upstream run.
            return {**node, "pendingInput": True}
        return node

    if source:
        node = nodes.get(source)
        if not node or wanted and node["engine"] != wanted:
            raise ValueError("指定的素材已不存在或类型不匹配，请重新 @ 节点。")
        if not compatible(node):
            return _ask("该来源不能连接到目标，请核对画布和引用。")
        if intent.get("draftFirst"):
            raise ValueError("已有输入时请直接沿用，不要再建文案节点。")
        return direct_input(node)
    ready = []
    candidates = []
    for key, node in nodes.items():
        record = live["nodes"].get(key, {})
        if node["engine"] != wanted or not compatible(node):
            continue
        candidates.append(node)
        if (key not in busy and record.get("status") == "ready"
                and not record.get("previousPlan") and not record.get("staleInputs")):
            ready.append(node)
    selected = context.get("selected")
    if not ready and len(candidates) == 1 and output != wanted:
        candidate = candidates[0]
        if (candidate["artifact"] in allowed and selected in (None, "", candidate["id"])
                and (context.get("edits", {}).get(candidate["id"]) or {}).get("sourceText", "").strip()):
            return direct_input(candidate)
    if selected:
        if nodes.get(selected) not in ready:
            return _ask("选中的素材类型不符、尚未就绪或已过期。请 @ 要沿用的节点。")
        return nodes[selected]
    if not ready and wanted == "video":
        return _video_reference(intent)
    if len(ready) != 1:
        return _ask("有多份可用素材，请 @ 其中一个节点。" if ready else "没有可直接沿用的当前版本，请先生成或 @ 指定素材。")
    return ready[0]


def _video_reference(intent):
    if intent["output"] != "video" or intent.get("channel") == "local":
        return _ask("这条路径不能直接使用视频节点。请指定一张图片或一段文案。")
    models = [row["title"] for row in _matching_videos(intent.get("videoModel"), "video.r2v", intent.get("seconds"))]
    if not models:
        return _ask("当前没有符合要求的参考视频模型。请核对模型和时长，或改用首帧图片。")
    return _ask("没有可复用的当前视频。请上传参考视频或 @ 已完成的节点。可用模型有" + "、".join(models[:3]) + "。")


def _video_mode(node, upload):
    if upload:
        return "video.r2v" if upload["kind"] == "video" else "video.i2v"
    return "video.i2v" if node and node["engine"] == "image" else "video.t2v"


def _free(harness, context, intent, targets, node, message, upload):
    output = intent["output"]
    channel = intent.get("channel", "auto")
    spec = CATALOG["freeCreation"][output]
    source = node["id"] if node else None
    mode = _video_mode(node, upload)
    image = mode == "video.i2v"
    path = [node["title"]] if node else []
    reference = None
    if upload:
        key = "referenceImage" if image else "referenceVideo"
        if upload.get("auxiliary"):
            pictures = [upload, *upload["auxiliary"]]
            reference = {"referenceImages": [p["url"].rsplit("/", 1)[-1] for p in pictures]}
            path.extend(("辅助参考 " if i else "底图 ") + p["name"] for i, p in enumerate(pictures))
        else:
            reference = {key: upload["url"].rsplit("/", 1)[-1]}
            path.append(upload["name"])
    ops = []
    prompt = intent["prompt"].strip()
    text_settings = {}
    if output == "text" or intent.get("draftFirst"):
        selected = next((m for m in role_overrides.model_choices() if m["configured"]), None)
        if not selected:
            return _ask("生成文案需要文本模型。请先在设置中配置文本模型，或直接提供已有文案。")
        text_settings["model"] = selected["id"]
    if intent.get("draftFirst"):
        if output == "text":
            raise ValueError("文字创作只需一个节点。")
        ops.extend([{"op": "add", "artifact": "script.draft", "freeCreation": True, "ref": "draft"},
                    {"op": "edit", "nodeId": "$draft", "patch": {"sourceText": prompt, **text_settings}}])
        path.append("文案")
        source = "$draft"
    add = {"op": "add", "artifact": spec["artifact"], "freeCreation": True, "ref": "result"}
    patch = {"sourceText": prompt, **(text_settings if output == "text" else {})}
    model = None
    if output == "image":
        role = CATALOG["engines"]["image"]["products"][spec["artifact"]]["provider"]
        specified = intent.get("imageService")
        if "registry-image:" in message:
            specified = frame_defaults({}, message)["imageService"]
        if not specified and channel != "local":
            specified = (context["request"].get("frameDefaults") or {}).get("imageService")
        from little_crew.runtime import comfy_plugin
        if comfy_plugin.selected(specified):
            if channel != "local" or intent.get("imageService") != specified:
                return _ask("请明确选择本机 ComfyUI 工作流。")
            if image:
                multi = bool(upload and upload.get("auxiliary"))
                patch["comfyInput"] = "multi" if multi else "image"
                path.append("多图参考" if multi else "参考图重绘")
            model = next((row for row in comfy_plugin.choices() if row["id"] == specified), None)
        else:
            model = capabilities.select_image(harness, role, channel, specified, image)
            if not model and not specified and channel == "local" and comfy_plugin.enabled():
                from little_crew.runtime import director_comfy
                model = director_comfy.choose(harness, intent, message, int(image), _ask)
                if model.get("kind") == "clarification":
                    return model
                if image:
                    patch["comfyInput"] = "image"
                    path.append("参考图重绘")
        if model:
            patch["imageService"] = model["id"]
        elif channel == "local" or (specified or "").startswith("http-image:"):
            return _ask("未找到符合要求且已启动的本机出图服务。请在设置中检查连接和参考图支持，未切换到云端。")
        elif image or specified or channel == "cloud":
            return _ask("图片模型未能唯一匹配或不支持指定输入。请核对完整模型 ID、密钥和参考图支持。")
    if output == "video":
        seconds = intent.get("seconds")
        if channel == "local":
            if not image or (node and node["artifact"] != "shot.image"):
                return _ask("本机 H3 需要一张镜头首帧。请 @ 首帧后再做视频，未切换到云端。")
            model = capabilities.local_video(harness)
            if not model:
                return _ask("本机 H3 服务未就绪，请检查本机地址并启动服务。未切换到云端。")
        else:
            model = _video(intent, context["request"], mode, seconds)
        if seconds is None:
            seconds = max(math.ceil(model["minDurationS"]), min(4, math.floor(model["maxDurationS"])))
        if not model["minDurationS"] <= seconds <= model["maxDurationS"]:
            return _ask(f"该模型支持 {model['minDurationS']:g}–{model['maxDurationS']:g} 秒，请调整单镜时长。")
        add["durationSec"] = seconds
        patch.update(videoModel=model["id"], videoInput="text" if mode == "video.t2v" else "auto")
        path.append(f"{_VIDEO_LABELS[mode]} · {seconds} 秒")
    else:
        path.append(spec["title"])
    ops.extend([add, {"op": "edit", "nodeId": "$result", "patch": patch}])
    if source:
        ops.append({"op": "link", "sourceId": source, "targetId": "$result"})
    reason = "沿用指定素材，只新增目标节点。" if node or upload else "单次创作，无需整集编排。"
    card = _card(harness, context, ops, path, reason, model, restricted_targets=targets,
                 creation_reference=reference)
    if patch.get("comfyInput") == "multi":
        card["risks"].append("多图参考为实验功能。第一张决定构图，辅助图仅引导外观。")
    if node and node.get("pendingInput"):
        card["pendingInput"] = node["title"]
    if output == "image" and not model:
        card["risks"].append("暂无可用图片模型。只建立草稿，配置模型后再运行。")
        card["needsModel"] = True
    return card


def _card(harness, context, operations, path, reason, model=None, **kwargs):
    card = director_batch.propose_batch_changes(harness, context, operations, summary=reason, **kwargs)
    rows = [{"label": "制作路径", "after": " → ".join(path)}]
    if model:
        rows.append({"label": "选用模型", "after": model["title"]})
    card["diff"] = rows + card["diff"]
    card["risks"].append("本次只编排节点。模型用量在运行时单独核对。")
    return card


def creation_style(intent, request, series_style=""):
    """Accept a structured style, or an isolated label from older creative briefs."""
    if (request.get("visualBible") or {}).get("stylePreset") or request.get("style", "").strip():
        return ""
    if style := intent.get("style", "").strip():
        return style
    for phrase in re.split(r"[。，,：:；;\n]", intent["prompt"]):
        if re.fullmatch(r"[\w· ]{2,28}(?:漫剧|手绘|水彩|动画|漫画|写实|水墨)风格", phrase.strip()):
            if not any(word in phrase for word in ("不要", "避免", "不用", "禁止", "排除", "拒绝")):
                return phrase.strip()
    if intent.get("continuity") and isinstance(series_style, str) and len(series_style) <= 500:
        return series_style.strip()
    return ""


def frame_defaults(intent, message):
    """Resolve explicit model IDs against the same registry as the canvas."""
    defaults = {}
    for field, options in (("imageService", canvas_models.image_model_choices),
                           ("visionModel", lambda: canvas_models.canvas_vision_choices()["verdict"])):
        if not intent.get(field) and not (("registry-image:" in message) if field == "imageService"
                                           else re.search(r"视觉|抽检|复核|审片", message)):
            continue
        configured = [m for m in options() if m["configured"]]
        available = {m["id"] for m in configured}
        named = {m for m in available if re.search(r"(?<![a-zA-Z0-9_.:-])" + re.escape(m) + r"(?![a-zA-Z0-9_.-])", message)}
        if field == "imageService" and "registry-image:" in message and not named:
            raise ValueError("指定的出图模型不可用，请核对模型列表。")
        if len(named) > 1:
            raise ValueError("请指定一个出图模型和一个抽检模型。")
        selected = next(iter(named), intent.get(field))
        if selected:
            selected = capabilities.model_id(configured, selected)
            if not selected:
                raise ValueError("模型名称未唯一匹配，请使用模型目录中的完整 ID。")
        if selected and selected not in available:
            raise ValueError(f"所选模型 {selected} 未配置，请核对模型列表。")
        if selected:
            defaults[field] = selected
    return defaults


_EP_NUMBER = r"(?:[1-9][0-9]?|[一二两三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九])"


def _episode_number(text):
    if text.isdigit():
        return int(text)
    digits = "零一二三四五六七八九"
    tens, sep, ones = text.replace("两", "二").partition("十")
    if not sep:
        return digits.index(tens)
    return 10 * digits.index(tens or "一") + digits.index(ones or "零")


def episode_count(message):
    match = re.search(rf"(?:分为|分成|拆为|拆成|编排为|编排成|制作|做|共|连续制作|^)\s*({_EP_NUMBER})\s*集", message)
    return _episode_number(match[1]) if match else None


def single_episode_target(message):
    """Only a scoped ordinal limits this turn. A season size or an outline alone does not."""
    text = "".join(message.split())
    ordinals = re.findall(rf"第({_EP_NUMBER})集", text)
    if len(ordinals) != 1:
        return None
    match = re.search(rf"(?:先|只|仅|这次|本次|本轮|当前)(?:只|先|仅)?(?:搭建?|制作|做|编排|处理|建|生成|拍)?第({_EP_NUMBER})集", text)
    if not match or re.match(r"(?:到|至|和|与|、|及|[-~—])第?[一二三四五六七八九十0-9]", text[match.end():]):
        return None
    return _episode_number(match[1])


def episode_references(message, references):
    """Narrow only an unambiguous one-chapter-per-episode outline. Keep the transcript intact."""
    target = single_episode_target(message)
    if not target or not re.search(r"(?:每|一)章一集", message) or len(references) != 1:
        return references
    source = references[0]
    if source.get("kind") != "text":
        return references
    text = source.get("text", "")
    headings = list(re.finditer(rf"第\s*({_EP_NUMBER})\s*章", text))
    count = len(headings)
    if (count < 2 or target > count or episode_count(message) not in (None, count)
            or any(_episode_number(h[1]) != i for i, h in enumerate(headings, 1))):
        return references
    start = headings[target - 1]
    end = headings[target].start() if target < count else len(text)
    if not text[start.end():end].strip():
        return references
    return [{**source, "name": f"第{target}章（共{count}章，本轮仅第{target}集）", "text": text[start.start():end].strip()}]


def _series(harness, context, plan, intent, message, series_style, *, workflow=None):
    from little_crew.runtime.director_brief import REFERENCE_PRODUCTS, production_plan
    from little_crew.runtime.series_continuity import creation_location
    from little_crew.runtime.engine_canvas import digest
    episodes = [s.strip() for s in intent["episodes"]]
    if (not 2 <= len(episodes) <= 12 or not all(episodes) or len(set(episodes)) != len(episodes)
            or episode_count(message) not in (None, len(episodes))):
        raise ValueError("请按用户要求的集数，为每集提供不同的简短剧情。")
    if intent.get("script", "idea") != "idea" or intent.get("sourceId") or intent.get("videoModel"):
        raise ValueError("创意分集到首帧仅接受创意简报。已有剧本请使用分集预览。")
    current = context["request"]
    reuse = bool(context.get("boardId") and context.get("seriesKey") and not plan["nodes"]
                 and not current.get("script", "").strip() and not context.get("runId"))
    start = context.get("nextEpisodeId") or "E01"
    match = re.fullmatch(r"((?:S[0-9]{2,8}-)?)E([0-9]{1,8})", start)
    if not match:
        raise ValueError("请刷新系列以核对下一集集号。")
    prefix, first_number = match[1], int(match[2])
    explicit = frame_defaults({**intent, "imageService": ""} if workflow else intent, message)
    prior = current.get("frameDefaults", {})
    settings, issues = capabilities.frame_route(prior, explicit, REFERENCE_PRODUCTS, series=True,
                                               review=intent.get("reviewFrames"), workflow=workflow,
                                               channel=intent.get("channel", "auto"))
    scope = "编剧、审读、角色和场景设定、参考图、分镜与首帧"
    risks = ["仅保存分集计划，运行前另行核对模型和范围。", *issues]
    if not intent.get("shots") or intent["shots"] > STORYBOARD_CAPACITY:
        risks.append(f"可按分镜逐步制作。整季连续制作需要指定每集镜数，范围为 1–{STORYBOARD_CAPACITY} 镜。")
    choices = capabilities.frame_choices(settings, workflow)
    if workflow:
        scope = "编剧、审读、角色和场景设定、分镜与本机 ComfyUI 首帧"
        from little_crew.runtime.comfy_profiles import caution, reference_need
        if note := caution(workflow):
            risks.append(note)
        capacity = workflow["layoutReferences"]
        if reference_need(intent) > capacity:
            risks.append("参考图位置不足以同时放入所有连续性素材。请在运行前选定本镜要用的参考图。")
        material = f"每镜最多附加 {capacity} 张参考图。" if capacity else "只使用构图底图，不能附加参考图。"
        risks.append("构图底图适用于单人分镜。" + material + "编剧与抽检可能使用云端，需另行确认。")
    origin = creation_location(message) if "scene" in intent.get("continuity", []) else ""
    common = intent["prompt"].strip()
    # Keep explicit visual facts even when the planner shortened its synopsis.
    facts = []
    for part in re.split(r"[。；;\n：:]", message):
        # Extract stable clauses only. A one-off event in the same sentence is not recurring context.
        part = "，".join(piece.strip() for piece in re.split("[，,]", part)
                        if piece.strip() and piece.strip() not in common and
                        re.search(r"齐耳|短发|长发|马尾|外套|长裤|风衣|连衣裙|双手(?:始终|全程|一直)", piece))
        if (0 < len(part) <= 240 and part not in facts
                and not re.search(r"https?|密钥|模型|[a-zA-Z0-9_-]{20,}", part)):
            facts.append(part)
    if facts:
        common = "。".join([*facts, common])
        if len(common) > 4000:
            raise ValueError("请缩短分集梗概，并保留共同人物与动作要求。")
    if intent.get("seconds", 60) < 10:
        raise ValueError("分集编排每集至少 10 秒，请确认每集时长。")
    style = current.get("style") or creation_style(intent, current, series_style)
    items = []
    for i, theme in enumerate(episodes):
        code = plan["episodeId"] if reuse and not i else f"{prefix}E{first_number + i - int(reuse):02d}"
        brief = {"format": "漫剧", "theme": theme, "style": style, "audience": "", "preproduction": True,
                 "seconds": intent.get("seconds", 60), "sharedBrief": common, "frameDefaults": settings,
                 "sceneContinuity": True, "sceneOrigin": origin, "sceneVersions": current.get("sceneVersions", {}),
                 "episodeArc": {"previous": episodes[i-1] if i else "",
                                "next": episodes[i+1] if i+1 < len(episodes) else ""},
                 "skipPrevis": True}
        for key, target in (("shots", "shotTarget"), ("scenes", "sceneTarget")):
            if key in intent:
                brief[target] = intent[key]
        request, staged, edits, _, _ = production_plan(brief, code)
        items.append({"request": request, "hash": staged["hash"], "edits": edits, "title": theme[:60]})
    if len({item["request"]["episodeId"] for item in items}) != len(items):
        raise ValueError("集号冲突，请刷新后重试。")
    change = {"op": "production", "target": None, "episodePlans": items, "request": items[0]["request"],
              "edits": items[0]["edits"], "productionTitle": common[:60], "planHash": plan["hash"],
              "nextPlanHash": items[0]["hash"], "seriesPlanHash": digest(items)}
    if reuse:
        change["reuseBoard"] = context["boardId"]
    return {"kind": "proposal", "id": harness._register(context, change), "op": "production",
            **({"needsModel": True} if issues else {}),
            "autoRun": False, "manualRun": False, "affected": [],
            "reply": f"安排 {len(items)} 集，共用人物和场景设定。" + (
                "可先保存计划，按提示补齐连续制作条件。" if issues or not 1 <= intent.get("shots", 0) <= STORYBOARD_CAPACITY else
                "确认后可在整季面板连续制作到首帧，或逐步调度。"),
            "diff": [{"label": "共同设定", "after": common},
                     {"label": "共用场景", "after": origin or "按各集地点匹配"},
                     {"label": "制作范围", "after": scope},
                     {"label": "每集目标", "after": f"{brief['seconds']} 秒 · {intent.get('shots', '按分镜')} 镜"},
                     *[{"label": item["request"]["episodeId"], "after": title} for item, title in zip(items, episodes)],
                     *choices],
            "risks": risks, "cost": {"status": "plan-only", "estimatedCny": 0}}


def _studio(harness, context, plan, intent, attachments, series_style, user_message):
    request = context["request"]
    output = intent["output"]
    uploaded = any(a.get("kind") == "text" and a.get("text", "").strip() for a in attachments)
    existing = bool(request.get("script", "").strip())
    script = intent.get("script") or ("attachment" if uploaded else "current" if existing else "idea")
    if (script == "current" and not existing) or (script == "attachment" and not uploaded):
        raise ValueError("没有找到指定剧本，请核对原文来源。")
    if script != "current" and (plan["nodes"] or existing):
        return _ask("当前画布已有内容。要沿用本集剧本，还是另开一集保留现有工作？",
                    [("沿用本集", "沿用本集剧本继续编排"), ("另开一集", "为刚才的创意另开一集")] if existing else ())
    if request.get("manual") and plan["nodes"]:
        return _ask("当前是手动画布。请指定要接续的节点，或另开一集编排，已有节点会保留。")
    if intent.get("draftFirst"):
        raise ValueError("专业流程按剧本来源安排编剧，无需 draftFirst。")
    products = []
    if existing:
        products = list(request.get("products") or sorted(_selection(request, plan.get("scriptDecision", {}).get("mode"))))
    step = {"op": "plan"}
    if style := creation_style(intent, request, series_style):
        step["style"] = style
    brief = ""
    origin = ""
    if script == "idea":
        from little_crew.runtime.series_continuity import creation_location
        if "scene" in intent.get("continuity", []):
            origin = creation_location(user_message)
        brief = "短片制作简报\n主题：" + intent["prompt"].strip() + "\n请编剧创作可拍摄的剧本，按动作和对白安排节奏。"
        if origin:
            brief += f"\n场景沿用原名「{origin}」，新旧程度写在环境描述里。"
        products.extend(["script.draft", "script.planning"])
        step["scriptMode"] = "revise"
    elif script == "attachment":
        step.update(useUploadedScript=True, scriptMode="direct")
    path = ["编剧与审读" if brief else "沿用剧本"]
    products.extend(["script.final", "shot.list"])
    continuity = set(intent.get("continuity", []))
    for key, label, artifacts in [
        ("character", "角色", ["character.sheet", "character.anchor_set"]),
        ("scene", "场景", ["scene.library", "scene.image"]),
        ("prop", "道具", ["prop.image"]),
    ]:
        if key in continuity and output != "storyboard":
            products.extend(artifacts)
            path.append(label + "参考")
    path.append("分镜")
    frames = output == "frames" or (output == "video" and request.get("videoInput") != "text"
                                    and bool(continuity or "shot.image" in products))
    if frames:
        products.append("shot.image")
        path.append("逐镜首帧")
    model = None
    if output == "video":
        seconds, shots = intent.get("seconds"), intent.get("shots")
        model = _video(intent, request, "video.i2v" if frames else "video.t2v",
                       seconds / shots if seconds and shots else None)
        # Adapt a new professional plan only inside the requested media scope.
        smart = request.get("videoInput") == "smart" or (
            frames and not existing and not request.get("videoInput") and "video.t2v" in model["videoModes"]
            and "scene" not in continuity)
        if smart and frames:
            path[-1] = "按需首帧"
        step.update(videoInput="smart" if smart else "auto" if frames else "text", videoModel=model["id"])
        products.append("shot.video")
        path.append("小导逐镜选择取材" if smart else "图生视频" if frames else "文生视频")
    step["products"] = list(dict.fromkeys(products))
    for key, field in (("seconds", "productionSeconds"), ("shots", "productionShotTarget")):
        if key in intent:
            step[field] = intent[key]
    reason = "按分镜逐镜制作，共用对应的参考素材。" if continuity and frames else "先确定分镜，再按目标展开所需节点。"
    settings, issues = None, []
    if frames:
        settings, issues = capabilities.frame_route(request.get("frameDefaults", {}),
                                                   frame_defaults(intent, user_message), products,
                                                   review=intent.get("reviewFrames"), channel=intent["channel"])
        if settings.get("comfyInput") == "layout":
            return _ask("画布已绑定本机分镜构图。请在镜头表上选择首帧工作流，或明确指定云端模型。")
    card = _card(harness, context, [step], path, reason, model, attachments=attachments,
                 creative_brief=brief, preserve_existing=True, production_direction=intent["prompt"].strip(),
                 bind_scene="scene" in continuity, scene_origin=origin,
                 frame_defaults=settings,
                 scene_target=intent.get("scenes"))
    if issues:
        card["risks"].extend(issues)
        card["needsModel"] = True
    return card


# Check the scope of shot constraints in the user's words, never in the generated prompt.
# Match the negative prefix together with its object, even when the model quoted only the object.
_SHOT_CONSTRAINT = re.compile(
    r"(?P<negative>不(?:要|用|需要|允许|能|可|必)?|别|无需|禁止|避免)?"
    r"(?:再|做|用|加|进行|拍成|拆成|分成|使用|采用){0,3}"
    r"(?:(?P<single>一镜到底|单镜(?!头?时长)头?|(?<![第每另十百\d])[一1]个长?镜头|"
    r"(?<![第十百\d])[一1]镜(?=拍完|完成|[，。！？、,!?]|$))"
    r"|(?P<multi>多(?:个|组)?镜头?|一?组镜头?|分镜|切换?镜头?|拆镜|不同镜头|几个镜头|多段镜头|不同机位|多机位|切换机位))"
)


def _clip_constraints(message, intent):
    quote = intent.get("multiShotQuote", "").strip()
    if quote and quote not in message:
        raise ValueError("多镜依据必须来自当前指令。未要求拆镜时请省略 multiShotQuote。")
    if not message:
        return False, bool(intent.get("multiShot")), False
    quote = re.sub(r"\s+", "", quote)
    single = multiple = multi_camera = False
    for match in _SHOT_CONSTRAINT.finditer(re.sub(r"\s+", "", message)):
        if match["single"]:
            if not match["negative"]:
                single = True
        elif match["negative"]:
            single = True
        elif not quote or match["multi"] in quote:
            multiple = True
            if "机位" in match["multi"]:
                multi_camera = True
    return single, multiple and bool(quote or intent.get("multiShot") or multi_camera), multi_camera


# Verify numeric arguments after the planner chooses the kind of production.
# Creative prose and generated prompts cannot set a shot quota or a duration.
_QUANTITY = r"(?:\d{1,4}|[零〇一二两三四五六七八九十百]{1,6})"
_SHOTS = re.compile(rf"(?<![第每\d零〇一二两三四五六七八九十百])({_QUANTITY})\s*(?:个?\s*镜(?:头)?|张\s*首帧)")
_DURATION = re.compile(rf"(?<![\d.])({_QUANTITY})\s*(秒(?:钟)?|分钟|[sS](?![a-zA-Z]))")


def _quantity(raw):
    if raw.isdecimal():
        return int(raw)
    total = digit = 0
    for char in raw.replace("两", "二").replace("〇", "零"):
        if char in "十百":
            total += (digit or 1) * (100 if char == "百" else 10)
            digit = 0
        else:
            digit = "零一二三四五六七八九".index(char)
    return total + digit


# Scope-only requests have no creative brief to justify extra reference generation.
_FRAME_ONLY = re.compile(
    r"(?:请|帮我|我要|只要|只出|给我|先|做|生成|出|画){0,5}"
    rf"(?:(?:{_QUANTITY})(?:个?镜头?|张)的?|逐镜|每镜)?首帧图?(?:即可|就好|就够了|就行了?)?[。！!]*"
)


def _delivery_scope(result, message, counts):
    """Check only the endpoint of a shot plan. Inferred changes stay reviewable."""
    if result["output"] not in {"storyboard", "video", "frames"}:
        return
    if (result["output"] == "frames" and result.get("assumption") and result.get("script", "idea") == "idea"
            and _FRAME_ONLY.fullmatch("".join(message.split()))):
        # Details invented for an editable draft do not request additional production nodes.
        result.pop("continuity", None)
    # A planning-only instruction has priority over narrative wording.
    if re.search(r"(?<!不)(?<!别)(?:停在|止于|先到|做到|只(?:要|需|做|出|到|给)(?:做|出|到)?)\s*(?:分镜表?|镜头表)(?:为止)?(?=$|[，。！、,!\s])", message.strip()):
        if result["output"] != "storyboard":
            result.update(output="storyboard", assumption=result.get("assumption") or "按要求只规划到分镜。")
            result.pop("videoModel", None)
        return
    if result["output"] != "storyboard" or len(counts) != 1 or next(iter(counts)) < 2:
        return
    # Avoid interpreting quoted story text, planning requests or exclusions as a video order.
    if (len(message) > 120 or re.search(r"不|别(?:做|出|拍|生成|用)|禁止|无需|先|只|分镜|设计|构思|脚本|剧本|文字|镜头表|文案|首帧|草图|方案|怎么|如何|[？?「“\n]", message)
            or not any(re.match(r"\s*(?:来)?(?:讲完|讲述|讲清|说完|拍完|呈现|展现)", message[m.end():])
                       for m in _SHOTS.finditer(message))):
        return
    note = "暂按逐镜视频规划，可改为只出分镜。"
    result.update(output="video", assumption=(result.get("assumption", "").strip() + note))


def grounded_limits(intent, message):
    """Keep structured API requests intact. Validate limits supplied by the chat planner."""
    if intent["output"] in {"image", "text"} and intent.get("script") == "idea":
        # Idea is the default source. No script import or professional workflow is needed.
        return {k: v for k, v in intent.items() if k != "script"}
    if not message or intent["output"] not in ("video", "frames", "storyboard", "series"):
        return intent
    result = dict(intent)
    counts = {_quantity(m[1]) for m in _SHOTS.finditer(message)}
    _delivery_scope(result, message, counts)
    infer_count = (len(counts) == 1 and result["output"] != "series" and len(message) <= 120
                   and not re.search(r"不要|别用|不做|不拍|不超过|至多|至少|最多|[到至~～\-]\s*\d|\n", message))
    if "shots" in result or infer_count:
        if not counts:
            # A contradictory single-take request must reach the clarification branch.
            if intent["output"] != "video" or not _clip_constraints(message, intent)[0]:
                result.pop("shots")
        elif len(counts) == 1:
            count = next(iter(counts))
            if count == 1:
                result.pop("shots", None)
            elif 2 <= count <= 200:
                result["shots"] = count
            else:
                raise ValueError("请核对镜头数量，最多支持 200 镜。")
    if "seconds" in result or (len(message) <= 160 and result["output"] != "series" and _DURATION.search(message)):
        duration_text = re.sub(rf"({_QUANTITY})\s*分(?:钟)?\s*({_QUANTITY})\s*秒",
                               lambda m: f"{_quantity(m[1]) * 60 + _quantity(m[2])}秒", message)
        durations = list(_DURATION.finditer(duration_text))
        if (len(durations) != 1 or re.search(r"不超过|不要超过|至多|至少|最多|[到至~～\-]\s*\d|(?:别用|不要|不能|不做)\s*\d", duration_text)):
            result.pop("seconds")
        else:
            duration = durations[0]
            if (re.search(r"(?:第|停顿|停留|延迟|慢动作|等待|前|最后|倒数)\s*$", duration_text[:duration.start()])
                    or duration_text[duration.end():].startswith(("后", "前", "处", "时"))):
                result.pop("seconds", None)
                return result
            seconds = _quantity(duration[1]) * (60 if duration[2] == "分钟" else 1)
            if re.search(r"(?:每(?:个)?镜头?|单镜头?)(?:时长)?\s*$", duration_text[:duration.start()]):
                if not result.get("shots"):
                    result.pop("seconds")
                    return result
                seconds *= result["shots"]
            if not 1 <= seconds <= 600:
                raise ValueError("请核对时长，支持 1 到 600 秒。")
            result["seconds"] = seconds
    return result


def propose_creation(harness, context, plan, intent, *, targets, attachments, series_style="", user_message=""):
    """Keep invented creative premises visible, and separate agreement from execution."""
    assumption = intent.get("assumption", "").strip()
    if "assumption" in intent and not assumption:
        raise ValueError("请写明暂定的创意方向，已有明确要求时省略 assumption。")
    card = _compile_creation(harness, context, plan, intent, targets, attachments, series_style, user_message)
    if card["kind"] == "proposal" and (assumption or card.get("pendingInput")):
        card.update(draftOnly=True, risk="confirm", autoApply=False, autoRun=False,
                    continueGoal=False, requiresAuthorization=True)
        if assumption:
            card["draftPrompt"] = intent["prompt"].strip()
            card["diff"].insert(1, {"label": "暂定创意", "after": assumption})
        if source := card.get("pendingInput"):
            card["reply"] = f"「{source}」还没有就绪产物。可以先接好节点，应用后不会启动生成。"
        else:
            card["reply"] = "可以修改暂定创意，或只应用计划。本次不启动生成。"
    return card


def _compile_creation(harness, context, plan, intent, targets, attachments, series_style, user_message):
    output = intent["output"]
    if (output == "series" or intent.get("episodes")) and single_episode_target(user_message):
        raise ValueError("用户本轮只要求一集，请用 edit_canvas 的 episode 单集简报，不要提交整季。")
    single_take, multiple, multi_camera = _clip_constraints(user_message, intent)
    single_take = output == "video" and single_take
    if intent.get("multiShotQuote") or intent.get("multiShot") or (output == "video" and multi_camera):
        intent = {**intent, "multiShot": multiple}
    if output == "video" and multi_camera and re.search(r"同一(?:个)?(?:场景|地点|场地|空间)|同场景", user_message):
        intent = {**intent, "continuity": list(dict.fromkeys([*intent.get("continuity", []), "scene"]))}
    # Explicit IDs in the user's own instruction outrank defaults and inferred tool arguments.
    for field, prefix in (("videoModel", "registry-video:"), ("imageService", "http-image:")):
        if prefix in user_message and output in ("video", "image"):
            named = set(re.findall(re.escape(prefix) + r"[a-zA-Z0-9_.:-]+", user_message))
            if len(named) != 1:
                return _ask("请指定一个可用的模型 ID。")
            intent = {**intent, field: named.pop()}
    channel = capabilities.channel_for(intent, user_message)
    if output == "video" and intent.get("videoModel") not in (None, "h3"):
        resolved = capabilities.model_id(video_options(), intent["videoModel"])
        if not resolved:
            return _ask("视频模型名称没有唯一匹配，请在模型目录中选择完整 ID。")
        intent = {**intent, "videoModel": resolved}
    model = intent.get("videoModel") or (context["request"].get("videoModel") if output == "video" else None)
    from little_crew.runtime import comfy_plugin
    group = None
    prior = context["request"].get("frameDefaults", {})
    if (output in {"series", "frames"} and prior.get("comfyInput") == "layout"
            and not intent.get("imageService") and "registry-image:" not in user_message):
        if channel == "cloud":
            return _ask("画布已指定本机构图工作流。请明确选择要改用的云端出图模型。")
        if output == "series" and channel == "auto":
            intent = {**intent, "imageService": prior["imageService"]}
    local_inputs = (channel == "local" and output == "image" and not intent.get("imageService")
                    and len(attachments) >= 2 and comfy_plugin.enabled())
    if channel == "comfyui" or comfy_plugin.selected(intent.get("imageService")) or local_inputs:
        from little_crew.runtime import director_comfy
        if output == "series" and intent.get("episodes"):
            if restriction := capabilities.offline_reply(user_message):
                return restriction
            if (targets or attachments or intent.get("sourceKind") or intent.get("draftFirst")
                    or "registry-image:" in user_message or "http-image:" in user_message
                    or "cloud" in (channel, intent.get("channel"))):
                return _ask("请确认仅用本机 ComfyUI 生成分集首帧，并移除冲突的模型或素材限定。")
            choice = director_comfy.choose(harness, intent, user_message, 0, _ask, layout=True)
            if choice.get("kind") == "clarification":
                return choice
            return _series(harness, context, plan, intent, user_message, series_style, workflow=choice)
        if (output != "image" or channel == "cloud" or "registry-image:" in user_message
                or intent.get("draftFirst") or intent.get("sourceKind") == "video"
                or any(item.get("kind") not in ("image", "node") for item in attachments)):
            return _ask("本机 ComfyUI 支持文字、单图重绘或多图参考，请核对输入与工作流。")
        if len(attachments) > 1:
            group = director_comfy.collect(harness, context, plan, attachments, targets, intent, _ask)
            if group.get("kind") == "clarification":
                return group
        source_ids = targets or {intent.get("sourceId")}
        uses_image = (intent.get("sourceKind") == "image" or any(a.get("kind") == "image" for a in attachments)
                      or any(n["engine"] == "image" and n["id"] in source_ids for n in plan["nodes"]))
        choice = director_comfy.choose(harness, intent, user_message, len(attachments) if group else int(uses_image), _ask)
        if choice.get("kind") == "clarification":
            return choice
        channel = "local"
        intent = {**intent, "imageService": choice["id"]}
    if channel == "auto" and (model == "h3" or intent.get("imageService", "").startswith("http-image:")):
        channel = "local"
    if channel == "local":
        if (output not in {"image", "video"} or intent.get("draftFirst") or intent.get("visionModel")
                or intent.get("shots") or intent.get("scenes") or intent.get("continuity") or intent.get("multiShot")
                or intent.get("script") in {"current", "attachment"}):
            return _ask("这项制作还需要其他模型，目前无法确认全程本地完成。请先指定本地单图或首帧转视频。")
        if (intent.get("videoModel") not in (None, "h3") or
                intent.get("imageService", "").startswith("registry-image:") and not any(
                    row["id"] == intent["imageService"] and row.get("local")
                    for row in canvas_models.image_model_choices())):
            return _ask("指定模型与本地制作要求冲突，请选择本机模型。")
    if channel == "cloud" and (model == "h3" or intent.get("imageService", "").startswith("http-image:")):
        return _ask("指定的是本机模型，请核对本地或云端制作方式。")
    intent = {**intent, "channel": channel}
    if intent.get("sourceKind") and output not in {"image", "video"}:
        raise ValueError("请用 sourceKind 指明单图或视频的输入素材。")
    if output != "series" and intent.get("episodes"):
        raise ValueError("分集数组只能用于 series。")
    if output == "series":
        if intent.get("episodes"):
            if targets:
                raise ValueError("当前限定了画布节点，请先明确要编辑节点还是新建分集。")
            if attachments:
                if all(item.get("kind") == "text" for item in attachments):
                    return _ask("已有原文，可先预览分集边界，再确认创建各集画布。", [("预览分集", "/分集")])
                return _ask("请先确认这些素材分别用于哪一集。")
            return _series(harness, context, plan, intent, user_message, series_style)
        if (episode_count(user_message) or 0) > 1:
            raise ValueError("请将各集的剧情放入 creation.episodes 数组，一次提交全部分集。")
        return _ask("多集共用系列资产。已有分集可检查整季进度，长剧本可先预览分集，再确认创建画布。",
                    [("预览分集", "/分集"), ("查看整季", "/整季")])
    if output != "video" and "videoModel" in intent:
        raise ValueError("只有视频目标可以指定视频模型。")
    if output in ("image", "text") and any(intent.get(key) for key in ("shots", "seconds", "scenes", "continuity", "script", "multiShot")):
        raise ValueError("单项创作请用 sourceId 指定参考；多镜制作请选择分镜、首帧或视频。")
    studio = (output in ("storyboard", "frames") or intent.get("shots") or intent.get("continuity")
              or intent.get("script") in {"attachment", "current"} or intent.get("multiShot")
              or intent.get("scenes"))
    if single_take and studio:
        return _ask("这次要求保留单镜，但当前计划包含分镜制作。保留单镜，还是按分镜制作？",
                    [("保留单镜", "保留单镜，不拆镜。"), ("按分镜制作", "改为按分镜制作，允许切镜。")])
    media = [item for item in attachments if item.get("kind") in {"image", "video", "audio"}]
    upload = group or (media[0] if media else None)
    if upload and not group:
        if (len(media) != 1 or targets or intent.get("sourceId") or studio or intent.get("draftFirst")
                or output not in {"image", "video"} or upload["kind"] not in {"image", output}
                or intent.get("sourceKind", upload["kind"]) != upload["kind"]):
            return _ask("请为这次单项创作指定一份图片或视频素材。多份素材请先选定用途。")
        if not re.fullmatch(r"/v1/workflow-media/[a-f0-9]{32}\.(?:png|mp4)", upload.get("url", "")):
            return _ask("请从对话框重新上传这份素材，当前地址不能直接用作参考。")
    node = None
    if not studio and not upload:
        node = _source(harness, context, plan, intent, targets)
        if node and node.get("kind") == "clarification":
            return node
        if node and intent.get("draftFirst"):
            return _ask("已指定素材。要沿用它，还是另外生成一份文案？")
        if node and (node["artifact"] not in CATALOG["freeCreation"][output]["inputs"]
                     or output == "image" and node["artifact"] == "shot.image"):
            upload = harness.current_media(context, plan, node)
            if not upload:
                return _video_reference(intent) if output == "video" else _ask("找不到当前版本的原图，请重新上传或 @ 已完成的图片。")
            node = None
    if not studio and output == "video" and channel != "local":
        mode = _video_mode(node, upload)
        limits = [m["maxDurationS"] for m in _matching_videos(model, mode)]
        if not limits and mode == "video.r2v":
            return _ask("当前模型不支持参考视频，请选择支持视频输入的模型，或改用首帧。")
        studio = bool(limits and intent.get("seconds", 0) > max(limits))
        if studio and single_take:
            limit = max(limits)
            seconds = intent["seconds"]
            return _ask(f"当前{_VIDEO_LABELS[mode]}单段最多 {limit:g} 秒，无法一镜拍完 {seconds} 秒。"
                        "要缩短时长保留单镜，还是保留时长并允许拆镜？",
                        [(f"单镜 {limit:g} 秒", f"沿用原要求，时长缩短到 {limit:g} 秒，一镜到底。"),
                         (f"拆镜 {seconds} 秒", f"保留 {seconds} 秒，允许拆成多个镜头。")])
        if studio and (node or upload or intent.get("draftFirst")):
            return _ask(f"当前模型单段最多 {max(limits):g} 秒。要缩短这段，还是拆成多个镜头？")
    if studio:
        if targets or intent.get("sourceId") or intent.get("sourceKind"):
            return _ask("当前引用限定了节点范围。要只使用这份素材，还是移除引用后编排整集？")
        return _studio(harness, context, plan, intent, attachments, series_style, user_message)
    if output != "text" and (style := intent.get("style", "").strip()) and style not in intent["prompt"]:
        intent = {**intent, "prompt": style + "，" + intent["prompt"]}
    return _free(harness, context, intent, targets, node, user_message, upload)
