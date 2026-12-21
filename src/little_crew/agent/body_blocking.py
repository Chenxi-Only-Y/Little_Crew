"""Turn beat annotations into bounded blocking cues, never new shots or paid calls."""
from __future__ import annotations

import re

# Legacy storyboards may only have an interaction or an action. Do not infer
# anatomy from screen coordinates or turn dialogue into stage instructions.
_RULES = (
    ("rise", r"起身|站起|坐着起立|离开座面"),
    ("sit", r"坐下|落座|坐回"),
    ("embrace", r"搂住|搂肩|揽住|揽肩|环住.*肩"),
    ("lean", r"靠上.*肩|靠到.*肩|额角触到|头靠在"),
    ("join", r"摊开.*掌|握住.*手|手放上去|伸手牵"),
    ("screen", r"屏幕.*(?:步数|显示|数字)|手机.*(?:步数|金额)"),
)
_VIEWS = {
    "embrace": ("斜前方双人中景", "抬肘绕过肩线，手掌落稳后对方再靠近"),
    "lean": ("侧前方双人近景", "承接一侧先沉肩，头部接触后停稳"),
    "join": ("斜侧看清两手", "先摊掌，指尖相触后再合握"),
    "rise": ("侧面中全景", "脚掌承重，身体前倾后离座，再迈步"),
    "sit": ("侧面中全景", "双脚支撑，屈膝下沉，接触座面再卸力"),
    "step": ("侧面全景", "支撑脚踩稳，重心移过再换脚"),
    "screen": ("屏幕特写", "屏幕平稳朝向镜头，手指让开信息区"),
    "exchange": ("斜侧双人全景", "保持攻守轮廓分离，接触后再转移重心"),
}
# A lamp behind the actors or a street behind a bench says nothing about the camera.
_BACK = re.compile(
    r"背影|背后看|背(?:对|向)(?:着)?(?:镜头|摄影机)|"
    r"(?:机位|摄影机|镜头|切到|切至)(?:位于|在|设在|移至|从)?[^，。；、\n]{0,8}(?:斜后方?|后方)(?!方|照|打光|光源)|"
    r"(?:斜后|后方)(?:侧|方)?(?:机位|视角|拍摄|取景|跟拍|看向|拍向|拍两人)"
)
_VIEW = re.compile("正面|侧面|斜前|侧前|正后|背影|斜后|背后看|后方|过肩|主观|俯视|仰视")
_HAND = {"left": "左手", "right": "右手", "both": "双手"}
_PATH = {
    "embrace": ("让出背后空间", "抬肘绕肩", "手掌落稳"),
    "lean": ("承接侧稳住", "头部靠近", "接触后停稳"),
    "join": ("摊掌", "指尖相触", "合握"),
    "rise": ("脚掌着地", "重心前移", "离座站稳"),
    "sit": ("脚掌支撑", "屈膝下沉", "座面承重"),
    "step": ("支撑脚着地", "重心移过", "换脚落稳"),
    "exchange": ("双方准备", "交会", "落脚与反应"),
}


def _legacy(beat):
    action = beat.get("action", "")
    if re.search("不再|没有|不要|并未|未曾|试图|假装|不肯|未能|没能|不愿|[没不](?:站|起|坐|握|搂)", action):
        return ""
    return next((kind for kind, pattern in _RULES if re.search(pattern, action)), "")


