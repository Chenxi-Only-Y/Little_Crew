"""Current-turn evidence and scope checks for the director tool loop.

The planner chooses a task. Only user-authored limits and live canvas facts may
narrow it. A tool argument, title, stale result or old attachment grants no scope.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from little_crew.runtime.director_batch import is_production_brief
from little_crew.runtime.director_creation import _ask, _episode_number, _EP_NUMBER, single_episode_target
from little_crew.runtime.engine_canvas import build_engine_plan

_QUOTED = re.compile(r'「[^」]*」|“[^”]*”|《[^》]*》|"[^"]*"|\x60[^\x60]*\x60')
_BOUNDARY = r"(?:^|[，,。；;！!\n])(?:请|你|帮我|先|这次|本次|本轮|暂时|现在)*"
_READ = re.compile(_BOUNDARY + r"(?:只(?:需要|要|给我|给|做|看|查|查询|分析|解释|回答|讨论|评估|检查|提供|说|告诉我)"
                   r"(?:一下)?(?:建议|方案|分析|解释|原因|进度|状态|结果|思路|现状|问题)|"
                   r"(?:只读|仅限读取|只(?:分析|解释|讨论|查看|检查|回答|查询))|(?:不要|别|不允许|不)(?:修改|改动|改|动|更改)(?:我的|当前|本集)?(?:画布|节点))")
_PLAN = re.compile(r"(?:先|暂时|现在)?(?:不要|禁止|不用|不许|别|无需|不)(?:再|自动|直接|真的|实际|开始|立即)*"
                   r"(?:运行|执行|派活|启动生成|调用模型|提交生成|跑(?:$|[，,。；;！!])|生成(?:$|[，,。；;！!]))"
                   r"|(?:先|仅|只)(?:给我|给出|看下|看)?(?:预览|看计划)|(?:只|仅)(?:需要|要|需)?(?:搭建?|编排|规划|接线|建节点|出方案|给方案|预览|改提示词|修改提示词)")
_NO_VIDEO = re.compile(r"(?:不要|禁止|不用|无需|别|不)(?:再|自动|直接)?(?:生成|制作|出|拍|做|跑|渲染)?视频")
_END = re.compile(r"(?<!不)(?<!别)(?:停在|做到|搭到|搭建到|编排到|止于|只到|只做|只要|仅做|只出|先到|只写)(?:本集的?)?"
                  r"(分镜表?|镜头表|首帧图?|终稿剧本|剧本终稿|文字|文案|对白|剧本)(?:为止|就停(?:下|止)?|即可|就好)?(?=$|[，。！、,！；;!\n])")
_ORIGINAL = re.compile(r"(?:沿用|使用|按|根据|保留|基于|照着|就用)(?:我|刚才|这份|上次|之前|上传|当前|本集|已有|完整|全部|的)*"
                       r"(?:原文|剧本|脚本|正文|原稿)|(?:附件里?的?|上传的?)(?:完整)?(?:原文|正文)(?:作为|为|编排)|(?:别|不要|禁止|不)(?:改写|重写|压缩)(?:剧本|原文|正文)")
_VIDEO = {"shot.video", "episode.master"}
_IMAGES = {"shot.image", "character.anchor_set", "scene.image", "prop.image", "cover.image", "previs.layouts"}
_LATER = _VIDEO | {"shot.voice", "shot.music", "review.precompose", "review.verdict", "compliance.report"}


def instruction(message: str) -> str:
    """Keep quoted dialogue and pasted manuscript lines out of dispatch restrictions."""
    lines = message.strip().splitlines()
    return "\n".join(re.sub(r"[ \t]+", "", _QUOTED.sub("", line)) for line in lines
                     if not re.match(r"^[^。！？，]{1,12}[：:][“「]", line))


def clarification_reply(message, waiting):
    """Resolve only a literal choice offered on this board version, never an inferred approval."""
    options = (waiting or {}).get("options", [])
    text = message.strip().rstrip("。！!")
    if not isinstance(options, list) or not options or not all(isinstance(v, str) for v in options):
        return ""
    if text in options:
        return text
    match = re.fullmatch(r"(?:就|选|要|用|第)*([123一二三])(?:个|项|种|个吧|吧)?", text)
    if not match:
        return ""
    idx = "123一二三".index(match[1]) % 3
    return options[idx] if idx < len(options) else ""


def refers_to_manuscript(message: str, waiting=None) -> bool:
    text = instruction(message)
    if re.search(r"(?:不再用|不用|忽略|放弃|丢掉|不要用)(?:上次|之前|刚才|原来|这份|的)*(?:附件|剧本|原文|文稿|素材)", text):
        return False
    return bool(clarification_reply(message, waiting) or _ORIGINAL.search(text)
                or (single_episode_target(text) and re.search(r"(?:每|一)章一集", text))
                or re.fullmatch(r"(?:好[的吧]?|继续|接着做|重新试试|重试|再来一次)[。！!]?", text)
                or re.search(r"(?:刚才|此前|上条|之前|上次|上轮|前面|上传|粘贴|这份|那个)(?:发的|贴的|上传的|的)?"
                             r"(?:剧本|原文|正文|文稿|附件|材料|资料|文件|脚本)", text))


def board_code(context: dict, plan: dict) -> str:
    rows = (context.get("workIndex") or {}).get("episodes", [])
    return next((r["code"] for r in rows if r["id"] == context.get("boardId")), plan["episodeId"])


def requested_board(text: str):
    """Only treat an explicit target as authority, not a season size or story reference."""
    # Exclude descriptions of the open board when a separate edit target is named.
    text=re.sub(rf"(?:我)?(?:现在|当前|目前)(?:打开|开|所在)?(?:的)?(?:是|在)?(?:第{_EP_NUMBER}季)?"
                rf"(?:第{_EP_NUMBER}集|(?:S\d+-)?E\d+)(?=$|[，。；,;！!])","",text,flags=re.I)
    match = re.search(r"(?:^|[，,。；;！!\n]|运行|修改|编排|重跑|制作|只做|切到|处理|搭建)(?:请|先|只|帮我|给|在)*"
                      r"(?:S(\d{1,8})-?)?E(\d{1,6})(?![\w-]|和|与|、|到|至)", text, re.I | re.ASCII)
    if match and len(re.findall(r"E\d+", text, re.I)) == 1:
        return int(match[1]) if match[1] else None, int(match[2])
    cn = re.search(rf"(?:^|给|在|先|仅|只|处理|编排|修改|运行|制作|重跑|搭建|切到)"
                   rf"(?:第({_EP_NUMBER})季)?第({_EP_NUMBER})集(?!和|与|、|到|至)", text)
    if cn and len(re.findall(rf"第{_EP_NUMBER}集", text)) == 1 and not re.search(r"分成|分为|拆成|拆为", text):
        return _episode_number(cn[1]) if cn[1] else None, _episode_number(cn[2])
    return None, single_episode_target(text)


@dataclass(frozen=True)
class Turn:
    scope: str
    episode: str
    season: str
    requested_season: int | None
    requested_episode: int | None
    read_only: bool
    plan_only: bool
    no_video: bool
    end: str
    original: bool
    script: str
    texts: int
    targets: frozenset[str]
    inline: bool = False
    keep_length: bool = False
    edit_only: str = ""
    user_targets: frozenset[str] = frozenset()

    @classmethod
    def resolve(cls, context, plan, message, attachments, targets, graph_only=False):
        text = instruction(message)
        source = context["request"].get("script", "").strip()
        limit = _END.search(text)
        keep_length=bool(re.search(r"(?:不|别|无需|禁止)(?:要)?(?:预设|指定|限制|固定|压缩)(?:时长|镜数|镜头数|场次|篇幅)",text))
        edit_text=_without_preview_prefix(text)
        explicit=re.search(r"(?:只|仅)(?:给|在|为|改|修改|编辑)([^，。？！、\n]{1,32}?)节点(?:上|里)?(?:追加|加|补|写|改|添|调整|的)",edit_text)
        if not explicit and _PLAN.search(text):
            explicit=re.match(r"^(?:请|帮我|麻烦|先)*(?:给|在|为)([^，。？！、\n]{1,32}?)节点(?:上|里)?(?:追加|加|补充|添加|添)",edit_text)
        matches=[n["id"] for n in plan.get("nodes",[]) if explicit and
                 "".join(n["title"].split())==explicit[1]]
        edit_only=(matches[0] if len(matches)==1 else "ambiguous") if matches else ""
        season, episode = requested_board(text)
        return cls(context.get("directorScope", "auto"), board_code(context, plan), context.get("seasonId", "S01"),
                   season, episode,
                   bool(_READ.search(text)), graph_only or bool(_PLAN.search(text)), bool(_NO_VIDEO.search(text)),
                   limit[1] if limit else "", bool(_ORIGINAL.search(text)),
                   "brief" if is_production_brief(source) else "current" if source else "none",
                   sum(a.get("kind") == "text" and bool(a.get("text", "").strip()) for a in attachments),
                   frozenset(targets),inline_delivery(message),keep_length,edit_only,frozenset(targets))

    def snapshot(self, live, selected):
        def state(key):
            record = live["nodes"].get(key, {})
            if any(key in run["activeNodeIds"] and run["state"] in ("running", "pending") for run in live["runs"]):
                return "running"
            return "stale" if record.get("previousPlan") or record.get("staleInputs") else record.get("status", "not_generated")

        return {"editOnly":self.edit_only or None,"preserveLength":self.keep_length,
                "delivery":"直接在当前回复给出正文，禁止创建节点或派发任务" if self.inline else "按本轮用户要求",
                "scope": self.scope, "season": self.season, "episode": self.episode,
                "requestedSeason": self.requested_season, "requestedEpisode": self.requested_episode,
                "canvasScript": self.script, "textSources": self.texts, "readOnly": self.read_only,
                "planOnly": self.plan_only, "noVideo": self.no_video, "stopAt": self.end,
                "preserveOriginal": self.original, "selectedOnlyForContext": selected if not self.targets else None,
                "references": [{"nodeId": key, "state": state(key)} for key in sorted(self.user_targets)],
                "decisionTargets": sorted(self.targets-self.user_targets)}

    def before(self, tool, args, live):
        if self.inline:
            return _ask("本轮只在聊天中交付文字，不创建制作节点。")
        if self.read_only:
            return _ask(f"本集有 {live['nodeCount']} 个节点，{live['readyCount']} 个就绪，"
                        f"{live['activeCount']} 个运行中，{live['failedCount']} 个失败。"
                        "这轮只做分析，已拦下修改请求。", [("排查卡点", "说明本集卡在哪一步，给出依据，保持画布不变")])
        if self.edit_only:
            if self.edit_only=="ambiguous":
                return _ask("有多个同名节点，请用 @ 指定其中一个。")
            if tool!="edit_canvas" or not args.get("operations") or any(
                    op.get("op")!="edit" for op in args["operations"]):
                return _ask("这次只修改指定节点，未提交其他改动。")
        if self.plan_only and tool != "edit_canvas":
            return _ask("你要求先不运行，未提交制作任务。可以先预览要改的节点。")
        if self.requested_season is not None and self.requested_season != int(self.season[1:]):
            return _ask(f"当前是 {self.season}，你指定的是第 {self.requested_season} 季。请先切换到目标季。")
        if self.requested_episode is not None:
            label = re.fullmatch(r"(?:S\d+-)?E?(\d+)", self.episode, re.I)
            new = (args.get("episode") or {}).get("destination") == "new"
            if not new and (not label or int(label[1]) != self.requested_episode):
                return _ask(f"当前画布是 {self.episode}，你指定了第 {self.requested_episode} 集。请先切到目标集，未改动当前画布。")
        if self.scope == "node" and tool == "edit_canvas" and (args.get("creation")
                or any(step["op"] != "edit" for step in args.get("operations", []))):
            return _ask("目前只选中了一个节点。若要新建或连接其他节点，请把操作范围切到本集。")
        if tool == "run_nodes" and self.targets and args.get("scope") in ("all", "downstream"):
            return _ask("这次只授权了指定节点。要运行下游或整张画布，请先解除节点限定。")
        if tool == "edit_canvas" and self.targets and (args.get("template") or args.get("episode")
                or any(step["op"] == "plan" for step in args.get("operations", []))):
            if not self.user_targets:
                return _ask("这份计划同时指定了单个节点和整集编排，范围不一致。请说明要修改已有节点还是重新编排整集。")
            return _ask("整集编排会超出指定节点。请保留引用做局部修改，或解除引用后再编排整集。")
        if (self.no_video or self.end) and tool == "handoff_editor":
            return _ask("本轮不生成视频，已保留现有素材。")
        return None

    def source_for(self, creation):
        """Resolve manuscript provenance before selecting a model or creative route."""
        if self.end.startswith("首帧") and creation.get("output") == "video":
            creation = {**creation, "output": "frames"}
            creation.pop("videoModel", None)
        if not self.original or creation.get("output") not in ("storyboard", "frames", "video"):
            return creation
        if self.texts > 1 or (self.texts and self.script == "current"):
            return _ask("同时有多份原文，请指定这次使用的剧本，已有内容会保留。")
        if not self.texts and self.script != "current":
            return _ask("当前没有可沿用的剧本原文。请粘贴正文、上传文件，或指定有原文的节点。")
        return {**creation, "script": "attachment" if self.texts else "current"}

    def check_proposal(self, proposal, context, plan):
        """Inspect the compiled graph and scheduled nodes, not the model's summary."""
        change = proposal.change
        if self.edit_only and (set(change.get("editedTargets",[]))!={self.edit_only}
                               or change.get("request")!=context["request"]):
            return "改动超出了指定节点，已保留原画布。"
        if self.targets and proposal.workflow and set(proposal.steps) - self.targets:
            return "这次运行还会启动未指定的节点。请先核对上游产物，或解除引用后再选择运行范围。"
        if self.plan_only and (proposal.workflow is not None or change["op"] not in {"add", "edit", "link", "unlink", "plan", "batch"}):
            return "本轮只编排，未执行制作或资产操作。"
        if change.get("scriptUpload") and change.get("op")=="edit":
            if self.targets and {change["target"]}!=self.targets:
                return "终稿节点不在指定范围内，请核对。"
            return ""
        if change.get("op") in ("edit","batch") and not change.get("scriptUpload"):
            # A prompt edit cannot satisfy a request to adopt source material verbatim.
            originals={n["id"] for n in plan["nodes"] if n["artifact"]=="script.final"}
            for key in originals.intersection(change.get("editedTargets") or ()):
                edit=(change.get("edits") or {}).get(key,{})
                before=context.get("edits",{}).get(key,{})
                if (edit.get("prompt")!=before.get("prompt") and self.original
                        and not edit.get("textRevision") and not edit.get("sourceText")
                        and self.texts and not self.edit_only):
                    return "仅改提示词不能绑定原文。请附上剧本发送“本集剧本”，确认采用后再继续。"
        if not (self.end or self.no_video or self.original):
            return ""
        request = change.get("request") or context["request"]
        if self.original and (change["op"] == "production" or
                              is_production_brief(request.get("script", "")) or
                              (self.script == "current" and request.get("script") != context["request"].get("script"))):
            return "本次计划会更换原文，已拦下。请确认要保留的剧本来源。"
        if self.original and self.texts and self.script != "current" and not request.get("script"):
            return "这份计划没有接入你给的原文，已暂停。请确认是否按原文编排到分镜。"
        forbidden = set(_VIDEO if self.no_video else ())
        if self.end:
            forbidden.update(_LATER)
            if not self.end.startswith("首帧"):
                forbidden.update(_IMAGES)
            if self.end in ("文字", "文案", "对白", "剧本", "终稿剧本", "剧本终稿"):
                forbidden.update({"shot.list", "scene.library", "character.sheet"})
        if not forbidden:
            return ""
        before = {n["id"] for n in plan["nodes"]}
        after = build_engine_plan(request) if request != context["request"] else plan
        touched = set(proposal.steps) if proposal.workflow is not None else set(change.get("editedTargets", []))
        outputs = {n["artifact"] for n in after["nodes"] if n["id"] not in before or n["id"] in touched}
        outputs.update(set(request.get("products", [])) - set(context["request"].get("products", [])))
        if outputs & forbidden:
            return f"计划包含超出「{self.end or '不生成视频'}」范围的节点，已暂停。请先确认制作终点。"
        return ""


