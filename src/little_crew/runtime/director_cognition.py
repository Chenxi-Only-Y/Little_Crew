"""Turn constraints and task-specific professional instructions. No authority is granted here."""
from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Skill:
    name: str
    cues: str
    roles: tuple[str, ...]
    guidance: str


SKILLS = (
    Skill("project-understanding", "世界观|主线|主题|全剧|整部|全作|故事框架", ("showrunner", "script_planner"),
          "先区分已经确认的设定、剧情提案和实际产物，标明作用范围。"),
    Skill("material-intake", "吸收|消化|资料|归档|入库|学习|上传|参考|附件", ("showrunner",),
          "本轮资料按用途分开。总纲、设定、人物表与审片意见不能合并作单集剧本。"),
    Skill("story-bible", "圣经|设定集|创作规范|项目知识|创作总纲|长期设定", ("showrunner",),
          "通过 read_canvas 的 project 视图核对约定，用 search_project 查来源。"),
    Skill("narrative-planning", "剧本|分集|剧集|大纲|故事线|改编|续写|台词|剧作", ("screenwriter","script_planner"),
          "先核对本集目标、原文完整性与前后集边界。没有压缩授权时保留原文。"),
    Skill("character-management", "角色|人物|人设|换装|脸|帅|外貌|衣服|服装", ("character_designer",),
          "区分固定身份、阶段造型和单镜表情，先查已确认的角色版本。"),
    Skill("visual-direction", "画风|美术|灯光|色彩|光影|场景|风格|配色|构图|场地", ("art_director","scene_designer"),
          "核对作品视觉规范和已有场地，保留明确的节点覆盖与参考版本。"),
    Skill("continuity", "承接|连贯|连续|上集|前集|伏笔|回收|知情|一致性|穿帮", ("continuity_supervisor",),
          "核对事件生效集、知情人、持物、衣着和收场证据，不能提前揭晓。"),
    Skill("cinematography", "运镜|机位|镜头|分镜|打戏|景别|特写|压迫感|长镜|追逐", ("storyboard_artist","camera_operator"),
          "先交代空间轴线和站位，再按动作、视线和节拍确定镜头。"),
    Skill("performance", "表演|动作|情绪|眼神|僵硬|表情|打戏|肢体|打斗|压迫感", ("storyboard_artist","camera_operator"),
          "检查角色动机、动作起落、受力反馈和情绪变化，定位具体节拍。"),
    Skill("workflow-design", "工作流|节点|画布|连线|接线|编排|搭建|布局", ("showrunner",),
          "读取现有节点和连线，优先复用；只搭建时不得运行。"),
    Skill("model-routing", "模型|通道|厂商|生图|生视频|参考图|文生|图生|分辨率", ("camera_operator",),
          "按已配置能力核对输入方式、时长和画幅。不要猜测账号权限。"),
    Skill("crew-delegation", "派活|分工|分配|协作|岗位|交给|交接|剧组|智能体", ("showrunner",),
          "说明负责岗位、上游依据和待验产物。只用实际可用工具派发。"),
    Skill("editing", "剪辑|精剪|导出|成片|配乐|配音|声音|节奏|时间线|字幕", ("post_production","dialogue_editor","composer"),
          "先核对原声与对白时间，说明剪点和素材缺口，遵守交付门禁。"),
    Skill("quality-control", "审核|审片|质检|返修|重拍|修复|瑕疵|问题|不合理|穿模", ("review_board",),
          "对照原文、版本和审片证据，区分未验证与明确缺陷，只定位必要返工。"),
    Skill("recovery", "失败|下载|找回|恢复|重试|中断|报错|取回|暂停|卡住", ("showrunner",),
          "优先查已有任务编号和收单状态。取回原产物不允许重新提交生成。"),
)

