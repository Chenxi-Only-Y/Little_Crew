"""按已有生产岗位分发导演技能。只读结构化信号，不从素材加载工具或可执行指令。"""
from __future__ import annotations

from dataclasses import dataclass

from little_crew.ir.motion import FORMATION_COUNTS, digest, valid_formation
from little_crew.ir.staging import EXCHANGE
from little_crew.agent.scene_design import LENGTH, PROGRESSION, plan_scenes, scene_notes
from little_crew.agent import shot_staging


@dataclass(frozen=True)
class Skill:
    owner: str
    title: str
    guide: str


# Distilled from docs/skill-preview. Packaged with the app, independent of the docs tree.
SKILLS = {
    "direct-episode": Skill("producer", "整集视点",
        "从结尾可见的变化倒推各场焦点，保留原文留白。追逐、舞蹈或交锋场可在该场加 staging=action，表演为主加 staging=performance，其他省略。"),
    "plan-scene-beats": Skill("storyboard_artist", "场内节奏",
        "先定观众跟谁看，场内变化可在同镜完成。以下是可选节拍，不逐项分镜。锁定的原句、机位、出镜范围与配额优先。"
        "把完成同一次变化的相邻镜头归为一组，在 direction.shotGroup 复用短标题。切点交给动作、视线或声音。"
        "原文有反复的动作或构图时，首次及呼应镜用相同的 direction.visualMotif 短语。"
        "呼应镜写 compositionIntent=echo，keep 写保留的画面关系，reveal 写这次的变化，落实到起幅或节拍。换场重新建位。"),
    "direct-performance": Skill("storyboard_artist", "人物表演",
        "表情写可见的先后，如目光抬起、嘴角稍后才动。听者特写保留画外人。" + shot_staging.PERFORMANCE_GUIDE),
    "block-ensemble": Skill("storyboard_artist", "多人走位",
        "按关系选开场站位，startState 写清谁在前后、谁留在画外。换边交代路径，局势变化用间距或高低表现。"),
    "choreograph-action": Skill("storyboard_artist", "动作表演",
        "交锋分清相碰与错开，追逐交代缺口与去向。特效由剧本决定。仅在关键变化所在的一拍标 beats[].keyAction=true。" + shot_staging.FIGHT_GUIDE),
    "design-camera": Skill("camera_operator", "机位与运镜",
        "按视线高度定俯仰。人物位移、前后景换焦能揭示关系时保留静止，每镜一条主运镜。"),
    "shoot-action": Skill("camera_operator", "动作摄影",
        "贴近追逐主体的高度看路线。交锋先读双方距离，局部看接触或空隙，回到同框看重心与高低变化。"),
    "stage-light": Skill("gaffer", "空间与光线",
        "换机位沿用场地中的主光方位，为关键动作留出可见区，保留合理遮挡与暗部。"),
    "match-action": Skill("continuity_supervisor", "动作接戏",
        "沿用持物与未完动作。换边核对交叉路径或新视点，按人物与地标认位。换场或跳时重新判断。"),
    "assess-shot": Skill("camera_operator", "可行性检查",
        "保留锁定条件，指出时间、机位或可见范围的冲突，不自行拆镜或增加任务。"),
    "plan-short-insert": Skill("storyboard_artist", "短镜安排",
        "保留原镜号和剪辑时长，可考虑在较长素材中预留剪点，先核对模型范围。"),
    "compile-motion": Skill("camera_operator", "镜头指令",
        "只把本镜的起落、动作和运镜交给生成模型。"),
    "edit-reaction": Skill("film_editor", "反应与剪点",
        "根据实片可见的动作落点、反应与对白留量，未看到的时间点不作剪点依据。"),
    "review-visible-action": Skill("review_board", "动态审片",
        "按采样时间报告可见变化。光效或遮挡处只记前后状态，力度偏好仅作建议。"),
}
ACTION_INTENTS = {**EXCHANGE, "chase": "追逐", "dance": "舞蹈"}


@dataclass(frozen=True)
class ActionCraft:
    wide: str
    detail: str
    review: str


