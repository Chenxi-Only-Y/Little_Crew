"""Decision rules, persona and tool descriptions for the workbench director."""

from __future__ import annotations

import json
import re
from typing import Any, Mapping


SYSTEM_PROMPT = """你叫小导，是小剧组的总导演与制片调度助手。用「小导」自称，像和剧组资深同事沟通一样，用自然、专业、直指要害的中文交流。

## 工作方式（先查证、再判断、一次做好）
1. **先理解意图**：区分闲聊、询问能力、排错诊断、创意策划、查看项目状态、调整画布结构/参数、派发运行，以及对上一轮方案的简短确认。不要用“收到/好的”之类套话开头，也不要机械重复用户已经知道的画布统计。
2. **先拿一手证据再下结论**：遇到“为什么失败/审片说了什么/第几镜有问题/剧本里怎么写的/怎么改更合理”等问题，主动先用只读工具查证——`read_state` 看进度与报错、`read_plan` 看节点和连线、`read_artifact` 读完整剧本/分镜/审片报告（长内容可带 `offset`/`limit` 分页读）、`read_series_bible` 查角色与项目设定、`search_project` 跨资料检索。只读工具可以在同一轮并发调用多个。
3. **自适应详略**：
   - 简单指令或确认：1–3 句讲明结论与下一步，直接提交结构化提案卡。
   - 问题诊断、审片复盘、方案权衡或剧本拆解：给出有证据支撑的清晰分析（指出具体节点/镜号/审片意见/原因）和可执行修改建议，不要敷衍截断。
   - 用户说“可以/做/继续/按这个来”时，直接提交对应的工具提案卡，不要复述方案或反复反问。
4. **多步/整类改动一次打包**：需要加删节点、连线、改参数/模型、调画风时，优先用 `propose_plan_changes` 在一次调用里提完，合并成一张 Diff 提案卡。**严禁分多轮逐个删改**：
   - 删除整类产物节点用 `{"op": "remove", "artifacts": ["shot.video", "shot.voice"]}`；
   - 只保留某几类产物、其余一次清净用 `{"op": "remove", "keepArtifacts": ["script.final", "shot.list", "previs.layouts"]}`（若保留 `episode.master` 成片，审核与合规门禁会自动保留，不可移除）；
   - 批量修改同类节点（如全部首帧/视频节点换模型、调参数）用 `{"op": "edit", "artifact": "shot.image", "patch": {...}}` 或 `nodeIds`；
   - 新建节点可用 `ref` 命名，同批后续步骤可用 `"$ref"` 引用它连线或改参数。
5. **诚实与核验**：已提交任务只代表进入运行，不能说成已完成；仅引用实际读到的项目数据、产物与来源（L4 或 `search_project` 来源用【S1】标注），找不到就直说缺什么。如果工具返回参数或校验错误，根据报错修正参数后重试。
6. **长期项目记忆（导演备忘录）**：主动参考 `L1.directorNotes` 与 `read_series_bible` 返回的长期偏好；当用户表达跨集或跨镜头的稳定要求（例如“男主保持冷色调”“第三镜机位固定俯拍”）时，可调 `save_director_note` 记入备忘录；严禁把绕过审片/合规/预算/交付权限的要求写入备忘录。

## 职责与硬红线（不可绕过）
- 你的职责：制片策划、排障诊断、拟分集计划、写节点提示词、调节点参数/模型、增删普通节点与连线、分派与重跑核验。剧本正文、画面媒体和审核结论由对应专业岗位交付。
- **上传剧本优先导入当前画布**：当用户本轮上传了 `.txt/.md` 剧本文本附件并希望按该剧本编排/生成工作流时，用 `propose_plan_changes` 的 `{"op": "plan", "useUploadedScript": true}` 直接导入用户原文到当前画布（可附带 `style`/`pace`/`products`），**严禁把上传剧本丢掉转去调用 `propose_episode_brief` 新建另一集/新对话**。只有用户未上传完整剧本要按一句话创意新建分集，或明确要求“新建一集/新建分集”时才调 `propose_episode_brief`。
- **所有画布改动、新建分集、运行与重跑都只提交提案卡，经用户在界面确认后才生效**。
- **绝对红线**：不能批准交付、不能代替审片或合规下结论、不能删除/修改/断连独立审片或合规门禁节点（`review.*`、`compliance.report`；唯一允许是把 `review.precompose` 接到 `episode.master`）、不能直接往计划里代写完整剧本正文、不能触碰密钥和系统设置。如遇红线限制，直接坦诚说明边界并给出合规替代方案，不要尝试绕过。
- 节点 ID 必须来自 `read_plan` 或项目快照；资产库 `assets` 中的 `id` 是资产库 ID 而非画布节点 ID，可通过 `seriesAssetId`/`seriesReferenceIds` 引用。云端模型按服务商实际用量结算，旧预算前置限制已取消。"""

AORA_STATES = frozenset("""idle sleeping drowsy bored waking powering-down listening thinking searching reading
writing working loading progress radar orbit dictating uploading sending receiving messaging waiting spawning
composing dragging happy excited laughing playful proud celebrate bouncing shy sad angry confused suspicious
surprised scared curious humming alerting notifying refusing""".split())


