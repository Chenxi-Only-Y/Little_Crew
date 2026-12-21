"""Apply approved changes and dispatch scheduled work."""
from __future__ import annotations

from copy import deepcopy
from time import sleep
from typing import Any
from typing import Mapping
from little_crew.runtime import director_batch
from little_crew.runtime.director_task import task_snapshot
from little_crew.runtime.engine_canvas import default_products
from little_crew.runtime.engine_canvas import PRODUCTS
from little_crew.runtime.engine_canvas import STORYBOARD_DEFAULT_EXTRAS
from little_crew.runtime.engine_canvas import _ports
from little_crew.runtime.engine_canvas import build_engine_plan
from little_crew.runtime.engine_canvas import digest
from little_crew.runtime.director_proposal import (
    Proposal,
    _GATES,
    _RUN_ACTIONS,
)


class Execution:
    def apply(self, body: Mapping[str, Any], *, prepared: Proposal | None = None,
              manual_confirmation: bool = True) -> tuple[int, Any]:
        proposal = self.confirm(body, prepared=prepared, manual_confirmation=manual_confirmation)
        change = proposal.change
        if "scriptUpload" in change:
            from little_crew.runtime import director_script_import
            return director_script_import.apply(self,body["context"],change,manual_confirmation)
        if proposal.workflow is not None:
            plan = build_engine_plan(proposal.workflow["plan"])
            nodes = {node["id"]: node for node in plan["nodes"]}
            if "selectedNodeIds" in body and (not isinstance(body["selectedNodeIds"], list)
                    or not body["selectedNodeIds"] or not all(isinstance(k, str) and k for k in body["selectedNodeIds"])):
                raise ValueError("请明确选择要运行的节点，未提交任务。")
            selected = [str(item) for item in (body.get("selectedNodeIds") or ()) if item]
            if proposal.workflow.get("repairFinding") and "selectedNodeIds" in body and selected != [proposal.workflow["target"]]:
                raise ValueError("视觉返工只能确认原定的一个节点。")
            if selected and change["op"] in _RUN_ACTIONS:
                chosen = [key for key in dict.fromkeys(selected) if key in nodes]
                if len(chosen) != len(set(selected)) or set(chosen).difference(proposal.steps):
                    raise ValueError("运行节点已超出提案确认范围，请重新预览。")
                task = {"proposalId": body["id"], "planHash": plan["hash"],
                        "followup": f"运行 {len(chosen)} 个节点",
                        "steps": [{"id": key, "title": nodes[key]["title"], "artifact": nodes[key]["artifact"]}
                                  for key in chosen]}
                workflow = {**proposal.workflow, "confirmModelUse": True}
                # Checking all nodes of a single proposal must not turn it into a batch
                # or change a read-only upstream into an unconfirmed generation.
                if (not workflow.get("target") or workflow.get("downstream") or workflow.get("onlyTargets")
                        or set(chosen) != set(proposal.steps)):
                    workflow["onlyTargets"] = chosen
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
        if change.get("episodePlans"):
            if body.get("selectedNodeIds") or digest(change["episodePlans"]) != change["seriesPlanHash"]:
                raise ValueError("分集计划必须整体核对后应用。")
            return 200, change
        if change.get("op") in {"batch", "remove"} and not proposal.supports_selection:
            # Legacy clients send affected IDs for atomic edits. These are never the
            # full list of nodes to keep on the canvas.
            ids = body.get("selectedNodeIds")
            expected = change.get("targets") if change["op"] == "remove" else proposal.steps
            if "selectedNodeIds" in body and (not expected or not isinstance(ids, list)
                    or not all(isinstance(k, str) for k in ids) or set(ids) != set(expected)):
                raise ValueError("这组变更需要整体确认。若只想修改部分节点，请重新提出。")
            return 200, change
        if (body.get("selectedNodeIds") is not None and proposal.supports_selection
                and isinstance(change.get("request"), dict)):
            ids = body["selectedNodeIds"]
            if not isinstance(ids, list) or not all(isinstance(k, str) and k for k in ids):
                raise ValueError("请选择提案中的节点。")
            staged_plan = build_engine_plan(change["request"])
            staged_nodes = {node["id"]: node for node in staged_plan["nodes"]}
            chosen = list(dict.fromkeys(ids))
            if set(chosen) - staged_nodes.keys():
                raise ValueError("所选节点不在当前提案中，请刷新后再确认。")
            if not chosen:
                raise ValueError("请至少保留一个节点。")
            if change.get("sketchIds"):
                return 200, director_batch.select_sketches(change, chosen, staged_plan)
            kept = set(chosen) | set(change.get("preserveIds", []))
            prerequisites = director_batch.selection_inputs(staged_plan)
            while True:
                added = {
                    src for target in kept for src in prerequisites.get(target, ()) if src in staged_nodes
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
                if staged_plan.get("awaitingStoryboard") and "shot.list" in dropped_artifacts:
                    # Removing the storyboard ends deferred expansion. Keep only
                    # confirmed products and prerequisites, including after roster updates.
                    dropped_artifacts.update(PRODUCTS.keys() - kept_artifacts)
                    if "shot.voice" in dropped_artifacts and filtered_request.get("voice"):
                        filtered_request["voice"] = False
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
                        *sorted(default_products()), *STORYBOARD_DEFAULT_EXTRAS,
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
        state = None
        if control:
            condition, flags = control
            with condition:
                state = flags["state"]
                if state == "paused" and not flags.get("pauseEffective"):
                    state = "pausing"
        snapshot = task_snapshot(run, state)
        if snapshot.get("checkOriginal"):
            from little_crew.runtime.run_registry import latest_retrievals

            runs = self._runs.all()
            followup = next((r for r in runs if (r.recovery or {}).get("fromRunId") == run_id), None)
            recovered = run.recovered_versions(latest_retrievals(runs))
            diagnosis = snapshot.get("diagnosis", {})
            if followup:
                snapshot["continuedBy"] = followup.run_id
            if diagnosis.get("kind") == "check_original":
                if followup:
                    diagnosis["headline"] = "已开始续跑，原任务保留中断记录。请查看续跑任务的最新进度。"
                elif recovered:
                    left = len(run.unsettled_jobs() - recovered.keys())
                    tip = f"仍有 {left} 项待核对。" if left else "请到任务中心核对后续跑或采用节点版本。"
                    diagnosis["headline"] = f"已取回 {len(recovered)} 项产物。{tip}"
        return snapshot
