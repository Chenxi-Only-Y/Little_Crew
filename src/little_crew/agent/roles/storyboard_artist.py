"""分镜师 —— 真实 LLM 实现。

为什么这个职位特别适合 LLM
--------------------------
"把一场戏切成镜头"本来就是**创作判断**：哪句该给特写、哪里该换机位、
节奏怎么走。规则桩只能按标点切句 + 轮换景别，出来的镜头表**语法对、
语意平**。

⚠️ 但 LLM **不能信任它守住硬约束**
------------------------------------
分镜按剪辑秒数排期。模型通道的时长范围在实际提交前另行核对。

所以本实现的分工是：

| 谁 | 负责什么 |
|---|---|
| **LLM** | 镜头怎么切、景别怎么选、画面描述写什么（**创作**） |
| **代码** | 时长上限、场次下限、取值合法性（**约束**） |

**校验失败时如实失败并说明原因，不静默夹紧。** 静默把 15 秒改成 10 秒
会让"提示词没守约束"这件事永远看不见 —— 而那正是要修的东西。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from math import isfinite
from typing import Any, Mapping, Sequence

from little_crew.agent.llm import LLMError, LlmClient
from little_crew.agent.messages import (
    MAX_SHOT_SECONDS,
    MIN_SHOT_SECONDS,
    MIN_INSERT_SECONDS,
    shot_minimum,
    Shot,
    ShotList,
)
from little_crew.agent.crew_spec import AgentSpec, Department, ExecutionKind, Stage
from little_crew.agent.scene_design import plan_scenes, view_notes
from little_crew.agent.shot_motion import EDIT_MOVES
from little_crew.agent.shot_staging import fight_gaps, paired_view, stage_for
from little_crew.agent.shot_direction import (
    default_amplitude,
    STORYBOARD_PACE, STORYBOARD_RULES, blocking_camera, blocking_framing, default_angle, disambiguate_prop_ids,
    normalize_direction, remap_direction_props,
)
from .script_rules import StoryboardArtistRules

__all__ = ["StoryboardArtistLlm", "STORYBOARD_SYSTEM", "LEGAL_VOCAB"]



def _legal_vocab() -> dict[str, tuple[str, ...]]:
    """合法取值 —— **从数据契约推导，不手写**。

    ⚠️ 手写会有第二份真相。三个词表的来源都在**本层或更低层**：
    景别与机位来自分镜师的轮换表，动作来自 `messages.PREVIS_ACTIONS`
    （`Shot.action` 的合法取值定义）。

    ⚠️ 踩过：`PREVIS_ACTIONS` 原本只在 `runtime/episode.py` 里，
    而 `agent`(层 6) 不能 import `runtime`(层 8) —— 守卫报反向依赖。
    已把权威表**下移到 `messages.py`**（它定义的就是 `Shot.action` 的取值），
    `episode.py` 改为从那里引用。
    """
    from little_crew.agent.messages import PREVIS_ACTIONS
    from little_crew.ir.shot_lexicon import CAMERA_ANGLES, CAMERA_MOVES, MOTION_AMPLITUDES, SHOT_SIZES, SPECIAL_SHOTS
    from little_crew.ir.visual_language import (
        ANGLE_PRESETS, COLOR_PRESETS, LIGHTING_PRESETS, MOVE_RECIPES, STYLE_PRESETS,
    )

    # 保留词表顺序并去重。
    def uniq(seq: Any) -> tuple[str, ...]:
        return tuple(dict.fromkeys(str(x) for x in seq))

    # 2026-11-16：景别/运镜改用**吸收后的完整词表**（含双人/群像/插入/反应/空镜、
    # 甩镜头/升降/环绕/跟拍/变焦/斯坦尼康/航拍/特殊镜头），不再只给 5 项轮换表。
    return {
        "shotSize": tuple(SHOT_SIZES),
        "cameraMovement": tuple(CAMERA_MOVES),
        "cameraAngle": tuple(CAMERA_ANGLES),
        "special": tuple(SPECIAL_SHOTS),
        "motionAmplitude": tuple(MOTION_AMPLITUDES),
        "lighting": tuple(LIGHTING_PRESETS),
        "colorPreset": tuple(COLOR_PRESETS),
        "stylePreset": tuple(STYLE_PRESETS),
        "cameraRecipe": tuple(MOVE_RECIPES),
        "action": uniq(PREVIS_ACTIONS),
    }


LEGAL_VOCAB = _legal_vocab()
# Accept older boards on input. New boards keep editing choices in special.
_OUTPUT_VOCAB = {**LEGAL_VOCAB, "cameraMovement": tuple(
    move for move in LEGAL_VOCAB["cameraMovement"] if move not in EDIT_MOVES
)}
_SHOT_FIELDS = {
    "sceneId": {"type": "string"},
    **{key: {"type": "string", "enum": list(values)} for key, values in _OUTPUT_VOCAB.items()
       if key not in {"cameraAngle", "special", "motionAmplitude", "lighting", "colorPreset",
                      "stylePreset", "cameraRecipe"}},
    "durationSec": {"type": "number", "minimum": MIN_INSERT_SECONDS, "maximum": MAX_SHOT_SECONDS},
    "characters": {"type": "array", "items": {"type": "string"}},
    "description": {"type": "string", "minLength": 1},
}
_OPTIONAL_SHOT_FIELDS = {
    "cameraAngle": {"type": "string", "enum": list(LEGAL_VOCAB["cameraAngle"])},
    "special": {"type": "string", "enum": list(LEGAL_VOCAB["special"])},
    "motionAmplitude": {"type": "string", "enum": list(LEGAL_VOCAB["motionAmplitude"])},
    "lighting": {"type": "string", "enum": list(LEGAL_VOCAB["lighting"])},
    "colorPreset": {"type": "string", "enum": list(LEGAL_VOCAB["colorPreset"])},
    "stylePreset": {"type": "string", "enum": list(LEGAL_VOCAB["stylePreset"])},
    "cameraRecipe": {"type": "string", "enum": list(LEGAL_VOCAB["cameraRecipe"])},
    "angleDeg": {"type": "number", "minimum": 0, "maximum": 90},
    "lensMm": {"type": "number", "minimum": 8, "maximum": 300},
    "transition": {"type": "string", "enum": ["cut", "fade", "dissolve", "match_cut", "jump_cut", "wipe"]},
    "cutOnAction": {"type": "boolean"},
}
STORYBOARD_SCHEMA = {
    "type": "object",
    "required": ["shots"],
    "properties": {"shots": {"type": "array", "items": {
        "type": "object", "required": list(_SHOT_FIELDS),
        "properties": {**_SHOT_FIELDS, **_OPTIONAL_SHOT_FIELDS, "direction": {"type": "object"}},
    }}},
}
_INCOMPLETE_STORYBOARD = {
    "empty-output": "模型没有返回分镜表",
    "bad-json": "模型返回的分镜表不是有效 JSON",
    "output-limit": "模型达到输出上限，分镜表未写完",
}


def _system_prompt(*, strict: bool = False) -> str:
    brief = f"""你是小剧组的分镜师。逐场决定观众此刻看谁、看见哪一处变化、下一镜从哪里接。
