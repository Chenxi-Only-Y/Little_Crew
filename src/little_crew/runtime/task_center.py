"""Global task summaries and read-only retrieval of accepted provider jobs."""

from __future__ import annotations

import threading

from little_crew.runtime import comfy_plugin, media_history, model_gateway, process_runner, video_h3_jobs
from little_crew.runtime.director_policy import redact
from little_crew.runtime.run_registry import Run, RunRegistry, RunState, WorkdirBusy, latest_retrievals
from little_crew.runtime.video import find_ffmpeg
from little_crew.runtime.workflow_control import WorkflowControl


def _summary(run: Run, controls, latest: dict, resumed: set, index=None) -> dict:
    context = run.context
    result = run.result or {}
    records = result.get("nodes")
    nodes = {k: v for k, v in records.items() if isinstance(v, dict)} if isinstance(records, dict) else {}
    titles = context.get("titles", {})
    scope = (run.recovery or {}).get("scope", {})
    target = scope.get("target")
    terminal = run.state in RunState.TERMINAL
    row = {
        "runId": run.run_id, "kind": run.kind, "state": run.state, "stage": run.stage,
        "createdAt": run.created_at, "finishedAt": run.finished_at, "error": run.error[:400],
        "seriesKey": context.get("seriesKey"), "boardId": context.get("boardId"),
        "episodeId": context.get("episodeId") or result.get("episodeId"),
        "title": titles.get(target) or context.get("title") or result.get("title"),
        "director": bool(run.director_task), "sourceRunId": context.get("sourceRunId"),
        "active": [titles.get(key, key) for key in run.active_node_ids] if not terminal else [],
        "ready": sum(item.get("status") == "ready" for item in nodes.values()),
        "total": context.get("total"), "jobs": [],
        "models": list(dict.fromkeys(m for models in context.get("models", {}).values() for m in models)),
        "failures": [{"nodeId": key, "title": titles.get(key, key), "reason": str(item.get("error") or "")[:300]}
                     for key, item in nodes.items() if item.get("status") in {"failed", "blocked"}],
        "canControl": False,
    }
    recovered = run.recovered_versions(latest)
    if run.kind == "engine-workflow" and context.get("schedule"):
        from little_crew.runtime.episode_progress import describe
        progress = describe(run, index or {}, recovered)
        row["production"] = progress
        roots = set(progress["roots"])
        row["failures"].sort(key=lambda entry: entry["nodeId"] not in roots)
    row["failures"] = row["failures"][:8]
    if recovered:
        row["retrievedCount"] = len(recovered)
    if (run.kind == "engine-workflow" and run.state in (RunState.INTERRUPTED, RunState.FAILED)
            and run.run_id not in resumed and run.recovery and not scope.get("repairFrom")
            and not scope.get("repairBatch") and not (run.unsettled_jobs() - recovered.keys()) and context.get("planHash")):
        row["recovery"] = {"planHash": context["planHash"], "scope": scope}
        if (run.recovery or {}).get("inFlight"):
            row["recovery"]["inFlight"] = run.recovery["inFlight"]
    costs = [item.get("costCny") for item in nodes.values()]
    if (run.state == RunState.SUCCEEDED and costs and len(costs) == context.get("total")
            and all(type(cost) in (float, int) for cost in costs)):
        row["costCny"] = round(sum(costs), 6)
    if not terminal:
        if run.kind == "episode" and run.workdir:
            from little_crew.runtime.progress import cancel_requested, pause_effective, pause_requested
            row.update(canControl=True, paused=pause_effective(run.workdir), pauseRequested=pause_requested(run.workdir),
                       cancelRequested=cancel_requested(run.workdir))
        elif run.run_id in controls.controls:
            row.update(canControl=True, **controls.pause_status(run.run_id))
    for key, receipt in run.receipts.items():
        followup = latest.get((run.run_id, key))
        job = {field: receipt.get(field) for field in ("channel", "model", "taskId", "phase", "media")}
        if receipt.get("adapter") == comfy_plugin.PROTOCOL:
            job["mediaKind"] = "image"
        job.update(nodeId=key, title=titles.get(key, key), canRetrieve=(
            nodes.get(key, {}).get("status") != "ready" and
            run.kind == "engine-workflow" and terminal and model_gateway.can_retrieve(receipt)
            and (not followup or followup.state in (RunState.INTERRUPTED, RunState.FAILED, RunState.UNKNOWN)
                 and followup.receipts.get(key, {}).get("phase") != "rejected")))
        job["versionSaved"] = bool(nodes.get(key, {}).get("mediaRevision"))
        if (terminal and run.kind == "engine-workflow" and receipt.get("adapter") == video_h3_jobs.PROTOCOL
                and receipt.get("phase") == "unverified" and receipt.get("pending")
                and not receipt.get("taskId") and key in run.unsettled_jobs()):
            job["canResolveH3"] = True
        if followup:
            job["retrieval"] = followup.state
            if followup.state == RunState.SUCCEEDED:
                job["media"] = (followup.result or {}).get("media")
                job["versionSaved"] = bool((followup.result or {}).get("versionSaved"))
        row["jobs"].append(job)
    if run.kind == "media-retrieval":
        row["versionSaved"] = bool(result.get("versionSaved"))
    return redact(row)


