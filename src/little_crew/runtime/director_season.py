"""Season planning across local boards. Only the workspace can confirm dispatch."""
import json
from time import time
from uuid import uuid4

from little_crew.runtime import series_bible, series_characters, series_continuity, series_profiles
from little_crew.runtime.director_journal import encode
from little_crew.runtime.director_policy import redact
from little_crew.runtime.engine_canvas import digest
from little_crew.runtime.node_workflow_media import media_path


_GOALS = {"storyboard": "shot.list", "characters": "character.sheet", "scenes": "scene.library",
          "script": "script.final", "frames": "shot.image"}
_FIELDS = {"seriesKey", "boardId", "request", "edits", "continuityEdits", "previsEdits", "seasonId", "skipEditing"}


def _inspect(plan, observation):
    active = [r for r in observation["runs"] if r["state"] in {"pending", "running"}]
    running = {key for r in active for key in r["activeNodeIds"]}
    records = observation["nodes"]
    latest = next((r for r in observation["runs"] if not r["previousPlan"]), {})
    interrupted = latest.get("state") in {"interrupted", "unknown"}
    ready, stale, failed, waiting = [], [], [], []
    for node in plan["nodes"]:
        key = node["id"]
        if key in running:
            continue
        row = records.get(key, {})
        if row.get("previousPlan"):
            stale.append(node)
        elif row.get("status") == "failed":
            failed.append(node)
        elif row.get("status") == "ready" or node.get("source"):
            ready.append(key)
        else:
            waiting.append(node)
    pending = failed or stale or waiting
    focus = pending[0] if pending else None
    issue = ""
    if interrupted:
        issue = "上次任务中断或结果未知，请先在本集核对运行记录"
    elif failed:
        issue = str(redact(records[failed[0]["id"]].get("error") or "执行失败"))[:150]
    elif stale:
        issue = "输入已变，保留的旧产物未计入进度"
    detail = {"interrupted": interrupted, "total": len(plan["nodes"]), "ready": len(ready), "failed": len(failed),
              "stale": len(stale), "staleTitles": [node["title"] for node in stale], "active": len(active), "shotCount": plan["shotCount"],
              "focus": focus["title"] if focus else "", "issue": issue,
              "locations": [{"id": item["id"], "name": item["location"], "version": item["version"]}
                            for item in plan.get("sceneBindings", [])]}
    return detail, ready, failed


def _frame_sources(context, plan, frames, ready):
    """Once the board is expanded, follow only live inputs of outstanding shots."""
    from little_crew.runtime.engine_canvas import effective_workflow
    if not frames or not all(n.get("shotIdentity") for n in frames):
        return None
    parents = {}
    for edge in effective_workflow(context, plan)["edges"]:
        parents.setdefault(edge["to"], set()).add(edge["from"])
    pending = [n["id"] for n in frames if n["id"] not in ready]
    needed = set()
    while pending:
        key = pending.pop()
        if key not in needed and key not in ready:
            needed.add(key)
            pending.extend(parents.get(key, ()))
    return needed