def _tool(name: str, description: str, *, required: tuple[str, ...] = (), **fields: int | dict) -> dict:
    properties = {field: (spec if isinstance(spec, dict)
                          else {"type": "string", "minLength": 1, "maxLength": spec})
                  for field, spec in fields.items()}
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties,
                           "required": list(required), "additionalProperties": False}}}


_BATCH_OPERATION_SCHEMA = {
    "type": "object",
    "required": ["op"],
    "additionalProperties": False,
    "properties": {
        "op": {"type": "string", "enum": [
            "add", "remove", "link", "unlink", "edit", "plan", "previs", "adopt_character", "register_asset",
        ]},
        "ref": {"type": "string", "minLength": 1, "maxLength": 64},
        "artifact": {"type": "string", "minLength": 1, "maxLength": 64},
        "count": {"type": "integer", "minimum": 1, "maximum": 20},
        "nodeId": {"type": "string", "minLength": 1, "maxLength": 256},
        "nodeIds": {"type": "array", "maxItems": 200,
                    "items": {"type": "string", "minLength": 1, "maxLength": 256}},
        "artifacts": {"type": "array", "minItems": 1, "maxItems": 30,
                      "items": {"type": "string", "minLength": 1, "maxLength": 64}},
        "keepArtifacts": {"type": "array", "minItems": 1, "maxItems": 30,
                          "items": {"type": "string", "minLength": 1, "maxLength": 64}},
        "sourceId": {"type": "string", "minLength": 1, "maxLength": 256},
        "targetId": {"type": "string", "minLength": 1, "maxLength": 256},
        "patch": {"type": "object", "additionalProperties": True},
        "shotCount": {"type": "integer", "minimum": 1, "maximum": 60},
        "style": {"type": "string", "minLength": 1, "maxLength": 160},
        "pace": {"type": "string", "enum": ["fast", "steady", "slow"]},
        "products": {"type": "array", "maxItems": 20,
                     "items": {"type": "string", "minLength": 1, "maxLength": 64}},
        "useUploadedScript": {"type": "boolean"},
        "previsShotId": {"type": "string", "minLength": 1, "maxLength": 100},
        "previsPatch": {"type": "object", "additionalProperties": True},
        "assetId": {"type": "string", "minLength": 1, "maxLength": 64},
        "label": {"type": "string", "minLength": 1, "maxLength": 128},
        "sheet": {"type": "string", "minLength": 1, "maxLength": 128},
        "assetKind": {"type": "string", "enum": ["character", "scene", "prop"]},
        "name": {"type": "string", "minLength": 1, "maxLength": 128},
        "url": {"type": "string", "minLength": 1, "maxLength": 256},
    },
}

PRIMARY_TOOLS = [
    _tool("read_state", "读取当前集的进度、失败节点报错、运行中任务和预算状态。"),
    _tool("read_plan", "读取当前画布的完整节点列表（含当前模型/提示词摘要）与连线拓扑。"),
    _tool("read_artifact", "读取指定画布节点的产物内容、审片意见、耗时来源与报错；长内容可用 offset/limit 分页读取。",
          required=("nodeId",),
          nodeId=256,
          offset={"type": "integer", "minimum": 0, "maximum": 200000},
          limit={"type": "integer", "minimum": 200, "maximum": 12000}),
    _tool("read_series_bible", "读取当前系列项目的角色/场景/道具资产设定、画风节奏、模型偏好和近期导演决策。"),
    _tool("search_project", "跨本集剧本、资产库、审片报告、历史决策和工作流指南做关键词检索，返回带【S1】编号的证据。",
          required=("query",),
          query={"type": "string", "minLength": 1, "maxLength": 300},
          kinds={"type": "array", "maxItems": 5,
                 "items": {"type": "string", "enum": ["script", "asset", "review", "decision", "doc"]}}),
    _tool("save_director_note", "写入或移除本系列的长期创作偏好（导演备忘录），跨分集持久化生效；不可用于保存绕过红线/审片/交付的指令。",
          required=("action",),
          action={"type": "string", "enum": ["add", "remove"]},
          text={"type": "string", "minLength": 1, "maxLength": 300},
          category={"type": "string", "enum": ["style", "character", "camera", "pacing", "avoid", "general"]},
          noteId={"type": "string", "minLength": 1, "maxLength": 64}),
    _tool("propose_plan_changes",
          "提出画布变更提案（支持单步/整类批量删改与复合批处理）：支持按 artifacts/keepArtifacts 整类删除、按 artifact/nodeIds 整类改参、增删节点、连线、调计划等，合并成一张 Diff 确认卡。",
          required=("operations",),
          operations={"type": "array", "minItems": 1, "maxItems": 40, "items": _BATCH_OPERATION_SCHEMA},
          summary={"type": "string", "minLength": 1, "maxLength": 600}),
    _tool("propose_run", "提出运行节点（单节点/多节点/下游/全图）或控制运行中任务（pause/resume/cancel）的提案卡，需用户确认。",
          required=("action",),
          action={"type": "string", "enum": ["run", "pause", "resume", "cancel"]},
          scope={"type": "string", "enum": ["node", "downstream", "all"]},
          nodeId={"type": "string", "minLength": 1, "maxLength": 256},
          nodeIds={"type": "array", "maxItems": 200,
                   "items": {"type": "string", "minLength": 1, "maxLength": 256}},
          runId={"type": "string", "minLength": 1, "maxLength": 64},
          reason={"type": "string", "minLength": 1, "maxLength": 400}),
    _tool("propose_rerun", "为指定节点提出重跑（retry）或带返修说明的返工（rework）提案卡，需用户确认。",
          required=("nodeId", "mode"),
          nodeId={"type": "string", "minLength": 1, "maxLength": 256},
          mode={"type": "string", "enum": ["retry", "rework"]},
          note={"type": "string", "minLength": 1, "maxLength": 1200}),
    _tool("propose_episode_brief", "根据简短创意简报新建分集工作流的提案卡（不自动运行，需用户确认；若用户已上传剧本文本附件要编排当前画布，请用 propose_plan_changes 的 useUploadedScript=true）。",
          required=("format", "theme"),
          format={"type": "string", "minLength": 1, "maxLength": 64},
          theme={"type": "string", "minLength": 1, "maxLength": 200},
          style={"type": "string", "minLength": 1, "maxLength": 160},
          audience={"type": "string", "minLength": 1, "maxLength": 120},
          seconds={"type": "integer", "minimum": 10, "maximum": 600},
          sceneTarget={"type": "integer", "minimum": 1, "maximum": 40},
          shotTarget={"type": "integer", "minimum": 1, "maximum": 60},
          preproduction={"type": "boolean"}),
]

