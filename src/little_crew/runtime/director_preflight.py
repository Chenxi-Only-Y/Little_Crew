"""Local checks for unambiguous composer commands, using the same data as dispatch."""
import re
from dataclasses import replace

from little_crew.runtime import director_batch, director_script_import, director_turn
from little_crew.runtime.director_creation import _ask
from little_crew.runtime.engine_canvas import inspection_edges


def missing_original(context,plan):
    request=context["request"]
    if not request.get("manual") or (request.get("script") or "").strip():
        return False
    finals=[n for n in plan["nodes"] if n["artifact"]=="script.final" and not n.get("freeCreation")]
    if len(finals)!=1:
        return False
    node=finals[0]
    inputs={**node.get("params",{}),**context["edits"].get(node["id"],{})}
    try:
        director_script_import.require_final_source(
            {"edges":inspection_edges(context,plan),
             "nodes":[{**node,**inputs,"output":"script.final","id":node["id"]}]},[node["id"]])
    except ValueError:
        return True
    return False


def missing_reply():
    return _ask("终稿剧本还没有正文或上游剧本。请上传本集原文并发送“本集剧本”，"
                "也可以连接剧本草稿或填写原始故事。附加提示词不能代替正文。",
                [("从资料库选剧本","从资料库采用本集剧本")])


def empty_video_query(text):
    """Absence of local runs is not evidence for a zero supplier invoice."""
    if len(text)>120 or not re.search(r"视频|出片|成片",text):
        return False
    if re.search(r"预估|预计|大概|如果|假如|将来|其他集|上一集|第.+集|生成一|再做|重跑|重新|创建|改写|剧本|台词",text):
        return False
    return bool(re.search(r"(?:扣(?:了|过|没|款|费)|收费了|花了|花费了|付了|产生.{0,4}费用|成功了吗|生成好了吗|费用多少)",text))


def scoped_command(harness,context,plan,message,refs,bindings):
    if any(r["kind"]!="node" for r in refs) or context.get("directorScope","auto") not in ("auto","episode","node"):
        return None
    command=director_script_import.command_text(message,bindings)
    text=director_turn.instruction(command).strip().rstrip("。！!？?")
    targets={r["nodeId"] for r in refs}
    if context.get("directorScope")=="node":
        targets.add(context["selected"])
    if targets:
        for node in plan["nodes"]:
            if node["id"] in targets or any(n["title"]==node["title"] and n["id"] in targets for n in plan["nodes"]):
                continue
            if re.search(r"(?:把|将|修改|编辑|调整|删除|运行|重跑|给)"+re.escape(node["title"])+
                         r"(?:节点)?(?:的|改|加|补|删|跑|$)",text):
                return _ask("引用节点和要操作的「"+node["title"]+"」不一致。请重新选择目标节点或解除引用，画布未修改。")
    if (not refs and director_script_import.compatible(context,plan)
            and re.search(r"(?:现成|写好|已有|完整|自己的|上传|导入|发过|原文|终稿|本集).{0,10}(?:剧本|稿子|文稿|原稿|原文|脚本)|剧本原文",text)
            and re.search(r"(?:怎么|怎样|如何)(?:把|将|才能|能|才可以|直接)?(?:.{0,12})(?:放进|放到|传给|导入|上传|放入|绑定|采用|交给)",text)):
        return _ask("在本集对话中上传一份完整剧本，发送“本集剧本”。核对文件名、场数和对白数后点「采用为终稿」。"
                    "如果剧本已在资料库，直接选取即可。多条消息里的片段不会自动合并，采用原文也不会启动制作。",
                    [("从资料库选剧本","从资料库采用本集剧本")])
    if re.fullmatch(r"(?:请|你|先|帮我|直接|再)*(?:把)?(?:运行|执行|重跑|跑一下|跑)?(?:本集的?)?终稿剧本(?:节点)?"
                    r"(?:跑起来|运行一下|执行一下|跑一下|重新跑一遍)?(?:吧)?",text) and re.search("跑|运行|执行",text):
        if missing_original(context,plan):
            return missing_reply()
    if (not refs and re.fullmatch(r"(?:请|先|帮我)?暂停(?:一下)?(?:刚才|刚刚|当前|上次)?(?:的|那个|这个)?(?:任务|运行)",text)
            and not harness.observe(context,plan)["runs"]):
        return _ask("本集没有查到运行记录，未暂停任何任务。可以在任务中心核对所属集和任务名称。")
    if not refs and empty_video_query(text) and not harness.observe(context,plan)["runs"]:
        present=any(n["artifact"] in ("shot.video","episode.master") for n in plan["nodes"])
        where="本集有视频节点，但没有查到运行记录。" if present else "当前画布没有视频节点，也没有查到本集运行记录。"
        return _ask(where+"无法确认生成成功或实际费用，供应商是否扣费请以账单为准。")
    if len(targets)!=1 or not bindings:
        return None
    target=next(iter(targets))
    node=next(n for n in plan["nodes"] if n["id"]==target)
    # Resolve a pronoun only against one user-bound node, never a target guessed by the model.
    expanded=re.sub(r"^((?:请|帮我|麻烦|先|只|仅)*(?:给|在|为))(?:这个|该|此)(?=节点)",
                    lambda m:m[1]+node["title"],command)
    if not re.search(r"(?:预览|不要运行|不执行|先别跑)",expanded):
        return None
    turn=director_turn.Turn.resolve(context,plan,expanded,refs,targets)
    if turn.read_only or turn.edit_only!=target:
        return None
    step=director_turn.literal_append(expanded,replace(turn,plan_only=True),plan,context)
    if step is None:
        return None
    if not step:
        return _ask("该节点已包含这句要求，未重复添加。")
    card=director_batch.propose_batch_changes(harness,context,[step],restricted_targets=targets,
                                                summary="只预览指定节点的要求。确认后不启动制作。")
    if card.get("kind")=="proposal":
        card.update(planOnly=True,continueGoal=False,autoApply=False,autoRun=False)
    return card
