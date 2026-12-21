"""Explicit user evaluations, separate from task completion and from execution authority."""
from __future__ import annotations

from time import time

from little_crew.runtime import director_policy


def rate(db, row, context, body):
    goal, vote = body.get("goalId"), body.get("vote")
    scope=body.get("scope","session")
    if (not isinstance(goal,str) or not db.execute("SELECT 1 FROM goals WHERE session=? AND id=?",
                                                  (row["id"],goal)).fetchone()):
        raise ValueError("找不到当前对话的目标")
    if vote not in ("helpful","correct","clear") or scope not in ("session","work"):
        raise ValueError("无效的反馈或范围")
    if vote=="clear":
        db.execute("DELETE FROM director_feedback WHERE session=? AND goal=?",(row["id"],goal))
        return {}
    text=body.get("text","")
    if not isinstance(text,str) or len(text)>400 or vote=="correct" and not text.strip():
        raise ValueError("请用 1–400 字描述需要纠正的做法")
    if vote=="helpful":
        text=""
        scope="session"
    text=director_policy.redact(text.strip())
    if director_policy.is_redline_override(text):
        raise ValueError("反馈不能改变审核、交付或执行权限")
    project=context.get("seriesKey") or ""
    if scope=="work" and not project:
        raise ValueError("请在作品中保存跨集纠正")
    db.execute("""INSERT INTO director_feedback(goal,session,series,scope,vote,text,updated)
                  VALUES (?,?,?,?,?,?,?) ON CONFLICT(goal) DO UPDATE SET
                  scope=excluded.scope, vote=excluded.vote, text=excluded.text, updated=excluded.updated,
                  series=excluded.series""",(goal,row["id"],project,scope,vote,text,time()))
    return {"vote":vote,"text":text,"scope":scope}


def corrections(db,session,context):
    key=context.get("seriesKey") or ""
    rows=db.execute("""SELECT goal,scope,text FROM director_feedback WHERE vote='correct'
                       AND (session=? OR (scope='work' AND series=? AND series<>''))
                       ORDER BY updated DESC LIMIT 20""",(session,key))
    result=[]
    seen=set()
    for item in rows:
        text=item["text"]
        if text in seen:
            continue
        seen.add(text)
        result.append({"scope":item["scope"],"text":text})
        if len(result)>=6:
            break
    return result


def evaluation(db,session):
    counts=dict(db.execute("SELECT vote,COUNT(*) FROM director_feedback WHERE session=? GROUP BY vote",(session,)))
    rows=db.execute("""SELECT DISTINCT json_extract(payload,'$.runId') AS run,
                       json_extract(payload,'$.detail.transition') AS outcome
                       FROM events WHERE session=? AND kind='goal-update'
                       AND json_extract(payload,'$.detail.transition') IS NOT NULL ORDER BY seq""",(session,))
    by_run={item["run"]:item["outcome"] for item in rows if item["run"]}
    return {"helpful":counts.get("helpful",0),"corrections":counts.get("correct",0),
            "runs":len(by_run),"advanced":sum(v=="advance" for v in by_run.values()),
            "blocked":sum(v in ("blocked","missing") for v in by_run.values()),
            "review":sum(v=="review" for v in by_run.values()),"expand":sum(v=="expand" for v in by_run.values())}