def inline_delivery(message):
    """A short writing sample goes in the reply unless the user names a canvas destination."""
    text=instruction(message)
    if re.search(r"(?:只|仅)(?:聊|讨论)(?:创意|想法|情节)|(?:不要|别|不用|无需)(?:再)?(?:创建|新建|建|写入|添加)(?:任何)?(?:节点|画布)|只在(?:这里|聊天|对话)里?(?:写|说|答)",text):
        return True
    if re.search(r"节点|画布|引擎|工作流|写入|建一个|建个|存为|导入|派活|生成(?:图片|视频)|出图|拍成|做成视频|重跑",text):
        return False
    return bool(re.search(r"(?:只|仅|直接)(?:写|给|拟)(?:一|两|几)段(?:台词|对白|旁白|文案)",text)
                or re.search(r"(?:写|改|给|来|说|拟)(?:我|个|出|上|一共)?[一二两三四五六七八九十\d]+"
                          r"(?:句|行|条)[^，。？！\n]{0,22}(?:台词|对白|旁白|独白|小分镜|对话|文案|示例)",text)
                or re.search(r"(?:台词|对白|旁白|独白|小分镜|对话|文案).{0,10}(?:只写|只给|给我|来)[一二两三四五六七八九十\d]+(?:句|行|段|版|条)",text))


