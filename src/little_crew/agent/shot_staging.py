"""Translate optional, validated blocking into short instructions at the point of use."""
from little_crew.ir.staging import (
    DEPTHS, DISTANCES, EXCHANGE, FACING, LEVELS, PHASES, SIDES, SPACES, TEMPOS, Stage,
)

SPACE_GUIDE = (
    "按需填 direction.stage：marks 数组用 who（出镜人或 propRefs 道具原名）、side(left/center/right)、"
    "depth(near/mid/far)，可加 facing(left/right/front/back)、level(high/low)。"
    "两人距离 distance(near/reach/far)。space 选 negative 留白、frame 框中框、occlusion 遮挡、depth 纵深。不要增设布景。"
    "接戏可写 axis(match 沿轴/reverse 反打/reset 重建) 和 travel:[人名,left或right]，按画面方向。"
    "有动作的 beats 内可选一次 speed(ease_in 加速/ease_out 减速/even 匀速/snap 快起落)限定主运镜时段，"
    "跟拍换人用 track:[原人物,接替人物]，换焦用 focus:[原主体,新主体] 跨 marks 景深。写清交接动作和落幅。"
)
PERFORMANCE_GUIDE = (
    "在有动作的拍内用 acting:[人名,细微表情] 写触发后的一处可见反应，限48字，给迟疑留时间。"
    "有动作的 beats 可标 phase(trigger/prepare/commit/react/settle)、look:[人名,对象或away移开]。"
)
INTERACTION_GUIDE = (
    "日常接触按原文写靠近、接触与承接，保持或松开按实际剧情。先核对空闲的手、持物与支撑侧。"
    "接触拍 action 写发起人的动作，interaction:[发起人,回应人,接触部位,回应人的可见动作]，"
    "部位限24字，回应限80字。只写同框人物，未接触时省略。镜末仍在接触就写进 endState，勿标交锋。"
    "持续接触每镜末填 direction.endContact:[甲名,乙名,甲的部位及动作,乙的部位]，如[甲,乙,额角贴着,右肩]。"
    "同场接续用 continuesPrevious=true。开场另有接触填同格式 startContact，明确分开填 []。瞬间轻拍无需延续。"
)
FIGHT_GUIDE = (
    "双人交锋先填 direction.actionIntent 和 direction.stage.duel:[主动方,应对方]，双方顺序始终不变。"
    "完整交锋写起止状态，direction.beats 连续占满本镜。发力短，回稳接下一动作。收势留一拍，余时给重心转移与反应，勿反复站定。"
    "每拍用 phase 和 exchange:[主动方动作,应对方动作] 代替拍内 action，省略人名。"
    "prepare 交代视线和承重脚，commit 写支点带动肩胯、四肢的路径。相碰时另起一个短 commit 标 keyAction，"
    "仅在 impact 写接触部位与受力方向。下一拍 react 承接惯性，写双方如何卸力、哪只脚先落。"
    "settle 交代距离和主动权变化。转折时用 acting:[人名,可见反应]，写对方变化引起的眼神、下颌或呼吸变化，不重复肢体描述。"
    "按画面重心标 frameOn(pair 双人/exchange 交会处/人名)。全身看落脚，近景看肩胯受力和表情。"
    "机位移动只在一拍标 speed，人物节奏才用 tempo(burst 爆发/slow 慢动作/pause 短停)。闪避、相抵或收手按剧本另排。"
)

# One style cue per annotated shot. No guesses from the text of the scene.
CRAFT = {
    "live_action": ("表情细微，呼吸自然延续", "支撑脚承重，肩胯随重心转动，移步时屈膝缓冲"),
    "game_cg": ("眼神先行，头颈随后跟上", "支点稳定，躯干传力有先后"),
    "anime_3d": ("表情转折清晰，姿态稍后收住", "攻守轮廓错开，关键姿态清楚"),
    "guoman_3d": ("眼神先动，面部肌肉细微跟随", "肩胯带动发力，接触后回收重心"),
    "flat": ("用眼形和姿态变化传情", "预备与发力轮廓对比鲜明"),
}
TRACKING = {"follow", "steadicam", "handheld", "truck_left", "truck_right", "pan_left", "pan_right", "whip_pan"}
TIGHT = {"close", "extreme_close", "reaction"}


def stage_for(shot):
    return Stage.parse(shot.get("direction") or {}, shot.get("characters") or ())


