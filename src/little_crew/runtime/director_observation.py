"""Inspect the live board and resolve current evidence."""
from __future__ import annotations

from typing import Any
from typing import Mapping
from little_crew.runtime import crew_lineage
from little_crew.runtime import director_dialogue
from little_crew.runtime import director_policy
from little_crew.runtime import series_bible
from little_crew.runtime import series_budget
from little_crew.runtime.engine_canvas import build_engine_plan
from little_crew.runtime.engine_canvas import digest
from little_crew.runtime.engine_canvas import workflow_board_identity
from little_crew.runtime.engine_canvas import workflow_input_versions
from little_crew.runtime.director_proposal import (
    _check_director_access,
)


class CanvasObservation:
    def _canvas_runs(self, context: Mapping[str, Any], plan: dict, runs=None) -> list[tuple[Any, bool]]:
        board = workflow_board_identity(context, plan["episodeId"])
        scope = digest([context.get("seriesKey"), plan["hash"]])
        ordered = self._runs.all() if runs is None else runs
        return [(run, run.workflow_scope == scope) for run in ordered
                if (run.workflow_board == board if run.workflow_board else run.workflow_scope == scope)]

    def _node_records(self, context: Mapping[str, Any], plan: dict, runs=None):
        plan_nodes = {n["id"]: n for n in plan["nodes"]}
        candidates = {key: node["artifact"] for key, node in plan_nodes.items()}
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
        latest = {}
        owners = {}
        for run, same_plan in runs:
            for node_id, record in (run.result or {}).get("nodes", {}).items():
                if node_id not in candidates or record.get("type", candidates[node_id]) != candidates[node_id]:
                    continue
                version = record.get("inputVersion")
                edit = context.get("edits", {}).get(node_id) or {}
                revision = edit.get("mediaRevision") or edit.get("textRevision")
                if revision and (record.get("mediaRevision") or record.get("textRevision")) != revision:
                    continue
                current = bool(revision) or (version == versions.get(node_id) if version else same_plan)
                if current:
                    if node_id in latest:
                        continue
                    if self._quality_cache and candidates[node_id] == "shot.image" and record.get("mediaRevision"):
                        from little_crew.runtime.visual_comparison import with_opinion
                        board = workflow_board_identity(context, plan["episodeId"])
                        record = with_opinion(self._quality_cache(), board, dict(plan_nodes[node_id], output="shot.image"), record)
                    latest[node_id] = record
                    owners[node_id] = run
                elif record.get("status") == "ready":
                    archived.append((node_id, record, run, False))
        stale = crew_lineage.stale_inputs(latest, obsolete={key for key, *_ in archived})
        for node_id, record in latest.items():
            if node_id in stale:
                yield node_id, {**record, "staleInputs": stale[node_id]}, owners[node_id], False
            else:
                yield node_id, record, owners[node_id], True
        yield from archived

    def current_media(self, context, plan, node):
        """Pin one verified canvas result when the catalog has no direct port for it."""
        from little_crew.runtime.node_workflow_media import media_path

        if not self._media_root:
            return None
        kind = node["engine"]
        suffix = {"image": ".png", "video": ".mp4"}[kind]
        for key, record, _, current in self._node_records(context, plan):
            if key != node["id"]:
                continue
            value = record.get("value")
            if not current or record.get("status") != "ready" or not isinstance(value, dict):
                return None
            url = value.get(kind)
            if not isinstance(url, str) or not url.startswith("/v1/workflow-media/") or not url.endswith(suffix):
                return None
            try:
                media_path(self._media_root(), url)
            except (ValueError, OSError):
                return None
            return {"kind": kind, "url": url, "name": node["title"] + "（当前版本）"}
        return None

    def service_ready(self, key: str) -> bool:
        try:
            return self._probe_service is not None and self._probe_service(key) is True
        except (OSError, ValueError):
            return False

    def observe(self, context: Mapping[str, Any], plan: dict) -> dict:
        request = context["request"]
        nodes = {node["id"]: node["artifact"] for node in plan["nodes"]}
        runs = self._canvas_runs(context, plan)
        latest: dict[str, Any] = {}
        for node_id, result, run, current in self._node_records(context, plan, runs):
            if node_id not in latest:
                record = {key: result[key] for key in ("status", "error", "evidence", "cacheHit", "seconds", "costCny", "staleInputs")
                          if key in result} | {"runId": run.run_id} | ({"previousPlan": True} if not current else {})
                edit = context.get("edits", {}).get(node_id) or {}
                if (current and result.get("status") == "ready" and not result.get("staleInputs")
                        and not any(edit.get(k) for k in ("textRevision", "mediaRevision", "adoptReference"))):
                    handoff = result.get("handoff")
                    if isinstance(handoff, dict):
                        from little_crew.runtime.crew_coordination import for_director
                        if routes := for_director(handoff, node_id, nodes):
                            record["crewReturns"] = routes
                    check = handoff.get("selfCheck") if isinstance(handoff, dict) else None
                    if isinstance(check, dict) and check.get("status") == "attention" and isinstance(check.get("detail"), str):
                        record["crewAttention"] = check["detail"][:120]
                    fit = handoff.get("productionFit") if isinstance(handoff, dict) else None
                    note = fit.get("recommendation") if isinstance(fit, dict) else None
                    if isinstance(note, dict) and note.get("kind") in ("verify", "coordinate", "adjust", "preserve"):
                        record["crewAdvice"] = {key: str(note.get(key) or "")[:120] for key in ("kind", "basis", "action")}
                if nodes.get(node_id) == "previs.layouts" and isinstance(result.get("value"), list):
                    record["shotIds"] = [entry.get("shotId") or (entry.get("layout") or {}).get("shotId")
                                         for entry in result["value"]
                                         if isinstance(entry, dict) and (entry.get("shotId") or (entry.get("layout") or {}).get("shotId"))]
                value = result.get("value")
                if current and isinstance(value, dict) and result.get("status") == "ready":
                    if nodes.get(node_id) == "shot.video":
                        from little_crew.runtime.video_repair import guidance
                        if rows := guidance(value, result.get("repairCheck")):
                            record["crewAttention"] = " ".join(r["label"] + " · " + r["action"] for r in rows[:2])[:120]
                    for key in ("visualReview", "consistencyReview"):
                        review = value.get(key)
                        if isinstance(review, dict) and review.get("verdict") in ("pass", "revise", "reject", "unverified"):
                            record[key] = {"verdict": review["verdict"], "model": review.get("model"),
                                           "findingCount": len(review.get("findings") or [])}
                            if key == "visualReview" and nodes.get(node_id) == "shot.video":
                                from little_crew.runtime.video_repair import advisory_pass
                                if advisory_pass(review):
                                    record[key].update(action="keep", advisories=True)
                            if key == "visualReview" and (review.get("contract") or {}).get("scoring"):
                                from little_crew.runtime.frame_acceptance import assess
                                assessment = assess(review, review["contract"], review.get("secondOpinion"))
                                record[key].update(score=(assessment.get("rating") or {}).get("score"),
                                                   threshold=review["contract"]["scoring"].get("threshold"),
                                                   action=assessment["action"], strict=assessment["strict"])
                                if assessment.get("advisories"):
                                    record[key]["advisories"] = assessment["advisories"]
                latest[node_id] = record
        budget = {}
        if context.get("seriesKey"):
            series_dir = self._series_dir({"seriesKey": context["seriesKey"]})
            try:
                budget = series_budget.snapshot(series_bible.load(series_dir, strict=True))
            except (OSError, ValueError):
                budget = {"status": "unavailable"}
        active = {key for run, _ in runs if run.state == "running" for key in run.active_node_ids if key in nodes}
        pending = {key for run, _ in runs if run.state == "pending" for key in run.active_node_ids}
        for run, _ in runs:
            if run.state in ("running", "pending"):
                for key in run.active_node_ids:
                    latest.get(key, {}).pop("crewAdvice", None)
                    latest.get(key, {}).pop("crewAttention", None)
                    latest.get(key, {}).pop("crewReturns", None)
        for record in latest.values():
            if "crewReturns" in record:
                eligible = [r for r in record["crewReturns"] if r["nodeId"] not in active and r["nodeId"] not in pending
                            and latest.get(r["nodeId"], {}).get("status") == "ready"
                            and not latest[r["nodeId"]].get("previousPlan") and not latest[r["nodeId"]].get("staleInputs")]
                if eligible:
                    record["crewReturns"] = eligible
                else:
                    record.pop("crewReturns")
        visible_runs = sorted(runs, key=lambda entry: entry[0].state not in {"running", "pending"})[:12]
        by_artifact: dict[str, int] = {}
        for artifact in nodes.values():
            by_artifact[artifact] = by_artifact.get(artifact, 0) + 1
        return {"planHash": plan["hash"], "script": request.get("script", "")[:800], "sceneCount": plan["sceneCount"],
                "shotCount": plan["shotCount"] if nodes or request.get("script") else 0,
                "nodeCount": len(nodes), "byArtifact": by_artifact, "style": request.get("style", ""),
                "readyCount": sum(item.get("status") == "ready" and not item.get("previousPlan")
                                  and not item.get("staleInputs") and key not in active
                                  for key, item in latest.items()),
                "retainedCount": sum(bool(item.get("previousPlan") or item.get("staleInputs")) for item in latest.values()),
                "failedCount": sum(item.get("status") == "failed" and not item.get("previousPlan")
                                   and not item.get("staleInputs") and key not in active for key, item in latest.items()),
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

    def model_offer(self, body: Mapping[str, Any], *, attachments: list[dict] | None = None,
                    followup: dict | None = None) -> dict:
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
        profile = director_policy.limits(mode, client)
        provider_hash = director_dialogue.provider_hash(client)
        if body.get("expectedProviderHash") and body["expectedProviderHash"] != provider_hash:
            raise ValueError("调度模型的服务配置已变更，请重新选择并确认。")
        effort = director_dialogue.reasoning_effort(client.model_id, body.get("reasoningEffort"), mode=mode)
        key = self._offer_model(context, plan["hash"], model=client.model_id, message=message.strip(),
                                history=history, provider_hash=provider_hash,
                                brief=body.get("brief"), effort=effort, references=attachments or [], mode=mode,
                                local_hint=str(body.get("localHint") or "")[:500],
                                workflow_version=2 if body.get("workflowVersion") == 2 else 1, followup=followup, profile=profile)
        return {"id": key, "modelId": client.model_id, "model": client.spec.display_name, "reasoningEffort": effort,
                "maxRounds": profile.rounds, "maxOutputTokens": profile.output_tokens, "maxInputTokens": profile.input_tokens, "directorMode": mode,
                "maxCostCny": None, "planHash": plan["hash"]}
