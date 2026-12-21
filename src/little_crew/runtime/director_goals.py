"""Persist, wake and recover director goals."""
from __future__ import annotations

import json
import logging
from dataclasses import replace
from little_crew.runtime import director_followup, director_mission
from little_crew.runtime import director_policy
from little_crew.runtime.director_journal import encode
from little_crew.runtime.director_task import task_snapshot
from little_crew.runtime.engine_canvas import build_engine_plan


class GoalLifecycle:

    def _goal_transition(self, db, goal, phase, *, action_id=None, version=None, run_id=None, follow_up=None, detail=None):
        if not goal or goal["phase"] in {"completed", "failed", "stopped"}:
            return
        action_id = action_id or goal["action_id"]
        version = version or goal["version"]
        run_id = run_id or goal["run_id"]
        follow_up = goal["follow_up"] if follow_up is None else int(follow_up)
        prior = json.loads(goal["detail"])
        detail = prior if detail is None else director_policy.redact(detail)
        if prior.get("objective"):
            detail["objective"]=prior["objective"]
        if prior.get("deliveries") and "deliveries" not in detail:
            detail["deliveries"]=prior["deliveries"]
        if (prior.get("assignment") and action_id==goal["action_id"] and phase not in ("failed","completed","stopped")
                and "assignment" not in detail and "transition" not in detail):
            detail["assignment"]=prior["assignment"]
        if "frameTarget" in prior:
            director_followup.advance_frames(prior, phase, detail)
            if phase == "completed":
                session = self._session(db, goal["session"])
                try:
                    counts = {}
                    reason = director_followup.frame_progress(
                        self.harness, json.loads(session["context"]), prior["frameTarget"],
                        self._media_root() if self._media_root else None, counts=counts)
                    if counts:
                        detail["frameMetrics"] = counts
                        if reason and counts["usable"] == counts["total"]:
                            detail.update(state="usable", reason=reason if counts.get("unreviewed") else
                                          "首帧可继续制作，已保留验收意见。")
                            reason = None
                except (ValueError, OSError):
                    reason = "暂时无法核验首帧，请检查画布与本地文件。"
                if reason:
                    phase = "paused"
                    detail.update(state="unverified", reason=reason)
        db.execute("UPDATE goals SET phase=?,action_id=?,version=?,run_id=?,follow_up=?,detail=? WHERE id=?",
                   (phase, action_id, version, run_id, follow_up, encode(detail), goal["id"]))
        self.journal.append(db, goal["session"], {"kind": "goal-update", "goalId": goal["id"], "phase": phase,
                                                "stepActionId": action_id, "runId": run_id, "detail": detail})

    def record_season_result(self, db, run_id: str) -> None:
        row = db.execute("SELECT session, result FROM season_tickets WHERE run_id=? AND observed=0",
                         (run_id,)).fetchone()
        if row is None:
            return
        task = self.harness.task(run_id)
        if not task or task["state"] in {"pending", "running", "paused", "pause-requested", "stop-requested"}:
            return
        result = json.loads(row["result"])
        outcome = director_followup.receipt(task, self._runs.get(run_id), self._media_root() if self._media_root else None)
        self.journal.append(db, row["session"], {**outcome, "kind": "season-result", "runId": run_id,
                            "boardId": result["boardId"], "episodeId": result["episodeId"],
                            "planVersion": result["planVersion"], "state": task["state"],
                            "seconds": task["seconds"], "steps": task["steps"], "error": task["error"]})
        db.execute("UPDATE season_tickets SET observed=1 WHERE run_id=?", (run_id,))

    def _review_adjustment(self, db, session, goal, task, run, detail):
        """Stage at most one suggestion on the original, approved task's current canvas."""
        context = json.loads(session["context"])
        plan = build_engine_plan(context["request"])
        decision = director_followup.visual_decision(task, run.result.get("nodes", {}))
        if not decision:
            return False
        detail.update(adjustment=decision, reason=decision["reason"])
        if (not goal["follow_up"] or decision["kind"] != "repair"
                or task["proposalId"] != goal["action_id"]
                or goal["turns"] >= director_followup.continuation_limit(json.loads(goal["detail"]))
                or plan["hash"] != task["planHash"] or run.state != "succeeded"
                or task["state"] != "unverified" or task.get("diagnosis")
                or any(step["status"] != "verified" and step["id"] != decision["nodeId"]
                       for step in task["steps"])):
            return False
        if db.execute("SELECT 1 FROM actions WHERE session=? AND status='pending'", (session["id"],)).fetchone():
            detail["reason"] = "请先处理已有待确认计划，再核对抽检意见。"
            return False
        root = json.loads(self._action(db, session["id"], goal["id"])["proposal"])["change"]
        allow_roles = not any(item.get("mention") for item in root.get("attachments", []))
        try:
            card = director_followup.propose_adjustment(self.harness, context, plan, decision, allow_roles=allow_roles)
            card = self._save_card(db, session, context, card, workflow_automation="suggest")
        except (ValueError, OSError) as exc:
            detail["reason"] = f"暂不能提交调整计划：{exc}"
            return False
        detail.update(reason=decision["reason"], op=card["op"])
        self._goal_transition(db, goal, "waiting_approval", action_id=card["id"], detail=detail)
        self.journal.append(db, session["id"], {"kind": "adjustment-proposal", "actionId": card["id"],
                                               "goalId": goal["id"], "runId": run.run_id,
                                               "planVersion": session["version"], "decision": decision["kind"]})
        return True

    def run_finished(self, run_id: str) -> None:
        run = self._runs.get(run_id)
        if not run or run.state in {"pending", "running"}:
            return
        try:
            self.crew.finished(run)
        except Exception:
            logging.getLogger(__name__).exception("剧组讨论同步失败，继续核验运行结果 %s", run_id)
        ready = []
        with self._lock, self.journal.connect(write=True) as db:
            self.record_season_result(db, run_id)
            goals = db.execute("SELECT * FROM goals WHERE run_id=? AND phase='waiting_run'", (run_id,)).fetchall()
            for goal in goals:
                session = self._session(db, goal["session"])
                task = self.harness.task(run_id)
                if not task:
                    # A manual run has no Director receipt. Check its actual records against this plan.
                    records = (run.result or {}).get("nodes", {})
                    plan = build_engine_plan(json.loads(session["context"])["request"])
                    steps = [{k: node[k] for k in ("id", "artifact", "title")}
                             for node in plan["nodes"] if node["id"] in records]
                    task = task_snapshot(replace(run, director_task={"steps": steps, "planHash": plan["hash"],
                                                                     "proposalId": None}), None)
                    if len(steps) != len(records) or run.state != "succeeded" and task["state"] == "verified":
                        task["state"] = "unverified"
                replan = (run.result or {}).get("replan")
                outcome = director_followup.receipt(task, run, self._media_root() if self._media_root else None)
                detail = {"runId": run_id, "state": task["state"], **outcome,
                          **{key: task[key] for key in ("error", "diagnosis") if task.get(key)}}
                previous=json.loads(goal["detail"]).get("deliveries",[])
                receipt=director_mission.delivery(task,outcome)
                assignment=json.loads(goal["detail"]).get("assignment") or {}
                planned={item["nodeId"]:item for item in assignment.get("steps",[])}
                for step in receipt["steps"]:
                    if item:=planned.get(step["nodeId"]):
                        step.update(role=item["role"],level=item["level"])
                detail["deliveries"]=[*[d for d in previous if d["runId"]!=run_id],receipt][-5:]
                if recovery:=director_mission.recovery(task,outcome):
                    detail["recovery"]=recovery
                    if recovery.get("reason"):
                        detail["reason"]=recovery["reason"]
                if session["version"] == goal["version"] and outcome["transition"] in ("advance", "review", "expand"):
                    from little_crew.runtime.crew_lineage import superseded
                    context = json.loads(session["context"])
                    records = self.harness._node_records(context, build_engine_plan(context["request"]))
                    if obsolete := superseded(run, records):
                        detail.update(state="unverified", reason=f"节点 {obsolete} 的产物或上游已变化，请核对后再继续。")
                        self._goal_transition(db, goal, "paused", detail=detail)
                        continue
                if detail.get("recovery",{}).get("kind")=="original" and outcome["transition"]!="missing":
                    self._goal_transition(db,goal,"paused",detail=detail)
                    continue
                if outcome["transition"] == "missing":
                    detail.update(state="unverified", reason="产物文件缺失或为空，请核对原任务和本地版本，暂不重新生成。")
                    self._goal_transition(db, goal, "paused", detail=detail)
                    continue
                if outcome["transition"] == "review":
                    if session["version"] != goal["version"]:
                        detail["reason"] = "抽检期间画布已变化，请重新核对当前版本。"
                    elif self._review_adjustment(db, session, goal, task, run, detail):
                        continue
                    self._goal_transition(db, goal, "paused", detail=detail)
                    continue
                if outcome["transition"] == "expand":
                    detail["nextPlanHash"] = replan["plan"]["hash"]
                    if replan.get("inheritedEdits"):
                        detail["inheritedEdits"] = replan["inheritedEdits"]
                    current_hash = build_engine_plan(json.loads(session["context"])["request"])["hash"]
                    if current_hash != detail["nextPlanHash"]:
                        self._goal_transition(db, goal, "waiting_canvas", detail=detail)
                        continue
                elif outcome["transition"] != "advance":
                    self._goal_transition(db, goal, "failed", detail=detail)
                    continue
                elif session["version"] != goal["version"]:
                    self._goal_transition(db, goal, "paused", detail={**detail, "reason": "运行期间画布已由用户改动"})
                    continue
                phase = "ready" if goal["follow_up"] else "completed"
                self._goal_transition(db, goal, phase, version=session["version"], detail=detail)
                if phase == "ready":
                    ready.append(goal["session"])
        for session_id in set(ready):
            self._wake_goal(session_id)

    def recover_goals(self) -> None:
        if not self.journal.path.is_file():
            return
        with self._lock, self.journal.connect(write=True) as db:
            for item in db.execute("SELECT id,session FROM production_chains WHERE phase IN ('running','pausing','comparing')").fetchall():
                if item["id"] not in self.chain_workers:
                    db.execute("UPDATE production_chains SET phase='interrupted' WHERE id=?", (item["id"],))
                    self.journal.append(db, item["session"], {"kind": "chain-interrupted", "chain": item["id"]})
            for ticket in db.execute("SELECT run_id FROM season_tickets WHERE run_id IS NOT NULL AND observed=0").fetchall():
                self.record_season_result(db, ticket["run_id"])
            for goal in db.execute("SELECT * FROM goals WHERE phase='thinking'").fetchall():
                if (goal["session"], goal["action_id"]) not in self._active:
                    self._goal_transition(db, goal, "paused", detail={"reason": "服务重启中断了分析，请复核后继续"})
            waiting = db.execute("SELECT DISTINCT run_id FROM goals WHERE phase='waiting_run'").fetchall()
            ready = db.execute("SELECT DISTINCT session FROM goals WHERE phase='ready'").fetchall()
        for row in waiting:
            self.run_finished(row["run_id"])
        for row in ready:
            self._wake_goal(row["session"])

    def _wake_goal(self, session_id: str) -> None:
        with self._lock:
            if self._queued.get(session_id) or any(owner == session_id for owner, _ in self._active):
                return
            with self.journal.connect(write=True) as db:
                goal = db.execute("SELECT * FROM goals WHERE session=? AND phase='ready' ORDER BY rowid LIMIT 1",
                                  (session_id,)).fetchone()
                if not goal:
                    return
                row = self._session(db, session_id)
                limit = director_followup.continuation_limit(json.loads(goal["detail"]))
                if row["version"] != goal["version"] or goal["turns"] >= limit:
                    reason = ("画布版本已变化，请核对后继续" if row["version"] != goal["version"]
                              else f"已到本次连续调度上限（{limit} 轮），请复核后继续")
                    self._goal_transition(db, goal, "paused", detail={"reason": reason})
                    return
                root = self._action(db, session_id, goal["id"])
                seed = json.loads(root["proposal"])["change"]
                original_card = json.loads(root["card"])
                context = json.loads(row["context"])
                request = {"message": seed["message"], "context": context, "brief": seed.get("brief"),
                           "followup": seed.get("followup")}
                mode = seed["directorMode"]
                try:
                    reply = self._model_reply(db, row, context, request, {
                        "modelId": seed["model"], "reasoningEffort": seed.get("reasoningEffort"), "workflowVersion": 2,
                        "expectedProviderHash": seed["providerHash"],
                        "automation": original_card.get("automation", "suggest"),
                    }, seed.get("attachments", []), mode=mode, auto_start=mode != "analysis")
                except ValueError as exc:
                    self._goal_transition(db, goal, "paused", detail={"reason": str(exc)})
                    return
                new_action = reply["id"]
                db.execute("UPDATE goals SET turns=turns+1 WHERE id=?", (goal["id"],))
                self._goal_transition(db, goal, "thinking" if reply["risk"] == "low" else "waiting_analysis",
                                      action_id=new_action)
                self.journal.append(db, session_id, {"kind": "goal-model", "goalId": goal["id"],
                                                     "modelActionId": new_action, "autoStart": reply["risk"] == "low"})
            if reply["risk"] == "low":
                self.confirm(session_id, {"actionId": new_action, "expectedPlanVersion": row["version"],
                                          "idempotencyKey": new_action, "decision": "approve"}, automatic=True)
