"""Explicit preview and approval for project material and persistent preferences."""
from __future__ import annotations

import json
import re

from little_crew.runtime import director_cognition as cognition, director_context as ctx
from little_crew.runtime import director_knowledge as library, director_policy, story_bible


def _answer(text, *choices):
    return {"kind":"clarification","risk":"low","reply":text,
            "choices":[{"label":label,"message":message} for label,message in choices]}


def _previous(db, sid, *, files=False):
    clause = " AND json_array_length(payload,'$.attachments') > 0" if files else ""
    row = db.execute("SELECT seq,payload FROM events WHERE session=? AND kind='user'"+clause+
                     " ORDER BY seq DESC LIMIT 1", (sid,)).fetchone()
    return (row["seq"],director_policy.redact(json.loads(row["payload"]))) if row else (0,{})


def _scope(context):
    return {"auto":"work","work":"work","season":"season","episode":"episode","node":"node"}[context.get("directorScope","auto")]


def _label(scope):
    return {"work":"本作品","episode":"本集","season":"本季","node":"当前节点","global":"所有作品"}[scope]


def preview(items, scope):
    content = [i for i in items if i["kind"]!="node"]
    if not content:
        return "未找到可吸收的文件。选择文件或粘贴带标题的资料后，再说“吸收”。"
    from little_crew.runtime import document_study
    study=document_study.describe(document_study.attachment_overview(content))
    groups = library.classify(content)
    rows = [f"{i+1}. {x['name']} · {library.LABELS[x['category']]}" +
            (f" · {x['length']:,} 字" if x["length"] else " · 仅登记引用") for i,x in enumerate(groups)]
    return (f"识别到 {len(rows)} 份资料，准备存入{_label(scope)}的作品资料库。\n"+"\n".join(rows)+
            "\n"+study+"\n确认后可按出处检索。同名文件会更新版本，不改画布，不启动制作。")


def _priority_query(text):
    if text.startswith(("/检索 ", "/搜索 ")):
        return text[4:].strip()
    if re.search(r"^(?:查|搜|列出|查看|找|回顾|翻查).{0,8}(?:已吸收|作品资料|资料库|已归档|知识库)",text):
        return text
    return ""


def _prompt(goal):
    return {k:goal[k] for k in ("intent","operation","scope","skills","roles","stages")}


