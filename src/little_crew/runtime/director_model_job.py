"""Run queued model requests and verify results after each turn."""
from __future__ import annotations

import json
from threading import Event
from threading import Thread
from time import monotonic
from time import time
from little_crew.runtime import director_context as ctx
from little_crew.runtime import director_policy
from little_crew.runtime import director_retrieval
from little_crew.runtime import series_bible
from little_crew.runtime.director_harness import DirectorBlocked
from little_crew.runtime.director_harness import Proposal
from little_crew.runtime.director_harness import _check_director_access
from little_crew.runtime.engine_canvas import build_engine_plan
from little_crew.runtime.director_session_types import (
    _Stopped,
)


class ModelJobs:
    def _model_job(self, session_id: str, action_id: str, proposal: Proposal, context: dict, version: str, cancel: Event,
                   manual_confirmation: bool) -> None:
        start = monotonic()
        spent = 0.0
        unpriced = 0
        workflow = proposal.change.get("workflowVersion") == 2
        wait_run_id = None

        def check():
            if cancel.is_set():
                raise _Stopped("本次分析已停止。")

        def require_current(db):
            check()
            row = self._session(db, session_id)
            if row["version"] != version:
                raise _Stopped("本次分析已停止或画布已经变化。")
            return row

        def emit(event):
            nonlocal spent, unpriced, wait_run_id
            with self._lock, self.journal.connect(write=True) as db:
                row = require_current(db)
                if event["kind"] == "cost":
                    if event["costCny"] is None:
                        unpriced += 1
                    else:
                        spent += event["costCny"]
                    self.journal.append(db, session_id, {**event, "actionId": action_id, "planVersion": version})
                    return
                if workflow and event["kind"] in ("answer", "result") and self._awaiting(db, session_id, version):
                    self.journal.append(db, session_id, {"kind": "dialogue", "intent": "follow-up",
                                                         "planVersion": version, "awaiting": None})
                if event["kind"] == "result":
                    value = event["value"]
                    goal = self._goal(db, action_id) if workflow else None
                    if value.get("editorBrief"):
                        value["editorTask"] = action_id
                        value["awaiting"]["editorTask"] = action_id
                    if value["kind"] == "proposal":
                        automation = json.loads(self._action(db, session_id, action_id)["card"]).get("automation", "suggest") if workflow else None
                        event = {**event, "value": self._save_card(db, row, context, value, workflow_automation=automation)}
                        self._goal_transition(db, goal, "waiting_approval", action_id=value["id"],
                                              follow_up=value.get("continueGoal") is True,
                                              detail={"op": value["op"], "title": value.get("reply", "")[:300],
                                                      **({"assignment":event["value"]["assignment"]} if event["value"].get("assignment") else {}),
                                                      **({"frameTarget": value["frameTarget"]} if "frameTarget" in value else {})})
                    elif value["kind"] == "waiting-run":
                        wait_run_id = value["runId"]
                        self._goal_transition(db, goal, "waiting_run", run_id=wait_run_id,
                                              follow_up=value.get("continueGoal") is True)
                        event = {**event, "value": {"kind": "clarification", "reply": value["reply"]}}
                    elif value.get("awaiting"):
                        self._goal_transition(db, goal, "waiting_user", detail={"question": value["reply"]})
                        self.journal.append(db, session_id, {"kind": "dialogue", "intent": "clarify",
                                                             "planVersion": version, "awaiting": {
                                                                 **value["awaiting"], "goal": (proposal.change.get("followup") or {}).get(
                                                                     "goal", proposal.change["message"][:400]),
                                                                 "options": [item["message"] for item in value.get("choices", [])]}})
                    if value.get("brief"):
                        self.journal.append(db, session_id, {"kind": "brief", "brief": value["brief"]})
                self.journal.append(db, session_id, {**event, "actionId": action_id, "planVersion": version})

        supplied_sources = []
        citations = {}

        def cite(rows):
            cited=[]
            for item in rows:
                key = (item["kind"], item["title"], item["location"], item["excerpt"])
                if key not in citations:
                    citations[key] = f"S{len(citations)+1}"
                cited.append({**item,"id":citations[key]})
            return cited

        retrieval=None
        def assemble(live, exchange, credential, fit):
            if cancel.is_set():
                raise _Stopped("本次分析已停止。")
            live = {**live, "planVersion": version, "runId": context.get("runId") or next(
                (run["runId"] for run in live["runs"] if run["state"] in ("running", "pending")), None), "timestamp": time()}
            snapshot = self._context_layers(session_id, version, live, proposal.change["message"], exchange,
                                            mode=proposal.change.get("directorMode", "orchestration"),
                                            credential=credential, fit=fit, workflow_action=action_id if workflow else None,
                                            input_limit=proposal.change.get("maxInputTokens"), retrieval=retrieval)
            current_sources = snapshot["L4"]
            if current_sources and current_sources != supplied_sources:
                # Automatic retrieval is deterministic for this snapshot.
                cite(current_sources)
                supplied_sources[:] = current_sources
                emit({"kind": "sources", "sources": current_sources})
            return snapshot

        recent_turns: list[dict[str, str]] = []
        with self._lock, self.journal.connect() as db:
            current_row = self._session(db, session_id)
            active_goal = self._goal(db, action_id) if workflow else None
            continuous_frames = bool(active_goal and active_goal["follow_up"]
                                     and "frameTarget" in json.loads(active_goal["detail"]))
            raw_recent = self._model_recent(db, session_id, proposal.change["message"]) if workflow else self._recent(db, session_id, 16)
            prior_events = list(raw_recent)
            if not workflow and prior_events and prior_events[-1].get("kind") == "user" and prior_events[-1].get("message") == proposal.change["message"]:
                prior_events = prior_events[:-1]
            for ev in prior_events:
                ev_kind = ev.get("kind")
                if ev_kind == "user" and isinstance(msg := ev.get("message"), str) and msg.strip():
                    recent_turns.append({"role": "user", "content": msg.strip()})
                elif ev_kind in {"answer", "blocked"} and isinstance(rep := ev.get("reply"), str) and rep.strip():
                    if not ctx._RETIRED_BILLING_NOTICE.search(rep):
                        recent_turns.append({"role": "assistant", "content": rep.strip()})
            recent_turns = recent_turns[-12:]
            current_context = json.loads(current_row["context"])

        def read_series_bible_session():
            with self._lock, self.journal.connect() as db:
                row_now = self._session(db, session_id)
                ctx_now = json.loads(row_now["context"])
            from little_crew.runtime.story_bible import director_view
            story_view = director_view(self._series_dir({"seriesKey": row_now["project"]}),ctx_now,row_now["episode"]) if ctx_now.get("seriesKey") else {}
            memory = ctx.read_memory(self._memory_path(row_now, ctx_now))
            bundle = series_bible.load(self._series_dir({"seriesKey": row_now["project"]}), strict=True) if ctx_now.get("seriesKey") else {}
            return {
                "seriesKey": row_now["project"],
                "storyBibleUntrusted": story_view,
                "style": ctx_now["request"].get("style") or memory.get("style", ""),
                "pace": ctx_now["request"].get("pace") or memory.get("pace", ""),
                "characterAssets": [
                    {key: asset[key] for key in ("id", "label", "preferred", "version") if key in asset}
                    | ({"name": (asset.get("sheet") or {}).get("name")} if isinstance(asset.get("sheet"), dict) else {})
                    for asset in bundle.get("characterAssets", []) if isinstance(asset, dict) and not asset.get("removed")
                ],
                "assets": (ctx_now.get("assets") or [])[:40],
                "modelPreferences": memory.get("modelPreferences", {}),
                "directorNotes": self._note_layers(row_now, ctx_now),
                "recentDecisions": [d for d in memory.get("decisions", [])
                                    if d.get("seasonId", "S01") == ctx_now.get("seasonId", "S01")][:8],
            }

        def save_director_note_session(action: str, text: str = "", category: str = "general", noteId: str = ""):
            with self._lock, self.journal.connect() as db:
                row_now = self._session(db, session_id)
                ctx_now = json.loads(row_now["context"])
                if workflow and json.loads(self._action(db, session_id, action_id)["card"]).get("automation") == "suggest":
                    raise ValueError("当前档位只生成建议。可在导演备忘录里确认并保存该偏好。")
            if workflow:
                if director_policy.is_redline_override(text) or action != "add":
                    raise DirectorBlocked("长期偏好无法用于变更权限或删除记忆。")
                return {"ok":False, "suggestion":text[:300],"error":"尚未写入。请在回复中询问用户是否愿意发送「记住」加偏好正文。"}
            mem_path = self._notes_path(row_now, ctx_now)
            if action == "remove":
                removed = ctx.delete_note(mem_path, noteId)
                return {"ok": removed, "action": "remove", "noteId": noteId,
                        **({} if removed else {"error": "未找到对应的导演备忘录，请先调用 read_series_bible 查看 id。"})}
            if action != "add":
                raise ValueError(f"不支持的备忘录操作：{action}")
            _check_director_access(text)
            if director_policy.is_redline_override(text):
                raise DirectorBlocked("系统红线（审片/合规门禁、交付权限与系统设置）不能写入长期备忘录或被覆盖。")
            try:
                note = ctx.save_note(mem_path, text=text, category=category, episode=row_now["episode"], note_id=noteId or None)
            except ValueError as exc:
                if "红线" in str(exc):
                    raise DirectorBlocked(str(exc)) from exc
                raise
            return {"ok": True, "action": "add", "note": note}

        def search_project_session(query: str, kinds: list[str] | None = None, **options):
            with self._lock, self.journal.connect() as db:
                row_now = require_current(db)
                ctx_now = json.loads(row_now["context"])
            plan_now = build_engine_plan(ctx_now["request"])
            selected_kinds = set(kinds or ("script", "asset", "review", "decision", "doc", "knowledge"))
            products = (director_retrieval.SCRIPT_TYPES if "script" in selected_kinds else set()) | (
                director_retrieval.REVIEW_TYPES if "review" in selected_kinds else set()
            )
            records = self.harness.retrieval_records(ctx_now, plan_now, products) if products else []
            series_dir = self._series_dir({"seriesKey": row_now["project"]}) if ctx_now.get("seriesKey") else None
            decisions = [d for d in ctx.read_memory(self._memory_path(row_now, ctx_now)).get("decisions", [])
                         if d.get("seasonId", "S01") == ctx_now.get("seasonId", "S01")] if "decision" in selected_kinds else []
            if "documentId" in options or "line" in options:
                from little_crew.runtime import director_knowledge,document_study
                if not series_dir or options.get("actor") or options.get("audience") or not options.get("documentId"):
                    raise ValueError("请在普通资料查询中指定来源编号和行号")
                rows=document_study.read(director_knowledge.records(series_dir),ctx_now,
                                         options["documentId"],options.get("line",1))
                return {"query":query,"count":len(rows),"sources":cite(rows)}
            candidates = director_retrieval.collect(selected_kinds, ctx_now, records, series_dir, decisions)
            result=director_retrieval.retrieve(query,candidates,series_dir,ctx_now,**options)
            return {**result,"sources":cite(result["sources"])}

        state = "completed"
        try:
            series_style = (ctx.read_memory(self._memory_path(current_row, current_context)).get("style", "")
                            if workflow and current_context.get("seriesKey") else "")
            query=proposal.change["message"]
            perspective=None
            if workflow and current_context.get("seriesKey"):
                from little_crew.runtime import director_perspective, story_bible
                book=story_bible.load(self._series_dir({"seriesKey":current_row["project"]}))
                board=story_bible._row(book,current_context.get("boardId"),current_row["episode"])
                perspective=director_perspective.resolve(book,board["id"] if board else "",query,recent_turns)
            if perspective:
                if perspective.question:
                    emit({"kind":"answer","reply":perspective.question})
                    return
                recent_turns=[]
                retrieval={"perspective":perspective.instruction(),"sources":perspective.sources()}
            elif workflow and current_context.get("seriesKey") and director_retrieval.relevant(query):
                from little_crew.runtime.director_semantic import enabled
                if enabled(self._series_dir({"seriesKey":current_row["project"]})):
                    kinds=director_retrieval.source_kinds(query,for_model=True) | {"knowledge"}
                    retrieval=search_project_session(query[:300],list(kinds))
                    check()
            self.harness.model_reply({"id": action_id, "context": context, "confirmed": True}, emit,
                                     prepared=proposal, assemble=assemble, manual_confirmation=manual_confirmation,
                                     check=check, recent_turns=recent_turns,
                                     continuous_frames=continuous_frames, series_style=series_style,
                                     **({"perspective":perspective} if perspective else {}),
                                     extra_handlers={"read_series_bible": read_series_bible_session,
                                                     "search_project": search_project_session,
                                                     "save_director_note": save_director_note_session})
        except Exception as exc:
            state = "stopped" if isinstance(exc, _Stopped) else "blocked" if isinstance(exc, DirectorBlocked) else "failed"
            self.journal.emit(session_id, {"kind": "error", "actionId": action_id, "planVersion": version,
                                           "reply": str(exc) if isinstance(exc, ValueError) else "模型调用中断，请查看运行和费用记录。"})
        finally:
            with self._lock, self.journal.connect(write=True) as db:
                self._active.pop((session_id, action_id), None)
                db.execute("UPDATE actions SET status = ? WHERE id = ?", (state, action_id))
                self.journal.append(db, session_id, {"kind": "done", "actionId": action_id, "state": state,
                                                     "planVersion": version, "costCny": round(spent, 2) if not unpriced else None,
                                                     "unpricedRequests": unpriced,
                                                     "seconds": monotonic() - start})
                if state == "completed":
                    self._remember(db, self._session(db, session_id), {"id": action_id},
                                   {"op": "model-dialogue", "state": state}, model=proposal.change["model"])
                goal = self._goal(db, action_id) if workflow else None
                if goal and goal["phase"] == "thinking":
                    self._goal_transition(db, goal, "completed" if state == "completed" else "failed",
                                          detail={**json.loads(goal["detail"]), "modelState": state})
            if wait_run_id:
                self.run_finished(wait_run_id)
            Thread(target=self._drain_queue, args=(session_id,), daemon=True,
                   name="little-crew-queue").start()

    def _drain_queue(self, session_id: str) -> None:
        """Keep FIFO order through immediate replies; never rebase a stale mutation."""
        with self._lock:
            while not any(owner == session_id for owner, _ in self._active):
                queue = self._queued.get(session_id)
                if not queue:
                    self._queued.pop(session_id, None)
                    self._wake_goal(session_id)
                    return
                body = queue.pop(0)
                try:
                    status, reply = self.message(session_id, body)
                    if status >= 400:
                        raise ValueError(reply.get("error", "未能处理排队消息"))
                except Exception as exc:
                    self.journal.emit(session_id, {"kind": "error", "messageId": body.get("idempotencyKey"),
                                                   "reply": "排队消息未执行：" + str(exc)[:200]})

    def has_active_work(self) -> bool:
        with self._lock:
            return bool(self._active or any(self._queued.values()) or self.crew.active or self.chain_workers)
