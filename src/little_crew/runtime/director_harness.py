"""Connect director decisions to validated workbench proposals and production tools."""

from __future__ import annotations

from little_crew.agent.production_limits import MAX_DIRECTOR_MESSAGE

import json
import re
from copy import deepcopy
from itertools import islice
from pathlib import Path
from threading import Lock
from time import monotonic
from time import time
from typing import Any
from typing import Mapping
from uuid import uuid4
from little_crew.agent.workbench_director import decide
from little_crew.agent.workbench_director import production_brief
from little_crew.runtime import crew_lineage
from little_crew.runtime import director_batch
from little_crew.runtime import director_policy
from little_crew.runtime.director_brief import production_plan
from little_crew.runtime.director_capabilities import frame_choices
from little_crew.runtime.director_conversation import clarification
from little_crew.runtime.engine_canvas import DEFAULT_PRODUCTS
from little_crew.runtime.engine_canvas import default_products
from little_crew.runtime.engine_canvas import PRODUCTS
from little_crew.runtime.engine_canvas import STORYBOARD_CAPACITY
from little_crew.runtime.engine_canvas import build_engine_plan
from little_crew.runtime.engine_canvas import digest
from little_crew.runtime.engine_canvas import engine_workflow
from little_crew.runtime.engine_canvas import node_creator
from little_crew.runtime.director_proposal import (
    DirectorBlocked,
    Proposal,
    _CONTROL_ACTIONS,
    _GATES,
    _MANAGED_FIELDS,
    _NEW_EPISODE_RE,
    _PLAN_FIELDS,
    _RUN_ACTIONS,
    _check_director_access,
    _context_digest,
    _delete,
    _diff,
    _has_uploaded_script,
    _is_empty_canvas,
    _looks_like_inline_script,
    _patch_edit,
    _wants_new_episode,
)
from little_crew.runtime.director_tools import (
    ToolLoop,
)
from little_crew.runtime.director_execution import (
    Execution,
)
from little_crew.runtime.director_observation import (
    CanvasObservation,
)