def route(sessions, db, row, context, message, refs, key, body):
    """Called after scope/version checks, before creating any paid model job."""
    if body.get("visualRepair") or body.get("runId"):
        return None
    sid, version = row["id"],row["version"]
    user_text = message.strip()
    scope = _scope(context)
    goal = cognition.decide(user_text,refs,scope)
    seq,previous = _previous(db,sid)
    commands = {"确认吸收这批资料":"import","暂不保存这批资料":"cancel",
                "确认保存本项目偏好":"project","确认保存全局偏好":"global","暂不保存这条偏好":"cancel"}
    action = commands.get(user_text) if not refs else None
    pending = None
    if action:
        ticket=db.execute("SELECT payload FROM events WHERE session=? AND kind='intake-preview' AND seq>? ORDER BY seq DESC LIMIT 1",
                          (sid,seq)).fetchone()
        if ticket:
            pending=json.loads(ticket[0])
    query = _priority_query(user_text)
    explicit = user_text in ("整理本次资料","/吸收","继续吸收","重新吸收上次资料","吸收上次资料")
    absorb = explicit or goal["intent"] in ("intake","mixed")
    prefer = goal["intent"]=="preference" and body.get("workflowVersion")==2 and len(message)<=300
    supporting = library.supporting(refs)
    if supporting and not absorb and goal["intent"]=="request":
        # Explicitly marked screenplays are the only acceptable automatic plan input.
        graph = any(x in user_text for x in ("编排","作为终稿","工作流","改编","搭建"))
        absorb = graph or (len(refs)>1 and (len(user_text)<8 or user_text in ("导入文件","整理文档")))
        if graph:
            goal["intent"]="mixed"
    if not (absorb or action or prefer or query):
        return None
    if not context.get("seriesKey") and not prefer and not action and not query:
        return _answer("请先打开所属作品，资料会保存在该作品下。")
    series = sessions._memory_path(row,context).parent
    current = {"kind":"user","message":message,"messageId":key,"planVersion":version,
               "attachments":refs,"purpose":"knowledge" if absorb else "memory" if prefer else "lookup"}
    if action:
        current["purpose"]="decision"
    if absorb and not refs and not action and "\n" not in message:
        prior_seq,source = _previous(db,sid,files=True)
        if source.get("planVersion")==version or (explicit and "上次" in user_text):
            refs = source.get("attachments",[])
    if absorb and not refs and "\n" in user_text:
        lines=user_text.splitlines()
        if cognition.decide(lines[0], [True])["intent"]=="intake":
            original="\n".join(lines[1:]).strip()
        else:
            original="\n".join(lines[:-1]).strip()
        if original:
            refs=[dict(kind="text",name="粘贴资料.txt",text=original)]
            current["attachments"]=refs
            current["message"]="吸收粘贴资料"
    current_seq=sessions.journal.append(db,sid,current)
    sessions.journal.append(db,sid,{"kind":"understanding",**_prompt(goal),"messageId":key})
    if action:
        if not pending or pending.get("version")!=version or pending.get("scope")!=scope:
            return _answer("这份预览已经失效，请重新提交或说“重新吸收上次资料”。")
        if action=="cancel":
            return _answer("已取消，未更改资料或画布。")
        if action=="import" and pending["type"]=="materials":
            saved=db.execute("SELECT payload FROM events WHERE session=? AND kind='user' AND seq=?",
                             (sid,pending["sourceSeq"])).fetchone()
            if not saved or not context.get("seriesKey"):
                return _answer("来源已失效，请重新选择资料。")
            items=json.loads(saved[0])["attachments"]
            if story_bible.fingerprint(items)!=pending["sourceHash"]:
                return _answer("文件已变更，请重新核对。")
            stored=library.store(series, items, context,expected=pending["revision"])
            sessions.journal.append(db,sid,{"kind":"intake-saved","messageId":key,"files":stored,"scope":scope})
            from little_crew.runtime import document_study
            report=document_study.overview(document_study.scan(library.records(series),{**context,"directorScope":scope}))
            return _answer(f"已保存并核对 {len(stored)} 份资料，共 {sum(r['length'] for r in stored):,} 字。"
                           +document_study.describe(report)
                           +"在作品圣经的「资料」可核对差异、查看岗位交接和原文，或输入“/检索 关键词”。没有创建节点或生成媒体。")
        if action in ("project","global") and pending["type"]=="preference":
            if action=="global" and not pending.get("allowGlobal"):
                return _answer("当前只确认了项目范围，未写入全局偏好。")
            dest="global" if action=="global" else scope
            path=sessions._notes_path(row,context,dest)
            note=ctx.save_note(path,text=pending["text"],category="general")
            if not any(r["id"]==note["id"] for r in ctx.read_notes(path)):
                raise ValueError("偏好回读未通过，请检查备忘录。")
            sessions.journal.append(db,sid,{"kind":"memory","action":"add","scope":dest,"note":note})
            return _answer("已保存到"+_label(dest)+"的偏好中。可在导演备忘录删除。")
        return _answer("确认内容与预览不一致，未做修改。")
    if query:
        from little_crew.runtime import director_retrieval
        from little_crew.runtime.engine_canvas import build_engine_plan
        sources=sessions._sources(row,context,build_engine_plan(context["request"]),query,for_model=True,
                                  kinds=["knowledge","script","asset","review","decision","doc"])
        return {"kind":"retrieval","risk":"low","sources":sources or [],
                "reply":f"找到 {len(sources)} 段相关资料。" if sources else "当前范围没有找到相关资料。可切换到全作品后查阅。"}
    if prefer:
        from little_crew.runtime.director_harness import _check_director_access
        _check_director_access(message)
        if director_policy.is_redline_override(message):
            return _answer("不能把授权、审片或交付规则的变更写入创作偏好。")
        if scope=="node":
            scope_label="本集"
        else:
            scope_label=_label(scope)
        allow=scope=="work" and context.get("directorScope","auto")=="auto"
        sessions.journal.append(db,sid,dict(kind="intake-preview",type="preference",text=message,
                                            scope=scope,version=version,allowGlobal=allow))
        choices=[("仅"+scope_label,"确认保存本项目偏好")]
        if allow:
            choices.append(("所有作品","确认保存全局偏好"))
        return _answer(f"要在后续创作中沿用这条偏好吗？\n{message}",*choices,("暂不保存","暂不保存这条偏好"))
    if scope=="node":
        return _answer("当前范围只允许操作选中节点。请切到本集、本季或全作品后再吸收。")
    if not any(item["kind"]!="node" for item in refs):
        return _answer(preview([],scope))
    source_seq=current_seq
    if refs!=current["attachments"]:
        source_seq=prior_seq
    sessions.journal.append(db,sid,dict(kind="intake-preview",type="materials",scope=scope,version=version,
        sourceSeq=source_seq,sourceHash=story_bible.fingerprint(refs),revision=library.revision(library.records(series))))
    text=preview(refs,scope)
    if goal["intent"]=="mixed":
        text+="\n制作要求会保留在本轮记录中，归档确认不授权执行。"
    return _answer(text,("确认吸收","确认吸收这批资料"),("取消","暂不保存这批资料"))