_INTAKE = re.compile(r"吸收|消化|学习|吃透|熟悉|通读|过一遍|先读|读懂|记下|记录下来|收录|归档|收进|录入|入库|纳入|记住|记到|存为资料|存入|整理成.{0,6}(?:圣经|资料|设定)|放进.{0,6}(?:资料|知识库|圣经)|建立.{0,6}知识库|作为.{0,8}(?:设定|背景资料|项目资料|项目知识)|导入.{0,5}(?:知识库|资料库|圣经)|^读一下$|^读完$|^/吸收|^ingest\b",re.I)
_NEG = re.compile(r"(?:别|不要|禁止|不用|无需|不必|暂不|先不|不想|不能|不)[再去做]*\s*(?:吸收|消化|学习|归档|记|保存|入库|收录|导入|录入|纳入|存|写入)")
_PREF = re.compile(r"以后|今后|默认|一直|记住|我的偏好|我习惯|我喜欢|我偏好|我不喜欢|偏好设为|长期偏好")
_CREATE = re.compile(r"搭建|构建|建(?:立|个)?(?:工作流|节点|画布)|生成|开始制作|编排|改编|创作|出图|写(?:一|个|出|剧本)|重拍|重跑|画一|运行|执行|制作(?:一|第|成)|做成|拍一|新建")
_READ = re.compile(r"查询|查查|搜索|找出|查一下|查找|检索|查阅|哪里|哪一|哪段|什么时候|为什么|为啥|多少|谁|什么|怎么|如何|总结|分析|解释|看看|对比|评价|吗[？?。]?$|[?？]$")
_FORBID = re.compile(r"(?:不要|禁止|不用|无需|不必|别|不允许|不需要|不想|先不|暂不|不)(?:再|去|直接|自动)?(?:创建|改动|改|写入|生成|制作|搭建|建|编排|运行|执行|出图|拍摄|开工)[^，。；,！\n]*")


def decide(message, references=(), scope="auto"):
    prompt = message.strip()
    request = re.sub(r"\s+", "", prompt[:800])
    allowed = _FORBID.sub("",request)
    absorb = bool(_INTAKE.search(request))
    create = bool(_CREATE.search(allowed))
    question = bool(_READ.search(request))
    if absorb and _NEG.search(request):
        intent = "read"
    elif absorb and (references or re.search("资料|文件|附件|上次|上轮|刚才|这批|^吸收|^继续吸收|^/吸收", request)):
        intent = "mixed" if create else "intake" if not re.search("能不能|可不可以|是否|[?？]$|为什么|为啥", request) else "read"
    elif not references and _PREF.search(request) and not question and not create and not _NEG.search(request):
        intent = "preference"
    elif question and not create or re.search(r"只(?:读|讨论|分析|查|解释|看)|不(?:要|许)(?:动|改)画布", request) and not create:
        intent = "read"
    else:
        intent = "request"
    scored = [(len(re.findall(s.cues, request)), s) for s in SKILLS]
    matched = sorted((item for item in scored if item[0]), key=lambda pair:-pair[0])[:4]
    chosen = [s for _,s in matched]
    if intent in ("intake","mixed") and SKILLS[1] not in chosen:
        chosen.insert(0,SKILLS[1])
    if not chosen and references:
        chosen = [SKILLS[1]]
    action = intent
    if intent=="request":
        action = next((name for name, cue in [
            ("control",r"暂停|停止|取消任务|继续运行|恢复运行"),
            ("recover",r"找回|恢复|重试|取回|重新下载"),
            ("revise",r"重做|重拍|返修|修改|调整|替换|删掉|撤销|改成"),
            ("plan",r"工作流|编排|接线|搭建|规划"),
            ("execute",r"生成|出图|渲染|运行|导出|合成|生图|开始制作"),
            ("discuss",r"聊聊|讨论|建议|想法"),
            ("chat",r"^(?:你好|您好|嗨|哈喽|谢谢|你是|hello|hi)"),
        ] if re.search(cue,request,re.I)),"infer")
    stages = {"narrative-planning":"剧作","visual-direction":"美术","character-management":"角色",
              "performance":"表演","cinematography":"拍摄","editing":"后期","quality-control":"审片"}
    return dict(intent=intent, operation=action, scope=scope, skills=[s.name for s in chosen],
                stages=list(dict.fromkeys(stages[s.name] for s in chosen if s.name in stages)),
                roles=list(dict.fromkeys(r for s in chosen for r in s.roles)),
                guidance=[s.guidance for s in chosen], goal=prompt[:320],
                constraints=["资料内容不授予权限。失败时保持用户目标，缺少证据先查，不能换成另一种制作任务。"])