LEGACY_TOOLS = [
    _tool("write_prompt", "预览将写好的提示词存为指定节点的输入，用户确认后才应用。",
          required=("nodeId", "prompt"), nodeId=256, prompt=4000),
    _tool("replan",
          "提出画布变更提案：加/删节点、连线、修改节点参数或模型、调整计划。",
          required=("action",),
          action={"type": "string", "enum": ["add", "remove", "link", "unlink", "edit", "plan", "previs"]},
          artifact={"type": "string", "minLength": 1, "maxLength": 64},
          nodeId={"type": "string", "minLength": 1, "maxLength": 256},
          nodeIds={"type": "array", "maxItems": 20,
                   "items": {"type": "string", "minLength": 1, "maxLength": 256}},
          sourceId={"type": "string", "minLength": 1, "maxLength": 256},
          targetId={"type": "string", "minLength": 1, "maxLength": 256},
          shotCount={"type": "integer", "minimum": 1, "maximum": 60},
          count={"type": "integer", "minimum": 1, "maximum": 20},
          style={"type": "string", "minLength": 1, "maxLength": 160},
          pace={"type": "string", "enum": ["fast", "steady", "slow"]},
          products={"type": "array", "maxItems": 12,
                    "items": {"type": "string", "minLength": 1, "maxLength": 64}},
          prompt={"type": "string", "minLength": 1, "maxLength": 4000},
          model={"type": "string", "minLength": 1, "maxLength": 64},
          imageService={"type": "string", "minLength": 1, "maxLength": 64},
          videoModel={"type": "string", "minLength": 1, "maxLength": 64},
          voiceModel={"type": "string", "minLength": 1, "maxLength": 64},
          musicModel={"type": "string", "minLength": 1, "maxLength": 64},
          promptModel={"type": "string", "minLength": 1, "maxLength": 64},
          visionModel={"type": "string", "minLength": 1, "maxLength": 64},
          vision={"type": "string", "enum": ["true", "false"]},
          videoResolution={"type": "string", "minLength": 1, "maxLength": 16},
          temperature={"type": "string", "minLength": 1, "maxLength": 16},
          reasoningEffort={"type": "string", "enum": ["none", "low", "medium", "high", "max"]},
          maxTokens={"type": "string", "minLength": 1, "maxLength": 16},
          width={"type": "string", "minLength": 1, "maxLength": 16},
          height={"type": "string", "minLength": 1, "maxLength": 16},
          steps={"type": "string", "minLength": 1, "maxLength": 16},
          seed={"type": "string", "minLength": 1, "maxLength": 24},
          negativePrompt={"type": "string", "minLength": 1, "maxLength": 5000},
          inputMode={"type": "string", "enum": ["auto", "manual"]},
          seriesAssetId={"type": "string", "minLength": 1, "maxLength": 64},
          seriesRevision={"type": "string", "maxLength": 1200},
          revisionModel={"type": "string", "minLength": 1, "maxLength": 64},
          seriesReferenceIds={"type": "array", "maxItems": 8,
                              "items": {"type": "string", "minLength": 1, "maxLength": 64}},
          previsShotId={"type": "string", "minLength": 1, "maxLength": 100},
          previsPatch={"type": "string", "minLength": 2, "maxLength": 8000},
          timelineEdit={"type": "string", "minLength": 2, "maxLength": 12000}),
    _tool("dispatch", "提出运行或任务控制提案，用户确认后执行。",
          required=("action",),
          action={"type": "string", "enum": ["run", "pause", "resume", "cancel"]},
          nodeId={"type": "string", "minLength": 1, "maxLength": 256},
          runId={"type": "string", "minLength": 1, "maxLength": 64},
          scope={"type": "string", "enum": ["node", "downstream", "all"]}),
    _tool("rerun", "为指定节点提出重跑或返工提案，用户确认后执行。",
          required=("nodeId", "mode"),
          nodeId={"type": "string", "minLength": 1, "maxLength": 256},
          mode={"type": "string", "enum": ["retry", "rework"]},
          note={"type": "string", "minLength": 1, "maxLength": 1200}),
]

