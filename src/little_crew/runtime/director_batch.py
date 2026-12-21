"""Batch canvas proposal engine and structured episode brief builder with hard red-line guards."""

from __future__ import annotations

from little_crew.agent.production_limits import MAX_EPISODE_SCRIPT

import json
import re
from copy import deepcopy
from typing import Any, Mapping
from uuid import uuid4

from little_crew.runtime import director_proposal as dh
from little_crew.runtime.engine_canvas import FREE_TITLES, node_creator, default_products, MAX_SHOTS, PRODUCTS, STORYBOARD_CAPACITY, build_engine_plan, digest

_PREVIS_FIELDS = {"shot", "subjects", "set", "placement", "referenceImage"}
_PREVIS_SHOT_FIELDS = ("shot_size", "camera_movement", "lens_mm", "angle_deg", "azimuth_deg", "duration_sec")
_INT_FIELDS = {"width", "height", "steps", "seed", "maxTokens"}


def selection_inputs(plan, *, edges=None, free_added=()):
    """Prerequisites for confirmation, including dependencies across deferred shot nodes."""
    upstream: dict[str, list[str]] = {}
    for edge in plan.get("edges", []) if edges is None else edges:
        if not edge.get("optional") or edge["to"] in free_added:
            upstream.setdefault(edge["to"], []).append(edge["from"])
    if plan.get("awaitingStoryboard"):
        # The video nodes between the shot list and the master don't exist yet.
        staged = {n["artifact"]: n["id"] for n in plan["nodes"] if ":manual-" not in n["id"]}
        if "episode.master" in staged and "shot.list" in staged:
            required = upstream.setdefault(staged["episode.master"], [])
            if staged["shot.list"] not in required:
                required.append(staged["shot.list"])
    return upstream