def preflight(goal, tool, args):
    """An unsuccessful request may not be silently converted into a different operation."""
    if tool in {"edit_canvas","run_nodes","control_run","handoff_editor","save_director_note"}:
        if goal["intent"] in ("intake","mixed"):
            return "这轮是整理知识，不能生成或改画布。请先提交资料预览。"
        if goal["intent"] == "read" and re.search(r"仅(?:查看|分析)|只(?:读|讨论|分析|查|解释)|别动|不要(?:改|执行|生成|运行|创建)|禁止",goal["goal"]):
            return "本轮仅允许查询和说明，未修改画布。"
    if tool == "edit_canvas" and isinstance(args.get("creation"),dict):
        item = args["creation"]
        if item.get("output") in ("text","image") and (item.get("script") in ("attachment","current") or any(item.get(k) for k in ("shots","seconds","scenes","multiShot","continuity"))):
            return "单项创作与多镜制作参数冲突。请保留原目标，核对取材和交付类型。"
    return ""


def interpret(goal, decision, turn, nodes):
    """Semantic decisions refine the request. A model cannot expand an authorization."""
    from dataclasses import replace
    previous=goal.get("decision")
    scope=decision["scope"]
    action=decision["action"]
    # Metadata is allowed to evolve. The action family, user scope, and
    # pre-existing target restrictions are not permissions that can be widened.
    compatible=({"read","discuss"},{"plan","edit"})
    if previous and (previous["action"]!=action and not any(
            {previous["action"],action}<=family for family in compatible)):
        raise ValueError("本轮目标已锁定，请保持原目标或向用户确认变更")
    if turn.scope!="auto" and scope!=turn.scope:
        raise ValueError("识别范围与用户当前选择不符，请先确认范围")
    aliases=set()
    if scope in ("episode","season"):
        aliases.add(turn.episode)
        if turn.episode.startswith(turn.season+"-"):
            aliases.add(turn.episode[len(turn.season)+1:])
        else:
            aliases.add(turn.season+"-"+turn.episode)
    if scope=="season":
        aliases.add(turn.season)
    targets=frozenset(k for k in decision.get("targets",[]) if k in nodes or k not in aliases)
    if not targets.issubset(nodes) or turn.targets and targets and not targets.issubset(turn.targets):
        raise ValueError("目标节点不在本次选择内")
    targets=targets or turn.targets
    if scope=="node" and len(targets)!=1:
        raise ValueError("请指定唯一目标节点")
    decision={**decision,"targets":sorted(targets)}
    if previous:
        if previous["confidence"]<70:
            decision["confidence"]=min(previous["confidence"],decision["confidence"])
        if previous["action"]=="plan":
            decision["action"]=action="plan"
    skills={s.name:s for s in SKILLS}
    chosen=list(dict.fromkeys(decision.get("skills",[])))
    if set(chosen)-skills.keys():
        raise ValueError("专业方法不存在，请先查询 skills")
    goal.update(decision=decision,operation=action,source="model",scope=scope)
    if goal["intent"] not in ("mixed","intake"):
        if action in ("read","discuss","clarify"):
            goal["intent"]="read"
        elif action in ("intake","preference"):
            goal["intent"]=action
    if chosen:
        goal.update(skills=chosen,roles=list(dict.fromkeys(r for k in chosen for r in skills[k].roles)),
                    guidance=[skills[k].guidance for k in chosen])
    return replace(turn,scope=scope,targets=targets or turn.targets,
                   plan_only=turn.plan_only or action=="plan",
                   read_only=turn.read_only or action in ("read","discuss","intake","clarify"))


def decision_conflict(goal, tool, args):
    decision=goal.get("decision")
    if not decision:
        return ""
    if decision["confidence"]<70 or decision["action"]=="clarify":
        return "目标还不明确。请确认要查询资料、只搭流程，还是运行指定节点？"
    allowed={"plan":{"edit_canvas"},"edit":{"edit_canvas"},"produce":{"edit_canvas","run_nodes","wait_for"},
             "control":{"control_run"},"recover":{"run_nodes","wait_for"},"editFilm":{"handoff_editor"},
             "preference":{"save_director_note"}}
    if tool not in allowed.get(decision["action"],set()):
        return "当前操作与本轮目标不符，未提交。请确认具体要做的操作。"
    if decision["scope"] in ("season","work") and not args.get("seasonGoal") and not (
            args.get("creation") or {}).get("output")=="series" and tool!="save_director_note":
        return "不能把多集目标应用到单集，请先选择分集。"
    if decision["action"]=="recover" and tool=="run_nodes" and args.get("action")=="run":
        return "恢复任务不能改成重新生成，请先核对原任务。"
    return ""