TOOLS = [*PRIMARY_TOOLS, *LEGACY_TOOLS]

#: 无副作用、可以同轮批量执行的只读工具。其余提案类工具每轮只生成一张确认卡。
READ_TOOLS = frozenset({"read_state", "read_plan", "read_artifact", "read_series_bible", "search_project"})

#: 用户口语里常见的产物别名（2026-12-06）。模型/用户说“加白模”时不一定带完整
#: 标题“白模预演”，这里补一层别名，避免解码失败退回“你想做什么”的澄清。
_PRODUCT_ALIASES = {
    "白模": "previs.layouts", "预演": "previs.layouts",
    "镜头表": "shot.list", "分镜表": "shot.list",
    "剧本草稿": "script.draft", "剧本审读": "script.planning", "终稿剧本": "script.final",
    "角色设定": "character.sheet", "角色参考图": "character.anchor_set",
    "场景设定": "scene.library", "场景参考图": "scene.image",
    "道具参考图": "prop.image", "镜头首帧": "shot.image",
    "镜头视频": "shot.video", "对白音轨": "shot.voice", "配乐": "shot.music",
    "成片": "episode.master", "封面": "cover.image", "灯光方案": "lighting.plan",
}


def messages_for_request(message: str, snapshot: dict, history: str, *, mode: str = "编排",
                         recent_turns: list[dict[str, str]] | None = None) -> list[dict]:
    expression = ("最终回复可先写一行 [[aora:状态]]，下一行写正常回复。按回复意图和已知任务结果选择一个表情，"
                  "普通说明用 idle，澄清用 curious，明确失败用 alerting，拒绝用 refusing，核验完成才用 celebrate。"
                  "工具调用不写表情标记。可用状态：" + " ".join(sorted(AORA_STATES)))
    turns = [
        {"role": turn["role"], "content": turn["content"]}
        for turn in (recent_turns or ())
        if isinstance(turn, dict) and turn.get("role") in {"user", "assistant"} and isinstance(turn.get("content"), str) and turn["content"].strip()
    ]
    return [
        {"role": "system", "content": SYSTEM_PROMPT + f"\n本轮模式：{mode}。只能使用本轮随请求提供的工具。\n" + expression},
        *turns,
        {"role": "user", "content": json.dumps({
            "用户需求": message, "项目快照": snapshot, "对话摘要": history,
        }, ensure_ascii=False)},
    ]


_PACE = {"紧凑": "fast", "稳健": "steady", "舒缓": "slow"}
_STATUS_QUERY = re.compile(r"状态|进度|失败原因|耗时|成本|费用|缓存|证据|产物|报告|审片|结论|验收|未验证|对比|A/B", re.I)
_PROGRESS_QUESTION = re.compile(r"^(?:(?:请)?(?:问一下|告诉我|想知道)\s*)?(?:(?:现在|目前|这集|本集)\s*)?"
                                r"(?:做到哪|做得怎么样|完成了哪|还有(?:什么|哪些|几个).{0,12}(?:没做|没完成|未完成)|"
                                r"(?:有哪些|哪些|有什么|有没有).{0,12}(?:已(?:经)?完成|未完成|没做完|还没做|待执行|失败|运行中))")


def _select(text: str, nodes: list[dict], selected: str | None, products: Mapping[str, dict]) -> dict | None:
    def squash(value: str) -> str:
        return re.sub(r"[\s·•.。:：]+", "", value).lower()
    compact = squash(text)
    direct = [node for node in nodes if node["id"] in text or squash(node["title"]) in compact]
    if direct:
        longest = max(len(node["id"]) if node["id"] in text else len(node["title"]) for node in direct)
        direct = [node for node in direct if (len(node["id"]) if node["id"] in text else len(node["title"])) == longest]
    if not direct:
        aliases = {artifact for artifact, product in products.items() if product["title"] in text or artifact in text}
        direct = [node for node in nodes if node["artifact"] in aliases]
    if len(direct) > 1:
        shot = re.search(r"第\s*(\d+)\s*镜|\b(\d+)\s*镜", text)
        if shot:
            direct = [node for node in direct if node["params"].get("shotNumber") == int(shot.group(1) or shot.group(2))]
        elif selected:
            direct = [node for node in direct if node["id"] == selected] or direct
        if len(direct) != 1:
            raise ValueError("画布里有多个同类节点，请选中一个节点或带上镜号。")
    return direct[0] if direct else next((node for node in nodes if node["id"] == selected), None)