def paired_view(shot):
    d = shot.get("direction") or {}
    return (stage_for(shot).space != "occlusion" and d.get("importance") != "emotion"
            and shot.get("shotSize") not in TIGHT and not shot.get("manualMotion")
            and shot.get("cameraAngle") not in ("pov", "over_shoulder")
            and shot.get("special") not in ("pov", "over_shoulder")
            and (d.get("eyeline") or {}).get("visibility") != "out")


def visible_duel(shot):
    """Keep offscreen, subjective and intentionally occluded shots as authored."""
    d = shot.get("direction") or {}
    paired = bool(stage_for(shot).duel) or (len(shot.get("characters") or ()) == 2
                                           and d.get("actionIntent") in ("contact", "evade", "bind"))
    return paired and paired_view(shot)


def recovery_window(shot, beats, *, synced_performance=False):
    """Locate a continuous change of weight on the rendered clock. Never infer a hit."""
    d = shot.get("direction") or {}
    event = d.get("actionIntent")
    # Older paired performance clips may have a sync marker but no event type.
    # Keep their timing useful without assigning an attacker or a contact outcome.
    if not (event == "contact" or (not event and synced_performance)):
        return None
    if (not paired_view(shot) or shot.get("cutOnAction")
            or shot.get("shotSize") not in ("full", "medium_full", "long", "wide", "two_shot")
            or shot.get("cameraMovement") in ("slow_motion", "fast_cut")
            or shot.get("special") in ("bullet_time", "slow_motion", "jump_cut", "fast_cut", "match_cut")
            or len(shot.get("characters") or ()) != 2):
        return None
    markers = [i for i, b in enumerate(beats) if b.get("keyAction")]
    if len(markers) != 1 or markers[0] + 1 >= len(beats):
        return None
    key, after = beats[markers[0]:markers[0] + 2]
    if (not key.get("action") or not after.get("action") or key["endSec"] != after["startSec"]
            or (key["endSec"] - key["startSec"] < .6 and not after.get("phase") and not synced_performance)
            or key.get("tempo") in ("slow", "pause") or key.get("phase") not in (None, "commit")
            or after.get("phase") not in (None, "react", "settle")
            or (not event and any(b.get("line") for b in beats))):
        return None
    mid = (key["startSec"] + key["endSec"]) / 2
    return dict(targetSec=round(mid, 3), releaseSec=round((mid + key["endSec"]) / 2, 3),
                responseSec=round(after["startSec"] + min(.5, (after["endSec"] - after["startSec"]) / 2), 3))


def fight_gaps(shot):
    """Check the storyboard artist's complete two-person contact shot, not inserts or locked slates."""
    d = shot.get("direction") or {}
    duration = shot.get("durationSec") or 0
    if (duration < 4 or not paired_view(shot)
            or len(shot.get("characters") or ()) != 2
            or (d.get("sceneView") or {}).get("authored") or d.get("continuesPrevious")
            or shot.get("shotSize") not in ("full", "medium_full", "two_shot")
            or shot.get("special") in ("fast_cut", "jump_cut", "match_cut", "slow_motion", "bullet_time")
            or shot.get("cameraMovement") in ("fast_cut", "slow_motion")):
        return []
    beats = [b for b in d.get("beats", ()) if b.get("action") or b.get("exchange")]
    if not beats:
        return ["双人动作缺少 direction.beats，请按转折写出可见动作"]
    # An explicit impact warrants a recovery check even when the artist omitted
    # the outcome label. Never turn an evasion or a sustained bind into a hit.
    impact = any(b.get("keyAction") and b.get("impact") for b in beats)
    if shot.get("cutOnAction") or not (d.get("actionIntent") == "contact"
                                       or (not d.get("actionIntent") and impact)):
        return []
    issues = []
    duel = stage_for(shot).duel
    if not duel:
        return ["请用 stage.duel 标明交锋双方，再分别写攻守动作"]
    if not d.get("startState") or not d.get("endState"):
        issues.append("请补起势和收势状态")
    keys = [i for i, b in enumerate(beats) if b.get("keyAction")]
    if len(keys) != 1:
        return issues + ["请用 keyAction 标出唯一交会拍"]
    i = keys[0]
    key = beats[i]
    if not i or not any(b.get("phase") == "prepare" for b in beats[:i]):
        issues.append("交会前补 prepare，写谁先换重心、对方如何察觉")
    if not all(name in key.get("action", "") for name in duel) or not key.get("impact"):
        issues.append(f"{key['startSec']:g} 秒补双方动作和 impact，写明接触部位与受力方向")
    if i + 1 == len(beats) or beats[i + 1].get("phase") != "react":
        issues.append(f"{key['endSec']:g} 秒后补 react，写双方如何卸力和恢复支撑")
    elif not all(name in beats[i + 1].get("action", "") for name in duel):
        issues.append(f"{key['endSec']:g} 秒后补齐攻守双方的回收动作")
    if 4 <= duration <= 6 and len(beats) < 5 and key.get("tempo") not in ("pause", "slow"):
        issues.append("完整交锋请分开写预备、发力、交会、卸力、收势")
    if not any(b.get("acting") for b in beats):
        issues.append("在转折处补 acting，写眼神或呼吸变化")
    if not any(b.get("frameOn") or b.get("track") or b.get("focus") for b in beats):
        issues.append("用 frameOn 指明交会或反应时画面跟谁")
    cursor = 0
    for b in beats:
        if b["startSec"] > cursor:
            issues.append(f"{cursor:g}–{b['startSec']:g} 秒缺动作衔接")
        cursor = b["endSec"]
    if cursor < duration:
        issues.append(f"{cursor:g}–{duration:g} 秒补收势或明确留白")
    return issues