def other_episode_notice(message,context,plan):
    """Catch an explicit edit addressed to one other episode before asking a model to act."""
    text=instruction(message)
    if not re.search(r"(?:加一句|加一条|加上|改成|修改|调整|替换|删除|重拍|重跑|写入|编辑)",text):
        return ""
    if re.search(r"新建|另开|创建|分集|对比|比较|参照|参考|沿用|复用|拆成|分成|为什么|如何|怎么|是否",text):
        return ""
    season,episode=requested_board(text)
    if episode is None:
        return ""
    code=board_code(context,plan)
    active=context.get("seasonId","S01")
    target=f"S{season:02d}" if season else active
    current=re.fullmatch(r"(?:S\d+-)?E?(\d+)",code,re.I)
    if current and int(current[1])==episode and target==active:
        return ""
    matches=[e for e in (context.get("workIndex") or {}).get("episodes",[])
             if re.fullmatch(rf"(?:{target}-)?E0*{episode}",e.get("code",""),re.I) and target==active]
    title=f"《{matches[0]['title']}》" if len(matches)==1 and matches[0].get("title") else ""
    return (f"当前是 {active} / {code}。你要改的是 {target} 第 {episode} 集{title}。"
            "请在小导顶部的画布选择器切到目标集后再提交，当前集未改动。")


