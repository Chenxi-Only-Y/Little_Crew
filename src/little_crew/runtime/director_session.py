"""Local director session protocol. Production execution stays in DirectorHarness."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, replace
from pathlib import Path
from threading import Event, RLock, Thread
from time import monotonic, time
from uuid import uuid4

from little_crew.agent.workbench_director import mentioned_nodes
from little_crew.runtime import director_context as ctx, director_conversation, director_policy, director_retrieval, series_bible
from little_crew.runtime.director_harness import DirectorBlocked, DirectorHarness, Proposal, _check_director_access
from little_crew.runtime.director_journal import DirectorJournal, encode
from little_crew.runtime.engine_canvas import build_engine_plan, digest, workflow_board_identity


_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")
_PENDING_LIMIT = 32


def selected_director_mode(requested: str, message: str, prior: str | None) -> str:
    """自动模式选档（2026-12-06）：短跟进沿用上一轮的「编排」。

    ``白模呢`` / ``可以`` / ``继续`` 这类消息本身不含任务关键词，旧逻辑会判成
    「对话」——对话模式只有只读工具，小导就无法加节点或运行，只能反复问。
    用户显式选了模式时仍严格按用户的选择。
    """
    if requested != "auto":
        return requested
    inferred = director_policy.infer_model_mode(message)
    if inferred == "chat" and prior == "orchestration":
        return "orchestration"
    return inferred


class SessionConflict(ValueError):
    pass


class SessionMissing(ValueError):
    pass


class _Stopped(ValueError):
    pass


class DirectorSessions:
    def __init__(self, directory: Path, harness: DirectorHarness, series_dir) -> None:
        self.journal = DirectorJournal(directory / "director-sessions.sqlite3")
        self.harness = harness
        self._series_dir = series_dir
        self._lock = RLock()
        self._active: dict[tuple[str, str], Event] = {}
        self._queued: dict[str, list[dict]] = {}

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
                _, canvas_hash = self._canvas(project, episode, context)
                if previous.get("boardId") and previous["boardId"] != context.get("boardId"):
                    raise SessionConflict("会话所属画布已经变化。")
                changed = canvas_hash != ctx.plan_version(previous)
                if changed and body.get("expectedPlanVersion") != row["version"]:
                    raise SessionConflict("会话中的计划已经变化，请刷新。")
                version = digest([canvas_hash, uuid4().hex]) if changed else row["version"]
                db.execute("UPDATE sessions SET mode = ?, version = ?, context = ? WHERE id = ?",
                           (mode, version, encode(context), session_id))
                if (mode, version) != (row["mode"], row["version"]):
                    self.journal.append(db, session_id, {"kind": "sync", "mode": mode, "planVersion": version})
            else:
                session_id = uuid4().hex
                context = body.get("context", {"request": {"episodeId": episode, "manual": True}, "edits": {}})
                _, canvas_hash = self._canvas(project, episode, context)
                version = digest([canvas_hash, session_id])
                db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?)",
                           (session_id, project, episode, mode, version, encode(context)))
                self.journal.append(db, session_id, {"kind": "session", "projectId": project, "episodeId": episode,
                                                     "mode": mode, "planVersion": version})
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
            tasks = self._task_snapshots(db, session_id)
            presentation = self._presentation(db, session_id)
            proposals = [{"card": director_policy.redact(json.loads(item["card"])), "state": item["status"]}
                         for item in db.execute(
                             "SELECT card, status FROM actions WHERE session = ? AND status IN "
                             "('applied', 'apply-failed', 'failed', 'rejected', 'submitted', 'applying', 'dispatching') "
                             "ORDER BY rowid DESC LIMIT 32", (session_id,))
                         if json.loads(item["card"]).get("kind") == "proposal"]
            return {"id": session_id, "projectId": row["project"], "episodeId": row["episode"], "mode": row["mode"],
                    "planVersion": version, "snapshot": self._snapshot(context, plan, version), "pending": pending,
                    "running": running, "unresolved": unresolved, "recent": recent, "lastEventId": latest, "tasks": tasks,
                    "presentation": presentation, "proposals": list(reversed(proposals))}

    def _snapshot(self, context: dict, plan: dict, version: str) -> dict:
        live = self.harness.observe(context, plan)
        live.update(planVersion=version, runId=context.get("runId") or next(
            (run["runId"] for run in live["runs"] if run["state"] in ("running", "pending")), None), timestamp=time(),
            selected=context.get("selected"),
            plan=[{key: node[key] for key in ("id", "title", "artifact")} for node in plan["nodes"]])
        return director_policy.redact(live)

    @staticmethod
    def _recent(db, session_id: str, limit: int) -> list[dict]:
        rows = db.execute("SELECT seq, payload FROM events WHERE session = ? AND kind IN ('user','answer','blocked','error') "
                          "ORDER BY seq DESC LIMIT ?", (session_id, limit))
        return [{"seq": row["seq"], **director_policy.redact(json.loads(row["payload"]))} for row in reversed(rows.fetchall())]

    @staticmethod
    def _presentation(db, session_id: str) -> list[dict]:
        rows = db.execute(
            """SELECT seq, payload FROM events
               WHERE session = ? AND (kind IN ('sources','artifact') OR
                 (kind = 'reply' AND (json_extract(payload, '$.value.kind') IN ('inspect', 'compare')
                                      OR json_extract(payload, '$.readOnlyResult') IS NOT NULL)))
               ORDER BY seq DESC LIMIT 24""", (session_id,))
        return [{"seq": row["seq"], **director_policy.redact(json.loads(row["payload"]))} for row in reversed(rows.fetchall())]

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

    def _sources(self, row, context: dict, plan: dict, query: str, *, for_model: bool = False) -> list[dict] | None:
        kinds = director_retrieval.source_kinds(query, for_model=for_model)
        if not kinds:
            return None
        products = (director_retrieval.SCRIPT_TYPES if "script" in kinds else set()) | (
            director_retrieval.REVIEW_TYPES if "review" in kinds else set())
        records = self.harness.retrieval_records(context, plan, products) if products else []
        series_dir = self._series_dir({"seriesKey": row["project"]}) if context.get("seriesKey") else None
        decisions = ctx.read_memory(self._memory_path(row, context)).get("decisions", []) if "decision" in kinds else []
        candidates = director_retrieval.collect(kinds, context, records, series_dir, decisions)
        return director_retrieval.search(query, candidates)

    def _remember(self, db, row, action, decision: dict, *, model: str | None = None) -> None:
        context = json.loads(row["context"])
        try:
            ctx.record_decision(self._memory_path(row, context), context, {
                **decision, "actionId": action["id"], "episode": row["episode"],
                "planVersion": row["version"], "timestamp": time(),
            }, model)
        except (OSError, ValueError, KeyError, TypeError):
            self.journal.append(db, row["id"], {"kind": "memory-error", "actionId": action["id"]})

    def _context_layers(self, session_id: str, version: str, live: dict, query: str, exchange: list[dict], *, mode: str,
                        credential: str | None, fit) -> dict:
        with self._lock, self.journal.connect(write=True) as db:
            row = self._session(db, session_id)
            if row["version"] != version:
                raise _Stopped("画布已更新，请基于当前版本重新分析。")
            context = json.loads(row["context"])
            memory = ctx.read_memory(self._memory_path(row, context))
            bundle = series_bible.load(self._series_dir({"seriesKey": row["project"]}), strict=True) if context.get("seriesKey") else {}
            cast = [{key: asset[key] for key in ("id", "name", "character", "outfit", "version") if key in asset}
                    | {"name": (asset.get("sheet") or {}).get("name"), "label": asset.get("label"), "preferred": asset.get("preferred")}
                    for asset in bundle.get("characterAssets", []) if isinstance(asset, dict) and not asset.get("removed")]
            decisions = memory.get("decisions", [])
            notes = ctx.read_notes(self._memory_path(row, context))[:20]
            project = {"style": context["request"].get("style") or memory.get("style"),
                       "pace": context["request"].get("pace") or memory.get("pace"), "assets": cast,
                       "modelPreferences": [{"role": role, "model": model}
                                            for role, model in memory.get("modelPreferences", {}).items()],
                       "directorNotes": [{"id": n["id"], "category": n["category"], "text": n["text"]} for n in notes],
                       "scriptSummary": live.get("script", "")}
            pending = [{"actionId": item["id"], "op": json.loads(item["card"]).get("op", "model-dialogue"),
                        "stale": item["version"] != version} for item in db.execute(
                "SELECT id, version, card FROM actions WHERE session = ? AND status = 'pending' ORDER BY rowid", (session_id,))]
            tasks = self._task_snapshots(db, session_id, limit=8)
            recent = self._recent(db, session_id, 16)
            summary = {"goal": self._brief(db, session_id) or next(
                (event["message"][:240] for event in recent if event["kind"] == "user"), None),
                       "decided": [{"op": item["op"], "change": item.get("change")} for item in decisions[:6]],
                       "completed": [task["runId"] for task in tasks if task["state"] == "verified"],
                       "awaitingConfirmation": pending, "clarification": self._awaiting(db, session_id, version),
                       "constraints": ["写操作与运行须经用户确认", "审片与合规门禁不可删改", "不得代写剧本或批准交付"]}
            profile = director_policy.PROFILES[mode]
            sources = self._sources(row, context, build_engine_plan(context["request"]), query, for_model=True)
            layers = ctx.assemble(live, project, summary, recent, query, sources or [], exchange_bytes=ctx.json_bytes(exchange),
                                  ranked=True, context_bytes=profile.input_tokens)
            layers, question, exchange = director_policy.redact([layers, query, exchange], credential=credential)
            fitted = fit(ctx.model_context(layers))
            layers.update(fitted)
            context_hash = digest({"layers": layers, "message": question, "exchange": exchange})
            self.journal.append(db, session_id, {"kind": "context", "contextHash": context_hash, "planVersion": version,
                                                 "runId": live.get("runId"), "snapshot": layers, "message": question, "exchange": exchange,
                                                 "directorMode": mode})
        return fitted

    def _save_card(self, db, row, context: dict, card: dict, *, paid: bool = False, auto_start_model: bool = False) -> dict:
        proposal = self.harness.detach(card["id"])
        count = db.execute("SELECT COUNT(*) FROM actions WHERE session = ? AND status = 'pending'", (row["id"],)).fetchone()[0]
        if count >= _PENDING_LIMIT:
            raise ValueError("本会话待确认的操作较多，请先处理几项。")
        can_auto = paid and proposal.change.get("op") == "model-dialogue" and (
            proposal.change.get("directorMode") == "chat" or auto_start_model
        )
        risk = "low" if can_auto else "confirm"
        card = {**card, "risk": risk, "expectedPlanVersion": row["version"], "paid": paid, "controlRunId": context.get("runId")
                if proposal.change["op"] in ("pause", "resume", "cancel") else None}
        db.execute("INSERT INTO actions(id, session, version, context, card, proposal, status) VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (card["id"], row["id"], row["version"], encode(context), encode(card), encode(asdict(proposal)), "pending"))
        self.journal.append(db, row["id"], {"kind": "offer" if paid else "proposal", "actionId": card["id"],
                                             "planVersion": row["version"], "card": card})
        return card

    @staticmethod
    def _attachments(raw: object, plan: dict) -> list[dict]:
        if not isinstance(raw, list) or len(raw) > 6:
            raise ValueError("每条消息最多附加 6 项素材。")
        by_id = {node["id"]: node for node in plan["nodes"]}
        inputs = []
        aliases: set[str] = set()
        for item in raw:
            if not isinstance(item, dict) or not isinstance(name := item.get("name"), str) or not 0 < len(name) <= 128:
                raise ValueError("素材名称无效。")
            kind = item.get("kind")
            attachment = {"kind": kind, "name": name}
            if kind == "text" and isinstance(text := item.get("text"), str) and 0 < len(text.strip()) <= 12000:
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
            elif (kind in ("image", "video", "audio") and isinstance(url := item.get("url"), str)
                  and re.fullmatch(r"/v1/(?:workflow-media|canvas-images)/[a-f0-9]{32}\.(?:png|jpg|webp|mp4|wav)", url)):
                attachment["url"] = url
            else:
                raise ValueError("素材不可用，或引用的节点已移出当前画布。")
            inputs.append(attachment)
        return inputs

    def message(self, session_id: str, body: dict) -> tuple[int, dict]:
        if "stopActionId" in body:
            return 200, self.stop(session_id, body["stopActionId"])
        key = self._key(body.get("idempotencyKey"))
        message = body.get("message")
        if not isinstance(message, str) or not 0 < len(message.strip()) <= 12100:
            raise ValueError("请输入 1–12100 字的调度要求。")
        requested_mode = body.get("directorMode", "auto")
        if not isinstance(requested_mode, str) or requested_mode not in {*director_policy.PROFILES, "auto"}:
            raise ValueError("小导处理模式无效。")
        signature = digest(body)
        message = director_policy.redact(message)
        with self._lock:
            busy = any(owner == session_id for owner, _ in self._active)
            if busy:
                queue = self._queued.setdefault(session_id, [])
                if len(queue) >= 8:
                    raise SessionConflict("排队消息已满，请等当前任务完成后再发。")
                queue.append(body)
                return 202, {"kind": "clarification", "risk": "low", "queued": True,
                             "reply": "当前任务还在处理，这条要求已排队；完成后会自动继续。"}
            with self.journal.connect(write=True) as db:
                row = self._session(db, session_id)
                prior = db.execute("SELECT signature, response FROM requests WHERE session = ? AND key = ?",
                                   (session_id, key)).fetchone()
                if prior:
                    if prior["signature"] != signature:
                        raise SessionConflict("同一幂等键已用于其他消息。")
                    if not prior["response"]:
                        raise SessionConflict("消息已接收，请在审计记录核对状态。")
                    return tuple(json.loads(prior["response"]))
                if body.get("expectedPlanVersion") != row["version"]:
                    raise SessionConflict("画布版本已经变化，请重新提出。")
                context = json.loads(row["context"])
                if body.get("runId"):
                    if not isinstance(body["runId"], str) or not re.fullmatch(r"[a-f0-9]{12}", body["runId"]):
                        raise ValueError("运行任务标识无效。")
                    context["runId"] = body["runId"]
                plan, _ = self._canvas(row["project"], row["episode"], context)
                references = director_policy.redact(self._attachments(body.get("attachments", []), plan))
                bindings = {str(item["mention"]): item["nodeId"] for item in references if "mention" in item}
                mentioned_nodes(message, bindings)
                db.execute("INSERT INTO requests(session, key, signature) VALUES (?, ?, ?)", (session_id, key, signature))
                self.journal.append(db, session_id, {"kind": "user", "message": message, "messageId": key,
                                                     "runId": context.get("runId"), "planVersion": row["version"], "attachments": references})
                brief = self._brief(db, session_id)
            strategy = body.get("directorStrategy")
            if strategy not in {"auto", "fast", "smart"}:
                strategy = "auto"
            start = monotonic()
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
                                prior_atts = json.loads(prior_row["payload"]).get("attachments") or []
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
                            if len(source) > 12000:
                                raise ValueError("合并剧本超过 12000 字，请使用「导入剧本并编排」分集处理。")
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
                    if smart_llm:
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
                                             "reasoningEffort": body.get("reasoningEffort"), "directorMode": mode}, attachments=references)
        except DirectorBlocked:
            raise
        except ValueError:
            if not fallback:
                raise
            return {"kind": "clarification", "reply": fallback + "\n\n当前连接的模型暂时无法分析，可以检查模型是否可用。",
                    "modelSuggested": False}
        return {"kind": "offer", **self._save_card(db, row, context, {**offer, "message": request["message"]},
                                                   paid=True, auto_start_model=auto_start)}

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
                if action["status"] != "pending":
                    raise SessionConflict("该操作已处理，请查看审计。")
                version = body.get("expectedPlanVersion")
                if decision == "approve" and not (version == action["version"] == row["version"]):
                    raise SessionConflict("待确认操作对应旧计划，请重新提出。")
                proposal = Proposal(**json.loads(action["proposal"]))
                context = json.loads(action["context"])
                paid = card["paid"]
                if automatic and not (paid and card["risk"] == "low"
                                      and proposal.change.get("op") == "model-dialogue"
                                      and proposal.change.get("directorMode") in {"chat", "orchestration"}):
                    raise DirectorBlocked("此操作须在界面确认。")
                if decision == "approve" and paid and any(owner == session_id for owner, _ in self._active):
                    raise SessionConflict("本会话正在分析，请等待完成或停止后再确认。")
                status = "rejected" if decision == "reject" else "running" if paid else "dispatching"
                db.execute("UPDATE actions SET status = ?, decision_key = ? WHERE id = ?", (status, key + ":" + decision, action_id))
                self.journal.append(db, session_id, {"kind": "confirmation", "actionId": action_id, "decision": decision,
                                                     "manual": not automatic, "planVersion": action["version"], "costCny": 0,
                                                     "maxCostCny": card.get("maxCostCny")})
                if decision == "reject":
                    result = (200, {"state": "rejected"})
                elif paid:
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
                    prepared=proposal, manual_confirmation=not automatic)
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
                if proposal["op"] != "production" and plan["hash"] != proposal["nextPlanHash"]:
                    raise SessionConflict("工作台回执跟确认的计划不一致，请核对画布。")
                if proposal["op"] == "edit" and context["edits"].get(proposal["target"]) != proposal["edits"].get(proposal["target"]):
                    raise SessionConflict("节点参数与确认结果不一致，请核对画布。")
                if proposal["op"] == "batch":
                    for edited_id in proposal.get("editedTargets") or ():
                        if context["edits"].get(edited_id) != proposal["edits"].get(edited_id):
                            raise SessionConflict("批量节点参数与确认结果不一致，请核对画布。")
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
            return 200, {"state": decision, "planVersion": row["version"]}

    def _model_job(self, session_id: str, action_id: str, proposal: Proposal, context: dict, version: str, cancel: Event,
                   manual_confirmation: bool) -> None:
        start = monotonic()
        spent = 0.0
        unpriced = 0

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
            nonlocal spent, unpriced
            with self._lock, self.journal.connect(write=True) as db:
                row = require_current(db)
                if event["kind"] == "cost":
                    if event["costCny"] is None:
                        unpriced += 1
                    else:
                        spent += event["costCny"]
                    self.journal.append(db, session_id, {**event, "actionId": action_id, "planVersion": version})
                    return
                if event["kind"] == "result":
                    value = event["value"]
                    if value["kind"] == "proposal":
                        event = {**event, "value": self._save_card(db, row, context, value)}
                    if value.get("brief"):
                        self.journal.append(db, session_id, {"kind": "brief", "brief": value["brief"]})
                self.journal.append(db, session_id, {**event, "actionId": action_id, "planVersion": version})

        supplied_sources = []

        def assemble(live, exchange, credential, fit):
            if cancel.is_set():
                raise _Stopped("本次分析已停止。")
            live = {**live, "planVersion": version, "runId": context.get("runId") or next(
                (run["runId"] for run in live["runs"] if run["state"] in ("running", "pending")), None), "timestamp": time()}
            snapshot = self._context_layers(session_id, version, live, proposal.change["message"], exchange,
                                            mode=proposal.change.get("directorMode", "orchestration"),
                                            credential=credential, fit=fit)
            current_sources = snapshot["L4"]
            if current_sources and current_sources != supplied_sources:
                supplied_sources[:] = current_sources
                emit({"kind": "sources", "sources": current_sources})
            return snapshot

        recent_turns: list[dict[str, str]] = []
        with self._lock, self.journal.connect() as db:
            current_row = self._session(db, session_id)
            raw_recent = self._recent(db, session_id, 16)
            prior_events = list(raw_recent)
            if prior_events and prior_events[-1].get("kind") == "user" and prior_events[-1].get("message") == proposal.change["message"]:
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
            memory = ctx.read_memory(self._memory_path(row_now, ctx_now))
            bundle = series_bible.load(self._series_dir({"seriesKey": row_now["project"]}), strict=True) if ctx_now.get("seriesKey") else {}
            return {
                "seriesKey": row_now["project"],
                "style": ctx_now["request"].get("style") or memory.get("style", ""),
                "pace": ctx_now["request"].get("pace") or memory.get("pace", ""),
                "characterAssets": [
                    {key: asset[key] for key in ("id", "label", "preferred", "version") if key in asset}
                    | ({"name": (asset.get("sheet") or {}).get("name")} if isinstance(asset.get("sheet"), dict) else {})
                    for asset in bundle.get("characterAssets", []) if isinstance(asset, dict) and not asset.get("removed")
                ],
                "assets": (ctx_now.get("assets") or [])[:40],
                "modelPreferences": memory.get("modelPreferences", {}),
                "directorNotes": ctx.read_notes(self._memory_path(row_now, ctx_now))[:20],
                "recentDecisions": memory.get("decisions", [])[:8],
            }

        def save_director_note_session(action: str, text: str = "", category: str = "general", noteId: str = ""):
            with self._lock, self.journal.connect() as db:
                row_now = self._session(db, session_id)
                ctx_now = json.loads(row_now["context"])
            mem_path = self._memory_path(row_now, ctx_now)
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

        def search_project_session(query: str, kinds: list[str] | None = None):
            with self._lock, self.journal.connect() as db:
                row_now = self._session(db, session_id)
                ctx_now = json.loads(row_now["context"])
            plan_now = build_engine_plan(ctx_now["request"])
            selected_kinds = set(kinds or ("script", "asset", "review", "decision", "doc"))
            products = (director_retrieval.SCRIPT_TYPES if "script" in selected_kinds else set()) | (
                director_retrieval.REVIEW_TYPES if "review" in selected_kinds else set()
            )
            records = self.harness.retrieval_records(ctx_now, plan_now, products) if products else []
            series_dir = self._series_dir({"seriesKey": row_now["project"]}) if ctx_now.get("seriesKey") else None
            decisions = ctx.read_memory(self._memory_path(row_now, ctx_now)).get("decisions", []) if "decision" in selected_kinds else []
            candidates = director_retrieval.collect(selected_kinds, ctx_now, records, series_dir, decisions)
            sources = director_retrieval.search(query, candidates)
            return {"query": query, "count": len(sources), "sources": sources}

        state = "completed"
        try:
            self.harness.model_reply({"id": action_id, "context": context, "confirmed": True}, emit,
                                     prepared=proposal, assemble=assemble, manual_confirmation=manual_confirmation,
                                     check=check, recent_turns=recent_turns,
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
            Thread(target=self._drain_queue, args=(session_id,), daemon=True,
                   name="little-crew-queue").start()

    def _drain_queue(self, session_id: str) -> None:
        """当前任务结束后，自动处理排队中的补充要求。"""
        with self._lock:
            if any(owner == session_id for owner, _ in self._active):
                return
            queue = self._queued.get(session_id) or []
            if not queue:
                return
            body = queue.pop(0)
        try:
            self.message(session_id, body)
        except Exception as exc:                               # noqa: BLE001
            self.journal.emit(session_id, {"kind": "error",
                                           "reply": f"排队消息处理失败：{str(exc)[:200]}"})

    def has_active_work(self) -> bool:
        with self._lock:
            return bool(self._active)

    def notes(self, session_id: str) -> dict:
        with self._lock, self.journal.connect() as db:
            row = self._session(db, session_id)
            context = json.loads(row["context"])
        return {"notes": ctx.read_notes(self._memory_path(row, context))}

    def update_notes(self, session_id: str, body: dict) -> dict:
        action = body.get("action")
        with self._lock, self.journal.connect() as db:
            row = self._session(db, session_id)
            context = json.loads(row["context"])
        path = self._memory_path(row, context)
        if action == "remove":
            note_id = str(body.get("noteId") or "").strip()
            if not ctx.delete_note(path, note_id):
                raise ValueError("找不到要删除的导演备忘。")
            return {"notes": ctx.read_notes(path)}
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
        return {"notes": ctx.read_notes(path)}

    def stop(self, session_id: str, action_id: object) -> dict:
        with self._lock, self.journal.connect(write=True) as db:
            item = self._action(db, session_id, self._key(action_id))
            cancel = self._active.get((session_id, action_id))
            if cancel is not None and not cancel.is_set():
                cancel.set()
                self.journal.append(db, session_id, {"kind": "stop-requested", "actionId": action_id,
                                                     "planVersion": item["version"]})
            return {"state": "stop-requested" if cancel is not None else item["status"]}

    def _task_snapshots(self, db, session_id: str, limit: int = 32) -> list[dict]:
        rows = db.execute("SELECT id, run_id FROM actions WHERE session = ? AND run_id IS NOT NULL ORDER BY rowid DESC LIMIT ?",
                          (session_id, limit))
        return [{"actionId": row["id"], **task} for row in rows if (task := self.harness.task(row["run_id"]))]

    def audit(self, session_id: str, after: int, *, stream: bool = False) -> dict:
        with self.journal.connect(write=True) as db:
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
        return {"commands": counts.get("user", 0), "proposals": counts.get("proposal", 0),
                "confirmations": counts.get("confirmation", 0), "tools": counts.get("tool", 0),
                "blocked": counts.get("blocked", 0), "directorBudgetCny": round(sum(cost for cost in charges if cost is not None), 2),
                "unpricedRequests": sum(cost is None for cost in charges)}

