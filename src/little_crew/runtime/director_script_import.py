"""A user-supplied script can be bound to an existing final node without rebuilding a manual canvas."""
from __future__ import annotations

import re

from little_crew.runtime import director_knowledge, workflow_text_artifacts
from little_crew.runtime.director_batch import is_production_brief
from little_crew.runtime.director_creation import _ask, _episode_number, _EP_NUMBER
from little_crew.runtime.director_turn import board_code
from little_crew.runtime.engine_canvas import build_engine_plan, node_creator

_NUMBER = rf"(?:[0-9]{{1,6}}|{_EP_NUMBER})"
_LABEL = re.compile(rf"(?:这个是|这是|这份是|上传|导入|采用|请采用|请导入)?(?:第{_NUMBER}季)?"
                    rf"(?:(?:第{_NUMBER}集|(?:S\d+-?)?E\d+|本集|这集)(?:的)?(?:剧本|脚本|原文|终稿)?|"
                    r"剧本|剧本原文|终稿剧本|直接作为终稿(?:剧本)?|原文直接定稿|使用附件作为终稿)(?:[，,](?:原文直接用|直接用原文|原样采用|直接采用)(?:[，,](?:不改写|不要改写|保留原文))?)?[。！!]?",re.I)


def command_text(message,bindings):
    # Only strip actual composer mentions. Never reinterpret arbitrary @ text.
    for name in sorted(bindings,key=len,reverse=True):
        message=re.sub(r"(?<!\S)@"+re.escape(name)+r"(?=\s|$)"," ",message)
    return message.strip()


def labelled(message):
    return bool(_LABEL.fullmatch("".join(message.split())))


def compatible(context,plan):
    return context["request"].get("manual") is True and any(
        n["artifact"]=="script.final" and not n.get("freeCreation") for n in plan["nodes"])


def binding_request(arguments):
    ops=arguments.get("operations") or []
    if len(ops)!=1 or any(arguments.get(k) for k in ("creation","template","episode","seasonGoal")):
        return False
    step=ops[0]
    return (step.get("op")=="plan" and step.get("useUploadedScript") is True
            and step.get("scriptMode")=="direct" and set(step)<=
            {"op","useUploadedScript","scriptMode","products"} and
            step.get("products",["script.final"])==["script.final"])


def _destination(context,plan,message,name):
    code=board_code(context,plan)
    prefix=re.match(r"^S(\d+)[-_ ]?E\d+$",code,re.I)
    season=context.get("seasonId",("S"+prefix[1]) if prefix else "S01")
    if (not isinstance(season,str) or not re.fullmatch(r"S\d{1,8}",season)
            or prefix and int(prefix[1])!=int(season[1:])):
        raise ValueError("画布的季号与集号不一致，请重新选择当前集。")
    current=re.fullmatch(r"(?:S\d+[-_ ]?)?E?(\d+)",code,re.I)
    for text in (message,name):
        seasons={_episode_number(n) for n in re.findall(rf"第\s*({_NUMBER})\s*季",text)}
        seasons.update(int(n) for n in re.findall(r"(?i)(?<![a-z0-9])S(\d{1,5})(?=[-_ ]?E\d)",text))
        if standalone:=re.fullmatch(r"S(\d{1,5})\s*",text,re.I):
            seasons.add(int(standalone[1]))
        episodes={_episode_number(n) for n in re.findall(rf"第\s*({_NUMBER})\s*集",text)}
        episodes.update(int(n) for n in re.findall(r"(?i)(?<![a-z])E(\d{1,6})(?!\d)",text))
        if (seasons and seasons!={int(season[1:])}) or (
                episodes and (not current or episodes!={int(current[1])})):
            raise ValueError(f"当前是 {season} / {code}，与消息或附件的季集编号不一致。请先切到目标集，原画布未修改。")


# Treat only standalone title lines as episode metadata. Dialogue, dates and
# scene numbers must not change the destination. Scan the entire document.
_TITLE = re.compile(
    rf"^(?:第\s*{_NUMBER}\s*季[\s_·—-]*)?第\s*{_NUMBER}\s*集"
    rf"|^第\s*{_NUMBER}\s*季(?:\s*$|[_·—-])|^(?:S\d{{1,5}}[-_ ]?)?E\d{{1,6}}(?!\d)", re.I)


