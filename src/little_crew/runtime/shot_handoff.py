"""Project the previous planned closing state onto one opening. Never depend on rendered media."""
from __future__ import annotations

import re

from little_crew.agent.shot_direction import (
    apply_opening_holdings, contact_state, normalize_facts, normalize_holdings, shot_prop_refs,
)
from little_crew.agent.shot_staging import continuity_notes, gaze_changed, stage_for
from little_crew.agent.shot_flow import carry_performance, closing_marks, light_state

POCKETS = re.compile(r"(?:双手|两手|两只手)(?:都|仍|还)?(?:插|揣|放|藏)(?:在|进|入)?(?:衣|裤|雨衣)?(?:兜|口袋)|双手空空|两手空空")
HOOD_DOWN = re.compile(r"(?:帽兜|兜帽|雨帽|帽子)(?:已|自然)?(?:垂|落|放|搭|滑)(?:下|在|到|至)(?:肩后|颈后|脑后|背后|后颈)?|(?:摘下|放下|脱下)(?:了)?(?:帽兜|兜帽|雨帽|帽子)")
HOOD_UP = re.compile(r"(?:帽兜|兜帽|雨帽|帽子)(?:已|仍)?(?:戴起|戴上|戴在头上|罩住头部)|帽檐压(?:低|到眉骨)|(?:戴着|戴上|拉起)(?:了)?(?:帽兜|兜帽|雨帽|帽子)")

_FIELDS = {"wardrobe": "穿戴", "pose": "姿态", "injury": "伤痕", "position": "位置", "environment": "环境",
           "appearance": "外貌", "hair": "发型", "emotion": "情绪", "relationship": "人物关系", "propState": "道具状态"}


def _key(fact: dict) -> tuple[str, str]:
    return (fact.get("character") or fact.get("propId") or "", next(k for k in _FIELDS if k in fact))


def _facts(shot: dict, key: str) -> list[dict]:
    return normalize_facts((shot.get("direction") or {}).get(key), shot.get("characters") or (), shot_prop_refs(shot))


def state_facts(shot: dict, key: str = "startFacts") -> list[str]:
    result = []
    for row in _facts(shot, key):
        _, field = _key(row)
        subject = row.get("character") or row.get("prop") or ""
        result.append(f"{subject}{_FIELDS[field]}：{row[field]}")
    return result


def continuous_boundary(shot: dict, previous: dict | None) -> bool:
    current = shot.get("direction") or {}
    return not (not previous or not previous.get("shotId") or previous["shotId"] == shot.get("shotId")
            or not shot.get("sceneId") or shot["sceneId"] != previous.get("sceneId")
            or current.get("continuesPrevious") is False
            or previous.get("special") == "jump_cut" or previous.get("transition") == "jump_cut"
            or (previous.get("transition") in ("fade", "dissolve", "wipe")
                and current.get("continuesPrevious") is not True))


