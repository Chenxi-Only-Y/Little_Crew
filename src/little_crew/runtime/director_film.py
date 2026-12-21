"""Link an editor preview back to the originating director conversation."""
from __future__ import annotations

from hashlib import sha256
import json


def _hash(text):
    return sha256(str(text).encode()).hexdigest()


def dispatch_jianying(sessions, body, execute):
    """Bind the MCP ticket to one accepted director handoff and the original canvas."""
    task, action = body.get("editorTask"), body.get("action")
    if task is None:
        return execute()
    if not isinstance(task, str) or not task or not isinstance(body.get("scope"), str):
        raise ValueError("剪辑委托无效。")
    scope = json.loads(body["scope"])
    binding = _hash(body["scope"])
    with sessions._lock, sessions.journal.connect() as db:
        row = db.execute("""SELECT s.id,s.context,s.version,a.version AS expected FROM actions a
            JOIN sessions s ON s.id=a.session WHERE a.id=?""", (task,)).fetchone()
        if not row or not db.execute("""SELECT 1 FROM events WHERE session=? AND kind='result'
            AND json_extract(payload,'$.value.editorTask')=?""", (row["id"], task)).fetchone():
            raise ValueError("没有找到小导剪辑委托。")
        ctx = json.loads(row["context"])
        if not isinstance(scope, list) or len(scope) != 3 or scope[:2] != [ctx.get("seriesKey"), ctx.get("boardId")]:
            raise ValueError("剪映委托与画布不符。")
        if action in ("prepare", "resume", "submit", "export") and row["version"] != row["expected"]:
            raise ValueError("画布已变化，请重新委托。")
        if action in ("prepare", "resume", "submit", "export") and ctx.get("editingBackend") not in (None, "jianying"):
            raise ValueError("本项目未选择剪映，请核对剪辑委托。")
        if action != "prepare" and not db.execute("""SELECT 1 FROM events WHERE session=? AND kind='film'
            AND json_extract(payload,'$.actionId')=? AND json_extract(payload,'$.scope')=?
            AND json_extract(payload,'$.step')='jianying_prepare' AND json_extract(payload,'$.proof')=?""",
            (row["id"], task, binding, _hash(body.get("ticket")))).fetchone():
            raise ValueError("剪映任务与小导委托不匹配。")
    result = execute()
    event = dict(kind="film", step="jianying_" + action, actionId=task, scope=binding, batch=result.get("batch", 1),
                 proof=_hash(result["ticket"]), planVersion=row["expected"], status=result["status"])
    if action == "read":
        return result
    with sessions._lock, sessions.journal.connect(write=True) as db:
        if db.execute("""SELECT 1 FROM events WHERE session=? AND kind='film'
                AND json_extract(payload,'$.actionId')=? AND json_extract(payload,'$.step')=?
                AND json_extract(payload,'$.proof')=? AND json_extract(payload,'$.status')=?
                AND coalesce(json_extract(payload,'$.batch'),1)=?""",
                (row["id"], task, event["step"], event["proof"], event["status"], event["batch"])).fetchone():
            return result
        sessions.journal.append(db, row["id"], event)
        if result["status"] == "preview" and result.get("video") and action == "collect":
            sessions.journal.append(db, row["id"], dict(kind="answer", actionId=task, filmVideo=result["video"],
                planVersion=row["expected"], reply=f'剪辑师 · 已取回剪映预览 {result["duration"]:g} 秒，尚未批准交付。'))
            goal = sessions._goal(db, task)
            if goal:
                sessions._goal_transition(db, goal, "completed", detail={"op": "handoff_editor", "backend": "jianying"})
            waiting = sessions._awaiting(db, row["id"], row["expected"])
            if waiting and waiting.get("editorTask") == task:
                sessions.journal.append(db, row["id"], dict(kind="dialogue", intent="follow-up",
                                                          planVersion=row["expected"], awaiting=None))
    return result


