"""Validate, execute and control a canvas workflow through one service."""

from __future__ import annotations

import threading
import uuid
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

from little_crew.runtime.run_registry import Run, RunRegistry, RunState, WorkdirBusy


class EngineWorkflowService:
    def __init__(self, runs: RunRegistry, *, out_root, resolve_out, series_dir, render_image, is_local_host) -> None:
        self.runs = runs
        self.out_root = out_root
        self.resolve_out = resolve_out
        self.series_dir = series_dir
        self.render_image = render_image
        self.is_local_host = is_local_host
        self.controls: dict[str, tuple[threading.Condition, dict[str, Any]]] = {}

    def submit(self, body: Mapping[str, Any], *, director_task: dict | None = None) -> tuple[int, dict]:
        from little_crew.config import breeze_tts_endpoint
        from little_crew.models.concurrency import backend_slot
        from little_crew.models.http_image import select_image_backend
        from little_crew.runtime import series_assets, series_bible, series_characters
        from little_crew.runtime.canvas_models import (
            MEDIA_CHOICES, REGISTRY_IMAGE, REGISTRY_VIDEO, image_model_choices, image_reference_limit, registered_image_backend,
        )
        from little_crew.runtime.engine_canvas import (
            digest, engine_workflow, reconcile_preproduction, reconcile_storyboard, workflow_board_identity,
        )
        from little_crew.runtime.node_workflow import ENGINE_WORKFLOW_LIMITS, _graph, _scope, execute_node_workflow
        from little_crew.runtime.node_workflow_media import media_path, render_references, uploaded_images
        from little_crew.runtime.sudorelay_edits import DEFAULT_EDIT_MODEL, EDIT_MODELS, character_edit_key, edit_image
        from little_crew.runtime import workflow_text_artifacts as text_artifacts

        def require_local(endpoint: str) -> None:
            if endpoint and not self.is_local_host(urlparse(endpoint).hostname or ""):
                raise ValueError("此计划确认的是本地运行，请先配置本机服务连接")

        def canvas_image_backend(selection, role):
            if isinstance(selection, str) and selection.startswith(REGISTRY_IMAGE):
                return registered_image_backend(selection, role)
            backend = select_image_backend(selection)
            if not backend.endpoint and not selection:
                for choice in image_model_choices():
                    if not choice.get("configured"):
                        continue
                    if role and choice.get("roles") and role not in choice["roles"]:
                        continue
                    candidate = registered_image_backend(choice["id"], role)
                    if candidate.api_key_env:
                        return candidate
            require_local(backend.endpoint)
            return backend

        def render_canvas_image(request: dict) -> Path:
            backend = canvas_image_backend(request.get("model"), request.get("role", ""))
            refs = render_references(request)
            if refs and backend.request_model in EDIT_MODELS and urlparse(backend.endpoint).hostname == "api.sudorelay.com":
                from little_crew.compiler.exits import HttpImageCompiler
                from little_crew.ir.image_request import image_request_ir, validate_prop_bindings

                ir = request.get("ir") or image_request_ir({"width": 1536, "height": 1024, **request})
                validate_prop_bindings(ir, refs)
                compiled = HttpImageCompiler().compile(ir, seed=request.get("seed"))
                if not compiled.ok:
                    raise ValueError(f"IR 编译失败：{compiled.error}")
                sources = [media_path(media_root, ref) for ref in refs]
                destination = self.resolve_out(self.out_root() / "_canvas_images" / f"{uuid.uuid4().hex}.png")
                prompt = compiled.params["prompt"]
                if negative := compiled.params["negative_prompt"]:
                    prompt += f"\n避免：{negative}"
                with backend_slot(backend, backend.request_model):
                    report = edit_image(sources, prompt, model=backend.request_model, size=compiled.params["size"],
                                        out_path=destination, api_key=character_edit_key())
                if not report.get("ok"):
                    raise ValueError(f"Sudorelay 多图出图失败：{report['error']}")
                return destination
            with backend_slot(backend, str(backend.request_model or request.get("model") or "")):
                return self.render_image(request, backend=backend)

        try:
            versions: dict[str, str] = {}
            plan, workflow = engine_workflow(body, versions=versions)
            only_targets = [str(item) for item in (body.get("onlyTargets") or ()) if item]
            if only_targets:
                # 多选节点运行：把选中节点及其前置闭包合成**一个工作流**，
                # 一次提交、一个 runId，前端能正常轮询和刷新所有节点。
                by_node = {node["id"]: node for node in workflow["nodes"]}
                if any(target not in by_node for target in only_targets):
                    raise ValueError("要运行的节点不在当前工作流里。")
                incoming, successors, order = _graph(by_node, workflow["edges"])
                wanted: set[str] = set()
                for target in only_targets:
                    wanted.update(_scope({**workflow, "target": target, "downstream": False},
                                         incoming, successors, order))
                workflow["nodes"] = [node for node in workflow["nodes"] if node["id"] in wanted]
                workflow["edges"] = [edge for edge in workflow["edges"]
                                     if edge["from"] in wanted and edge["to"] in wanted]
                workflow.update(target=None, downstream=False, reuseInputs=False)
            media_root = self.resolve_out(self.out_root() / "_workflow_media")
            assets = {}
            series_dir = None
            if body.get("seriesKey") is not None:
                series_dir = self.series_dir({"seriesKey": body["seriesKey"]})
                assets = {asset["id"]: asset for asset in series_characters.list_assets(series_dir, media_root, include_removed=True)}
            if any(key not in assets for node in workflow["nodes"]
                   for key in [node.get("seriesAssetId"), *node.get("seriesReferenceIds", [])] if key):
                raise ValueError("角色参考已不可用，请从当前资产库重新选用")
            cache_dir = self.resolve_out(self.out_root() / "_engine_cache")
            text_revisions = {}
            for node in workflow["nodes"]:
                if revision := node.get("textRevision"):
                    scope = {"series": body.get("seriesKey"), "episode": plan["episodeId"], "node": node["id"], "type": node["output"]}
                    record = text_artifacts.read_revision(cache_dir / "text_revisions", scope, revision)
                    text_revisions[node["id"]] = text_artifacts.restore(node["output"], record["value"])
            board = workflow_board_identity(body, plan["episodeId"])
            scope = {key: body[key] for key in ("target", "force", "reuseInputs", "downstream",
                                               "repairFrameNodeId", "reviewAroundShotId", "directorRequireReview")
                     if body.get(key)}
            checkpoint = {"scope": scope, "signature": digest([board, plan["hash"], scope, versions])}
            if "recoverFrom" in body:
                source_id = body["recoverFrom"]
                source = self.runs.get(source_id) if isinstance(source_id, str) else None
                if (source is None or source.state != RunState.INTERRUPTED or not source.recovery
                        or source.recovery.get("signature") != checkpoint["signature"]):
                    raise ValueError("原任务无法续跑，或画布计划及参数已经变更。请确认当前画布后重新运行。")
                checkpoint["fromRunId"] = source_id
                workflow["recoveredReady"] = {key for key, record in (source.result or {}).get("nodes", {}).items()
                                              if record.get("status") == "ready"}
            slot = cache_dir / "active" / (board or digest([body.get("seriesKey"), plan["episodeId"]]))
            workdir = slot
            reads = ()
            target = workflow["target"]
            if workflow["reuseInputs"] and target is not None:
                nodes = {node["id"]: node for node in workflow["nodes"]}
                can_replan = plan.get("shotMode") == "storyboard" and nodes[target]["output"] == "shot.list"
                if not can_replan:
                    incoming, successors, order = _graph(nodes, workflow["edges"])
                    reads = tuple(slot / digest(node_id) for node_id in _scope(workflow, incoming, successors, order)
                                  if node_id != target)
                    workdir = slot / digest(target)
            run = self.runs.create("engine-workflow", workdir=workdir, read_workdirs=reads,
                                   director_task=director_task, workflow_scope=digest([body.get("seriesKey"), plan["hash"]]),
                                   workflow_board=board, recovery=checkpoint)
        except WorkdirBusy as exc:
            return 409, {"error": str(exc)}
        except ValueError as exc:
            return 400, {"error": str(exc)}

        condition = threading.Condition()
        control = {"state": "running"}
        self.controls[run.run_id] = condition, control

        def execute(active: Run) -> dict:
            titles = {node["id"]: node["title"] for node in plan["nodes"]}
            partial: dict[str, Any] = {}
            replan = None
            storyboard_error = ""
            asset_warning = ""
            by_id = {node["id"]: node for node in workflow["nodes"]}
            linked_frames = {edge["to"] for edge in workflow["edges"] if edge["label"] == "shot.image"}
            for node in workflow["nodes"]:
                product = node["output"]
                if product == "shot.video" and node["params"].get("videoModel", "").startswith(REGISTRY_VIDEO):
                    continue  # validated and fingerprinted by the engine plan
                generates_frame = (product in {"cover.image", "shot.video"} and node.get("sourceText")
                                   and node["id"] not in linked_frames and not (
                                       uploaded_images(node) or node.get("referenceVideo")))
                if node.get("seriesAssetId"):
                    if "seriesRevision" in node:
                        model = node.get("revisionModel", DEFAULT_EDIT_MODEL)
                        node.update(executionVersion=f"sudorelay-edit:{model}", executionModel=model)
                    else:
                        node["executionModel"] = "资产库"
                elif node.get("adoptReference"):
                    node["executionModel"] = "上传图片"
                elif product in {"scene.image", "character.anchor_set", "prop.image", "shot.image"} or generates_frame:
                    try:
                        backend = canvas_image_backend(node["params"].get("imageService"), node.get("role", ""))
                    except ValueError:
                        continue
                    image_version = digest([backend.endpoint, backend.path, backend.request_model, backend.body_template,
                                            backend.response_path, backend.response_b64_path])
                    node.update(executionVersion=image_version, executionModel=backend.request_model)
                    if product == "scene.image" and (limit := image_reference_limit(backend)):
                        node["sceneReferenceLimit"] = limit
                elif node.get("referenceAudio") and product in {"shot.voice", "shot.music"}:
                    node["executionModel"] = "上传音频"
                elif product == "shot.voice":
                    model = node["params"].get("voiceModel")
                    node.update(executionVersion=digest(breeze_tts_endpoint()) if not model else model,
                                executionModel=MEDIA_CHOICES["voiceModel"].get(model, "Breeze TTS"))
                elif product in {"shot.video", "episode.master", "shot.music"}:
                    model = node["params"].get("videoModel") or node["params"].get("musicModel")
                    node["executionModel"] = (MEDIA_CHOICES["videoModel"] | MEDIA_CHOICES["musicModel"]).get(model, "FFmpeg")
                if product == "shot.video":
                    node["executionModel"] = ("FFmpeg" if node.get("referenceVideo")
                                              else MEDIA_CHOICES["videoModel"].get(node["params"].get("videoModel"), "FFmpeg"))

            worker = threading.local()

            def progress(node_id: str, result: dict) -> None:
                nonlocal replan, storyboard_error, asset_warning
                if result.get("assetWarning"):
                    asset_warning = result["assetWarning"]
                with condition:
                    active.active_node_ids = tuple(key for key in active.active_node_ids if key != node_id)
                    active.active_node_id = next(reversed(active.active_node_ids), None)
                    partial[node_id] = {**result, "inputVersion": versions[node_id]}
                    active.result = {"nodes": dict(partial), "planHash": plan["hash"]}
                    active.emit(titles[node_id], nodeId=node_id, nodeStatus=result["status"],
                                activeNodeIds=list(active.active_node_ids))
                self.runs.touch(active)
                if series_dir and result["status"] == "ready":
                    try:
                        entries = [{**result, "title": titles[node_id]}]
                        value = result.get("value")
                        if result.get("type") == "scene.image" and isinstance(value, dict) and value.get("topView"):
                            entries.extend({"type": "scene.image", "title": f"{titles[node_id][:220]} · {label}",
                                            "value": {"image": value[key]}}
                                           for key, label in (("primaryImage", "原图 A"), ("topView", "俯视图 B")))
                        series_assets.archive(series_dir, media_root, plan["episodeId"], entries, auto=True)
                    except (OSError, ValueError, series_bible.LedgerLockTimeout) as exc:
                        asset_warning = f"部分产物归档失败：{exc}"
                if plan.get("shotMode") == "storyboard" and result["status"] == "ready":
                    def _ready_value(artifact: str) -> Any:
                        return next((entry["value"] for entry in partial.values()
                                     if entry.get("type") == artifact and entry["status"] == "ready"), None)

                    if result.get("type") == "shot.list":
                        try:
                            replan = reconcile_storyboard(
                                body["plan"], plan, result, _ready_value("script.final"), _ready_value("character.sheet"),
                            )
                        except (ValueError, TypeError, KeyError) as exc:
                            storyboard_error = str(exc)
                    elif result.get("type") in {"script.final", "character.sheet"} and replan is None:
                        target_out = by_id[workflow["target"]]["output"] if workflow.get("target") in by_id else None
                        if target_out != "shot.list":
                            try:
                                replan = reconcile_preproduction(
                                    body["plan"], plan,
                                    final_script=_ready_value("script.final"),
                                    character_sheet=_ready_value("character.sheet"),
                                )
                            except (ValueError, TypeError, KeyError) as exc:
                                storyboard_error = str(exc)

            def previs_progress(node_id: str, layout: dict, index: int, total: int) -> None:
                if control["state"] == "cancelled":
                    raise ValueError("任务已停止")
                with condition:
                    active.emit(f"白模布局 {index}/{total}",
                                previs={"nodeId": node_id, "layout": layout, "index": index, "total": total})

            def check_node(node_id: str) -> None:
                if (by_id[node_id]["output"] == "shot.voice" and not by_id[node_id].get("referenceAudio")
                        and not by_id[node_id]["params"].get("voiceModel")):
                    require_local(breeze_tts_endpoint())
                if by_id[node_id]["params"].get("videoModel") == "h3" and not by_id[node_id].get("referenceVideo"):
                    from little_crew.runtime.video_operator import _h3_url

                    require_local(_h3_url())
                worker.node_id = node_id
                with condition:
                    active.active_node_ids += (node_id,)
                    active.active_node_id = node_id
                    active.emit(titles[node_id], nodeId=node_id, nodeStatus="running",
                                activeNodeIds=list(active.active_node_ids))
                    self.runs.touch(active)

            def boundary(*, dispatched: bool = False) -> bool:
                with condition:
                    if not dispatched and (replan or storyboard_error):
                        return False
                    if control["state"] == "paused":
                        control["pauseEffective"] = True
                        active.emit("已在节点边界暂停")
                        condition.wait_for(lambda: control["state"] != "paused")
                        control["pauseEffective"] = False
                    return control["state"] != "cancelled"

            def render_with_stage(request: dict) -> Path:
                if phase := request.pop("sceneStage", ""):
                    if not boundary(dispatched=True):
                        raise ValueError("场景参考图生成已停止")
                    with condition:
                        active.emit(phase, nodeId=worker.node_id, nodeStatus="running",
                                    activeNodeIds=list(active.active_node_ids))
                return render_canvas_image(request)

            try:
                result = execute_node_workflow(workflow, media_root=media_root, render_image=render_with_stage,
                                               cache_dir=cache_dir, on_node=progress, before_node=check_node,
                                               on_boundary=boundary, cancel=lambda: control["state"] == "cancelled",
                                               on_previs=previs_progress, limits=ENGINE_WORKFLOW_LIMITS,
                                               allow_vision=True, series_assets=assets, series_dir=series_dir, text_revisions=text_revisions,
                                               max_workers=3)
                result["nodes"] = {node_id: {**record, "inputVersion": versions[node_id]}
                                   for node_id, record in result["nodes"].items()}
                if asset_warning:
                    result["assetWarning"] = asset_warning
                if control["state"] == "cancelled":
                    return {"ok": False, "interrupted": True, "cancelled": True,
                            "reason": "已按用户要求停止", "nodes": result["nodes"],
                            "planHash": plan["hash"]}
                if replan is None and plan.get("shotMode") == "storyboard" and control["state"] != "cancelled" and not storyboard_error:
                    try:
                        final_ready = next((entry["value"] for entry in result["nodes"].values()
                                            if entry.get("type") == "script.final" and entry["status"] == "ready"), None)
                        sheet_ready = next((entry["value"] for entry in result["nodes"].values()
                                            if entry.get("type") == "character.sheet" and entry["status"] == "ready"), None)
                        if final_ready is not None or sheet_ready is not None:
                            replan = reconcile_preproduction(
                                body["plan"], plan, final_script=final_ready, character_sheet=sheet_ready,
                            )
                    except (ValueError, TypeError, KeyError) as exc:
                        storyboard_error = str(exc)
                if storyboard_error:
                    return {"ok": False, "reason": storyboard_error, "nodes": result["nodes"], "planHash": plan["hash"]}
                failed = [(key, record) for key, record in result["nodes"].items()
                          if record["status"] in ("failed", "blocked")]
                if failed and result.get("ok") is not False:
                    critical = next((item for item in failed if item[1]["status"] == "failed"), failed[0])
                    result.update(ok=False, reason=f"{titles[critical[0]]}：{critical[1].get('error') or '未完成'}")
                if replan and control["state"] != "cancelled":
                    payload_out = {"nodes": result["nodes"], "planHash": plan["hash"], "replan": replan}
                    if asset_warning:
                        payload_out["assetWarning"] = asset_warning
                    if result.get("ok") is False and failed:
                        payload_out["ok"] = False
                        payload_out["reason"] = result.get("reason", "")
                    return payload_out
                return {**result, "planHash": plan["hash"]}
            except Exception as exc:
                if control["state"] == "cancelled":
                    return {"ok": False, "interrupted": True, "cancelled": True,
                            "reason": "已按用户要求停止", "nodes": dict(partial),
                            "planHash": plan["hash"]}
                raise exc
            finally:
                self.controls.pop(active.run_id, None)

        try:
            self.runs.start(run, execute)
        except RuntimeError:
            self.controls.pop(run.run_id, None)
            raise
        return 202, {"runId": run.run_id, "state": run.state}

    def control(self, run_id: str, action: str) -> tuple[int, dict]:
        transitions = {"pause": "paused", "resume": "running", "cancel": "cancelled"}
        active = self.controls.get(run_id)
        if active is None or action not in transitions:
            return 404, {"error": "没有可控制的引擎任务"}
        condition, control = active
        with condition:
            if control["state"] == "cancelled":
                return 409, {"error": "停止请求已提交"}
            control["state"] = transitions[action]
            condition.notify_all()
            return 200, {"state": control["state"]}