def plan(shot, part, *, anchored=False, referenced=False, model=""):
    """Use the compiled (possibly paired or rescaled) clock, not authoring seconds."""
    direction = shot.get("direction") or {}
    stage = part["shot"].get("stage", {})
    marks = {m["who"]: m for m in stage.get("marks", [])}
    opening = str(shot.get("description") or "") + str(direction.get("startState") or "")
    fixed = bool(anchored or referenced or shot.get("manualMotion"))
    warnings, events, cues = [], [], []
    supports = {}
    for beat in part["taskBeats"]:
        interaction = beat.get("interaction") or []
        path = beat.get("bodyPath")
        if path:
            actor, kind, side, support, clearance = path
        else:
            kind = "exchange" if stage.get("duel") and beat.get("keyAction") else _legacy(beat)
            if not kind:
                continue
            actor = interaction[0] if interaction else ""
            side, support, clearance = "", "", ""
        start, end = beat["startSec"], beat["endSec"]
        event = dict(kind=kind, startSec=start, endSec=end, actor=actor, side=side,
                     support=support, clearance=clearance, source="authored" if path else "inferred")
        if interaction:
            event.update(partner=interaction[1], target=interaction[2])
        events.append(event)
        if kind in _PATH:
            event["path"] = list(_PATH[kind])
        if actor and path:
            if actor in supports and support != supports[actor]:
                warnings.append(f"{actor}前一动作结束后的支点与本拍不一致，请核对中间的转移。")
            if kind == "rise" and support == "floor":
                warnings.append(f"{actor}起身前已在地面承重，请核对是否已经离座。")
            if kind in ("sit", "rise", "step"):
                supports[actor] = event["endSupport"] = "seat" if kind == "sit" else "floor"
            else:
                supports.pop(actor, None)
        if kind == "screen":
            warnings.append("精确数字和界面文字建议后期叠加，保留干净屏幕。")
        if interaction:
            if stage.get("distance") == "far" and beat is part["taskBeats"][0] and not stage.get("travel"):
                warnings.append("开场相距较远，接触前先交代靠近过程。")
            if actor and actor != interaction[0]:
                warnings.append("用力人与接触发起人不一致，请核对动作分工。")
            source, other = (marks.get(who, {}) for who in interaction[:2])
            if (kind == "embrace" and side in ("left", "right") and source.get("facing") in ("front", "back")
                    and source["facing"] == other.get("facing") and source["depth"] == other["depth"]
                    and {source["side"], other["side"]} == {"left", "right"}):
                near = other["side"] if source["facing"] == "back" else source["side"]
                if side != near and not stage.get("travel"):
                    warnings.append(f"{actor}的{_HAND[side]}在远侧，先转身或核实是否改用{_HAND[near]}。")
            if side in _HAND and any(h.get("character") == actor and (side == "both" or h.get("hand") in (side, "both"))
                                     for h in direction.get("startHoldings") or () if isinstance(h, dict)):
                warnings.append(f"核对{actor}{_HAND[side]}的持物，接触前先腾出手。")
        if clearance == "tight":
            warnings.append(f"{actor}活动空间不足，先让出动作路径或调整站位。")
        if kind == "rise" and support == "none":
            warnings.append("起身缺少支点，确认脚掌落地或安排扶手。")
        if kind == "exchange" and not referenced and not anchored:
            warnings.append("复杂对练请先核对双方距离与落脚点。")
        if kind == "exchange":
            continue  # The fight compiler owns its camera and acting.
        cue = _VIEWS[kind][1]
        if kind == "embrace":
            seated = support == "seat" or "椅" in opening or shot.get("action") == "sit"
            touch = direction.get("startContact") or []
            leaning = (len(touch) == 4 and interaction and touch[:2] == [interaction[1], actor]
                       and "肩" in touch[3] and re.search("额|头|脸|靠", touch[2]))
            if seated or side in ("left", "right") or clearance == "tight":
                arm = {"left": "左臂", "right": "右臂"}.get(side, "")
                release = f"{touch[0]}略抬头，" if leaning else ""
                space = "两人稍离椅背，" if seated else "先让出背后空隙，" if clearance == "tight" else ""
                cue = f"{release}{space}{actor}{arm}抬肘绕过肩线，前臂贴背，手掌落稳"
        if not fixed and len(cues) < 2 and cue not in beat["action"]:
            cues.append(f"{start:g} 秒{cue}")
    if not events:
        return {}
    kinds = {e["kind"] for e in events}
    primary = next(k for k in ("rise", "sit", "embrace", "join", "lean", "step", "exchange", "screen") if k in kinds)
    view = _VIEWS[primary][0]
    back = bool(_BACK.search(opening) or any(m.get("facing") == "back" for m in marks.values()))
    if back and primary in ("rise", "sit", "embrace", "join"):
        warnings.append(f"后方机位可能遮挡接触或支点，建议改用{view}。")
    if primary in ("rise", "sit", "step") and shot.get("shotSize") in ("close", "medium_close", "extreme_close"):
        warnings.append("近景看不到下肢承重，需验证落脚时可改侧面中全景。")
    if len(events) >= 3 and part["endSec"] - part["startSec"] < 4:
        warnings.append("短时间内连续变换支点，优先保留接触与落稳，简化次要动作。")
    locked = (fixed or bool(_VIEW.search(opening)) or bool(marks)
              or shot.get("cameraAngle") not in (None, "", "eye_level"))
    if "h3" in model.lower() and not fixed and len(cues) > 1:
        cues = cues[:1]
        warnings.append("本镜有多段接触，H3 优先说明首个动作路径，其余沿用原节拍。")
    if not locked and cues and primary != "exchange":
        cues.insert(0, {"rise":"侧面取景", "sit":"侧面取景", "lean":"侧前方取景", "embrace":"斜前方取景",
                         "step":"侧面取景", "join":"斜侧看清两手", "screen":"对准屏幕"}[primary])
    return dict(shotId=part["shot"]["shotId"], events=events, view=view,
                sourcePolicy="motion" if referenced else "first-frame" if anchored else "text",
                mode="reference" if referenced else "frame" if anchored else "preserve" if locked else "auto",
                cue="。".join(cues), warnings=list(dict.fromkeys(warnings)))