def _prepare(harness, context, plan, goal, observation, media_root=None):
    detail, ready, failed = _inspect(plan, observation)
    if detail["interrupted"]:
        raise ValueError(detail["issue"])
    if detail["active"]:
        raise ValueError("本集有任务在运行，请完成后再预览。")
    if goal == "frames":
        if failed or detail["stale"]:
            raise ValueError("有失败或过期的产物，请在本集核对后再继续。")
        frames = [n for n in plan["nodes"] if n["artifact"] == "shot.image" and not n.get("freeCreation")]
        if not frames and "shot.image" not in (context["request"].get("products") or []):
            raise ValueError("本集没有首帧计划。")
        needed = _frame_sources(context, plan, frames, ready)
        # Re-evaluate after each expansion. The next stage always has a fresh confirmation.
        target = next((n for kind in ("script.final", "character.sheet", "scene.library", "shot.list", "character.anchor_set",
                                      "scene.image", "prop.image", "shot.image")
                       for n in plan["nodes"] if n["artifact"] == kind and not n.get("freeCreation")
                       and ":manual-" not in n["id"] and n["id"] not in ready
                       and (needed is None or kind not in ("character.anchor_set", "scene.image", "prop.image")
                            or n["id"] in needed)), None)
        if not target:
            from little_crew.runtime.director_followup import frame_progress
            issue = frame_progress(harness, context, context["request"].get("productionShotTarget", 0), media_root)
            raise ValueError(issue or "首帧已核验，已跳过。")
    elif goal == "failed":
        if not failed:
            raise ValueError("本集没有需要重试的失败节点。")
        target = failed[0]
    else:
        candidates = [n for n in plan["nodes"] if n["artifact"] == _GOALS[goal]]
        if len(candidates) != 1:
            raise ValueError("未找到唯一的目标节点，请打开本集检查画布。")
        target = candidates[0]
    if target["id"] in ready:
        raise ValueError("目标已就绪，已跳过。")
    action = {"op": "retry" if goal == "failed" else "run", "scope": "node", "target": target["id"]}
    if goal == "frames" and target["artifact"] == "shot.image":
        pending = [node["id"] for node in frames if node["id"] not in ready and node.get("shotIdentity")
                   and ":manual-" not in node["id"]]
        if len(pending) > 1 and target["id"] in pending:
            action["targets"] = pending
    card = harness.propose({"message": "小导整季调度", "context": context}, change_action=action, from_model=True)
    if card.get("kind") != "proposal":
        raise ValueError("需要先在该集处理前置条件。")
    proposal = harness.detach(card["id"])
    if not proposal.workflow or proposal.workflow.get("target") != target["id"] or card["op"] != action["op"]:
        raise ValueError("目标已变化，请单独检查本集。")
    preview = {k: card[k] for k in ("affected", "cost", "risks")}
    preview["target"] = f"首帧 · {len(action['targets'])} 镜" if action.get("targets") else target["title"]
    signature = digest([proposal.workflow, preview, observation["nodes"], observation["runs"]])
    return preview, signature, card["id"], proposal


def _lookup(db, session, ticket, binding):
    row = db.execute("SELECT * FROM season_tickets WHERE ticket=? AND session=?", (ticket, session)).fetchone()
    if not row or row["binding"] != binding:
        raise ValueError("确认与当前画布或目标不匹配，请重新预览。")
    if row["result"]:
        result = json.loads(row["result"])
        if result.get("runId"):
            return row, result
        raise ValueError("已提交过该请求，请刷新查看运行记录。")
    if row["expires"] <= time():
        raise ValueError("确认已过期，请重新预览。")
    return row, None


def _profile_versions(plan, edits):
    # Report only identity and version. Voice settings and prompts stay in the node.
    versions = {}
    for node in plan["nodes"]:
        edit = edits.get(node["id"], {})
        if edit.get("adoptReference") or edit.get("referenceAudio"):
            continue
        profiles = []
        if "voiceBindings" in edit:
            profiles.extend(series_profiles.voice_map(edit["voiceBindings"], edit.get("voiceModel", "")).values())
        if "styleBinding" in edit:
            visual = {}
            series_profiles.apply(node, edit, visual)
            if visual.get("styleBinding"):
                profiles.append(visual["styleBinding"])
        for row in profiles:
            key = (row["kind"], row["name"], row["revision"])
            versions[key] = versions.get(key, 0) + 1
    return [{"kind": k, "name": n, "revision": rev, "count": count}
            for (k, n, rev), count in versions.items()]