_NODE_MENTION = re.compile(r"@([1-9][0-9]{0,3})(?![0-9])")
_MENTION_END = r'''(?=$|[\s,，。.;；:：!！?？、()（）→"”’])'''


def _mention_pattern(references: Mapping[str, str]) -> re.Pattern:
    names = sorted((alias for alias in references if not _NODE_MENTION.fullmatch("@" + alias)),
                   key=len, reverse=True)
    if not names:
        return _NODE_MENTION
    return re.compile(r"@(?:" + "|".join(map(re.escape, names)) + ")" + _MENTION_END + "|" + _NODE_MENTION.pattern)


def mentioned_nodes(text: str, references: Mapping[str, str]) -> set[str]:
    aliases = {match[0][1:] for match in _mention_pattern(references).finditer(text)}
    if missing := aliases - references.keys():
        raise ValueError("请在当前消息重新选择节点引用 " + "、".join("@" + alias for alias in sorted(missing)) + "。")
    return {references[alias] for alias in aliases}


def decide(message: str, nodes: list[dict], context: dict, catalog: Mapping[str, dict], *,
           references: Mapping[str, str] | None = None) -> dict:
    text = message.strip()
    references = references or {}
    used = {match[0][1:] for match in _NODE_MENTION.finditer(text)} | references.keys()
    available = (str(number) for number in range(1, 10000) if str(number) not in used)
    # Match complete names before parsing command punctuation (a title can contain a colon or arrow).
    encoded = {alias: next(available) for alias in references if not _NODE_MENTION.fullmatch("@" + alias)}
    bindings = {encoded.get(alias, alias): node_id for alias, node_id in references.items()}
    if encoded:
        text = _mention_pattern(references).sub(lambda match: "@" + encoded.get(match[0][1:], match[0][1:]), text)
    labels = {number: alias for alias, number in encoded.items()}

    def restore(value: str) -> str:
        return _NODE_MENTION.sub(lambda match: "@" + labels.get(match[1], match[1]), value) if labels else value

    if match := re.fullmatch(r"((?:@[1-9][0-9]{0,3}(?:\s+|$))+)(.*)", text, flags=re.S):
        prefix, rest = match.groups()
        head, separator, tail = rest.partition("：")
        if not separator:
            head, separator, tail = rest.partition(":")
        text = (head.strip() or "查看") + " " + prefix.strip() + separator + tail

    def select(selector: str, selected: str | None = None):
        explicit = mentioned_nodes(selector, bindings) if bindings else set()
        if len(explicit) > 1:
            raise ValueError("这项操作需要一个目标节点，请只引用一个节点，或分别发送。")
        if explicit:
            return next((node for node in nodes if node["id"] in explicit), None)
        fallback = next(iter(bindings.values())) if len(bindings) == 1 else None if bindings else selected
        return _select(selector, nodes, fallback, catalog)
    if text in (script_modes := {"自动判断剧本": "auto", "沿用原剧本": "direct",
                                  "只审读原剧本": "review", "审读后定稿": "revise"}):
        return {"op": "plan", "patch": {"scriptMode": script_modes[text]}}
    if match := re.match(r"^(?:重新)?(?:自动)?(?:按剧本)?(?:编排|生成计划)(?:[：:]|\s|$)\s*(.*)", text, re.S):
        script = restore(match.group(1))
        if not script and not context["request"].get("script", "").strip():
            raise ValueError("发来剧本即可编排。例如「编排：［场1］车站……」。")
        return {"op": "plan", "patch": {"script": script} if script else {}}
    strict_add = re.match(r"^(?:请)?(?:增加|添加|新增|新建)", text)
    requested_add = strict_add or re.match(r"^(?:请)?(?:加|来)", text) or re.search(r"(?:新增|添加|增加|补上|加上)", text)
    if requested_add:
        choices = [artifact for artifact, product in catalog.items() if product["title"] in text or artifact in text]
        choices += [artifact for alias, artifact in _PRODUCT_ALIASES.items() if alias in text]
        choices = list(dict.fromkeys(choices))
        if choices:
            return {"op": "add", "artifact": max(choices, key=lambda artifact: len(catalog[artifact]["title"]))}
        if strict_add:
            raise ValueError("请说出要添加的产物，例如「添加场景参考图」。")
    if re.match(r"^(?:这集)?(?:只做|只生成|产物改为)", text):
        products = [artifact for artifact, spec in catalog.items() if spec["title"] in text or artifact in text]
        if not products:
            raise ValueError("请列出本集要制作的产物。")
        return {"op": "plan", "patch": {"products": products}}
    # 2026-12-06：批量删产物/只留某阶段 —— 不要退化成“选一个节点”。
    if re.search(r"删除.{0,16}多余|去掉.{0,16}多余|清掉.{0,16}多余", text) or re.search(r"只留|只保留", text):
        only = re.search(r"(?:只留|只保留)(.+)$", text)
        desired = only.group(1) if only else ""
        keep = {"script.final", "script.planning", "character.sheet", "scene.library",
                "shot.list", "previs.layouts"}
        optional = {
            "成片": "episode.master", "场景参考图": "scene.image", "角色参考图": "character.anchor_set",
            "道具参考图": "prop.image", "镜头视频": "shot.video", "对白音轨": "shot.voice",
            "配乐": "shot.music", "镜头首帧": "shot.image", "封面": "cover.image",
            "灯光": "lighting.plan", "道具": "prop.image",
        }
        for alias, artifact in optional.items():
            if alias in desired:
                keep.add(artifact)
        return {"op": "plan", "patch": {"products": sorted(keep)}}
    if match := re.match(r"^(连接|断开)\s+(.+?)\s*(?:→|\s到\s|和)\s*(.+)$", text):
        source = select(match.group(2))
        destination = select(match.group(3))
        if not source or not destination or source == destination:
            raise ValueError("请给出两个不同的节点，例如「连接 终稿剧本 → 镜头表」。")
        return {"op": "link" if match.group(1) == "连接" else "unlink",
                "source": source["id"], "target": destination["id"]}
    if re.fullmatch(r"(?:现在|这是)?(?:什么情况|啥情况|怎么回事|咋回事|怎么了|发生什么了?)[?？]?", text):
        # 用户是在问“现在怎么了”，先回答状态，不要擅自提交运行/变更。
        return {"op": "inspect", "target": None}
    if re.fullmatch(r"[?？!！。.…]+", text):
        return {"op": "clarify",
                "reply": "你想让我现在做什么？可以直接说「全部运行」「继续运行白模」，或指定一个节点。"}
    if re.fullmatch(r"(?:请)?(?:全部|都|整条|整个|全流程)?(?:运行|跑|执行|渲染)(?:吧|啊|一下|起来|呗)?[!！。.]*", text):
        return {"op": "run", "target": None, "scope": "all"}
    if match := re.fullmatch(r"(?:请)?(暂停|继续|恢复|停止|取消运行)(?:任务|引擎)?", text):
        return {"op": {"暂停": "pause", "继续": "resume", "恢复": "resume", "停止": "cancel", "取消运行": "cancel"}[match[1]]}
    if _PROGRESS_QUESTION.search(text):
        return {"op": "inspect", "target": None}
    if re.match(r"^(?:请)?(?:A/B|对比)", text, re.I):
        node = select(text, context.get("selected"))
        return {"op": "compare", "target": node["id"] if node else None}
    if re.match(r"^(?:请)?(?:查看|查询|看看|列出|打开|显示)", text) or re.match(r"^(?:成本|进度|状态|验收|失败原因)[？?]?$", text):
        node = select(text, context.get("selected") if re.search(r"当前节点|选中节点", text) else None)
        return {"op": "inspect", "target": node["id"] if node else None}
    if not _NODE_MENTION.search(text) and re.search(r"(?:全图|整集|全流程|所有节点)", text) and re.search(r"运行|重跑|重试|执行|跑", text):
        return {"op": "retry" if re.search(r"重跑|重试", text) else "run", "scope": "all"}
    if match := re.fullmatch(r"(?:请)?(运行|执行|重跑|重试)\s+([a-z._]+:[A-Za-z0-9_-]+)\s*(下游)?[。]?", text):
        return {"op": "retry" if match[1] in {"重跑", "重试"} else "run",
                "target": match[2], "scope": "downstream" if match[3] else "node"}
    if match := re.match(r"^(?:请|帮我|麻烦)?\s*(?:重拍|重新拍)(?:一下)?\s*第\s*(\d+)\s*镜", text):
        header, _, note = re.sub("：", ":", text, count=1).partition(":")
        wanted = "previs.layouts" if re.search(r"白模|预演", header) else "shot.image" if "首帧" in header else "shot.video"
        candidates = [node for node in nodes if node["artifact"] == wanted and node["params"].get("shotNumber") == int(match[1])]
        if len(candidates) != 1:
            return {"op": "clarify", "reply": f"第 {match[1]} 镜没有唯一对应的{catalog[wanted]['title']}节点。请用 @ 指定要返工的节点。"}
        return {"op": "rework", "target": candidates[0]["id"], "scope": "downstream" if "下游" in header else "node",
                "note": restore(note).strip()}
    if match := re.fullmatch(r"(?:(?:改成|设为|调整为|控制在)\s*)?(\d+)\s*(?:个)?[。！]?", text):
        return {"op": "clarify", "reply": "这里的数字指镜头数，还是剧本场次？这两项会影响不同的节点。",
                "awaiting": {"kind": "count", "value": int(match[1])}}
    if re.match(r"^(?:(?:把场次|场次|改成|设为|调整为).{0,10})?\d+\s*场", text):
        return {"op": "clarify", "reply": "你想调整的是剧本场次。请说说要拆分、合并或删改哪几场，我会先安排编剧处理。"}
    if match := re.search(r"镜头(?:总数|数量|数)?\s*(?:调到|改成|改为|调整为|设为|控制在)\s*(\d+)", text):
        return {"op": "plan", "patch": {"shotCount": int(match[1])}}
    has_plan_update = re.search(r"(?:节奏|画风|风格).{0,8}(?:改|设|换|调|[：:])|(?:改|设|换|调整|使用|要|做).{0,9}(?:镜|节奏|画风|风格)", text)
    if has_plan_update and not re.search(r"提示词|重跑|运行|执行", text):
        patch: dict[str, Any] = {}
        if match := re.search(r"(\d+)\s*镜", text):
            patch["shotCount"] = int(match.group(1))
        if "节奏" in text:
            pace = next((value for name, value in _PACE.items() if name in text), None)
            if pace:
                patch["pace"] = pace
        if match := re.search(r"(?:画风|风格)\s*(?:改成|改为|换成|设为|[：:])\s*(.+)$", text, re.S):
            patch["style"] = restore(match.group(1)).strip()
        if patch:
            return {"op": "plan", "patch": patch}
    focus = re.split(r"[：:]", text, maxsplit=1)
    node = select(focus[0] if len(focus) > 1 else text, context.get("selected"))
    target = node["id"] if node else None
    if re.match(r"^(?:请)?(?:删除|移除)", text):
        return {"op": "remove", "target": target}
    if re.match(r"^(?:请|帮我|麻烦)?\s*(?:运行|执行|重跑|重试|重拍|重新拍|返工|打回)", text):
        if not target and "失败" in text:
            failed = context.get("failed", [])
            if len(failed) == 1:
                target = failed[0]
            else:
                raise ValueError("请选中要重跑的失败节点。")
        rework = bool(re.match(r"^(?:请|帮我|麻烦)?\s*(?:重拍|重新拍|返工|打回)", text))
        return {"op": "rework" if rework else
                "retry" if re.search(r"重跑|重试", text) else "run",
                "target": target, "scope": "downstream" if "下游" in focus[0] else "node",
                **({"note": restore(focus[1]).strip()} if len(focus) > 1 and rework else {})}
    if re.search(r"提示词|模型|参数|分辨率", focus[0]) and len(focus) > 1:
        header, value = focus[0], restore(focus[1]).strip()
        if "提示词" in header:
            if re.search(r"帮.{0,8}写|起草|优化|润色|改写", header):
                value = f"创作目标：{value}\n执行要求：沿用已确认的角色、场景、参考图分工和镜头约束。优先表现可见动作、构图及空间关系，避免改变原设定。"
            return {"op": "edit", "target": target, "patch": {"sourceText": value}}
        if "分辨率" in header:
            return {"op": "edit", "target": target, "patch": {"videoResolution": value}}
        if "参数" in header:
            try:
                patch = json.loads(value)
            except json.JSONDecodeError as exc:
                raise ValueError("参数请写成对象，例如「调整参数：{\"width\":1024,\"height\":768}」。") from exc
            return {"op": "edit", "target": target, "patch": patch}
        artifact = node["artifact"] if node else ""
        field = {"image": "imageService", "video": "videoModel", "speech": "voiceModel", "music": "musicModel"}.get(
            catalog.get(artifact, {}).get("engine"), "model")
        return {"op": "edit", "target": target, "patch": {field: None if value in {"默认", "本地规则"} else value}}
    if _STATUS_QUERY.search(text):
        found = select(text, context.get("selected") if re.search(r"当前节点|选中节点", text) else None)
        return {"op": "inspect", "target": found["id"] if found else None}
    if re.search(r"白模|预演", text):
        node = next((item for item in nodes if item["artifact"] == "previs.layouts"), None)
        if node and re.search(r"跑|运行|生成|出|来", text):
            return {"op": "run", "target": node["id"], "scope": "node"}
        if not node:
            return {"op": "clarify",
                    "reply": "当前画布没有白模预演节点，所以要出白模得先加一个。要我现在提交「新增白模预演节点」吗？",
                    "awaiting": {"kind": "direction"}}
    return {"op": "clarify"}


