"""Connect director decisions to validated workbench proposals and production tools."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from threading import Lock
from time import monotonic, time
from typing import Any, Mapping
from uuid import uuid4

from little_crew.agent.workbench_director import decide, mentioned_nodes, production_brief
from little_crew.runtime import director_dialogue, director_policy, series_bible, series_budget
from little_crew.runtime.director_brief import production_plan
from little_crew.runtime.director_conversation import clarification
from little_crew.runtime.director_task import task_snapshot
from little_crew.runtime.engine_canvas import (
    DEFAULT_PRODUCTS, PRODUCTS, STORYBOARD_CAPACITY, build_engine_plan, digest, engine_workflow, workflow_board_identity,
    workflow_input_versions,
)


_GATES = {"review.precompose", "review.verdict", "compliance.report"}
_PLAN_FIELDS = {"script", "scriptMode", "style", "pace", "shotCount", "products"}
_MANAGED_FIELDS = {"sourceText", "prompt", "model", "imageService", "videoModel", "voiceModel",
                   "musicModel", "vision", "visionModel", "promptModel", "temperature",
                   "reasoningEffort", "maxTokens", "videoResolution", "width", "height", "steps", "seed",
                   "negativePrompt", "inputMode"}
_RUN_ACTIONS = {"run", "retry", "rework"}
_CONTROL_ACTIONS = {"pause", "resume", "cancel"}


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
            self._pending[token] = Proposal(digest(context), now + 900, change, workflow, tuple(steps or ()))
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
                "affected": [{"id": node["id"], "title": node["title"], "agent": PRODUCTS[node["artifact"]]["provider"]}
                             for node in plan["nodes"]]}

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

    def propose(self, body: Mapping[str, Any], *, prompt_edit: tuple[str, str] | None = None,
                node_references: Mapping[str, str] | None = None, restricted_targets: set[str] | None = None,
                allowed_actions: frozenset[str] | None = None, from_model: bool = False) -> dict:
        message, context = body.get("message"), body.get("context")
        if not isinstance(message, str) or not 0 < len(message.strip()) <= 12100 or not isinstance(context, dict):
            raise ValueError("请输入调度要求。")
        if not isinstance(context.get("request"), dict) or not isinstance(context.get("edits"), dict):
            raise ValueError("工作台上下文无效。")
        request = deepcopy(context["request"])
        before = build_engine_plan(request)
        by_id = {node["id"]: node for node in before["nodes"]}
        edits = deepcopy(context["edits"])
        if set(edits) - by_id.keys() or any(not isinstance(entry, dict) for entry in edits.values()):
            raise ValueError("节点配置已变化，请重试。")
        if prompt_edit is None:
            _check_director_access(message)
        observation = self.observe(context, before)
        failed = context.get("failed", [])
        decision_context = {**context, "failed": list(dict.fromkeys([
            *(key for key, row in observation.get("nodes", {}).items() if row.get("status") == "failed"),
            *(key for key in failed if isinstance(key, str) and key in by_id),
        ]))} if isinstance(failed, list) else context
        if prompt_edit is not None:
            target, prompt = prompt_edit
            action = {"op": "edit", "target": target, "patch": {"sourceText": prompt}}
        else:
            if brief := production_brief(message, body.get("brief"), shot_limit=STORYBOARD_CAPACITY):
                if allowed_actions is not None and "production" not in allowed_actions:
                    raise DirectorBlocked("当前模式只允许相应的导演操作。新建制作计划请切换到「编排」。")
                return {**self._propose_production(brief, context, before["hash"]), "observation": observation}
            action = decide(message, before["nodes"], decision_context, PRODUCTS, references=node_references)
        op, target_id = action["op"], action.get("target")
        if allowed_actions is not None and op not in allowed_actions:
            raise DirectorBlocked("当前模式或工具无权提出这项操作。画布和交付权限由工作台管理。")
        if from_model and op in _RUN_ACTIONS | {"edit", "link", "unlink"}:
            if op in _RUN_ACTIONS and (not target_id or action.get("scope") == "downstream"):
                raise DirectorBlocked("模型只能提出单节点执行或重跑。全图和下游批量运行请从工作台确认。")
            for node_id in (target_id, action.get("source")):
                artifact = by_id.get(node_id, {}).get("artifact", "")
                if artifact.startswith("review.") or artifact == "compliance.report":
                    raise DirectorBlocked("这些节点由独立审核或合规岗位操作。")
        if from_model and op == "plan" and "script" in action["patch"]:
            raise DirectorBlocked("小导可以拟计划和提示词。完整剧本请由编剧交付或由用户导入。")
        if restricted_targets and op in _RUN_ACTIONS | {"edit", "remove", "link", "unlink"}:
            if target_id not in restricted_targets or action.get("source", target_id) not in restricted_targets:
                raise ValueError("模型提出的操作超出本消息引用的节点，请重新指定目标。")
        if op == "clarify":
            if action.get("reply"):
                return clarification(action["reply"], action.get("awaiting") or {"kind": "target", "topic": digest(message)})
            return {"kind": "clarification", "modelSuggested": True,
                    "reply": "你希望我先查当前这集的进度、调整一个节点，还是起草新的制作计划？也可以直接用 @ 指定节点，告诉我想改成什么效果。",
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
            right = max((node["position"]["x"] for node in before["nodes"]), default=-230)
            request["additions"] = [*request.get("additions", []), {
                "id": uuid4().hex, "artifact": artifact, "position": {"x": min(right + 310, 49500), "y": 90},
            }]
        elif op == "remove":
            if target["artifact"] in _GATES:
                raise DirectorBlocked("小导不能移除独立审片或合规门禁。")
            _delete(request, target_id)
        elif op in {"link", "unlink"}:
            source = action["source"]
            if by_id[source]["artifact"] in _GATES or target["artifact"] in _GATES:
                raise DirectorBlocked("独立审片和合规的连线由用户在画布配置。")
            edge = {"from": source, "to": target_id}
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
        if any(node["artifact"] in _GATES and node["id"] not in after_ids for node in before["nodes"]):
            raise DirectorBlocked("计划改动会移除独立审核，不能由小导执行。")
        edits = {key: value for key, value in edits.items() if key in after_ids}
        rows = _diff(before, after, context["request"], request, context["edits"], edits)
        if op in {"link", "unlink"} and before["edges"] != after["edges"]:
            rows.append({"label": "连线目标", "nodeId": target_id,
                         "after": f"{by_id[action['source']]['title']} → {target['title']}"})
        workflow = None
        cost = {"status": "local", "estimatedCny": 0}
        risks = []
        change = {"op": op, "target": target_id, "request": request, "edits": edits,
                  "planHash": before["hash"], "nextPlanHash": after["hash"]}
        affected = []
        if op in _RUN_ACTIONS or op == "edit":
            scope = action.get("scope")
            workflow = {"plan": request, "confirmedHash": after["hash"], "edits": edits, "target": target_id,
                        "downstream": scope == "downstream", "reuseInputs": scope == "node" or op == "edit",
                        "force": op in {"retry", "rework"}, "seriesKey": context.get("seriesKey"),
                        "boardId": context.get("boardId"),
                        "continuityEdits": context.get("continuityEdits", {}),
                        "previsEdits": context.get("previsEdits", {})}
            review: dict = {}
            _, validated = engine_workflow({**workflow, "confirmModelUse": True}, preview=review)
            if op == "edit":
                workflow = None
            else:
                affected = review["scope"]
                masters = [key for key in affected if by_id[key]["artifact"] == "episode.master"]
                if masters:
                    if not all(any(edge["to"] == key and edge["label"] == "review.precompose" for edge in validated["edges"])
                               for key in masters):
                        raise DirectorBlocked("请先将独立的合成前检查接入成片节点。")
                    workflow["directorRequireReview"] = True
                    risks.append("成片前必须收到独立的合成前检查通过结果。交付仍由用户批准。")
                if review.get("metered"):
                    cost = {"status": "unknown", "estimatedCny": None}
                    risks.append("缺少可核验的费用上限。小导无法代为提交，需在工作台按原流程确认。")
                    change["handoff"] = {key: workflow[key] for key in
                                         ("target", "downstream", "reuseInputs", "force", "directorRequireReview")
                                         if key in workflow}
                    workflow = None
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
                affected_set.update(after_ids)
        ordered = dict.fromkeys([*affected, *node_info])
        return {"kind": "proposal", "id": token, "op": op, "diff": rows, "cost": cost, "risks": risks,
                "affected": [{"id": key, "title": node_info[key]["title"], "agent": PRODUCTS[node_info[key]["artifact"]]["provider"]}
                             for key in ordered if key in affected_set],
                "manualRun": "handoff" in change, "observation": observation}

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
            if digest(context) != proposal.snapshot:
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
                latest[node_id] = {key: result[key] for key in ("status", "error", "evidence", "cacheHit", "seconds", "costCny")
                                   if key in result} | {"runId": run.run_id} | ({"previousPlan": True} if not current else {})
        budget = {}
        if context.get("seriesKey"):
            series_dir = self._series_dir({"seriesKey": context["seriesKey"]})
            try:
                budget = series_budget.snapshot(series_bible.load(series_dir, strict=True))
            except (OSError, ValueError):
                budget = {"status": "unavailable"}
        active = {key for run, _ in runs if run.state == "running" for key in run.active_node_ids if key in nodes}
        visible_runs = sorted(runs, key=lambda entry: entry[0].state not in {"running", "pending"})[:12]
        return {"planHash": plan["hash"], "script": request.get("script", "")[:800], "sceneCount": plan["sceneCount"],
                "shotCount": plan["shotCount"], "nodeCount": len(nodes), "style": request.get("style", ""),
                "readyCount": sum(item.get("status") == "ready" and not item.get("previousPlan") and key not in active
                                  for key, item in latest.items()),
                "retainedCount": sum(bool(item.get("previousPlan")) for item in latest.values()),
                "failedCount": sum(item.get("status") == "failed" and key not in active for key, item in latest.items()),
                "activeCount": len(active),
                "nodes": latest, "runs": [{"runId": run.run_id, "state": run.state, "stage": run.stage,
                                          "activeNodeIds": run.active_node_ids, "previousPlan": not current}
                                         for run, current in visible_runs],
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
        effort = director_dialogue.reasoning_effort(client.model_id, "none" if mode == "chat" else body.get("reasoningEffort"))
        key = self._offer_model(context, plan["hash"], model=client.model_id, message=message.strip(),
                                history=history, provider_hash=director_dialogue.provider_hash(client),
                                brief=body.get("brief"), effort=effort, references=attachments or [], mode=mode,
                                local_hint=str(body.get("localHint") or "")[:500])
        return {"id": key, "modelId": client.model_id, "model": client.spec.display_name, "reasoningEffort": effort,
                "maxRounds": profile.rounds, "maxOutputTokens": profile.output_tokens, "directorMode": mode,
                "maxCostCny": None, "planHash": plan["hash"]}

    def model_reply(self, body: dict, emit, *, prepared: Proposal | None = None, assemble=None, manual_confirmation: bool = True, check=None) -> None:
        offer = self.confirm(body, for_model=True, prepared=prepared, manual_confirmation=manual_confirmation).change
        context = body["context"]
        plan = build_engine_plan(context["request"])
        mode = offer.get("directorMode", "orchestration")
        profile = director_policy.PROFILES[mode]
        if offer.get("maxRounds") != profile.rounds or offer.get("maxOutputTokens") != profile.output_tokens:
            raise ValueError("模型用量配置已变化，请重新发起确认。")
        client = director_dialogue.select_client(offer["model"])
        effort = director_dialogue.reasoning_effort(client.model_id, offer.get("reasoningEffort"))
        client.director_mode = mode
        client.model_parameters = {"reasoningEffort": effort, "maxTokens": profile.output_tokens}
        if director_dialogue.provider_hash(client) != offer["providerHash"] or offer.get("rate") is not None:
            raise ValueError("模型服务或计费方式已变化，请重新发起确认。")
        node_index = {node["id"]: node for node in plan["nodes"]}
        selected = context.get("selected")
        ordered_nodes = sorted(plan["nodes"], key=lambda node: node["id"] != selected)

        def read_plan():
            return [{key: node[key] for key in ("id", "title", "artifact")} for node in ordered_nodes[:60]]

        def snapshot(exchange, fit):
            observation = self.observe(context, plan)
            observation["plan"] = read_plan()
            observation["attachments"] = [
                {**item, "text": item["text"][:800], "textTruncated": True}
                if len(item.get("text", "")) > 800 else item for item in offer.get("attachments", [])
            ]
            observation["selected"] = selected
            if offer.get("localHint"):
                observation["localReplyFacts"] = offer["localHint"]
            observation["nodes"] = dict(list(observation["nodes"].items())[:24])
            return assemble(observation, exchange, getattr(client, "api_key", None), fit) if assemble else fit(observation)

        def read_artifact(node_id):
            if node_id not in node_index:
                raise ValueError("模型请求的节点不存在于当前画布。")
            for result_id, result, run, current in self._node_records(context, plan):
                if result_id == node_id:
                    node = {key: node_index[node_id][key] for key in ("id", "title", "artifact")}
                    return {"nodeId": node_id, "agent": PRODUCTS[node["artifact"]]["provider"], "node": node,
                            "runId": run.run_id, "record": result, "previousPlan": not current}
            return {"nodeId": node_id, "status": "尚无可验证的生成记录"}

        bindings = {str(item["mention"]): item["nodeId"] for item in offer.get("attachments", []) if "mention" in item}
        targets = mentioned_nodes(offer["message"], bindings) if bindings else set()

        def propose(command, tool):
            return self.propose({"message": command, "context": context, "brief": offer["brief"]},
                                node_references=bindings, restricted_targets=targets,
                                allowed_actions=director_policy.TOOL_ACTIONS[tool], from_model=True)

        def preview_prompt(node_id, prompt):
            if node_id not in node_index:
                raise ValueError("模型选定的节点不存在于当前画布。")
            return self.propose({"message": offer["message"], "context": context},
                                prompt_edit=(node_id, prompt), restricted_targets=targets, from_model=True)

        def publish(event):
            kind = event["kind"]
            if kind in {"round", "tool", "artifact", "answer", "result"}:
                details = {key: event[key] for key in ("round", "tool", "nodeId", "runId", "argumentsHash") if key in event}
                if kind == "result":
                    details.update(childProposalId=event["value"].get("id"), outcome=event["value"]["kind"])
                self._trace(body["id"], plan["hash"], event=kind, **details)
            emit(event)

        try:
            handlers = {"read_plan": read_plan, "read_artifact": read_artifact, "write_prompt": preview_prompt,
                        **{tool: lambda command, name=tool: propose(command, name) for tool in director_policy.TOOL_ACTIONS}}
            director_dialogue.run_dialogue(client, offer["message"], snapshot, offer["history"],
                                           handlers, publish, mode=mode, check=check)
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
            target = proposal.workflow["target"]
            followup = (f"运行 {target}" + (" 下游" if proposal.workflow["downstream"] else "")) if target else "运行全图"
            task = {"proposalId": body["id"], "planHash": plan["hash"], "followup": followup, "steps": [
                {"id": node_id, "title": nodes[node_id]["title"], "artifact": nodes[node_id]["artifact"]}
                for node_id in proposal.steps
            ]}
            status, result = self._dispatch("POST", "/v1/engine-workflow", proposal.workflow, director_task=task)
            return (status, {**change, **result}) if status == 202 else (status, result)
        if change["op"] in {"pause", "resume", "cancel"}:
            context = body["context"]
            existing = self._runs.get(change["runId"])
            plan = build_engine_plan(context["request"])
            if not existing or not self._canvas_runs(context, plan, [existing]):
                raise ValueError("任务不属于当前画布，请在原画布继续操作。")
            status, result = self._dispatch("POST", f"/v1/engine-workflow/{change['runId']}/{change['op']}", {})
            return (status, {**change, **result}) if status == 200 else (status, result)
        return 200, change

    def task(self, run_id: str) -> dict | None:
        run = self._runs.get(run_id)
        if not run or not run.director_task:
            return None
        control = self._controls.get(run.run_id)
        state = control[1]["state"] if control else None
        if state == "paused" and (not control[1].get("pauseEffective") or run.active_node_ids):
            state = "pausing"
        return task_snapshot(run, state)