def _asset_review(series, media, plan, edits):
    """Inspect candidates with the runtime matcher. Never infer a completed binding from a suggestion."""
    targets = [node for node in plan["nodes"] if node.get("seriesReference", {}).get("identity")]
    if not targets:
        return []
    catalog = series_bible.load(series / "assets", strict=True).get("assets", {})
    approved = series_characters.list_assets(series, media)
    summaries = []
    for node in targets:
        key = node["seriesReference"]
        product = node["artifact"]
        edit = edits.get(node["id"], {})
        row = {"node": node["id"], "title": node["title"], "type": product}
        summaries.append(row)
        if edit.get("seriesAssetId"):
            chosen = next((a for a in approved if a["id"] == edit["seriesAssetId"]), None)
            if not chosen and isinstance(edit["seriesAssetId"], str) and len(edit["seriesAssetId"]) == 64:
                from little_crew.runtime.series_assets import archived_characters
                try:
                    chosen = archived_characters(series, [edit["seriesAssetId"]])[edit["seriesAssetId"]]
                except ValueError:
                    chosen = None
            if chosen:
                row.update(mode="selected", source=chosen["episode"], revision=chosen["version"])
            else:
                row.update(mode="unavailable")
            continue
        images = edit.get("referenceImages") or ([edit["referenceImage"]] if edit.get("referenceImage") else [])
        if images:
            try:
                if not isinstance(images, list) or len(images) > 8 or any(not isinstance(x, str) for x in images):
                    raise ValueError("无效的图片引用")
                for image in images:
                    media_path(media, image)
            except (ValueError, OSError):
                row["mode"] = "unavailable"
            else:
                row["mode"] = "selected"
            continue
        if edit.get("inputMode") == "manual" and not key.get("locationId"):
            row["mode"] = "manual"
            continue
        if isinstance(edit.get("prompt"), str) and edit["prompt"] and edit.get("seriesPromptHash") != digest(edit["prompt"]):
            key = {**key, "style": series_continuity.name_key(edit["prompt"])}
        visual = {}
        series_profiles.apply(node, edit, visual)
        key = {**key, "style": series_profiles.reference_style(key["style"], visual.get("visualBible"))}
        try:
            match = series_continuity.resolve(series, media, product, key, approved, catalog=catalog)
        except ValueError:
            row["mode"] = "unavailable"
            continue
        if not match:
            row["mode"] = "new"
            continue
        variant = not match["exact"] or (not key.get("locationId") and
                                         any(edit.get(k) for k in ("sourceText", "width", "height", "viewGrid")))
        row.update(mode="variant" if variant else "reusable", source=match.get("episode"))
        if key.get("change"):
            row["change"] = key["change"][:80]
    return summaries


def goal_scope(request):
    fields = ("episodeId", "script", "sharedBrief", "productionShotTarget", "productionSeconds", "style", "frameDefaults")
    if "episodeArc" in request:
        fields += ("episodeArc",)
    return digest([request.get(k) for k in fields])


def _record_frames(sessions, session, request, verified, *, usable=False):
    """Track verified episode receipts without treating plan creation as finished production."""
    code = request["episodeId"]
    with sessions._lock, sessions.journal.connect(write=True) as db:
        for goal in db.execute("SELECT * FROM goals WHERE session=? AND phase='paused'", (session,)).fetchall():
            detail = json.loads(goal["detail"])
            targets = detail.get("seasonTargets") or {}
            if code not in targets:
                continue
            done = set(detail.get("verifiedEpisodes", []))
            kept = set(detail.get("usableEpisodes", []))
            before = done.copy(), kept.copy()
            done.discard(code)
            kept.discard(code)
            if targets[code] == goal_scope(request):
                if verified:
                    done.add(code)
                elif usable:
                    kept.add(code)
            if before == (done, kept):
                continue
            ready = done | kept
            detail.update(verifiedEpisodes=sorted(done), usableEpisodes=sorted(kept),
                          reason=f"首帧可继续制作 {len(ready)}/{len(targets)} 集，其中严格通过 {len(done)} 集。")
            sessions._goal_transition(db, goal, "completed" if ready == set(targets) else "paused", detail=detail)


