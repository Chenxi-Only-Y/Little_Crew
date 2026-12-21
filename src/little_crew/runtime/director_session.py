"""Local director session protocol. Production execution stays in DirectorHarness."""

from __future__ import annotations

from little_crew.agent.production_limits import MAX_DIRECTOR_ATTACHMENTS, MAX_DIRECTOR_MESSAGE, MAX_EPISODE_SCRIPT, MAX_SERIES_SCRIPT

import json
import re
from dataclasses import asdict
from dataclasses import replace
from pathlib import Path
from threading import Event
from threading import RLock
from threading import Thread
from time import monotonic
from time import time
from uuid import uuid4
from little_crew.agent.workbench_director import mentioned_nodes
from little_crew.runtime import director_batch
from little_crew.runtime import director_followup, director_learning
from little_crew.runtime import director_context as ctx
from little_crew.runtime import director_conversation
from little_crew.runtime import director_policy
from little_crew.runtime import director_retrieval
from little_crew.runtime.director_harness import DirectorBlocked
from little_crew.runtime.director_harness import DirectorHarness
from little_crew.runtime.director_harness import Proposal
from little_crew.runtime.director_harness import _check_director_access
from little_crew.runtime.director_harness import _context_digest
from little_crew.runtime import director_scope, director_pending
from little_crew.runtime.director_journal import DirectorJournal
from little_crew.runtime.director_journal import encode
from little_crew.runtime.crew_bus import CrewBus
from little_crew.runtime.engine_canvas import CATALOG
from little_crew.runtime.engine_canvas import build_engine_plan
from little_crew.runtime.engine_canvas import digest
from little_crew.runtime.engine_canvas import workflow_board_identity
from little_crew.runtime.director_session_types import (
    SessionConflict,
    SessionMissing,
    _ID,
    _PENDING_LIMIT,
    _Stopped,
    selected_director_mode,
)
from little_crew.runtime.director_goals import (
    GoalLifecycle,
)
from little_crew.runtime.director_session_context import (
    SessionContext,
)
from little_crew.runtime.director_model_job import (
    ModelJobs,
)

