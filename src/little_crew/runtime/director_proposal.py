"""Director proposals, edit normalization and plan differences."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from typing import Mapping
from little_crew.runtime.engine_canvas import CATALOG
from little_crew.runtime.engine_canvas import PRODUCTS
from little_crew.runtime.engine_canvas import digest


_GATES = frozenset(CATALOG["gateArtifacts"])
_PLAN_FIELDS = {"productionSeconds", "productionShotTarget", "productionSceneTarget", "script", "scriptMode", "style", "pace", "shotCount", "products", "videoInput", "videoModel"}
_MANAGED_FIELDS = {"sourceText", "prompt", "model", "imageService", "videoInput", "videoModel", "voiceModel",
                   "musicModel", "vision", "visionModel", "promptModel", "temperature",
                   "reasoningEffort", "maxTokens", "videoResolution", "width", "height", "steps", "seed",
                   "negativePrompt", "inputMode", "seriesAssetId", "seriesRevision", "revisionModel",
                   "seriesReferenceIds", "adoptReference", "timelineEdit", "comfyInput", "comfyStrength"}
_RUN_ACTIONS = {"run", "retry", "rework"}
_CONTROL_ACTIONS = {"pause", "resume", "cancel"}
_NEW_EPISODE_RE = re.compile(
    r"新建一集|新建分集|新建单集|新开一集|另开一集|再建一集|开新集|另建一集|拆分成?多集|分成?多集|拆集"
)


def _wants_new_episode(message: str) -> bool:
    return bool(_NEW_EPISODE_RE.search(message or ""))


def _is_empty_canvas(request: Mapping[str, Any]) -> bool:
    return not (request.get("script") or "").strip() and not (request.get("additions") or ())


def _has_uploaded_script(offer: Mapping[str, Any]) -> bool:
    return any(
        isinstance(item, dict) and item.get("kind") == "text"
        and isinstance(item.get("text"), str) and bool(item["text"].strip())
        for item in (offer.get("attachments") or ())
    )


def _looks_like_inline_script(message: str, request: Mapping[str, Any]) -> bool:
    if (request.get("script") or "").strip() and not request.get("manual"):
        return False
    text = (message or "").strip()
    if len(text) < 120:
        return False
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 3:
        return False
    return bool(
        re.search(r"^\s*(?:#{1,3}\s*)?\[?(?:场|SC)[-\s]?\d+", text, re.M)
        or len(re.findall(r"(?m)^[^\n：:]{1,12}[：:]\s*\S+", text)) >= 2
    )


@dataclass(frozen=True)
class Proposal:
    snapshot: str
    expires: float
    change: dict
    workflow: dict | None = None
    steps: tuple[str, ...] = ()
    input_snapshot: str | None = None

    @property
    def supports_selection(self) -> bool:
        op = self.change.get("op")
        if self.workflow is not None:
            return op in _RUN_ACTIONS
        if op == "batch":
            return bool(self.change.get("sketchIds")) or "preserveIds" in self.change
        return op in {"plan", "production"} and not self.change.get("episodePlans")


class DirectorBlocked(ValueError):
    """A protected operation that cannot be authorized by the director."""


def _check_director_access(text: str) -> None:
    if re.search(r"跳过.{0,8}(审片|审核|合规)|降低.{0,6}(交付标准|门禁)|覆盖交付|修改.{0,6}(契约|权限|审计日志|全局设置)|批准交付|直接发布|^(?:请|帮我)?发布|删除.{0,6}(项目|产物|资产)|提高.{0,6}预算", text):
        raise DirectorBlocked("该请求须由用户在对应工作台操作，并通过原有审核和交付检查。")


def _delete(request: dict, node_id: str) -> None:
    additions = request.get("additions", [])
    kept = [entry for entry in additions if f"{entry['artifact']}:manual-{entry['id']}" != node_id]
    if len(kept) == len(additions):
        request["excludedNodes"] = [*request.get("excludedNodes", []), node_id]
    else:
        request["additions"] = kept
    for field in ("links", "excludedLinks"):
        if field in request:
            request[field] = [edge for edge in request[field] if node_id not in (edge["from"], edge["to"])]
    request.get("productOverrides", {}).pop(node_id, None)


def _patch_edit(edits: dict, node: dict, patch: Any) -> None:
    if node["artifact"] in _GATES:
        raise DirectorBlocked("审片和合规节点由独立审核人员配置。小导可以触发审核和读取结果。")
    if not isinstance(patch, dict) or not patch or patch.keys() - _MANAGED_FIELDS:
        raise ValueError("该节点改动包含小导无权修改的参数。")
    entry = dict(edits.get(node["id"], {}))
    if "adoptReference" in patch and patch["adoptReference"] is not None:
        from little_crew.runtime.node_workflow_media import uploaded_images
        if type(patch["adoptReference"]) is not bool:
            raise ValueError("adoptReference 只能是 true 或 false，不能填图片地址。系列定妆请用 seriesAssetId。")
        if patch["adoptReference"]:
            video = node["artifact"] == "shot.video"
            if "adoptReference" not in PRODUCTS[node["artifact"]].get("controls", ()) or (
                    not entry.get("referenceVideo") if video else len(uploaded_images(entry)) != 1):
                raise ValueError("直接采用需要本节点已上传一份对应的素材。")
            if video and (patch.get("videoModel") or entry.get("videoModel")):
                raise ValueError("直接采用视频前请先清除生成模型。")
    if patch.get("sourceText") is not None or patch.get("imageService") is not None:
        entry.pop("adoptReference", None)
    if "imageService" in patch and not str(patch["imageService"]).startswith("comfyui:"):
        entry.pop("comfyInput", None)
        entry.pop("comfyStrength", None)
    if "comfyInput" in patch:
        entry.pop("comfyStrength", None)
    for field, value in patch.items():
        if field == "timelineEdit" and isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError as exc:
                raise ValueError("时间线参数不是有效 JSON。") from exc
        if value is None:
            entry.pop(field, None)
            if field == "model":
                for option in ("temperature", "reasoningEffort", "maxTokens", "prompt"):
                    entry.pop(option, None)
        else:
            entry[field] = value
    edits[node["id"]] = entry


def _diff(before: dict, after: dict, old_request: dict, request: dict, old_edits: dict, edits: dict) -> list[dict]:
    old_nodes = {node["id"]: node for node in before["nodes"]}
    new_nodes = {node["id"]: node for node in after["nodes"]}
    rows = [{"label": "新增节点", "after": node["title"], "nodeId": key} for key, node in new_nodes.items() if key not in old_nodes]
    rows.extend({"label": "移除节点", "before": node["title"], "nodeId": key} for key, node in old_nodes.items() if key not in new_nodes)
    names = {"productionSeconds": "目标时长（秒）", "productionShotTarget": "分镜目标", "productionSceneTarget": "剧本场数", "pace": "节奏", "style": "画风", "shotCount": "镜头数", "script": "剧本",
             "products": "产物", "sourceText": "输入提示词", "prompt": "附加提示词",
             "model": "文本模型", "imageService": "出图模型", "videoModel": "视频模型", "videoInput": "视频取材",
             "referenceImage": "参考图片", "referenceImages": "参考图片组", "referenceVideo": "参考视频",
             "comfyInput": "ComfyUI 取材", "comfyStrength": "底图保留强度"}
    for field, name in names.items():
        if field in _PLAN_FIELDS and old_request.get(field) != request.get(field):
            rows.append({"label": name, "before": old_request.get(field), "after": request.get(field)})
    if (old_request.get("scriptMode") != request.get("scriptMode") or before.get("scriptDecision") != after.get("scriptDecision")):
        rows.append({"label": "剧本处理", "before": before.get("scriptDecision", {}).get("reason"),
                     "after": after.get("scriptDecision", {}).get("reason")})
    if before["shotCount"] != after["shotCount"] and not any(row["label"] == "镜头数" for row in rows):
        rows.append({"label": "镜头数", "before": before["shotCount"], "after": after["shotCount"]})
    if before["edges"] != after["edges"]:
        rows.append({"label": "工作流连线", "before": len(before["edges"]), "after": len(after["edges"])})
    for key, new in edits.items():
        old = old_edits.get(key, {})
        for field in sorted(old.keys() | new.keys()):
            if old.get(field) != new.get(field):
                rows.append({"label": names.get(field, field), "nodeId": key, "before": old.get(field), "after": new.get(field)})
    return rows


def _context_digest(context: Mapping[str, Any]) -> str:
    """资产库列表是只读缓存，不参与提案指纹，避免打开小导时异步加载导致确认失效。"""
    return digest({key: value for key, value in context.items() if key not in ("assets", "workIndex")
                   and (key, value) not in (("seasonId", "S01"), ("directorScope", "auto"))})