def opening_cue(shot):
    """Never fill in the missing side of a POV, close-up or off-screen exchange."""
    stage = stage_for(shot)
    d = shot.get("direction") or {}
    if (shot.get("manualMotion") or shot.get("shotSize") in TIGHT
            or shot.get("cameraAngle") in ("pov", "over_shoulder")
            or shot.get("special") in ("pov", "over_shoulder")
            or (d.get("eyeline") or {}).get("visibility") == "out"):
        return ""
    parts = [SPACES[stage.space]] if stage.space else []
    for m in stage.marks[:4]:
        parts.append(m.who + "居" + SIDES[m.side] + DEPTHS[m.depth] +
                     LEVELS.get(m.level, "") + FACING.get(m.facing, ""))
    if stage.distance:
        parts.append("两人" + DISTANCES[stage.distance] if len(shot.get("characters") or ()) == 2
                     else "与".join(stage.duel) + DISTANCES[stage.distance])
    return "，".join(parts)


def style_cue(shot, beats):
    d = shot.get("direction") or {}
    if shot.get("manualMotion") or not shot.get("characters") or not any(b.get("phase") for b in beats):
        return ""
    style = shot.get("stylePreset")
    if style in ("new_chinese", "oriental_ink", "korean_webtoon", "retro_opera", "guofeng_anime"):
        style = "flat"
    if not isinstance(style, str) or style not in CRAFT:
        return ""
    if isinstance(d.get("actionIntent"), str) and d["actionIntent"] in EXCHANGE:
        if (shot.get("shotSize") in TIGHT | {"medium_close", "medium"} or d.get("importance") == "emotion"
                or shot.get("cameraAngle") in ("pov", "over_shoulder")
                or (d.get("eyeline") or {}).get("visibility") == "out"):
            return ""
        if not stage_for(shot).duel:
            return ""
        if style == "live_action" and shot.get("shotSize") == "medium_full":
            return "肩胯随重心转动，手臂随躯干发力"
        return CRAFT[style][1]
    return CRAFT[style][0] if shot.get("shotSize") in TIGHT | {"medium", "medium_close"} else ""


def beat_cue(beat, shot, cue, *, referenced=False):
    """Use the task beat's interval. Never add a second motion, attack or extra time."""
    if shot.get("manualMotion") or not beat.get("action"):
        return ""
    d = shot.get("direction") or {}
    parts = []
    if look := beat.get("look"):
        actor, target = look
        eye = d.get("eyeline") or {}
        outside = eye.get("visibility") == "out" and target == eye.get("target")
        parts.append(actor + ("移开视线" if target == "away" else "看向" + ("画外" if outside else "") + target))
    if focus := beat.get("focus"):
        parts.append("焦点从" + "转至".join(focus))
    if referenced:
        return "，".join(parts)
    if (beat.get("track") and cue.get("move") in TRACKING and cue["startSec"] <= beat["startSec"]
            and beat["endSec"] <= cue["endSec"]):
        parts.append("从跟随" + "转跟".join(beat["track"]))
    if beat.get("keyAction"):
        stage = stage_for(shot)
        if (stage.duel and d.get("importance") != "emotion" and shot.get("shotSize") not in TIGHT
                and shot.get("cameraAngle") not in ("pov", "over_shoulder")
                and (d.get("eyeline") or {}).get("visibility") != "out"):
            if not all(name in beat["action"] for name in stage.duel):
                parts.append(f"{stage.duel[0]}主动，{stage.duel[1]}应对")
            event = d.get("actionIntent")
            if isinstance(event, str) and event in EXCHANGE and not beat.get("impact"):
                parts.append("相碰" if event == "contact" and shot.get("cutOnAction") else EXCHANGE[event])
        if (beat.get("tempo") and not shot.get("cutOnAction")
                and cue.get("move") not in ("slow_motion", "fast_cut")
                and shot.get("special") not in ("bullet_time", "slow_motion", "fast_cut", "jump_cut")):
            parts.append(TEMPOS[beat["tempo"]])
    if beat.get("phase") and not beat.get("tempo") and beat["phase"] not in ("commit", "trigger", "prepare") and not stage_for(shot).duel:
        parts.insert(0, PHASES[beat["phase"]])
    return "，".join(p for p in parts if p not in beat["action"])