def dispatch(sessions, body, execute):
    task = body.get("editorTask")
    action = body.get("action")
    if task is None or action not in ("editor_native", "editor_copy", "status", "editor_verdict"):
        return execute()
    if not isinstance(task, str) or not task or not isinstance(body.get("scope"), str):
        raise ValueError("剪辑委托无效。")
    with sessions._lock, sessions.journal.connect() as db:
        row = db.execute("""SELECT s.id,s.context,s.version,a.version AS expected FROM actions a
            JOIN sessions s ON s.id=a.session WHERE a.id=?""", (task,)).fetchone()
        if not row or not db.execute("""SELECT 1 FROM events WHERE session=? AND kind='result'
                AND json_extract(payload,'$.value.editorTask')=?""", (row["id"], task)).fetchone():
            raise ValueError("没有找到小导剪辑委托。")
        sid = row["id"]
        ctx = json.loads(row["context"])
        scope = json.loads(body["scope"])
        if not isinstance(scope, list) or len(scope) != 3 or scope[:2] != [ctx.get("seriesKey"), ctx.get("boardId")]:
            raise ValueError("剪辑委托与画布不符。")
        if action in ("editor_native", "editor_copy") and row["version"] != row["expected"]:
            raise ValueError("小导计划版本已变化，请重新委托。")
        if action in ("editor_native", "editor_copy") and ctx.get("editingBackend") not in (None, "openfilm"):
            raise ValueError("本项目未选择 OpenFilm，请核对剪辑委托。")
        binding = _hash(body["scope"])
        if action != "editor_native":
            proof = _hash(body.get("ticket")) if action == "editor_copy" else body.get("project")
            kind = "editor_native" if action == "editor_copy" else "editor_copy"
            if not isinstance(proof, str) or not db.execute("""SELECT 1 FROM events WHERE session=? AND kind='film'
                    AND json_extract(payload,'$.actionId')=? AND json_extract(payload,'$.scope')=?
                    AND json_extract(payload,'$.step')=? AND json_extract(payload,'$.proof')=?""",
                    (sid, task, binding, kind, proof)).fetchone():
                raise ValueError("该剪辑方案或副本不属于本次委托。")
    result = execute()
    event = dict(kind="film", step=action, actionId=task, scope=binding, planVersion=row["expected"])
    answer = None
    if action == "editor_native":
        event.update(proof=_hash(result["ticket"]), model=result["model"], calls=result["calls"],
                     before=result["before"], after=result["after"])
    elif action == "editor_copy":
        event.update(proof=result["project"])
    elif action == "status":
        if (result.get("status") != "done" or result.get("mode") != "preview"
                or result.get("stale") or not result.get("previewDigest") or not result.get("video")):
            return result
        event.update(job=result["id"], project=body["project"], video=result["video"], seconds=result["seconds"])
        answer = f'剪辑师 · OpenFilm 已生成 {result["seconds"]:g} 秒预览。原工程已保留，尚未批准交付。'
    else:
        notes = result["findings"]
        counts = {k: sum(n["action"] == k for n in notes) for k in ("keep", "trim", "retake")}
        event.update(job=body["job"], project=body["project"], model=result["model"], calls=result["calls"], counts=counts)
        answer = f'独立审片员 · 建议保留 {counts["keep"]} 镜，调整剪点 {counts["trim"]} 镜，补拍 {counts["retake"]} 镜。'
    with sessions._lock, sessions.journal.connect(write=True) as db:
        if answer and db.execute("""SELECT 1 FROM events WHERE session=? AND kind='film'
                AND json_extract(payload,'$.step')=? AND json_extract(payload,'$.job')=?
                AND json_extract(payload,'$.project')=?""", (sid, action, event["job"], event["project"])).fetchone():
            return result
        sessions.journal.append(db, sid, event)
        if answer:
            sessions.journal.append(db, sid, dict(kind="answer", reply=answer, actionId=task,
                                                  planVersion=row["expected"], filmVideo=event.get("video")))
            if action == "status":
                goal = sessions._goal(db, task)
                if goal:
                    sessions._goal_transition(db, goal, "completed", detail={"op": "handoff_editor", "job": event["job"]})
                waiting = sessions._awaiting(db, sid, row["expected"])
                if waiting and waiting.get("editorTask") == task:
                    sessions.journal.append(db, sid, dict(kind="dialogue", intent="follow-up",
                                                          planVersion=row["expected"], awaiting=None))
    return result