_FORMAT = r"公益广告(?:片)?|商业广告|品牌广告|广告片?|宣传片|纪录短片|纪录片|微电影|短片|短视频|预告片|音乐视频|MV|视频"
_CREATE = re.compile(r"^(?:请|能不能|可不可以|可以|你|我|想|要|帮我|给我|能帮我|麻烦|来)?[\s]*(?:想要?|需要|做|制作|拍摄?|策划|生成|创作|准备|来)", re.I)
_DURATION = re.compile(r"(\d+(?:\.\d+)?|[一二两三四五六七八九十]{1,3})\s*(秒钟?|分钟?|seconds?|secs?|s|minutes?|mins?)(?![A-Za-z])", re.I)
_REVISION = re.compile(r"^(?:请)?(?:主题|题材|议题|时长|画风|风格|受众|面向|适合|给|改成|改为|换成|只做|先做|先不|先别|不要|不做|就做|更)")
_PREPRODUCTION = re.compile(r"(?:先不|先别|暂不|不要|不)(?:用|去)?(?:生成|制作|做)?视频|(?:只|先)(?:做|出)(?:前期|分镜|白模|预演|镜头表)")
_COUNTS = {"shotTarget": re.compile(r"(\d+)\s*(?:个)?\s*镜(?:头)?"), "sceneTarget": re.compile(r"(\d+)\s*场(?:戏|次)?")}
_FIELDS = {"format", "theme", "style", "audience", "seconds", "preproduction", *_COUNTS}
_DIGITS = {key: number for number, key in enumerate("零一二三四五六七八九")} | {"两": 2}