def script_titles(text):
    for line in text.splitlines():
        heading=line.lstrip("\ufeff# \t　【[*")
        if _TITLE.match(heading) or re.match(r"^S\d{1,5}\s*$",heading,re.I):
            yield heading[:128]


def validate_original(context,plan,message,name,text):
    _destination(context,plan,message,name)
    for title in script_titles(text):
        _destination(context,plan,"",title)


def preview(harness,context,plan,message,attachments,targets=()):
    if context.get("directorScope","auto") not in ("auto","episode","node"):
        return _ask("请切到本集或选中终稿剧本节点后导入。")
    files=[a for a in attachments if a.get("kind")!="node"]
    if len(files)!=1 or files[0].get("kind")!="text" or not files[0].get("text","").strip():
        return _ask("请只附上本集要采用的一份剧本，其他资料可单独吸收。")
    if director_knowledge.supporting(files) or is_production_brief(files[0]["text"]):
        return _ask("附件是创作设定或简报。要用作终稿，请提供本集剧本正文。")
    chosen=set(targets)
    if context.get("directorScope")=="node":
        selected=context.get("selected")
        if not selected or chosen and chosen!={selected}:
            return _ask("请在本集选中一个终稿剧本节点。")
        chosen={selected}
    candidates=[n for n in plan["nodes"] if n["artifact"]=="script.final" and not n.get("freeCreation")
                and (not chosen or n["id"] in chosen)]
    if len(candidates)!=1 or len(chosen)>1:
        return _ask("请用 @ 指定本集唯一的「终稿剧本」节点，未改动其他节点。")
    node=candidates[0]
    target=node["id"]
    name=files[0].get("name") or "本集原文"
    text=files[0]["text"].strip()
    validate_original(context,plan,"" if explicit_library(message) else message,name,text)
    value=workflow_text_artifacts.script_for_edit(text,plan["episodeId"])
    scenes=len(value["scenes"])
    lines=sum(len(s.get("dialogue",[])) for s in value["scenes"])
    change=dict(op="edit",target=target,editedTargets=[target],request=context["request"],edits=context["edits"],
                planHash=plan["hash"],nextPlanHash=plan["hash"],scriptUpload=text,scriptName=name)
    token=harness._register(context,change,None,[target])
    return dict(kind="proposal",id=token,op="edit",risk="confirm",autoApply=False,autoRun=False,
                scriptImport=True,planOnly=True,continueGoal=False,requiresAuthorization=True,
                cost={"status":"local","estimatedCny":0},
                reply=f"将《{name}》直接用作本集终稿。保留现有节点、连线和模型设置，不改写、不运行下游。",
                risks=["确认后替换本节点的当前产物，已有下游结果需重新核对。"],
                diff=[dict(label="终稿原文",nodeId=target,after=f"{len(text)} 字 · {scenes} 场 · {lines} 句对白")],
                affected=[dict(id=target,title=node["title"],agent=node_creator(node),requires=[],defaultSelected=True)])


def apply(harness,context,change,manual_confirmation):
    if not manual_confirmation:
        raise ValueError("采用上传的剧本需要手动确认。")
    target=change["target"]
    plan=build_engine_plan(context["request"])
    if (plan["hash"]!=change["planHash"] or not compatible(context,plan)
            or not any(n["id"]==target and n["artifact"]=="script.final" and not n.get("freeCreation")
                       for n in plan["nodes"])):
        raise ValueError("终稿节点已变化，请重新预览。")
    validate_original(context,plan,"",change.get("scriptName",""),change["scriptUpload"])
    status,result=harness._dispatch("POST","/v1/engine-text-artifact",dict(
        plan=context["request"],confirmedHash=plan["hash"],nodeId=target,seriesKey=context.get("seriesKey"),
        boardId=context.get("boardId"),directText=change["scriptUpload"],
        fileName=change.get("scriptName",""),**({"seasonId":context["seasonId"]} if context.get("seasonId") else {})))
    if status!=200:
        return status,result
    if (result.get("replan") or not result.get("revisionId")
            or not (result.get("value") or {}).get("scenes")):
        raise ValueError("本次导入需要重新核对画布，未应用。")
    edits={**context["edits"],target:{**context["edits"].get(target,{}),"textRevision":result["revisionId"]}}
    return 200,{**{k:v for k,v in change.items() if k!="scriptUpload"},"edits":edits,"scriptArtifact":result}


