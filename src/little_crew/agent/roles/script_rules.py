"""6 个核心职位的**规则桩**实现 —— 把协作链路跑通。

为什么先做桩，不直接接 LLM
-------------------------
| 理由 | 说明 |
|---|---|
| **可测试** | 桩是确定性的，测试可断言具体分数与裁定；LLM 输出不可复现 |
| **可复现** | 同一输入必然同一输出 —— 与平台的哈希/缓存体系同构 |
| **不被 API 阻塞** | 协作机制的验证不应依赖 API key 与配额 |
| **契约先行** | 先把 `impl(*, envelope, runtime)` 的契约跑实，接真模型时只换实现 |

**桩不是玩具**：它实现的是**真实的规则**（时长上限、镜头切分、
结构完整性、跨场一致性），只是判定逻辑用确定性规则而非语义理解。
因此它能真实地暴露"协作机制是否工作"。

⚠️ **桩的产出与 LLM 的产出走同一条消息通道** ——
接口一致，所以 R11 接真模型时**编排器一行都不用改**。

实现契约
--------
由 ``LayerRuntime.call_agent`` 决定::

    def impl(*, envelope: CallEnvelope, runtime: LayerRuntime) -> CallResult

入参在 ``envelope.payload``，**不是** ``payload=`` 关键字。
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Mapping, Sequence

from little_crew.agent.scene_design import group_beats, local_framing, plan_scenes
from little_crew.agent.production_fit import script_size
from little_crew.agent.shot_direction import (PROP_DECLARATION, blocking_action, blocking_camera,
                                              blocking_framing, declared_props, default_angle, prop_refs_in_description)
from little_crew.ir.visual_language import lens_for_size

from little_crew.agent.messages import (
    MAX_SHOT_SECONDS,
    MIN_SHOT_SECONDS,
    COMPLETENESS_PENALTY_PER_SCENE,
    Dimension,
    IssueLocation,
    QcScore,
    RepairHint,
    ReviewFeedback,
    ReviewIssue,
    ScriptDraft,
    Severity,
    Shot,
    ShotList,
    Verdict,
)
from little_crew.agent.protocol import CallEnvelope, CallResult, LayerRuntime
from little_crew.agent.scene_intent import adaptation, scene_mode

__all__ = [
    "ScreenwriterRules",
    "DramaturgeRules",
    "StoryEditorRules",
    "StoryboardArtistRules",
    "ReviewBoardRules",
]


D = Dimension


# ==========================================================================
# 共用工具
# ==========================================================================

#: 场景切分的标记（桩用结构化输入；真模型会做语义切分）
_SCENE_MARK = re.compile(r"^\s*(?:#{1,3}\s*)?\[?(?:场|SC)[-\s]?(\d+)\]?[:：]?\s*(.*)$")

#: 各结构元素的检出模式。
#:
#: **隐性表达也要认**：早期版本只匹配"但/却/然而"，把
#: 「她甩开了」「没有回头」「他拒绝」这类**动作层面的冲突**全漏了 ——
#: 而戏剧冲突恰恰大多写在动作里，不在连词里。
#: 规则太窄的后果是"审查意见与文本实际质量不符"，比不检查更糟。
_STRUCTURE_PATTERNS: Mapping[str, str] = {
    "conflict": (
        r"但|却|然而|阻止|拒绝|争|冲突|抵抗"
        r"|甩开|推开|挣开|挣脱"
        r"|没有(?:回头|停|接|答|理|让)|不肯|不愿|不肯|偏不"
        r"|抓住|拽住|拦住|挡住"
        r"|沉默|僵|对峙|别过脸"
    ),
    "cost": (
        r"代价|失去|牺牲|付出|放弃|毁了"
        r"|再也|永远不|回不去|来不及"
        r"|消失了|没了|碎了|断了|化开"
        r"|很难看|苦笑|咬(?:牙|唇)"
    ),
    "turn": (
        r"转身|忽然|突然|没想到|原来|竟然|反而|终于|这时|那一刻"
    ),
}

#: 结构必需元素：(键, 中文名, 缺失时的说明)
_STRUCTURE_RULES: tuple[tuple[str, str, str], ...] = (
    ("conflict", "冲突", "本场缺少明确的冲突或阻力"),
    ("cost", "代价", "本场冲突解决没有付出代价"),
    ("turn", "转折", "本场没有转折，情绪是平的"),
)


def _digest(*parts: Any) -> str:
    """确定性的短 id。**不含时间戳** —— 同输入必然同 id，便于比对与缓存。"""
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:10]


def _parse_scenes(source: str, episode_id: str) -> tuple[dict[str, Any], ...]:
    """把结构化剧本文本切成场次。

    桩的切分规则是确定性的：匹配 ``[场N]`` / ``SC-N`` 或 ``# N`` 标题行。
    段落正文归入最近一个场次。**没有标记时整段视为一场** ——
    这样即便输入是散文，也能产出可审查的结构。
    """
    scenes: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    body: list[str] = []

    def flush() -> None:
        if current is not None:
            current["text"] = "\n".join(body).strip()
            scenes.append(current)

    from little_crew.agent.manuscript import TIMED_SECTION, LOCATION_SECTION
    for raw in source.splitlines():
        m = _SCENE_MARK.match(raw) or TIMED_SECTION.match(raw) or LOCATION_SECTION.match(raw)
        if m:
            flush()
            idx = int(m.group(1))
            current = {
                "id": f"SC-{episode_id}-{idx:03d}",
                "heading": (m.group(2) or "").strip(),
                "index": idx,
            }
            # Keep a title / author preface once, without creating a phantom scene.
            if scenes:
                body = []
        else:
            body.append(raw)
    flush()

    if not scenes:
        scenes.append({"id": f"SC-{episode_id}-001", "heading": "开场",
                       "index": 1, "text": source.strip()})
    return tuple(scenes)


def _flaws_of(scene: Mapping[str, Any]) -> list[str]:
    """检出一场戏缺哪些结构元素。**纯规则，确定性。**"""
    if scene_mode(scene) not in ("", "drama"):
        return []
    blob = f"{scene.get('heading', '')}\n{scene.get('text', '')}"
    return [key for key, _, _ in _STRUCTURE_RULES
            if not re.search(_STRUCTURE_PATTERNS[key], blob)]


_NON_CHARACTER_LABELS: frozenset[str] = frozenset({
    "旁白", "画外音", "字幕", "场景", "场次", "时间", "地点", "环境", "氛围",
    "画面", "镜头", "景别", "运镜", "动作", "台词", "对白", "音效", "声音",
    "配乐", "音乐", "道具", "服装", "造型", "灯光", "色调", "画风", "风格",
    "主题", "题材", "受众", "简介", "梗概", "摘要", "备注", "说明", "提示",
    "注意", "要求", "目标", "节奏", "标题", "剧名", "集名", "分集", "人物",
    "角色", "出场人物", "出场角色", "主要人物", "主要角色", "演员", "主演",
    "开场", "结尾", "片尾", "过场", "转场", "特效", "特写", "全景", "中景",
    "近景", "远景", "背景", "设定", "制作简报", "编剧", "分镜", "总结",
    "OS", "VO", "BGM", "SFX", "INT", "EXT",
})
_NON_CHARACTER_SUFFIXES = ("简报", "要求", "目标", "说明", "设定", "背景", "备注", "提示", "阶段", "流程", "参数", "简介", "摘要")
_PRONOUN_STOPWORDS: frozenset[str] = frozenset({"他", "她", "它", "我", "你", "您", "他们", "她们", "它们", "我们", "你们", "大家", "众人"})
_ACTION_SUBSTRINGS = (
    "低头", "抬头", "转身", "摇头", "点头", "皱眉", "叹气", "沉默", "轻声", "小声", "大声",
    "突然", "忽然", "一边", "正在", "手里", "脸上", "眼中", "心里", "伸手", "抬手", "手机",
    "屏幕", "门口", "窗外", "冷笑", "苦笑", "微笑", "笑道", "说道", "问道", "喊道", "答道",
    "回道", "看着", "盯着", "望着", "走进", "走出", "站起", "坐下", "拿起", "放下", "推开", "拉开",
)
_ACTION_SUFFIX_CHARS = frozenset("看说问笑哭走站坐跑拿放低抬转摇点皱叹轻小大冷淡微突忽盯望回伸推拉打开关手脸眼心头身脚嘴眉气着了")


_SHOT_LABEL = re.compile(
    r"(?:(?:镜头?|分镜|场次?|图)\s*[-_#]?|第)\s*[0-9零〇一二两三四五六七八九十百]+\s*(?:镜头?|场|幕)?"
    r"(?:[（(][\d\s.秒分:：—–~-]+[）)])?"
)
_AUDIO_LABEL = re.compile(r"(?:(?:站台|车站|机场|列车|车厢|校园|系统|背景)?广播(?:声|音)?|旁白|画外音|音效|配乐)")


def nonvisual_label(name: str) -> bool:
    """Exclude exact cue labels from casting without matching people like 广播员 or 镜一郎."""
    return bool(_SHOT_LABEL.fullmatch(name.strip()) or _AUDIO_LABEL.fullmatch(name.strip()))


def _is_valid_character_name(name: str, *, explicit: bool = False) -> bool:
    cleaned = name.strip()
    if not cleaned or cleaned.isdigit() or _SHOT_LABEL.fullmatch(cleaned):
        return False
    if explicit:
        return len(cleaned) <= 20
    if _AUDIO_LABEL.fullmatch(cleaned) or cleaned in _NON_CHARACTER_LABELS or cleaned.upper() in _NON_CHARACTER_LABELS:
        return False
    if re.match(r"^(?:第\d+|场\d+|镜\d+|图\d+|SC[-_]?\d+|SH[-_])", cleaned, re.I):
        return False
    if cleaned in _PRONOUN_STOPWORDS:
        return False
    if any(cleaned.endswith(suffix) for suffix in _NON_CHARACTER_SUFFIXES):
        return False
    if any(sub in cleaned for sub in _ACTION_SUBSTRINGS):
        return False
    max_len = 4 if re.fullmatch(r"[\u4e00-\u9fff]+", cleaned) else 8
    return 2 <= len(cleaned) <= max_len and not re.search(r"[\s，。！？；：、/\\]", cleaned)


def extract_characters(text: str, *, heading: str = "") -> tuple[str, ...]:
    """从剧本文本中提取人物名（兼容 @角色名、CHAR-xxxx、角色清单行与带/不带引号对白）。"""
    blob = f"{text}\n{heading}" if heading else text
    seen: dict[str, bool] = {}

    def record(candidate: str, *, explicit: bool) -> None:
        cleaned = candidate.strip()
        if _is_valid_character_name(cleaned, explicit=explicit):
            seen[cleaned] = seen.get(cleaned, False) or explicit

    for name in re.findall(r"@([\w\u4e00-\u9fff]{1,12})", blob):
        record(name, explicit=True)
    for cid in re.findall(r"\b(CHAR-\d{4})\b", blob):
        record(cid, explicit=True)
    for raw_list in re.findall(
        r"(?m)^\s*(?:人物|角色|出场人物|出场角色|主要人物|主要角色|演员|主演)[：:]\s*(.+)$",
        text,
    ):
        for part in re.split(r"[、，,；;/]+", raw_list):
            candidate = re.sub(r"[（(][^）)]*[）)]", "", part).strip()
            candidate = re.split(r"[:：\-—]", candidate, maxsplit=1)[0].strip()
            record(candidate, explicit=False)
    for name in re.findall(
        r'(?m)^\s*([\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9·]{0,11})(?:\s*[（(][^）)\n]{1,20}[）)])?\s*[：:]\s*[「“"]',
        text,
    ):
        record(name, explicit=False)
    for name in re.findall(
        r"(?m)^\s*([\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9·]{0,6})(?:\s*[（(][^）)\n]{1,16}[）)])?\s*[：:]\s*(?=[^\s：:/])",
        text,
    ):
        record(name, explicit=False)
    clean_prefixes = [item for item in seen if len(item) >= 2]
    filtered = [
        item for item, is_explicit in seen.items()
        if is_explicit or not any(
            len(item) > len(prefix) and item.startswith(prefix)
            and any(ch in _ACTION_SUFFIX_CHARS for ch in item[len(prefix):])
            for prefix in clean_prefixes
        )
    ]
    return tuple(filtered)


def _characters_of(scene: Mapping[str, Any]) -> tuple[str, ...]:
    """从场次结构或文本里抽出角色名（过滤旁白/字幕等非人物标签）。"""
    seen: dict[str, None] = {}
    declared = scene.get("characters")
    if isinstance(declared, (list, tuple)):
        for raw in declared:
            name = str(raw).strip()
            if _is_valid_character_name(name, explicit=True):
                seen.setdefault(name, None)
    for name in extract_characters(str(scene.get("text", "")), heading=str(scene.get("heading", ""))):
        seen.setdefault(name, None)
    return tuple(seen)


# ==========================================================================
# 1) 编剧
# ==========================================================================

#: 修订时插入的"补丁句"—— 让规则可检出的结构元素真正出现在文本里。
#:
#: ⚠️ 桩**必须真的改文本**。早期版本每轮重新生成同样的内容，
#: 于是三轮结果完全一致（68.1 分、同样 2 条意见），
#: 表面上"跑了三轮返工"，实际**返工闭环是假的**。
#: 这正是桩最容易骗过自己的地方。
_PATCH_SENTENCE: Mapping[str, str] = {
    "conflict": "她甩开他的手，别过脸去，没有回答。",
    "cost": "代价是她再也回不到从前那种笃定里了。",
    "turn": "忽然，她转身走进雨里，反而笑了一下。",
}


class ScreenwriterRules:
    """编剧（规则桩）。

    **两个关键行为**（缺一不可）：

    1. **首稿故意留结构缺陷** —— 否则验证的是"流程能跑"，
       而不是"协作机制有效"
    2. **按返工指令针对性修订** —— 否则三轮结果完全相同，
       "返工闭环"只是走过场

    第 2 条尤其重要：一个不真正响应反馈的实现，会让整套协作机制
    看起来正常运转，却什么都没改变。**这是桩最会骗人的地方。**
    """

    def __init__(self, *, introduce_flaw: bool = True) -> None:
        self.introduce_flaw = introduce_flaw
        self.calls = 0
        #: 记录每轮收到的返工指令（测试与演示用）
        self.received_critiques: list[Mapping[str, Any]] = []
        #: 记录每轮实际修补了哪些结构元素
        self.patched: list[tuple[str, ...]] = []

    def __call__(self, *, envelope: CallEnvelope, runtime: LayerRuntime) -> CallResult:
        self.calls += 1
        p = dict(envelope.payload or {})
        source = str(p.get("source.novel", "") or "")
        episode_id = str(p.get("episodeId", "E001"))

        critique = p.get("script.critique")
        if isinstance(critique, Mapping):
            self.received_critiques.append(critique)

        scenes = [dict(s) for s in _parse_scenes(source, episode_id)]
        previous = p.get("script.draft")
        rows = previous.get("scenes") if isinstance(previous, Mapping) else getattr(previous, "scenes", None)
        if rows and len(rows) == len(scenes):
            for row, old in zip(scenes, rows):
                if isinstance(old, Mapping) and row["text"] == str(old.get("text", "")).strip():
                    row.update(adaptation(old))
        if self.introduce_flaw:
            for row in scenes:
                row.setdefault("sceneMode", "drama")

        # 先按返工指令修订 —— 修补要作用在**未注入缺陷**的文本上，
        # 否则"修好的"和"注入坏的"会互相覆盖，结果不可预测。
        done = self._apply_critique(scenes, critique)
        self.patched.append(done)

        # 缺陷**持续到被修补为止**。
        #
        # ⚠️ 这里曾有一个导致"假闭环"的设计错误：早期版本只在**首轮**注入缺陷，
        # 次轮直接重新解析原始素材 —— 于是缺陷"自己好了"，
        # 编剧根本没用到审查意见，`patched` 永远是空的。
        # 表面上看是"两轮返工后通过"，实际什么都没改。
        #
        # 正确做法：只要该元素**还没被修补**，就持续缺失 ——
        # 这样"修订后通过"才有因果意义。
        if self.introduce_flaw and "turn" not in done and scenes and scene_mode(scenes[-1]) == "drama":
            last = scenes[-1]
            if "turn" not in _flaws_of(last):
                last["text"] = _inject_flaw(str(last.get("text", "")))
                last["_injectedFlaw"] = "missing_turn"

        draft = ScriptDraft(
            frm="screenwriter", to="dramaturge", stage="script",
            episode_id=episode_id,
            title=str(p.get("title", "未命名")),
            scenes=tuple(scenes),
            revision=self.calls,
            estimated_seconds=script_size(scenes)["estimatedSec"],
            note=("首稿" if self.calls == 1
                  else f"第 {self.calls} 稿（修补：{'、'.join(done) or '无'}）"),
        )
        return CallResult.success({"script.draft": draft})

    # ---- 修订 ----------------------------------------------------------

    def _apply_critique(self, scenes: list[dict[str, Any]],
                        critique: Mapping[str, Any] | None) -> tuple[str, ...]:
        """把审查意见翻译成实际的文本修补。返回本轮修补的结构元素。

        **修补依据是「审查意见指向哪个场次」，不是「当前文本缺什么」。**

        ⚠️ 这里曾有一个导致"假闭环"的判据错误：早期版本遍历场次、
        只修补**当前缺该元素**的场次。但次轮拿到的是**重新解析的干净素材**
        （缺陷是上轮注入的，素材本身没有），于是匹配不到任何场次，
        `applied` 恒为空 —— 表现为"返工指令收到了、但什么都没改"。

        正确的做法是用审查意见自带的**结构化定位**（``location.scene``）
        找到目标场次，把意见里的问题当作"这里需要补什么"来处理。
        """
        if not isinstance(critique, Mapping):
            return ()

        #: 场次 id -> 该场次需要补的结构元素
        need: dict[str, set[str]] = {}
        #: 无定位时的兜底目标（最后一场）
        fallback: set[str] = set()
        #: 场次 id -> 该场次要**删掉**的俗套表达（文风审查的意见）
        avoid: dict[str, set[str]] = {}
        #: 没有定位的俗套表达：全场次都要删
        avoid_all: set[str] = set()

        def _label_to_key(text: str) -> str | None:
            for key, label, _ in _STRUCTURE_RULES:
                if f"「{label}」" in text or label in text:
                    return key
            return None

        for iss in critique.get("issues", ()) or ():
            if not isinstance(iss, Mapping):
                continue
            key = _label_to_key(str(iss.get("problem", "")))
            if key is None:
                continue
            sid = str((iss.get("location") or {}).get("scene", ""))
            if sid:
                need.setdefault(sid, set()).add(key)
            else:
                fallback.add(key)

        for h in critique.get("repairHints", ()) or ():
            if not isinstance(h, Mapping):
                continue
            args = h.get("args") or {}
            # ---- 形态一：结构类（剧本顾问）{"purpose": 标签, "after": 场次} ----
            key = _label_to_key(str(args.get("purpose", "")))
            if key is not None:
                after = str(args.get("after", ""))
                if after:
                    need.setdefault(after, set()).add(key)
                else:
                    fallback.add(key)
                continue

            # ---- 形态二：文风类（文学策划）{"scene": 场次, "avoid": 俗套表达} ----
            #
            # ⚠️ 这一支是补的（2026-10-23 审计 M-2）：生产方写的是
            # `scene`/`avoid`，而消费方只读 `purpose`/`after` **和**
            # 只在 `problem` 里找三个结构标签 —— 于是文风审查的每一条意见
            # 都**同时**在 issues 与 repairHints 两处落空，
            # 被**静默丢弃**：编剧收到"有意见"，但一个字都没改。
            #
            # 文风意见的修补是**确定性的**：删掉俗套表达。
            # 删得掉就说明真的改了（哈希会变）；删不掉就别假装改过。
            phrase = str(args.get("avoid", "")).strip()
            if not phrase:
                continue
            sid2 = str(args.get("scene", "")).strip()
            if sid2:
                avoid.setdefault(sid2, set()).add(phrase)
            else:
                avoid_all.add(phrase)

        if not need and not fallback and not avoid and not avoid_all:
            return ()

        # 无定位的意见应用到**最后一场**（结构性缺陷通常收束在结尾）
        if fallback and scenes:
            need.setdefault(str(scenes[-1].get("id", "")), set()).update(fallback)

        applied: set[str] = set()
        for sc in scenes:
            sid = str(sc.get("id", ""))
            body = str(sc.get("text", ""))
            for key in sorted(need.get(sid) or ()):
                if scene_mode(sc) != "drama":
                    continue
                sentence = _PATCH_SENTENCE[key]
                if sentence in body:          # 幂等：已补过就不重复
                    continue
                body = body + "\n" + sentence
                applied.add(key)
            # ---- 文风：删俗套表达（确定性的、可验证的改动）----
            for phrase in sorted((avoid.get(sid) or set()) | avoid_all):
                if phrase and phrase in body:
                    body = body.replace(phrase, "")
                    applied.add(f"avoid:{phrase}")
            sc["text"] = body
            if applied:
                sc.setdefault("_patched", [])       # type: ignore[union-attr]
        return tuple(sorted(applied))


def _inject_flaw(text: str) -> str:
    """把一个**规则可检出**的缺陷注入文本：抹掉所有"转折"信号。

    只删转折，保留冲突与代价 —— 这样修复是"补一句转折"，
    而不是"重写整场"，能更清楚地展示闭环的每一步。
    """
    for pat in ("转身", "忽然", "突然", "没想到", "原来", "竟然", "反而",
                "终于", "这时", "那一刻"):
        text = text.replace(pat, "")
    return text


# ==========================================================================
# 2) 剧本顾问（看戏剧结构）
# ==========================================================================

class DramaturgeRules:
    """剧本顾问（规则桩）。**只审别人的稿**，关注戏剧结构。"""

    def __call__(self, *, envelope: CallEnvelope, runtime: LayerRuntime) -> CallResult:
        p = dict(envelope.payload or {})
        draft = p.get("script.draft")
        if isinstance(draft, Mapping):
            draft = _draft_from(draft)
        if not isinstance(draft, ScriptDraft):
            return CallResult.fail("F-INPUT", "剧本顾问未收到 ScriptDraft")

        issues: list[ReviewIssue] = []
        hints: list[RepairHint] = []
        missing_total = 0

        for sc in draft.scenes:
            sid = str(sc.get("id") or sc.get("scene_id") or "")
            # A location-only synopsis still needs a filmable beat. Leave an
            # authored empty shot or a quiet observation alone.
            body = str(sc.get("text") or "").strip()
            if not sc.get("dialogue") and (not body or (
                    not scene_mode(sc) and not sc.get("characters")
                    and re.fullmatch(r"(?:故事|剧情|本片|本集|场景)(?:发生在|设定在|位于|设为)[^，。！？；、,.!?\n]+[。.]?", body))):
                issues.append(ReviewIssue(
                    severity=Severity.MAJOR, dimension=D.COMPLETENESS, location=IssueLocation(scene=sid),
                    problem=f"{sid} 尚未交代镜头中可见的内容",
                    suggestion="按原文补一个能看见的动作或环境细节，空镜也可。"))
                hints.append(RepairHint(graph_id=f"G-{draft.episode_id}", op="adjust_prompt",
                                        args={"scene": sid, "kind": "visibleBeat"},
                                        from_issue=f"issue_{len(issues):03d}"))
                missing_total += 1
                continue
            # The offline parser cannot infer genre from prose. Only apply the
            # dramatic structure checklist to scenes designated as drama.
            flaws = _flaws_of(sc) if scene_mode(sc) == "drama" else []
            missing_total += len(flaws)
            for key in flaws:
                label = dict((k, l) for k, l, _ in _STRUCTURE_RULES)[key]
                msg = dict((k, m) for k, _, m in _STRUCTURE_RULES)[key]
                issues.append(ReviewIssue(
                    # ⚠️ **`BLOCKER`，不是 `MAJOR`**（2026-10-16 口径）。
                    #
                    # 只有 `BLOCKER` 阻断流程（见
                    # `orchestrator.BLOCKING_SEVERITY`）。而"缺冲突/代价/转折"
                    # 是**该修的缺陷** —— 编剧首稿故意留它，剧评人抓出来，
                    # 返工修好，那是**设计的闭环**。
                    # 定成不阻断会让第 1 轮就放行，闭环形同虚设。
                    #
                    # 判据是**"该修 vs 可以更好"**，不是"确定性 vs 语义"。
                    #
                    # ⚠️ 2026-10-17 修正：`BLOCKER` -> `MAJOR`。
                    # 结构缺陷是**质量问题**，该由阈值裁决；`BLOCKER` 留给
                    # **客观违规**（分辨率/时长/合规）。详见 `crew_llm.py`
                    # 同一处的说明 —— 定成 `BLOCKER` 会让阈值变成死代码。
                    severity=Severity.MAJOR,
                    dimension=D.COMPLETENESS,
                    location=IssueLocation(scene=sid),
                    problem=f"{sid} 缺少「{label}」：{msg}",
                    suggestion=f"在 {sid} 补一个体现「{label}」的镜头或段落",
                ))
                hints.append(RepairHint(
                    graph_id=f"G-{draft.episode_id}",
                    op="insert_shot",
                    args={"after": sid, "purpose": label},
                    from_issue=f"issue_{len(issues):03d}",
                ))

        # 评分：结构性不完整的**场次占比**决定完整性
        #
        # ⚠️ 2026-10-17 改口径：**按场次计**，不按"缺陷项数"计。
        #
        # 旧公式 `100 - 100*缺陷数/(场次×3)`：一场缺 1 项只影响 1/3，
        # 于是"2 场里有 1 场缺转折"仍有 94.4 分，加权后总分 **88.6** ——
        # 高于通过线 80，**第 1 轮就放行，返工闭环形同虚设**（实测）。
        #
        # 新公式 `100 × (1 - 有缺陷的场次数/总场次)`：
        # **一场缺转折就是一场不完整**，该扣掉该场的全部分数。
        #
        # 这个口径与"完整性"这个词也更一致：一场戏缺了转折，
        # 不是因为"缺了三分之一项"，而是**这场不成立**。
        n = max(len(draft.scenes), 1)
        # **按场次的绝对惩罚**（2026-10-17 改）：
        # 不再用"缺陷场次/总场次"那个比例 —— 它让 2 场剧本的单个缺陷
        # 被罚 50%，而 8 场只罚 12.5%，且短剧本会撞到 0 的地板。
        # 详见 `messages.COMPLETENESS_PENALTY_PER_SCENE` 的说明。
        bad_scenes = len({i.location.scene for i in issues})
        completeness = max(
            0.0, 100.0 - COMPLETENESS_PENALTY_PER_SCENE * bad_scenes)
        # 一致性：跨场角色是否连贯（此处按"每场是否交代了人物"粗判）
        no_char = sum(1 for sc in draft.scenes if not _characters_of(sc))
        consistency = max(0.0, 100.0 - 40.0 * no_char / n)

        verdict = (Verdict.PASS if not issues
                   else Verdict.REVISE)
        fb = ReviewFeedback(
            frm="dramaturge", to="screenwriter", stage="gate",
            verdict=verdict,
            score=QcScore(dimensions={
                D.COMPLETENESS: round(completeness, 1),
                D.CONSISTENCY: round(consistency, 1),
                D.QUALITY: round(min(95.0, 70.0 + 20.0 * (1 - missing_total / (n * 3))), 1),
                D.FEASIBILITY: 88.0,
                D.COMPLIANCE: 92.0,
            }, phase="draft"),
            issues=tuple(issues),
            repair_hints=tuple(hints),
            round_no=int(draft.revision),
        )
        return CallResult.success({"script.critique": fb})


def _draft_from(d: Mapping[str, Any]) -> ScriptDraft:
    """从字典还原 ScriptDraft（黑板可能存过序列化形式）。"""
    return ScriptDraft(
        frm=str(d.get("from", "screenwriter")), to=str(d.get("to", "*")),
        episode_id=str(d.get("episodeId", "")),
        title=str(d.get("title", "")),
        scenes=tuple(d.get("scenes", ())),
        revision=int(d.get("revision", 1)),
        estimated_seconds=float(d.get("estimatedSeconds", 0.0)),
    )


# ==========================================================================
# 3) 文学策划（看风格与一致性）
# ==========================================================================

class StoryEditorRules:
    """文学策划（规则桩）。**只审别人的稿**，关注风格与用词纪律。"""

    #: 风格纪律：避免的俗套表达
    CLICHES = ("不禁", "缓缓地", "深深地", "默默地", "微微一")

    def __call__(self, *, envelope: CallEnvelope, runtime: LayerRuntime) -> CallResult:
        p = dict(envelope.payload or {})
        draft = p.get("script.draft")
        if isinstance(draft, Mapping):
            draft = _draft_from(draft)
        if not isinstance(draft, ScriptDraft):
            return CallResult.fail("F-INPUT", "文学策划未收到 ScriptDraft")

        issues: list[ReviewIssue] = []
        cliche_hits = 0
        for sc in draft.scenes:
            sid = str(sc.get("id", ""))
            text = str(sc.get("text", ""))
            for c in self.CLICHES:
                if c in text:
                    cliche_hits += 1
                    issues.append(ReviewIssue(
                        severity=Severity.MINOR,
                        dimension=D.QUALITY,
                        location=IssueLocation(scene=sid),
                        problem=f"{sid} 用了俗套表达「{c}」",
                        suggestion=f"把「{c}」换成具体的动作或细节",
                    ))

        n = max(len(draft.scenes), 1)
        quality = max(0.0, 100.0 - 12.0 * cliche_hits)
        # 一致性：场次 id 是否规范
        bad_ids = sum(1 for sc in draft.scenes
                      if not re.match(r"^SC-[\w]+-\d{3}$", str(sc.get("id", ""))))
        consistency = max(0.0, 100.0 - 50.0 * bad_ids / n)

        fb = ReviewFeedback(
            frm="story_editor", to="screenwriter", stage="gate",
            verdict=(Verdict.PASS if not issues else Verdict.REVISE),
            score=QcScore(dimensions={
                D.QUALITY: round(quality, 1),
                D.CONSISTENCY: round(consistency, 1),
                D.COMPLETENESS: 86.0,
                D.FEASIBILITY: 90.0,
                D.COMPLIANCE: 94.0,
            }, phase="draft"),
            issues=tuple(issues),
            repair_hints=tuple(
                RepairHint(graph_id=f"G-{draft.episode_id}", op="adjust_prompt",
                           args={"scene": str(i.location.scene),
                                 "avoid": i.problem.split("「")[-1].rstrip("」")},
                           from_issue=f"issue_{k:03d}")
                for k, i in enumerate(issues, 1)),
            round_no=int(draft.revision),
        )
        return CallResult.success({"style.guard": fb})


# ==========================================================================
# 4) 分镜师
# ==========================================================================

class StoryboardArtistRules:
    """本地分镜，先看本场的角色和动作，保留作者指定的镜头。"""

    def __call__(self, *, envelope: CallEnvelope, runtime: LayerRuntime) -> CallResult:
        p = dict(envelope.payload or {})
        draft = p.get("script.final") or p.get("script.draft")
        if isinstance(draft, Mapping):
            draft = _draft_from(draft)
        if not isinstance(draft, ScriptDraft):
            return CallResult.fail("F-INPUT", "分镜师未收到定稿剧本")

        shots: list[Shot] = []
        budgets = {row["sceneId"]: row for row in (p.get("episode.plan") or {}).get("scenes", []) if row.get("sceneId")}
        counts = p.get("workflow.shotCounts") or {}
        scenes = [dict(sc, id=sc.get("scene_id") or sc.get("id") or "SC-000-000", characters=_characters_of(sc))
                  for sc in draft.scenes]
        designs = plan_scenes(scenes, budgets, counts)
        for sc in scenes:
            sid = str(sc["id"])
            text = str(sc.get("text", "")).strip()
            chars = sc["characters"]
            storyboard_driven = p.get("workflow.storyboardDriven") is True
            scene_props = []
            if storyboard_driven:
                scene_props = declared_props(text)
                text = re.sub(PROP_DECLARATION, "", text).strip()
            # 固定画布可只给一镜。没有固定配额时沿用原来的切句与镜数规则。
            sentences = [s for s in re.split(r"[。！？!?]\s*", text) if s.strip()]
            requested = counts.get(sid)
            if storyboard_driven:
                sentences = [sentence for sentence in sentences if re.search(r"\w", sentence)]
            natural_count = len(sentences) if storyboard_driven else min(len(sentences), 4)
            k = requested if type(requested) is int and 1 <= requested <= 32 else max(2, natural_count)
            if k == 1:
                sentences = [text]
            elif not storyboard_driven and not requested:
                k = min(k, max(2, budgets.get(sid, {}).get("shotBudget", 4)))
            if len(sentences) > k:
                sentences = group_beats(text, k)
                if not requested:
                    k = len(sentences)
            pace = p.get("workflow.storyboardPace")

            for j in range(k):
                desc = (sentences[j] if j < len(sentences) else text[:40]) or text[:40]
                action = blocking_action(desc)
                size, move = local_framing(designs[sid], opening=j == 0, closing=j == k - 1,
                                           action=action, pace=pace, cast=chars)
                authored_move = blocking_camera(desc)
                move = authored_move or move
                seconds = 6.0
                direction = {}
                if storyboard_driven:
                    seconds = round(min(MAX_SHOT_SECONDS, MIN_SHOT_SECONDS + 0.5 * j), 1)
                source = desc
                size, angle, lens, desc = blocking_framing(desc, size, direction=direction)
                if desc == source:
                    lens = lens_for_size(size)
                    angle = default_angle(size, action, chars, opening=j == 0)
                if desc != source or authored_move:
                    direction["sceneView"] = {"authored": True}
                if len(desc.strip()) > 280:
                    direction["sourceOverflow"] = len(desc.strip())
                if props := prop_refs_in_description(scene_props, desc):
                    direction["propRefs"] = props
                shots.append(Shot(
                    frm="storyboard_artist", to="cinematographer", stage="storyboard",
                    shot_id=f"SH-{draft.episode_id}-{sid[-3:]}-{j + 1:03d}",
                    scene_id=sid,
                    shot_size=size,
                    camera_angle=angle,
                    lens_mm=lens,
                    camera_movement=move,
                    action=action,
                    duration_sec=seconds,
                    characters=chars,
                    description=desc.strip()[:280],
                    direction=direction,
                ))

        total = round(sum(s.duration_sec for s in shots), 2)
        out = ShotList(
            frm="storyboard_artist", to="*", stage="storyboard",
            episode_id=draft.episode_id,
            shots=tuple(shots),
            total_seconds=total,
            scene_design=designs,
        )
        breakdown = {
            "shotCount": out.shot_count,
            "totalSeconds": total,
            "bySize": {s: sum(1 for x in shots if x.shot_size == s)
                       for s in {x.shot_size for x in shots}},
            "byMove": {m: sum(1 for x in shots if x.camera_movement == m)
                       for m in {x.camera_movement for x in shots}},
            "digest": _digest(out.episode_id, out.shot_count, total),
        }
        return CallResult.success({"shot.list": out, "shot.breakdown": breakdown})


# ==========================================================================
# 5) 审片
# ==========================================================================

class ReviewBoardRules:
    """审片（规则桩）。**跨族盲读**，按 QC-5 五维裁定。"""

    #: 可执行的单镜时长上限
    def __call__(self, *, envelope: CallEnvelope, runtime: LayerRuntime) -> CallResult:
        p = dict(envelope.payload or {})
        sl = p.get("shot.list")
        if isinstance(sl, Mapping):
            sl = ShotList(
                frm="storyboard_artist", to="*",
                episode_id=str(sl.get("episodeId", "")),
                shots=tuple(
                    Shot(frm="storyboard_artist", to="*",
                         shot_id=str(s.get("shotId", "")),
                         scene_id=str(s.get("sceneId", "")),
                         shot_size=str(s.get("shotSize", "medium")),
                         camera_movement=str(s.get("cameraMovement", "static")),
                         action=str(s.get("action", "stand")),
                         duration_sec=float(s.get("durationSec", 5.0)),
                         characters=tuple(s.get("characters", ())),
                         description=str(s.get("description", "")))
                    for s in sl.get("shots", ())),
                total_seconds=float(sl.get("totalSeconds", 0.0)),
            )
        if not isinstance(sl, ShotList):
            return CallResult.fail("F-INPUT", "审片未收到 ShotList")

        issues: list[ReviewIssue] = []
        hints: list[RepairHint] = []
        oversize = [s for s in sl.shots if s.duration_sec > MAX_SHOT_SECONDS]
        for s in oversize:
            issues.append(ReviewIssue(
                severity=Severity.BLOCKER,
                dimension=D.FEASIBILITY,
                location=IssueLocation(scene=s.scene_id, shot=s.shot_id),
                problem=f"{s.shot_id} 时长 {s.duration_sec:.1f}s 超过平台上限 "
                        f"{MAX_SHOT_SECONDS:.0f}s",
                suggestion=f"把 {s.shot_id} 拆成两个镜头",
            ))
            hints.append(RepairHint(
                graph_id=f"G-{sl.episode_id}", op="modify_shot",
                args={"shot": s.shot_id, "durationSec": MAX_SHOT_SECONDS},
                from_issue=f"issue_{len(issues):03d}"))

        empty = [s for s in sl.shots if not s.characters]
        for s in empty[:5]:
            issues.append(ReviewIssue(
                severity=Severity.MAJOR,
                dimension=D.CONSISTENCY,
                location=IssueLocation(scene=s.scene_id, shot=s.shot_id),
                problem=f"{s.shot_id} 未声明出场角色，无法做跨镜一致性核对",
                suggestion=f"为 {s.shot_id} 补 characters 字段",
            ))
            hints.append(RepairHint(
                graph_id=f"G-{sl.episode_id}", op="update_binding",
                args={"shot": s.shot_id, "field": "characters"},
                from_issue=f"issue_{len(issues):03d}"))

        # 同景别连排超过 4 个 → 节奏单调
        run, worst = 1, 1
        for a, b in zip(sl.shots, sl.shots[1:]):
            run = run + 1 if a.shot_size == b.shot_size else 1
            worst = max(worst, run)
        if worst >= 4:
            issues.append(ReviewIssue(
                severity=Severity.MINOR,
                dimension=D.QUALITY,
                location=IssueLocation(scene=sl.shots[0].scene_id),
                problem=f"有 {worst} 个连续同景别镜头，视觉节奏单调",
                suggestion="在连排处插入反打或特写",
            ))

        n = max(sl.shot_count, 1)
        feasibility = max(0.0, 100.0 - 60.0 * len(oversize) / n)
        consistency = max(0.0, 100.0 - 30.0 * len(empty) / n)
        quality = max(0.0, 100.0 - (8.0 if worst >= 4 else 0.0))
        completeness = 95.0 if sl.shot_count >= 2 * max(len({s.scene_id for s in sl.shots}), 1) \
            else 80.0

        has_blocker = any(i.severity is Severity.BLOCKER for i in issues)
        verdict = (Verdict.REVISE if has_blocker or issues else Verdict.PASS)

        fb = ReviewFeedback(
            frm="review_board", to="storyboard_artist", stage="gate",
            verdict=verdict,
            score=QcScore(dimensions={
                D.CONSISTENCY: round(consistency, 1),
                D.COMPLETENESS: round(completeness, 1),
                D.QUALITY: round(quality, 1),
                D.FEASIBILITY: round(feasibility, 1),
                D.COMPLIANCE: 95.0,
            }, phase="final"),
            issues=tuple(issues),
            repair_hints=tuple(hints),
            # **跨族盲读**：审片用 qwen3-vl-max，分镜师用 deepseek-flash
            reviewer_model="qwen3-vl-max",
            generator_model="deepseek-flash",
            round_no=1,
        )
        return CallResult.success({"review.verdict": fb})
