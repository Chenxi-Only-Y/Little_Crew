"""Validate, execute and control a canvas workflow through one service."""

from __future__ import annotations

import threading
from tempfile import TemporaryDirectory
import uuid
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

from little_crew.runtime import generation_quality, media_history
from little_crew.runtime.process_runner import ProcessCancelled
from little_crew.runtime.workflow_control import WorkflowControl
from little_crew.runtime.run_registry import Run, RunRegistry, RunState, WorkdirBusy


def _repair_storyboards(runs, source, revision, board, scope, target, versions):
    """A new character reference may invalidate the cache without changing the approved cut."""
    if not board or target.get("output") != "shot.image" or not target.get("shotIdentity"):
        return {}
    run = runs.get(source["runId"]) if source.get("runId") else None
    if (not run or run.kind != "engine-workflow" or run.state != RunState.SUCCEEDED
            or run.workflow_board != board or run.workflow_scope != scope):
        return {}
    records = (run.result or {}).get("nodes", {})
    frame = records.get(target["id"], {})
    if frame.get("status") != "ready" or frame.get("mediaRevision") != revision:
        return {}
    return {key: row["value"] for key, row in records.items()
            if row.get("type") == "shot.list" and row.get("status") == "ready"
            and row.get("inputVersion") and row["inputVersion"] == versions.get(key)
            and isinstance(row.get("value"), dict)}


def _boundary_attempt(runs, ref, board, scope, node, source, revision):
    """Only accept an exact finding from a completed check on this canvas."""
    if (not isinstance(ref, dict) or set(ref) != {"runId", "reportId", "pairIndex", "findingIndex"}
            or not all(isinstance(ref[k], str) and ref[k] for k in ("runId", "reportId"))
            or not all(type(ref[k]) is int and ref[k] >= 0 for k in ("pairIndex", "findingIndex"))):
        raise ValueError("请选择有效的跨镜检查意见")
    run = runs.get(ref["runId"])
    if (not board or not run or run.kind != "engine-workflow" or run.state != RunState.SUCCEEDED
            or run.workflow_board != board or run.workflow_scope != scope):
        raise ValueError("跨镜检查已过期，请在当前画布重新检查")
    records = (run.result or {}).get("nodes", {})
    report = records.get(ref["reportId"], {})
    target = records.get(node["id"], {})
    try:
        pair = report["value"]["pairs"][ref["pairIndex"]]
        visual = pair["visual"]
        finding = visual["findings"][ref["findingIndex"]]
    except (IndexError, KeyError, TypeError, OverflowError):
        raise ValueError("找不到该跨镜检查意见") from None
    value = source["value"]
    shot_id = value.get("shotId") or (value.get("shot") or {}).get("shotId")
    field = "image" if visual["mode"] == "frames" else "video"
    if (report.get("type") != "continuity.report" or report.get("status") != "ready"
            or visual["status"] != "revise" or finding.get("severity") != "major"
            or not shot_id or finding.get("shotId") != shot_id or finding.get("targetNodeId") != node["id"]
            or node["output"] != "shot." + field or not value.get(field) or finding.get("sourceMedia") != value[field]
            or target.get("mediaRevision") != revision):
        raise ValueError("跨镜意见与当前镜头或版本不匹配，请重新检查")
    from little_crew.runtime.frame_constraints import repair_key
    return media_history.next_attempt(source), repair_key(finding)


def _repair_batch(body, runs, board, scope, by_node, cache_dir, media_root):
    rows = body["repairBatch"]
    ids = body.get("onlyTargets", [])
    if (not isinstance(rows, list) or not 2 <= len(rows) <= 6 or len(rows) != len(ids)
            or len(set(ids)) != len(ids) or body.get("confirmQualityRepair") is not True
            or body.get("confirmModelUse") is not True or body.get("force") is not True
            or body.get("reuseInputs") is not True or body.get("downstream")
            or any(k in body for k in ("recoverFrom", "target", "repairFrom", "repairFinding", "repairBoundary",
                                        "repairFrameNodeId", "repairRegion", "reviewAroundShotId"))):
        raise ValueError("合并返工需确认同一报告的首帧，只复用现有上游")
    group = set()
    repairs = {}
    for node_id, row in zip(ids, rows):
        node = by_node[node_id]
        if (not isinstance(row, dict) or set(row) != {"target", "source", "boundary"} or row["target"] != node_id
                or node["output"] != "shot.image" or node.get("adoptReference") or node.get("mediaRevision")
                or node.get("seriesRevision") is not None or not str(node["params"].get("prompt") or "").strip()):
            raise ValueError("请选择可生成的首帧并逐镜核对返工提示词")
        source = media_history.read(cache_dir, media_root, board, node, row["source"])
        ref = row["boundary"]
        attempt, key = _boundary_attempt(runs, ref, board, scope, node, source, row["source"])
        if not key or source["value"].get("frameSource") != "generated":
            raise ValueError("只能合并开场约束相同且已明确定位的首帧")
        group.add((ref["runId"], ref["reportId"], key))
        repairs[node_id] = (row["source"], attempt)
    if len(group) != 1:
        raise ValueError("请选择同一报告、同一对象及相同开场要求的镜头")
    return repairs