def inherit_opening(shot: dict, previous: dict | None) -> dict:
    """One hop only. Reordering or editing an unrelated beat must not re-render a sequence."""
    if not continuous_boundary(shot, previous):
        return shot
    current = shot.get("direction") or {}
    closing = previous.get("direction") or {}
    if not closing:
        return shot
    cast = set(shot.get("characters") or [])
    prior = set(previous.get("characters") or [])
    visible = {item["propId"]: item["prop"] for item in shot_prop_refs(shot)}
    opening = str(current.get("startState") or "").strip()
    initial = _facts(shot, "startFacts")
    occupied = {(*_key(item),bool(item.get("propId"))) for item in initial}
    explicit = normalize_holdings(current.get("startHoldings"))
    reserved = {item["propId"] for item in explicit}
    reserved.update(item["propId"] for item in initial if "propId" in item)
    carried = {}
    # An authored free-text opening is complete unless the storyboard explicitly opted into sparse facts.
    sparse = not opening or current.get("continuesPrevious") is True
    lamp = light_state(closing.get("endLight"))
    if (lamp and current.get("continuesPrevious") is True and "openingLight" not in current
            and lamp["source"] not in opening
            and not any(lamp["source"] in row.get("environment", "") for row in initial)):
        carried["openingLight"] = lamp
    # A tap is an event, never proof of a sustained hold. Only carry the explicit cut state.
    touch = contact_state(closing.get("endContact"), cast & prior)
    separated = re.search(r"(?:两人|双方)(?:已经|已|早已)?(?:分开|不再接触|各自站定)|(?:不再|没有)(?:靠在|依偎|牵手)", opening)
    if (touch and sparse and not separated and "startContact" not in current and not current.get("actionIntent")
            and not closing.get("actionIntent") and not stage_for(shot).duel and not stage_for(previous).duel
            and not any((name, "pose", False) in occupied for name in touch[:2])):
        carried["startContact"] = touch
    incoming = []
    stated_hood = len(cast) == 1 and (HOOD_DOWN.search(opening) or HOOD_UP.search(opening))
    hands_unavailable = len(cast) == 1 and POCKETS.search(opening)
    closing_held = normalize_holdings(closing.get("endHoldings"))
    if sparse:
        for fact in _facts(previous, "endFacts"):
            subject, field = _key(fact)
            if (subject, field, bool(fact.get("propId"))) in occupied or len(initial) + len(incoming) >= 16:
                continue
            if field in ("emotion", "relationship"):
                continue  # Narrative context belongs to the log, not a persistent physical pose.
            if fact.get("character") and subject not in cast & prior:
                continue
            if field == "propState" and visible.get(subject) != fact["prop"]:
                continue
            if field == "environment" and (light := light_state(current.get("openingLight"))) and light["source"] in fact[field]:
                continue
            if field == "pose" and touch and subject in touch[:2] and "startContact" not in carried:
                continue
            if field == "position":
                if "character" in fact:
                    if (current.get("continuityChange") or previous.get("conditionsChanged")
                            or not physical_position(fact[field]) or projected_location(opening,subject,len(cast))
                            or (_MOVE.search(opening) and (subject in opening or len(cast)==1))
                            or any(row.get("character")==subject and projected_location(row.get("pose",""),subject,1)
                                   for row in initial)):
                        continue
                elif (subject in reserved or visible.get(subject) != fact["prop"] or fact["prop"] in opening
                      or any(item["propId"] == subject for item in closing_held)):
                    continue
            if field == "wardrobe" and stated_hood and (HOOD_UP.search(fact[field]) or HOOD_DOWN.search(fact[field])):
                continue
            if field == "pose" and (subject in opening or hands_unavailable
                                    or any(item["character"] == subject for item in explicit)):
                continue
            incoming.append(fact)
        if incoming:
            carried["startFacts"] = incoming
    # Explicit empty startHoldings means intentionally empty hands.
    if sparse and not hands_unavailable and ("startHoldings" not in current or explicit):
        held = []
        for item in closing_held:
            key, actor = item["propId"], item["character"]
            if (actor not in cast & prior or key in reserved or len(held) + len(explicit) >= 12
                    or visible and visible.get(key) != item["prop"]
                    or item["prop"] in opening or (actor, "pose", False) in occupied
                    or any(other["character"] == actor and (other["hand"] == item["hand"]
                           or "both" in (other["hand"], item["hand"])) for other in explicit + held)):
                continue
            held.append(item)
        if held:
            carried["startHoldings"] = held
    # Do not copy prose onto a different cast or combine it with per-field overrides.
    end = closing.get("endState")
    if (not opening and not initial and not incoming and "startHoldings" not in current and "openingLight" not in current
            and "startContact" not in current and "endContact" not in closing
            and not closing.get("endFacts") and cast == prior and isinstance(end, str) and end.strip()
            and (not visible or all(visible.get(p["propId"]) == p["prop"] for p in shot_prop_refs(previous)
                                    if p["prop"] in end))):
        carried["startState"] = end.strip()[:300]
    # Carry only a known axis. A reverse shot swaps screen sides, never the speaker identities.
    left, right = stage_for(previous), stage_for(shot)
    along_axis = current.get("continuesPrevious") is True and right.axis == "match"
    prior_stage = (previous.get("handoff") or {}).get("stage") or {}
    final = closing_marks(closing, prior)
    stationary = (not prior_stage.get("marks") and not left.travel and not left.duel and not right.duel
                  and previous.get("action") == shot.get("action") and shot.get("action") in ("sit", "stand")
                  and not previous.get("cutOnAction"))
    if (along_axis and (final or stationary)
            and not right.marks and not current["stage"].get("marks")
            and cast == prior and len(cast) == 2
            and shot.get("shotSize") in ("two_shot", "medium", "medium_full", "full", "wide")
            and shot.get("cameraAngle") not in ("pov", "over_shoulder")
            and (current.get("eyeline") or {}).get("visibility") != "out"):
        marks = final or [dict(who=m.who, side=m.side, depth=m.depth,
                               **({"facing": m.facing} if m.facing else {})) for m in left.marks if m.who in cast]
        if {m["side"] for m in marks} == {"left", "right"}:
            carried["stage"] = {**current["stage"], "marks": marks}
    if (along_axis and previous.get("cutOnAction") and left.travel and not prior_stage.get("travel")
            and not left.duel and not right.duel
            and not current["stage"].get("travel") and left.travel[0] in cast & prior
            and previous.get("action") in ("walk", "run") and shot.get("action") in ("walk", "run")
            and shot.get("cameraAngle") not in ("pov", "over_shoulder")
            and shot.get("shotSize") not in ("insert", "reaction", "close", "extreme_close")
            and (current.get("eyeline") or {}).get("visibility") != "out"):
        carried["stage"] = {**carried.get("stage", current["stage"]), "travel": list(left.travel)}
    gaze, prior_gaze = current.get("eyeline"), closing.get("eyeline")
    if (isinstance(gaze, dict) and isinstance(prior_gaze, dict) and not gaze.get("side")
            and stage_for(shot).axis != "reset" and not gaze_changed(closing)
            and prior_gaze.get("side") in ("left", "right") and current.get("continuesPrevious") is True):
        pair = (gaze.get("character"), gaze.get("target"))
        prior_pair = (prior_gaze.get("character"), prior_gaze.get("target"))
        if (all(pair) and pair in (prior_pair, prior_pair[::-1]) and pair[0] in cast
                and prior_pair[0] in prior and not (previous.get("handoff") or {}).get("eyeline")):
            side = prior_gaze["side"]
            if pair != prior_pair:
                side = "left" if side == "right" else "right"
            carried["eyeline"] = {**gaze, "side": side}
    if not current.get("actionIntent") and not closing.get("actionIntent") and not stage_for(shot).duel:
        staged = {**current, **carried}
        if incoming:
            staged["startFacts"] = initial + incoming
        carried.update(carry_performance(previous, {**shot, "direction": staged}, cast & prior))
    if not carried:
        return shot
    direction = {**current, **carried}
    direction.pop("incomingMotion", None)
    if incoming:
        direction["startFacts"] = initial + incoming
    if "startHoldings" in carried:
        direction["startHoldings"] = explicit + carried["startHoldings"]
    return {**shot, "direction": direction, "handoff": {"fromShotId": previous["shotId"], **carried}}


