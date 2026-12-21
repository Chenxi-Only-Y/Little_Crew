"""Optional performance and edit marks. Only project what the storyboard actually records."""
from __future__ import annotations

import re

from little_crew.ir.staging import DEPTHS, SIDES, Stage


def closing_marks(direction, cast):
    """Only use a complete, unambiguous pair of actor marks at a cut."""
    rows = direction.get("endMarks")
    if not isinstance(rows, list) or len(rows) != 2:
        return []
    marks = Stage.parse({"stage": {"marks": rows}}, cast).marks
    if {m.side for m in marks} != {"left", "right"}:
        return []
    return [dict(who=m.who, side=m.side, depth=m.depth, **({"facing": m.facing} if m.facing else {}))
            for m in marks]


def performance_warnings(shot, beats, offset=0):
    """Advisory only. The artist retains control over cuts, timing and contact."""
    d = shot.get("direction") or {}
    yield from _acting_notes(shot, beats, offset)
    move = shot.get("cameraMovement")
    trigger = d.get("moveOnBeat")
    if type(trigger) is int and not shot.get("manualMotion"):
        if move in ("static", "fast_cut", "long_take", "slow_motion", "whip_pan"):
            yield f"{offset:g} 秒处主运镜无法跟随第 {trigger} 拍启动，请核对机位或移除起动标记"
        elif not 1 <= trigger <= len(beats) or not beats[trigger - 1].get("action"):
            yield f"{offset:g} 秒处运镜指定的第 {trigger} 拍没有可跟随的动作"
        # A speed curve on the requested beat starts at that exact beat.
        elif any(b.get("track") or (b.get("speed") and (n != trigger or shot.get("cutOnAction")))
                 for n, b in enumerate(beats, 1)):
            yield f"{offset:g} 秒处已有变速或跟拍交接，第 {trigger} 拍的运镜起动标记不会生效"
    if shot.get("cutOnAction") and beats and not shot.get("manualMotion"):
        last = max((b["endSec"] for b in beats if b.get("action")), default=None)
        if last is not None and beats[-1]["endSec"] - last >= 1:
            yield f"{offset + last:g} 秒后只剩声音或对白，请核对动作切点"
    for beat in beats:
        if beat["endSec"] - beat["startSec"] > 1.5:
            continue
        action = beat.get("action", "")
        if (re.search(r"起身|站起来|站稳|站起|坐下|蹲下", action)
                and re.search(r"牵|伸手|伸出|迈步|走向|转身", action)
                and re.search(r"睁眼|睁开|抬头|松开|离开|回头", action)):
            yield f"{offset + beat['startSec']:g} 秒处短拍同时安排反应、重心变化和后续动作，建议将最后一个动作移到下一拍"
    contact = d.get("startContact")
    if not (isinstance(contact, list) and len(contact) == 4 and all(isinstance(v, str) for v in contact)):
        return
    actor, other, gesture, point = contact
    if point not in ("左肩", "右肩") or not re.search(r"额|头|脸|鬓", gesture):
        return
    stage = Stage.parse({"stage": d.get("stage")}, shot.get("characters") or ())
    marks = {m.who: m for m in stage.marks}
    a, b = marks.get(actor), marks.get(other)
    if (not a or not b or a.depth != b.depth or {a.side, b.side} != {"left", "right"}
            or a.facing != b.facing or a.facing not in ("front", "back")):
        return
    near = "左肩" if (b.side == "left") == (b.facing == "front") else "右肩"
    if near != point:
        yield f"{offset:g} 秒处按并肩站位，{actor}更靠近{other}的{near}，请核对接触侧与朝向"


def _acting_notes(shot, beats, offset):
    """Advisories only. Preserve authored silence, dialogue timing and deliberate holds."""
    d = shot.get("direction") or {}
    if (not beats or shot.get("manualMotion") or shot.get("locked") or d.get("locked")
            or (d.get("sceneView") or {}).get("authored")):
        return
    for b in beats:
        if (face := b.get("acting")) and not face_visible(shot, face[0]):
            yield f"{offset + b['startSec']:g} 秒处看不清{face[0]}的表情，可用肩背或手部动作传达反应。"
    if not d.get("actionIntent") or shot.get("special") in ("slow_motion", "bullet_time", "long_take"):
        return
    if shot.get("cameraMovement") in ("slow_motion", "long_take") or d.get("importance") in ("emotion", "ambient"):
        return
    if (d.get("actionIntent") == "contact" and not shot.get("cutOnAction")
            and beats[-1].get("impact") and beats[-1].get("keyAction")):
        yield f"{offset + beats[-1]['endSec']:g} 秒处碰撞后直接结束，请留出卸力或在动作中切镜。"
    if (not any(b.get("acting") for b in beats) and not d.get("endExpression")
            and shot.get("shotSize") in ("medium", "medium_close", "close", "reaction")
            and any(b.get("phase") == "react" for b in beats)
            and any(face_visible(shot, name) for name in shot.get("characters") or ())):
        yield f"{offset:g} 秒起的反应镜缺少可见表情，可在受力后安排一次眼神或呼吸变化。"
    # Only repeated, contiguous recovery beats count. A single long pause can be intentional.
    tail = []
    for b in reversed(beats):
        if (b.get("phase") != "settle" or b.get("line") or b.get("tempo") == "slow"
                or (tail and tail[-1]["startSec"] != b["endSec"])):
            break
        tail.append(b)
    if len(tail) >= 2 and not shot.get("cutOnAction"):
        start, end = tail[-1]["startSec"], tail[0]["endSec"]
        if end - start >= max(2, end / 2) and not any(tail[0].get(k) for k in ("acting", "focus", "interaction")):
            yield (f"{offset + start:g}–{offset + end:g} 秒连续收势 {end - start:g} 秒，"
                   "建议把重心转移和表情反应分开，最后一拍再站定。")