# Only source text explicitly designated for this episode may be staged. An outline,
# a model rewrite instruction or a search excerpt cannot substitute for a script.
_FROM_LIBRARY = re.compile(r"^(?:请|帮我)?(?:(?:从|用|把|将)?资料库(?:里的?|中的?)?(?:直接)?(?:采用|导入|选择|使用)?(?:本集|这集)(?:的)?(?:剧本|原文)(?:(?:直接)?(?:作为|用作|设为|导入|放入|绑定到)(?:本集)?终稿(?:剧本)?(?:节点)?)?|(?:导入|采用)资料库(?:里的?|中的?)?(?:本集)?剧本(?:作为终稿)?)(?:#([a-f0-9]{16}))?$")
_EPISODE_TAG = re.compile(rf"第\s*{_NUMBER}\s*集|(?<![A-Za-z])E\d{{1,6}}(?!\d)",re.I)
_PART = re.compile(r" · \d+-\d+\.[^.]+$")


def explicit_library(message):
    return _FROM_LIBRARY.fullmatch("".join(message.split()).rstrip("。！!"))


def library_request(message):
    text="".join(message.split()).rstrip("。！!")
    return bool(_FROM_LIBRARY.fullmatch(text) or
                labelled(text) and re.search(r"剧本|台本|脚本|终稿|原文",text))


def _library_token(doc):
    from little_crew.runtime.story_bible import fingerprint
    return fingerprint([doc["id"],doc["revision"],doc["digest"]])[:16]


def library_source(context,plan,message):
    """Return an exact original or a local question, never an inferred concatenation."""
    from little_crew.runtime import story_bible
    explicit=explicit_library(message)
    token=explicit[1] if explicit else None
    if context.get("directorScope","auto") not in ("auto","node","episode"):
        return None,_ask("请切换至本集或终稿剧本节点，再从资料库采用原文。")
    try:
        _destination(context,plan,"" if explicit else message,"")
    except ValueError as exc:
        return None,_ask(str(exc))
    docs=director_knowledge.records(story_bible.project_path(context["seriesKey"])) if context.get("seriesKey") else []
    matches=[]
    for doc in docs:
        if (doc.get("category")!="script" or not doc.get("text") or _PART.search(doc["name"])
                or not director_knowledge.visible(doc,context) or is_production_brief(doc["text"])):
            continue
        titles=[doc["name"],*script_titles(doc["text"])]
        numbered=any(_EPISODE_TAG.search(t) for t in titles)
        if not numbered and doc["scope"]!="episode":
            continue
        # A work-level file without a season marker is ambiguous on a multi-season project.
        if (doc["scope"]=="work" and not any(re.search(rf"第\s*{_NUMBER}\s*季|S\d+[-_ ]?E\d+",t,re.I) for t in titles)
                and (context.get("seasonId","S01")!="S01" or len((context.get("workIndex") or {}).get("seasons",[]))>1)):
            continue
        try:
            for title in titles:
                _destination(context,plan,"",title)
        except ValueError:
            continue
        if not token or _library_token(doc)==token:
            matches.append(doc)
    if len(matches)==1:
        doc=matches[0]
        return {"kind":"text","name":doc["name"],"text":doc["text"]},None
    if token:
        return None,_ask("这份剧本已变化或不属于本集，请重新选择。",
                         [("重新查找本集剧本","从资料库采用本集剧本")])
    if matches:
        return None,_ask(f"资料库中有 {len(matches)} 份本集剧本，请选择一份原文预览。也可直接上传指定版本。",
                         [(f'{doc["name"]} · v{doc["revision"]}',"从资料库采用本集剧本 #"+_library_token(doc))
                          for doc in matches[:3]])
    return None,_ask("没找到能唯一对应当前季集的剧本正文。请上传本集原文，或在终稿节点填写原始故事。不会用总纲或提示词代替正文。")


def require_final_source(workflow,active):
    """Check actual dispatch inputs; don't require a story when just editing a prompt."""
    selected=set(active)
    fed={edge["to"] for edge in workflow["edges"] if edge["label"] in ("source.novel","script.draft")}
    for node in workflow["nodes"]:
        if node["id"] not in selected or node["output"]!="script.final" or node["id"] in fed:
            continue
        if node.get("textRevision") or any(str(v or "").strip() for v in (
                node.get("text"),node.get("sourceText"),node.get("params",{}).get("text"))):
            continue
        raise ValueError("终稿剧本缺少原文。附加提示词不能代替正文。请在小导发送“从资料库采用本集剧本”，或连接剧本草稿、填写原始故事。")