def boundary_notes(previous: dict, shot: dict) -> list[str]:
    """Check explicit cut states only. Leave authored corrections untouched."""
    notes = continuity_notes(previous, shot)
    before, after = previous.get("direction") or {}, shot.get("direction") or {}
    if after.get("continuesPrevious") is not True:
        return notes
    for name in sorted(set(previous.get("characters") or ()) & set(shot.get("characters") or ())):
        old=actor_location(previous,name,"end")
        new=actor_location(shot,name,"start")
        if location_conflict(old,new):
            notes.append(location_warning(name,old,new))
        a=actor_posture(previous,name,"end")
        b=actor_posture(shot,name,"start")
        if a and b and a!=b and not previous.get("cutOnAction"):
            notes.append(posture_warning(name,a,b))
    old_light, new_light = light_state(before.get("endLight")), light_state(after.get("openingLight"))
    if old_light and new_light and old_light["source"] == new_light["source"] and old_light["state"] != new_light["state"]:
        notes.append(f"切点前后「{old_light['source']}」明暗改变，请核对开关动作。")
    held = {row["propId"]: row for row in normalize_holdings(before.get("endHoldings"))}
    opening = normalize_holdings(after.get("startHoldings"))
    for row in opening:
        old = held.get(row["propId"])
        if old and old["prop"] != row["prop"]:
            notes.append(f"道具编号 {row['propId']} 对应「{old['prop']}」和「{row['prop']}」，请核对道具。")
        elif old and (old["character"], old["hand"]) != (row["character"], row["hand"]):
            notes.append(f"「{row['prop']}」在切点换手，请核对交接动作。")
        elif not old:
            for item in held.values():
                if (item["character"] == row["character"] and
                        (item["hand"] == row["hand"] or "both" in (item["hand"], row["hand"]))):
                    notes.append(f"{row['character']}的持物从「{item['prop']}」换成「{row['prop']}」，请核对放下或接取动作。")
                    break
    cast = set(previous.get("characters") or []) & set(shot.get("characters") or [])
    end = contact_state(before.get("endContact"), cast)
    start = contact_state(after.get("startContact"), cast)
    if start is not None and end is not None and bool(start) != bool(end):
        notes.append("切点前后人物接触状态改变，请核对接触或分开的动作。")
    elif start and end and start != end:
        notes.append("切点前后接触部位或动作不同，请核对换手或松开的过程。")
    old_side = {row["character"] for row in normalize_holdings(before.get("endHoldings"))}
    if after.get("startHoldings") == [] and cast.intersection(old_side):
        notes.append("切点从持物变为空手，请核对放下或交出的动作。")
    return notes


