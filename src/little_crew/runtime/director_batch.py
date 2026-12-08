"""Batch canvas proposal engine and structured episode brief builder with hard red-line guards."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from typing import Any, Mapping
from uuid import uuid4

from little_crew.runtime import director_harness as dh
from little_crew.runtime.engine_canvas import DEFAULT_PRODUCTS, PRODUCTS, STORYBOARD_CAPACITY, build_engine_plan

_PREVIS_FIELDS = {"shot", "subjects", "set", "placement", "referenceImage"}
_PREVIS_SHOT_FIELDS = ("shot_size", "camera_movement", "lens_mm", "angle_deg", "azimuth_deg", "duration_sec")
_INT_FIELDS = {"width", "height", "steps", "seed", "maxTokens"}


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


def propose_batch_changes(harness, context: Mapping[str, Any], operations: list[Mapping[str, Any]], *,
                          summary: str = "", restricted_targets: set[str] | None = None,
                          from_model: bool = True, brief: Any = None,
                          attachments: list[dict[str, Any]] | None = None) -> dict:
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
        ops_seen.append(op)
        current_plan = build_engine_plan(request)
        by_id = {node["id"]: node for node in current_plan["nodes"]}

        if op == "add":
            artifact = step.get("artifact")
            if artifact not in PRODUCTS:
                raise ValueError(f"第 {index} 步：未知的产物类型 {artifact!r}。")
            count = max(1, min(20, int(step.get("count") or 1)))
            right = max((node["position"]["x"] for node in current_plan["nodes"]), default=-230)
            additions = list(request.get("additions", []))
            created_ids: list[str] = []
            for offset in range(count):
                short_id = uuid4().hex
                additions.append({
                    "id": short_id, "artifact": artifact,
                    "position": {"x": min(right + 310 + offset * 310, 49500), "y": 90},
                })
                created_ids.append(f"{artifact}:manual-{short_id}")
            request["additions"] = additions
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
                if "episode.master" in keep_set:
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
                if not keep_artifacts and by_id[key]["artifact"] in dh._GATES:
                    raise dh.DirectorBlocked("小导不能移除独立审片或合规门禁。")
                dh._delete(request, key)
                removed_targets.append(key)
            primary_target = primary_target or remove_ids[0]

        elif op in {"link", "unlink"}:
            source_id = _resolve_node_ref(step.get("sourceId"), refs, f"{op}.sourceId")
            target_id = _resolve_node_ref(step.get("targetId"), refs, f"{op}.targetId")
            if source_id not in by_id or target_id not in by_id:
                raise ValueError(f"第 {index} 步：连线两端必须都是当前画布上的节点。")
            if restricted_targets and (source_id not in restricted_targets or target_id not in restricted_targets):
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
            for node_id in edit_ids:
                node = by_id.get(node_id)
                if node is None:
                    raise ValueError(f"第 {index} 步：节点 {node_id} 不在当前画布上。")
                if restricted_targets and node_id not in restricted_targets:
                    raise ValueError("模型提出的操作超出本消息引用的节点，请重新指定目标。")
                dh._patch_edit(edits, node, patch)
                edited_targets.append(node_id)
            primary_target = primary_target or edit_ids[0]

        elif op == "plan":
            patch: dict[str, Any] = {}
            use_uploaded = step.get("useUploadedScript") is True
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
                raise ValueError(f"第 {index} 步：plan 至少需要 useUploadedScript/shotCount/style/pace/products 之一。")
            if use_uploaded:
                source = "\n\n".join(
                    str(item.get("text") or "").strip()
                    for item in (attachments or ())
                    if isinstance(item, dict) and item.get("kind") == "text" and str(item.get("text") or "").strip()
                )
                if not source:
                    raise ValueError("当前消息没有已上传的剧本文本附件。")
                if len(source) > 12000:
                    raise ValueError("合并剧本超过 12000 字，请使用「导入剧本并编排 → 系列分集」分集处理。")
                was_manual = bool(request.get("manual"))
                request["script"] = source
                request["manual"] = False
                request["shotMode"] = "storyboard"
                for stale in ("productionScenes", "characterRoster", "shotLayout", "shotLayoutBasis", "shotCount"):
                    request.pop(stale, None)
                if was_manual:
                    prior_gates = sorted(dh._GATES & {node["artifact"] for node in current_plan["nodes"]})
                    if prior_gates and not patch.get("products"):
                        from little_crew.runtime.engine_canvas import STORYBOARD_DEFAULT_EXTRAS
                        request["products"] = list(dict.fromkeys([
                            *(request.get("products") or sorted(DEFAULT_PRODUCTS)),
                            *STORYBOARD_DEFAULT_EXTRAS,
                            *prior_gates,
                        ]))
                    for field in ("additions", "links", "excludedLinks", "excludedNodes", "productOverrides"):
                        request.pop(field, None)
                extra_diff.append({"label": "导入剧本", "after": f"采用上传附件（{len(source)} 字）"})
            if not request.get("script", "").strip() and "shotCount" in patch:
                raise ValueError("当前是手动画布或尚未编排剧本，不能修改全局镜头数。")
            if "products" in patch and request.get("manual"):
                if not request.get("script", "").strip():
                    raise ValueError("请先提供剧本，才能按产物列表编排。")
                request.update(manual=False, shotMode="storyboard")
            request.update(patch)
            if "products" in patch and not request.get("manual"):
                selected = request.get("products") or sorted(DEFAULT_PRODUCTS)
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
            label = str(step.get("label") or "").strip()
            sheet = str(step.get("sheet") or "").strip()
            names = {value for value in (label, sheet) if value}
            anchors = [node for node in current_plan["nodes"]
                       if node["artifact"] == "character.anchor_set"
                       and any(name.casefold() in str(node.get("title", "")).casefold() for name in names)]
            shots = [node for node in current_plan["nodes"]
                     if node["artifact"] in {"shot.image", "shot.video"}
                     and names & {str(value) for value in (node.get("shotIdentity") or {}).get("characters", [])}]
            targets = [*anchors, *shots]
            if not asset_id or not targets:
                raise ValueError(f"画布上没有可绑定「{label or sheet or '该角色'}」的角色参考图或镜头节点。")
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
            url = str(step.get("url") or "").strip()
            if kind not in {"character", "scene", "prop"} or not name or not url:
                raise ValueError("资产类型、名称或图片无效。")
            if not re.fullmatch(r"/v1/workflow-media/[a-f0-9]{32}\.(?:png|jpg|webp)", url):
                raise ValueError("资产图片必须是已上传的图片。")
            if not context.get("seriesKey"):
                raise ValueError("请先打开一个系列项目，才能保存资产。")
            change = {"op": "register-asset", "assetKind": kind, "name": name, "url": url,
                      "request": request, "edits": edits,
                      "planHash": before["hash"], "nextPlanHash": before["hash"]}
            return {"kind": "proposal", "id": harness._register(context, change), "op": "register-asset",
                    "reply": summary or f"将把这张图保存为「{name}」资产。",
                    "diff": [{"label": "存入资产库", "after": name, "nodeId": None}],
                    "cost": {"status": "local", "estimatedCny": 0},
                    "risks": [], "affected": [], "manualRun": False, "autoRun": False,
                    "observation": observation}
        else:
            raise ValueError(f"不支持的批量操作类型：{op}")

    after = build_engine_plan(request)
    after_ids = {node["id"] for node in after["nodes"]}
    after_artifacts = {node["artifact"] for node in after["nodes"]}
    migrated_manual = bool(context["request"].get("manual")) and not request.get("manual")
    planned_products = set(request.get("products") or ())
    delivery_gates = [node for node in before["nodes"]
                      if node["artifact"] in dh._GATES and node["id"] not in after_ids
                      and not (migrated_manual and (node["artifact"] in after_artifacts
                                                    or node["artifact"] in planned_products))]
    if delivery_gates and any(node["artifact"] == "episode.master" for node in after["nodes"]):
        raise dh.DirectorBlocked("计划改动会移除独立审核，不能由小导执行。")

    edits = {key: value for key, value in edits.items() if key in after_ids}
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
    upstream: dict[str, list[str]] = {}
    for edge in after.get("edges", []):
        if not edge.get("optional"):
            upstream.setdefault(edge["to"], []).append(edge["from"])
    is_plan_op = "plan" in ops_seen
    affected_items = [
        {
            "id": key, "title": node_info[key]["title"],
            "agent": PRODUCTS[node_info[key]["artifact"]]["provider"],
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
        *(["这是节点输入改动，需要重跑相关节点（及其下游）才生效。"] if edited_targets else []),
        *(["移除画布节点后，相关连线和下游结果可能需要更新。"] if has_remove else []),
        *extra_risks,
    ]))
    change: dict[str, Any] = {
        "op": op_name, "target": primary_target, "request": request, "edits": edits,
        "editedTargets": edited_targets, "planHash": before["hash"], "nextPlanHash": after["hash"],
    }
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
    if edited_targets or removed_targets or any(item in {"add", "link", "unlink", "plan"} for item in ops_seen):
        result["needsRerun"] = [{"id": key, "title": node_info[key]["title"]}
                                for key in affected_set if key in node_info][:8]
    return result


def propose_episode_brief_structured(harness, context: Mapping[str, Any], brief_args: Mapping[str, Any],
                                     *, current_plan_hash: str) -> dict:
    """Validate structured creative brief parameters and propose a new episode workflow."""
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
    proposal = harness._propose_production(brief, dict(context), current_plan_hash)
    proposal["autoRun"] = False
    return proposal
