"""Provider settings, execution previews and artifact editing."""
from __future__ import annotations

from little_crew.agent.production_limits import MAX_EPISODE_SCRIPT


from little_crew.api.api_paths import (
    episode_series_dir,
    out_root,
    resolve_out,
)


def route(self, method, path, body, parts, *, director_task=None, stream_files=False):
    if parts[:2] == ["v1", "settings"]:
        from little_crew.api.settings import read_settings, save_settings, start_service, test_service

        if parts[2:] == ["comfy-workflows"] and method in {"GET", "POST"}:
            from little_crew.runtime.comfy_workflows import manage
            return 200, manage(None if method == "GET" else body)
        if parts[2:] == ["comfy-plugin"] and method in {"GET", "POST"}:
            from little_crew.api.settings import comfy_settings
            return 200, comfy_settings(None if method == "GET" else body)
        if len(parts) == 2 and method == "GET":
            return 200, read_settings()
        if len(parts) == 2 and method == "POST":
            return 200, save_settings(body)
        if parts[2:] == ["test"] and method == "POST":
            return 200, test_service(body.get("key"))
        if parts[2:] == ["start"] and method == "POST":
            return 200, start_service(body.get("key"), out_root())

    if parts[:2] == ["v1", "providers"]:
        from little_crew.api.provider_settings import probe_models, read_providers, save_provider

        if len(parts) == 2 and method == "GET":
            return 200, read_providers()
        if len(parts) == 2 and method == "POST":
            return 200, save_provider(body)
        if parts[2:] == ["models"] and method == "POST":
            return 200, probe_models(body)

    if method == "GET" and parts == ["v1", "env"]:
        return 200, self.handlers.env(body)

    if method == "POST" and parts == ["v1", "engine-plan"]:
        from little_crew.runtime.engine_canvas import build_engine_plan

        try:
            return 200, build_engine_plan(body)
        except ValueError as exc:
            return 400, {"error": str(exc)}

    if method == "POST" and len(parts) == 2 and parts[0] == "v1" and parts[1] in (
            "engine-media-history", "engine-media-feedback", "engine-model-quality", "engine-media-recheck"):
        from little_crew.runtime import generation_quality, media_history, visual_comparison
        from little_crew.runtime.engine_canvas import engine_workflow, workflow_board_identity

        try:
            plan, workflow = engine_workflow(body, validate_dispatch=False)
            board = workflow_board_identity(body, plan["episodeId"])
            node = next((n for n in workflow["nodes"] if n["id"] == body.get("target")), None)
            if not board or not node or node["output"] not in media_history.PRODUCTS:
                raise ValueError("请选择当前画布的媒体节点")
            cache = resolve_out(out_root() / "_engine_cache")
            media = resolve_out(out_root() / "_workflow_media")
            series = body.get("seriesKey")
            if parts[1] == "engine-media-recheck":
                return 200, visual_comparison.recheck(cache, media, board, node, body)
            if parts[1] == "engine-model-quality":
                return 200, generation_quality.summary(cache, series, board, node["output"])
            if parts[1] == "engine-media-feedback":
                if "rating" not in body:
                    raise ValueError("请选择评价或明确清除评价")
                return 200, generation_quality.feedback(cache, media, series, board, node, body.get("revision"),
                                                         body["rating"], body.get("issues", []))
            if "revision" in body:
                return 200, media_history.read(cache, media, board, node, body["revision"])
            ids = body.get("runIds", [])
            if not isinstance(ids, list) or len(ids) > 25 or not all(isinstance(k, str) for k in ids):
                raise ValueError("版本来源无效")
            for run_id in reversed(ids):
                run = self.runs.get(run_id)
                if not run or run.kind != "engine-workflow" or run.workflow_board != board:
                    continue
                row = (run.result or {}).get("nodes", {}).get(node["id"], {})
                if (row.get("status") == "ready" and not row.get("mediaRevision")
                        and not row.get("cacheHit") and row.get("type") == node["output"]):
                    try:
                        media_history.save(cache, media, board, node, row, run_id)
                    except ValueError:
                        continue
            page = media_history.history(cache, board, node, body.get("offset", 0))
            visual_comparison.decorate(cache, board, node, page)
            return 200, generation_quality.decorate(cache, series, board, node, page)
        except ValueError as exc:
            return 400, {"error": str(exc)}
        except OSError:
            return 409, {"error": "媒体版本暂不可用"}

    if method == "POST" and parts == ["v1", "engine-generation-preview"]:
        from little_crew.runtime.generation_preview import generation_preview

        try:
            return 200, generation_preview(body)
        except ValueError as exc:
            return 400, {"error": str(exc)}
        except (KeyError, IndexError, AttributeError, TypeError, OverflowError):
            return 400, {"error": "镜头数据不完整，请刷新画布后预览"}

    if method == "POST" and parts == ["v1", "episode-continuity"]:
        from little_crew.runtime.episode_continuity import snapshot
        try:
            return 200, snapshot(body)
        except ValueError as exc:
            return 400, {"error": str(exc)}
        except (TypeError, AttributeError, KeyError, IndexError, OverflowError):
            return 400, {"error": "镜头表字段不完整，请核对当前分镜。"}

    if method == "POST" and parts == ["v1", "engine-input-versions"]:
        from little_crew.runtime.engine_canvas import workflow_input_versions

        try:
            return 200, workflow_input_versions(body)
        except ValueError as exc:
            return 400, {"error": str(exc)}

    if method == "POST" and parts == ["v1", "engine-text-artifact"]:
        from little_crew.runtime import workflow_text_artifacts as text_artifacts
        from little_crew.runtime.engine_canvas import (build_engine_plan, reconcile_preproduction,
                                                       reconcile_storyboard, workflow_board_identity)
        from little_crew.runtime.node_workflow import _validate_node
        from little_crew.runtime.node_workflow_roles import script_source

        try:
            series_key = body.get("seriesKey")
            if series_key is not None:
                episode_series_dir({"seriesKey": series_key})
            request, plan = body.get("plan"), None
            board = ""
            if isinstance(request, dict):
                plan = build_engine_plan(request)
                if plan["hash"] != body.get("confirmedHash"):
                    raise ValueError("画布已变化，请重新打开产物")
                node = next((node for node in plan["nodes"] if node["id"] == body.get("nodeId")), None)
                if not node or node["artifact"] not in text_artifacts.EDITABLE:
                    raise ValueError("这个节点不支持编辑制作文字")
                scope = {"series": series_key, "episode": plan["episodeId"], "node": node["id"], "type": node["artifact"]}
                board = workflow_board_identity(body, plan["episodeId"])
            else:
                workflow = body.get("workflow")
                if not isinstance(workflow, dict) or not isinstance(workflow.get("nodes"), list):
                    raise ValueError("缺少画布计划")
                node = next((node for node in workflow["nodes"] if isinstance(node, dict)
                             and node.get("id") == body.get("nodeId")), None)
                _validate_node(node, {})
                scope = text_artifacts.workflow_scope(body.get("boardId"), series_key, body.get("episode"), node)
            product = scope["type"]
            root = resolve_out(out_root() / "_engine_cache" / "text_revisions")
            if "directText" in body:
                if product not in text_artifacts.SCRIPT_TYPES:
                    raise ValueError("该节点不支持直接上传剧本产物")
                raw_text = body.get("directText")
                if not isinstance(raw_text, str) or not 0 < len(raw_text.strip()) <= MAX_EPISODE_SCRIPT:
                    raise ValueError("直接上传的剧本须为 1–60000 字文本")
                from little_crew.runtime.director_script_import import validate_original
                name = body.get("fileName", "")
                if not isinstance(name, str) or len(name) > 255:
                    raise ValueError("无效的剧本文件名")
                # A direct canvas import and an assistant import must enforce the
                # same episode boundaries before writing any revision.
                season = {"seasonId": body["seasonId"]} if "seasonId" in body else {}
                validate_original(season, {"episodeId": scope["episode"]}, "", name, raw_text)
                updated = text_artifacts.script_for_edit(raw_text.strip(), scope["episode"])
                replan = None
                if plan and product == "script.final":
                    from little_crew.agent.manuscript import long_prose
                    manuscript = long_prose(raw_text) and request.get("shotMode") == "storyboard"
                    if manuscript:
                        request = dict(request)
                        for field in ("productionSeconds", "productionShotTarget", "productionSceneTarget",
                                      "shotLayout", "shotLayoutBasis"):
                            request.pop(field, None)
                    if "source" in node:
                        revised = {**request, "script": raw_text.strip() if manuscript else script_source(text_artifacts.restore(product, updated))}
                        if manuscript:
                            revised.pop("productionScenes", None)
                        revised.pop("shotLayoutBasis", None)
                        next_plan = build_engine_plan(revised)
                        if revised.get("shotLayout"):
                            revised["shotLayoutBasis"] = next_plan["storyboardBasis"]
                        replan = {"request": revised, "plan": next_plan}
                    else:
                        replan = reconcile_preproduction(request, plan, final_script=updated)
                        if manuscript and replan is None:
                            replan = {"request": request, "plan": build_engine_plan(request)}
                revision = text_artifacts.write_revision(root, scope, updated, "")
                return 200, {"revisionId": revision, "value": updated, "replan": replan}
            origin = body.get("revisionId")
            if origin is not None:
                record = text_artifacts.read_revision(root, scope, origin)
                value, run_id = record["value"], record["origin"]
            else:
                ids = body.get("runIds", [])
                if not isinstance(ids, list) or len(ids) > 25 or any(not isinstance(key, str) for key in ids):
                    raise ValueError("产物来源无效")
                for run_id in ids:
                    run = self.runs.get(run_id)
                    if board and run and run.workflow_board and run.workflow_board != board:
                        continue
                    item = (run.result or {}).get("nodes", {}).get(node["id"], {}) if run and run.kind == "engine-workflow" else {}
                    if (item.get("status") == "ready" and item.get("type") == product and isinstance(item.get("value"), dict)
                            and ("base" not in body or item["value"] == body["base"])):
                        value = item["value"]
                        break
                else:
                    base = body.get("base")
                    if product in text_artifacts.SCRIPT_TYPES:
                        value = text_artifacts.script_for_edit(base, scope["episode"])
                    elif isinstance(base, dict):
                        # Older canvas snapshots may retain the artifact after the matching run is pruned.
                        text_artifacts.restore(product, base)
                        value = base
                    else:
                        raise ValueError("找不到可编辑的文字版本，请刷新画布")
                    run_id = ""
            if "changes" not in body and "removeIndices" not in body:
                return 200, {"fields": text_artifacts.editable_fields_meta(product, value), "runId": run_id}
            updated = text_artifacts.apply_text_edit(
                product, value, body.get("changes"), remove_indices=body.get("removeIndices")
            )
            replan = None
            if plan and product == "shot.list" and plan.get("shotMode") == "storyboard":
                replan = reconcile_storyboard(request, plan, {"value": updated})
            elif plan and product == "script.final" and "source" in node:
                revised = {**request, "script": script_source(text_artifacts.restore(product, updated))}
                if plan.get("shotMode") == "storyboard":
                    revised["productionScenes"] = updated["scenes"]
                    if revised.get("shotLayout"):
                        revised["shotLayoutBasis"] = plan["storyboardBasis"]
                replan = {"request": revised, "plan": build_engine_plan(revised)}
            elif plan and product == "script.final":
                replan = reconcile_preproduction(request, plan, final_script=updated)
            elif plan and product == "character.sheet":
                replan = reconcile_preproduction(request, plan, character_sheet=updated)
            extra = {}
            if product == "shot.list":
                from little_crew.runtime.episode_continuity import hashes
                from little_crew.runtime.shot_execution import storyboard
                extra.update(shotHashes=hashes(updated["shots"]), executionPlans=storyboard(updated["shots"]))
            if body.get("previewOnly") is True:
                if product != "shot.list":
                    raise ValueError("仅镜头表支持预览镜头修改。")
                before = hashes(value["shots"])
                after = extra["shotHashes"]
                changed = [key for key in dict.fromkeys([*before, *after]) if before.get(key) != after.get(key)]
                return 200, {"changed": changed, "shotHashes": after, "replan": replan}
            revision = text_artifacts.write_revision(root, scope, updated, run_id)
            return 200, {"revisionId": revision, "value": updated, "replan": replan, **extra}
        except (OSError, ValueError, TypeError, KeyError) as exc:
            return 400, {"error": str(exc)}


    return None