def _editorial_notes(previous, shot):
    """A wording change or a repeated line is not grounds to split a paid pair."""
    before, after = previous.get("direction") or {}, shot.get("direction") or {}
    if after.get("continuesPrevious") is not True:
        return
    existing = {_key(row): row for row in _facts(previous, "endFacts")}
    for fact in _facts(shot, "startFacts"):
        who, field = _key(fact)
        old = existing.get((who, field))
        if old and field in ("wardrobe", "injury") and old[field] != fact[field]:
            yield f"{who}的{_FIELDS[field]}记录在切点变化，请核对是否有剧情依据。"
    if all(isinstance(d.get("beats"), list) and d["beats"] for d in (before, after)):
        left, right = before["beats"][-1], after["beats"][0]
        if (isinstance(left, dict) and isinstance(right, dict) and left.get("speaker")
                and left.get("speaker") == right.get("speaker")
                and isinstance(left.get("line"), str) and len(left["line"].strip()) >= 4
                and left["line"] == right.get("line")):
            yield "前镜末拍与本镜首拍的说话人和台词相同，请核对是否有意重复。"


def cut_conflicts(previous: dict, shot: dict) -> list[str]:
    if not continuous_boundary(shot, previous) or (shot.get("direction") or {}).get("continuityChange"):
        return []
    return list(dict.fromkeys([*boundary_notes(previous, shot), *_editorial_notes(previous, shot)]))


def resolve_opening(node: dict, shot: dict, previous: dict | None) -> dict:
    edits = (node.get("continuityEdits") or {}).get(shot.get("shotId"))
    if edits:
        shot = apply_opening_holdings(shot, edits)
    if node.get("freeCreation") or node.get("adoptReference") or node.get("frame") or node.get("inputMode") == "manual":
        return shot
    if not previous and node.get("previousCut"):
        from little_crew.runtime.frame_state import previous_episode
        previous = previous_episode(node, shot)
    result = inherit_opening(shot, previous)
    if notes := cut_conflicts(previous, shot):
        return {**result, "stagingWarnings": list(dict.fromkeys([*shot.get("stagingWarnings", []), *notes]))}
    return result