遵守用户指定的机位、台词、镜数与场级配额。常规镜头 {MIN_SHOT_SECONDS:.0f}–{MAX_SHOT_SECONDS:.0f} 秒。sceneId 必须逐字使用本次剧本标注的场次 ID，角色名沿用原文。
仅短暂细节、反应或动作衔接可标 direction.shortInsert=true，durationSec 按剪辑时长写 {MIN_INSERT_SECONDS:g} 至不足 {MIN_SHOT_SECONDS:g} 秒，节拍在此内完成。计入镜数与总时长，用户指定的时长限制优先。
与前镜共用一段视频仍能读清动作、反应或细节时可写 direction.pairWithPrevious=true。换场、跳时、需单独控制的机位写 false。不确定就省略，保持原镜号和时长。

先找本镜最重要的变化，反推起幅与落幅。需看清脚步就留出落脚空间，关系逆转可让重心从一人转给另一人。
选 cameraAngle 和 lensMm 时核对视线高度、遮挡与景深。地面支点可低机位斜侧看，站者看坐者可过肩俯看，平等对视可平视。并肩接触时分清画面左右与人物自身左右，stage.marks 标朝向。
只在涉及接触、承重或屏幕信息的动作拍写 bodyPath=[角色,动作,自身用侧,起始支点,空间]。依次取本镜人名，embrace/lean/join/rise/sit/step/screen，left/right/both/body，seat/floor/partner/none，clear/tight/unknown。接触对象与落点沿用 interaction。先留出肢体经过的位置，再写接触和反应，坐起要交代脚掌承重。搂肩从前侧看清手臂，起坐从侧面避开椅背，手机文字留给后期。不可为此额外拆镜。
同框能读清的反应留在原镜。若要切近，承接上一镜动作或视线，留出表情从察觉到克制的时间。相邻镜有意重复时写 compositionIntent。
cameraMovement 只写一种实际运镜或 static。跟随动作起势，落在反应或揭示上。推轨改变透视，原地变焦用 zoom_in。
一镜到底、慢动作、快切分别写 special=long_take、slow_motion、fast_cut。收势或停留结束用 cutOnAction=false。
action 只给白模粗略姿态。description 写首帧可见的主体与环境，startState 补起始姿态和空间关系。按时间写 direction.beats，短拍只完成一个主动作，让下一拍承接起身或迈步。motionAmplitude 随表演幅度变化，微表情用 small，追逐跟拍可用 large。
只输出严格 JSON，省略未用可选项。"""
    if strict:
        contract = "输出 JSON Schema：\n" + json.dumps(STORYBOARD_SCHEMA, ensure_ascii=False, separators=(",", ":"))
    else:
        vocab = "\n".join(f"{key} 可取 {', '.join(values)}" for key, values in _OUTPUT_VOCAB.items())
        contract = vocab + """
可选 angleDeg 为 0–90，lensMm 为 8–300。transition 可取 cut / fade / dissolve / match_cut / jump_cut / wipe。
最小结构示例，实际镜头按剧情补 direction：
{
  "shots": [
    {"sceneId":"<剧本中的场次 ID>","shotSize":"medium","cameraMovement":"static","action":"stand",
     "durationSec":5,"characters":["林晚"],"description":"林晚站在柜台边，目光落在摊开的书页上。"}
  ]
}"""
    return "\n\n".join((brief, contract, STORYBOARD_RULES))


STORYBOARD_SYSTEM = _system_prompt()


def _artist_beats(direction: Any) -> Any:
    """Resolve redundant fields only on model output. Never rewrite saved or manual boards."""
    if not isinstance(direction, Mapping) or not isinstance(direction.get("beats"), list):
        return direction
    stage = direction.get("stage")
    duel = stage.get("duel") if isinstance(stage, Mapping) else None
    beats = []
    for raw in direction["beats"]:
        if not isinstance(raw, Mapping) or not raw.get("exchange"):
            beats.append(raw)
            continue
        # A generic action must not hide a malformed or missing partner in validation.
        beat = dict(raw)
        beat.pop("action", None)
        beats.append(beat)
        acting, pair = beat.get("acting"), beat["exchange"]
        if (isinstance(duel, (list, tuple)) and len(duel) == 2
                and isinstance(pair, list) and len(pair) == 2 and all(isinstance(p, str) for p in pair)
                and isinstance(acting, (list, tuple)) and len(acting) == 2
                and acting[0] in duel and isinstance(acting[1], str)):
            change, sep, tail = acting[1].rpartition("，")
            own = pair[duel.index(acting[0])].strip()
            if sep and change.strip() and tail and own.endswith(sep + tail):
                beat["acting"] = [acting[0], change]
    return {**direction, "beats": beats}


def _resolve_long_take(shot: Shot) -> dict:
    """Use the artist's visible exchange → reaction handoff to resolve a legacy edit-only label."""
    d = shot.direction
    view = d.get("sceneView", {})
    beats = d.get("beats", [])
    if (shot.camera_movement != "long_take" or shot.special not in ("", "long_take")
            or shot.camera_recipe or shot.transition != "cut" or d.get("continuesPrevious")
            or any(view.get(k) for k in ("authored", "compositionIntent", "observer"))
            or shot.shot_size not in ("full", "medium_full", "two_shot")
            or len(shot.characters) != 2 or not paired_view(shot.as_dict())
            or not beats or beats[-1].get("phase") != "settle" or not d.get("endState")
            or beats[-1]["endSec"] != shot.duration_sec or any(b.get("track") or b.get("focus") for b in beats)):
        return {}
    stage = stage_for(shot.as_dict())
    if not stage.duel or stage.travel or stage.axis in ("reverse", "reset"):
        return {}
    key = next((b for b in beats if b.get("keyAction") and b.get("frameOn") == "exchange"), None)
    if not key:
        return {}
    reaction = next((b for b in beats if b["startSec"] >= key["endSec"]
                     and b.get("frameOn") and b["frameOn"] != "exchange"), None)
    if not reaction or reaction.get("phase") != "react" or reaction["frameOn"] not in stage.duel:
        return {}
    sides = {m.who: m.side for m in stage.marks if m.who in stage.duel}
    if set(sides.values()) != {"left", "right"} or any("speed" in b and b is not reaction for b in beats):
        return {}
    shot.special = "long_take"
    shot.camera_movement = "truck_" + sides[reaction["frameOn"]]
    shot.cut_on_action = False
    reaction.setdefault("speed", "ease_out")
    return {"shotId": shot.shot_id, "from": "long_take", "cameraMovement": shot.camera_movement,
            "frameOn": reaction["frameOn"], "startSec": reaction["startSec"], "endSec": reaction["endSec"],
            "cutOnAction": False}