class TaskCenter:
    def __init__(self, runs: RunRegistry, workflows) -> None:
        self.runs = runs
        self.workflows = workflows
        self._lock = threading.Lock()

    def list_tasks(self, params, *, focus: str | None = None) -> tuple[int, dict]:
        limit, offset, group = params.get("limit", 30), params.get("offset", 0), params.get("group", 0)
        if (any(type(x) is not int for x in (limit, offset, group))
                or not 1 <= limit <= 100 or offset < 0 or group not in (0, 1, 2)):
            return 400, {"error": "任务筛选参数无效"}
        runs = self.runs.all()
        latest = latest_retrievals(runs)
        index = {r.run_id: r for r in runs}
        resumed = {r.recovery["fromRunId"] for r in runs if r.recovery and "fromRunId" in r.recovery}
        active, history = [], []
        for run in runs:
            (history if run.state in RunState.TERMINAL else active).append(run)
        selected = active if group == 1 else [r for r in history if r.state != RunState.SUCCEEDED] if group == 2 else active + history
        if focus is not None:
            selected = [run for run in selected if run.run_id == focus]
        end = offset + limit
        from little_crew.runtime.episode_progress import board_costs
        visible = selected[offset:end]
        ledger = board_costs(runs, visible)
        rows = []
        for run in visible:
            row = _summary(run, self.workflows, latest, resumed, index)
            if run.workflow_board in ledger and "production" in row:
                row["production"]["episodeCosts"] = ledger[run.workflow_board]
            rows.append(row)
        return 200, {"running": len(active), "nextOffset": end if end < len(selected) else None,
                     "tasks": rows}

    def retrieve(self, source_id: str, body) -> tuple[int, dict]:
        if set(body) != {"nodeId"} or not isinstance(body["nodeId"], str):
            return 400, {"error": "请选择原任务中的媒体节点"}
        key = body["nodeId"]
        with self._lock:
            source = self.runs.get(source_id)
            if not source or source.kind != "engine-workflow" or key not in source.receipts:
                return 404, {"error": "原任务没有可用的回执"}
            receipt = source.receipts[key]
            if (source.result or {}).get("nodes", {}).get(key, {}).get("status") == "ready":
                raise ValueError("原产物已保存，请直接查看节点。")
            if source.state not in RunState.TERMINAL or not model_gateway.can_retrieve(receipt):
                return 409, {"error": "原任务仍在执行或没有可取回的媒体"}
            for previous in self.runs.all():
                if (previous.kind == "media-retrieval" and previous.context.get("sourceRunId") == source_id
                        and previous.context.get("nodeId") == key):
                    if previous.state in (RunState.PENDING, RunState.RUNNING, RunState.SUCCEEDED):
                        return 200, {"runId": previous.run_id, "state": previous.state}
                    if previous.receipts.get(key, {}).get("phase") == "rejected":
                        return 409, {"error": "原任务已失败或过期"}
                    break
            context = {k: source.context.get(k) for k in ("seriesKey", "boardId", "episodeId")}
            title = source.context.get("titles", {}).get(key, key)
            context.update(title=title, titles={key: title}, sourceRunId=source_id, nodeId=key)
            run = self.runs.create("media-retrieval", workflow_board=source.workflow_board, context=context)
            condition = threading.Condition()
            control = {"state": "running"}
            self.workflows.controls[run.run_id] = condition, control
            gate = WorkflowControl(run, condition, control)

            def execute(active: Run) -> dict:
                active.active_node_ids = (key,)
                active.emit("取回原图" if receipt.get("adapter") == comfy_plugin.PROTOCOL else "取回原视频")
                try:
                    with process_runner.cancellation(lambda: control["state"] == "cancelled"), model_gateway.job_scope(
                        key, lambda node, job: self.runs.record_receipt(active, node, job), gate.boundary
                    ):
                        return self._fetch(active, source, key, receipt)
                except process_runner.ProcessCancelled:
                    return {"ok": False, "interrupted": True, "reason": "已停止本地取回，原任务仍可查询"}
                finally:
                    self.workflows.controls.pop(active.run_id, None)

            try:
                self.runs.start(run, execute)
            except RuntimeError:
                self.workflows.controls.pop(run.run_id, None)
                raise
            return 202, {"runId": run.run_id, "state": run.state}

    def _fetch(self, run: Run, source: Run, key: str, receipt: dict) -> dict:
        image = receipt.get("adapter") == comfy_plugin.PROTOCOL
        ffmpeg = "" if image else find_ffmpeg()
        if not image and not ffmpeg:
            raise ValueError("取回需要本地 FFmpeg")
        root = self.workflows.resolve_out(self.workflows.out_root() / "_workflow_media")
        root.mkdir(parents=True, exist_ok=True)
        media = model_gateway.retrieve(receipt, root, ffmpeg)
        result = {"media": media, "versionSaved": False}
        if source.workflow_board:
            # Keep the original failed run intact. Adoption still goes through normal canvas validation.
            node = {"id": key, "output": "shot.image" if image else "shot.video",
                    "shotIdentity": source.context.get("shots", {}).get(key)}
            record = {"status": "ready", "type": node["output"], "costCny": 0 if image else None,
                      "value": {**receipt.get("frame", {}), "image": media} if image else {
                          **receipt["identity"], "video": media, "seconds": receipt["seconds"], "fps": receipt["fps"]},
                      "evidence": {"provider": receipt["channel"], "model": receipt["model"],
                                   "sourceRunId": source.run_id, "taskId": receipt["taskId"],
                                   **{k: receipt[k] for k in ("requestHash", "workflow") if receipt.get(k)}}}
            if not image:
                from little_crew.runtime import motion_timeline
                record["value"] = motion_timeline.refresh(root, ffmpeg, record["value"])
            try:
                cache = self.workflows.resolve_out(self.workflows.out_root() / "_engine_cache")
                result["mediaRevision"] = media_history.save(cache, root, source.workflow_board, node, record, run.run_id)
                result["versionSaved"] = True
            except (OSError, ValueError):
                result["warning"] = "已取回媒体，请从任务中心下载，未写入节点历史版本"
        return result

    def route(self, method: str, parts: list[str], body) -> tuple[int, dict]:
        if method == "GET" and len(parts) in (2, 3):
            return self.list_tasks(body, focus=parts[2] if len(parts) == 3 else None)
        if method == "POST" and len(parts) == 4:
            run_id, action = parts[2:]
            if action == "retrieve":
                return self.retrieve(run_id, body)
            if action == "resolve-h3":
                key = body.get("nodeId")
                if not isinstance(key, str) or body.get("confirmedUnaccepted") is not True:
                    return 400, {"error": "请先核对本机 H3 确实未接单。"}
                root = self.workflows.resolve_out(self.workflows.out_root() / "_workflow_media")
                try:
                    self.runs.resolve_local_submission(run_id, key, root)
                except (OSError, ValueError):
                    return 409, {"error": "任务状态已变化或回执仍在使用，未重新提交。"}
                return 200, {"resolved": True}
            if not body and action in {"pause", "resume", "cancel"}:
                run = self.runs.get(run_id)
                if not run or run.state in RunState.TERMINAL:
                    return 409, {"error": "此任务已结束或不存在"}
                if run.kind == "episode":
                    try:
                        return 200, self.runs.control_episode(run_id, action)
                    except WorkdirBusy as exc:
                        return 409, {"error": str(exc)}
                return self.workflows.control(run_id, action)
        return 404, {"error": "未知任务操作"}