class DirectorSessions(GoalLifecycle, SessionContext, ModelJobs):
    def __init__(self, directory: Path, harness: DirectorHarness, series_dir, runs, *, media_root=None) -> None:
        self._media_root = media_root
        self.journal = DirectorJournal(directory / "director-sessions.sqlite3")
        self.harness = harness
        self._series_dir = series_dir
        self._runs = runs
        self._lock = RLock()
        self._active: dict[tuple[str, str], Event] = {}
        self._queued: dict[str, list[dict]] = {}
        self.crew = CrewBus(self, SessionConflict)
        self.chain_workers = set()

    @staticmethod
    def _goal(db, action_id):
        return db.execute("SELECT * FROM goals WHERE action_id = ?", (action_id,)).fetchone()
    @staticmethod
    def _session(db, session_id: str):
        row = db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if row is None:
            raise SessionMissing("找不到小导会话。")
        return row

    @staticmethod
    def _action(db, session_id: str, action_id: object):
        row = db.execute("SELECT * FROM actions WHERE session = ? AND id = ?", (session_id, action_id)).fetchone()
        if row is None:
            raise SessionMissing("找不到这项确认。")
        return row

    @staticmethod
    def _key(value: object) -> str:
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError("幂等键无效。")
        return value

    def _canvas(self, project: str, episode: str, context: object) -> tuple[dict, str]:
        if not isinstance(context, dict) or not isinstance(context.get("request"), dict) or not isinstance(context.get("edits"), dict):
            raise ValueError("画布快照无效。")
        director_scope.validate(context)
        if "editingBackend" in context and context["editingBackend"] not in ("none", "jianying", "openfilm"):
            raise ValueError("剪辑工具无效，请重新选择。")
        if context.get("seriesKey") is not None:
            if context["seriesKey"] != project:
                raise ValueError("会话与画布所属项目不一致。")
            self._series_dir({"seriesKey": project})
        plan = build_engine_plan(context["request"])
        if plan["episodeId"] != episode:
            raise ValueError("请切回会话对应的分集。")
        workflow_board_identity(context, episode)
        ids = {node["id"] for node in plan["nodes"]}
        if set(context["edits"]) - ids or any(not isinstance(edit, dict) for edit in context["edits"].values()):
            raise SessionConflict("画布节点已变化，请刷新会话。")
        return plan, ctx.plan_version(context)

    def create(self, body: dict) -> dict:
        project, episode, mode = body.get("projectId"), body.get("episodeId"), body.get("mode", "propose")
        if not all(isinstance(value, str) and _ID.fullmatch(value) for value in (project, episode)):
            raise ValueError("需要有效的项目和分集。")
        if mode not in ("propose", "execute"):
            raise ValueError("会话模式无效。")
        session_id = body.get("sessionId")
        with self._lock, self.journal.connect(write=True) as db:
            if session_id:
                row = self._session(db, self._key(session_id))
                if (row["project"], row["episode"]) != (project, episode):
                    raise SessionConflict("会话所属项目或分集已经变化。")
                previous = json.loads(row["context"])
                context = body.get("context", previous)
                plan, canvas_hash = self._canvas(project, episode, context)
                if previous.get("boardId") and previous["boardId"] != context.get("boardId"):
                    raise SessionConflict("会话所属画布已经变化。")
                if previous.get("seasonId", "S01") != context.get("seasonId", "S01"):
                    raise SessionConflict("会话所属季已变化，请重新打开小导。")
                changed = canvas_hash != ctx.plan_version(previous)
                if changed and body.get("expectedPlanVersion") != row["version"]:
                    raise SessionConflict("会话中的计划已经变化，请刷新。")
                version = digest([canvas_hash, uuid4().hex]) if changed else row["version"]
                db.execute("UPDATE sessions SET mode = ?, version = ?, context = ? WHERE id = ?",
                           (mode, version, encode(context), session_id))
                if (mode, version) != (row["mode"], row["version"]):
                    self.journal.append(db, session_id, {"kind": "sync", "mode": mode, "planVersion": version})
                for waiting in db.execute("SELECT * FROM goals WHERE session=? AND phase='waiting_canvas'", (session_id,)).fetchall():
                    detail = json.loads(waiting["detail"])
                    if director_followup.expected_canvas(previous, context, plan, detail):
                        self._goal_transition(db, waiting, "ready" if waiting["follow_up"] else "completed", version=version)
                    elif changed:
                        self._goal_transition(db, waiting, "paused", detail={**detail, "reason": "画布已经改到其他版本"})
            else:
                session_id = uuid4().hex
                context = body.get("context", {"request": {"episodeId": episode, "manual": True}, "edits": {}})
                _, canvas_hash = self._canvas(project, episode, context)
                version = digest([canvas_hash, session_id])
                db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?)",
                           (session_id, project, episode, mode, version, encode(context)))
                self.journal.append(db, session_id, {"kind": "session", "projectId": project, "episodeId": episode,
                                                     "mode": mode, "planVersion": version})
        with self._lock, self.journal.connect(write=True) as db:
            self.crew.sync(db, self._session(db, session_id))
            goal_rows = db.execute("SELECT * FROM goals WHERE session=? AND phase IN ('thinking','waiting_run')",
                                   (session_id,)).fetchall()
            for goal in goal_rows:
                if goal["phase"] == "thinking" and (session_id, goal["action_id"]) not in self._active:
                    self._goal_transition(db, goal, "paused", detail={"reason": "上次分析中断，等待用户继续"})
        for goal in goal_rows:
            if goal["phase"] == "waiting_run":
                self.run_finished(goal["run_id"])
        self._wake_goal(session_id)
        return self.state(session_id)

    def state(self, session_id: str) -> dict:
        with self._lock, self.journal.connect() as db:
            row = self._session(db, session_id)
            context = json.loads(row["context"])
            plan, _ = self._canvas(row["project"], row["episode"], context)
            version = row["version"]
            pending, running, unresolved = [], [], []
            for item in db.execute("SELECT id, status, version, card FROM actions WHERE session = ? AND status IN "
                                   "('pending', 'running', 'applying', 'dispatching') ORDER BY rowid", (session_id,)):
                if item["status"] == "pending":
                    pending.append({**json.loads(item["card"]), "stale": item["version"] != version})
                elif item["status"] == "running" and (session_id, item["id"]) in self._active:
                    running.append(item["id"])
                else:
                    unresolved.append({"id": item["id"], "state": item["status"]})
            latest = db.execute("SELECT COALESCE(MAX(seq), 0) FROM events WHERE session = ?", (session_id,)).fetchone()[0]
            recent = self._recent(db, session_id, 16)
            recent = sorted([*recent, *director_scope.season_turns(db, row, context)], key=lambda event: event["seq"])
            tasks = self._task_snapshots(db, session_id)
            presentation = self._presentation(db, session_id)
            goals = []
            for goal in db.execute("SELECT * FROM goals WHERE session=? ORDER BY rowid DESC LIMIT 8", (session_id,)):
                events = db.execute(
                    """SELECT payload FROM events WHERE session=? AND kind='goal-update'
                       AND json_extract(payload,'$.goalId')=? ORDER BY seq DESC LIMIT 8""", (session_id, goal["id"]),
                ).fetchall()
                timeline = [{key: event.get(key) for key in ("phase", "runId")}
                            for record in reversed(events) if (event := json.loads(record["payload"]))]
                rating=db.execute("SELECT vote,text,scope FROM director_feedback WHERE session=? AND goal=?",
                                  (session_id,goal["id"])).fetchone()
                goals.append({**({"feedback":dict(rating)} if rating else {}),"id": goal["id"], "phase": goal["phase"], "runId": goal["run_id"],
                              "stepActionId": goal["action_id"], "detail": json.loads(goal["detail"]), "timeline": timeline})
            proposals = [{"card": director_policy.redact(json.loads(item["card"])), "state": item["status"]}
                         for item in db.execute(
                             "SELECT card, status FROM actions WHERE session = ? AND status IN "
                             "('applied', 'apply-failed', 'failed', 'rejected', 'submitted', 'applying', 'dispatching') "
                             "ORDER BY rowid DESC LIMIT 32", (session_id,))
                         if json.loads(item["card"]).get("kind") == "proposal"]
            external = db.execute("SELECT expires FROM harness_links WHERE session=? AND expires>?",
                                  (session_id, time())).fetchone()
            plugins = dict(db.execute("SELECT client, expires FROM harness_plugins WHERE session=? AND expires>?",
                                      (session_id, time())))
            return {"id": session_id, "projectId": row["project"], "episodeId": row["episode"], "mode": row["mode"],
                    "planVersion": version, "snapshot": self._snapshot(context, plan, version), "pending": pending,
                    "running": running, "unresolved": unresolved, "recent": recent, "lastEventId": latest, "tasks": tasks,
                    "presentation": presentation, "proposals": list(reversed(proposals)), "goals": goals,
                    "crew": self.crew.snapshot(db, row, plan),
                    "externalPlugins": plugins, "legacyLinkExpiresAt": external["expires"] if external else None,
                    "externalLinkExpiresAt": max([*plugins.values(), external["expires"] if external else 0]) or None}
    @staticmethod
    def _check_pending_limit(db,row,replaced=0):
        count=db.execute("SELECT COUNT(*) FROM actions WHERE session=? AND version=? AND status='pending'",
                         (row["id"],row["version"])).fetchone()[0]
        if count-replaced>=_PENDING_LIMIT:
            raise ValueError("本会话待确认的操作较多，请先处理几项。")

    def _save_card(self, db, row, context: dict, card: dict, *, paid: bool = False, auto_start_model: bool = False,
                   workflow_automation: str | None = None) -> dict:
        proposal = self.harness.detach(card["id"])
        if not paid:
            director_scope.guard(context, proposal)
            actual_scope = ("work" if proposal.change["op"] == "register-asset" else
                            "season" if proposal.change["op"] == "production" else
                            "node" if context.get("directorScope") == "node" else "episode")
            card = {**card, "supportsSelection": proposal.supports_selection, "actionScope": actual_scope}
        if proposal.change["op"] in ("pause", "resume", "cancel") and proposal.change.get("runId"):
            # Preserve the exact run selected by control_run through the confirmation round trip.
            target_context = {**context, "runId": proposal.change["runId"]}
            if _context_digest(target_context) == proposal.snapshot:
                context = target_context
        if not card.get("scriptImport"):
            self._check_pending_limit(db,row)
        model_mode = proposal.change.get("directorMode")
        can_auto = paid and proposal.change.get("op") == "model-dialogue" and (
            model_mode == "chat" or (model_mode == "orchestration" and auto_start_model)
        )
        local_proposal = (not paid and (card.get("cost") or {}).get("status") == "local"
                          and not card.get("highRisk") and proposal.change.get("op") in {
                              "add", "edit", "link", "unlink",
                              "pause", "resume", "cancel", "render-previs", "stop-previs",
                          })
        risk = "low" if can_auto or local_proposal else "confirm"
        if workflow_automation is not None and not paid:
            op = proposal.change["op"]
            request = proposal.change.get("request")
            preview_nodes = []
            if isinstance(request, dict) and op != "production":
                before_nodes = build_engine_plan(context["request"])["nodes"]
                after_nodes = build_engine_plan(request)["nodes"]
                gates = set(CATALOG["gateArtifacts"])
                if ({node["artifact"] for node in before_nodes} & gates) - {node["artifact"] for node in after_nodes}:
                    raise DirectorBlocked("画布变更会移除独立审片或合规节点，无法执行。")
                existing = {node["id"] for node in before_nodes}
                preview_nodes = [{**{key: node[key] for key in ("id", "title", "position")}, "manual": request.get("manual") is True}
                                 for node in after_nodes
                                 if node["id"] not in existing]
            high = (bool(card.get("retryOf")) or op in {"remove", "production", "cancel", "download-master"}
                    or any(item.get("label") == "移除节点" for item in card["diff"])
                    or bool((proposal.workflow or {}).get("directorRequireReview")))
            high = high or bool((proposal.workflow or {}).get("repairFinding")) or bool(card.get("adjustment"))
            metered = (card.get("cost") or {}).get("status") != "local"
            canvas_only = op in {"add", "edit", "link", "unlink", "plan", "batch"} and proposal.workflow is None
            workflow = proposal.workflow or {}
            ordinary_run = (op == "run" and bool(workflow.get("target"))
                            and not any(workflow.get(k) for k in ("force", "downstream", "onlyTargets")))
            safe = canvas_only or op in {"run", "retry", "rework", "pause", "resume"}
            tier = "high" if high else "medium" if metered or not safe else "low"
            risk = "low" if tier == "low" else "confirm"
            card = {**card, "riskTier": tier, "highRisk": high, "workflowVersion": 2,
                    "requiresAuthorization": not (canvas_only or ordinary_run),
                    "autoRun": tier == "low" and (workflow_automation == "authorized" or
                                                 workflow_automation == "low" and (canvas_only or ordinary_run)),
                    "previewNodes": preview_nodes}
        if not paid and workflow_automation is not None:
            from little_crew.runtime.director_mission import stage_card
            if assignment:=stage_card(context,proposal,card):
                card["assignment"]=assignment
        if not paid and (warning := director_followup.coordination_warning(self.harness, context, proposal)):
            risk = "confirm"
            card.update(autoRun=False, autoApply=False, requiresAuthorization=True,
                        risks=[warning, *(card.get("risks") or ())])
            if card.get("riskTier") == "low":
                card["riskTier"] = "medium"
        if (card.get("crewSource") or card.get("draftOnly") or card.get("workflowOnly") or card.get("planOnly")
                or (proposal.workflow or {}).get("repairFinding")
                or (not paid and context.get("directorScope") in {"work", "season"})):
            risk = "confirm"
            card.update(autoRun=False, autoApply=False, requiresAuthorization=True)
        card = {**card, "risk": risk, "expectedPlanVersion": row["version"], "paid": paid, "controlRunId": context.get("runId")
                if proposal.change["op"] in ("pause", "resume", "cancel") else None}
        if proposal.change["op"] not in ("pause", "resume", "cancel"):
            from little_crew.runtime.story_bible import basis
            card["storyBasis"] = basis(context)
        if card.get("scriptImport"):
            target=proposal.change["target"]
            if db.execute("SELECT 1 FROM actions WHERE session=? AND status IN ('applying','dispatching') "
                          "AND json_extract(card,'$.scriptImport')=1 AND json_extract(proposal,'$.change.target')=?",
                          (row["id"],target)).fetchone():
                raise ValueError("上一次终稿仍在等待画布回执，请先核对结果。")
            old_imports=director_pending.replace_import(self,db,row,target)
            if old_imports:
                card["discardedIds"]=old_imports
        # Auto-started model turns must never appear as user-confirmable production cards.
        status = "starting" if can_auto and proposal.change.get("workflowVersion") == 2 else "pending"
        db.execute("INSERT INTO actions(id, session, version, context, card, proposal, status) VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (card["id"], row["id"], row["version"], encode(context), encode(card), encode(asdict(proposal)), status))
        self.journal.append(db, row["id"], {"kind": "offer" if paid else "proposal", "actionId": card["id"],
                                             "planVersion": row["version"], "card": card})
        return card

    @staticmethod
    def _attachments(raw: object, plan: dict) -> list[dict]:
        if not isinstance(raw, list) or len(raw) > MAX_DIRECTOR_ATTACHMENTS:
            raise ValueError("每条消息最多附加 32 项素材。")
        by_id = {node["id"]: node for node in plan["nodes"]}
        inputs = []
        aliases: set[str] = set()
        for item in raw:
            if not isinstance(item, dict) or not isinstance(name := item.get("name"), str) or not 0 < len(name) <= 128:
                raise ValueError("素材名称无效。")
            kind = item.get("kind")
            attachment = {"kind": kind, "name": name}
            if kind == "text" and isinstance(text := item.get("text"), str) and 0 < len(text.strip()) <= MAX_EPISODE_SCRIPT:
                attachment["text"] = text
            elif kind == "node" and isinstance(key := item.get("nodeId"), str) and key in by_id:
                attachment.update(nodeId=key, name=by_id[key]["title"], artifact=by_id[key]["artifact"])
                if "mention" in item:
                    alias = item["mention"]
                    named = isinstance(alias, str) and 0 < len(alias) <= 256 and alias == alias.strip() and not any(
                        char in alias for char in "@\r\n\x00"
                    )
                    legacy = type(alias) is int and 1 <= alias <= 9999
                    if not (named or legacy) or str(alias) in aliases:
                        raise ValueError("节点引用名称无效或重复。")
                    aliases.add(str(alias))
                    attachment["mention"] = alias
            elif kind in ("image", "video", "audio") and isinstance(url := item.get("url"), str):
                # The composer sends the filename from the upload API. The library sends a media URL.
                suffix = {"image": "(?:png|jpg|webp)", "video": "mp4", "audio": "wav"}[kind]
                if not re.fullmatch(rf"(?:/v1/(?:workflow-media|canvas-images)/)?[a-f0-9]{{32}}\.{suffix}", url):
                    raise ValueError("素材类型或地址无效，请重新上传。")
                attachment["url"] = url if url.startswith("/") else "/v1/workflow-media/" + url
            else:
                raise ValueError("素材不可用，或引用的节点已移出当前画布。")
            inputs.append(attachment)
        if sum(len(item.get("text", "")) for item in inputs) > MAX_SERIES_SCRIPT:
            raise ValueError("单次文本附件合计最多 30 万字，请分批提交。")
        return inputs

    def message(self, session_id: str, body: dict) -> tuple[int, dict]:
        if "retryGoalId" in body:
            from little_crew.runtime.director_mission import preview_retry
            return 200,preview_retry(self,session_id,body)
        if "stopActionId" in body:
            return 200, self.stop(session_id, body["stopActionId"])
        if "stopGoalId" in body:
            return 200, self.stop_goal(session_id, body["stopGoalId"])
        if "pauseGoalId" in body:
            return 200, self.pause_goal(session_id, body["pauseGoalId"])
        if "resumeGoalId" in body:
            return 200, self.resume_goal(session_id, body["resumeGoalId"])
        key = self._key(body.get("idempotencyKey"))
        message = body.get("message")
        if not isinstance(message, str) or not 0 < len(message.strip()) <= MAX_DIRECTOR_MESSAGE:
            raise ValueError("请输入 1–61000 字的调度要求。")
        requested_mode = body.get("directorMode", "auto")
        if not isinstance(requested_mode, str) or requested_mode not in {*director_policy.PROFILES, "auto"}:
            raise ValueError("小导处理模式无效。")
        signature = digest(body)
        message = director_policy.redact(message)
        with self._lock:
            with self.journal.connect(write=True) as db:
                row = self._session(db, session_id)
                prior = db.execute("SELECT signature, response FROM requests WHERE session = ? AND key = ?",
                                   (session_id, key)).fetchone()
                if prior:
                    if prior["signature"] != signature:
                        raise SessionConflict("同一幂等键已用于其他消息。")
                    if not prior["response"]:
                        raise SessionConflict("消息已接收，请在审计记录核对状态。")
                    saved=tuple(json.loads(prior["response"]))
                    if saved[1].get("scriptImport"):
                        old=self._action(db,session_id,saved[1]["id"])
                        if old["status"]=="rejected" or old["version"]!=row["version"]:
                            return 200,dict(kind="clarification",reply="这份剧本预览已失效，请核对当前稿件。")
                    return saved
                if body.get("expectedPlanVersion") != row["version"]:
                    raise SessionConflict("画布版本已经变化，请重新提出。")
                if any(owner == session_id for owner, _ in self._active):
                    queue = self._queued.setdefault(session_id, [])
                    queued = next((q for q in queue if q.get("idempotencyKey") == key), None)
                    if queued is not None and digest(queued) != signature:
                        raise SessionConflict("同一幂等键已用于其他消息。")
                    if queued is None:
                        if len(queue) >= 8:
                            raise SessionConflict("排队消息已满，请等当前任务完成后再发。")
                        queue.append(dict(body))
                    return 202, {"kind": "clarification", "risk": "low", "queued": True,
                                 "reply": "当前任务还在处理，这条要求已排队；完成后会自动继续。"}
                context = json.loads(row["context"])
                if body.get("runId"):
                    if not isinstance(body["runId"], str) or not re.fullmatch(r"[a-f0-9]{12}", body["runId"]):
                        raise ValueError("运行任务标识无效。")
                    context["runId"] = body["runId"]
                plan, _ = self._canvas(row["project"], row["episode"], context)
                references = director_policy.redact(self._attachments(body.get("attachments", []), plan))
                if self._media_root:
                    from little_crew.runtime.node_workflow_media import media_path
                    for item in references:
                        if item.get("url", "").startswith("/v1/workflow-media/"):
                            media_path(self._media_root(), item["url"])
                bindings = {str(item["mention"]): item["nodeId"] for item in references if "mention" in item}
                if context.get("directorScope") == "node":
                    target = context.get("selected")
                    if (not target or not any(n["id"] == target for n in plan["nodes"])
                            or any(item["kind"] == "node" and item["nodeId"] != target for item in references)):
                        raise ValueError("请先选中目标节点，跨节点操作请切换至本集。")
                mentioned_nodes(message, bindings)
                db.execute("INSERT INTO requests(session, key, signature) VALUES (?, ?, ?)", (session_id, key, signature))
                from little_crew.runtime.director_capabilities import offline_reply
                if offline := offline_reply(message):
                    # Exclude the restricted text and attachments from future context and retrieval.
                    self.journal.append(db, session_id, {"kind": "reply", "messageId": key,
                                                         "value": offline, "planVersion": row["version"]})
                    result = (200, offline)
                    db.execute("UPDATE requests SET response=? WHERE session=? AND key=?",
                               (encode(result), session_id, key))
                    return result
                from little_crew.runtime import director_intake
                try:
                    intake=None
                    if not references and not body.get("runId") and "visualRepair" not in body:
                        intake=director_pending.command(self,db,row,message)
                    if intake:
                        self.journal.append(db,session_id,{"kind":"user","message":message,"messageId":key,
                                                         "planVersion":row["version"],"attachments":[]})
                    else:
                        intake = director_intake.route(self,db,row,context,message,references,key,body)
                except (ValueError, DirectorBlocked) as exc:
                    intake = {"kind":"clarification", "risk":"low", "reply":str(exc)}
                if (intake is None and body.get("workflowVersion")==2 and not body.get("runId")
                        and "visualRepair" not in body and requested_mode in ("auto","orchestration")):
                    from little_crew.runtime.director_preflight import scoped_command
                    try:
                        intake=scoped_command(self.harness,context,plan,message,references,bindings)
                        if intake and intake.get("kind")=="proposal":
                            intake=self._save_card(db,row,context,intake,workflow_automation="suggest")
                    except (ValueError,DirectorBlocked) as exc:
                        intake={"kind":"clarification","risk":"low","reply":str(exc)}
                    if intake:
                        self.journal.append(db,session_id,{"kind":"user","message":message,"messageId":key,
                                                         "planVersion":row["version"],"attachments":references})
                if intake is None and not references and body.get("workflowVersion")==2 and not body.get("runId"):
                    from little_crew.runtime.director_turn import other_episode_notice
                    if notice:=other_episode_notice(message,context,plan):
                        intake={"kind":"clarification","risk":"low","reply":notice}
                        self.journal.append(db,session_id,{"kind":"user","message":message,"messageId":key,
                                                         "planVersion":row["version"],"attachments":[]})
                if intake is not None:
                    self.journal.append(db,session_id,{"kind":"result","messageId":key,
                        "planVersion":row["version"],"value":intake})
                    if intake["kind"] == "retrieval":
                        self.journal.append(db,session_id,{"kind":"sources","sources":intake["sources"]})
                    result = (200,intake)
                    db.execute("UPDATE requests SET response=? WHERE session=? AND key=?",(encode(result),session_id,key))
                    return result
                self.journal.append(db, session_id, {"kind": "user", "message": message, "messageId": key,
                                                     "runId": context.get("runId"), "planVersion": row["version"], "attachments": references})
                brief = self._brief(db, session_id)
            from little_crew.runtime import director_script_import
            command=director_script_import.command_text(message,bindings)
            if (not body.get("runId") and "visualRepair" not in body and requested_mode!="analysis"
                    and director_script_import.compatible(context,plan)):
                files=[a for a in references if a["kind"]!="node"]
                library=director_script_import.explicit_library(command)
                label=director_script_import.labelled(command)
                if (files and (library or label) or body.get("workflowVersion")==2 and
                        (library or not files and director_script_import.library_request(command)
                         and (bindings or command.strip().rstrip("。！!") not in
                              {"直接作为终稿","直接作为终稿剧本","原文直接作为终稿","直接用原文作为终稿","原文直接定稿"}))):
                    return self._script_preview(row,key,context,plan,command,references)
            strategy = body.get("directorStrategy")
            if strategy not in {"auto", "fast", "smart"}:
                strategy = "auto"
            start = monotonic()
            # Explicit UI-equivalent operation, independent of model/tool version.
            if (context.get("directorScope", "auto") in ("auto", "work")
                    and "visualRepair" not in body and not body.get("runId") and references
                    and all(item["kind"] == "image" for item in references)):
                cast = re.fullmatch(
                    r"(?:请|帮我)?(?:把|将)?(?:这个|这张(?:图|照片|图片)?|这位|她|他)?(?:直接)?(?:用作|作为|设为|定为|存为)"
                    r"(?:本|这个|该)系列(?:的)?(女主角?|男主角?|女二|男二)(?:的)?(?:定妆照|定妆图|参考图|角色资产)?[。！!]?",
                    "".join(message.split()))
                if cast:
                    return self._cast_image(row, key, context, references, cast[1])
            if (context.get("directorScope", "auto") in ("auto", "episode")
                    and message.strip().rstrip("。！!").strip() in {"直接作为终稿", "直接作为终稿剧本", "原文直接作为终稿", "直接用原文作为终稿", "原文直接定稿"}
                    and not body.get("runId") and not bindings):
                return self._use_original(row, key, context, references)
            if "visualRepair" not in body and body.get("workflowVersion") == 2 and (body.get("preferModel") is True or body.get("useModel") is True) and not body.get("runId"):
                return self._workflow_message(session_id, row, key, context, message, brief, references, body)
            try:
                with self.journal.connect(write=True) as db:
                    version = row["version"]
                    snapshot = self._snapshot(context, plan, version)
                    self.journal.append(db, session_id, {"kind": "context", "planVersion": version, "runId": snapshot["runId"],
                                                         "contextHash": digest(snapshot), "snapshot": snapshot})
                    has_text_attachment = any(isinstance(item, dict) and item.get("kind") == "text" for item in references)
                    model_references = references
                    if (not has_text_attachment
                            and (not (context.get("request") or {}).get("script", "").strip()
                                 or context.get("request", {}).get("manual") is True)
                            and not re.search(r"新建一集|新建分集|新建单集|新开一集|另开一集|再建一集|开新集|另建一集", message)):
                        prior_rows = db.execute(
                            "SELECT payload FROM events WHERE session = ? AND kind = 'user' ORDER BY seq DESC LIMIT 8",
                            (session_id,),
                        ).fetchall()
                        for prior_row in prior_rows:
                            try:
                                from little_crew.runtime import director_knowledge
                                prior_payload = json.loads(prior_row["payload"])
                                prior_atts = prior_payload.get("attachments") or []
                                if prior_payload.get("purpose") == "knowledge" or director_knowledge.supporting(prior_atts):
                                    continue
                            except (TypeError, ValueError):
                                continue
                            prior_texts = [
                                item for item in prior_atts
                                if isinstance(item, dict) and item.get("kind") == "text" and str(item.get("text") or "").strip()
                            ]
                            if prior_texts:
                                model_references = [*references, *prior_texts]
                                has_text_attachment = True
                                break
                    request = {"message": message, "context": context, "brief": brief, "attachments": model_references}
                    is_script_import = bool(has_text_attachment and (
                        re.fullmatch(
                            r"\s*(?:请|帮我|麻烦)?\s*(?:导入|使用|按|根据)?(?:(?:我)?上传的|这份|这个|此|以上)?(?:剧本|文本)?(?:来)?(?:导入剧本|编排(?:完整)?(?:工作流|计划)?|生成(?:完整)?工作流|构建(?:完整)?工作流|建(?:完整)?工作流|搭建(?:完整)?工作流|生成计划|铺图)[吧啊呀。！]?\s*",
                            message,
                        )
                    ) and not re.search(r"新建|新开|分集|画风|风格|节奏|只要|只做", message))
                    if is_script_import:
                        source = "\n\n".join(item["text"] for item in model_references if item["kind"] == "text")
                        if source:
                            if len(source) > MAX_EPISODE_SCRIPT:
                                raise ValueError("合并剧本超过 60000 字，请使用「导入剧本并编排」分集处理。")
                            request["message"] = "编排：" + source
                    force_model = body.get("useModel") is True
                    prefer_model = body.get("preferModel") is True
                    waiting = self._awaiting(db, session_id, version)
                    pending = db.execute("SELECT 1 FROM actions WHERE session = ? AND version = ? AND status = 'pending' LIMIT 1",
                                         (session_id, version)).fetchone() is not None
                    smart_llm = (
                        strategy == "smart"
                        and prefer_model
                        and requested_mode != "analysis"
                        and not force_model
                        and not body.get("runId")
                        and not is_script_import
                        and not (references and message == "查看本次添加的素材")
                    )
                    if smart_llm:
                        _check_director_access(request["message"])
                        intent = "query" if requested_mode == "chat" else "task"
                        normalized = request["message"]
                        conversational = None
                    else:
                        intent, normalized, conversational = director_conversation.route(
                            request["message"], snapshot, waiting, force_model=force_model, attached=bool(references), pending=pending,
                        )
                    request["message"] = normalized
                    prior_mode = None
                    if requested_mode == "auto":
                        last_mode = db.execute(
                            "SELECT payload FROM events WHERE session = ? AND kind = 'mode' ORDER BY seq DESC LIMIT 1",
                            (session_id,)).fetchone()
                        if last_mode:
                            try:
                                prior_mode = json.loads(last_mode["payload"]).get("directorMode")
                            except (TypeError, ValueError):
                                prior_mode = None
                    selected_mode = ("chat" if requested_mode == "chat" else "orchestration") if smart_llm else selected_director_mode(requested_mode, normalized, prior_mode)
                    self.journal.append(db, session_id, {"kind": "mode", "directorMode": selected_mode})
                    read_only_result = None
                    if "visualRepair" in body:
                        if references or requested_mode != "orchestration" or body.get("runId"):
                            raise ValueError("请从当前画布的视觉抽检中单独选择返工意见。")
                        reply = self.harness.propose_visual_repair(context, body["visualRepair"])
                        reply = self._save_card(db, row, context, reply, workflow_automation="suggest")
                    elif smart_llm:
                        reply = self._model_reply(db, row, context, request, body, model_references,
                                                  mode=selected_mode, auto_start=True)
                    elif conversational is not None:
                        reply = conversational
                        if waiting and waiting["kind"] == "theme" and reply.get("awaiting") == {"kind": "direction"}:
                            self.journal.append(db, session_id, {"kind": "brief", "brief": None})
                    elif force_model or requested_mode == "analysis":
                        if requested_mode == "analysis" and not (force_model or prefer_model):
                            reply = director_conversation.clarification("重分析需要一个已配置的模型。请在输入框右下角选择。")
                        else:
                            model_mode = "orchestration" if force_model and "directorMode" not in body else selected_mode
                            reply = self._model_reply(db, row, context, request, body, model_references, mode=model_mode)
                    elif references and message == "查看本次添加的素材":
                        reply = {"kind": "clarification", "modelSuggested": True, "reply": "已收到 " + "、".join(item["name"] for item in references)
                                 + "。可以指定对应节点，或用右下角的模型分析素材说明。"}
                    elif requested_mode == "chat" and (director_retrieval.source_kinds(normalized) or director_retrieval.needs_synthesis(normalized)):
                        reply = director_conversation.clarification("对话模式可以查当前计划和进度。查阅全文资料可切换到「自动」，综合分析可切换到「重分析」。")
                    elif (sources := self._sources(row, context, plan, normalized)) is not None:
                        reply = {"kind": "retrieval", "sources": sources, "risk": "low",
                                 "reply": f"找到 {len(sources)} 段相关资料。" if sources else "在当前项目和指定资料里没有找到匹配内容。试试角色名、原话、场次或报告关键词。"}
                    elif director_retrieval.needs_synthesis(normalized):
                        reply = {"kind": "clarification", "modelSuggested": True,
                                 "reply": "我可以先帮你查出处。要结合这些材料做综合分析，可以选一个小导模型。",
                                 "awaiting": {"kind": "direction", "topic": digest(normalized)}}
                    elif strategy == "smart" and prefer_model and requested_mode != "chat" and intent == "task" and not pending:
                        # 智能模式：任务类消息直接交给模型理解/决策，本地规则只保留控制与只读快路径。
                        reply = self._model_reply(db, row, context, request, body, model_references, mode=selected_mode)
                    else:
                        try:
                            reply = self.harness.propose(request, node_references=bindings,
                                allowed_actions=director_policy.READ_ACTIONS if requested_mode == "chat" else None)
                        except ValueError as exc:
                            # 本地规则解析不了时，别把内部错误扔给用户：有模型就交给模型理解。
                            if prefer_model and requested_mode in ("auto", "chat") and strategy != "fast":
                                fallback = str(exc)
                                reply = self._model_reply(db, row, context, request, body, model_references,
                                                          mode=selected_mode, fallback=fallback)
                            elif strategy == "fast":
                                reply = director_conversation.clarification(
                                    "快速模式下我没理解这句话。可以说得更具体（哪个节点、要改什么/运行什么），"
                                    "或者把执行策略切到「智能」让我用模型理解。")
                            else:
                                raise
                        if reply["kind"] == "proposal":
                            reply = self._save_card(db, row, context, reply)
                        else:
                            reply["risk"] = "low"
                        if "brief" in reply:
                            self.journal.append(db, session_id, {"kind": "brief", "brief": reply["brief"]})
                        if reply.get("awaiting") == {"kind": "direction"} and reply.get("modelSuggested"):
                            reply["awaiting"]["topic"] = digest(normalized.rstrip("。！？!? "))
                    if not smart_llm:
                        reply = director_conversation.vary_clarification(reply, waiting)
                        if (prefer_model and strategy != "fast" and requested_mode in ("auto", "chat") and not body.get("runId")
                                and (intent in {"smalltalk", "meta"} or reply["kind"] == "inspect")):
                            fallback = reply
                            if fallback["kind"] == "inspect":
                                intent = "query"
                            reply = self._model_reply(db, row, context, request, body, model_references, mode="chat", fallback=fallback.get("reply", ""))
                            if reply["kind"] == "offer" and fallback["kind"] == "inspect":
                                read_only_result = fallback
                            elif reply["kind"] != "offer" and fallback["kind"] == "inspect":
                                reply = fallback
                        elif prefer_model and strategy != "fast" and not reply.get("localOnly") and (reply.get("modelSuggested") or (
                                selected_mode == "orchestration" and reply["kind"] == "clarification"
                                and not reply.get("refusing"))):
                            fallback = reply
                            reply = self._model_reply(db, row, context, request, body, model_references, mode=selected_mode, fallback=fallback["reply"])
                            if reply["kind"] == "clarification" and fallback.get("awaiting"):
                                reply["awaiting"] = fallback["awaiting"]
                    intent = intent or ("query" if reply["kind"] in {"inspect", "compare", "retrieval"} else "task" if reply["kind"] in {"proposal", "offer"} else "clarify")
                    reply["intent"] = intent
                    reply.setdefault("directorMode", "orchestration" if reply["kind"] == "proposal" else "chat")
                    self.journal.append(db, session_id, {"kind": "dialogue", "intent": intent, "messageId": key,
                                                         "planVersion": version, "awaiting": reply.get("awaiting"), "directorMode": reply["directorMode"]})
                    self.journal.append(db, session_id, {"kind": "reply", "messageId": key, "value": reply,
                                                         "planVersion": version, "seconds": monotonic() - start,
                                                         **({"input": normalized} if reply["kind"] in {"inspect", "compare"}
                                                            or read_only_result else {}),
                                                         **({"readOnlyResult": read_only_result} if read_only_result else {})})
                    if reply.get("reply"):
                        self.journal.append(db, session_id, {"kind": "answer", "reply": reply["reply"], "messageId": key,
                                                             **{key: reply[key] for key in ("choices", "sources") if key in reply}})
                if reply["kind"] == "offer" and reply.get("risk") == "low" and reply.get("directorMode") in {"chat", "orchestration"}:
                    _, started = self.confirm(session_id, {"actionId": reply["id"], "expectedPlanVersion": row["version"],
                                                            "idempotencyKey": key, "decision": "approve"}, automatic=True)
                    reply = {"kind": "model-running", "directorMode": reply["directorMode"], "model": reply["model"], **started,
                             **({"readOnlyResult": read_only_result} if read_only_result else {})}
                result = (200, reply)
            except DirectorBlocked as exc:
                result = (200, {"kind": "blocked", "risk": "blocked", "reply": str(exc)})
                self.journal.emit(session_id, {**result[1], "messageId": key})
            except ValueError as exc:
                result = (400, {"error": str(exc)})
                self.journal.emit(session_id, {"kind": "error", "reply": str(exc), "messageId": key})
            with self.journal.connect(write=True) as db:
                db.execute("UPDATE requests SET response = ? WHERE session = ? AND key = ?", (encode(director_policy.redact(result)), session_id, key))
            return result

    def _model_reply(self, db, row, context: dict, request: dict, body: dict, references: list[dict], *,
                     mode: str, fallback: str = "", auto_start: bool = False) -> dict:
        try:
            if mode == "chat" and any(owner == row["id"] for owner, _ in self._active):
                return director_conversation.clarification("我还在处理上一条消息。可以等它完成，或先停止。")
            model_id = (body.get("analysisModelId") if mode == "analysis" else body.get("chatModelId") if mode == "chat" else None) or body.get("modelId")
            offer = self.harness.model_offer({**request, "modelId": model_id, "localHint": fallback if mode == "chat" else "",
                                             "reasoningEffort": body.get("reasoningEffort"), "directorMode": mode,
                                             "workflowVersion": body.get("workflowVersion"),
                                             "expectedProviderHash": body.get("expectedProviderHash")}, attachments=references,
                                             followup=request.get("followup"))
        except DirectorBlocked:
            raise
        except ValueError:
            if not fallback:
                raise
            return {"kind": "clarification", "reply": fallback + "\n\n当前连接的模型暂时无法分析，可以检查模型是否可用。",
                    "modelSuggested": False}
        automation = body.get("automation")
        if automation not in ("suggest", "low", "authorized"):
            automation = "suggest"
        return {"kind": "offer", **self._save_card(db, row, context, {**offer, "message": request["message"],
                                                   "automation": automation},
                                                   paid=True, auto_start_model=auto_start)}

    def _recent_manuscript(self, db, row, key, *, adjacent=False):
        # Includes pre-upgrade messages. Never borrow text from a different canvas version.
        cutoff=director_pending.manuscript_cutoff(db,row["id"])
        for record in reversed(self._recent(db, row["id"], 8)):
            if record["seq"]<=cutoff:
                break
            if record["kind"] != "user" or record.get("messageId") == key:
                continue
            if record.get("planVersion") != row["version"]:
                break
            if attachments := [item for item in record.get("attachments", []) if item["kind"] == "text"]:
                from little_crew.runtime import director_knowledge
                if record.get("purpose") == "knowledge" or director_knowledge.supporting(attachments):
                    break
                return attachments
            if pasted := ctx.pasted_script(record["message"]):
                return [{"kind": "text", "name": "此前粘贴的剧本", "text": pasted[1]}]
            if adjacent:
                break
        return []

    def _script_preview(self,row,key,context,plan,message,references):
        from little_crew.runtime import director_script_import
        sid=row["id"]
        targets={a["nodeId"] for a in references if a.get("kind")=="node"}
        with self.journal.connect(write=True) as db:
            try:
                reply=None
                if all(a["kind"]=="node" for a in references):
                    source,reply=director_script_import.library_source(context,plan,message)
                    if source:
                        references=[source]
                elif director_script_import.explicit_library(message):
                    reply={"kind":"clarification","reply":"同时收到了附件和资料库指令。请移除附件后选资料库，或发送“本集剧本”采用附件。"}
                if reply is None:
                    reply=director_script_import.preview(self.harness,context,plan,message,references,targets)
                if reply["kind"]=="proposal":
                    reply=self._save_card(db,row,context,reply,workflow_automation="suggest")
            except ValueError as exc:
                reply={"kind":"clarification","reply":str(exc)}
            self.journal.append(db,sid,{"kind":"reply","messageId":key,"value":reply,"planVersion":row["version"]})
            result=(200,reply)
            db.execute("UPDATE requests SET response=? WHERE session=? AND key=?",(encode(result),sid,key))
        return result

    def _use_original(self, row, key, context, references):
        """Use the submitted manuscript. A model-written production brief is never source material."""
        sid, request = row["id"], context["request"]
        with self.journal.connect(write=True) as db:
            source = "\n\n".join(r["text"].strip() for r in references if r.get("kind") == "text")
            current = str(request.get("script") or "")
            if not source and not current.strip():
                references = self._recent_manuscript(db,row,key)
                source = "\n\n".join(item["text"].strip() for item in references)
            if not source and director_batch.is_production_brief(current):
                # Recover only the user turn that produced this exact applied brief in this session.
                prior = db.execute("""
                    SELECT u.payload FROM actions a JOIN events p ON p.session=a.session AND p.kind='proposal'
                      AND json_extract(p.payload,'$.actionId')=a.id
                    JOIN events u ON u.session=a.session AND u.kind='user' AND u.seq<p.seq
                      AND json_extract(u.payload,'$.planVersion')=a.version
                    WHERE a.session=? AND a.status='applied'
                      AND json_extract(a.proposal,'$.change.request.script')=?
                      AND COALESCE(json_extract(a.context,'$.request.script'),'')<>?
                    ORDER BY p.seq DESC,u.seq DESC LIMIT 1""", (sid, current, current)).fetchone()
                if prior:
                    turn = json.loads(prior[0])
                    source = "\n\n".join(a["text"].strip() for a in turn.get("attachments", []) if a.get("kind") == "text")
                    manuscript = turn.get("message", "").strip()
                    if not source and (pasted := ctx.pasted_script(manuscript)):
                        source = pasted[1]
                    elif not source and len(manuscript) >= 120 and len(manuscript.splitlines()) >= 3:
                        source = manuscript
            from little_crew.runtime import director_script_import
            plan=build_engine_plan(request)
            if not source and not current.strip() and director_pending.manuscript_cutoff(db,sid):
                reply={"kind":"clarification","reply":"之前的剧本预览已撤回。请重新上传正确稿件，或明确发送“从资料库采用本集剧本”。"}
            elif (not source and not current.strip() and director_script_import.compatible(context,plan)):
                attachment,reply=director_script_import.library_source(context,plan,"从资料库采用本集剧本")
                if attachment:
                    reply=director_script_import.preview(self.harness,context,plan,"直接作为终稿",[attachment])
                    if reply["kind"]=="proposal":
                        reply=self._save_card(db,row,context,reply,workflow_automation="suggest")
            elif not source and (not current.strip() or director_batch.is_production_brief(current)):
                reply = {"kind": "clarification", "reply": "还没有可确定的剧本原文。请粘贴或上传要直接采用的文本，我会保留原文并跳过草稿和剧本审读。"}
            elif not source and request.get("scriptMode") == "direct":
                reply = {"kind": "clarification", "reply": "当前画布已经直接采用原文作为终稿，无需再次编排。"}
            else:
                try:
                    if source and director_script_import.compatible(context,plan):
                        reply=director_script_import.preview(self.harness,context,plan,"直接作为终稿",
                            references or [{"kind":"text","text":source}])
                        if reply["kind"]=="proposal":
                            reply=self._save_card(db,row,context,reply,workflow_automation="suggest")
                    else:
                        card = director_batch.propose_batch_changes(
                            self.harness, context, [{"op": "plan", "scriptMode": "direct", "useUploadedScript": bool(source)}],
                            attachments=[{"kind": "text", "text": source}] if source else [],
                            summary="请核对原文。确认后直接用作终稿，跳过草稿和剧本审读，保留独立审片及合规门禁。")
                        card.update(autoApply=False, highRisk=True)
                        reply = self._save_card(db, row, context, card)
                except ValueError as exc:
                    reply = {"kind": "clarification", "reply": str(exc)}
            self.journal.append(db, sid, {"kind": "reply", "messageId": key, "value": reply, "planVersion": row["version"]})
            result = (200, reply)
            db.execute("UPDATE requests SET response=? WHERE session=? AND key=?", (encode(result), sid, key))
        return result

    def _cast_image(self, row, key, context, references, role):
        """Explicit image assignment is a local proposal, never permission to render."""
        sid = row["id"]
        try:
            if len(references) != 1:
                raise ValueError(f"收到 {len(references)} 张图，请只引用要作为{role}的那一张。")
            card = director_batch.propose_batch_changes(self.harness, context, [
                {"op": "register_asset", "assetKind": "character", "name": role, "attachmentIndex": 0}
            ], attachments=references, from_model=False)
        except (ValueError, DirectorBlocked) as exc:
            card = {"kind": "clarification", "reply": str(exc)}
        with self.journal.connect(write=True) as db:
            if card["kind"] == "proposal":
                card = self._save_card(db, row, context, card, workflow_automation="suggest")
            self.journal.append(db, sid, {"kind": "reply", "messageId": key, "value": card, "planVersion": row["version"]})
            result = (200, card)
            db.execute("UPDATE requests SET response=? WHERE session=? AND key=?", (encode(result), sid, key))
        return result

    def _workflow_message(self, session_id, row, key, context, message, brief, references, body):
        mode = body.get("directorMode", "auto")
        if mode == "auto":
            mode = "orchestration"
        try:
            with self.journal.connect(write=True) as db:
                from little_crew.runtime import director_turn
                waiting = self._awaiting(db, session_id, row["version"])
                choice = director_turn.clarification_reply(message, waiting) if not references else ""
                has_file = any(item["kind"] == "text" for item in references)
                pasted = None if has_file else ctx.pasted_script(message)
                if pasted:
                    message, script = pasted
                    references = [*references, {"kind": "text", "name": "本轮粘贴的剧本", "text": script}]
                elif len(message) > 4000:
                    references = [*references, {"kind": "text", "name": "本轮输入原文", "text": message}]
                    message = message[:1200] + "\n其余内容见本轮输入原文附件。"
                elif (not references and not context["request"].get("script")
                      and director_turn.refers_to_manuscript(message, waiting)):
                    adjacent = len(message.strip()) <= 6 and not choice
                    references = [{**item, "origin": "priorTurn"} for item in
                                  self._recent_manuscript(db, row, key, adjacent=adjacent)]
                from little_crew.runtime.director_creation import episode_references
                references = episode_references(message, references)
                request = {"message": message, "context": context, "brief": brief}
                if choice:
                    request["followup"] = {"goal": waiting.get("goal", ""), "option": choice}
                reply = self._model_reply(db, row, context, request, body, references, mode=mode,
                                          auto_start=mode != "analysis")
                for waiting in db.execute("SELECT * FROM goals WHERE session=? AND phase='waiting_user'",
                                          (session_id,)).fetchall():
                    self._goal_transition(db, waiting, "completed", detail={"reason": "已收到下一轮消息", "next": reply["id"]})
                db.execute("INSERT INTO goals(id,session,version,phase,action_id,detail) VALUES (?,?,?,?,?,?)",
                           (reply["id"], session_id, row["version"],
                            "thinking" if reply["risk"] == "low" else "waiting_analysis", reply["id"],
                            encode({"objective":director_policy.redact(message)[:140]})))
                self.journal.append(db, session_id, {"kind": "reply", "messageId": key, "value": reply,
                                                     "planVersion": row["version"]})
            if reply["risk"] == "low":
                _, started = self.confirm(session_id, {"actionId": reply["id"], "expectedPlanVersion": row["version"],
                                                        "idempotencyKey": key, "decision": "approve"}, automatic=True)
                reply = {"kind": "model-running", "directorMode": mode, "model": reply["model"], **started}
            result = (200, reply)
        except DirectorBlocked as exc:
            result = (200, {"kind": "blocked", "risk": "blocked", "reply": str(exc)})
        except ValueError as exc:
            result = (400, {"error": str(exc)})
        with self.journal.connect(write=True) as db:
            db.execute("UPDATE requests SET response=? WHERE session=? AND key=?",
                       (encode(director_policy.redact(result)), session_id, key))
        return result

    def confirm(self, session_id: str, body: dict, *, automatic: bool = False) -> tuple[int, dict]:
        key = self._key(body.get("idempotencyKey"))
        action_id = self._key(body.get("actionId"))
        decision = body.get("decision")
        if decision in ("applied", "apply-failed"):
            return self._ack(session_id, action_id, decision, body)
        if decision not in ("approve", "reject"):
            raise ValueError("请使用确认卡的批准或拒绝按钮。")
        with self._lock:
            with self.journal.connect(write=True) as db:
                row = self._session(db, session_id)
                action = self._action(db, session_id, action_id)
                card = json.loads(action["card"])
                if action["decision_key"] == key + ":" + decision and action["response"]:
                    return tuple(json.loads(action["response"]))
                if action["status"] != "pending" and not (automatic and action["status"] == "starting"):
                    raise SessionConflict("该操作已处理，请查看审计。")
                version = body.get("expectedPlanVersion")
                if decision == "approve" and not (version == action["version"] == row["version"]):
                    raise SessionConflict("待确认操作对应旧计划，请重新提出。")
                if decision=="approve" and (retry:=card.get("retryOf")):
                    from little_crew.runtime.director_mission import verify_retry
                    verify_retry(self,db,row,retry["goalId"],retry["nodeId"],retry["runId"])
                if decision == "approve" and card.get("adjustment"):
                    from little_crew.runtime.director_visual_repair import resolve
                    current = json.loads(row["context"])
                    resolve(self.harness, current, build_engine_plan(current["request"]), card["adjustment"])
                if decision == "approve" and card.get("crewSource"):
                    self.crew.validate_card(db, row, card["crewSource"])
                proposal = Proposal(**json.loads(action["proposal"]))
                context = json.loads(action["context"])
                if decision == "approve" and "storyBasis" in card:
                    from little_crew.runtime.story_bible import basis
                    if card["storyBasis"] != basis(context):
                        raise SessionConflict("本集作品资料已更新，请重新核对计划。")
                if decision == "approve" and context.get("workIndex"):
                    from little_crew.runtime.director_turn import board_code
                    current = json.loads(row["context"])
                    if (context.get("boardId") != current.get("boardId")
                            or board_code(context, context["request"]) != board_code(current, current["request"])):
                        raise SessionConflict("集号或画布已变化，请在目标集重新提出。")
                paid = card["paid"]
                client_automatic = body.get("automatic") is True
                if client_automatic and (paid or card["risk"] != "low"):
                    raise DirectorBlocked("此操作须在界面确认。")
                if client_automatic and card.get("workflowVersion") == 2 and not card["autoRun"]:
                    raise DirectorBlocked("当前自动化档位需要手动确认这项操作。")
                if client_automatic and card.get("workflowVersion") == 2 and proposal.workflow is not None:
                    from little_crew.runtime.engine_canvas import engine_workflow

                    for target in proposal.workflow.get("onlyTargets") or [proposal.workflow.get("target")]:
                        preview: dict = {}
                        engine_workflow({**proposal.workflow, "target": target, "confirmModelUse": True}, preview=preview)
                        if preview.get("metered"):
                            raise DirectorBlocked("当前执行范围有付费调用，请重新确认。")
                if automatic and not (paid and card["risk"] == "low"
                                      and proposal.change.get("op") == "model-dialogue"
                                      and proposal.change.get("directorMode") in {"chat", "orchestration"}):
                    raise DirectorBlocked("此操作须在界面确认。")
                if decision == "approve" and paid and any(owner == session_id for owner, _ in self._active):
                    raise SessionConflict("本会话正在分析，请等待完成或停止后再确认。")
                status = "rejected" if decision == "reject" else "running" if paid else "dispatching"
                db.execute("UPDATE actions SET status = ?, decision_key = ? WHERE id = ?", (status, key + ":" + decision, action_id))
                self.journal.append(db, session_id, {"kind": "confirmation", "actionId": action_id, "decision": decision,
                                                     "manual": not (automatic or client_automatic), "planVersion": action["version"], "costCny": 0,
                                                     "maxCostCny": card.get("maxCostCny")})
                if decision == "reject":
                    director_pending.reject(self,db,session_id,action_id,"用户拒绝操作",
                                            script=bool(card.get("scriptImport")))
                    result = (200, {"state": "rejected"})
                elif paid:
                    self._goal_transition(db, self._goal(db, action_id), "thinking")
                    result = (202, {"state": "running", "actionId": action_id})
                else:
                    result = None
                if result is not None:
                    db.execute("UPDATE actions SET response = ? WHERE id = ?", (encode(result), action_id))
            if decision == "reject":
                return result
            if paid:
                cancel = Event()
                self._active[(session_id, action_id)] = cancel
                Thread(target=self._model_job, args=(session_id, action_id, proposal, context, action["version"], cancel, not automatic),
                       daemon=True, name="little-crew-director").start()
                return result
            start = monotonic()
            try:
                status_code, change = self.harness.apply(
                    {"id": action_id, "context": context, "confirmed": True,
                     **({"selectedNodeIds": body["selectedNodeIds"]}
                        if "selectedNodeIds" in body and body.get("selectedNodeIds") is not None else {})},
                    prepared=proposal, manual_confirmation=not (automatic or client_automatic))
            except DirectorBlocked as exc:
                status_code, change = 403, {"error": str(exc)}
            except ValueError as exc:
                status_code, change = 400, {"error": str(exc)}
            except Exception as exc:                           # noqa: BLE001
                status_code, change = 500, {"error": f"{type(exc).__name__}: {exc}"}
            run_id = change.get("runId") if change.get("op") in ("run", "retry", "rework") else None
            status = "failed" if status_code >= 400 else "submitted" if run_id else "applying"
            result = (status_code, change)
            updated_proposal = (
                encode(asdict(replace(proposal, change=change)))
                if status_code < 400 and isinstance(change, dict) and change != proposal.change
                else action["proposal"]
            )
            with self.journal.connect(write=True) as db:
                db.execute("UPDATE actions SET status = ?, run_id = ?, response = ?, proposal = ? WHERE id = ?",
                           (status, run_id, encode(result), updated_proposal, action_id))
                self.journal.append(db, session_id, {"kind": "dispatch", "actionId": action_id, "op": card["op"],
                                                     "planVersion": action["version"], "state": status, "runId": run_id,
                                                     "result": change.get("error"), "seconds": monotonic() - start})
                if run_id:
                    self._remember(db, row, action, {"op": card["op"], "state": "submitted", "runId": run_id})
                goal = self._goal(db, action_id)
                if goal:
                    phase = ("failed" if status_code >= 400 else "waiting_run" if run_id else "waiting_receipt")
                    self._goal_transition(db, goal, phase, run_id=run_id,
                                          detail={"op": card["op"], **({"error": change["error"]} if "error" in change else {})})
            if run_id:
                self.run_finished(run_id)
            return result

    def _ack(self, session_id: str, action_id: str, decision: str, body: dict) -> tuple[int, dict]:
        with self._lock, self.journal.connect(write=True) as db:
            row, action = self._session(db, session_id), self._action(db, session_id, action_id)
            if action["status"] == decision:
                return 200, {"state": decision}
            if action["status"] not in ("applying", "submitted"):
                raise SessionConflict("这项操作没有等待工作台回执。")
            context = body.get("context", json.loads(row["context"]))
            if decision == "applied" and action["status"] == "applying":
                if row["version"] != action["version"]:
                    raise SessionConflict("画布版本已变化，请核对这项操作是否应用。")
                plan, canvas_hash = self._canvas(row["project"], row["episode"], context)
                previous = json.loads(row["context"])
                if previous.get("boardId") and previous["boardId"] != context.get("boardId"):
                    raise SessionConflict("回执与会话所属画布不一致。")
                proposal = json.loads(action["proposal"])["change"]
                if (proposal["op"] != "production" or proposal.get("reuseBoard")) and plan["hash"] != proposal["nextPlanHash"]:
                    raise SessionConflict("工作台回执跟确认的计划不一致，请核对画布。")
                if proposal["op"] == "edit" and context["edits"].get(proposal["target"]) != proposal["edits"].get(proposal["target"]):
                    raise SessionConflict("节点参数与确认结果不一致，请核对画布。")
                if proposal["op"] in ("add", "batch"):
                    for edited_id in proposal.get("editedTargets") or ():
                        if context["edits"].get(edited_id) != proposal["edits"].get(edited_id):
                            raise SessionConflict("节点参数与确认结果不一致，请核对画布。")
                version = row["version"] if canvas_hash == ctx.plan_version(json.loads(row["context"])) else digest([canvas_hash, uuid4().hex])
                db.execute("UPDATE sessions SET context = ?, version = ? WHERE id = ?", (encode(context), version, session_id))
                row = self._session(db, session_id)
                card = json.loads(action["card"])
                changes = [{"field": item["label"], "value": str(item.get("after", ""))[:160]} for item in card["diff"][:5]]
                self._remember(db, row, action, {"op": card["op"], "state": "applied", "change": changes})
                if card.get("brief"):
                    self.journal.append(db, session_id, {"kind": "brief", "brief": None})
            db.execute("UPDATE actions SET status = ? WHERE id = ?", (decision, action_id))
            self.journal.append(db, session_id, {"kind": "canvas-receipt", "actionId": action_id, "state": decision,
                                                 "planVersion": row["version"], "note": str(body.get("note", ""))[:500]})
            goal = self._goal(db, action_id)
            if goal and goal["phase"] == "waiting_receipt":
                phase = "failed" if decision == "apply-failed" else "ready" if goal["follow_up"] else "completed"
                detail = json.loads(goal["detail"])
                if decision == "applied" and action["status"] == "applying":
                    old_ids = {node["id"] for node in build_engine_plan(previous["request"])["nodes"]}
                    additions = [node["id"] for node in plan["nodes"] if node["id"] not in old_ids]
                    detail.update(addedNodes=additions[:60], addedCount=len(additions))
                    if card.get("adjustment"):
                        detail["adjustedNode"] = card["adjustment"]["nodeId"]
                    if proposal.get("episodePlans"):
                        from little_crew.runtime.director_season import goal_scope
                        targets = {item["request"]["episodeId"]: goal_scope(item["request"])
                                   for item in proposal["episodePlans"]}
                        phase = "paused"
                        detail.update(seasonTargets=targets, verifiedEpisodes=[],
                                      reason=f"已编排 {len(targets)} 集，首帧待核验。请在整季面板确认制作范围。")
                self._goal_transition(db, goal, phase, version=row["version"], detail=detail)
        self._wake_goal(session_id)
        return 200, {"state": decision, "planVersion": row["version"]}

    def notes(self, session_id: str) -> dict:
        with self._lock, self.journal.connect() as db:
            row = self._session(db, session_id)
            context = json.loads(row["context"])
        layers = ctx.read_notes(self._notes_path(row, context))
        general = ctx.read_notes(self._notes_path(row,context,"global"))
        return {"notes": [*layers, *[{**item,"scope":"global"} for item in general]]}

    def update_notes(self, session_id: str, body: dict) -> dict:
        action = body.get("action")
        if action=="feedback":
            if isinstance(body.get("text"),str) and body["text"].strip():
                _check_director_access(body["text"])
            with self._lock,self.journal.connect(write=True) as db:
                row=self._session(db,session_id)
                result=director_learning.rate(db,row,json.loads(row["context"]),body)
                self.journal.append(db,session_id,{"kind":"feedback","goalId":body["goalId"],"vote":body["vote"]})
                return {"feedback":result,"evaluation":director_learning.evaluation(db,session_id)}
        with self._lock, self.journal.connect() as db:
            row = self._session(db, session_id)
            context = json.loads(row["context"])
        path = self._notes_path(row, context, "global" if body.get("scope")=="global" else None)
        if action == "remove":
            note_id = str(body.get("noteId") or "").strip()
            if not ctx.delete_note(path, note_id):
                raise ValueError("找不到要删除的导演备忘。")
            return self.notes(session_id)
        if action != "add":
            raise ValueError("不支持的备忘录操作。")
        text = str(body.get("text") or "")
        category = str(body.get("category") or "general")
        _check_director_access(text)
        if director_policy.is_redline_override(text):
            raise DirectorBlocked("系统红线（审片/合规门禁、交付权限与系统设置）不能写入长期备忘录或被覆盖。")
        try:
            ctx.save_note(path, text=text, category=category, episode=row["episode"], note_id=body.get("noteId") or None)
        except ValueError as exc:
            if "红线" in str(exc):
                raise DirectorBlocked(str(exc)) from exc
            raise
        return self.notes(session_id)

    def stop(self, session_id: str, action_id: object) -> dict:
        with self._lock, self.journal.connect(write=True) as db:
            item = self._action(db, session_id, self._key(action_id))
            cancel = self._active.get((session_id, action_id))
            if cancel is not None and not cancel.is_set():
                cancel.set()
                self.journal.append(db, session_id, {"kind": "stop-requested", "actionId": action_id,
                                                     "planVersion": item["version"]})
            return {"state": "stop-requested" if cancel is not None else item["status"]}

    def stop_goal(self, session_id: str, goal_id: object) -> dict:
        with self._lock, self.journal.connect(write=True) as db:
            goal = db.execute("SELECT * FROM goals WHERE session=? AND id=?", (session_id, self._key(goal_id))).fetchone()
            if not goal:
                raise SessionMissing("找不到这项调度任务。")
            cancel = self._active.get((session_id, goal["action_id"]))
            if cancel:
                cancel.set()
            db.execute("UPDATE actions SET status='rejected' WHERE id=? AND status='pending'", (goal["action_id"],))
            self._goal_transition(db, goal, "stopped", detail={"reason": "用户接管；已提交的引擎运行仍可在工作台控制"})
            return {"state": "stopped"}

    def resume_goal(self, session_id: str, goal_id: object) -> dict:
        waiting_run = None
        with self._lock, self.journal.connect(write=True) as db:
            session = self._session(db, session_id)
            goal = db.execute("SELECT * FROM goals WHERE session=? AND id=?", (session_id, self._key(goal_id))).fetchone()
            if not goal or goal["phase"] != "paused":
                raise SessionConflict("这项任务当前无法恢复。")
            detail = json.loads(goal["detail"])
            if detail.get("seasonTargets"):
                raise SessionConflict("请在整季面板按已核验的进度继续，避免重复创建分集。")
            reconcile=(detail.get("recovery") or {}).get("kind")=="original"
            if reconcile and goal["version"]!=session["version"]:
                raise SessionConflict("画布版本已变，请在任务中心核对原任务。")
            if (reconcile or detail.get("pausedFrom") == "waiting_run") and goal["version"] == session["version"]:
                waiting_run = goal["run_id"]
                self._goal_transition(db, goal, "waiting_run")
            else:
                self._goal_transition(db, goal, "ready", version=session["version"])
                db.execute("UPDATE goals SET turns=1 WHERE id=?", (goal["id"],))
        if waiting_run:
            self.run_finished(waiting_run)
            return {"state": "waiting_run"}
        self._wake_goal(session_id)
        return {"state": "ready"}

    def pause_goal(self, session_id: str, goal_id: object) -> dict:
        with self._lock, self.journal.connect(write=True) as db:
            goal = db.execute("SELECT * FROM goals WHERE session=? AND id=?", (session_id, self._key(goal_id))).fetchone()
            if not goal or goal["phase"] not in {"thinking", "ready", "waiting_run"}:
                raise SessionConflict("这项任务当前没有正在调度的步骤。")
            cancel = self._active.get((session_id, goal["action_id"]))
            if cancel:
                cancel.set()
            self._goal_transition(db, goal, "paused", detail={**json.loads(goal["detail"]), "pausedFrom": goal["phase"],
                                                              "reason": "已暂停后续调度"})
            return {"state": "paused"}

    def _task_snapshots(self, db, session_id: str, limit: int = 32) -> list[dict]:
        rows = db.execute("SELECT id, run_id FROM actions WHERE session = ? AND run_id IS NOT NULL ORDER BY rowid DESC LIMIT ?",
                          (session_id, limit))
        return [{"actionId": row["id"], **task} for row in rows if (task := self.harness.task(row["run_id"]))]

    def audit(self, session_id: str, after: int, *, stream: bool = False) -> dict:
        with self._lock, self.journal.connect(write=True) as db:
            self._session(db, session_id)
            tasks = self._task_snapshots(db, session_id, limit=120)
            for task in tasks:
                task_hash = digest(task)
                changed = db.execute(
                    "INSERT INTO task_observations VALUES (?, ?) ON CONFLICT(action_id) DO UPDATE SET "
                    "fingerprint = excluded.fingerprint WHERE fingerprint <> excluded.fingerprint",
                    (task["actionId"], task_hash)).rowcount
                if changed:
                    self.journal.append(db, session_id, {"kind": "task-update", **task})
                    if diagnosis := task.get("diagnosis"):
                        seen = db.execute(
                            "SELECT 1 FROM events WHERE session = ? AND kind = 'diagnosis' AND json_extract(payload, '$.runId') = ? LIMIT 1",
                            (session_id, task["runId"]),
                        ).fetchone()
                        if seen is None:
                            self.journal.append(db, session_id, {
                                "kind": "diagnosis", "actionId": task["actionId"],
                                "runId": task["runId"], "diagnosis": diagnosis,
                            })
            metrics = {} if stream else self._metrics(db, session_id)
        events = self.journal.events(session_id, after, audit=not stream)
        return {"events": events, "next": events[-1]["seq"] if events else after,
                **({} if stream else {"tasks": tasks, "metrics": metrics})}

    @staticmethod
    def _metrics(db, session_id: str) -> dict:
        counts = dict(db.execute("SELECT kind, COUNT(*) FROM events WHERE session = ? GROUP BY kind", (session_id,)))
        charges = [json.loads(row[0])["costCny"] for row in db.execute(
            "SELECT payload FROM events WHERE session = ? AND kind = 'cost'", (session_id,))]
        return {"evaluation":director_learning.evaluation(db,session_id),"commands": counts.get("user", 0), "proposals": counts.get("proposal", 0),
                "confirmations": counts.get("confirmation", 0), "tools": counts.get("tool", 0),
                "blocked": counts.get("blocked", 0), "directorBudgetCny": round(sum(cost for cost in charges if cost is not None), 2),
                "unpricedRequests": sum(cost is None for cost in charges)}