class StoryboardArtistLlm:
    """分镜师 —— 真实 LLM 实现。

    与规则桩同一契约：收 `script.final` / `script.draft`，
    产出 `{"shot.list": ShotList, "shot.breakdown": {...}}`。
    """

    agent_id = "storyboard_artist"

    def __init__(self, *, client: LlmClient | None = None,
                 temperature: float = 1.3, max_shots: int = 40,
                 plan: Mapping[str, Any] | None = None,
                 lighting: Mapping[str, Any] | None = None,
                 art: Mapping[str, Any] | None = None,
                 visual: Mapping[str, Any] | None = None,
                 pace: str = "", strict_schema: bool = False,
                 seconds: int | None = None, shot_target: int | None = None,
                 fixed_counts: Mapping[str, int] | None = None) -> None:
        self.client = client or LlmClient("deepseek-flash")
        self.temperature = temperature
        self.fixed_counts = dict(fixed_counts or {})
        self.max_shots = max_shots
        self.pace = pace
        self.seconds, self.shot_target = seconds, shot_target
        self.strict_schema = strict_schema
        #: **导演方案**（`episode.plan`）。给了就按它的 `shotBudget` 分配镜头。
        #:
        #: 为什么不给也算正常：分镜师可以独立工作。但**给了就要遵守** ——
        #: 否则"导演"这个职位只是产了一份没人看的文档。
        self.plan = dict(plan or {})
        #: **灯光方案**（`lighting.plan`）。给了就把每场的光写进提示词。
        #:
        #: 为什么光能进提示词而"氛围"不能：见 `gaffer_llm` 的模块说明 ——
        #: 「窗在左侧，硬光斜切」是可执行的，「压抑感」不是。
        self.lighting = dict(lighting or {})
        #: **美术设定**（`art.bible`）。给了就把每场的空间/材质/道具写进提示词。
        #:
        #: 与 `lighting` 刻意分开：灯光问「光怎么打」，美术问「东西是什么样」。
        #: 实测两者单独注入时各自逐项兑现，合在一起会互相稀释。
        self.art = dict(art or {})
        #: **项目视觉圣经**（画风 / 灯光 / 色彩）。所有镜头沿用，除非剧情明确要求变化。
        self.visual = dict(visual or {})
        #: 上一轮的预算偏差（测试与证据用）
        self.budget_deviations: list[str] = []
        self.calls = 0
        #: 上一轮的驳回原因（测试与证据用）
        self.rejections: list[str] = []

    # ---- 主入口 --------------------------------------------------------

    def __call__(self, *, envelope: Any, runtime: Any) -> Any:
        from little_crew.agent.protocol import CallResult

        self.calls += 1
        p = dict(envelope.payload or {})
        # 处置指令（可选）：定向返工注入的"必须这样改"
        _rework = tuple(
            str(x) for x in (p.get("rework.hint") or ()) if str(x).strip())
        self.rework_hint = _rework
        # 场景主体白名单（调用方算好传进来；agent 不 import review 层）
        _allowed_from_payload = tuple(
            str(x) for x in (p.get("scene.subjects") or ()) if str(x).strip())
        self.allowed_subjects = _allowed_from_payload
        draft = _as_draft(p.get("script.final") or p.get("script.draft"))
        if draft is None:
            return CallResult.fail("F-INPUT", "分镜师未收到定稿剧本")

        # 并发安全：本次调用的白名单/处置指令**只走参数**，不改实例状态
        try:
            system = _system_prompt(strict=True) if self.strict_schema else STORYBOARD_SYSTEM
            # 2026-12-06：镜头多时按场分批，避免一次写完整集 JSON 被输出上限截断。
            designs = plan_scenes(draft.scenes, self._budgets(), self.fixed_counts)
            from little_crew.agent.production_fit import scene_pacing
            pacing = scene_pacing(draft.scenes, self.seconds, self.shot_target, self.fixed_counts)
            batches = self._scene_batches(draft)
            shots: list[Any] = []
            problems: list[str] = []
            camera_resolutions = []
            data: Any = {}
            for batch in batches:
                prompt = self._build_prompt(batch, allowed=_allowed_from_payload, rework_hint=_rework,
                                            designs=designs, pacing=pacing)
                motifs = {}
                for prior in reversed(shots):
                    view = prior.direction.get("sceneView", {})
                    if anchor := view.get("visualMotif"):
                        motifs.setdefault(anchor, dict(size=prior.shot_size, angle=prior.camera_angle,
                                                       keep=view.get("keep", "")))
                    if len(motifs) >= 8:
                        break
                recall = ("【前段视觉呼应，仅当本场原文重现时复用 visualMotif】"
                          + json.dumps(motifs, ensure_ascii=False) + "\n" if motifs else "")
                try:
                    data = self._generate_storyboard(recall + prompt, system, self._output_tokens(batch, designs))
                    part, batch_problems = self._to_shots(data, batch)
                except LLMError as exc:
                    chunks = self._split_single_scene_batch(batch) if exc.kind in _INCOMPLETE_STORYBOARD else []
                    if not chunks:
                        raise
                    merged_raw_shots: list[Any] = []
                    for idx_chunk, chunk in enumerate(chunks, 1):
                        chunk_prompt = self._build_prompt(chunk, allowed=_allowed_from_payload, rework_hint=_rework,
                                                          designs=designs, pacing={})
                        chunk_note = f"【单场分段切镜 {idx_chunk}/{len(chunks)}：只切这一段剧情，保留原 sceneId，description 控制在 40 字以内】\n"
                        chunk_data = self._generate_storyboard(chunk_note + recall + chunk_prompt, system,
                                                               self._output_tokens(chunk, designs))
                        if isinstance(chunk_data.get("shots"), list):
                            merged_raw_shots.extend(chunk_data["shots"])
                    data = {"shots": merged_raw_shots}
                    part, batch_problems = self._to_shots(data, batch)
                # Only require the action contract where this batch was taught it.
                for shot in part:
                    design = designs.get(shot.scene_id, {})
                    if design.get("strategy") == "action":
                        if design.get("length") == "single" and (change := _resolve_long_take(shot)):
                            camera_resolutions.append(change)
                        gaps = fight_gaps(shot.as_dict())
                        if gaps:
                            batch_problems.append(f"{shot.shot_id} 交锋调度待补：" + "、".join(gaps))
                shots.extend(part)
                problems.extend(batch_problems)
                if batch_problems:
                    break
        except LLMError as e:
            return CallResult.fail(f"F-LLM-{e.kind.upper()}",
                                   f"分镜师调用失败：{e}",
                                   escalate=not e.retryable)

        if problems:
            # ⚠️ **不静默夹紧。** 把违规明说出来 —— 静默修正会让
            # "提示词没守约束"永远看不见，而那正是要修的东西。
            self.rejections.append("；".join(problems[:6]))
            return CallResult.fail(
                "F-CONSTRAINT-VIOLATED",
                "分镜违反平台硬约束：" + "；".join(problems[:6]),
            )
        if not shots:
            return CallResult.fail(
                "F-OUTPUT-EMPTY",
                f"模型返回了合法 JSON 但没有可用镜头"
                f"（前 200 字：{str(data)[:200]}）")

        # ---- 预算偏差（**记录但不阻断**）----
        #
        # ⚠️ **为什么不直接拒稿**：导演预算是一个"意图"，
        # 而分镜受镜长、固定镜数等硬约束挤压 ——
        # 某场稍多或稍少是正常的。
        # 直接驳回会让"导演"变成第二个门禁，而它没有标定过。
        #
        # 所以：**记下来，让报告看得见**。等量出偏差分布，再决定要不要拦。
        # （与 `PASS_THRESHOLD` / 顾问批评家同一套纪律：先有分布，再有权重。）
        self.budget_deviations = []
        budgets = {sid: self.fixed_counts.get(sid) or int(row.get("shotBudget") or 0)
                   for sid, row in self._budgets().items()}
        if budgets:
            actual: dict[str, int] = {}
            for sh in shots:
                actual[str(getattr(sh, "scene_id", ""))] = (
                    actual.get(str(getattr(sh, "scene_id", "")), 0) + 1)
            for sid, want in budgets.items():
                got = actual.get(sid, 0)
                if want > 0 and got != want:
                    self.budget_deviations.append(
                        f"{sid}: 预算 {want} 镜，实给 {got} 镜"
                        f"（{'超' if got > want else '少'} {abs(got - want)}）")

        out = ShotList(
            frm="storyboard_artist", to="*", stage="storyboard",
            episode_id=draft.episode_id,
            scene_design=designs,
            shots=tuple(shots),
            total_seconds=round(sum(s.duration_sec for s in shots), 2),
        )
        return CallResult.success(
            {"shot.list": out, "shot.breakdown": _breakdown(out, shots)},
            evidence=[{
                "kind": "llm-call",
                "agent": self.agent_id,
                "shotCount": len(shots),
                "sceneCount": len(draft.scenes),
                "batches": len(batches),
                "budgetDeviations": list(self.budget_deviations),
                "cameraResolutions": camera_resolutions,
                "hasPlan": bool(self.plan),
                "servedModel": (self.client.call_log[-1].get("servedModel")
                                if self.client.call_log else ""),
                "usage": (self.client.call_log[-1].get("usage")
                          if self.client.call_log else {}),
            }],
        )

    # ---- 内部 ----------------------------------------------------------

    def _estimated_shots(self, sid: str, size: int, budgets: Mapping[str, Any]) -> int:
        return (self.fixed_counts.get(sid) or int(budgets.get(sid, {}).get("shotBudget") or 0)
                or max(2, min(6, round(size / 80))))

    def _scene_batches(self, draft: Any) -> list[Any]:
        """按场合批，超过 8 镜时另起一批，单场内部保留连续性。"""
        scenes = tuple(getattr(draft, "scenes", ()) or ())
        if len(scenes) <= 1:
            return [draft]
        budgets = self._budgets()
        estimates: list[int] = []
        for scene in scenes:
            sid = str(scene.get("scene_id") or scene.get("id") or "")
            estimate = self._estimated_shots(sid, len(str(scene.get("text") or "")), budgets)
            estimates.append(max(2, estimate))
        if sum(estimates) <= 8:
            return [draft]
        batches: list[Any] = []
        current: list[Any] = []
        count = 0
        for scene, estimate in zip(scenes, estimates):
            if current and count + estimate > 8:
                batches.append(self._subset_draft(draft, current))
                current, count = [], 0
            current.append(scene)
            count += estimate
        if current:
            batches.append(self._subset_draft(draft, current))
        return batches or [draft]

    def _split_single_scene_batch(self, batch: Any) -> list[Any]:
        """Split an oversized single-scene batch into 2 chunks along sentence/newline boundaries."""
        scenes = tuple(getattr(batch, "scenes", ()) or ())
        if len(scenes) != 1:
            return []
        scene = dict(scenes[0])
        text = str(scene.get("text") or "").strip()
        if len(text) < 400:
            return []
        mid = len(text) // 2
        best = -1
        for sep in ("\n", "。", "！", "？", "!", "?"):
            left = text.rfind(sep, 0, mid + 80)
            right = text.find(sep, max(0, mid - 80))
            for cand in (left, right):
                if cand > 80 and cand < len(text) - 80:
                    if best < 0 or abs(cand - mid) < abs(best - mid):
                        best = cand + 1
        split_at = best if best > 0 else mid
        first, second = text[:split_at].strip(), text[split_at:].strip()
        if not first or not second:
            return []
        return [
            self._subset_draft(batch, [{**scene, "text": first}]),
            self._subset_draft(batch, [{**scene, "text": second}]),
        ]

    @staticmethod
    def _subset_draft(draft: Any, scenes: list[Any]) -> Any:
        import copy
        import dataclasses

        try:
            return dataclasses.replace(draft, scenes=tuple(scenes))
        except Exception:                                      # noqa: BLE001
            sub = copy.copy(draft)
            object.__setattr__(sub, "scenes", tuple(scenes))
            return sub

    def _budgets(self):
        return {str(row["sceneId"]): row for row in self.plan.get("scenes") or () if row.get("sceneId")}

    def _build_prompt(self, draft: Any, *, allowed: Any = None,
                      rework_hint: Any = None, designs=None, pacing=None) -> str:
        quota = "以固定镜数和场级配额为准" if self.fixed_counts else "每场至少 2 镜"
        lines = [f"【本集】{getattr(draft, 'episode_id', '')} "
                 f"《{getattr(draft, 'title', '')}》",
                 f"【共 {len(draft.scenes)} 场 —— {quota}】", ""]
        from little_crew.agent.production_fit import scene_pacing, scene_strategy, script_size
        budgets = self._budgets()
        if pacing is None:
            pacing = scene_pacing(draft.scenes, self.seconds, self.shot_target, self.fixed_counts)
        goals = ([f"{self.seconds} 秒"] if self.seconds else []) + ([f"{self.shot_target} 镜"] if self.shot_target else [])
        if goals:
            lines.append("全片目标约 " + "、".join(goals) + "，分批时仅分配本批份额。保留原句，先排对白与动作落点。")
            if self.fixed_counts and self.shot_target and sum(self.fixed_counts.values()) != self.shot_target:
                lines.append(f"固定画布共 {sum(self.fixed_counts.values())} 镜，优先遵守固定镜数，不增删镜头。")
        if self.visual:
            from little_crew.ir.visual_language import color_fragment, lighting_fragment, style_fragment

            visual_bits = [
                style_fragment(self.visual.get("stylePreset", "")),
                lighting_fragment(self.visual.get("lighting", "")),
                color_fragment(self.visual.get("colorPreset", "")),
            ]
            lines += ["【项目视觉圣经 —— 所有镜头默认沿用】",
                      "；".join(bit for bit in visual_bits if bit) or "按项目画风统一处理",
                      "已指定的项目画风全镜统一；lighting / colorPreset 默认填项目值，只有剧情明确要求变化时才换。", ""]
            if project_style := self.visual.get("projectStyle"):
                lines.append(f"项目画风描述（仅作视觉参考）：{project_style}")
                if not self.visual.get("stylePreset"):
                    lines.append("画风由项目描述指定，请省略 stylePreset，不套用示例画风。")
        if not (self.visual.get("projectStyle") or self.visual.get("stylePreset")):
            lines.append("未指定其他画风时，视频按 3D 半写实国漫设计，stylePreset 留空由视频节点统一处理。")
        for sc in draft.scenes:
            sid = str(sc.get("scene_id") or sc.get("id") or "?")
            if not budgets and (allocation := pacing.get(sid)):
                hints = []
                if allocation.get("sceneSeconds"):
                    hints.append(f"{allocation['sceneSeconds']} 秒")
                if allocation.get("shotBudget") and not self.fixed_counts:
                    hints.append(f"{allocation['shotBudget']} 镜")
                if hints:
                    lines.append(f"{sid} 建议分配 " + "、".join(hints))
            cast = "、".join(str(c) for c in (sc.get("characters") or ()))
            lines += [f"═══ {sid}　{sc.get('heading', '')}",
                      f"人物：{cast or '（未标）'}",
                      str(sc.get("text", "")), ""]
            dialogue = [f"{line['character']}：「{line['line']}」" for line in (sc.get("dialogue") or ())
                        if isinstance(line, Mapping) and line.get("character") and line.get("line")]
            if dialogue:
                lines.extend(("剧本对白原句，按说话顺序：", *dialogue, ""))
                lines.append(f"本场对白约需 {script_size([sc])['dialogueSec']:g} 秒，可跨反应镜延续。")
            if strategy := scene_strategy(sc):
                lines.append("调度建议：" + strategy)
        # ---- 导演预算（若给了）----
        budget_lines: list[str] = []
        if designs is None:
            designs = plan_scenes(draft.scenes, budgets, self.fixed_counts)
        else:
            ids = {str(sc.get("scene_id") or sc.get("id") or "") for sc in draft.scenes}
            designs = {sid: row for sid, row in designs.items() if sid in ids}
        if budgets:
            # ---- 场级联合配额（2026-11-06，P2）----
            #
            # 以前每场只给"几镜"，于是时长无人管：出现过"一场 10 镜 82 秒"。
            # 现在用 `runtime.plan_alloc` 由**总时长**反推镜数区间与单镜范围，
            # 每场写成一行联合约束。
            from little_crew.governance.plan_alloc import (  # noqa: PLC0415
                prompt_lines, quotas_for)

            _alloc = quotas_for(self.plan, draft.scenes)
            budget_lines.append("【场级联合配额 —— 必须遵守（时长、镜数、单镜都要满足）】")
            for q in _alloc["scenes"]:
                if count := self.fixed_counts.get(q["sceneId"]):
                    q = dict(q, shotMin=count, shotMax=count, shotIdeal=count)
                line = prompt_lines(q)[0]
                if q["singleMin"] == MIN_SHOT_SECONDS:
                    line = line.replace("单镜", "常规单镜") + " · 细节插镜可短至 2s"
                if q.get("role"):
                    line += f" · 本场定位：{q['role']}"
                _foc = str((budgets.get(q["sceneId"]) or {}).get("focus") or "")
                if _foc:
                    line += f" · 保住：{_foc}"
                budget_lines.append(line)
            if _alloc.get("softCapExceeded"):
                budget_lines.append(
                    f"  ⚠️ 总镜数超出上限 {_alloc['overBy']} 镜也不许牺牲单场最低镜数；"
                    f"优先保住每场的故事推进")
            if self.plan.get("tone"):
                budget_lines.append(f"  基调：{self.plan['tone']}")
            if self.plan.get("pacing"):
                budget_lines.append(f"  节奏：{self.plan['pacing']}")
            if self.plan.get("motifs"):
                budget_lines.append(
                    f"  视觉动机（尽量体现）：{'、'.join(self.plan['motifs'])}")
            budget_lines.append("")

        # ---- 场景主体白名单（2026-11-10）----
        #
        # 实测：剧本写"山坡采花"，分镜写成"**花田**" → 场景主体检查判"越权" →
        # **否决交付**（整集没有清单、只有退出码）。与其放宽检查（会放过真越权），
        # 不如**把允许的主体直接告诉分镜**：它只负责怎么拍，不负责发明地点。
        try:
            # **白名单由调用方传入**（`payload["scene.subjects"]`）：
            # agent 属于上层，不能反向 import review（架构守卫会拦）。
            # 并发安全（2026-11-11）：优先用**本次调用**传入的 allowed，
            # 没有才退回实例属性（单线程调试用）。
            _src = allowed if allowed is not None else getattr(self, "allowed_subjects", ())
            _allowed = [str(x) for x in (_src or ())]
            if _allowed:
                lines.append("【场景主体白名单 —— **只能出现这些**，不得新增地点/道具】")
                lines.append("  " + "、".join(_allowed[:24]))
                lines.append("  ⚠️ 新增主体会被判「越权」并**否决整集交付**；"
                             "需要别的场景时，用白名单里最近的替代"
                             "（例如「花田」→「山坡」）。")
                lines.append("")
        except Exception:                                     # noqa: BLE001
            pass

        from little_crew.agent.directing import storyboard_notes
        lines += budget_lines
        lines += storyboard_notes(draft.scenes, budgets, designs)
        if self.fixed_counts:
            lines.append("【固定画布镜数】以下逐场镜数必须精确满足，不得增删镜头。镜数以这里为准，时长和其他约束仍适用。")
            for scene in draft.scenes:
                sid = str(scene.get("scene_id") or scene.get("id") or "")
                if sid in self.fixed_counts:
                    lines.append(f"{sid} 必须恰好 {self.fixed_counts[sid]} 镜。")

        # ---- 处置指令（只在重切时出现）----
        _hint = (rework_hint if rework_hint is not None
                 else getattr(self, "rework_hint", ()))
        if _hint:
            lines.append("【本场必须这样改 —— 上一版被判不合格的具体原因】")
            lines.extend(f"  · {h}" for h in _hint)
            lines.append("")

        # ---- 美术设定（若给了）----
        arts = {}
        for s in (self.art.get("scenes") or ()):
            sid = str(s.get("sceneId") or "")
            if sid:
                arts[sid] = s
        if arts:
            lines.append("【美术设定 —— 空间与材质要体现】")
            for sc in draft.scenes:
                sid = str(sc.get("scene_id") or sc.get("id") or "?")
                A = arts.get(sid)
                if not A:
                    continue
                bits = [x for x in (A.get("space"),) if x]
                if A.get("materials"):
                    bits.append("材质 " + "、".join(A["materials"][:3]))
                if A.get("props"):
                    bits.append("道具 " + "、".join(A["props"][:3]))
                lines.append(f"  {sid}: {'；'.join(bits)}"
                             + (f"　年代 {A.get('era')}" if A.get("era") else ""))
            if self.art.get("throughLine"):
                lines.append(f"  贯穿线索：{self.art['throughLine']}")
            lines.append("")

        # ---- 灯光方案（若给了）----
        lights = {}
        for s in (self.lighting.get("scenes") or ()):
            sid = str(s.get("sceneId") or "")
            if sid:
                lights[sid] = s
        if lights:
            lines.append("【灯光方案 —— 画面描述要体现】")
            for sc in draft.scenes:
                sid = str(sc.get("scene_id") or sc.get("id") or "?")
                L = lights.get(sid)
                if not L:
                    continue
                bits = [x for x in (L.get("timeOfDay"), L.get("keyLight"),
                                    L.get("colorTemp")) if x]
                lines.append(f"  {sid}: {'；'.join(bits)}"
                             f"　影调 {L.get('contrast')}"
                             + (f"　{L.get('note')}" if L.get("note") else ""))
            if self.lighting.get("palette"):
                lines.append(f"  主色板：{'、'.join(self.lighting['palette'])}")
            lines.append("")

        if rhythm := STORYBOARD_PACE.get(self.pace):
            lines.append(f"【用户节奏】{rhythm}。按剧情、可见动作和对白安排切镜与镜头长度，并遵守拍摄方案和单镜上限。")
        lines += [
            f"请为以上 {len(draft.scenes)} 场切分镜。总镜头数不超过 "
            f"{self.max_shots}。",
            "按各场配额核对镜数、单镜上下限和总时长上限。只在动作延续至下一镜时标 cutOnAction=true。",
            "输出 JSON，见系统提示给出的结构。",
        ]
        return "\n".join(lines)

    def _output_tokens(self, batch: Any, designs: Mapping[str, Any]) -> int:
        """Size the current batch, not the entire episode. Explicit node limits win in LlmClient."""
        budgets = self._budgets()
        count = actions = chars = 0
        for scene in batch.scenes:
            sid = str(scene.get("scene_id") or scene.get("id") or "")
            size = len(str(scene.get("text") or ""))
            estimate = self._estimated_shots(sid, size, budgets)
            count += estimate
            chars += size
            if designs.get(sid, {}).get("strategy") == "action":
                actions += estimate
        return 65536 if count >= 6 or actions >= 3 or chars >= 1200 else 32768

    def _generate_storyboard(self, prompt: str, system: str, output_tokens: int = 32768) -> dict[str, Any]:
        # 分镜表自带“失败后带修正提示再试一次”的逻辑；内部通用重试关闭，避免重复消耗调用。
        strict = {"retry": False, "output_tokens": output_tokens} if isinstance(self.client, LlmClient) else {}
        if (isinstance(self.client, LlmClient) and self.client.model_id == "deepseek-flash"
                and not self.client.model_parameters.get("reasoningEffort")):
            strict["reasoning_effort"] = "high"
        try:
            return self.client.chat_json(prompt, system=system, temperature=self.temperature, what="分镜表", **strict)
        except LLMError as exc:
            if not self.strict_schema or exc.kind not in _INCOMPLETE_STORYBOARD:
                raise

        correction = (
            "\n\n上一次未返回完整分镜表。请从头直接输出一个完整 JSON 对象。"
            "保留同一剧本的全部场次、镜头硬约束及必填字段。画面描述用简短句子，"
            "方向和动作字段只留可执行的信息，不要输出分析、解释或 Markdown。输出前闭合所有括号。"
            "镜头较多时压缩重复描述，保留动作场的 direction、节拍、攻守与反应，"
            "每个 description 控制在 40 字以内，不要重复剧本原文。"
        )
        options = {**strict, "reasoning_effort": "none"} if isinstance(self.client, LlmClient) else {}
        try:
            return self.client.chat_json(prompt, system=system + correction,
                                         temperature=min(float(self.temperature), 0.2),
                                         what="分镜表", **options)
        except LLMError as exc:
            if exc.kind not in _INCOMPLETE_STORYBOARD:
                raise
            raise LLMError(exc.kind,
                           "已自动重试 1 次，" + _INCOMPLETE_STORYBOARD[exc.kind]
                           + "（常见原因：一次生成的镜头太多被输出上限截断，或模型没按 JSON 输出；"
                             "可减少镜头数、把推理档位调到「关闭/低」，或换更强的文本模型）",
                           detail=exc.detail) from exc

    def _to_shots(self, data: Mapping[str, Any],
                  draft: Any) -> tuple[list[Shot], list[str]]:
        """转成 `Shot` 并**逐条校验硬约束**。返回 (镜头, 问题列表)。"""
        v = LEGAL_VOCAB
        known_scenes = [str(sc.get("scene_id") or sc.get("id") or "")
                        for sc in draft.scenes]
        known_set = set(known_scenes)
        cast_by_scene = {sid: tuple(sc.get("characters") or ()) for sid, sc in zip(known_scenes, draft.scenes)}
        raw = data.get("shots")
        if not isinstance(raw, (list, tuple)):
            return [], [f"`shots` 不是数组（拿到 {type(raw).__name__}）"]

        shots: list[Shot] = []
        problems: list[str] = []
        per_scene: dict[str, int] = {}
        budgets = self._budgets()

        if len(raw) > self.max_shots:
            return [], [f"镜头表有 {len(raw)} 镜，超出本次可处理的 {self.max_shots} 镜"]
        prop_ids = disambiguate_prop_ids(raw)
        # Only align author slates when the scene's sentences map one-to-one to the returned shots.
        counts = Counter(str(s.get("sceneId") or s.get("scene_id") or "") for s in raw if isinstance(s, Mapping))
        slates = {}
        for sid, scene in zip(known_scenes, draft.scenes):
            body = str(scene.get("text") or "")
            if "【" in body:
                parts = [part.strip() for part in re.split(r"[。！？!?]\s*", body) if part.strip()]
                if len(parts) == counts[sid]:
                    slates[sid] = parts
        for idx, s in enumerate(raw, 1):
            if not isinstance(s, Mapping):
                problems.append(f"第 {idx} 项不是对象")
                continue
            if self.strict_schema:
                s = {key: value for key, value in s.items()
                     if key not in _OPTIONAL_SHOT_FIELDS or value not in (None, "")}
                missing = sorted(_SHOT_FIELDS.keys() - s.keys())
                if missing:
                    problems.append(f"第 {idx} 项缺少必填字段：{', '.join(missing)}")
                    continue
                invalid = [key for key in ("sceneId", "shotSize", "cameraMovement", "action", "description", "transition")
                           if key in s and not isinstance(s[key], str)]
                invalid.extend(key for key in ("durationSec", "angleDeg", "lensMm")
                               if key in s and type(s[key]) not in (int, float))
                if not isinstance(s["characters"], list) or not all(isinstance(name, str) for name in s["characters"]):
                    invalid.append("characters")
                if "cutOnAction" in s and type(s["cutOnAction"]) is not bool:
                    invalid.append("cutOnAction")
                if "direction" in s and not isinstance(s["direction"], Mapping):
                    invalid.append("direction")
                if invalid:
                    problems.append(f"第 {idx} 项字段类型无效：{', '.join(invalid)}")
                    continue
            sid = str(s.get("sceneId") or s.get("scene_id") or "")
            if sid not in known_set:
                problems.append(f"第 {idx} 项的 sceneId={sid!r} 不在剧本里")
                continue

            size = str(s.get("shotSize") or s.get("shot_size") or "medium")
            if size not in v["shotSize"]:
                problems.append(f"{sid} 第 {idx} 项 shotSize={size!r} 非法")
                continue
            move = str(s.get("cameraMovement") or s.get("camera_movement")
                       or "static")
            if move not in v["cameraMovement"]:
                problems.append(f"{sid} 第 {idx} 项 cameraMovement={move!r} 非法")
                continue
            action = str(s.get("action") or "stand")
            if action not in v["action"]:
                problems.append(f"{sid} 第 {idx} 项 action={action!r} 非法")
                continue
            angle = str(s.get("cameraAngle") or s.get("camera_angle") or default_angle(
                size, action, s.get("characters"), opening=not per_scene.get(sid),
                direction=s.get("direction"), special=s.get("special")))
            if angle not in v["cameraAngle"]:
                problems.append(f"{sid} 第 {idx} 项 cameraAngle={angle!r} 非法")
                continue
            special = str(s.get("special") or "")
            if special and special not in v["special"]:
                problems.append(f"{sid} 第 {idx} 项 special={special!r} 非法")
                continue
            amplitude = str(s.get("motionAmplitude") or s.get("motion_amplitude")
                            or default_amplitude(size, action, move, s.get("direction")))
            if amplitude not in v["motionAmplitude"]:
                problems.append(f"{sid} 第 {idx} 项 motionAmplitude={amplitude!r} 非法")
                continue
            transition = str(s.get("transition") or "cut")
            if transition not in _OPTIONAL_SHOT_FIELDS["transition"]["enum"]:
                problems.append(f"{sid} 第 {idx} 项 transition={transition!r} 非法")
                continue
            cut_on_action = s.get("cutOnAction", False)
            if type(cut_on_action) is not bool:
                problems.append(f"{sid} 第 {idx} 项 cutOnAction 必须是布尔值")
                continue
            lighting = str(s.get("lighting") or "")
            if lighting and lighting not in v["lighting"]:
                problems.append(f"{sid} 第 {idx} 项 lighting={lighting!r} 非法")
                continue
            color = str(s.get("colorPreset") or "")
            if color and color not in v["colorPreset"]:
                problems.append(f"{sid} 第 {idx} 项 colorPreset={color!r} 非法")
                continue
            style = str(s.get("stylePreset") or "")
            if style and style not in v["stylePreset"]:
                problems.append(f"{sid} 第 {idx} 项 stylePreset={style!r} 非法")
                continue
            if self.visual.get("stylePreset") or self.visual.get("projectStyle"):
                style = self.visual.get("stylePreset") or ""
            recipe = str(s.get("cameraRecipe") or "")
            if recipe and recipe not in v["cameraRecipe"]:
                problems.append(f"{sid} 第 {idx} 项 cameraRecipe={recipe!r} 非法")
                continue
            from little_crew.ir.visual_language import lens_for_size
            try:
                angle_deg = float(s.get("angleDeg") if s.get("angleDeg") is not None else 0)
                lens_mm = int(s.get("lensMm") if s.get("lensMm") is not None else lens_for_size(size))
            except (TypeError, ValueError, OverflowError):
                problems.append(f"{sid} 第 {idx} 项 angleDeg/lensMm 不是数字")
                continue
            if not 0 <= angle_deg <= 90:
                problems.append(f"{sid} 第 {idx} 项 angleDeg={angle_deg} 超出 0–90")
                continue
            if not 8 <= lens_mm <= 300:
                problems.append(f"{sid} 第 {idx} 项 lensMm={lens_mm} 超出 8–300")
                continue

            try:
                dur = float(s["durationSec"] if self.strict_schema else s.get("durationSec") or s.get("duration_sec") or 5.0)
            except (TypeError, ValueError):
                problems.append(f"{sid} 第 {idx} 项 durationSec 不是数字")
                continue
            minimum = shot_minimum(s.get("direction"))
            if minimum < MIN_SHOT_SECONDS:
                floor = float(budgets.get(sid, {}).get("singleMin") or 0)
                if floor > MIN_SHOT_SECONDS:
                    minimum = floor
            if not isfinite(dur) or dur < minimum:
                problems.append(
                    f"{sid} 第 {idx} 项时长 {dur}s 低于平台下限 {minimum:g}s")
                continue
            if dur > MAX_SHOT_SECONDS:
                problems.append(
                    f"{sid} 第 {idx} 项时长 {dur}s 超过 {MAX_SHOT_SECONDS:.0f}s 上限")
                continue

            desc = str(s.get("description") or "").strip()
            if not desc:
                problems.append(f"{sid} 第 {idx} 项缺 description（画面描述是出图依据）")
                continue

            chars = s.get("characters") or []
            if isinstance(chars, str):
                chars = [c.strip() for c in chars.replace("，", ",").split(",")
                         if c.strip()]
            characters = tuple(str(c) for c in chars)

            per_scene[sid] = per_scene.get(sid, 0) + 1
            n = per_scene[sid]
            raw_direction = remap_direction_props(s.get("direction"), prop_ids)
            dropped, lost_interactions = [], []
            direction = normalize_direction(_artist_beats(raw_direction), round(dur, 2), characters,
                                            dropped_exchanges=dropped, dropped_interactions=lost_interactions)
            if direction.get("shortInsert"):
                beats = raw_direction.get("beats")
                if not isinstance(beats, list) or not beats or len(beats) != len(direction.get("beats", ())):
                    problems.append(f"{sid} 第 {n} 镜插镜须保留有效节拍，动作与对白请排在 {dur:g} 秒内。")
            # Legacy imports intentionally salvage valid beats. Strict production output
            # must not silently remove dialogue or choreography before video preview.
            if self.strict_schema and isinstance(raw_direction, Mapping) and isinstance(raw_direction.get("beats"), list):
                authored = [b for b in raw_direction["beats"] if isinstance(b, Mapping)]
                kept = direction.get("beats", ())
                spoken = [(b.get("speaker"), b.get("line")) for b in kept if b.get("line")]
                requested = [(str(b.get("speaker") or "").strip(), b["line"].strip())
                             for b in authored if isinstance(b.get("line"), str) and b["line"].strip()]
                if requested != spoken:
                    problems.append(f"{sid} 第 {n} 镜对白未完整保留，请核对说话人、出镜名单和节拍时间。")
                if not direction.get("shortInsert") and len(kept) < len(authored):
                    if sum(bool(str(b.get("action") or "").strip() or b.get("exchange")) for b in authored) > sum(
                            bool(b.get("action")) for b in kept):
                        problems.append(f"{sid} 第 {n} 镜有动作节拍未保留，请核对重叠、越界或超出 12 拍的内容。")
            for key in ("startContact", "endContact"):
                if isinstance(raw_direction, Mapping) and raw_direction.get(key) and key not in direction:
                    problems.append(f"{sid} 第 {n} 镜 {key} 无效，请核对两位出镜者、动作与部位，交锋另用攻守节拍。")
            if lost_interactions:
                problems.append(f"{sid} 第 {n} 镜第 {lost_interactions[0]} 拍互动未保留，请核对时段、双方出镜名单、"
                                "发起动作和 interaction 的接触部位与回应。日常互动请省略 actionIntent 和 duel。")
            # Never dispatch a partially stripped exchange, even on an action cut.
            if dropped:
                problems.append(f"{sid} 第 {n} 镜第 {dropped[0]} 拍攻守动作未保留，请核对双方姓名、节拍时间和 exchange")
            if notes := view_notes(raw_direction, cast_by_scene.get(sid) or characters):
                direction["sceneView"] = notes
            if sid in slates:
                authored = {}
                try:
                    size, view, lens, body = blocking_framing(slates[sid][n - 1], size, direction=direction,
                                                             authored=authored)
                except ValueError as exc:
                    problems.append(f"{sid} 第 {n} 镜：{exc}")
                    continue
                if authored:
                    direction.setdefault("sceneView", {})["authored"] = True
                    if explicit := blocking_camera(re.split(r"[，,：:「“]", body.strip(), 1)[0]):
                        move, recipe = explicit, ""
                    if "angle" in authored or "view" in authored:
                        angle, angle_deg = view, 0.0
                        if "view" not in authored:
                            direction.pop("pitch", None)
                        if special in ("pov", "over_shoulder"):
                            special = ""
                    if "lens" in authored or ("size" in authored and s.get("lensMm") is None):
                        lens_mm = lens
            shots.append(Shot(
                frm="storyboard_artist", to="cinematographer",
                stage="storyboard",
                shot_id=f"SH-{getattr(draft, 'episode_id', '')}-"
                        f"{sid[-3:]}-{n:03d}",
                scene_id=sid,
                shot_size=size,
                camera_movement=move,
                camera_angle=angle,
                special=special,
                motion_amplitude=amplitude,
                transition=transition,
                cut_on_action=cut_on_action,
                angle_deg=round(angle_deg, 2),
                lens_mm=lens_mm,
                lighting=lighting,
                color_preset=color,
                style_preset=style,
                camera_recipe=recipe,
                action=action,
                duration_sec=round(dur, 2),
                characters=characters,
                description=desc[:200],
                direction=direction,
            ))

        # 场次下限：**逐场检查**，不只看总数
        for sid in known_scenes:
            got = per_scene.get(sid, 0)
            if self.fixed_counts:
                expected = self.fixed_counts.get(sid)
                if expected is None:
                    problems.append(f"{sid} 不在固定画布的场次配额内，请核对剧本与画布")
                elif got != expected:
                    problems.append(f"{sid} 固定画布要求 {expected} 镜，实际 {got} 镜，请重新分镜")
            elif got < 2:
                problems.append(f"{sid} 只有 {got} 个镜头（下限 2）")
        return shots, problems