def performance_details(beat, shot):
    """Authored performance survives reference input. Framing never starts another move."""
    parts = []
    if touch := beat.get("interaction"):
        lead, partner, point, response = touch
        if point not in beat["action"]:
            parts.append(f"{lead}与{partner}接触部位为{point}")
        # An exchange can already include the partner's reaction. Keep its new
        # second clause, without performing the first action twice.
        lead_in, sep, rest = response.partition("，")
        if sep and lead_in and (partner + lead_in if not lead_in.startswith(partner) else lead_in) in beat["action"]:
            response = rest
        if response and response not in beat["action"]:
            parts.append(response if response.startswith(partner) else partner + response)
    if beat.get("impact") and beat["impact"] not in beat["action"]:
        parts.append(beat["impact"])
    if acting := beat.get("acting"):
        actor, change = acting
        if change not in beat["action"] and not (touch and actor == touch[1] and change in touch[3]):
            parts.append(change if change.startswith(actor) else actor + change)
    if (subject := beat.get("frameOn")) and paired_view(shot):
        parts.append({"pair": "双人同框", "exchange": "画面重心在交会处"}.get(subject, "画面重心在" + subject))
    return "，".join(parts)


def gaze_changed(direction):
    """An opening gaze is no longer evidence after the actor looks elsewhere."""
    eye = direction.get("eyeline") or {}
    for beat in direction.get("beats") or ():
        look = beat.get("look") if isinstance(beat, dict) else None
        if (isinstance(look, (tuple, list)) and len(look) == 2
                and look[0] == eye.get("character") and look[1] != eye.get("target")):
            return True
    return False


def continuity_notes(previous, shot):
    """Advisory only. Compare a continuous pair on the same axis with known travel."""
    left, right = stage_for(previous), stage_for(shot)
    before, after = previous.get("direction") or {}, shot.get("direction") or {}
    if (after.get("continuesPrevious") is not True or not shot.get("sceneId")
            or previous.get("sceneId") != shot["sceneId"] or right.axis == "reset"):
        return []
    notes = []
    from little_crew.agent.shot_flow import closing_marks
    final = closing_marks(before, previous.get("characters") or ())
    if right.axis == "match" and (final or (not left.travel and not left.duel)):
        old = ({m["who"]: m["side"] for m in final} if final else
               {m.who: m.side for m in left.marks if m.side in ("left", "right")})
        swaps = [m.who for m in right.marks if m.side in ("left", "right")
                 and m.who in old and old[m.who] != m.side]
        if len(swaps) >= 2 and len({old[name] for name in swaps}) == 2:
            notes.append("沿轴切镜时人物左右对调，请核对走位或标明反打。")
    if right.axis == "match" and left.travel and right.travel and left.travel[0] == right.travel[0]:
        if left.travel[1] != right.travel[1]:
            notes.append(f"{right.travel[0]}沿轴移动方向改变，请核对转身或换边。")
    if right.axis in ("match", "reverse") and not gaze_changed(before):
        a, b = before.get("eyeline") or {}, after.get("eyeline") or {}
        if (a.get("character") and a.get("target") and a.get("character") == b.get("target")
                and a.get("target") == b.get("character") and a.get("side") in ("left", "right")
                and a["side"] == b.get("side")):
            notes.append(("反打" if right.axis == "reverse" else "沿轴切镜") + "的两人视线同向，请核对对视关系。")
        elif (right.axis == "match" and a.get("character") and a.get("target")
              and (a["character"], a["target"]) == (b.get("character"), b.get("target"))
              and {a.get("side"), b.get("side")} == {"left", "right"}):
            notes.append(f"{a['character']}沿轴看同一目标时视线反向，请核对画面左右。")
    return notes