def season_action(sessions, session, body, *, media_root):
    op, context = body.get("op"), body.get("context")
    if op not in ("inspect", "chain-status", "chain-pause"):
        with sessions.journal.connect() as db:
            owner = json.loads(sessions._session(db, session)["context"])
        if owner.get("directorScope", "auto") not in ("auto", "season"):
            raise ValueError("整季提交需要先将小导的操作范围切到本季或自动。")
    if isinstance(op, str) and op.startswith("chain-"):
        from little_crew.runtime.production_chain import chain_action
        return chain_action(sessions, session, body, media_root)
    if op not in ("inspect", "preview", "dispatch") or not isinstance(context, dict) or set(context) - _FIELDS:
        raise ValueError("整季操作或画布快照无效。")
    board, request = context.get("boardId"), context.get("request")
    if not isinstance(board, str) or not board or not isinstance(request, dict):
        raise ValueError("缺少分集画布。")
    journal = sessions.journal
    with journal.connect() as db:
        row = sessions._session(db, session)
        project = row["project"]
        if context.get("seriesKey") != project or json.loads(row["context"]).get("seriesKey") != project:
            raise ValueError("只能统筹当前系列。")
        from little_crew.runtime.director_scope import require_board
        require_board(json.loads(row["context"]), context)
    plan, version = sessions._canvas(project, request.get("episodeId"), context)
    if plan["hash"] != body.get("confirmedHash"):
        raise ValueError("画布版本已变化，请先打开本集更新计划。")
    info = {"boardId": board, "episodeId": plan["episodeId"], "planVersion": version}
    harness = sessions.harness
    if op == "inspect":
        detail, ready, _ = _inspect(plan, harness.observe(context, plan))
        if context["request"].get("sharedBrief") and not detail["active"]:
            from little_crew.runtime.director_followup import frame_progress
            counts = {}
            detail["frameIssue"] = frame_progress(harness, context, context["request"].get("productionShotTarget", 0),
                                                  media_root, counts=counts) or ""
            detail["framesUsable"] = bool(counts and counts["usable"] == counts["total"])
            if counts:
                detail["frameMetrics"] = counts
        if context["request"].get("sharedBrief"):
            current = not (detail["failed"] or detail["stale"] or detail["interrupted"] or detail["active"])
            _record_frames(sessions, session, context["request"], current and detail.get("frameIssue") == "",
                           usable=current and detail.get("framesUsable", False))
        series = sessions._series_dir({"seriesKey": project})
        edits = context.get("edits") or {}
        assets = _asset_review(series, media_root, plan, edits)
        if detail["stale"] and context["request"].get("sharedBrief"):
            from little_crew.runtime.production_chain import _limits
            from little_crew.runtime.production_usage import estimate
            try:
                scope = _limits({**context, "edits": edits}, plan)
            except ValueError:
                pass  # Other production modes have no continuous first-frame estimate.
            else:
                detail["afterRefresh"] = estimate(series, media_root, {**context, "edits": edits}, plan,
                                                  ready, scope, assets=assets)
        return {**info, **detail, "assetReview": assets,
                "profileVersions": _profile_versions(plan, edits)}

    goal = body.get("goal")
    if not isinstance(goal, str) or goal not in {*_GOALS, "failed"}:
        raise ValueError("请选择支持的整季目标。")
    binding = digest([context, goal, plan["hash"]])
    ticket = body.get("ticket")
    if op == "dispatch":
        if body.get("confirmed") is not True or body.get("automatic") or not isinstance(ticket, str):
            raise ValueError("请先在整季面板确认运行范围。")
        with journal.connect() as db:
            _, result = _lookup(db, session, ticket, binding)
            if result:
                return result

    preview, signature, key, proposal = _prepare(harness, context, plan, goal, harness.observe(context, plan), media_root)
    event = {**info, "goal": goal, "target": preview["target"], "cost": preview["cost"]}
    if op == "preview":
        ticket = uuid4().hex
        with journal.connect(write=True) as db:
            db.execute("DELETE FROM season_tickets WHERE expires<? AND (run_id IS NULL OR observed=1)", (time() - 86400,))
            db.execute("INSERT INTO season_tickets (ticket,session,binding,signature,expires) VALUES (?,?,?,?,?)",
                       (ticket, session, binding, signature, time() + 900))
            journal.append(db, session, {**event, "kind": "season-preview", "ticket": ticket,
                                         "nodes": [n["id"] for n in preview["affected"]]})
        return {**info, **preview, "ticket": ticket}

    # Reserve before leaving SQLite. Never replay a submission of uncertain outcome.
    with journal.connect(write=True) as db:
        row, result = _lookup(db, session, ticket, binding)
        if result:
            return result
        if row["signature"] != signature:
            raise ValueError("运行状态或费用已变化，请重新预览。")
        db.execute("UPDATE season_tickets SET result='{}' WHERE ticket=?", (ticket,))
        event.update(ticket=ticket, proposalId=key)
        journal.append(db, session, {**event, "kind": "season-confirm"})
    try:
        status, response = harness.apply({"context": context, "id": key, "confirmed": True},
                                         prepared=proposal, manual_confirmation=True)
        if status != 202 or not response.get("runId"):
            raise ValueError(str(response.get("error") or "未取得运行编号，请检查本集任务。"))
    except Exception as exc:
        journal.emit(session, {**event, "kind": "season-error", "error": str(exc)[:200]})
        raise
    result = {**info, "runId": response["runId"], "nodeScope": response.get("nodeScope")}
    with journal.connect(write=True) as db:
        db.execute("UPDATE season_tickets SET result=?, run_id=? WHERE ticket=?",
                   (encode(result), result["runId"], ticket))
        journal.append(db, session, {**event, "kind": "season-dispatch", "runId": result["runId"]})
        # A small local run can finish before the dispatch handler receives its ID.
        sessions.record_season_result(db, result["runId"])
    return result