def actor_note(value, cast):
    if (isinstance(value, (list, tuple)) and len(value) == 2
            and isinstance(value[0], str) and value[0] in cast
            and isinstance(value[1], str) and 0 < len(value[1].strip()) <= 48
            and len(value[1].splitlines()) == 1):
        return [value[0], value[1].strip()]
    return None


def flow_fields(raw, cast):
    fields = {}
    if lamp := light_state(raw.get("endLight")):
        fields["endLight"] = lamp
    if marks := closing_marks(raw, cast):
        fields["endMarks"] = marks
    light = raw.get("lightCue")
    if isinstance(light, str) and 0 < len(light.strip()) <= 64 and len(light.splitlines()) == 1:
        fields["lightCue"] = light.strip()
    for name in ("startExpression", "endExpression", "cutMotion"):
        if note := actor_note(raw.get(name), cast):
            fields[name] = note
    lead = raw.get("soundLeadSec")
    if type(lead) in (float, int) and .05 <= lead <= .4:
        fields["soundLeadSec"] = round(lead, 3)
    return fields


def light_state(value):
    """One named practical light, never a guessed change in the whole scene."""
    if not isinstance(value, dict) or value.get("state") not in ("on", "off"):
        return
    name = value.get("source")
    if isinstance(name, str) and 0 < len(name.strip()) <= 80 and len(name.splitlines()) == 1:
        return {"source": name.strip(), "state": value["state"]}


def face_visible(shot, actor, *, opening=True):
    d = shot.get("direction") or {}
    facts = d.get("startFacts" if opening else "endFacts") or ()
    for fact in facts:
        if isinstance(fact, dict) and fact.get("character") == actor and re.search(
                r"(?:身体|头部|面部|脸部|整个人)(?:仍|始终)?(?:在画外|在画面外|未入画|不入镜)", str(fact.get("pose") or "")):
            return False
    eye = d.get("eyeline") or {}
    stage = Stage.parse({"stage": d.get("stage")}, shot.get("characters") or ())
    return (shot.get("shotSize") not in ("insert", "wide", "extreme_wide", "detail")
            and shot.get("cameraAngle") not in ("pov", "back")
            and not any(m.who == actor and m.facing == "back" for m in stage.marks)
            and not (eye.get("visibility") == "out" and eye.get("target") == actor))


def carry_performance(previous, shot, cast):
    before, after = previous.get("direction") or {}, shot.get("direction") or {}
    if after.get("continuesPrevious") is not True:
        return {}
    result = {}
    if "startExpression" not in after and (note := actor_note(before.get("endExpression"), cast)):
        if face_visible(shot, note[0]):
            result["startExpression"] = note
    if previous.get("cutOnAction") and not after.get("startState") and not before.get("endState"):
        if action := actor_note(before.get("cutMotion"), cast):
            result["incomingMotion"] = action
    return result


def performance_marks(shot, *, opening, paired=False):
    d = shot.get("direction") or {}
    cast = shot.get("characters") or ()
    bits = []
    if opening:
        if note := actor_note((shot.get("handoff") or {}).get("incomingMotion"), cast):
            bits.append("沿上镜动作继续，不重复起势" if paired else "接上镜动势，" + "".join(note) + "，从中段继续")
    elif shot.get("cutOnAction") and (note := actor_note(d.get("cutMotion"), cast)):
        bits.append("切点仍在运动，" + "".join(note))
    if not opening and not shot.get("manualMotion") and (marks := closing_marks(d, cast)):
        bits.append("落幅站位：" + "，".join(
            m["who"] + "居" + SIDES[m["side"]] + DEPTHS[m["depth"]] for m in marks))
    if face := actor_note(d.get("startExpression" if opening else "endExpression"), cast):
        if face_visible(shot, face[0], opening=opening) and (opening or face != d.get("startExpression")):
            bits.append(("开场" if opening else "收在") + "".join(face))
    return "。".join(bits)


def lead_seconds(shot, beats):
    """A pre-lap must be an authored ambient cue. Never move a line or a hit."""
    direction = shot.get("direction") or {}
    lead = direction.get("soundLeadSec")
    if (type(lead) not in (int, float) or not .05 <= lead <= .4 or not beats
            or direction.get("continuesPrevious") is not True or direction.get("actionIntent")):
        return 0
    first = beats[0]
    if (not first.get("sound") or first.get("keyAction") or first.get("interaction")
            or first.get("line") or first["startSec"] != 0 or first["endSec"] < 2 * lead):
        return 0
    return round(lead, 3)