def _resolve_node_ref(raw: Any, refs: Mapping[str, str], label: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{label}不能为空。")
    value = raw.strip()
    if value.startswith("$"):
        key = value[1:]
        if key not in refs:
            raise ValueError(f"引用了未知的新建节点别名 {value}；请先在前面的步骤通过 ref 声明。")
        return refs[key]
    return value


def validate_character_refs(harness, context, patch):
    character_refs = patch.get("seriesReferenceIds") if patch.get("seriesReferenceIds") is not None else []
    if not isinstance(character_refs, list) or len(character_refs) > 8:
        raise ValueError("seriesReferenceIds 需要角色参考图 ID 数组。")
    requested = [*character_refs, *([patch["seriesAssetId"]] if patch.get("seriesAssetId") is not None else [])]
    if requested:
        from little_crew.runtime import series_assets, series_bible
        if not context.get("seriesKey") or any(not isinstance(i, str) or not re.fullmatch(
                r"(?:[0-9a-f]{32}){1,2}", i) for i in requested):
            raise ValueError("请使用当前系列中的角色参考图 ID。")
        if len(set(character_refs)) != len(character_refs):
            raise ValueError("请移除重复的角色参考。")
        series = harness._series_dir({"seriesKey": context["seriesKey"]})
        known = {row["id"] for row in series_bible.load(series, strict=True).get("characterAssets", [])
                 if not row.get("removed")}
        known.update(series_assets.archived_characters(series, [i for i in requested if len(i) == 64]))
        if set(requested) - known:
            raise ValueError("所选人物参考已不可用，请重新查询当前系列资产。")
    return character_refs


def _normalize_edit_patch(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or not raw:
        raise ValueError("edit 操作需要提供非空的 patch 对象。")
    patch: dict[str, Any] = {}
    for key, value in raw.items():
        if key in _INT_FIELDS and isinstance(value, str):
            try:
                patch[key] = int(value)
            except ValueError as exc:
                raise ValueError(f"{key} 必须是整数。") from exc
        elif key == "temperature" and isinstance(value, str):
            try:
                patch[key] = float(value)
            except ValueError as exc:
                raise ValueError("temperature 必须是数字。") from exc
        elif key == "vision" and isinstance(value, str):
            if value not in {"true", "false"}:
                raise ValueError("vision 必须是布尔值或 true/false。")
            patch[key] = value == "true"
        else:
            patch[key] = value
    return patch


def _attached_image(step, attachments):
    """Resolve only the current turn's uploaded image. The model cannot supply a new path."""
    items = attachments or []
    if "attachmentIndex" in step:
        index = step["attachmentIndex"]
        if type(index) is not int or not 0 <= index < len(items):
            raise ValueError("图片编号无效，请核对本轮附件。")
        images = [items[index]]
    else:
        images = [item for item in items if item.get("kind") == "image"]
        if step.get("url"):
            images = [item for item in images if item.get("url") == step["url"]]
    if len(images) != 1 or images[0].get("kind") != "image":
        raise ValueError("请指定本轮的一张图片，多图时使用 attachmentIndex 选择。")
    url = images[0].get("url")
    if (not isinstance(url, str) or not re.fullmatch(r"/v1/workflow-media/[a-f0-9]{32}\.png", url)
            or "url" in step and step["url"] != url):
        raise ValueError("请使用本轮上传的图片，不要填写其他文件地址。")
    return url


def _bind_upload(edits, node, step, attachments, patch):
    if patch.get("adoptReference") is not True or node["artifact"] != "character.anchor_set":
        return
    entry = edits.setdefault(node["id"], {})
    if entry.get("referenceImage") or entry.get("referenceImages"):
        if "attachmentIndex" in step:
            raise ValueError("节点已有参考图，请先核对要保留的图片。")
        return
    if entry.get("seriesAssetId") or entry.get("mediaRevision") or patch.get("seriesAssetId"):
        raise ValueError("此角色已有绑定或固定版本，不能直接替换。")
    entry["referenceImage"] = _attached_image(step, attachments).rsplit("/", 1)[-1]


def _normalize_previs_patch(raw: Any) -> dict[str, Any]:
    patch = raw
    if isinstance(patch, str):
        try:
            patch = json.loads(patch)
        except ValueError as exc:
            raise ValueError("previsPatch 不是有效 JSON。") from exc
    if not isinstance(patch, dict) or not patch:
        raise ValueError("previsPatch 不能为空。")
    patch = dict(patch)
    shot = dict(patch.get("shot") or {})
    for key in _PREVIS_SHOT_FIELDS:
        if key in patch:
            shot[key] = patch.pop(key)
    if shot:
        patch["shot"] = shot
    cleaned = {key: value for key, value in patch.items() if key in _PREVIS_FIELDS}
    if not cleaned:
        raise ValueError("白模布局参数只支持 shot/subjects/set/placement/referenceImage。")
    return cleaned


def _collect_downstream(edges: list[dict], seeds: set[str]) -> set[str]:
    outgoing: dict[str, list[str]] = {}
    for edge in edges:
        outgoing.setdefault(edge["from"], []).append(edge["to"])
    visited = set(seeds)
    queue = list(seeds)
    for key in queue:
        for downstream in outgoing.get(key, []):
            if downstream not in visited:
                visited.add(downstream)
                queue.append(downstream)
    return visited


def is_production_brief(text: str) -> bool:
    return "制作简报\n主题：" in text[:150] and "请编剧创作可拍摄的剧本" in text


def select_sketches(change: dict, chosen: list[str], staged_plan: dict) -> dict:
    """Filter only newly proposed sketches. Keep existing project nodes and plan settings."""
    created = set(change["sketchIds"])
    keep = set(chosen)
    if not keep or not keep <= created:
        raise ValueError("请从本次新增的自由节点中选择")
    # Free links are optional in the engine contract but explicit in the user's proposal.
    while True:
        parents = {edge["from"] for edge in staged_plan["edges"]
                   if edge["to"] in keep and edge["from"] in created}
        if parents <= keep:
            break
        keep |= parents
    drop = created - keep
    request = deepcopy(change["request"])
    for key in drop:
        dh._delete(request, key)
    target = change["target"] if change["target"] in keep else chosen[0]
    return {**change, "request": request, "target": target, "sketchIds": sorted(keep),
            "edits": {key: value for key, value in change["edits"].items() if key not in drop},
            "editedTargets": [key for key in change["editedTargets"] if key in keep],
            "nextPlanHash": build_engine_plan(request)["hash"]}


def propose_batch_changes(harness, context: Mapping[str, Any], operations: list[Mapping[str, Any]], *,
                          summary: str = "", restricted_targets: set[str] | None = None,
                          from_model: bool = True, brief: Any = None,
                          attachments: list[dict[str, Any]] | None = None,
                          creative_brief: str = "", preserve_existing: bool = False,
                          production_direction: str = "", continuous_frames: bool = False, bind_scene: bool = False,
                          scene_origin: str = "", frame_defaults=None, scene_target=None, creation_reference=None,
                          template_positions: dict[str, dict] | None = None) -> dict:
    """Apply 1-40 structured canvas operations onto a staged plan and register a single confirmation card."""
    if not isinstance(context, Mapping) or not isinstance(context.get("request"), dict) or not isinstance(context.get("edits"), dict):
        raise ValueError("工作台上下文无效。")
    if not isinstance(operations, list) or not 1 <= len(operations) <= 40:
        raise ValueError("operations 必须是 1–40 项画布操作数组。")

    request = deepcopy(context["request"])
    edits = deepcopy(context["edits"])
    before = build_engine_plan(request)
    if set(edits) - {node["id"] for node in before["nodes"]}:
        raise ValueError("节点配置已变化，请重试。")

    active = [run for run, _ in harness._canvas_runs(context, before) if run.state in {"pending", "running"}]
    if active:
        raise dh.DirectorBlocked(
            f"当前画布还有 {len(active)} 个任务在运行；现在改画布会和运行结果冲突，请等任务结束或先停止再改。"
        )

    observation = harness.observe(context, before)
    refs: dict[str, str] = {}
    free_added: set[str] = set()
    edited_targets: list[str] = []
    removed_targets: list[str] = []
    previs_edits: dict[str, dict[str, Any]] = {}
    extra_diff: list[dict[str, Any]] = []
    extra_risks: list[str] = []
    ops_seen: list[str] = []
    primary_target: str | None = None

    for index, step in enumerate(operations, 1):
        if not isinstance(step, Mapping) or not isinstance(op := step.get("op"), str):
            raise ValueError(f"第 {index} 步操作缺少有效的 op。")
        from little_crew.runtime.editor_backend import require_action
        if "freeCreation" in step and (op != "add" or type(step["freeCreation"]) is not bool):
            raise ValueError("自由创作标记只能用于新增节点")
        require_action(step, context.get("editingBackend"))
        ops_seen.append(op)
        if (op in ("previs", "render-previs") or (op == "add" and step.get("artifact") == "previs.layouts")
                or (op == "plan" and isinstance(step.get("products"), list) and "previs.layouts" in step["products"])):
            from little_crew.agent.blender_plugin import require_enabled
            require_enabled()
        current_plan = build_engine_plan(request)
        by_id = {node["id"]: node for node in current_plan["nodes"]}

        if op == "add":
            artifact = step.get("artifact")
            if not isinstance(artifact, str) or artifact not in PRODUCTS:
                catalog = "、".join(f"{spec['title']}={key}" for key, spec in PRODUCTS.items())
                raise ValueError(f"第 {index} 步：未知的产物类型 {artifact!r}。请按本次请求使用登记的 ID。{catalog}")
            count = max(1, min(20, int(step.get("count") or 1)))
            first = step.get("shotNumber")
            free = step.get("freeCreation") is True
            if free:
                if artifact not in FREE_TITLES or first is not None:
                    raise ValueError("自由创作仅支持文字、图片和视频，不指定镜号")
            elif PRODUCTS[artifact]["scope"] == "shot" or first is not None:
                if PRODUCTS[artifact]["scope"] != "shot" and artifact != "previs.layouts":
                    raise ValueError("该产物不按镜头创建，请移除 shotNumber。")
                maximum = len(current_plan["shotLayout"]) if "shotLayout" in current_plan else MAX_SHOTS
                if not maximum:
                    raise ValueError("请先完成镜头表，等工作台展开镜头后再添加逐镜产物。")
                if type(first) is not int or not 1 <= first <= first + count - 1 <= maximum:
                    raise ValueError(f"请用 shotNumber 指定起始镜号，连续创建范围须在 1–{maximum} 镜内。")
            if step.get("ref") and (count > 1 or step["ref"].strip() in refs):
                raise ValueError("每个 ref 只能指向一个新节点，请分步创建并使用不同的别名。")
            right = max((node["position"]["x"] for node in current_plan["nodes"]), default=-230)
            additions = list(request.get("additions", []))
            created_ids: list[str] = []
            for offset in range(count):
                short_id = uuid4().hex
                additions.append({
                    "id": short_id, "artifact": artifact,
                    **({"freeCreation": True} if free else {}),
                    **({"durationSec": step["durationSec"]} if free and artifact == "shot.video" and "durationSec" in step else {}),
                    **({"shotNumber": first + offset} if first is not None else {}),
                    **({"shotId": current_plan["shotLayout"][first + offset - 1]["id"]}
                       if first is not None and "shotLayout" in current_plan else {}),
                    "position": (template_positions or {}).get(artifact, {"x": min(right + 310 + offset * 310, 49500), "y": 90}),
                })
                created_ids.append(f"{artifact}:manual-{short_id}")
            request["additions"] = additions
            if "patch" in step:
                patch = _normalize_edit_patch(step["patch"])
                if patch.get("adoptReference") is True and count > 1:
                    raise ValueError("直接采用图片时请逐个指定角色节点。")
                if "timelineEdit" in patch or "seriesAssetId" in patch or "seriesReferenceIds" in patch:
                    raise ValueError("请先添加节点，再用 edit 绑定资产或时间线。")
                for key in created_ids:
                    new_node = {"id": key, "artifact": artifact}
                    _bind_upload(edits, new_node, step, attachments, patch)
                    dh._patch_edit(edits, new_node, patch)
                    edited_targets.append(key)
            if free:
                free_added.update(created_ids)
            if ref := step.get("ref"):
                refs[str(ref).strip()] = created_ids[0]
            primary_target = primary_target or created_ids[0]

        elif op == "remove":
            raw_ids = [*(step.get("nodeIds") or ()), *([step["nodeId"]] if step.get("nodeId") else [])]
            explicit_ids = [_resolve_node_ref(item, refs, "remove.nodeId") for item in raw_ids]
            drop_artifacts = [str(item).strip() for item in (step.get("artifacts") or ()) if str(item).strip()]
            keep_artifacts = [str(item).strip() for item in (step.get("keepArtifacts") or ()) if str(item).strip()]
            if drop_artifacts:
                unknown = [item for item in drop_artifacts if item not in PRODUCTS]
                if unknown:
                    raise ValueError(f"第 {index} 步：未知产物类型 {', '.join(unknown)}。")
                if gated := set(drop_artifacts) & dh._GATES:
                    raise dh.DirectorBlocked(f"小导不能移除独立审片或合规门禁（{', '.join(sorted(gated))}）。")
            if keep_artifacts:
                unknown = [item for item in keep_artifacts if item not in PRODUCTS]
                if unknown:
                    raise ValueError(f"第 {index} 步：未知产物类型 {', '.join(unknown)}。")
                keep_set = set(keep_artifacts)
                keep_set.update(dh._GATES)
                kept_ids = [node["id"] for node in current_plan["nodes"] if node["artifact"] not in keep_set]
            else:
                kept_ids = []
            art_ids = [node["id"] for node in current_plan["nodes"] if node["artifact"] in set(drop_artifacts)] if drop_artifacts else []
            remove_ids = list(dict.fromkeys([*explicit_ids, *art_ids, *kept_ids]))
            if not remove_ids:
                if not explicit_ids and not drop_artifacts and not keep_artifacts:
                    raise ValueError(f"第 {index} 步：remove 需要指定 nodeId / nodeIds / artifacts / keepArtifacts 之一。")
                raise ValueError("当前画布上没有匹配要删除的节点。")
            for key in remove_ids:
                if key not in by_id:
                    raise ValueError(f"第 {index} 步：节点 {key} 不在当前画布上。")
                if restricted_targets and key not in restricted_targets:
                    raise ValueError("模型提出的操作超出本消息引用的节点，请重新指定目标。")
                if by_id[key]["artifact"] in dh._GATES:
                    raise dh.DirectorBlocked("小导不能移除独立审片或合规门禁。")
                dh._delete(request, key)
                removed_targets.append(key)
            primary_target = primary_target or remove_ids[0]

        elif op in {"link", "unlink"}:
            source_id = _resolve_node_ref(step.get("sourceId"), refs, f"{op}.sourceId")
            target_id = _resolve_node_ref(step.get("targetId"), refs, f"{op}.targetId")
            if source_id not in by_id or target_id not in by_id:
                raise ValueError(f"第 {index} 步：连线两端必须都是当前画布上的节点。")
            # A selected reference can feed a new sketch. Existing unselected nodes stay out of scope.
            if restricted_targets and not ({source_id, target_id} <= restricted_targets | free_added):
                raise ValueError("模型提出的操作超出本消息引用的节点，请重新指定目标。")
            gate_link = (op == "link" and by_id[source_id]["artifact"] == "review.precompose"
                         and by_id[target_id]["artifact"] == "episode.master")
            if (by_id[source_id]["artifact"] in dh._GATES or by_id[target_id]["artifact"] in dh._GATES) and not gate_link:
                raise dh.DirectorBlocked("独立审片和合规的连线由用户在画布配置。")
            edge = {"from": source_id, "to": target_id}
            links = [row for row in request.get("links", []) if row != edge]
            excluded = [row for row in request.get("excludedLinks", []) if row != edge]
            request["links"] = [*links, edge] if op == "link" else links
            request["excludedLinks"] = [*excluded, edge] if op == "unlink" else excluded
            extra_diff.append({"label": "连线目标" if op == "link" else "断开连线", "nodeId": target_id,
                               "after": f"{by_id[source_id]['title']} → {by_id[target_id]['title']}"})
            primary_target = primary_target or target_id

        elif op == "edit":
            raw_ids = [*(step.get("nodeIds") or ()), *([step["nodeId"]] if step.get("nodeId") else [])]
            edit_ids = [_resolve_node_ref(item, refs, "edit.nodeId") for item in raw_ids]
            if artifact_filter := step.get("artifact"):
                if artifact_filter not in PRODUCTS:
                    raise ValueError(f"第 {index} 步：未知产物类型 {artifact_filter!r}。")
                edit_ids.extend(node["id"] for node in current_plan["nodes"] if node["artifact"] == artifact_filter)
            edit_ids = list(dict.fromkeys(edit_ids))
            if not edit_ids:
                raise ValueError(f"第 {index} 步：edit 需要指定 nodeId / nodeIds / artifact。")
            patch = _normalize_edit_patch(step.get("patch"))
            character_refs = validate_character_refs(harness, context, patch)
            for node_id in edit_ids:
                node = by_id.get(node_id)
                if node is None:
                    raise ValueError(f"第 {index} 步：节点 {node_id} 不在当前画布上。")
                if restricted_targets and node_id not in restricted_targets and node_id not in free_added:
                    raise ValueError("模型提出的操作超出本消息引用的节点，请重新指定目标。")
                if (patch.get("seriesAssetId") and node["artifact"] != "character.anchor_set"
                        or character_refs and node["artifact"] != "shot.image"):
                    raise ValueError("seriesAssetId 用于角色参考图，seriesReferenceIds 用于镜头首帧。")
                if patch.get("adoptReference") is True and len(edit_ids) > 1 and attachments:
                    raise ValueError("直接采用图片时请逐个指定角色节点。")
                _bind_upload(edits, node, step, attachments, patch)
                dh._patch_edit(edits, node, patch)
                if "prompt" in patch and node["artifact"] in {"character.anchor_set", "prop.image"}:
                    entry = edits[node_id]
                    entry.pop("seriesPromptHash", None)
                    if from_model and continuous_frames and node.get("seriesReference") and entry.get("prompt"):
                        entry["seriesPromptHash"] = digest(entry["prompt"])
                edited_targets.append(node_id)
            primary_target = primary_target or edit_ids[0]

        elif op == "plan":
            patch: dict[str, Any] = {}
            use_uploaded = step.get("useUploadedScript") is True
            for field in ("productionSeconds", "productionShotTarget"):
                if field in step:
                    patch[field] = step[field]
            if "scriptMode" in step:
                if step["scriptMode"] not in ("auto", "direct", "review", "revise"):
                    raise ValueError("无效的剧本处理方式。")
                if "shotCount" in step:
                    raise ValueError("切换剧本处理时请保留分镜师模式，另行调整镜头数。")
                patch["scriptMode"] = step["scriptMode"]
            if "sceneTarget" in step:
                if step.get("scriptMode", request.get("scriptMode")) in ("direct", "review") and "scriptMode" not in step:
                    raise ValueError("当前沿用原文，请先选择改写再设置场次数。")
                patch["productionSceneTarget"] = step["sceneTarget"]
            for field in ("videoInput", "videoModel"):
                if field in step:
                    patch[field] = step[field]
            if step.get("shotCount") is not None:
                patch["shotCount"] = int(step["shotCount"])
            if step.get("style"):
                patch["style"] = str(step["style"]).strip()
            if step.get("pace"):
                patch["pace"] = str(step["pace"]).strip()
            if step.get("products"):
                unknown = [item for item in step["products"] if item not in PRODUCTS]
                if unknown:
                    raise ValueError(f"未知产物类型：{', '.join(unknown)}")
                patch["products"] = list(dict.fromkeys(step["products"]))
            if from_model and "script" in step:
                raise dh.DirectorBlocked("小导可以拟计划和提示词。完整剧本请由编剧交付或由用户导入。")
            if not patch and not use_uploaded:
                raise ValueError(f"第 {index} 步：plan 至少需要指定一项计划设置。")
            if frame_defaults is not None:
                request["frameDefaults"] = frame_defaults
            if scene_target is not None:
                request["productionSceneTarget"] = scene_target
            if bind_scene:
                request.setdefault("sceneContinuity", True)
            if creative_brief:
                if before["nodes"] or request.get("script") or use_uploaded:
                    raise ValueError("请在空白画布上使用创作简报。")
                request.update(manual=False, script=creative_brief, shotMode="storyboard")
                if scene_origin:
                    request["sceneOrigin"] = scene_origin
            if use_uploaded:
                source = "\n\n".join(
                    str(item.get("text") or "").strip()
                    for item in (attachments or ())
                    if isinstance(item, dict) and item.get("kind") == "text" and str(item.get("text") or "").strip()
                )
                if not source:
                    raise ValueError("未找到可用的剧本文本附件或粘贴原文。请把编排要求单独写在剧本开头或末尾一行，或上传文本文件。")
                if len(source) > MAX_EPISODE_SCRIPT:
                    raise ValueError("合并剧本超过 60000 字，请使用「导入剧本并编排 → 系列分集」分集处理。")
                was_manual = bool(request.get("manual"))
                from little_crew.agent.manuscript import long_prose
                if long_prose(source):
                    # New source material does not inherit an earlier short-film brief.
                    for field in ("productionSeconds", "productionShotTarget", "productionSceneTarget"):
                        request.pop(field, None)
                    patch.setdefault("scriptMode", "direct")
                request["script"] = source
                request["manual"] = False
                request["shotMode"] = "storyboard"
                for stale in ("productionScenes", "characterRoster", "shotLayout", "shotLayoutBasis", "shotCount"):
                    request.pop(stale, None)
                if was_manual:
                    prior_gates = sorted(dh._GATES & {node["artifact"] for node in current_plan["nodes"]})
                    if prior_gates and patch.get("products"):
                        patch["products"] = list(dict.fromkeys([*patch["products"], *prior_gates]))
                    elif prior_gates:
                        from little_crew.runtime.engine_canvas import STORYBOARD_DEFAULT_EXTRAS
                        request["products"] = list(dict.fromkeys([
                            *(request.get("products") or sorted(default_products())),
                            *STORYBOARD_DEFAULT_EXTRAS,
                            *prior_gates,
                        ]))
                    for field in ("additions", "links", "excludedLinks", "excludedNodes", "productOverrides"):
                        request.pop(field, None)
                extra_diff.append({"label": "导入剧本", "after": f"采用用户原文（{len(source)} 字）"})
            if not request.get("script", "").strip() and "shotCount" in patch:
                raise ValueError("当前是手动画布或尚未编排剧本，不能修改全局镜头数。")
            if "products" in patch and request.get("manual"):
                if not request.get("script", "").strip():
                    raise ValueError("请先提供剧本，才能按产物列表编排。")
                request.update(manual=False, shotMode="storyboard")
            if "scriptMode" in patch:
                if request.get("manual") or not (request.get("script") or "").strip():
                    raise ValueError("请先提供剧本原文。")
                if patch["scriptMode"] in ("direct", "review") and is_production_brief(request["script"]):
                    raise ValueError("当前只有制作简报，请提供要沿用的剧本原文。")
                request["shotMode"] = "storyboard"
                if patch["scriptMode"] in ("direct", "review"):
                    if "productionSceneTarget" in patch:
                        raise ValueError("沿用原文不能同时改写场数，请选择改写模式。")
                    if "products" in patch:
                        request["products"] = patch.pop("products")
                        if "episode.master" in request["products"]:
                            request["products"] = list(dict.fromkeys([*request["products"], *sorted(dh._GATES)]))
                    for key in ("productionScenes", "characterRoster", "shotLayout", "shotLayoutBasis",
                                "productionSceneTarget", "shotCount"):
                        request.pop(key, None)
                    if isinstance(request.get("products"), list):
                        request["products"] = [key for key in request["products"]
                                               if key not in {"script.draft", "script.planning"}]
                        if patch["scriptMode"] == "review":
                            request["products"].append("script.planning")
                    # Explicit empty edit prevents the UI restoring an old rewrite prompt over the source.
                    edits["script.final:" + current_plan["episodeId"]] = {}
                elif patch["scriptMode"] == "revise" and isinstance(request.get("products"), list):
                    request["products"] = list(dict.fromkeys(["script.draft", "script.planning", *request["products"]]))
            request.update(patch)
            if "products" in patch and not request.get("manual"):
                selected = request.get("products") or sorted(default_products())
                if "episode.master" in selected:
                    request["products"] = list(dict.fromkeys([*selected, *sorted(dh._GATES)]))
            if "shotCount" in patch:
                for field in ("shotMode", "shotLayout", "shotLayoutBasis"):
                    request.pop(field, None)

        elif op == "previs":
            node_id = _resolve_node_ref(step.get("nodeId"), refs, "previs.nodeId")
            node = by_id.get(node_id)
            if node is None or node["artifact"] != "previs.layouts":
                raise ValueError(f"第 {index} 步：请指定一个白模预演节点。")
            if restricted_targets and node_id not in restricted_targets:
                raise ValueError("模型提出的操作超出本消息引用的节点，请重新指定目标。")
            cleaned = _normalize_previs_patch(step.get("previsPatch"))
            shot_id = str(step.get("previsShotId") or node.get("params", {}).get("shotId") or "")
            if not shot_id:
                raise ValueError(f"第 {index} 步：请指定要修改的白模镜头 previsShotId。")
            previs_edits.setdefault(node_id, {})[shot_id] = cleaned
            extra_diff.append({"label": "白模镜头", "nodeId": node_id, "after": f"{node['title']} · {shot_id}"})
            extra_risks.append("白模布局改动后需要重新渲染该镜头才能看到新画面。")
            primary_target = primary_target or node_id

        elif op == "adopt_character":
            asset_id = str(step.get("assetId") or "").strip()
            validate_character_refs(harness, context, {"seriesAssetId": asset_id})
            label = str(step.get("label") or "").strip()
            sheet = str(step.get("sheet") or "").strip()
            names = {value for value in (label, sheet) if value}
            anchors = [node for node in current_plan["nodes"]
                       if node["artifact"] == "character.anchor_set"
                       and any(name.casefold() in str(node.get("title", "")).casefold() for name in names)]
            shots = [node for node in current_plan["nodes"]
                     if node["artifact"] == "shot.image"
                     and names & {str(value) for value in (node.get("shotIdentity") or {}).get("characters", [])}]
            targets = [*anchors, *shots]
            if not asset_id or not targets:
                raise ValueError(f"画布上没有可绑定「{label or sheet or '该角色'}」的角色参考图或镜头节点。")
            if restricted_targets and any(n["id"] not in restricted_targets for n in targets):
                raise ValueError("批量绑定超出了本次指定的节点范围。")
            for node in anchors:
                edits[node["id"]] = {**edits.get(node["id"], {}), "seriesAssetId": asset_id}
                edited_targets.append(node["id"])
            for node in shots:
                existing = edits.get(node["id"], {})
                existing_refs = list(dict.fromkeys([*(existing.get("seriesReferenceIds") or []), asset_id]))
                edits[node["id"]] = {**existing, "seriesReferenceIds": existing_refs}
                edited_targets.append(node["id"])
            extra_risks.append("已生成的首帧和视频在绑定人物资产后需要重跑相关节点。")

        elif op == "register_asset":
            if len(operations) > 1:
                raise ValueError("存入资产库操作请单独提交。")
            kind = str(step.get("assetKind") or "")
            name = str(step.get("name") or "").strip()
            url = _attached_image(step, attachments)
            if kind not in {"character", "scene", "prop"} or not name or len(name) > 80:
                raise ValueError("资产类型、名称或图片无效。")
            if not context.get("seriesKey"):
                raise ValueError("请先打开一个系列项目，才能保存资产。")
            change = {"op": "register-asset", "assetKind": kind, "name": name, "url": url,
                      "request": request, "edits": edits,
                      "planHash": before["hash"], "nextPlanHash": before["hash"]}
            return {"kind": "proposal", "id": harness._register(context, change), "op": "register-asset",
                    "assetPreview": url,
                    "reply": f"将原图存为本系列的「{name}」{'角色' if kind == 'character' else '场景' if kind == 'scene' else '道具'}资产，不重新生成图片。",
                    "diff": [{"label": "存入资产库", "after": name, "nodeId": None}],
                    "cost": {"status": "local", "estimatedCny": 0},
                    "risks": [], "affected": [], "manualRun": False, "autoRun": False,
                    "observation": observation}
        else:
            raise ValueError(f"不支持的批量操作类型：{op}")

    after = build_engine_plan(request)
    after_ids = {node["id"] for node in after["nodes"]}
    after_artifacts = {node["artifact"] for node in after["nodes"]}
    if preserve_existing and {n["id"] for n in before["nodes"]} - after_ids:
        raise ValueError("该方案会替换已有节点，请保留当前画布，另开一集或明确指定要改的节点。")
    migrated_manual = bool(context["request"].get("manual")) and not request.get("manual")
    planned_products = set(request.get("products") or ())
    delivery_gates = [node for node in before["nodes"]
                      if node["artifact"] in dh._GATES and node["id"] not in after_ids
                      and not (migrated_manual and (node["artifact"] in after_artifacts
                                                    or node["artifact"] in planned_products))]
    if delivery_gates:
        raise dh.DirectorBlocked("计划改动会移除独立审核，不能由小导执行。")

    edits = {key: value for key, value in edits.items() if key in after_ids}
    if creation_reference is not None:
        # Only the server can bind a validated attachment, never a model-authored patch or URL.
        from little_crew.runtime.node_workflow_media import reference_ids
        key = refs.get("result")
        if (key not in free_added or key not in after_ids or len(creation_reference) != 1
                or reference_ids(creation_reference) not in (["referenceImage"], ["referenceVideo"], ["referenceImages"])):
            raise ValueError("参考素材必须属于本轮新建的目标节点。")
        if "referenceImages" in creation_reference and (
                edits[key].get("comfyInput") != "multi" or not 2 <= len(creation_reference["referenceImages"]) <= 3):
            raise ValueError("参考素材必须属于本轮新建的目标节点。")
        edits[key].update(creation_reference, adoptReference=False)
    if frame_defaults:
        from little_crew.runtime.engine_canvas import frame_edits
        edits.update(frame_edits(request, after, edits))
        from little_crew.runtime.director_capabilities import frame_choices
        extra_diff.extend(frame_choices(frame_defaults))
    if production_direction:
        from little_crew.runtime.role_overrides import model_choices
        configured = next((m["id"] for m in model_choices() if m["configured"]), None)
        previous = {n["id"] for n in before["nodes"]}
        for node in after["nodes"]:
            if node["artifact"] == "shot.list" and not creative_brief:
                edit = edits.setdefault(node["id"], {})
                prior = edit.get("prompt") or node["params"].get("prompt", "")
                if production_direction not in prior:
                    edit["prompt"] = "\n".join(filter(None, (prior, production_direction)))
            if (node["id"] not in previous and "source" not in node and node["engine"] == "text"
                    and "model" in PRODUCTS[node["artifact"]].get("controls", ())):
                if configured:
                    edits.setdefault(node["id"], {}).setdefault("model", configured)
                else:
                    extra_risks.append("编剧或分镜师尚无已配置的文本模型，请先在设置中选择。")
    for key in free_added & after_ids:
        if edits.get(key, {}).get("videoInput") == "text" and any(
            edge["to"] == key and edge["label"] != "script.draft" for edge in after["edges"]
        ):
            raise ValueError("文生视频会忽略已连接的图片，请保留图片取材或移除图片连线")

    edited_targets = list(dict.fromkeys(key for key in edited_targets if key in after_ids))
    rows = dh._diff(before, after, context["request"], request, context["edits"], edits)
    rows.extend(extra_diff)
    if not rows:
        raise ValueError("这组操作没有产生实际画布变更。")

    before_nodes = {node["id"]: node for node in before["nodes"]}
    after_nodes = {node["id"]: node for node in after["nodes"]}
    node_info = {**before_nodes, **after_nodes}
    direct_changed = {row["nodeId"] for row in rows if row.get("nodeId")}
    affected_set = _collect_downstream(before["edges"] + after["edges"], direct_changed)
    if "plan" in ops_seen:
        affected_set = set(after_ids)
    upstream = selection_inputs(after, free_added=free_added)
    is_plan_op = "plan" in ops_seen
    affected_items = [
        {
            "id": key, "title": node_info[key]["title"],
            "agent": node_creator(node_info[key]),
            "requires": [source for source in upstream.get(key, []) if source in affected_set],
            "defaultSelected": True if is_plan_op else key in direct_changed,
        }
        for key in dict.fromkeys(node_info) if key in affected_set and key in node_info
    ]

    has_remove = bool(removed_targets)
    multi_edit = len(operations) == 1 and ops_seen[0] == "edit" and len(edited_targets) > 1
    single_op = len(operations) == 1 and not previs_edits and not multi_edit
    op_name = {"adopt_character": "adopt-character"}.get(ops_seen[0], ops_seen[0]) if single_op else (
        "previs-edit" if len(operations) == 1 and previs_edits else "batch"
    )
    risks = list(dict.fromkeys([
        *(["这是节点输入改动，需要重跑相关节点（及其下游）才生效。"] if set(edited_targets) & before_nodes.keys() else []),
        *(["移除画布节点后，相关连线和下游结果可能需要更新。"] if has_remove else []),
        *extra_risks,
    ]))
    change: dict[str, Any] = {
        "op": op_name, "target": primary_target, "request": request, "edits": edits,
        "editedTargets": edited_targets, "planHash": before["hash"], "nextPlanHash": after["hash"],
    }
    if preserve_existing:
        change["preserveIds"] = sorted(before_nodes)
    if (free_added and direct_changed <= free_added and set(ops_seen) <= {"add", "edit", "link"}):
        change["sketchIds"] = sorted(free_added)
    if removed_targets:
        change["targets"] = removed_targets
    if previs_edits:
        change["previsEdits"] = previs_edits

    token = harness._register(context, change, None, [item["id"] for item in affected_items])
    result: dict[str, Any] = {
        "kind": "proposal", "id": token, "op": op_name, "diff": rows,
        "cost": {"status": "local", "estimatedCny": 0}, "risks": risks,
        "affected": affected_items, "manualRun": False, "observation": observation,
        "autoApply": single_op and not has_remove,
        "autoRun": False,
        "highRisk": has_remove or len(removed_targets) > 0,
    }
    if summary:
        result["reply"] = summary
    if not change.get("sketchIds") and (edited_targets or removed_targets or any(
            item in {"add", "link", "unlink", "plan"} for item in ops_seen)):
        result["needsRerun"] = [{"id": key, "title": node["title"]} for key, node in after_nodes.items()
                                if key in affected_set and "source" not in node][:8]
    return result


def validated_episode_brief(context: Mapping[str, Any], brief_args: Mapping[str, Any]) -> dict:
    """Validate the destination-independent fields before registering a single proposal."""
    if not isinstance(context, Mapping) or not isinstance(context.get("request"), dict):
        raise ValueError("工作台上下文无效。")
    fmt = str(brief_args.get("format") or "").strip()
    theme = str(brief_args.get("theme") or "").strip()
    if not fmt or not theme:
        raise ValueError("新建分集需要提供 format（体裁）和 theme（主题）。")
    seconds = int(brief_args.get("seconds") or 60)
    if not 10 <= seconds <= 600:
        raise ValueError("成片时长 seconds 需在 10–600 秒之间。")
    brief: dict[str, Any] = {
        "format": fmt, "theme": theme,
        "style": str(brief_args.get("style") or "电影写实").strip(),
        "audience": str(brief_args.get("audience") or "大众").strip(),
        "seconds": seconds, "preproduction": bool(brief_args.get("preproduction", False)),
    }
    for field in ("videoInput", "videoModel"):
        if field in brief_args:
            brief[field] = brief_args[field]
    if brief_args.get("sceneTarget") is not None:
        scene_target = int(brief_args["sceneTarget"])
        if not 1 <= scene_target <= 40:
            raise ValueError("sceneTarget 需在 1–40 之间。")
        brief["sceneTarget"] = scene_target
    if brief_args.get("shotTarget") is not None:
        shot_target = int(brief_args["shotTarget"])
        if not 1 <= shot_target <= STORYBOARD_CAPACITY:
            raise ValueError(f"shotTarget 需在 1–{STORYBOARD_CAPACITY} 之间。")
        brief["shotTarget"] = shot_target
    return brief