def _breakdown(out: ShotList, shots: Sequence[Shot]) -> dict[str, Any]:
    """与规则桩同口径的统计 —— 下游（与测试）依赖这些键。"""
    from little_crew.agent.roles.script_rules import _digest

    return {
        "shotCount": out.shot_count,
        "totalSeconds": out.total_seconds,
        "bySize": {s: sum(1 for x in shots if x.shot_size == s)
                   for s in {x.shot_size for x in shots}},
        "byMove": {m: sum(1 for x in shots if x.camera_movement == m)
                   for m in {x.camera_movement for x in shots}},
        "digest": _digest(out.episode_id, out.shot_count, out.total_seconds),
    }


def _as_draft(x: Any) -> Any:
    """宽容还原 `ScriptDraft`（黑板可能存过序列化形式）。"""
    from little_crew.agent.roles.script_llm import _as_draft as _d

    return _d(x)


# ---------------------------------------------------------------------------
# 逐场生成（2026-11-03）
# ---------------------------------------------------------------------------

def storyboard_per_scene(call, draft, *, scenes=None):
    """**逐场**调用分镜师，再合并 —— 结构上消灭"输出被截断"。

    ## 为什么要它

    实测（`research/agent-ab/raw.json`，30 组 × 2）：15 条失败里
      · 9 条「S02/S03… 只有 0 个镜头」—— 只写了 S01 就停
      · 6 条「找不到合法 JSON」—— 输出以 `{"shots": [{"sceneId": "S01"` 开头但没闭合
    **一个根因：一次要求 6~8 场 × 每场 4 镜 × 每镜 7 个字段，输出撞上限被截断。**

    修法不是"让模型写短点"，而是**改粒度**：分镜师本来就能处理一场戏，
    是我们一次喂了八场。每场一次调用，**每次输出都短到不可能被截断**。

    ## 为什么不改 `__call__` 内部

    改内部要同时动主流程、场次校验、预算对账 —— 一处错就静默出错。
    这里只在**调用方**循环，`StoryboardArtistLlm` 一行不改：
    它收到的永远是一份"只有一场"的剧本，本来就是它的正常工作范围。

    ## 参数

    `call(sub_draft) -> CallResult`：调用方提供的闭包（封装信封构造）。
    `scenes`：可选，只跑这些场（默认全部）。

    返回合并后的 `CallResult`：**任何一场失败即整体失败** ——
    因为每场都要 ≥2 镜，缺一场的产物不合格。
    """
    import dataclasses

    from little_crew.agent.protocol import CallResult

    want = [s for s in (draft.scenes or ())
            if scenes is None or str(s.get("scene_id") or s.get("id")) in scenes]
    if not want:
        return CallResult.fail("F-OUTPUT-EMPTY", "剧本没有可切分的场次")

    shots, fails, evidence = [], [], []
    designs = {}
    for sc in want:
        sid = str(sc.get("scene_id") or sc.get("id") or "?")
        try:
            sub = dataclasses.replace(draft, scenes=(sc,))
        except Exception:                                    # noqa: BLE001
            # 不是 dataclass 时的兜底：浅拷贝后改 scenes
            import copy as _copy
            sub = _copy.copy(draft)
            object.__setattr__(sub, "scenes", (sc,))
        r = call(sub)
        if not r.ok:
            fails.append(f"{sid}：{getattr(r, 'error_message', '') or '失败'}")
            continue
        sl = (r.output or {}).get("shot.list")
        got = list(getattr(sl, "shots", ()) or ())
        if not got:
            fails.append(f"{sid}：0 镜")
            continue
        shots.extend(got)
        designs.update(getattr(sl, "scene_design", {}))
        evidence.extend(getattr(r, "evidence", ()) or ())

    if fails:
        return CallResult.fail(
            "F-CONSTRAINT-VIOLATED",
            "逐场分镜有场次未通过：" + "；".join(fails[:6]))

    base = None
    for e in evidence:
        if isinstance(e, dict) and "shotCount" in e:
            base = dict(e)
            break
    base = base or {}
    base.update({"shotCount": len(shots), "sceneCount": len(want),
                 "perScene": True})
    out = (evidence and None) or None                              # noqa: F841
    from little_crew.agent.messages import ShotList

    sl = ShotList(
        frm="storyboard_artist", to="*", stage="storyboard",
        episode_id=getattr(draft, "episode_id", ""),
        scene_design=designs,
        shots=tuple(shots),
        total_seconds=round(sum(float(getattr(s, "duration_sec", 0) or 0)
                                for s in shots), 2),
    )
    return CallResult.success(
        {"shot.list": sl, "shot.breakdown": _breakdown(sl, shots)},
        evidence=[base])


SPEC = AgentSpec(
    agent_id="storyboard_artist",
    crew_title="分镜师",
    crew_title_en="Storyboard Artist",
    department=Department.CAMERA,
    stage=Stage.STORYBOARD,
    execution=ExecutionKind.TEXT_LLM,
    capabilities=("shot.list",),
    produces=("shot.list", "shot.breakdown"),
    requires=("script.final", "character.anchor_set", "scene.library"),
    task_profile="script.structured",
    prompt_template="crew.storyboard_artist.v1",
    max_reasoning_steps=4,
    mandatory=True,
    real_world_duty="把剧本拆解为镜头表：**景别 + 运镜**（机位由导演默认/摄影师覆盖）",
    notes="常规镜头 4–30 秒，明确标记的短插镜可从 2 秒起排。执行时另查所选模型的时长范围。",
)

IMPLEMENTATIONS = {"default": StoryboardArtistRules, "llm": StoryboardArtistLlm}