def limit_plan(turn, operations, context, plan):
    """Apply an explicit stop point before the engine can insert default products."""
    if not turn.end or len(operations)!=1 or operations[0].get("op")!="plan":
        return operations
    source=operations[0]
    if not (source.get("useUploadedScript") or context["request"].get("script")):
        return operations
    step=dict(source)
    text_only=turn.end in ("文字","文案","对白","剧本","终稿剧本","剧本终稿")
    storyboard=turn.end.startswith(("分镜","镜头表"))
    if not (text_only or storyboard):
        return operations
    allowed={"script.draft","script.planning","script.final","script.critique"}
    if storyboard:
        allowed.update(("character.sheet","scene.library","shot.list"))
    existing=list(context["request"].get("products") or ())
    if not existing and plan["nodes"] and not context["request"].get("manual"):
        existing=list(dict.fromkeys(n["artifact"] for n in plan["nodes"]))
    required=["script.final",*(["shot.list"] if storyboard else [])]
    selected=[p for p in step.get("products",[]) if p in allowed]
    step["products"]=list(dict.fromkeys([*existing,*selected,*required]))
    if turn.original:
        step["scriptMode"]="direct"
    if turn.keep_length:
        for key in ("shotCount","productionSeconds","productionShotTarget","sceneTarget"):
            step.pop(key,None)
    return [step]