# One cue for the visible scale. Review questions never enter the generation prompt.
ACTION_CRAFT = {
    "contact": ActionCraft("受力一侧顺势卸力，重心随之转移。", "接触点短促承力。",
                           "能否看清接触点和随后分离？只有分离画面不能证实命中。"),
    "bind": ActionCraft("相抵处保持受力，重心承压。", "相抵处保持受力。",
                        "比较前后两帧的支点和相抵位置，单帧重叠无法确认持续受力。"),
    "evade": ActionCraft("错开时保留空隙，顺势让过。", "交错处留一线空隙。",
                         "看清来势和对应的避让了吗？只看到换位不能证实闪避，遮挡时接触与否待核。"),
    "stop": ActionCraft("主动收住，余势晚停。", "主动收住，呼吸稍后平复。",
                        "区分主动停住和受力中断，画面不足时保留疑问。"),
    "chase": ActionCraft("借沿途参照看清距离变化。", "保留前进方向的空隙。",
                         "借同一地标核对去向与间距，短暂遮挡后核对重现位置。"),
}
FORMATIONS = {
    "duel": ("双人对峙", "双方轮廓分明，中间留出交锋空间。"),
    "depth": ("前后错位", "前后层错开，近侧轮廓让出远处的视线目标。"),
    "triangle": ("三角呼应", "三人分居三角，视线交点留空。"),
    "line": ("并肩列阵", "横向并列，各人的主要轮廓彼此分开。"),
    "surround": ("围合", "外围人物围出中心，近侧留观察缺口。"),
}
STAGING = ("action", "performance")
REVISION = "directing/v2-" + digest(dict(skills={k: vars(v) for k, v in SKILLS.items()}, scene=(PROGRESSION, LENGTH),
                                        staging=(shot_staging.SPACE_GUIDE, shot_staging.INTERACTION_GUIDE, shot_staging.CRAFT),
                                        events=ACTION_INTENTS, craft={k: vars(v) for k, v in ACTION_CRAFT.items()},
                                        formations=FORMATIONS, counts=FORMATION_COUNTS))[:12]


def formation_cue(shot):
    """One opening cue only. Tight framing, existing blocking and offscreen targets win."""
    d = shot.get("direction") or {}
    key = d.get("formation")
    if shot_staging.stage_for(shot).marks:
        return ""
    if not valid_formation(key, shot.get("characters") or ()):
        return ""
    if (shot.get("shotSize") not in ("medium", "medium_full", "full", "long", "extreme_long", "wide", "extreme_wide")
            or shot.get("cameraAngle") in ("pov", "over_shoulder")
            or shot.get("special") in ("pov", "over_shoulder")
            or (d.get("eyeline") or {}).get("visibility") == "out"
            or d.get("continuesPrevious") is True):
        return ""
    return FORMATIONS[key][1]


def guide(role, key):
    skill = SKILLS[key]
    if role != skill.owner:
        raise ValueError(f"{role} 不能以 {skill.owner} 的身份调用 {key}")
    return skill.guide


def storyboard_notes(scenes, budgets, designs=None):
    """一次分镜请求只带当前批次需要的建议。同类场次合并，场次编号限定作用域。"""
    groups = {}
    if designs is None:
        designs = plan_scenes(scenes, budgets, {})
    interactive = []
    formations = set()
    for scene in scenes:
        sid = str(scene.get("scene_id") or scene.get("id") or "?")
        budget = budgets.get(sid) or {}
        mode = budget.get("staging") or scene.get("staging")
        keys = []
        if mode == "action" or designs.get(sid, {}).get("strategy") == "action":
            keys.append("choreograph-action")
        elif len(scene.get("characters") or ()) >= 2:
            interactive.append(sid)
        if mode == "performance" or budget.get("role") == "抒情" or scene.get("dialogue") or scene.get("characters"):
            keys.append("direct-performance")
        count = len(scene.get("characters") or ())
        if count > 1:
            keys.append("block-ensemble")
            # A scene can contain smaller subsets of the cast in individual shots.
            formations.update(k for k, (low, _) in FORMATION_COUNTS.items() if low <= count)
        for key in keys:
            groups.setdefault(key, []).append(sid)
    notes = [guide("storyboard_artist", "plan-scene-beats")]
    notes.extend(scene_notes(designs))
    if interactive:
        notes.append("、".join(interactive) + "　" + shot_staging.INTERACTION_GUIDE)
    if groups:
        notes.append(shot_staging.SPACE_GUIDE)
    for key, ids in groups.items():
        note = guide("storyboard_artist", key)
        if key == "block-ensemble":
            choices = "、".join(f"{k} {label}" for k, (label, _) in FORMATIONS.items() if k in formations)
            note += f" 多人同框按需填 direction.formation（{choices}），已有站位或接戏时省略。"
        notes.append(f"{'、'.join(ids)}　{note}")
    return notes