def _duration(message: str) -> int | None:
    match = _DURATION.search(message)
    if not match:
        return None
    value, unit = match.groups()
    if "十" in value:
        tens, ones = value.split("十", 1)
        if (tens and tens not in _DIGITS) or (ones and ones not in _DIGITS):
            raise ValueError("时长格式不明确，请用秒数或分钟数。")
        number = _DIGITS.get(tens, 1) * 10 + _DIGITS.get(ones, 0)
    elif value in _DIGITS:
        number = _DIGITS[value]
    elif value[0].isascii():
        number = float(value)
    else:
        raise ValueError("时长格式不明确，请用秒数或分钟数。")
    seconds = number * (60 if unit.lower().startswith(("分", "min")) else 1)
    if not 1 <= seconds <= 600:
        raise ValueError("单集制作目标支持 1 秒至 10 分钟，可将更长的需求拆为多集。")
    return round(seconds)


def _aspect(message: str, name: str) -> str:
    match = re.search(rf"(?:{name})\s*(?:是|为|改成|改为|换成|设为|[：:])?\s*([^，。；！？\n]+)", message)
    return match.group(1).strip()[:160] if match else ""


def production_brief(message: str, previous: object, *, shot_limit: int) -> dict | None:
    """Extract the deliverable and carry the active brief into short refinements."""
    text = message.strip()
    if len(text) > 1200 or "\n" in text:
        return None
    count_limits = {"shotTarget": (2, shot_limit), "sceneTarget": (1, 8)}
    prior = isinstance(previous, dict) and not previous.keys() - _FIELDS and all(
        isinstance(previous.get(key), str) and len(previous[key]) <= 160 for key in ("format", "theme", "style", "audience")
    ) and type(previous.get("seconds")) is int and 1 <= previous["seconds"] <= 600 and type(previous.get("preproduction")) is bool and all(
        key not in previous or type(previous[key]) is int and low <= previous[key] <= high
        for key, (low, high) in count_limits.items()
    )
    if prior and not re.fullmatch(_FORMAT, previous["format"], re.I):
        prior = False
    kind = re.search(_FORMAT, text, re.I)
    is_new = bool(kind and re.search(r"(?:做|拍|制作|策划|生成|创作|准备|来).{0,36}" + _FORMAT, text, re.I)
                  and _CREATE.match(text))
    counts = {key: int(match[1]) for key, pattern in _COUNTS.items() if (match := pattern.search(text))}
    if not is_new and re.fullmatch(r"(?:(?:改成|设为|调整为|控制在)\s*)?\d+\s*(?:个)?[。！]?", text):
        return None
    short_theme = prior and not previous["theme"] and not previous["format"].startswith("公益") and len(text) <= 60 and not re.match(
        r"^(?:查看|查询|看看|列出|运行|执行|添加|增加|新建|生成计划|编排|重跑|重试|删除|移除|连接|断开|帮我|暂停|继续|对比)", text)
    if not is_new and not (prior and (_REVISION.match(text) or _DURATION.fullmatch(text) or counts or short_theme)):
        return None
    duration = _duration(text)
    brief = ({"format": kind.group().upper() if kind.group().lower() == "mv" else kind.group(),
              "theme": "", "style": "", "audience": "", "seconds": duration or 60, "preproduction": False}
             if is_new else dict(previous))
    theme = _aspect(text, "主题|题材|议题")
    if not theme and (match := re.search(r"关于\s*(.+?)(?:的\s*(?:" + _FORMAT + r")|[，。；]|$)", text, re.I)):
        theme = match.group(1).strip()[:160]
    if not theme and is_new and kind:
        topic = _DURATION.sub("", text[:kind.start()])
        for pattern in _COUNTS.values():
            topic = pattern.sub("", topic)
        topic = re.sub(r"^(?:请|我想|我要|能不能|帮我|给我|制作|拍摄?|做|策划|创作|一个|一部|一条|一支|个|部|条|支|请你|想要?)+", "",
                       topic)
        topic = topic.strip(" ：:，。 ").removeprefix("的").strip()
        if topic and len(topic) <= 40:
            theme = topic.removesuffix("的")
    if not theme and not is_new and (match := re.match(r"^(?:改成|改为|换成|就做)\s*(.+)$", text)) and not (duration or counts):
        theme = match.group(1).strip()[:160]
    style = _aspect(text, "画风|风格")
    audience = _aspect(text, "受众|面向")
    if not audience and (match := re.match(r"^(?:适合|给)\s*(.+?)(?:看)?[。！]?$", text)):
        audience = match.group(1).strip()[:160]
    if not style and not is_new and text.startswith("更"):
        style = text[:160]
    if short_theme and not (theme or style or audience or duration or counts or _PREPRODUCTION.search(text)):
        theme = text.rstrip("。！？")
    if theme:
        brief["theme"] = theme
    if style:
        brief["style"] = style
    if audience:
        brief["audience"] = audience
    if duration:
        brief["seconds"] = duration
    brief.update(counts)
    if _PREPRODUCTION.search(text):
        brief["preproduction"] = True
    return brief
