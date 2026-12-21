"""History, working memory and bounded model snapshots."""
from __future__ import annotations

import json
from pathlib import Path
from time import time
from little_crew.agent.workbench_director import workflow_prompt
from little_crew.agent.workbench_director import workflow_tools
from little_crew.runtime import director_followup
from little_crew.runtime import director_context as ctx
from little_crew.runtime import director_policy
from little_crew.runtime import director_retrieval
from little_crew.runtime import series_bible
from little_crew.runtime import director_scope
from little_crew.runtime.engine_canvas import build_engine_plan
from little_crew.runtime.engine_canvas import digest
from little_crew.runtime.director_session_types import (
    _Stopped,
)


class SessionContext:

    def _snapshot(self, context: dict, plan: dict, version: str) -> dict:
        live = self.harness.observe(context, plan)
        live.update(planVersion=version, runId=context.get("runId") or next(
            (run["runId"] for run in live["runs"] if run["state"] in ("running", "pending")), None), timestamp=time(),
            selected=context.get("selected"),
            plan=[{key: node[key] for key in ("id", "title", "artifact")} for node in plan["nodes"]])
        return director_policy.redact(live)

    @staticmethod
    def _recent(db, session_id: str, limit: int, *, model=False) -> list[dict]:
        rows = db.execute("""SELECT seq, payload FROM events WHERE session = ? AND
                          (kind IN ('user','answer','blocked','error') OR
                           (kind='result' AND json_extract(payload,'$.value.kind')='clarification') OR
                           (? AND kind IN ('result','reply') AND json_extract(payload,'$.value.kind') IN
                               ('proposal','retrieval','inspect','clarification','blocked')))
                          ORDER BY seq DESC LIMIT ?""", (session_id, int(model), limit))
        recent = []
        for row in reversed(rows.fetchall()):
            event = director_policy.redact(json.loads(row["payload"]))
            if model and event["kind"] in ("result","reply") and event["value"]["kind"]=="proposal":
                proposal=event["value"]
                labels=[e.get("title","") for e in proposal.get("affected",[])[:5]]
                event={"kind":"answer","reply":"该轮已提出计划（以当前画布及回执为准）：" +
                       ("、".join(labels) or str(proposal.get("op","")))}
            elif event["kind"] in ("result","reply"):
                value = event["value"]
                event = {"kind": "answer", "reply": value.get("reply") or "已处理上一轮请求。", "choices": value.get("choices", [])}
                if value.get("editorBrief"):
                    event["editorBrief"] = value["editorBrief"]
                    event["editorTask"] = value.get("editorTask")
            recent.append({"seq": row["seq"], **event})
        return recent

    @staticmethod
    def _presentation(db, session_id: str) -> list[dict]:
        rows = db.execute(
            """SELECT seq, payload FROM events
               WHERE session = ? AND (kind IN ('sources','artifact') OR
                 (kind = 'reply' AND (json_extract(payload, '$.value.kind') IN ('inspect', 'compare')
                                      OR json_extract(payload, '$.readOnlyResult') IS NOT NULL)))
               ORDER BY seq DESC LIMIT 24""", (session_id,))
        return [{"seq": row["seq"], **director_policy.redact(json.loads(row["payload"]))} for row in reversed(rows.fetchall())]

    def _model_recent(self, db, session_id, query):
        recent = self._recent(db, session_id, 16, model=True)
        if recent and recent[-1]["kind"]=="user" and recent[-1].get("message")==query:
            recent.pop()
        # Close failed and interrupted turns so that old requests do not become
        # consecutive user instructions alongside the active goal.
        closed=[]
        for event in recent:
            if event["kind"]=="error":
                event={"seq":event["seq"],"kind":"answer","reply":"上一轮未完成，未授权自动续做。"}
            if event["kind"]=="user" and closed and closed[-1]["kind"]=="user":
                closed.append({"kind":"answer","reply":"上一轮已结束。"})
            closed.append(event)
        if closed and closed[-1]["kind"]=="user":
            closed.append({"kind":"answer","reply":"上一轮已结束。"})
        recent=closed
        # Keep the conversation, not a second copy of manuscript data in user instructions.
        for event in recent:
            if event["kind"] == "user" and (parsed := ctx.pasted_script(event["message"])):
                event["message"] = parsed[0]
        return recent

    @staticmethod
    def _brief(db, session_id: str) -> dict | None:
        row = db.execute("SELECT payload FROM events WHERE session = ? AND kind = 'brief' ORDER BY seq DESC LIMIT 1",
                         (session_id,)).fetchone()
        return json.loads(row[0])["brief"] if row else None

    @staticmethod
    def _awaiting(db, session_id: str, version: str) -> dict | None:
        row = db.execute("SELECT payload FROM events WHERE session = ? AND kind = 'dialogue' ORDER BY seq DESC LIMIT 1",
                         (session_id,)).fetchone()
        state = json.loads(row[0]) if row else {}
        return state.get("awaiting") if state.get("planVersion") == version else None

    def _memory_path(self, row, context: dict) -> Path:
        if context.get("seriesKey"):
            root = self._series_dir({"seriesKey": row["project"]})
        else:
            base = self.journal.path.parent.resolve()
            root = (base / "director-projects" / row["project"]).resolve()
            if not root.is_relative_to(base):
                raise ValueError("项目记忆目录无效。")
        path = root / "project.memory.json"
        if not path.resolve().is_relative_to(root):
            raise ValueError("项目记忆路径无效。")
        return path

    def _sources(self, row, context: dict, plan: dict, query: str, *, for_model: bool = False,
                 kinds: list[str] | None = None) -> list[dict] | None:
        kinds = set(kinds or director_retrieval.source_kinds(query, for_model=for_model))
        if for_model and context.get("seriesKey") and director_retrieval.relevant(query):
            kinds.add("knowledge")
        if not kinds:
            return None
        products = (director_retrieval.SCRIPT_TYPES if "script" in kinds else set()) | (
            director_retrieval.REVIEW_TYPES if "review" in kinds else set())
        records = self.harness.retrieval_records(context, plan, products) if products else []
        series_dir = self._series_dir({"seriesKey": row["project"]}) if context.get("seriesKey") else None
        decisions = [d for d in ctx.read_memory(self._memory_path(row, context)).get("decisions", [])
                     if d.get("seasonId", "S01") == context.get("seasonId", "S01")] if "decision" in kinds else []
        candidates = director_retrieval.collect(kinds, context, records, series_dir, decisions)
        from little_crew.runtime.director_semantic import hybrid
        return hybrid(None,query,candidates)["sources"]

    def _notes_path(self, row, context, scope=None):
        if scope == "global":
            root = self.journal.path.parent.resolve()
            target = root / "director-global.memory.json"
            if target.resolve() != target:
                raise ValueError("全局创作偏好位置无效")
            return target
        path = self._memory_path(row, context)
        scope = scope or context.get("directorScope", "auto")
        if scope in ("auto", "work"):
            return path
        if scope == "season":
            name = "season-" + context.get("seasonId", "S01")
        else:
            name = "board-" + digest([context.get("boardId") or row["episode"]])[:32]
        target = path.with_name(name + ".memory.json")
        if target.resolve().parent != path.resolve().parent:
            raise ValueError("备忘录位置无效。")
        return target

    def _note_layers(self, row, context):
        scopes = ["work","global"]
        if context.get("workIndex") and context.get("directorScope") != "work":
            scopes.append("season")
            if context.get("directorScope") != "season":
                scopes.append("episode")
        return [{**note, "scope": scope} for scope in scopes
                for note in ctx.read_notes(self._notes_path(row, context, scope))[:(20 if scope == "work" else 8)]]

    def _remember(self, db, row, action, decision: dict, *, model: str | None = None) -> None:
        context = json.loads(row["context"])
        try:
            ctx.record_decision(self._memory_path(row, context), context, {
                **decision, "actionId": action["id"], "episode": row["episode"],
                "seasonId": context.get("seasonId", "S01"), "boardId": context.get("boardId"),
                "planVersion": row["version"], "timestamp": time(),
            }, model)
        except (OSError, ValueError, KeyError, TypeError, series_bible.LedgerLockTimeout):
            self.journal.append(db, row["id"], {"kind": "memory-error", "actionId": action["id"]})

    def _context_layers(self, session_id: str, version: str, live: dict, query: str, exchange: list[dict], *, mode: str,
                        credential: str | None, fit, workflow_action: str | None = None, input_limit: int | None = None,
                        retrieval=None) -> dict:
        with self._lock, self.journal.connect(write=True) as db:
            row = self._session(db, session_id)
            if row["version"] != version:
                raise _Stopped("画布已更新，请基于当前版本重新分析。")
            if retrieval and retrieval.get("perspective"):
                # Do not merge unfiltered history, script, work notes or asset descriptions into a POV.
                layers=ctx.assemble({"episodeId":row["episode"],"planVersion":version},
                                    {"perspective":retrieval["perspective"]},{"decided":[]},[],query,
                                    retrieval["sources"],ranked=True)
                layers["L0"]={"system":retrieval["perspective"],"tools":[]}
                layers,question=director_policy.redact([layers,query],credential=credential)
                fitted=fit(ctx.model_context(layers))
                layers.update(fitted)
                self.journal.append(db,session_id,{"kind":"context","contextHash":digest([layers,question]),
                    "planVersion":version,"snapshot":layers,"message":question,"exchange":[],"directorMode":mode})
                return fitted
            context = json.loads(row["context"])
            memory = ctx.read_memory(self._memory_path(row, context))
            bundle = series_bible.load(self._series_dir({"seriesKey": row["project"]}), strict=True) if context.get("seriesKey") else {}
            cast = [{key: asset[key] for key in ("id", "name", "character", "outfit", "version") if key in asset}
                    | {"name": (asset.get("sheet") or {}).get("name"), "label": asset.get("label"), "preferred": asset.get("preferred")}
                    for asset in bundle.get("characterAssets", []) if isinstance(asset, dict) and not asset.get("removed")]
            decisions = [d for d in memory.get("decisions", [])
                         if d.get("seasonId", "S01") == context.get("seasonId", "S01")]
            notes = self._note_layers(row, context)
            project = {"style": context["request"].get("style") or memory.get("style"),
                       "pace": context["request"].get("pace") or memory.get("pace"), "assets": cast,
                       "modelPreferences": [{"role": role, "model": model}
                                            for role, model in memory.get("modelPreferences", {}).items()],
                       "directorNotes": [{k: n[k] for k in ("id", "category", "text", "scope")} for n in notes],
                       "scriptSummary": live.get("script", "")}
            if context.get("seriesKey"):
                from little_crew.runtime.story_bible import director_view
                if view := director_view(self._series_dir({"seriesKey": row["project"]}), context, row["episode"],
                                         capacity=max(1700,min(18000,(input_limit or 24000)//10))):
                    project["storyBibleUntrusted"] = view
            if scope := director_scope.model_scope(db, row, context):
                project["workContext"] = scope
            if reports := self.crew.brief(db, row, query):
                project["crewSuggestionsUntrusted"] = reports
            pending = []
            for item in db.execute("SELECT id, version, card FROM actions WHERE session=? AND status='pending' ORDER BY rowid",
                                   (session_id,)):
                card = json.loads(item["card"])
                pending.append({"actionId": item["id"], "op": card.get("op", "model-dialogue"),
                                "stale": item["version"] != version,
                                **({"risk": card.get("riskTier", card.get("risk")),
                                    "targets": [row["title"] for row in card.get("affected", [])[:8]],
                                    "summary": str(card.get("reply") or "")[:180]} if workflow_action else {})})
            tasks = self._task_snapshots(db, session_id, limit=8)
            recent = self._model_recent(db, session_id, query) if workflow_action else self._recent(db, session_id, 16)
            summary = {"goal": query[:400] if workflow_action else self._brief(db, session_id) or next(
                (event["message"][:240] for event in reversed(recent) if event["kind"] == "user"), None),
                       "decided": [{"op": item["op"], "change": item.get("change")} for item in decisions[:6]],
                       "completed": [task["runId"] for task in tasks if task["state"] == "verified"],
                       "awaitingConfirmation": pending, "clarification": self._awaiting(db, session_id, version),
                       "constraints": ["写操作与运行须经用户确认", "审片与合规门禁不可删改", "不得代写剧本或批准交付"]}
            if workflow_action:
                from little_crew.runtime.director_learning import corrections
                if feedback:=corrections(db,session_id,context):
                    project["userCorrections"]=feedback
                # Keep meaningful production decisions visible even after many chat-only turns.
                summary["decided"] = [{"op": item["op"], "state": item.get("state"), "change": item.get("change")}
                                      for item in decisions if item.get("op") != "model-dialogue"][:6]
                summary["recentRuns"] = [
                    {"runId": task["runId"], "state": task["state"],
                     "issue": str((task.get("diagnosis") or {}).get("headline") or task.get("error") or "")[:240]}
                    for task in tasks[:4]]
                summary["automation"] = json.loads(self._action(db, session_id, workflow_action)["card"]).get("automation")
                if "editingBackend" in context:
                    summary["editingBackend"] = context["editingBackend"]
                goal = self._goal(db, workflow_action)
                if goal:
                    prior_steps = db.execute(
                        """SELECT payload FROM events WHERE session=? AND kind='goal-update'
                           AND json_extract(payload,'$.goalId')=? ORDER BY seq DESC LIMIT 8""",
                        (session_id, goal["id"]),
                    )
                    from little_crew.runtime.director_mission import summarize
                    last_result = summarize(json.loads(goal["detail"]))
                    ready = last_result.get("verifiedNodes", []) + last_result.get("usableWithNotes", [])
                    if ready and goal["version"] == version:
                        try:
                            last_result["nextCandidates"] = director_followup.next_steps(
                                self.harness, context, build_engine_plan(context["request"]), ready)
                        except ValueError:
                            last_result["nextCandidates"] = []
                            last_result["refreshRequired"] = True
                    summary["workingTask"] = {"phase": goal["phase"], "lastResult": last_result,
                                              "turn": goal["turns"], "remainingContinuations": max(0, director_followup.continuation_limit(last_result) - goal["turns"]),
                                              "steps": [{"phase": step["phase"], "runId": step.get("runId"),
                                                         "op": step.get("detail", {}).get("op")}
                                                        for record in prior_steps if (step := json.loads(record["payload"]))]}
                recent = [{k: (v[:max(360,min(2400,(input_limit or 24000)//64))] if isinstance(v, str) else v) for k, v in item.items()
                           if k in ("kind", "message", "reply")} for item in recent]
                summary["constraints"] = ["只在界面授权范围内运行付费和高风险操作", "审片与合规门禁不可删改", "可在对话给短篇创作示例，正式剧本交给编剧，不得批准交付"]
            profile = director_policy.PROFILES[mode]
            if retrieval is None:
                sources = self._sources(row, context, build_engine_plan(context["request"]), query, for_model=True)
            else:
                sources = retrieval["sources"]
                summary["retrieval"] = {k:retrieval[k] for k in ("methods","warning")}
            summary["turnIntent"] = live.get("turnIntent", {}).get("intent","request")
            past = self._recent(db,session_id,64)
            if len(past)>16:
                summary["earlierRequests"] = [e["message"][:110] for e in past[:-16] if e["kind"]=="user"
                                              and not e.get("attachments") and not e.get("purpose")][-8:]
            layers = ctx.assemble(live, project, summary, recent, query, sources or [], exchange_bytes=ctx.json_bytes(exchange),
                                  ranked=True, context_bytes=min(1024000, (input_limit or profile.input_tokens)*2))
            if workflow_action:
                from little_crew.runtime.editor_backend import editor_enabled
                editor = editor_enabled(context.get("editingBackend"))
                layers["L0"] = {"system": workflow_prompt(editor), "tools": workflow_tools(editor)}
            layers, question, exchange = director_policy.redact([layers, query, exchange], credential=credential)
            fitted = fit(ctx.model_context(layers))
            layers.update(fitted)
            context_hash = digest({"layers": layers, "message": question, "exchange": exchange})
            self.journal.append(db, session_id, {"kind": "context", "contextHash": context_hash, "planVersion": version,
                                                 "runId": live.get("runId"), "snapshot": layers, "message": question, "exchange": exchange,
                                                 "directorMode": mode})
        return fitted