class DirectorHarness(CanvasObservation, ToolLoop, Execution):
    """Conversation proposals are one-use and tied to a workbench snapshot."""

    def __init__(self, audit_path: Path, runs, series_dir, dispatch, controls, *, quality_cache=None,
                 probe_service=None, media_root=None) -> None:
        self._quality_cache = quality_cache
        self._probe_service = probe_service
        self._media_root = media_root
        self._pending: dict[str, Proposal] = {}
        self._lock = Lock()
        self._audit_path = audit_path
        self._runs = runs
        self._series_dir = series_dir
        self._dispatch = dispatch
        self._controls = controls

    def _execution_snapshot(self, context, workflow, steps):
        plan = build_engine_plan(context["request"])
        scope = crew_lineage.dependencies(workflow, steps)
        runs = self._canvas_runs(context, plan)
        for run, _ in runs:
            if run.state not in ("pending", "running"):
                continue
            locks = (getattr(run, "context", None) or {}).get("nodeScope")
            if (not locks or scope.intersection(locks["writes"])
                    or set(steps).intersection(locks["reads"])):
                raise DirectorBlocked("本次运行与进行中的任务共用待改写节点，请等该任务结束再调度。")
        return crew_lineage.snapshot(scope, self._node_records(context, plan, runs))

    def _register(self, context: dict, change: dict, workflow: dict | None = None, steps: list[str] | None = None) -> str:
        token = uuid4().hex
        now = monotonic()
        stamp = self._execution_snapshot(context, workflow, steps) if workflow and steps and change["op"] in _RUN_ACTIONS else None
        with self._lock:
            self._pending = {key: value for key, value in self._pending.items() if value.expires > now}
            if len(self._pending) >= 128:
                raise ValueError("待确认计划太多，请稍后再试。")
            self._pending[token] = Proposal(_context_digest(context), now + 900, change, workflow, tuple(steps or ()), stamp)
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
        request, plan, edits, title, reply = production_plan(brief, episode, editing_backend=context.get("editingBackend"))
        upstream = director_batch.selection_inputs(plan)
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
                         *[{"label": "编剧与分镜文本模型", "after": model}
                           for model in dict.fromkeys(e["model"] for e in edits.values() if "model" in e)],
                         *frame_choices(request.get("frameDefaults", {}))],
                "cost": {"status": "plan-only", "estimatedCny": 0},
                "risks": ["本次只创建单集与工作流。云端生成费用在运行前确认，交付由用户批准。"],
                "affected": [{
                    "id": node["id"], "title": node["title"], "agent": node_creator(node),
                    "requires": [src for src in upstream.get(node["id"], []) if src in plan_ids],
                    "defaultSelected": True,
                } for node in plan["nodes"]]}

    def _propose_current_episode_production(self, brief: dict, context: dict, current_plan_hash: str) -> dict:
        if not brief["theme"] and not brief["format"].startswith("公益"):
            return {**clarification(f"这支 {brief['seconds']} 秒{brief['format']}想讲什么主题？给我一个关键词或一句梗概，我就能直接在当前单集安排编排。",
                                    {"kind": "theme"}), "brief": brief}
        episode = (context.get("request") or {}).get("episodeId") or "E01"
        request, plan, edits, title, reply = production_plan(brief, episode, editing_backend=context.get("editingBackend"))
        upstream = director_batch.selection_inputs(plan)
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
                         *[{"label": "编剧与分镜文本模型", "after": model}
                           for model in dict.fromkeys(e["model"] for e in edits.values() if "model" in e)],
                         *frame_choices(request.get("frameDefaults", {}))],
                "cost": {"status": "plan-only", "estimatedCny": 0},
                "risks": ["将应用到当前单集画布；云端生成费用在运行前确认，交付由用户批准。"],
                "affected": [{
                    "id": node["id"], "title": node["title"], "agent": node_creator(node),
                    "requires": [src for src in upstream.get(node["id"], []) if src in plan_ids],
                    "defaultSelected": True,
                } for node in plan["nodes"]]}

    def _offer_model(self, context: dict, plan_hash: str, *, model: str, message: str, history: str,
                     provider_hash: str, brief: object, effort: str, references: list[dict], mode: str,
                     local_hint: str, workflow_version: int = 1, followup: dict | None = None, profile=None) -> str:
        profile = profile or director_policy.PROFILES[mode]
        return self._register(context, {"op": "model-dialogue", "planHash": plan_hash, "model": model,
                                        "message": message, "history": history, "providerHash": provider_hash,
                                        "brief": brief, "reasoningEffort": effort, "attachments": references, "directorMode": mode,
                                        "localHint": local_hint, "workflowVersion": workflow_version,
                                        **({"followup": followup} if followup else {}),
                                        "maxRounds": profile.rounds, "maxOutputTokens": profile.output_tokens, "maxInputTokens": profile.input_tokens,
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
        if (not _wants_new_episode(text) and re.search(r"(?:扩建|补齐|补全|扩展).{0,12}(?:当前集|这一集|本集|一集)?工作流", text)):
            requested = [artifact for artifact, item in PRODUCTS.items() if item["title"] in text]
            if len(requested) == 1:
                return {"op": "add", "artifact": requested[0]}
            return {"op": "clarify", "reply": "我会在当前集补齐工作流。你想增加哪个产物？例如镜头表、场景参考图或角色参考图。"}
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

    def propose_visual_repair(self, context, pointer, *, restricted_targets=None):
        if not isinstance(pointer, dict) or not isinstance(pointer.get("nodeId"), str):
            raise ValueError("请指定返工节点和抽检意见。")
        return self.propose({"message": "根据抽检意见修正单个节点", "context": context},
                            restricted_targets=restricted_targets, from_model=True,
                            allowed_actions=director_policy.TOOL_ACTIONS["rerun"], tool="rerun",
                            change_action={"op": "rework", "scope": "node", "target": pointer["nodeId"],
                                           "visualRepair": pointer})

    def propose(self, body: Mapping[str, Any], *, prompt_edit: tuple[str, str] | None = None,
                node_references: Mapping[str, str] | None = None, restricted_targets: set[str] | None = None,
                allowed_actions: frozenset[str] | None = None, from_model: bool = False,
                tool: str | None = None, change_action: Mapping[str, Any] | None = None,
                local_only: bool = False) -> dict:
        message, context = body.get("message"), body.get("context")
        if not isinstance(message, str) or not 0 < len(message.strip()) <= MAX_DIRECTOR_MESSAGE or not isinstance(context, dict):
            raise ValueError("请输入调度要求。")
        if not isinstance(context.get("request"), dict) or not isinstance(context.get("edits"), dict):
            raise ValueError("工作台上下文无效。")
        request = deepcopy(context["request"])
        before = build_engine_plan(request)
        by_id = {node["id"]: node for node in before["nodes"]}
        # Execution checks the actual read/write scope once the plan has been compiled.
        if prompt_edit is not None or (change_action is not None
                                       and change_action.get("op") not in _CONTROL_ACTIONS | _RUN_ACTIONS):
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
                    raise DirectorBlocked("当前模式或工具无权提出制作计划。请切换到编排。")
                proposed = (self._propose_current_episode_production(brief, context, before["hash"])
                            if use_current else self._propose_production(brief, context, before["hash"]))
                result = {**proposed, "observation": observation}
                return result
            else:
                action = decide(message, before["nodes"], decision_context, PRODUCTS, references=node_references)
        from little_crew.runtime.editor_backend import require_action
        require_action(action, context.get("editingBackend"))
        op, target_id = action["op"], action.get("target")
        if allowed_actions is not None and op not in allowed_actions:
            if op in director_policy.READ_ACTIONS:
                return clarification("这是查看请求，没有产生需要确认的变更。请使用查询工具。", {"kind": "direction"})
            raise DirectorBlocked("当前模式或工具无权提出这项操作。请使用获准的工具。")
        visual = action.get("visualRepair") if op == "rework" else None
        if (op in ("previs", "render-previs") or (op == "add" and action.get("artifact") == "previs.layouts")
                or (op == "plan" and isinstance(action.get("products"), list) and "previs.layouts" in action["products"])):
            from little_crew.agent.blender_plugin import require_enabled
            require_enabled()
        run_targets = [str(key) for key in (action.get("targets") or ()) if key]
        if op in _RUN_ACTIONS and run_targets:
            if any(key not in by_id for key in run_targets):
                raise ValueError("要运行的节点不在当前画布上。")
            if target_id and target_id not in run_targets:
                raise ValueError("起始节点与指定的运行范围不一致，请重新选择。")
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
            director_batch.validate_character_refs(self, context, {"seriesAssetId": asset_id})
            shots = [node for node in before["nodes"]
                     if node["artifact"] == "shot.image"
                     and names & {str(value) for value in (node.get("shotIdentity") or {}).get("characters", [])}]
            targets = [*anchors, *shots]
            if not asset_id or not targets:
                raise ValueError(f"画布上没有可绑定「{label or sheet or '该角色'}」的角色参考图或镜头节点。")
            if restricted_targets and any(n["id"] not in restricted_targets for n in targets):
                raise ValueError("批量绑定超出了本次指定的节点范围。")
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
            defaults = DEFAULT_PRODUCTS - {"shot.image"} if request.get("videoInput") == "text" else DEFAULT_PRODUCTS
            products = sorted({*(request.get("products") or defaults), "shot.video", "episode.master", *_GATES})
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
            if op in _RUN_ACTIONS:
                targets.extend(action.get("targets") or [])
            if any(key not in restricted_targets for key in targets):
                raise ValueError("模型提出的操作超出本消息引用的节点，请重新指定目标。")
        if op == "clarify":
            if action.get("reply"):
                answer = clarification(action["reply"], action.get("awaiting") or {"kind": "target", "topic": digest(message)})
                if message.strip() in {"?", "？"} or action.get("localOnly"):
                    answer["localOnly"] = True
                return answer
            return {"kind": "clarification", "modelSuggested": True,
                    "reply": "我没能从这句话里识别出具体操作。可以直接说：加「镜头表」节点、删除某个节点、"
                             "连接 A → B、运行某个节点，或先用 @ 选中节点再说要改什么。",
                    "awaiting": {"kind": "direction"}}
        target = by_id.get(target_id)
        if change_action is None and op in _RUN_ACTIONS | {"inspect", "compare", "remove"}:
            shot_ref = re.search(r"第\s*(\d+)\s*镜", message.partition("：")[0])
            if shot_ref:
                shot_number = int(shot_ref[1])
                if not 1 <= shot_number <= before["shotCount"]:
                    return clarification("当前计划没有这个镜号，请确认镜头编号。", {"kind": "target", "topic": digest(message)})
                if op not in {"inspect", "compare"} and (not target or target["params"].get("shotNumber") != shot_number):
                    return clarification("请指定这个镜头要处理的产物，例如首帧或镜头视频。", {"kind": "target", "topic": digest(message)})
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
                    selected = [*sorted(default_products()), *(["shot.voice"] if request.get("voice") else [])]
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
            elif visual:
                from little_crew.runtime import director_visual_repair

                finding, issue, attempt = director_visual_repair.resolve(self, context, before, visual)
                base = edits.get(target_id, {}).get("prompt", target["params"].get("prompt"))
                _patch_edit(edits, target, {"prompt": director_visual_repair.prompt(base, finding, issue)})
            elif value := action.get("note"):
                prior = edits.get(target_id, {}).get("sourceText", "")
                _patch_edit(edits, target, {"sourceText": "\n".join(filter(None, [prior, f"本次返工：{value}"]))})
        control_id = context.get("runId")
        if op in _CONTROL_ACTIONS:
            active_runs = [run.run_id for run, _ in self._canvas_runs(context, before) if run.state in {"pending", "running"}]
            if not control_id:
                if len(active_runs) != 1:
                    raise ValueError("请指定要控制的引擎任务。" if active_runs else "当前没有可控制的引擎任务。")
                control_id = active_runs[0]
            if change_action is not None and control_id not in active_runs:
                raise ValueError("当前画布没有这项活动任务，请重新查询运行状态。")
        after = build_engine_plan(request)
        after_ids = {node["id"] for node in after["nodes"]}
        delivery_gates = [node for node in before["nodes"]
                          if node["artifact"] in _GATES and node["id"] not in after_ids]
        if delivery_gates:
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
        if op == "remove":
            change["targets"] = remove_ids
        if ensure_chain:
            change["planRepair"] = True
        affected = []
        if op in _RUN_ACTIONS or op == "edit":
            scope = action.get("scope")
            # A one-off derivative should consume the current source, never silently regenerate it.
            inputs = by_id.get(target_id, {}).get("inputs", [])
            reuse_ready = (op == "run" and scope == "node" and len(run_targets) <= 1
                           and by_id.get(target_id, {}).get("freeCreation") and inputs
                           and all(observation["nodes"].get(key, {}).get("status") == "ready"
                                   and not observation["nodes"][key].get("previousPlan") for key in inputs))
            workflow = {"plan": request, "confirmedHash": after["hash"], "edits": edits, "target": target_id,
                        "downstream": scope == "downstream",
                        # 运行单个节点默认补齐上游（与工作台「补齐上游并运行」一致）；
                        # 编辑/重跑/返工尽量复用已有上游，不重复生成。
                        "reuseInputs": op in {"edit", "retry", "rework"} or scope == "reuse" or bool(reuse_ready),
                        "force": op in {"retry", "rework"}, "seriesKey": context.get("seriesKey"),
                        "boardId": context.get("boardId"),
                        "continuityEdits": context.get("continuityEdits", {}),
                        "previsEdits": context.get("previsEdits", {})}
            if "editingBackend" in context:
                from little_crew.runtime import editor_backend
                workflow["skipEditing"] = not editor_backend.enabled(context["editingBackend"])
            review: dict = {}
            _, validated = engine_workflow({**workflow, "confirmModelUse": True}, preview=review)
            if visual:
                effective = next(n for n in validated["nodes"] if n["id"] == target_id)
                if effective["output"] == "shot.video" and not str(effective["params"].get("videoModel", "")).startswith("registry-video:"):
                    raise ValueError("请在视频节点选择支持返工的云端视频模型。")
                if (not effective.get("visionModel") or effective["visionModel"] != finding.get("model")
                        or finding["report"] == "consistencyReview" and not effective.get("checkConsistency")):
                    raise ValueError("请沿用原抽检模型并启用对应检查，再提出返工。")
                workflow.update(repairFrom=visual["revision"], confirmQualityRepair=True,
                                repairFinding={k: visual[k] for k in ("report", "index")})
                summary = (f"合并 {finding['count']} 条意见，生成一次并复核" if finding["index"] == "all"
                           else f"{finding['sample']} · {issue['problem']}")
                rows.insert(0, {"label": f"返工 {attempt}/2", "nodeId": target_id,
                                "after": f"{target['title']} · {finding['model']} · {summary}"})
                risks.append("仅重生成当前节点，复用上游并保留原版本。生成后复核抽检结果，画面其他部分也可能变化。")
            if op == "edit":
                workflow = None
            else:
                if op in _RUN_ACTIONS and len(run_targets) > 1:
                    workflow["onlyTargets"] = list(run_targets)
                    if not any(by_id.get(k, {}).get("artifact") == "shot.list" for k in run_targets):
                        from little_crew.runtime.frame_direction import check_batch
                        check_batch(validated, set(run_targets), self._node_records(context, before))
                    affected = []
                    for key in run_targets:
                        probe: dict = {}
                        engine_workflow({**workflow, "confirmModelUse": True, "target": key}, preview=probe)
                        if probe.get("metered"):
                            review["metered"] = True
                        affected.extend(probe["scope"])
                    affected = list(dict.fromkeys(affected))
                else:
                    affected = review["scope"]
                if visual:
                    affected = [target_id]
                if any(n.get("visionModel") and n["id"] in affected for n in validated["nodes"]):
                    risks.append("视觉抽检超时、临时断网或空回复时最多重试一次，连续性报告最多补查一张高清图，可能另计费。")
                    if visual and effective["output"] == "shot.image":
                        risks.append("将向视觉模型发送返工原图对比构图与身份，出图模型支持时同时用原图作参考。")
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
                        _, validated = engine_workflow({**workflow, "confirmModelUse": True}, preview=review)
                        affected = review["scope"]
                        rows.append({"label": "自动补前置", "nodeId": gate_id,
                                     "after": f"{gate_title} → " + "、".join(by_id[key]["title"] for key in missing)})
                        risks.append("已自动补上「合成前检查」节点/连线，再继续运行。")
                    workflow["directorRequireReview"] = True
                    risks.append("成片前必须收到独立的合成前检查通过结果。交付仍由用户批准。")
                if local_only and review.get("metered"):
                    from little_crew.runtime.director_creation import _ask
                    return _ask("本次运行包含需要计费的模型或上游任务。按你的本地要求已停止，未提交生成。")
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
        if op in _RUN_ACTIONS and workflow and request.get("manual"):
            from little_crew.runtime.director_script_import import require_final_source
            require_final_source(validated,affected)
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
        upstream = director_batch.selection_inputs(after, edges=validated["edges"] if workflow else None)
        changed_nodes = {row["nodeId"] for row in rows if row.get("nodeId")}
        selected_run_targets = set(run_targets) | ({target_id} if op in _RUN_ACTIONS and target_id else set())
        affected_items = []
        for key in ordered:
            if key not in affected_set or key not in node_info:
                continue
            affected_items.append({
                "id": key, "title": node_info[key]["title"],
                "agent": node_creator(node_info[key]),
                "requires": [source for source in upstream.get(key, []) if source in affected_set],
                # 默认只勾「直接改动的节点」/运行目标/整图规划；前置节点由前端按 requires 自动带选。
                "defaultSelected": op == "plan" or key in changed_nodes or (op in _RUN_ACTIONS and key in selected_run_targets),
            })
        result = {"kind": "proposal", "id": token, "op": op, "diff": rows, "cost": cost, "risks": risks,
                  "affected": affected_items,
                  "manualRun": "handoff" in change, "observation": observation}
        if (workflow and workflow.get("target") and not workflow.get("downstream")
                and not workflow.get("onlyTargets") and not change.get("planRepair")):
            result["nodeExecution"] = {"target": workflow["target"], "reuseInputs": workflow["reuseInputs"]}
        source = "structured" if change_action is not None else "prompt" if prompt_edit is not None else None
        result["autoApply"] = bool(source and op in {"add", "edit", "link", "unlink", "plan"})
        # 2026-12-06：用户明确说“运行/继续运行/跑白模”时，这本身就是执行指令 ——
        # 确认卡自动提交，不再要求再点一次（避免“为什么还不运行”）。
        result["highRisk"] = bool(visual or op == "remove" or (
            op in _RUN_ACTIONS and (cost["status"] != "local" or change.get("planRepair") or len(run_targets) > 1
                                    or not target_id or action.get("scope") in {"all", "downstream"})))
        result["autoRun"] = bool(not result["highRisk"] and not from_model and op in _RUN_ACTIONS and (
            action.get("autorun") or re.search(r"(?:运行|跑|重跑|执行)", message))
            and not re.search(r"吗|要不要|先别|不要|确认|怎么|什么|为什么", message))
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
            if proposal.input_snapshot and proposal.input_snapshot != self._execution_snapshot(
                    context, proposal.workflow, proposal.steps):
                raise ValueError("执行范围内的产物已变化，请重新预览后再运行。")
            if (workflow := proposal.workflow) and workflow.get("repairFinding"):
                if not manual_confirmation:
                    raise DirectorBlocked("视觉返工必须手动确认。")
                from little_crew.runtime import director_visual_repair

                pointer = {**workflow["repairFinding"], "nodeId": workflow["target"], "revision": workflow["repairFrom"]}
                director_visual_repair.resolve(self, context, build_engine_plan(context["request"]), pointer)
            event = {
                **({"repairFrom": workflow["repairFrom"], "repairFinding": workflow["repairFinding"]}
                   if workflow and workflow.get("repairFinding") else {}),
                "time": time(), "proposalId": key, "scopeHash": proposal.snapshot, "action": proposal.change["op"],
                "node": proposal.change.get("target"), "manualConfirmation": manual_confirmation,
                "planHash": proposal.change.get("planHash"), "nextPlanHash": proposal.change.get("nextPlanHash"),
                "cost": proposal.change.get("cost"), "steps": proposal.steps,
                **({"inputSnapshot": proposal.input_snapshot} if proposal.input_snapshot else {}),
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