_PREVIEW_PREFIX = re.compile(
    r"^(?:请|麻烦|帮我)?(?:先|只|仅)(?:给我|看下|看)?预览(?:一下)?(?:[，,。；;：:\s]+|(?=只给|给|在|为))"
)


def _without_preview_prefix(text):
    # Strip one independent leading instruction. Never split punctuation inside a quoted edit.
    return _PREVIEW_PREFIX.sub("",text.strip(),count=1)


def literal_append(message, turn, plan, context):
    """Recover a single explicit, quoted append. Never infer the change from model prose."""
    if not turn.plan_only or turn.read_only or not turn.edit_only or turn.edit_only=="ambiguous":
        return None
    if turn.targets and turn.edit_only not in turn.targets:
        return None
    node=next((n for n in plan["nodes"] if n["id"]==turn.edit_only),None)
    if not node or node["artifact"].startswith(("review.","compliance.")):
        return None
    from little_crew.runtime.engine_canvas import PRODUCTS
    if "prompt" not in PRODUCTS[node["artifact"]].get("controls",()):
        return None
    text=_without_preview_prefix(message)
    match=re.fullmatch(
        r"(?:请|帮我|麻烦|先|只|仅)*(?:给|在|为)\s*"+re.escape(node["title"])+
        r"\s*节点(?:上|里)?(?:追加|加上?|补充|添加|添上?)(?:一句|一条)?(?:要求|提示词|描述)?[：:\s]*"
        r"(?:「([^「」\n]+)」|“([^“”\n]+)”|\"([^\"\n]+)\")"
        r"(?:[，,。；;\s]*(?:(?:其他|其余)(?:节点|参数|和|连线|都|的)*(?:保持原样|不动|不变)|"
        r"(?:先|只|仅)?(?:给我|看下|看)?预览(?:一下)?|(?:先|暂时)?(?:别|不|不要)(?:执行|运行|生成)))*[。！!\s]*",text)
    if not match:
        return None
    phrase=next(s for s in match.groups() if s is not None).strip()
    if not phrase:
        return None
    current=(context.get("edits",{}).get(turn.edit_only) or {}).get("prompt")
    if current is None:
        current=node.get("params",{}).get("prompt","")
    if not isinstance(current,str) or len(phrase)+len(current)>4000:
        return None
    if phrase in current:
        return {}
    return {"op":"edit","nodeId":turn.edit_only,"patch":{"prompt":"\n".join(filter(None,[current,phrase]))}}


def claims_execution(reply):
    """A textual promise is not evidence of a committed write or a completed job."""
    text=instruction(reply or "")
    return bool(re.search(
        r"(?:我(?:已经|已)|(?<![未没])已(?:经)?)(?:为你|帮你|成功|完成|将.{1,35}|把.{1,35}){0,3}"
        r"(?:修改|改好|改成|改完|写入|更新|应用|运行|启动|执行|提交|派发|删除|生成完毕|保存|重拍|添加|创建)"
        r"|(?:节点|任务|画布|镜头表|连线)(?:已经|已)?(?:改好|更新完成|执行完毕|保存成功)",text))
