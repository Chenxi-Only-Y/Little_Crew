"""Pending proposals are distinct from running jobs. Called within the session write transaction."""
import json
import re

from little_crew.runtime.director_journal import encode


def _pending(db, row):
    return db.execute(
        "SELECT id,card FROM actions WHERE session=? AND version=? AND status='pending' ORDER BY rowid DESC",
        (row["id"], row["version"])).fetchall()


def reject(sessions,db,sid,action_id,reason,*,script=False):
    sessions.journal.append(db,sid,dict(kind="withdrawn",actionId=action_id,reason=reason,script=script))
    sessions._goal_transition(db,sessions._goal(db,action_id),"stopped",detail={"reason":reason})


def _withdraw(sessions,db,row,action,reason):
    result=encode([200,{"state":"rejected"}])
    changed=db.execute("UPDATE actions SET status='rejected',decision_key=?,response=? "
                       "WHERE session=? AND id=? AND status='pending'",
                       (action["id"]+":reject",result,row["id"],action["id"])).rowcount
    if changed!=1:
        raise ValueError("该卡片已处理，请刷新会话。")
    sessions.journal.append(db,row["id"],dict(kind="confirmation",actionId=action["id"],decision="reject",
                            manual=True,planVersion=row["version"],costCny=0))
    reject(sessions,db,row["id"],action["id"],reason,script=bool(json.loads(action["card"]).get("scriptImport")))


def replace_import(sessions,db,row,target):
    # Invalidate only older manuscript proposals targeting this same final node.
    matches=[]
    for action in _pending(db,row):
        card=json.loads(action["card"])
        if card.get("scriptImport") and [n["id"] for n in card["affected"]]==[target]:
            matches.append(action)
    sessions._check_pending_limit(db,row,len(matches))
    ids=[]
    for action in matches:
        _withdraw(sessions,db,row,action,"同一终稿节点已有新预览")
        ids.append(action["id"])
    return ids


def command(sessions,db,row,message):
    text="".join(message.split()).rstrip("。！!？?")
    query=re.fullmatch(r"(?:现在|目前|当前)?(?:还)?有(?:哪些|什么|几个|几张)待确认的?(?:操作|计划|卡片?|提案)",text)
    cancel=re.fullmatch(
        r"(?:(?:刚刚|刚才|上次)?(?:传的|发的|的)?(?:那份|这份|那个|这个)?(?:剧本|稿子|附件|文件)?(?:我)?(?:发错|传错|选错)了?[，,。]?)?"
        r"(?:请|帮我|麻烦)?(?:取消|撤销|撤回|作废|拒绝)(?:刚才|上一个|这张|这份|这次|当前|那个|上张|刚刚的|刚才的)*"
        r"(?:待确认的?)?(?:确认卡|卡片?|方案|提案|计划|草案)(?:[，,。]?(?:不要|别)再用它)?",text)
    abandon=re.fullmatch(r"(?:算了[，,。]?)?(?:刚才|刚刚|之前)的(?:改动|计划|修改)(?:别|不要)执行[。！!，,]?(?:现在画布上到底改了没)?",text)
    wrong_file=re.fullmatch(
        r"(?:我|刚才|刚刚|那份|这个|这份|附件|剧本|稿子|文件)*(?:传错|发错|选错)了?[，,。]?"
        r"(?:请|帮我)?(?:撤回|取消|作废|别用|不要用)(?:上一个|上一份|刚才的|这份|这个|它)?",text)
    if not (query or cancel or abandon or wrong_file):
        return None
    actions=_pending(db,row)
    def reply(text,ids=()):
        return dict(kind="clarification",risk="low",reply=text,discardedIds=list(ids))
    if not actions:
        return reply("当前画布没有待确认的卡片。已执行的操作和正在运行的任务未改变。")
    if query:
        labels=[]
        for a in actions[:8]:
            card=json.loads(a["card"])
            labels.append("、".join(n["title"] for n in card.get("affected",[])[:3]) or
                          ("模型分析" if card.get("paid") else "画布变更"))
        return reply(f"当前画布有 {len(actions)} 张待确认卡。"+"；".join(labels)+"。不需要的卡片可点「拒绝」。")
    if wrong_file:
        actions=[a for a in actions if json.loads(a["card"]).get("scriptImport")]
        if not actions:
            return reply("当前没有待确认的剧本原稿卡。其他操作未改变。")
    if abandon and len(actions)==1 and json.loads(actions[0]["card"]).get("op")!="edit":
        return reply("没有能明确对应的待确认编辑。其他卡片已保留。")
    if len(actions)!=1:
        return reply(f"当前有 {len(actions)} 张待确认卡。请在要撤回的那一张点「拒绝」，其余卡片会保留。")
    _withdraw(sessions,db,row,actions[0],"用户撤回待确认卡")
    return reply("已撤回待确认卡，原卡不能再执行。画布和运行中的任务未改变。",[actions[0]["id"]])


def manuscript_cutoff(db,sid):
    return db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE session=? AND kind='withdrawn' "
                      "AND json_extract(payload,'$.script')=1",(sid,)).fetchone()[0]