# Screen-space changes on a reverse angle are not physical moves.
_VIEW_ONLY = re.compile(r"画面|镜头|构图|屏幕|画外|框外|出画|未入镜|不可见|特写|反打|倒影|映像|左边缘|右边缘")
_MOVE = re.compile(r"起身|站起|坐下|挪到|移到|起立|离开|转身走|走(?:向|到|出|进|下)|登车|上车|下车|穿过|跨过|进入|退出|回到|切回|跳切|转场|片刻后|稍后")
_ANCHOR = re.compile(r"(车厢|车窗|车门|车|房间|屋|窗户|窗|门口|门|院子|院|站台|座位|长椅|桌子|桌)(?:的)?"
                     r"(内侧|外侧|里面|外面|里|内|外|前方|后方|前|后|左侧|右侧|旁边|旁|上|下)?")


def physical_position(value):
    return bool(value and not _VIEW_ONLY.search(value) and not _MOVE.search(value))


def projected_location(text,name,count):
    """Read only an explicit place attached to this actor, not the camera or an absent extra."""
    for clause in re.split(r"[，。；、,;：:\n]",text):
        if _VIEW_ONLY.search(clause):
            continue
        line=clause.strip()
        if line.startswith(name):
            line=line[len(name):]
        elif count!=1:
            continue
        match=re.match(r"(?:他|她)?(?:依然|仍然|仍|正|已)?(?:坐在|站在|位于|靠在|留在|身处|在|坐回|蹲在|立在)(.{1,24})",line)
        if match and _ANCHOR.search(match[1]):
            return match[1]
    return ""


def actor_location(shot,name,phase):
    for row in _facts(shot,phase+"Facts"):
        if row.get("character")==name and row.get("position"):
            return row["position"]
    d=shot.get("direction") or {}
    return projected_location(str(d.get(phase+"State") or ""),name,len(shot.get("characters") or []))


def location_conflict(old,new):
    """Only warn on opposing sides or mutually exclusive physical zones."""
    if not old or not new or old==new or not all(map(physical_position,(old,new))):
        return False
    def anchors(value):
        result={}
        for place,side in _ANCHOR.findall(value):
            if place in ("车门","车窗","车厢","车") and side in ("内","里","内侧","里面","上"):
                result["乘车"]="车内"
            if place=="站台" or place in ("车窗","车门","车厢","车") and side in ("外","外侧","外面"):
                result["乘车"]="车外"
            if side:
                result[place]={"里面":"内","里":"内","内侧":"内","外面":"外","外侧":"外",
                               "前方":"前","后方":"后"}.get(side,side)
        return result
    a,b=anchors(old),anchors(new)
    opposites=({"内","外"},{"左侧","右侧"},{"前","后"},{"上","下"},{"车内","车外"})
    return any({a[key],b[key]} in opposites for key in a.keys() & b.keys())


def location_warning(name,old,new):
    return f"{name}的位置从「{old}」变到「{new}」，请核对中间的移动动作或标记跳时。"


_POSTURE=re.compile(r"^(?:仍然|仍|正|保持|依然|已)?(?:端|直|侧|平|半)?(坐|站|躺|蹲|跪)(?:着|在|于|姿|立|定|靠|倒|好|$)")


def posture(value):
    if not physical_position(value):
        return None
    found=_POSTURE.search(value)
    return found[1] if found else None


def actor_posture(shot,name,phase):
    for row in _facts(shot,phase+"Facts"):
        if row.get("character")==name and "pose" in row:
            return posture(row["pose"])
    state=(shot.get("direction") or {}).get(phase+"State") or ""
    for phrase in re.split(r"[，。；,;]",state):
        if phrase.startswith(name):
            return posture(phrase[len(name):])
    return None


def posture_warning(name,old,new):
    return f"{name}从{old}姿变为{new}姿，请核对中间的动作或切点。"