def multipart_edit_params(request, refs):
    """Resolve the final wire prompt and size before transport (also used by offline replay)."""
    from little_crew.compiler.exits import HttpImageCompiler
    from little_crew.ir.image_request import image_request_ir, validate_prop_bindings

    ir = request.get("ir") or image_request_ir({"width": 1536, "height": 1024, **request})
    validate_prop_bindings(ir, refs)
    compiled = HttpImageCompiler().compile(ir, seed=request.get("seed"))
    if not compiled.ok:
        raise ValueError(f"IR 编译失败：{compiled.error}")
    prompt = compiled.params["prompt"]
    if negative := compiled.params["negative_prompt"]:
        prompt += f"\n避免：{negative}"
    return prompt, compiled.params["size"]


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
        from little_crew.models.http_image import openai_image_backend, route_local_image, select_image_backend
        from little_crew.runtime import series_assets, series_bible, series_characters
        from little_crew.runtime.canvas_models import (
            MEDIA_CHOICES, REGISTRY_IMAGE, REGISTRY_VIDEO, image_reference_limit, registered_image_backend,
            supports_multipart_edit,
        )
        from little_crew.runtime.engine_canvas import (
            digest, engine_workflow, reconcile_preproduction, reconcile_storyboard, workflow_board_identity,
        )
        from little_crew.runtime.node_workflow import ENGINE_WORKFLOW_LIMITS, _graph, _scope, execute_node_workflow
        from little_crew.runtime.node_workflow_media import media_path, render_references, uploaded_images
        from little_crew.runtime.sudorelay_edits import DEFAULT_EDIT_MODEL, edit_image
        from little_crew.runtime import workflow_text_artifacts as text_artifacts

        def require_local(endpoint: str) -> None:
            if endpoint and not self.is_local_host(urlparse(endpoint).hostname or ""):
                raise ValueError("此计划确认的是本地运行，请先配置本机服务连接")

        from little_crew.runtime import comfy_plugin, comfy_jobs

        def canvas_image_backend(selection, role, references=0):
            if isinstance(selection, str) and selection.startswith(REGISTRY_IMAGE):
                return registered_image_backend(selection, role, references)
            backend = select_image_backend(selection)
            require_local(backend.endpoint)
            # The shot adapter validates single/multiple references against the actual request template.
            return route_local_image(backend)

        def render_canvas_image(request: dict, staging) -> Path:
            refs = render_references(request)
            if comfy_plugin.selected(request.get("model")):
                if staging is None:
                    raise ValueError("未确认 ComfyUI 出图任务。")
                return comfy_jobs.render(request, Path(staging.name), media_root=media_root)
            backend = canvas_image_backend(request.get("model"), request.get("role", ""),
                                           len(refs) if request.get("requireReferenceImages") else 0)
            from little_crew.models.native_protocols import FAMILIES
            if getattr(backend, "wire_protocol", "") in FAMILIES:
                from little_crew.runtime.native_media import image
                prompt, size = multipart_edit_params(request, refs)
                sources = [media_path(media_root, ref) for ref in refs]
                destination = self.resolve_out(self.out_root() / "_canvas_images" / f"{uuid.uuid4().hex}.png")
                with backend_slot(backend, backend.request_model):
                    return image(backend, prompt, size, sources, destination)
            if refs and supports_multipart_edit(backend):
                prompt, size = multipart_edit_params(request, refs)
                sources = [media_path(media_root, ref) for ref in refs]
                destination = self.resolve_out(self.out_root() / "_canvas_images" / f"{uuid.uuid4().hex}.png")
                with backend_slot(backend, backend.request_model):
                    report = edit_image(sources, prompt, model=backend.request_model, size=size,
                                        out_path=destination)
                if not report.get("ok"):
                    raise ValueError(f"参考图编辑失败：{report['error']}")
                return destination
            with backend_slot(backend, str(backend.request_model or request.get("model") or "")):
                return self.render_image(request, backend=backend)

        try:
            parallelism = body.get("parallelism", 3)
            if type(parallelism) is not int or parallelism not in (1, 2, 3):
                raise ValueError("请将单次计划的并发上限设为 1 到 3。")
            if "skipEditing" in body and type(body["skipEditing"]) is not bool:
                raise ValueError("剪辑范围无效。")
            versions: dict[str, str] = {}
            plan, workflow = engine_workflow(body, versions=versions)
            only_targets = list(dict.fromkeys(body.get("onlyTargets", ())))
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
                # Keep the preview's read-only upstream policy after reducing to a batch.
                workflow.update(target=None, downstream=False)
            media_root = self.resolve_out(self.out_root() / "_workflow_media")
            assets = {}
            series_dir = None
            if body.get("seriesKey") is not None:
                series_dir = self.series_dir({"seriesKey": body["seriesKey"]})
                assets = {asset["id"]: asset for asset in series_characters.list_assets(series_dir, media_root, include_removed=True)}
                archive_ids = {key for node in workflow["nodes"]
                               for key in [node.get("seriesAssetId"), *node.get("seriesReferenceIds", [])]
                               if key and len(key) == 64}
                if archive_ids:
                    assets.update(series_assets.archived_characters(series_dir, archive_ids))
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
            by_node = {node["id"]: node for node in workflow["nodes"]}
            media_revisions = {}
            if any(n.get("mediaRevision") for n in by_node.values()):
                incoming, successors, order = _graph(by_node, workflow["edges"])
                for key in _scope(workflow, incoming, successors, order):
                    if revision := by_node[key].get("mediaRevision"):
                        media_revisions[key] = media_history.read(cache_dir, media_root, board, by_node[key], revision)
            batch = {}
            if "repairBatch" in body:
                batch = _repair_batch(body, self.runs, board, digest([body.get("seriesKey"), plan["hash"]]),
                                      by_node, cache_dir, media_root)
                for key in batch:
                    if (set(_scope({"target": key}, incoming, successors, order)) - {key}) & batch.keys():
                        raise ValueError("存在前后依赖的镜头请分开返工")
                workflow["reuseInputs"] = True
            repair_storyboards = {}
            repair_from = body.get("repairFrom")
            repair_attempt = 0
            repair_finding = None
            patch = None
            if "repairBoundary" in body and (not repair_from or "repairFinding" in body or "repairRegion" in body
                                             or body.get("downstream") or body.get("recoverFrom")):
                raise ValueError("跨镜返工只支持所选镜头的原版本")
            if "repairRegion" in body and (not repair_from or body.get("confirmRegion") is not True):
                raise ValueError("请确认原版本和框选区域。")
            if "repairFinding" in body and not repair_from:
                raise ValueError("请选择返工的原版本")
            if repair_from is not None:
                repair_target = by_node.get(workflow.get("target"))
                if (not repair_target or not workflow.get("reuseInputs") or workflow.get("force") is not True
                        or not isinstance(repair_target["params"].get("prompt"), str)
                        or not repair_target["params"]["prompt"].strip() or repair_target.get("adoptReference")
                        or repair_target.get("seriesRevision") is not None or repair_target.get("mediaRevision")
                        or (repair_target["output"] == "shot.video"
                            and not str(repair_target["params"].get("videoModel", "")).startswith(REGISTRY_VIDEO))
                        or body.get("onlyTargets") or body.get("repairFrameNodeId")
                        or body.get("confirmQualityRepair") is not True):
                    raise ValueError("视觉返工需要确认修正要求，且只能重跑当前节点")
                source = media_history.read(cache_dir, media_root, board, repair_target, repair_from)
                repair_storyboards = _repair_storyboards(
                    self.runs, source, repair_from, board, digest([body.get("seriesKey"), plan["hash"]]),
                    repair_target, versions)
                if "repairBoundary" in body:
                    repair_attempt, _ = _boundary_attempt(self.runs, body["repairBoundary"], board,
                                                       digest([body.get("seriesKey"), plan["hash"]]),
                                                       repair_target, source, repair_from)
                else:
                    repair_attempt = media_history.repair_attempt(source)
                if "repairFinding" in body:
                    repair_finding = generation_quality.manual_finding(source, body["repairFinding"])
                if repair_target["output"] == "shot.video" and (repair_target.get("pairedShot") or source["value"].get("shotIds")):
                    raise ValueError("合拍视频请先核对切点，拆开后再单独重拍。")
                if repair_target["output"] == "shot.video" and "repairBoundary" not in body:
                    if (not repair_finding or not repair_finding.get("motionKind")
                            or body.get("downstream") or body.get("recoverFrom")):
                        raise ValueError("视频定向返工只支持一个独立镜头的一项明确缺陷。")
                    if repair_target.get("visionModel") != repair_finding["model"]:
                        raise ValueError("请启用与原片一致的视觉抽检模型，复核同一时段。")
                    latest = next((run for run in self.runs.all() if run.kind == "engine-workflow"
                                   and run.workflow_board == board
                                   and repair_target["id"] in (run.result or {}).get("nodes", {})), None)
                    if (not board or not latest or latest.state != RunState.SUCCEEDED
                            or latest.workflow_scope != digest([body.get("seriesKey"), plan["hash"]])
                            or latest.result["nodes"][repair_target["id"]].get("mediaRevision") != repair_from):
                        raise ValueError("当前画布或视频版本已变化，请重新核对原片。")
                if "repairRegion" in body:
                    from little_crew.runtime.frame_finish import bind_patch

                    if (not repair_finding or type(repair_finding["index"]) is not int
                            or body.get("downstream") or body.get("recoverFrom")
                            or any(edge["to"] == repair_target["id"] and by_node[edge["from"]]["output"] == "shot.image"
                                   for edge in workflow["edges"])):
                        raise ValueError("请在本节点生成的图片上选择一条意见进行框选修复。")
                    patch = bind_patch(repair_target, source, media_root, repair_from, body["repairRegion"])
            frame_anchors = {}
            if not patch:
                from little_crew.runtime.frame_finish import bind_anchor, repair_scope

                revisions = {k: v[0] for k, v in batch.items()}
                if repair_from:
                    revisions[workflow["target"]] = repair_from
                for key, revision in revisions.items():
                    if by_node[key]["output"] != "shot.image":
                        continue
                    original = media_history.read(cache_dir, media_root, board, by_node[key], revision)
                    if original["value"].get("frameSource", "generated") == "generated":
                        frame_anchors[key] = bind_anchor(original, media_root, revision)
                        frame_anchors[key].update(repair_scope(original, repair_finding))
            scope = {key: body[key] for key in ("target", "force", "reuseInputs", "downstream", "repairFrom", "repairFinding",
                                               "repairRegion", "repairBoundary", "repairBatch",
                                               "repairFrameNodeId", "reviewAroundShotId", "directorRequireReview", "skipEditing")
                     if body.get(key)}
            if parallelism != 3:
                scope["parallelism"] = parallelism
            if only_targets:
                scope["onlyTargets"] = sorted(set(only_targets))
            checkpoint = {"scope": scope, "signature": digest([board, plan["hash"], scope, versions])}
            pinned = {}
            restored_text = {}
            restored_hashes = {}
            if "recoverFrom" in body:
                source_id = body["recoverFrom"]
                from little_crew.runtime.workflow_recovery import restore, text_outputs
                snapshots, pinned, workflow["recoveredReady"] = restore(
                    self.runs, source_id, board, checkpoint, by_node, cache_dir, media_root)
                checkpoint["fromRunId"] = source_id
                media_revisions.update(snapshots)
                restored_text = text_outputs(self.runs, source_id, by_node, versions, media_root)
                origin = self.runs.get(source_id)
                restored_hashes = {**origin.context.get("resumeHashes", {}), **{
                    key: row["contentHash"] for key, row in (origin.result or {}).get("nodes", {}).items()
                    if row.get("status") == "ready" and row.get("contentHash")}}
            slot = cache_dir / "active" / (board or digest([body.get("seriesKey"), plan["episodeId"]]))
            workdir = slot
            reads = ()
            additional_writes = ()
            node_scope = None
            target = workflow["target"]
            incoming, successors, order = _graph(by_node, workflow["edges"])
            selected = _scope(workflow, incoming, successors, order)
            if "recoverFrom" in body:
                original_scope = self.runs.get(body["recoverFrom"]).context.get("schedule", {}).get("entries")
                if original_scope and set(original_scope) != set(selected):
                    raise ValueError("原任务的执行范围已变化，请核对剪辑插件、计划和节点后重新运行。")
            # Replanning can replace the graph. Otherwise a batch owns only its dependency closure.
            replans = not batch and plan.get("shotMode") == "storyboard" and any(
                by_node[key]["output"] in {"script.final", "character.sheet", "shot.list"} for key in selected)
            if ((target is not None or (only_targets and not replans))
                    and not workflow["downstream"] and not workflow.get("repairFrameNodeId")):
                read_ids, write_ids = [], (only_targets.copy() if only_targets else [target])
                explicit = set(write_ids)
                for key in selected:
                    if key in explicit:
                        continue
                    # Uploaded source text is immutable within the submitted plan.
                    if workflow["reuseInputs"] or "role" not in by_node[key] or by_node[key].get("mediaRevision"):
                        read_ids.append(key)
                    else:
                        write_ids.append(key)
                node_scope = {"target": write_ids[0], "reads": read_ids, "writes": write_ids}
                reads = tuple(slot / digest(key) for key in read_ids)
                additional_writes = tuple(slot / digest(key) for key in write_ids[1:])
                workdir = slot / digest(write_ids[0])
            if body["plan"].get("manual") and not body.get("recoverFrom"):
                from little_crew.runtime.director_script_import import require_final_source
                require_final_source(workflow,node_scope["writes"] if node_scope else selected)
            if director_task and repair_finding:
                director_task = {**director_task, "repairTarget": target, "repairFinding": repair_finding}
            from little_crew.runtime.episode_progress import manifest
            run = self.runs.create("engine-workflow", workdir=workdir, read_workdirs=reads,
                                   additional_writes=additional_writes,
                                   director_task=director_task, workflow_scope=digest([body.get("seriesKey"), plan["hash"]]),
                                   workflow_board=board, recovery=checkpoint,
                                   context={"seriesKey": body.get("seriesKey"), "boardId": body.get("boardId"),
                                            "episodeId": plan["episodeId"], "planHash": plan["hash"],
                                            "total": len(selected),
                                            "schedule": manifest(selected, by_node, incoming, parallelism),
                                            **({"nodeScope": node_scope} if node_scope else {}),
                                            **({"resumeVersions": pinned, "resumeReady": sorted(workflow["recoveredReady"]),
                                                "resumeHashes": restored_hashes,
                                                "resumeText": {k: row["runId"] for k, row in restored_text.items()},
                                                "resumeWrites": [k for k in selected if by_node[k].get("role")
                                                                 and (not node_scope or k not in node_scope["reads"])]}
                                               if "recoverFrom" in body else {}),
                                            "shots": {k: {"id": by_node[k]["shotIdentity"]["id"]} for k in selected
                                                      if (by_node[k].get("shotIdentity") or {}).get("id")},
                                            "titles": {n["id"]: n["title"] for n in plan["nodes"] if n["id"] in selected}})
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
            comfy_nodes = {key for key in selected if comfy_plugin.selected(by_id[key]["params"].get("imageService"))
                           and not by_id[key].get("adoptReference") and not by_id[key].get("mediaRevision")}
            linked_frames = {edge["to"] for edge in workflow["edges"] if edge["label"] == "shot.image"}
            linked_frames.update(edge["to"] for edge in workflow["edges"]
                                 if edge["label"] in ("scene.image", "character.anchor_set", "prop.image")
                                 and by_id[edge["to"]]["output"] == "shot.video")
            for node in workflow["nodes"]:
                product = node["output"]
                if node["id"] in media_revisions:
                    continue
                if node["id"] in comfy_nodes:
                    if product != "shot.image":
                        raise ValueError("此 ComfyUI 工作流只支持图片或镜头首帧。")
                    from little_crew.runtime import comfy_inputs, comfy_workflows
                    mode = node["params"].get("comfyInput", "text")
                    links = incoming[node["id"]]
                    count = comfy_inputs.reference_count(node, (k for k in links for _ in links[k]))
                    if not comfy_plugin.enabled():
                        raise ValueError("请先在设置中启用 ComfyUI 插件。")
                    choice = node["params"]["imageService"]
                    with comfy_plugin.workflow() as default:
                        _, _, recipe = comfy_workflows.resolve(choice, default)
                    comfy_inputs.validate(mode, count, "shot.list" in links, recipe)
                    comfy_inputs.validate_size(node["params"], recipe)
                    model = recipe["model"]
                    node["comfyRecipe"] = recipe
                    version = [choice, comfy_plugin.status()["packageSha256"], comfy_plugin.endpoint()]
                    if mode != "text":
                        node["comfySize"] = {k: recipe[k] for k in ("width", "height")}
                        if mode in ("image", "multi"):
                            version.append("reference-aspect/v1")
                    if not node.get("freeCreation") and "script.final" in incoming[node["id"]]:
                        version.append("shot-location/v1")
                    if "shot.list" in links:
                        version.append("shot-space/v3")
                    capacity = comfy_inputs.capacity(mode, recipe)
                    if mode == "layout":
                        version.append("standing-blocking/v4")
                    if mode == "multi" or mode == "layout" and count:
                        version.append("krea-vision/v1")
                    node.update(executionModel=model, frameGuideLimit=capacity, executionVersion=digest(version))
                    continue
                if product == "shot.video" and node["params"].get("videoModel", "").startswith(REGISTRY_VIDEO):
                    continue  # validated and fingerprinted by the engine plan
                generates_frame = (product in {"cover.image", "shot.video"} and (node.get("sourceText") or node.get("freeCreation"))
                                   and node["id"] not in linked_frames and not (
                                       uploaded_images(node) or node.get("referenceVideo")))
                if node.get("seriesAssetId"):
                    if "seriesRevision" in node:
                        model = node.get("revisionModel", DEFAULT_EDIT_MODEL)
                        node["executionModel"] = model
                        try:
                            backend = openai_image_backend(model)
                        except ValueError:
                            continue
                        node["executionVersion"] = digest(["images-edit", backend.endpoint, backend.path,
                                                           backend.request_model or model])
                    else:
                        node["executionModel"] = "资产库"
                elif node.get("adoptReference"):
                    node["executionModel"] = "上传图片"
                elif product in {"scene.image", "character.anchor_set", "prop.image", "shot.image"} or generates_frame:
                    try:
                        backend = canvas_image_backend(node["params"].get("imageService"), node.get("role", ""))
                    except ValueError:
                        continue
                    if product == "shot.image":
                        from little_crew.runtime.canvas_models import frame_reference_limit
                        capacity = frame_reference_limit(backend)
                        if not node.get("freeCreation") and not node.get("frame"):
                            node["frameGuideLimit"] = capacity
                        if node["id"] in frame_anchors:
                            frame_anchors[node["id"]]["limit"] = capacity
                    image_version = digest([backend.endpoint, backend.path, backend.request_model, backend.body_template,
                                            backend.response_path, backend.response_b64_path])
                    if product == "shot.image" and not node.get("freeCreation"):
                        from little_crew.runtime.prompt_compiler import VERSION as prompt_version
                        image_version = digest([image_version, prompt_version, capacity])
                        # Explicit widths are already part of the node fingerprint.
                        if "width" not in node["params"]:
                            from little_crew.runtime.frame_finish import frame_dimensions
                            image_version = digest([image_version, frame_dimensions(node)])
                    node.update(executionVersion=image_version, executionModel=backend.request_model)
                    if product == "scene.image" and (limit := image_reference_limit(backend)):
                        node["sceneReferenceLimit"] = limit
                elif node.get("referenceAudio") and product in {"shot.voice", "shot.music"}:
                    node["executionModel"] = "上传音频"
                elif product in ("shot.voice", "shot.music") and str(node["params"].get("voiceModel") or node["params"].get("musicModel")).startswith("registry-audio:"):
                    from little_crew.runtime.canvas_models import audio_backend
                    model = node["params"].get("voiceModel") or node["params"].get("musicModel")
                    backend = audio_backend(model, music=product == "shot.music")
                    node.update(executionVersion=digest([model, backend.wire_protocol, backend.endpoint]), executionModel=backend.request_model)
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
            gate = WorkflowControl(active, condition, control)

            from little_crew.runtime import crew_handoff
            sources = {k: [by_node[n] for ids in incoming[k].values() for n in ids] for k in selected}

            def progress(node_id: str, result: dict) -> None:
                nonlocal replan, storyboard_error, asset_warning
                receipt = active.receipts.get(node_id, {})
                if receipt.get("adapter") == comfy_plugin.PROTOCOL and result.get("status") == "ready":
                    self.runs.record_receipt(active, node_id, {**receipt, "phase": "ready",
                                                               "media": result["value"]["image"]})
                if result.get("assetWarning"):
                    asset_warning = result["assetWarning"]
                if (board and result.get("status") == "ready" and result.get("type") in media_history.PRODUCTS
                        and not result.get("mediaRevision")):
                    try:
                        prior_key, attempt = batch.get(node_id, (repair_from, repair_attempt))
                        is_repair = node_id in batch or (repair_from and node_id == workflow["target"])
                        if is_repair and repair_finding:
                            result["repairCheck"] = generation_quality.compare_repair(repair_finding, result["value"])
                        result["mediaRevision"] = media_history.save(
                            cache_dir, media_root, board, by_node[node_id], result, active.run_id,
                            repair_from=prior_key if is_repair else "", attempt=attempt if is_repair else 0)
                        if is_repair:
                            from little_crew.runtime import visual_comparison
                            result.setdefault("repairAttempt", attempt)
                            current = by_node[node_id]
                            prior = visual_comparison.retained(
                                cache_dir, media_root, board, current, result, prior_key,
                                exclude=lambda key: generation_quality.rejected(
                                    cache_dir, body.get("seriesKey"), board, current, key))
                            if prior:
                                result["retainedVersion"] = prior
                    except (OSError, TypeError, ValueError):
                        asset_warning = "媒体版本保存失败，本次产物仍可查看"
                    else:
                        try:
                            generation_quality.register(cache_dir, body.get("seriesKey"), board, by_node[node_id],
                                                        result["mediaRevision"], result)
                        except (OSError, TypeError, ValueError):
                            asset_warning = "质量统计暂未写入，版本仍可使用"
                if result.get("type") == "shot.video" and result.get("status") == "ready":
                    from little_crew.runtime.video_repair import guidance
                    result["videoGuidance"] = guidance(result.get("value"), result.get("repairCheck"))
                with condition:
                    active.active_node_ids = tuple(key for key in active.active_node_ids if key != node_id)
                    active.active_node_id = next(reversed(active.active_node_ids), None)
                    result["handoff"] = crew_handoff.describe(
                        by_node[node_id], result, sources[node_id], partial, versions, receipt, active.run_id,
                        goal=body.get("plan"))
                    partial[node_id] = {**result, "inputVersion": versions[node_id]}
                    active.result = {"nodes": dict(partial), "planHash": plan["hash"]}
                    active.emit(titles[node_id], nodeId=node_id, nodeStatus=result["status"],
                                activeNodeIds=list(active.active_node_ids))
                    gate.update()
                self.runs.touch(active)
                self.runs.notify_node_settled(active, node_id)
                if series_dir and result["status"] == "ready" and node_id not in media_revisions:
                    try:
                        value = result.get("value")
                        bound_scene = result.get("type") == "scene.image" and isinstance(value, dict) and value.get("sceneBinding")
                        entries = [] if bound_scene else [{**result, "title": titles[node_id]}]
                        if result.get("type") == "scene.image" and isinstance(value, dict) and value.get("topView"):
                            entries.extend({"type": "scene.image", "title": f"{titles[node_id][:220]} · {label}",
                                            "value": {"image": value[key]}}
                                           for key, label in (("primaryImage", "原图 A"), ("topView", "俯视图 B")))
                        series_assets.archive(series_dir, media_root, plan["episodeId"], entries, auto=True)
                    except (OSError, ValueError, series_bible.LedgerLockTimeout) as exc:
                        asset_warning = f"部分产物归档失败：{exc}"
                if not batch and plan.get("shotMode") == "storyboard" and result["status"] == "ready":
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
                if not boundary(dispatched=True):
                    raise ProcessCancelled("任务已停止")
                with condition:
                    active.active_node_ids += (node_id,)
                    active.active_node_id = node_id
                    active.emit(titles[node_id], nodeId=node_id, nodeStatus="running",
                                activeNodeIds=list(active.active_node_ids))
                self.runs.touch(active)

            def boundary(*, dispatched: bool = False, defer: bool = False) -> bool | None:
                if not dispatched and (replan or storyboard_error):
                    return False
                return gate.boundary(worker.node_id if dispatched else None, defer=defer)

            def render_with_stage(request: dict) -> Path:
                if phase := request.pop("sceneStage", ""):
                    if not boundary(dispatched=True):
                        raise ValueError("场景参考图生成已停止")
                    with condition:
                        active.emit(phase, nodeId=worker.node_id, nodeStatus="running",
                                    activeNodeIds=list(active.active_node_ids))
                return render_canvas_image(request, staging)

            staging = None
            try:
                if comfy_nodes:
                    staging = TemporaryDirectory(prefix="lc-comfy-")
                result = execute_node_workflow(workflow, media_root=media_root, render_image=render_with_stage,
                                               cache_dir=cache_dir, on_node=progress, before_node=check_node,
                                               on_boundary=lambda: bool(boundary()), try_dispatch=lambda: boundary(defer=True),
                                               cancel=lambda: control["state"] == "cancelled",
                                               provider_board=board, provider_boundary=gate.boundary,
                                               on_model=lambda key, model: self.runs.record_model(active, key, model),
                                               on_receipt=lambda key, job: self.runs.record_receipt(active, key, job),
                                               on_previs=previs_progress, limits=ENGINE_WORKFLOW_LIMITS,
                                               allow_vision=True, series_assets=assets, series_dir=series_dir, text_revisions=text_revisions,
                                               media_revisions=media_revisions, frame_patch=patch, max_workers=parallelism,
                                               restored_text=restored_text,
                                               restored_hashes=restored_hashes,
                                               repair_targets=frozenset(batch), batch_targets=frozenset(only_targets),
                                               frame_anchors=frame_anchors,
                                               review_interval=tuple(repair_finding["interval"]) if repair_finding
                                               and repair_finding.get("motionKind") else None,
                                               repair_storyboards=repair_storyboards)
                result["nodes"] = {node_id: {**record, "inputVersion": versions[node_id]}
                                   for node_id, record in result["nodes"].items()}
                if series_dir and not result.get("interrupted") and control["state"] != "cancelled":
                    from little_crew.runtime.story_bible import report
                    try:
                        report(series_dir, body, plan, result["nodes"])
                    except (OSError, ValueError, TimeoutError):
                        asset_warning = "作品收场提案未能保存，请检查工作区"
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
                    from little_crew.runtime.engine_canvas import expanded_edits
                    inherited = expanded_edits(replan["request"], replan["plan"], plan, body.get("edits", {}))
                    if inherited:
                        replan["inheritedEdits"] = inherited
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
                if staging:
                    staging.cleanup()

        try:
            self.runs.start(run, execute)
        except RuntimeError:
            self.controls.pop(run.run_id, None)
            raise
        return 202, {"runId": run.run_id, "state": run.state, **({"nodeScope": node_scope} if node_scope else {})}

    def pause_status(self, run_id: str) -> dict[str, bool]:
        active = self.controls.get(run_id)
        if active is None:
            return {"pauseRequested": False, "paused": False}
        condition, control = active
        with condition:
            if control["state"] == "cancelled":
                return {"cancelRequested": True, "paused": False, "pauseRequested": False}
            requested = control["state"] == "paused"
            return {"pauseRequested": requested, "paused": requested and bool(control.get("pauseEffective"))}

    def control(self, run_id: str, action: str) -> tuple[int, dict]:
        transitions = {"pause": "paused", "resume": "running", "cancel": "cancelled"}
        active = self.controls.get(run_id)
        if active is None or action not in transitions:
            return 404, {"error": "没有可控制的引擎任务"}
        condition, control = active
        with condition:
            if control["state"] == "cancelled":
                return 409, {"error": "停止请求已提交"}
            if control["state"] != transitions[action]:
                control["pauseEffective"] = False
            control["state"] = transitions[action]
            condition.notify_all()
            return 200, {"state": control["state"]}