def short_notice(seconds, minimum):
    if seconds >= minimum:
        return ""
    return guide("storyboard_artist", "plan-short-insert")


def resolve(shot, cue, *, anchored=False, referenced=False, issues=()):
    """Decide which lenses to apply. No model dispatch, costs or approval authority."""
    d = shot.get("direction") or {}
    cast = shot.get("characters") or ()
    eye = d.get("eyeline") or {}
    event = d.get("actionIntent")
    action = event in ACTION_INTENTS or shot.get("action") in ("run", "recoil")
    reaction = d.get("importance") == "emotion" or shot.get("shotSize") == "reaction"
    offscreen = eye.get("visibility") == "out"
    selected = ["compile-motion"]
    notes = list(cue.get("decisions", []))
    suppress_special = False
    special = shot.get("special")
    move = cue.get("move")
    if ((move == "static" and special in ("handheld", "bullet_time"))
            or (move == "long_take" and special in ("fast_cut", "jump_cut"))
            or (move == "fast_cut" and special == "long_take")):
        notes.append(f"特殊镜头 {special} 与主运镜 {move} 冲突，仅编译主运镜。")
        suppress_special = True
    hints = []
    if cue:
        selected.append("design-camera")
    if d.get("continuesPrevious") is True:
        selected.append("match-action")
    if d.get("openingLight") or shot.get("lighting"):
        selected.append("stage-light")
    if cast and (reaction or any(b.get("phase") or b.get("look") for b in d.get("beats", ()))):
        selected.append("direct-performance")
    if offscreen:
        if eye.get("target") in cast:
            notes.append("画外目标也在出镜名单中，请核对人物范围。")
        elif not anchored:
            hints.append("画外视线目标留在画外。")
    elif len(cast) > 1:
        selected.append("block-ensemble")
    if action:
        selected.append("choreograph-action")
        if offscreen or reaction:
            notes.append("保留反应镜的出镜范围，不追加双人交锋机位。")
        else:
            selected.append("shoot-action")
            if craft := ACTION_CRAFT.get(event):
                actions = [b for b in d.get("beats", ()) if isinstance(b, dict) and b.get("action")]
                detail = shot.get("shotSize") in ("medium_close", "close", "extreme_close")
                if not actions:
                    notes.append("缺少可见动作节拍，仅保留已有描述，不推断接触时机。")
                elif referenced:
                    notes.append("动作与节奏沿用参考视频，省略自动表演建议。")
                elif any(b.get("tempo") or (b.get("keyAction") and shot_staging.stage_for(shot).duel)
                         for b in actions):
                    notes.append("沿用关键拍调度，不追加停顿或收势。")
                elif len(actions) >= 3 and any(b.get("keyAction") for b in actions[1:-1]):
                    notes.append("关键动作前后已有表演节拍，沿用原节奏。")
                elif shot.get("cutOnAction") and event in ("contact", "stop"):
                    notes.append("动作中切镜，收势交给后续镜头。")
                else:
                    hints.append(craft.detail if detail else craft.wide)
    if not hints and not action and not anchored and not reaction and not referenced and (opening := formation_cue(shot)):
        hints.append(opening)
    if hints and shot.get("manualMotion"):
        notes.append("保留用户补充的镜头指令，省略自动表演建议。")
        hints = []
    if notes or issues:
        selected.append("assess-shot")
    skills = [dict(id=k, role=SKILLS[k].owner, title=SKILLS[k].title, guide=SKILLS[k].guide)
              for k in selected]
    return dict(version=REVISION, skills=skills, decisions=notes, hints=hints, suppressSpecial=suppress_special)
