"""Connect director decisions to validated workbench proposals and production tools."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from threading import Lock, Thread
from time import monotonic, sleep, time
from typing import Any, Mapping
from uuid import uuid4

from little_crew.agent.workbench_director import decide, mentioned_nodes, production_brief
from little_crew.runtime import director_batch, director_dialogue, director_policy, director_retrieval, series_bible, series_budget
from little_crew.runtime.director_brief import production_plan
from little_crew.runtime.director_conversation import clarification
from little_crew.runtime.director_task import task_snapshot
from little_crew.runtime.engine_canvas import (
    CATALOG, DEFAULT_PRODUCTS, PRODUCTS, STORYBOARD_CAPACITY, STORYBOARD_DEFAULT_EXTRAS, _ports, build_engine_plan, digest, engine_workflow, workflow_board_identity,
    workflow_input_versions,
)


_GATES = frozenset(CATALOG["gateArtifacts"])
_PLAN_FIELDS = {"script", "scriptMode", "style", "pace", "shotCount", "products"}
_MANAGED_FIELDS = {"sourceText", "prompt", "model", "imageService", "videoModel", "voiceModel",
                   "musicModel", "vision", "visionModel", "promptModel", "temperature",
                   "reasoningEffort", "maxTokens", "videoResolution", "width", "height", "steps", "seed",
                   "negativePrompt", "inputMode", "seriesAssetId", "seriesRevision", "revisionModel",
                   "seriesReferenceIds", "adoptReference", "timelineEdit"}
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
_TOOL_LABELS = {
    "propose_plan_changes": "画布编排", "propose_run": "派发运行", "propose_rerun": "重跑返工",
    "propose_episode_brief": "新建分集",
    "write_prompt": "写提示词", "replan": "编排", "dispatch": "派发", "rerun": "重跑",
}


def _tool_for_op(op: str, *, except_tool: str | None = None) -> str | None:
    """同一个操作可能由不同工具提出；模型选错工具时改走拥有该操作的工具。"""
    for name, actions in director_policy.TOOL_ACTIONS.items():
        if name != except_tool and op in actions:
            return name
    return None


def _elevation_hint(previous: str | None, tool: str) -> str:
    label = _TOOL_LABELS.get(tool, tool)
    if previous is None:
        return f"已自动按「{label}」权限重试这次操作，请核对确认卡。"
    return f"已自动从「{_TOOL_LABELS.get(previous, previous)}」切到「{label}」权限重试这次操作，请核对确认卡。"


@dataclass(frozen=True)
class Proposal:
    snapshot: str
    expires: float
    change: dict
    workflow: dict | None = None
    steps: tuple[str, ...] = ()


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
    entry = edits.setdefault(node["id"], {})
    if patch.get("sourceText") is not None or patch.get("imageService") is not None:
        entry.pop("adoptReference", None)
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


def _diff(before: dict, after: dict, old_request: dict, request: dict, old_edits: dict, edits: dict) -> list[dict]:
    old_nodes = {node["id"]: node for node in before["nodes"]}
    new_nodes = {node["id"]: node for node in after["nodes"]}
    rows = [{"label": "新增节点", "after": node["title"], "nodeId": key} for key, node in new_nodes.items() if key not in old_nodes]
    rows.extend({"label": "移除节点", "before": node["title"], "nodeId": key} for key, node in old_nodes.items() if key not in new_nodes)
    names = {"pace": "节奏", "style": "画风", "shotCount": "镜头数", "script": "剧本",
             "products": "产物", "sourceText": "输入提示词", "prompt": "附加提示词",
             "model": "文本模型", "imageService": "出图模型", "videoModel": "视频模型"}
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
    return digest({key: value for key, value in context.items() if key != "assets"})


class DirectorHarness:
    """Conversation proposals are one-use and tied to a workbench snapshot."""

    def __init__(self, audit_path: Path, runs, series_dir, dispatch, controls) -> None:
        self._pending: dict[str, Proposal] = {}
        self._lock = Lock()
        self._audit_path = audit_path
        self._runs = runs
        self._series_dir = series_dir
        self._dispatch = dispatch
        self._controls = controls

    def _register(self, context: dict, change: dict, workflow: dict | None = None, steps: list[str] | None = None) -> str:
        token = uuid4().hex
        now = monotonic()
        with self._lock:
            self._pending = {key: value for key, value in self._pending.items() if value.expires > now}
            if len(self._pending) >= 128:
                raise ValueError("待确认计划太多，请稍后再试。")
            self._pending[token] = Proposal(_context_digest(context), now + 900, change, workflow, tuple(steps or ()))
        return token

    def detach(self, key: str) -> Proposal:
        """Transfer ownership to a durable session so a legacy endpoint cannot consume it."""
        with self._lock:
            return self._pending.pop(key)

    def _propose_production(self, brief: dict, context: dict, current_plan_hash: str) -> dict:
        if not brief["theme"] and not brief["format"].startswith("公益"):
            return {**clarification(f"这支 {brief['seconds']} 秒{brief['format']}想讲什么主题？给我一个关键词或一句梗概，我就能安排编剧和分镜。",
                                    {"kind": "theme"}), "brief": brief}
        episode = context.get("nextEpisodeId") or "E01"
        request, plan, edits, title, reply = production_plan(brief, episode)
        upstream: dict[str, list[str]] = {}
        for edge in plan.get("edges", []):
            if not edge.get("optional"):
                upstream.setdefault(edge["to"], []).append(edge["from"])
        plan_ids = {node["id"] for node in plan["nodes"]}
        change = {"op": "production", "target": None, "request": request, "edits": edits, "productionTitle": title,
                  "planHash": current_plan_hash, "nextPlanHash": plan["hash"]}
        return {"kind": "proposal", "id": self._register(context, change), "op": "production",
                "brief": brief, "reply": reply, "manualRun": False,
                "diff": [{"label": "新建单集", "after": f"{episode} · {title}"},
                         {"label": "成片目标", "after": f"约 {brief['seconds']} 秒，由分镜师安排各镜时长"},
                         *[{"label": label, "after": brief[key]} for key, label in
                           (("sceneTarget", "剧本场次目标"), ("shotTarget", "分镜镜头目标")) if key in brief],
                         {"label": "计划产物", "after": [PRODUCTS[key]["title"] for key in request["products"]]},
                         *([{"label": "编剧与分镜文本模型", "after": next(iter(edits.values()))["model"]}] if edits else [])],
                "cost": {"status": "plan-only", "estimatedCny": 0},
                "risks": ["本次只创建单集与工作流。云端生成费用在运行前确认，交付由用户批准。"],
                "affected": [{
                    "id": node["id"], "title": node["title"], "agent": PRODUCTS[node["artifact"]]["provider"],
                    "requires": [src for src in upstream.get(node["id"], []) if src in plan_ids],
                    "defaultSelected": True,
                } for node in plan["nodes"]]}

    def _propose_current_episode_production(self, brief: dict, context: dict, current_plan_hash: str) -> dict:
        if not brief["theme"] and not brief["format"].startswith("公益"):
            return {**clarification(f"这支 {brief['seconds']} 秒{brief['format']}想讲什么主题？给我一个关键词或一句梗概，我就能直接在当前单集安排编排。",
                                    {"kind": "theme"}), "brief": brief}
        episode = (context.get("request") or {}).get("episodeId") or "E01"
        request, plan, edits, title, reply = production_plan(brief, episode)
        upstream: dict[str, list[str]] = {}
        for edge in plan.get("edges", []):
            if not edge.get("optional"):
                upstream.setdefault(edge["to"], []).append(edge["from"])
        plan_ids = {node["id"] for node in plan["nodes"]}
        change = {"op": "plan", "target": None, "request": request, "edits": edits,
                  "planHash": current_plan_hash, "nextPlanHash": plan["hash"]}
        return {"kind": "proposal", "id": self._register(context, change), "op": "plan",
                "brief": brief, "reply": f"将在当前单集（{episode}）直接编排工作流：{reply}", "manualRun": False,
                "diff": [{"label": "当前单集编排", "after": f"{episode} · {title}"},
                         {"label": "成片目标", "after": f"约 {brief['seconds']} 秒，由分镜师安排各镜时长"},
                         *[{"label": label, "after": brief[key]} for key, label in
                           (("sceneTarget", "剧本场次目标"), ("shotTarget", "分镜镜头目标")) if key in brief],
                         {"label": "计划产物", "after": [PRODUCTS[key]["title"] for key in request["products"]]},
                         *([{"label": "编剧与分镜文本模型", "after": next(iter(edits.values()))["model"]}] if edits else [])],
                "cost": {"status": "plan-only", "estimatedCny": 0},
                "risks": ["将应用到当前单集画布；云端生成费用在运行前确认，交付由用户批准。"],
                "affected": [{
                    "id": node["id"], "title": node["title"], "agent": PRODUCTS[node["artifact"]]["provider"],
                    "requires": [src for src in upstream.get(node["id"], []) if src in plan_ids],
                    "defaultSelected": True,
                } for node in plan["nodes"]]}

    def _offer_model(self, context: dict, plan_hash: str, *, model: str, message: str, history: str,
                     provider_hash: str, brief: object, effort: str, references: list[dict], mode: str,
                     local_hint: str) -> str:
        profile = director_policy.PROFILES[mode]
        return self._register(context, {"op": "model-dialogue", "planHash": plan_hash, "model": model,
                                        "message": message, "history": history, "providerHash": provider_hash,
                                        "brief": brief, "reasoningEffort": effort, "attachments": references, "directorMode": mode,
                                        "localHint": local_hint,
                                        "maxRounds": profile.rounds, "maxOutputTokens": profile.output_tokens,
                                        "cost": {"maxCny": None}})

    def _trace(self, proposal_id: str, plan_hash: str, **event: Any) -> None:
        event.update(time=time(), proposalId=proposal_id, planHash=plan_hash)
        try:
            with self._lock, self._audit_path.open("a", encoding="utf-8") as ledger:
                ledger.write(json.dumps(event, separators=(",", ":")) + "\n")
        except OSError as exc:
            raise ValueError("小导轨迹暂时无法保存。") from exc

    def _quick_action(self, message: str, before: dict, observation: dict, context: dict) -> dict | None:
        """短句运行意图直接路由：继续运行 / 白模啊 不再落到控制或闲聊分支。"""
        text = message.strip().rstrip("。！!？?")
        if re.fullmatch(r"(?:停止|取消)(?:渲染|白模渲染|出图|生成)?(?:吧|啊)?|别渲染了|停", text):
            active = [run for run, _ in self._canvas_runs(context, before)
                      if run.state in {"pending", "running"}]
            if active:
                return None
            return {"op": "stop-previs", "autorun": True}
        adopt = re.search(r"(?:采用|使用|用)\s*[「“]?([^，。,\s]{1,24}?)[」”]?\s*(?:的)?\s*(?:人物|角色)?资产", text)
        if adopt:
            name = adopt.group(1).strip()
            candidates = [asset for asset in (context.get("assets") or [])
                          if asset.get("type") == "character"
                          and name in {str(asset.get("label") or ""), str(asset.get("sheet") or "")}]
            if not candidates:
                candidates = [asset for asset in (context.get("assets") or [])
                              if asset.get("type") == "character"
                              and (name in str(asset.get("label") or "") or name in str(asset.get("sheet") or ""))]
            if len(candidates) == 1:
                asset = candidates[0]
                return {"op": "adopt-character", "assetId": asset.get("id"), "label": asset.get("label"),
                        "sheet": asset.get("sheet"), "autorun": False}
            if len(candidates) > 1:
                return {"op": "clarify", "reply": "资产库里有多个匹配角色：" +
                        "、".join(str(row.get("label")) for row in candidates[:6]) + "。请说得具体一点。"}
            return {"op": "clarify", "reply": f"资产库里没有找到「{name}」这个人物资产。"}
        register = re.search(r"(?:存为|保存为|作为)\s*([^\s，,。]{1,20}?)(?:的)?\s*(人物|角色|场景|道具)资产", text)
        if register:
            images = [item for item in (context.get("attachments") or [])
                      if item.get("kind") == "image" and item.get("url")]
            if not images:
                return {"op": "clarify", "reply": "请先把图片上传到小导，再说「存为……资产」。"}
            raw_name = register.group(1).strip("「」“”\"' ")
            if raw_name in {"这张", "这张图", "图片", "它", "这个"}:
                named = re.search(r"(?:这是|叫|名字叫|命名为)\s*([^\s，,。]{1,20})", text)
                raw_name = named.group(1) if named else ""
            if not raw_name:
                return {"op": "clarify", "reply": "请给资产起个名字，例如「存为小红的人物资产」。"}
            return {"op": "register-asset", "assetKind": {"人物": "character", "角色": "character",
                                                           "场景": "scene", "道具": "prop"}[register.group(2)],
                    "name": raw_name, "url": images[0]["url"], "autorun": False}
        if re.search(r"成片|全片|出片|视频成片", text) and not re.search(r"白模|删除|去掉|不要|怎么|为什么|什么|导出|下载|保存", text):
            # 一键成片：补齐 视频/审核/成片 产物链，再把成片节点和上游一起跑完。
            return {"op": "ensure-master", "autorun": bool(re.search(r"一键|直接", text))}
        if re.search(r"导出|下载|保存成片|拿成片", text):
            master = next((node for node in before["nodes"] if node["artifact"] == "episode.master"), None)
            if master is None:
                return {"op": "clarify", "reply": "画布上还没有成片节点；先说「做成片」，补全链路后再导出。"}
            if (observation.get("nodes") or {}).get(master["id"], {}).get("status") != "ready":
                return {"op": "clarify", "reply": "成片还没生成完成；等成片节点就绪后再导出。"}
            return {"op": "download-master", "target": master["id"], "autorun": True}
        if re.search(r"渲染|出图|出片", text) and not re.search(r"删除|去掉|不要|不渲染|怎么|为什么", text):
            previs = [node for node in before["nodes"] if node["artifact"] == "previs.layouts"]
            if previs:
                rows = observation.get("nodes") or {}
                ready = [node for node in previs if rows.get(node["id"], {}).get("status") == "ready"]
                number = re.search(r"白模(?:预演)?\s*[·.、]?\s*(\d{1,3})", text)
                targets = ready or previs
                if number:
                    wanted = int(number.group(1))
                    matched = []
                    for node in targets:
                        match = re.search(r"(\d+)\s*$", node["title"])
                        if match and int(match.group(1)) == wanted:
                            matched.append(node)
                    if matched:
                        targets = matched
                return {"op": "render-previs", "targets": [node["id"] for node in targets], "autorun": True}
        if re.fullmatch(r"(?:继续|接着)(?:吧|啊|做|来)?", text):
            active = [run for run, _ in self._canvas_runs(context, before)
                      if run.state in {"pending", "running"}]
            if active:
                return None
            rows = observation.get("nodes") or {}
            waiting = [node for node in before["nodes"]
                       if rows.get(node["id"], {}).get("status") in {"waiting", "failed"}]
            if waiting:
                return {"op": "run", "target": waiting[0]["id"], "scope": "node"}
            previs = [node for node in before["nodes"] if node["artifact"] == "previs.layouts"
                      and rows.get(node["id"], {}).get("status") == "ready"]
            if previs:
                return {"op": "render-previs", "targets": [node["id"] for node in previs], "autorun": True}
            return {"op": "clarify", "reply": "当前没有待运行的节点；要重跑哪个节点直接说节点名。"}
        if re.fullmatch(r"(?:继续|接着)(?:运行|跑|做)|往下跑|接着跑", text):
            active = [run for run, _ in self._canvas_runs(context, before)
                      if run.state in {"pending", "running"}]
            if active:
                return {"op": "clarify", "reply": "当前还有任务在运行，等它完成会自动继续。"}
            rows = observation.get("nodes") or {}
            waiting = [node for node in before["nodes"]
                       if rows.get(node["id"], {}).get("status") in {"waiting", "failed"}]
            if waiting:
                return {"op": "run", "target": waiting[0]["id"], "scope": "node"}
            return {"op": "clarify", "reply": "当前没有待运行的节点；要重跑哪个节点直接说节点名。"}
        if re.fullmatch(r"接(?:上|吧|上吧|受|着)?", text):
            master = next((node for node in before["nodes"] if node["artifact"] == "episode.master"), None)
            if master is None:
                return {"op": "clarify", "reply": "画布上还没有成片节点，先加「成片」再运行。"}
            return {"op": "run", "target": None, "scope": "all", "allowRepair": True, "autorun": True}
        if re.search(r"(?:接上|连上|连接).{0,8}(?:检查|审片)|(?:检查|审片).{0,8}(?:接上|连上|连接)", text):
            review = next((node for node in before["nodes"] if node["artifact"] == "review.precompose"), None)
            master = next((node for node in before["nodes"] if node["artifact"] == "episode.master"), None)
            if review and master:
                return {"op": "link", "source": review["id"], "target": master["id"]}
            return {"op": "clarify", "reply": "画布上没有可连接的合成前检查或成片节点；先加节点再说。"}
        if re.search(r"白模|预演", text) and re.search(r"机位|角度|俯|仰|抬|降|推|拉|焦|布局|人物|道具|参考", text):
            previs = [node for node in before["nodes"] if node["artifact"] == "previs.layouts"]
            number = re.search(r"白模(?:预演)?\s*[·.、]?\s*(\d{1,3})", text)
            if previs and number:
                wanted = int(number.group(1))
                target = None
                for node in previs:
                    match = re.search(r"(\d+)\s*$", node["title"])
                    if match and int(match.group(1)) == wanted:
                        target = node
                        break
                if target is not None:
                    shot_ids = (observation.get("nodes") or {}).get(target["id"], {}).get("shotIds") or []
                    patch = {"shot": {}}
                    degree = re.search(r"(\d+(?:\.\d+)?)\s*度", text)
                    if degree:
                        patch["shot"]["angle_deg"] = float(degree.group(1))
                    if patch["shot"]:
                        return {"op": "previs", "nodeId": target["id"],
                                "previsShotId": shot_ids[0] if shot_ids else None,
                                "previsPatch": patch}
        if re.search(r"白模|预演", text) and not re.search(r"删除|去掉|只留|加|新增|改|调整|机位|角度|镜头|人物|道具|布局|参考|抬|降|移|拉近|推远|换", text):
            previs = [node for node in before["nodes"] if node["artifact"] == "previs.layouts"]
            if not previs:
                return {"op": "clarify", "reply": "画布上没有白模预演节点；要我先加一个吗？"}
            if re.search(r"所有|全部|每个|都|逐个", text) and len(previs) > 1:
                # 用户说“所有白模”时，一次提交全部白模节点，而不是只跑第一个。
                return {"op": "run", "targets": [node["id"] for node in previs], "scope": "node"}
            rows = observation.get("nodes") or {}
            pending = [node for node in previs if rows.get(node["id"], {}).get("status") != "ready"]
            target = (pending or previs)[0]
            action = {"op": "run", "target": target["id"], "scope": "node"}
            if len(previs) > 1:
                action["reply"] = f"运行白模预演「{target['title']}」；还有 {len(previs) - 1} 个白模节点，确认卡里可以勾选一起跑。"
            return action
        return None

    def propose(self, body: Mapping[str, Any], *, prompt_edit: tuple[str, str] | None = None,
                node_references: Mapping[str, str] | None = None, restricted_targets: set[str] | None = None,
                allowed_actions: frozenset[str] | None = None, from_model: bool = False,
                tool: str | None = None, change_action: Mapping[str, Any] | None = None) -> dict:
        message, context = body.get("message"), body.get("context")
        if not isinstance(message, str) or not 0 < len(message.strip()) <= 12100 or not isinstance(context, dict):
            raise ValueError("请输入调度要求。")
        if not isinstance(context.get("request"), dict) or not isinstance(context.get("edits"), dict):
            raise ValueError("工作台上下文无效。")
        request = deepcopy(context["request"])
        before = build_engine_plan(request)
        by_id = {node["id"]: node for node in before["nodes"]}
        if change_action is not None or prompt_edit is not None:
            active = [run for run, _ in self._canvas_runs(context, before) if run.state in {"pending", "running"}]
            if active:
                raise DirectorBlocked(
                    f"当前画布还有 {len(active)} 个任务在运行；现在改画布会和运行结果冲突，"
                    "请等任务结束或先停止再改。")
        edits = deepcopy(context["edits"])
        if set(edits) - by_id.keys() or any(not isinstance(entry, dict) for entry in edits.values()):
            raise ValueError("节点配置已变化，请重试。")
        if prompt_edit is None:
            _check_director_access(message)
        observation = self.observe(context, before)
        attachments = body.get("attachments") if isinstance(body.get("attachments"), list) else []
        image_attachments = [item for item in attachments
                             if isinstance(item, dict) and item.get("kind") == "image"
                             and isinstance(item.get("url"), str)]
        failed = context.get("failed", [])
        decision_context = {**context, "failed": list(dict.fromkeys([
            *(key for key, row in observation.get("nodes", {}).items() if row.get("status") == "failed"),
            *(key for key in failed if isinstance(key, str) and key in by_id),
        ]))} if isinstance(failed, list) else context
        elevated: str | None = None
        if prompt_edit is not None:
            target, prompt = prompt_edit
            action = {"op": "edit", "target": target, "patch": {"sourceText": prompt}}
        elif change_action is not None:
            # 2026-12-06：模型的工具参数已经是结构化的 (action/artifact/nodeId…)，
            # 不再经过 decide() 的自然语言解析，避免“模型说对了、解码器听不懂”。
            action = dict(change_action)
        else:
            quick = self._quick_action(message, before, observation,
                                       {**context, "attachments": image_attachments}) if len(message.strip()) <= 40 else None
            if quick is not None:
                action = quick
            elif brief := production_brief(message, body.get("brief"), shot_limit=STORYBOARD_CAPACITY):
                use_current = _is_empty_canvas(request) and not _wants_new_episode(message)
                target_op = "plan" if use_current else "production"
                if allowed_actions is not None and target_op not in allowed_actions:
                    reroute = _tool_for_op(target_op, except_tool=tool)
                    if reroute is None:
                        raise DirectorBlocked("当前模式只允许相应的导演操作。新建制作计划请切换到「编排」。")
                    previous_tool, tool = tool, reroute
                    allowed_actions = director_policy.TOOL_ACTIONS[reroute]
                    elevated = _elevation_hint(previous_tool, reroute)
                proposed = (self._propose_current_episode_production(brief, context, before["hash"])
                            if use_current else self._propose_production(brief, context, before["hash"]))
                result = {**proposed, "observation": observation}
                if elevated:
                    result["reply"] = elevated
                return result
            else:
                action = decide(message, before["nodes"], decision_context, PRODUCTS, references=node_references)
        op, target_id = action["op"], action.get("target")
        run_targets = [str(key) for key in (action.get("targets") or ()) if key]
        if op in _RUN_ACTIONS and run_targets:
            if any(key not in by_id for key in run_targets):
                raise ValueError("要运行的节点不在当前画布上。")
            target_id = target_id or run_targets[0]
            action["target"] = target_id
        if op == "register-asset":
            kind = str(action.get("assetKind") or "")
            name = str(action.get("name") or "").strip()
            url = str(action.get("url") or "")
            if kind not in {"character", "scene", "prop"} or not name or not url:
                raise ValueError("资产类型、名称或图片无效。")
            if not re.fullmatch(r"/v1/workflow-media/[a-f0-9]{32}\.(?:png|jpg|webp)", url):
                raise ValueError("资产图片必须是已上传的图片。")
            if not context.get("seriesKey"):
                raise ValueError("请先打开一个系列项目，才能保存资产。")
            change = {"op": "register-asset", "assetKind": kind, "name": name, "url": url,
                      "request": request, "edits": edits,
                      "planHash": before["hash"], "nextPlanHash": before["hash"]}
            return {"kind": "proposal", "id": self._register(context, change), "op": "register-asset",
                    "reply": f"将把这张图保存为「{name}」的{'人物' if kind == 'character' else '场景' if kind == 'scene' else '道具'}资产。",
                    "diff": [{"label": "存入资产库", "after": name, "nodeId": None}],
                    "cost": {"status": "local", "estimatedCny": 0},
                    "risks": [], "affected": [], "manualRun": False, "autoRun": False,
                    "observation": observation}
        if op == "adopt-character":
            asset_id = str(action.get("assetId") or "")
            label = str(action.get("label") or "")
            sheet = str(action.get("sheet") or "")
            names = {value for value in (label, sheet) if value}
            anchors = [node for node in before["nodes"]
                       if node["artifact"] == "character.anchor_set"
                       and any(name.casefold() in str(node.get("title", "")).casefold() for name in names)]
            shots = [node for node in before["nodes"]
                     if node["artifact"] in {"shot.image", "shot.video"}
                     and names & {str(value) for value in (node.get("shotIdentity") or {}).get("characters", [])}]
            targets = [*anchors, *shots]
            if not asset_id or not targets:
                raise ValueError(f"画布上没有可绑定「{label or sheet or '该角色'}」的角色参考图或镜头节点。")
            adopted = deepcopy(edits)
            for node in anchors:
                adopted[node["id"]] = {**adopted.get(node["id"], {}), "seriesAssetId": asset_id}
            for node in shots:
                existing = adopted.get(node["id"], {})
                refs = list(dict.fromkeys([*(existing.get("seriesReferenceIds") or []), asset_id]))
                adopted[node["id"]] = {**existing, "seriesReferenceIds": refs}
            change = {"op": "adopt-character", "targets": [node["id"] for node in targets],
                      "assetId": asset_id, "request": request, "edits": adopted,
                      "planHash": before["hash"], "nextPlanHash": before["hash"]}
            return {"kind": "proposal", "id": self._register(context, change), "op": "adopt-character",
                    "reply": f"采用「{label or sheet}」的人物资产，将对 {len(targets)} 个节点生效。",
                    "diff": [{"label": node["title"], "after": f"绑定资产：{label or sheet}",
                              "nodeId": node["id"]} for node in targets],
                    "cost": {"status": "local", "estimatedCny": 0},
                    "risks": ["已生成的首帧和视频会标记为待更新，采用后需要重跑相关节点。"],
                    "affected": [{"id": node["id"], "title": node["title"], "agent": "character_designer",
                                  "defaultSelected": True} for node in targets],
                    "manualRun": True, "autoRun": False, "observation": observation}
        if op == "ensure-master":
            # 一键成片：在现有画布上补齐视频 + 审核门禁 + 成片产物，然后运行成片节点。
            products = sorted({*(request.get("products") or DEFAULT_PRODUCTS), "shot.image", "shot.video",
                               "episode.master", *_GATES})
            if request.get("manual"):
                if not request.get("script", "").strip():
                    raise ValueError("当前是手动画布，没有剧本，无法自动补全视频/成片链。")
                request.update(manual=False, shotMode="storyboard")
            request["products"] = products
            after = build_engine_plan(request)
            by_id = {node["id"]: node for node in after["nodes"]}
            master = next((node for node in after["nodes"] if node["artifact"] == "episode.master"), None)
            if master is None:
                raise ValueError("当前计划无法补全成片节点，请检查剧本和产物配置。")
            ensure_chain = True
            action = {"op": "run", "target": master["id"], "scope": "node", "allowRepair": True,
                      "autorun": action.get("autorun", False)}
            op, target_id = "run", master["id"]
            target = by_id.get(target_id)
        else:
            ensure_chain = False
        if op == "previs":
            target_id = str(action.get("nodeId") or target_id or "")
            node = by_id.get(target_id)
            if node is None or node["artifact"] != "previs.layouts":
                raise ValueError("请指定一个白模预演节点。")
            patch = action.get("previsPatch")
            if isinstance(patch, str):
                try:
                    patch = json.loads(patch)
                except ValueError as exc:
                    raise ValueError("白模布局参数不是有效 JSON。") from exc
            if not isinstance(patch, dict) or not patch:
                raise ValueError("白模布局参数不能为空。")
            # 模型会把机位参数放在 shot 里，也可能直接放在顶层；统一归一化，忽略 camera 等未知字段。
            patch = dict(patch)
            shot = dict(patch.get("shot") or {})
            for key in ("shot_size", "camera_movement", "lens_mm", "angle_deg", "azimuth_deg", "duration_sec"):
                if key in patch:
                    shot[key] = patch.pop(key)
            if shot:
                patch["shot"] = shot
            patch = {key: value for key, value in patch.items()
                     if key in {"shot", "subjects", "set", "placement", "referenceImage"}}
            if not patch:
                raise ValueError("白模布局参数只支持 shot/subjects/set/placement/referenceImage。")
            shot_id = str(action.get("previsShotId") or node.get("params", {}).get("shotId") or "")
            if not shot_id:
                raise ValueError("请指定要修改的白模镜头。")
            change = {"op": "previs-edit", "target": node["id"], "request": request, "edits": edits,
                      "previsEdits": {node["id"]: {shot_id: patch}},
                      "planHash": before["hash"], "nextPlanHash": before["hash"]}
            return {"kind": "proposal", "id": self._register(context, change), "op": "previs-edit",
                    "diff": [{"label": "白模镜头", "after": f"{node['title']} · {shot_id}", "nodeId": node["id"]}],
                    "cost": {"status": "local", "estimatedCny": 0},
                    "risks": ["白模布局改动后需要重新渲染该镜头才能看到新画面。"],
                    "affected": [{"id": node["id"], "title": node["title"], "agent": "storyboard_artist",
                                  "defaultSelected": True}],
                    "manualRun": False, "autoRun": False, "observation": observation}
        if op == "download-master":
            master_id = str(action.get("target") or "")
            if master_id not in by_id or by_id[master_id]["artifact"] != "episode.master":
                raise ValueError("画布上没有成片节点。")
            if (observation.get("nodes") or {}).get(master_id, {}).get("status") != "ready":
                raise ValueError("成片还没生成完成。")
            change = {"op": "download-master", "target": master_id, "request": request, "edits": edits,
                      "planHash": before["hash"], "nextPlanHash": before["hash"]}
            return {"kind": "proposal", "id": self._register(context, change), "op": "download-master",
                    "diff": [{"label": "导出", "after": "成片视频"}], "cost": {"status": "local", "estimatedCny": 0},
                    "risks": [], "affected": [{"id": master_id, "title": by_id[master_id]["title"],
                                                "agent": "post_production", "defaultSelected": True}],
                    "manualRun": False, "autoRun": True, "observation": observation}
        if op == "stop-previs":
            change = {"op": "stop-previs", "target": None, "request": request, "edits": edits,
                      "planHash": before["hash"], "nextPlanHash": before["hash"]}
            return {"kind": "proposal", "id": self._register(context, change), "op": "stop-previs",
                    "diff": [{"label": "停止", "after": "白模渲染"}], "cost": {"status": "local", "estimatedCny": 0},
                    "risks": [], "affected": [], "manualRun": False, "autoRun": True, "observation": observation}
        if op == "render-previs":
            # 白模节点只生成“布局”；用户说“渲染”时由前端逐个调用白模渲染接口。
            ids = [str(key) for key in (action.get("targets") or ()) if key in by_id]
            if not ids:
                raise ValueError("没有可渲染的白模节点。")
            items = [{"id": key, "title": by_id[key]["title"], "agent": by_id[key].get("agent", "storyboard_artist"),
                      "requires": [], "defaultSelected": True} for key in ids]
            change = {"op": "render-previs", "targets": ids, "request": request, "edits": edits,
                      "planHash": before["hash"], "nextPlanHash": before["hash"]}
            return {"kind": "proposal", "id": self._register(context, change), "op": "render-previs",
                    "diff": [{"label": "渲染范围", "after": f"{len(ids)} 个白模节点"}],
                    "cost": {"status": "local", "estimatedCny": 0},
                    "risks": ["只渲染已经生成布局的白模；失败的镜头会跳过并保留布局。"],
                    "affected": items, "manualRun": False, "autoRun": True, "observation": observation}
        remove_ids: list[str] = []
        if op == "remove":
            remove_ids = [str(key) for key in (action.get("targets") or []) if key]
            if not remove_ids and target_id:
                remove_ids = [str(target_id)]
            if not remove_ids:
                raise ValueError("删除节点需要指定节点。")
            if change_action is not None and any(key not in by_id for key in remove_ids):
                raise ValueError("要删除的节点不在当前画布上。")
            if target_id is None:
                target_id = remove_ids[0]
                action["target"] = target_id
        if change_action is not None:
            if op == "add" and action.get("artifact") not in PRODUCTS:
                raise ValueError("未知的产物类型；artifact 必须是当前画布支持的产物 id。")
            if op in {"link", "unlink"} and (action.get("source") not in by_id or target_id not in by_id):
                raise ValueError("连线两端必须都是当前画布上的节点。")
            if op in _RUN_ACTIONS and target_id is not None and target_id not in by_id:
                raise ValueError("要运行的节点不在当前画布上。")
        if allowed_actions is not None and op not in allowed_actions and prompt_edit is None:
            reroute = _tool_for_op(op, except_tool=tool)
            if reroute is not None:
                previous_tool, tool = tool, reroute
                allowed_actions = director_policy.TOOL_ACTIONS[reroute]
                elevated = _elevation_hint(previous_tool, reroute)
            elif op in director_policy.READ_ACTIONS:
                # 模型把“查看/确认”当成了变更工具提交：给操作提示，而不是抛权限错误。
                return clarification(
                    "这项要求更像是查看/确认，没有产生需要确认的变更。查进度直接问「当前进度」即可；"
                    "要新建或修改画布，请给出明确指令（例如：60 秒白模短片，主题「…」，只做白模）。",
                    {"kind": "direction"},
                )
            else:
                raise DirectorBlocked("当前模式或工具无权提出这项操作。画布和交付权限由工作台管理。")
        if from_model and op in _RUN_ACTIONS | {"edit", "link", "unlink"}:
            scope = action.get("scope") or "node"
            if op == "run":
                if scope == "all" and target_id is not None:
                    raise ValueError("全部运行时不要指定起始节点。")
                if scope in {"node", "downstream"} and not target_id:
                    raise ValueError("请指定要运行的节点。")
            elif op in _RUN_ACTIONS and not target_id:
                raise ValueError("请指定要重跑/返工的节点。")
            for node_id in (target_id, action.get("source"), *remove_ids):
                artifact = by_id.get(node_id, {}).get("artifact", "")
                if (artifact.startswith("review.") or artifact == "compliance.report") and op not in _RUN_ACTIONS:
                    raise DirectorBlocked("独立审核/合规节点只能运行，小导不能替它写结论或改配置。")
        if from_model and op == "plan" and "script" in action["patch"]:
            raise DirectorBlocked("小导可以拟计划和提示词。完整剧本请由编剧交付或由用户导入。")
        if restricted_targets and op in _RUN_ACTIONS | {"edit", "remove", "link", "unlink"}:
            targets = remove_ids if op == "remove" else [target_id, action.get("source", target_id)]
            if any(key not in restricted_targets for key in targets):
                raise ValueError("模型提出的操作超出本消息引用的节点，请重新指定目标。")
        if op == "clarify":
            if action.get("reply"):
                answer = clarification(action["reply"], action.get("awaiting") or {"kind": "target", "topic": digest(message)})
                if message.strip() in {"?", "？"} or action.get("localOnly"):
                    answer["localOnly"] = True
                return answer
            return {"kind": "clarification", "modelSuggested": True,
                    "reply": "我没能从这句话里识别出具体操作。可以直接说：加「白模预演」节点、删除某个节点、"
                             "连接 A → B、运行某个节点，或先用 @ 选中节点再说要改什么。",
                    "awaiting": {"kind": "direction"}}
        target = by_id.get(target_id)
        if op in _RUN_ACTIONS | {"inspect", "compare", "remove"}:
            shot_ref = re.search(r"第\s*(\d+)\s*镜", message.partition("：")[0])
            if shot_ref:
                shot_number = int(shot_ref[1])
                if not 1 <= shot_number <= before["shotCount"]:
                    return clarification("当前计划没有这个镜号，请确认镜头编号。", {"kind": "target", "topic": digest(message)})
                if op not in {"inspect", "compare"} and (not target or target["params"].get("shotNumber") != shot_number):
                    return clarification("请指定这个镜头要处理的产物，例如白模或首帧。", {"kind": "target", "topic": digest(message)})
        if op in {"inspect", "compare"} and not target_id and re.search(r"[\w.]+:[\w-]+|第\s*\d+\s*镜", message):
            return clarification("当前计划找不到这个节点或镜头，请核对画布上的名称。", {"kind": "target", "topic": digest(message)})
        if op in {"inspect", "compare"}:
            if not target_id and re.search(r"当前节点|选中节点", message):
                return clarification("当前没有选中的节点。点画布上的节点，或者在这里输入 @ 选一个。", {"kind": "target", "topic": "selection"})
            comparison = {}
            if op == "compare" and target:
                records = (run.run_id for run, _ in self._canvas_runs(context, before)
                           if (record := (run.result or {}).get("nodes", {}).get(target_id))
                           and record.get("type", target["artifact"]) == target["artifact"]
                           and record.get("status") == "ready" and not record.get("cacheHit"))
                comparison["versionRunIds"] = list(islice(records, 2))
            return {"kind": op, "target": target_id, "observation": observation, **comparison}
        if op in {"remove", "edit", "rework"} or op in _RUN_ACTIONS and action.get("scope") != "all":
            if not target:
                raise ValueError("请指定画布中的节点名称或先选中节点。")
        if op == "plan":
            patch = action["patch"]
            if "scriptMode" in patch and request.get("shotMode") != "storyboard":
                raise ValueError("请先在小导中编排剧本，再选择剧本处理方式。")
            request.update(patch)
            if request.get("manual") and "script" in patch:
                request.update(manual=False, shotMode="storyboard")
            if "products" in patch and request.get("manual"):
                if not request.get("script", "").strip():
                    raise ValueError("请先提供剧本，才能按产物列表编排。")
                request.update(manual=False, shotMode="storyboard")
            if {"script", "products"} & patch.keys() and not request.get("manual"):
                selected = request.get("products")
                if selected is None:
                    selected = [*sorted(DEFAULT_PRODUCTS), *(["shot.voice"] if request.get("voice") else [])]
                if "episode.master" in selected:
                    request["products"] = list(dict.fromkeys([*selected, *sorted(_GATES)]))
            if not request.get("script", "").strip() and "shotCount" in patch:
                raise ValueError("请先编排剧本，再修改全局镜头数。")
            if "shotCount" in patch:
                for field in ("shotMode", "shotLayout", "shotLayoutBasis"):
                    request.pop(field, None)
            if context["request"].get("manual") and not request.get("manual") and request.get("additions"):
                # Reuse the planned singleton slots when a manual board becomes a script plan.
                planned = build_engine_plan({**request, "additions": [], "links": [], "productOverrides": {}})
                canonical = {node["artifact"]: node["id"] for node in planned["nodes"]
                             if node["artifact"] in {"shot.list", "script.final"}}
                replacements = {node["id"]: canonical[node["artifact"]] for node in before["nodes"]
                                if node["artifact"] in canonical}
                if replacements:
                    request["additions"] = [entry for entry in request["additions"]
                                            if f"{entry['artifact']}:manual-{entry['id']}" not in replacements]
                    for field in ("links", "excludedLinks"):
                        request[field] = [{end: replacements.get(edge[end], edge[end]) for end in ("from", "to")}
                                          for edge in request.get(field, [])]
                    for old, new in replacements.items():
                        if old in edits:
                            edits[new] = edits.pop(old)
                            if new.startswith("script.final:"):
                                edits[new].pop("sourceText", None)
        elif op == "add":
            artifact = action["artifact"]
            count = max(1, min(20, int(action.get("count") or 1)))
            right = max((node["position"]["x"] for node in before["nodes"]), default=-230)
            additions = list(request.get("additions", []))
            for index in range(count):
                additions.append({
                    "id": uuid4().hex, "artifact": artifact,
                    "position": {"x": min(right + 310 + index * 310, 49500), "y": 90},
                })
            request["additions"] = additions
        elif op == "remove":
            for key in remove_ids:
                if by_id[key]["artifact"] in _GATES:
                    raise DirectorBlocked("小导不能移除独立审片或合规门禁。")
                _delete(request, key)
        elif op in {"link", "unlink"}:
            source = action["source"]
            gate_link = (op == "link" and by_id[source]["artifact"] == "review.precompose"
                         and target["artifact"] == "episode.master")
            if (by_id[source]["artifact"] in _GATES or target["artifact"] in _GATES) and not gate_link:
                raise DirectorBlocked("独立审片和合规的连线由用户在画布配置。")
            edge = {"from": source, "to": target_id}
            if (op == "link" and by_id[source]["artifact"] == "review.precompose"
                    and any(row.get("from") == source and row.get("to") == target_id for row in before["edges"])):
                answer = clarification("合成前检查已经接在成片节点上了，可以直接运行。", {"kind": "direction"})
                answer["localOnly"] = True
                return answer
            links = [row for row in request.get("links", []) if row != edge]
            excluded = [row for row in request.get("excludedLinks", []) if row != edge]
            request["links"] = [*links, edge] if op == "link" else links
            request["excludedLinks"] = [*excluded, edge] if op == "unlink" else excluded
        elif op in {"edit", "rework"}:
            if op == "edit":
                _patch_edit(edits, target, action["patch"])
            elif value := action.get("note"):
                prior = edits.get(target_id, {}).get("sourceText", "")
                _patch_edit(edits, target, {"sourceText": "\n".join(filter(None, [prior, f"本次返工：{value}"]))})
        control_id = context.get("runId")
        if op in _CONTROL_ACTIONS and not re.fullmatch(r"[a-f0-9]{12}", str(control_id or "")):
            active_runs = [run["runId"] for run in observation["runs"] if run["state"] in {"pending", "running"}]
            if len(active_runs) != 1:
                raise ValueError("请指定要控制的引擎任务。" if active_runs else "当前没有可控制的引擎任务。")
            control_id = active_runs[0]
        after = build_engine_plan(request)
        after_ids = {node["id"] for node in after["nodes"]}
        delivery_gates = [node for node in before["nodes"]
                          if node["artifact"] in _GATES and node["id"] not in after_ids]
        # 只在“仍然有交付（成片节点）”时禁止小导移除审核/合规门禁；
        # 如果这次计划把成片也去掉了（例如只留白模链），审核门禁随交付一起移除是合法的。
        if delivery_gates and any(node["artifact"] == "episode.master" for node in after["nodes"]):
            raise DirectorBlocked("计划改动会移除独立审核，不能由小导执行。")
        edits = {key: value for key, value in edits.items() if key in after_ids}
        rows = _diff(before, after, context["request"], request, context["edits"], edits)
        if op in {"link", "unlink"} and before["edges"] != after["edges"]:
            rows.append({"label": "连线目标", "nodeId": target_id,
                         "after": f"{by_id[action['source']]['title']} → {target['title']}"})
        workflow = None
        cost = {"status": "local", "estimatedCny": 0}
        risks = []
        if prompt_edit is not None or (change_action is not None and op == "edit"):
            risks.append("这是节点输入改动，需要重跑该节点（及其下游）才生效。")
        change = {"op": op, "target": target_id, "request": request, "edits": edits,
                  "planHash": before["hash"], "nextPlanHash": after["hash"]}
        if ensure_chain:
            change["planRepair"] = True
        affected = []
        if op in _RUN_ACTIONS or op == "edit":
            scope = action.get("scope")
            workflow = {"plan": request, "confirmedHash": after["hash"], "edits": edits, "target": target_id,
                        "downstream": scope == "downstream",
                        # 运行单个节点默认补齐上游（与工作台「补齐上游并运行」一致）；
                        # 编辑/重跑/返工尽量复用已有上游，不重复生成。
                        "reuseInputs": op in {"edit", "retry", "rework"} or scope == "reuse",
                        "force": op in {"retry", "rework"}, "seriesKey": context.get("seriesKey"),
                        "boardId": context.get("boardId"),
                        "continuityEdits": context.get("continuityEdits", {}),
                        "previsEdits": context.get("previsEdits", {})}
            review: dict = {}
            _, validated = engine_workflow({**workflow, "confirmModelUse": True}, preview=review)
            if op == "edit":
                workflow = None
            else:
                if op in _RUN_ACTIONS and len(run_targets) > 1:
                    workflow["onlyTargets"] = list(run_targets)
                    affected = []
                    for key in run_targets:
                        probe: dict = {}
                        engine_workflow({**workflow, "confirmModelUse": True, "target": key}, preview=probe)
                        affected.extend(probe["scope"])
                    affected = list(dict.fromkeys(affected))
                else:
                    affected = review["scope"]
                if op == "run" and not action.get("scope") and target_id:
                    risks.append("会先补齐未就绪的上游产物，再运行该节点。")
                if op in _RUN_ACTIONS and action.get("scope") in {"all", "downstream"}:
                    risks.append(f"本次会批量运行 {len(affected)} 个节点，请核对受影响节点后再确认。")
                masters = [key for key in affected if by_id[key]["artifact"] == "episode.master"]
                if masters:
                    gate = next((node for node in after["nodes"] if node["artifact"] == "review.precompose"), None)
                    missing = [key for key in masters
                               if not any(edge["to"] == key and edge["label"] == "review.precompose"
                                          for edge in validated["edges"])]
                    if missing:
                        if not action.get("allowRepair"):
                            answer = clarification(
                                "成片节点还没接「合成前检查」。回复「接」，我就补上检查并继续全部渲染。",
                                {"kind": "direction"})
                            answer["localOnly"] = True
                            return answer
                        # 用户在明确回复“接”后才自动补节点/连线并继续运行。
                        links = list(request.get("links", []))
                        if gate is None:
                            gate_id = "review.precompose:manual-" + uuid4().hex
                            gate_title = "合成前检查"
                            right = max((node.get("position", {}).get("x", 0) for node in before["nodes"]),
                                        default=-230)
                            request["additions"] = [*request.get("additions", []), {
                                "id": gate_id.split(":manual-", 1)[1], "artifact": "review.precompose",
                                "position": {"x": min(right + 310, 49500), "y": 90},
                            }]
                        else:
                            gate_id, gate_title = gate["id"], gate["title"]
                        for key in missing:
                            edge = {"from": gate_id, "to": key}
                            if edge not in links:
                                links.append(edge)
                        request["links"] = links
                        after = build_engine_plan(request)
                        change["request"] = request
                        change["nextPlanHash"] = after["hash"]
                        change["planRepair"] = True
                        workflow.update(plan=request, confirmedHash=after["hash"])
                        review = {}
                        engine_workflow({**workflow, "confirmModelUse": True}, preview=review)
                        validated = review
                        affected = review["scope"]
                        rows.append({"label": "自动补前置", "nodeId": gate_id,
                                     "after": f"{gate_title} → " + "、".join(by_id[key]["title"] for key in missing)})
                        risks.append("已自动补上「合成前检查」节点/连线，再继续运行。")
                    workflow["directorRequireReview"] = True
                    risks.append("成片前必须收到独立的合成前检查通过结果。交付仍由用户批准。")
                if review.get("metered"):
                    cost = {"status": "unknown", "estimatedCny": None}
                    # 用户在对话里已经明确要求运行并点过确认卡，就直接提交；
                    # 不再弹第二个“确认运行计划”窗口（2026-12-06 用户反馈）。
                    risks.append("费用无法预先核验；确认后将直接提交，并按服务商实际用量结算。")
                if not rows:
                    rows = [{"label": "运行范围", "after": f"{len(affected)} 个节点"}]
        if op in _CONTROL_ACTIONS:
            change["runId"] = control_id
            rows = [{"label": "引擎任务", "after": {"pause": "在节点边界暂停", "resume": "继续执行",
                     "cancel": "停止派发后续节点，保留已提交产物"}[op]}]
        if op == "remove":
            risks.append("移除画布节点后，相关连线和下游结果可能需要更新。")
        if not rows:
            raise ValueError("这次没有计划或配置变更。")
        change["cost"] = cost
        token = self._register(context, change, workflow, affected)
        node_info = {**by_id, **{node["id"]: node for node in after["nodes"]}}
        affected_set = set(affected) | {row["nodeId"] for row in rows if row.get("nodeId") in node_info}
        if op not in _RUN_ACTIONS:
            outgoing: dict[str, list[str]] = {}
            for edge in before["edges"] + after["edges"]:
                outgoing.setdefault(edge["from"], []).append(edge["to"])
            queue = list(affected_set)
            for key in queue:
                for downstream in outgoing.get(key, []):
                    if downstream not in affected_set:
                        affected_set.add(downstream)
                        queue.append(downstream)
            if op == "plan":
                affected_set = set(after_ids)
        ordered = dict.fromkeys([*affected, *node_info])
        upstream: dict[str, list[str]] = {}
        for edge in after.get("edges", []):
            if not edge.get("optional"):
                upstream.setdefault(edge["to"], []).append(edge["from"])
        changed_nodes = {row["nodeId"] for row in rows if row.get("nodeId")}
        selected_run_targets = set(run_targets) | ({target_id} if op in _RUN_ACTIONS and target_id else set())
        affected_items = []
        for key in ordered:
            if key not in affected_set or key not in node_info:
                continue
            affected_items.append({
                "id": key, "title": node_info[key]["title"],
                "agent": PRODUCTS[node_info[key]["artifact"]]["provider"],
                "requires": [source for source in upstream.get(key, []) if source in affected_set],
                # 默认只勾「直接改动的节点」/运行目标/整图规划；前置节点由前端按 requires 自动带选。
                "defaultSelected": op == "plan" or key in changed_nodes or (op in _RUN_ACTIONS and key in selected_run_targets),
            })
        result = {"kind": "proposal", "id": token, "op": op, "diff": rows, "cost": cost, "risks": risks,
                  "affected": affected_items,
                  "manualRun": "handoff" in change, "observation": observation}
        if elevated:
            result["reply"] = elevated
        source = "structured" if change_action is not None else "prompt" if prompt_edit is not None else None
        result["autoApply"] = bool(source and op in {"add", "edit", "link", "unlink", "plan"})
        # 2026-12-06：用户明确说“运行/继续运行/跑白模”时，这本身就是执行指令 ——
        # 确认卡自动提交，不再要求再点一次（避免“为什么还不运行”）。
        result["autoRun"] = bool(not from_model and op in _RUN_ACTIONS and (
            action.get("autorun") or re.search(r"(?:运行|跑|重跑|执行)", message))
            and not re.search(r"吗|要不要|先别|不要|确认|怎么|什么|为什么", message))
        result["highRisk"] = bool(change_action is not None and (
            op == "remove" or (op in _RUN_ACTIONS and action.get("scope") in {"all", "downstream"})))
        if source and op in {"edit", "add", "remove", "link", "unlink", "plan"}:
            result["needsRerun"] = [{"id": key, "title": node_info[key]["title"]}
                                    for key in affected_set if key in node_info][:8]
        return result

    def confirm(self, body: Mapping[str, Any], *, for_model: bool = False,
                prepared: Proposal | None = None, manual_confirmation: bool = True) -> Proposal:
        key, context = body.get("id"), body.get("context")
        if body.get("confirmed") is not True or not isinstance(key, str) or not isinstance(context, dict):
            raise ValueError("请先由用户确认计划卡。")
        with self._lock:
            proposal = prepared or self._pending.get(key)
            if not proposal or (prepared is None and proposal.expires <= monotonic()):
                raise ValueError("计划已确认或过期，请重新预览。")
            if (proposal.change["op"] == "model-dialogue") != for_model:
                raise ValueError("这份提案需要在对应入口确认。")
            if _context_digest(context) != proposal.snapshot:
                raise ValueError("画布已经变化，请重新预览并确认。")
            event = {
                "time": time(), "proposalId": key, "scopeHash": proposal.snapshot, "action": proposal.change["op"],
                "node": proposal.change.get("target"), "manualConfirmation": manual_confirmation,
                "planHash": proposal.change.get("planHash"), "nextPlanHash": proposal.change.get("nextPlanHash"),
                "cost": proposal.change.get("cost"), "steps": proposal.steps,
                **({"model": proposal.change["model"], "requestHash": digest(proposal.change["message"]), "reasoningEffort": proposal.change.get("reasoningEffort"),
                    "directorMode": proposal.change.get("directorMode")}
                   if for_model else {}),
            }
            try:
                self._audit_path.parent.mkdir(parents=True, exist_ok=True)
                with self._audit_path.open("a", encoding="utf-8") as ledger:
                    ledger.write(json.dumps(event, separators=(",", ":")) + "\n")
            except OSError as exc:
                raise ValueError("确认记录暂时无法保存，请稍后重试。") from exc
            if prepared is None:
                del self._pending[key]
        return proposal

    def _canvas_runs(self, context: Mapping[str, Any], plan: dict, runs=None) -> list[tuple[Any, bool]]:
        board = workflow_board_identity(context, plan["episodeId"])
        scope = digest([context.get("seriesKey"), plan["hash"]])
        ordered = self._runs.all() if runs is None else runs
        return [(run, run.workflow_scope == scope) for run in ordered
                if (run.workflow_board == board if run.workflow_board else run.workflow_scope == scope)]

    def _node_records(self, context: Mapping[str, Any], plan: dict, runs=None):
        candidates = {node["id"]: node["artifact"] for node in plan["nodes"]}
        runs = self._canvas_runs(context, plan) if runs is None else runs
        if any(record.get("inputVersion") for run, _ in runs for record in (run.result or {}).get("nodes", {}).values()):
            try:
                versions = workflow_input_versions({
                    "plan": context["request"], "confirmedHash": plan["hash"], "seriesKey": context.get("seriesKey"),
                    **{key: context[key] for key in ("edits", "continuityEdits", "previsEdits") if key in context},
                })
            except ValueError:
                versions = {}
        else:
            versions = {}
        archived = []
        for run, same_plan in runs:
            for node_id, record in (run.result or {}).get("nodes", {}).items():
                if node_id not in candidates or record.get("type", candidates[node_id]) != candidates[node_id]:
                    continue
                version = record.get("inputVersion")
                current = version == versions.get(node_id) if version else same_plan
                if current:
                    yield node_id, record, run, True
                elif record.get("status") == "ready":
                    archived.append((node_id, record, run, False))
        yield from archived

    def observe(self, context: Mapping[str, Any], plan: dict) -> dict:
        request = context["request"]
        nodes = {node["id"]: node["artifact"] for node in plan["nodes"]}
        runs = self._canvas_runs(context, plan)
        latest: dict[str, Any] = {}
        for node_id, result, run, current in self._node_records(context, plan, runs):
            if node_id not in latest:
                record = {key: result[key] for key in ("status", "error", "evidence", "cacheHit", "seconds", "costCny")
                          if key in result} | {"runId": run.run_id} | ({"previousPlan": True} if not current else {})
                if nodes.get(node_id) == "previs.layouts" and isinstance(result.get("value"), list):
                    record["shotIds"] = [entry.get("shotId") or (entry.get("layout") or {}).get("shotId")
                                         for entry in result["value"]
                                         if isinstance(entry, dict) and (entry.get("shotId") or (entry.get("layout") or {}).get("shotId"))]
                latest[node_id] = record
        budget = {}
        if context.get("seriesKey"):
            series_dir = self._series_dir({"seriesKey": context["seriesKey"]})
            try:
                budget = series_budget.snapshot(series_bible.load(series_dir, strict=True))
            except (OSError, ValueError):
                budget = {"status": "unavailable"}
        active = {key for run, _ in runs if run.state == "running" for key in run.active_node_ids if key in nodes}
        visible_runs = sorted(runs, key=lambda entry: entry[0].state not in {"running", "pending"})[:12]
        by_artifact: dict[str, int] = {}
        for artifact in nodes.values():
            by_artifact[artifact] = by_artifact.get(artifact, 0) + 1
        return {"planHash": plan["hash"], "script": request.get("script", "")[:800], "sceneCount": plan["sceneCount"],
                "shotCount": plan["shotCount"], "nodeCount": len(nodes), "byArtifact": by_artifact, "style": request.get("style", ""),
                "readyCount": sum(item.get("status") == "ready" and not item.get("previousPlan") and key not in active
                                  for key, item in latest.items()),
                "retainedCount": sum(bool(item.get("previousPlan")) for item in latest.values()),
                "failedCount": sum(item.get("status") == "failed" and key not in active for key, item in latest.items()),
                "activeCount": len(active),
                "nodes": latest, "runs": [{"runId": run.run_id, "state": run.state, "stage": run.stage,
                                          "activeNodeIds": run.active_node_ids, "previousPlan": not current}
                                         for run, current in visible_runs],
                "assets": (context.get("assets") or [])[:80],
                "budget": {key: budget[key] for key in ("enabled", "limitCny", "spentCny", "reservedCny", "remainingCny", "status")
                           if key in budget}}

    def retrieval_records(self, context: dict, plan: dict, products: set[str]) -> list[dict]:
        nodes = {node["id"]: node for node in plan["nodes"] if node["artifact"] in products}
        found = set()
        records = []
        for node_id, result, run, current in self._node_records(context, plan):
            if node_id in found or node_id not in nodes or result.get("status") != "ready" or "value" not in result:
                continue
            found.add(node_id)
            records.append({"nodeId": node_id, "runId": run.run_id, "value": result["value"],
                            "artifact": nodes[node_id]["artifact"],
                            "title": nodes[node_id]["title"] + ("" if current else "（上一版）")})
            if len(found) == len(nodes):
                break
        return records

    def model_offer(self, body: Mapping[str, Any], *, attachments: list[dict] | None = None) -> dict:
        context, message = body.get("context"), body.get("message")
        mode = body.get("directorMode", "orchestration")
        if not isinstance(mode, str) or mode not in director_policy.PROFILES:
            raise ValueError("小导处理模式无效。")
        profile = director_policy.PROFILES[mode]
        if (not isinstance(context, dict) or not isinstance(context.get("request"), dict)
                or not isinstance(message, str) or not 0 < len(message.strip()) <= 4000):
            raise ValueError("请输入 1–4000 字的对话要求。")
        _check_director_access(message)
        history = body.get("history", "")
        if not isinstance(history, str) or len(history) > 1800:
            raise ValueError("对话摘要过长。")
        plan = build_engine_plan(context["request"])
        model_id = body.get("modelId")
        if model_id is not None and not isinstance(model_id, str):
            raise ValueError("请选择已配置的小导模型。")
        client = director_dialogue.select_client(model_id)
        effort = director_dialogue.reasoning_effort(client.model_id, body.get("reasoningEffort"), mode=mode)
        key = self._offer_model(context, plan["hash"], model=client.model_id, message=message.strip(),
                                history=history, provider_hash=director_dialogue.provider_hash(client),
                                brief=body.get("brief"), effort=effort, references=attachments or [], mode=mode,
                                local_hint=str(body.get("localHint") or "")[:500])
        return {"id": key, "modelId": client.model_id, "model": client.spec.display_name, "reasoningEffort": effort,
                "maxRounds": profile.rounds, "maxOutputTokens": profile.output_tokens, "directorMode": mode,
                "maxCostCny": None, "planHash": plan["hash"]}

    def model_reply(self, body: dict, emit, *, prepared: Proposal | None = None, assemble=None, manual_confirmation: bool = True,
                    check=None, recent_turns: list[dict[str, str]] | None = None,
                    extra_handlers: Mapping[str, Any] | None = None) -> None:
        offer = self.confirm(body, for_model=True, prepared=prepared, manual_confirmation=manual_confirmation).change
        context = body["context"]
        plan = build_engine_plan(context["request"])
        mode = offer.get("directorMode", "orchestration")
        profile = director_policy.PROFILES[mode]
        if offer.get("maxRounds") != profile.rounds or offer.get("maxOutputTokens") != profile.output_tokens:
            raise ValueError("模型用量配置已变化，请重新发起确认。")
        client = director_dialogue.select_client(offer["model"])
        effort = director_dialogue.reasoning_effort(client.model_id, offer.get("reasoningEffort"), mode=mode)
        client.director_mode = mode
        client.model_parameters = {"reasoningEffort": effort, "maxTokens": profile.output_tokens}
        if director_dialogue.provider_hash(client) != offer["providerHash"] or offer.get("rate") is not None:
            raise ValueError("模型服务或计费方式已变化，请重新发起确认。")
        node_index = {node["id"]: node for node in plan["nodes"]}
        selected = context.get("selected")
        ordered_nodes = sorted(plan["nodes"], key=lambda node: node["id"] != selected)
        edits_map = context.get("edits") or {}

        def _plan_nodes():
            compact = len(ordered_nodes) > 60
            rows = []
            for node in ordered_nodes[:200]:
                item = {key: node[key] for key in ("id", "title", "artifact")}
                if not compact:
                    edit = edits_map.get(node["id"]) or {}
                    if model_val := edit.get("model") or edit.get("imageService") or edit.get("videoModel"):
                        item["model"] = model_val
                    if text_val := (edit.get("sourceText") or edit.get("prompt") or ""):
                        item["promptPreview"] = str(text_val)[:120]
                rows.append(item)
            return rows

        def read_plan():
            by_artifact: dict[str, int] = {}
            for node in plan["nodes"]:
                by_artifact[node["artifact"]] = by_artifact.get(node["artifact"], 0) + 1
            return {"nodes": _plan_nodes(), "edges": list(plan.get("edges", [])), "byArtifact": by_artifact}

        def snapshot(exchange, fit):
            observation = self.observe(context, plan)
            observation["plan"] = _plan_nodes()
            observation["attachments"] = [
                {**item, "text": item["text"][:800], "textTruncated": True}
                if len(item.get("text", "")) > 800 else item for item in offer.get("attachments", [])
            ]
            observation["selected"] = selected
            if offer.get("localHint"):
                observation["localReplyFacts"] = offer["localHint"]
            observation["nodes"] = dict(list(observation["nodes"].items())[:24])
            return assemble(observation, exchange, getattr(client, "api_key", None), fit) if assemble else fit(observation)

        def read_artifact(nodeId: str, offset: int = 0, limit: int = 6000):
            if nodeId not in node_index:
                raise ValueError("模型请求的节点不存在于当前画布。")
            for result_id, result, run, current in self._node_records(context, plan):
                if result_id == nodeId:
                    node = {key: node_index[nodeId][key] for key in ("id", "title", "artifact")}
                    return {"nodeId": nodeId, "agent": PRODUCTS[node["artifact"]]["provider"], "node": node,
                            "runId": run.run_id, "record": result, "previousPlan": not current}
            return {"nodeId": nodeId, "status": "尚无可验证的生成记录"}

        def read_series_bible_default():
            series_key = context.get("seriesKey")
            bundle = series_bible.load(self._series_dir({"seriesKey": series_key}), strict=True) if series_key else {}
            return {
                "seriesKey": series_key,
                "style": context["request"].get("style", ""),
                "pace": context["request"].get("pace", ""),
                "characterAssets": [
                    {key: asset[key] for key in ("id", "label", "preferred", "version") if key in asset}
                    | ({"name": (asset.get("sheet") or {}).get("name")} if isinstance(asset.get("sheet"), dict) else {})
                    for asset in bundle.get("characterAssets", []) if isinstance(asset, dict) and not asset.get("removed")
                ],
                "assets": (context.get("assets") or [])[:40],
            }

        def search_project_default(query: str, kinds: list[str] | None = None):
            selected_kinds = set(kinds or ("script", "asset", "review", "doc"))
            products = (director_retrieval.SCRIPT_TYPES if "script" in selected_kinds else set()) | (
                director_retrieval.REVIEW_TYPES if "review" in selected_kinds else set()
            )
            records = self.retrieval_records(context, plan, products) if products else []
            series_dir = self._series_dir({"seriesKey": context["seriesKey"]}) if context.get("seriesKey") else None
            candidates = director_retrieval.collect(selected_kinds, context, records, series_dir, [])
            sources = director_retrieval.search(query, candidates)
            return {"query": query, "count": len(sources), "sources": sources}

        bindings = {str(item["mention"]): item["nodeId"] for item in offer.get("attachments", []) if "mention" in item}
        targets = mentioned_nodes(offer["message"], bindings) if bindings else set()

        def model_change(action: str, artifact: str = "", nodeId: str = "", nodeIds: list[str] | None = None,
                         sourceId: str = "", targetId: str = "", shotCount: int | None = None,
                         count: int | None = None, style: str = "",
                         pace: str = "", products: list[str] | None = None,
                         prompt: str = "", model: str = "", imageService: str = "", videoModel: str = "",
                         voiceModel: str = "", musicModel: str = "", promptModel: str = "",
                         visionModel: str = "", vision: str = "", videoResolution: str = "",
                         temperature: str = "", reasoningEffort: str = "", maxTokens: str = "",
                         width: str = "", height: str = "", steps: str = "", seed: str = "",
                         negativePrompt: str = "", inputMode: str = ""):
            """replan 的结构化参数 -> 画布变更动作（不再解析自然语言）。"""
            if action == "add":
                change = {"op": "add", "artifact": artifact, "count": int(count or 1)}
            elif action == "remove":
                remove_list = list(dict.fromkeys([*(nodeIds or ()), *([nodeId] if nodeId else [])]))
                if not remove_list:
                    raise ValueError("删除节点需要 nodeId 或 nodeIds。")
                change = {"op": "remove", "targets": remove_list, "target": remove_list[0]}
            elif action in {"link", "unlink"}:
                change = {"op": action, "source": sourceId, "target": targetId}
            elif action == "edit":
                if not nodeId:
                    raise ValueError("修改节点需要 nodeId。")
                raw = {key: value for key, value in {
                    "prompt": prompt, "model": model, "imageService": imageService,
                    "videoModel": videoModel, "voiceModel": voiceModel, "musicModel": musicModel,
                    "promptModel": promptModel, "visionModel": visionModel, "vision": vision,
                    "videoResolution": videoResolution, "temperature": temperature,
                    "reasoningEffort": reasoningEffort, "maxTokens": maxTokens, "width": width,
                    "height": height, "steps": steps, "seed": seed, "negativePrompt": negativePrompt,
                    "inputMode": inputMode,
                }.items() if value}
                if not raw:
                    raise ValueError("节点修改缺少要改的参数。")
                patch: dict[str, Any] = {}
                for key, value in raw.items():
                    if key in {"width", "height", "steps", "seed", "maxTokens"}:
                        try:
                            patch[key] = int(value)
                        except ValueError as exc:
                            raise ValueError(f"{key} 必须是整数。") from exc
                    elif key == "temperature":
                        try:
                            patch[key] = float(value)
                        except ValueError as exc:
                            raise ValueError("temperature 必须是数字。") from exc
                    elif key == "vision":
                        patch[key] = value == "true"
                    else:
                        patch[key] = value
                change = {"op": "edit", "target": nodeId, "patch": patch}
            elif action == "plan":
                patch: dict[str, Any] = {}
                if shotCount is not None:
                    patch["shotCount"] = shotCount
                if style:
                    patch["style"] = style
                if pace:
                    patch["pace"] = pace
                if products:
                    patch["products"] = list(products)
                if not patch:
                    raise ValueError("计划变更缺少参数：shotCount / style / pace / products 至少给一个。")
                change = {"op": "plan", "patch": patch}
            else:
                raise ValueError("未知的画布变更操作。")
            return self.propose({"message": f"结构化画布变更：{change['op']}", "context": context, "brief": offer["brief"]},
                                node_references=bindings, restricted_targets=targets,
                                allowed_actions=director_policy.TOOL_ACTIONS["replan"],
                                from_model=True, tool="replan", change_action=change)

        def model_dispatch(action: str, nodeId: str = "", runId: str = "", scope: str = "node"):
            """dispatch 的结构化参数 -> 运行/任务控制动作。"""
            if action == "run":
                scope = scope or "node"
                if scope == "all":
                    change = {"op": "run", "target": None, "scope": "all"}
                elif scope == "downstream":
                    if not nodeId:
                        raise ValueError("下游运行需要指定起始节点。")
                    change = {"op": "run", "target": nodeId, "scope": "downstream"}
                else:
                    if not nodeId:
                        raise ValueError("请指定要运行的节点。")
                    change = {"op": "run", "target": nodeId, "scope": "node"}
                action_context = context
            elif action in {"pause", "resume", "cancel"}:
                change = {"op": action}
                action_context = {**context, "runId": runId} if runId else context
            else:
                raise ValueError("未知的任务操作。")
            return self.propose({"message": f"结构化任务操作：{action}", "context": action_context, "brief": offer["brief"]},
                                node_references=bindings, restricted_targets=targets,
                                allowed_actions=director_policy.TOOL_ACTIONS["dispatch"],
                                from_model=True, tool="dispatch", change_action=change)

        def model_rerun(nodeId: str, mode: str, note: str = ""):
            """rerun 的结构化参数 -> 单节点重跑/返工动作。"""
            change = {"op": mode, "target": nodeId, "scope": "node"}
            if note:
                change["note"] = note
            return self.propose({"message": f"结构化重跑：{mode}", "context": context, "brief": offer["brief"]},
                                node_references=bindings, restricted_targets=targets,
                                allowed_actions=director_policy.TOOL_ACTIONS["rerun"],
                                from_model=True, tool="rerun", change_action=change)

        def preview_prompt(nodeId: str, prompt: str):
            if nodeId not in node_index:
                raise ValueError("模型选定的节点不存在于当前画布。")
            return self.propose({"message": offer["message"], "context": context},
                                prompt_edit=(nodeId, prompt), restricted_targets=targets, from_model=True)

        def propose_plan_changes_handler(operations: list[dict[str, Any]], summary: str = ""):
            return director_batch.propose_batch_changes(
                self, context, operations, summary=summary, restricted_targets=targets,
                from_model=True, brief=offer.get("brief"), attachments=offer.get("attachments"),
            )

        def propose_run_handler(action: str, scope: str = "node", nodeId: str = "",
                                nodeIds: list[str] | None = None, runId: str = "", reason: str = ""):
            if action == "run":
                scope = scope or "node"
                chosen = list(dict.fromkeys([*(nodeIds or ()), *([nodeId] if nodeId else ())]))
                if scope == "all":
                    if chosen:
                        raise ValueError("scope=all 全部运行时不要指定 nodeId/nodeIds。")
                    change: dict[str, Any] = {"op": "run", "target": None, "scope": "all"}
                elif scope == "downstream":
                    if not nodeId:
                        raise ValueError("下游运行需要指定起始节点 nodeId。")
                    change = {"op": "run", "target": nodeId, "scope": "downstream"}
                else:
                    if not chosen:
                        raise ValueError("运行节点需要指定 nodeId 或 nodeIds。")
                    change = {"op": "run", "target": chosen[0], "scope": "node",
                              **({"targets": chosen} if len(chosen) > 1 else {})}
                action_context = context
            elif action in {"pause", "resume", "cancel"}:
                change = {"op": action}
                action_context = {**context, "runId": runId} if runId else context
            else:
                raise ValueError(f"未知的运行控制动作：{action}")
            proposal = self.propose(
                {"message": reason or f"结构化任务操作：{action}", "context": action_context, "brief": offer["brief"]},
                node_references=bindings, restricted_targets=targets,
                allowed_actions=director_policy.TOOL_ACTIONS["propose_run"],
                from_model=True, tool="propose_run", change_action=change,
            )
            if reason and proposal.get("kind") == "proposal" and not proposal.get("reply"):
                proposal["reply"] = reason
            return proposal

        def propose_rerun_handler(nodeId: str, mode: str, note: str = ""):
            return model_rerun(nodeId, mode, note)

        uploaded_script = _has_uploaded_script(offer)
        inline_script = not uploaded_script and _looks_like_inline_script(offer["message"], context["request"])
        block_new_episode = (uploaded_script or inline_script) and not _wants_new_episode(offer["message"])

        def propose_episode_brief_handler(format: str, theme: str, style: str = "", audience: str = "",
                                          seconds: int = 60, sceneTarget: int | None = None,
                                          shotTarget: int | None = None, preproduction: bool = False):
            if block_new_episode:
                products = (["script.final", "character.sheet", "character.anchor_set",
                             "scene.library", "scene.image", "prop.image", "shot.list",
                             "previs.layouts", "shot.image"]
                            if preproduction else list(dict.fromkeys([*sorted(DEFAULT_PRODUCTS), *STORYBOARD_DEFAULT_EXTRAS])))
                step: dict[str, Any] = {"op": "plan", "useUploadedScript": True, "products": products}
                if style.strip():
                    step["style"] = style.strip()
                script_attachments = (
                    list(offer.get("attachments") or ()) if uploaded_script
                    else [{"kind": "text", "name": "对话剧本", "text": offer["message"]}]
                )
                return director_batch.propose_batch_changes(
                    self, context, [step],
                    summary="将使用你上传的剧本在当前单集直接编排工作流（不会新建分集）。",
                    restricted_targets=targets, from_model=True, brief=offer.get("brief"),
                    attachments=script_attachments,
                )
            if _is_empty_canvas(context["request"]) and not _wants_new_episode(offer["message"]):
                episode_proposal = director_batch.propose_episode_brief_structured(
                    self, context, {
                        "format": format, "theme": theme, "style": style, "audience": audience,
                        "seconds": seconds, "sceneTarget": sceneTarget, "shotTarget": shotTarget,
                        "preproduction": preproduction,
                    }, current_plan_hash=plan["hash"],
                )
                return self._propose_current_episode_production(
                    episode_proposal["brief"], dict(context), plan["hash"],
                )
            return director_batch.propose_episode_brief_structured(
                self, context, {
                    "format": format, "theme": theme, "style": style, "audience": audience,
                    "seconds": seconds, "sceneTarget": sceneTarget, "shotTarget": shotTarget,
                    "preproduction": preproduction,
                }, current_plan_hash=plan["hash"],
            )

        def save_director_note_default(action: str, text: str = "", category: str = "general", noteId: str = ""):
            candidate = text.strip()
            if candidate:
                _check_director_access(candidate)
                if director_policy.is_redline_override(candidate):
                    raise DirectorBlocked("系统红线（审片/合规门禁、交付权限与系统设置）不能写入长期备忘录或被覆盖。")
            raise ValueError("当前不在会话模式，请在工作台会话中记录导演备忘录。")

        def publish(event):
            kind = event["kind"]
            if kind in {"round", "tool", "artifact", "answer", "result"}:
                details = {key: event[key] for key in ("round", "tool", "nodeId", "runId", "argumentsHash") if key in event}
                if kind == "result":
                    details.update(childProposalId=event["value"].get("id"), outcome=event["value"]["kind"])
                self._trace(body["id"], plan["hash"], event=kind, **details)
            emit(event)

        try:
            handlers = {
                "read_plan": read_plan,
                "read_artifact": read_artifact,
                "read_series_bible": read_series_bible_default,
                "search_project": search_project_default,
                "save_director_note": save_director_note_default,
                "propose_plan_changes": propose_plan_changes_handler,
                "propose_run": propose_run_handler,
                "propose_rerun": propose_rerun_handler,
                "propose_episode_brief": propose_episode_brief_handler,
                "write_prompt": preview_prompt,
                "replan": model_change,
                "dispatch": model_dispatch,
                "rerun": model_rerun,
            }
            if extra_handlers:
                handlers.update(extra_handlers)
            director_dialogue.run_dialogue(client, offer["message"], snapshot, offer["history"],
                                           handlers, publish, mode=mode, check=check,
                                           recent_turns=recent_turns, blocked_type=DirectorBlocked,
                                           disabled_tools={"propose_episode_brief"} if block_new_episode else None)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            self._trace(body["id"], plan["hash"], event="interrupted", reason=type(exc).__name__)
            raise

    def apply(self, body: Mapping[str, Any], *, prepared: Proposal | None = None,
              manual_confirmation: bool = True) -> tuple[int, Any]:
        proposal = self.confirm(body, prepared=prepared, manual_confirmation=manual_confirmation)
        change = proposal.change
        if proposal.workflow is not None:
            plan = build_engine_plan(proposal.workflow["plan"])
            nodes = {node["id"]: node for node in plan["nodes"]}
            selected = [str(item) for item in (body.get("selectedNodeIds") or ()) if item]
            if selected and change["op"] in _RUN_ACTIONS:
                chosen = [key for key in dict.fromkeys(selected) if key in nodes]
                if not chosen:
                    raise ValueError("请选择要运行的节点。")
                task = {"proposalId": body["id"], "planHash": plan["hash"],
                        "followup": f"运行 {len(chosen)} 个节点",
                        "steps": [{"id": key, "title": nodes[key]["title"], "artifact": nodes[key]["artifact"]}
                                  for key in chosen]}
                workflow = {**proposal.workflow, "confirmModelUse": True, "onlyTargets": chosen}
                status, result = self._dispatch("POST", "/v1/engine-workflow", workflow, director_task=task)
                return (status, {**change, **result}) if status == 202 else (status, result)
            only_targets = [str(item) for item in (proposal.workflow.get("onlyTargets") or ()) if item and str(item) in nodes]
            if only_targets and change["op"] in _RUN_ACTIONS:
                task = {"proposalId": body["id"], "planHash": plan["hash"],
                        "followup": f"运行 {len(only_targets)} 个节点",
                        "steps": [{"id": key, "title": nodes[key]["title"], "artifact": nodes[key]["artifact"]}
                                  for key in only_targets]}
                workflow = {**proposal.workflow, "confirmModelUse": True, "onlyTargets": only_targets}
                status, result = self._dispatch("POST", "/v1/engine-workflow", workflow, director_task=task)
                return (status, {**change, **result}) if status == 202 else (status, result)
            target = proposal.workflow["target"]
            followup = (f"运行 {target}" + (" 下游" if proposal.workflow["downstream"] else "")) if target else "运行全图"
            task = {"proposalId": body["id"], "planHash": plan["hash"], "followup": followup, "steps": [
                {"id": node_id, "title": nodes[node_id]["title"], "artifact": nodes[node_id]["artifact"]}
                for node_id in proposal.steps
            ]}
            status, result = self._dispatch("POST", "/v1/engine-workflow",
                                            {**proposal.workflow, "confirmModelUse": True}, director_task=task)
            return (status, {**change, **result}) if status == 202 else (status, result)
        if change["op"] in {"pause", "resume", "cancel"}:
            context = body["context"]
            existing = self._runs.get(change["runId"])
            plan = build_engine_plan(context["request"])
            if not existing or not self._canvas_runs(context, plan, [existing]):
                raise ValueError("任务不属于当前画布，请在原画布继续操作。")
            status, result = self._dispatch("POST", f"/v1/engine-workflow/{change['runId']}/{change['op']}", {})
            return (status, {**change, **result}) if status == 200 else (status, result)
        if ("selectedNodeIds" in body and body.get("selectedNodeIds") is not None
                and change.get("op") in {"plan", "production", "batch"}
                and isinstance(change.get("request"), dict)):
            staged_plan = build_engine_plan(change["request"])
            staged_nodes = {node["id"]: node for node in staged_plan["nodes"]}
            chosen = [key for key in dict.fromkeys(str(item) for item in body["selectedNodeIds"] if item)
                      if key in staged_nodes]
            if not chosen:
                raise ValueError("请至少保留一个节点。")
            kept = set(chosen)
            while True:
                added = {
                    edge["from"] for edge in staged_plan["edges"]
                    if edge["to"] in kept and not edge.get("optional") and edge["from"] in staged_nodes
                }
                if any(staged_nodes[nid]["artifact"] == "episode.master" for nid in kept):
                    added.update(node["id"] for node in staged_plan["nodes"] if node["artifact"] in _GATES)
                if (staged_plan.get("shotMode") == "storyboard"
                        and any(staged_nodes[nid]["artifact"] == "prop.image" for nid in kept)):
                    added.update(node["id"] for node in staged_plan["nodes"] if node["artifact"] == "shot.list")
                if added <= kept:
                    break
                kept |= added
            if kept != set(staged_nodes):
                filtered_request = deepcopy(change["request"])
                kept_artifacts = {staged_nodes[nid]["artifact"] for nid in kept}
                if not filtered_request.get("manual"):
                    kept_artifacts.add("script.final")
                    for node in staged_plan["nodes"]:
                        if node["artifact"] == "script.final":
                            kept.add(node["id"])
                materialized_artifacts = {node["artifact"] for node in staged_plan["nodes"]}
                dropped_artifacts = materialized_artifacts - kept_artifacts
                if dropped_artifacts:
                    while True:
                        cascaded = {
                            art for art in PRODUCTS
                            if art not in dropped_artifacts
                            and any(req in dropped_artifacts for req in _ports(art)["required"])
                        }
                        if not cascaded:
                            break
                        dropped_artifacts |= cascaded
                base_products = filtered_request.get("products")
                if isinstance(base_products, list):
                    ordered = [art for art in base_products if art not in dropped_artifacts]
                    for node in staged_plan["nodes"]:
                        art = node["artifact"]
                        if art in kept_artifacts and art not in ordered:
                            ordered.append(art)
                    filtered_request["products"] = ordered
                elif not filtered_request.get("manual"):
                    defaults = list(dict.fromkeys([
                        *sorted(DEFAULT_PRODUCTS), *STORYBOARD_DEFAULT_EXTRAS,
                        *(node["artifact"] for node in staged_plan["nodes"]),
                    ]))
                    filtered_request["products"] = [art for art in defaults if art not in dropped_artifacts]
                if filtered_request.get("shotMode") == "storyboard" or "scriptMode" in filtered_request:
                    if "script.draft" not in kept_artifacts and "script.planning" not in kept_artifacts:
                        filtered_request["scriptMode"] = "direct"
                    elif "script.planning" in kept_artifacts and "script.draft" not in kept_artifacts:
                        filtered_request["scriptMode"] = "review"
                    elif "script.draft" in kept_artifacts and "script.planning" in kept_artifacts:
                        filtered_request["scriptMode"] = "revise"
                excluded_nodes = list(dict.fromkeys(filtered_request.get("excludedNodes") or ()))
                additions = filtered_request.get("additions")
                for node_id, node in staged_nodes.items():
                    if node["artifact"] in kept_artifacts and node_id not in kept:
                        if ":manual-" in node_id and isinstance(additions, list):
                            suffix = node_id.split(":manual-", 1)[1]
                            additions = [entry for entry in additions if entry.get("id") != suffix]
                        elif node_id not in excluded_nodes:
                            excluded_nodes.append(node_id)
                if excluded_nodes:
                    filtered_request["excludedNodes"] = excluded_nodes
                if isinstance(additions, list):
                    filtered_request["additions"] = additions
                filtered_plan = build_engine_plan(filtered_request)
                filtered_ids = {node["id"] for node in filtered_plan["nodes"]}
                filtered_edits = {key: value for key, value in (change.get("edits") or {}).items()
                                  if key in filtered_ids}
                change = {
                    **change,
                    "request": filtered_request,
                    "edits": filtered_edits,
                    "nextPlanHash": filtered_plan["hash"],
                    **({"editedTargets": [key for key in change["editedTargets"] if key in filtered_ids]}
                       if isinstance(change.get("editedTargets"), list) else {}),
                }
        return 200, change

    def _run_sequence(self, jobs: list[tuple[dict[str, Any], dict[str, Any]]]) -> None:
        """同一集不能并发跑引擎工作流；等上一轮结束后再提交下一个。"""
        for workflow, task in jobs:
            try:
                status, result = self._dispatch("POST", "/v1/engine-workflow", workflow, director_task=task)
                run_id = result.get("runId") if status == 202 else None
                if not run_id:
                    continue
                while True:
                    run = self._runs.get(run_id)
                    if run is None or run.state not in {"pending", "running"}:
                        break
                    sleep(1.0)
            except Exception:                              # noqa: BLE001
                continue

    def task(self, run_id: str) -> dict | None:
        run = self._runs.get(run_id)
        if not run or not run.director_task:
            return None
        control = self._controls.get(run.run_id)
        state = control[1]["state"] if control else None
        if state == "paused" and (not control[1].get("pauseEffective") or run.active_node_ids):
            state = "pausing"
        return task_snapshot(run, state)
