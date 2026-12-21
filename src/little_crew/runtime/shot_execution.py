"""Derive a shot's execution choices from approved marks. No I/O or model calls."""
from __future__ import annotations

import re
from dataclasses import replace

from little_crew.agent.shot_direction import contact_caption, contact_state, holding_caption, timed_beats
from little_crew.agent.shot_flow import actor_note, face_visible, lead_seconds, light_state
from little_crew.agent.shot_staging import opening_cue, stage_for
from little_crew.ir.shot_lexicon import angle_prompt, shot_size_prompt


def _sustained(shot, direction, beats):
    """Only change an exact repeated onset of the same sustained shoulder contact."""
    contact = contact_state((shot.get("handoff") or {}).get("startContact"), shot.get("characters") or ())
    if (not contact or direction.get("startContact") != contact or not beats
            or direction.get("continuesPrevious") is not True or direction.get("actionIntent")
            or direction.get("startState") or stage_for(shot).duel):
        return
    actor, partner, gesture, point = contact
    if point not in ("右肩", "左肩") or not re.search(r"头|脸|额|鬓", gesture) or not re.search("靠|贴|枕", gesture):
        return
    first = beats[0]
    if first.get("startSec") != 0 or any(first.get(k) for k in ("interaction", "impact", "bodyPath", "phase")):
        return
    pattern = (re.escape(actor) + r"(?:慢慢|缓缓|轻轻|逐渐)?(?:地)?(?:把头|将头)?(?:靠上|靠向|靠在|贴上|枕上)"
               + re.escape(partner) + "的?" + point + "上?[。！]?")
    if re.fullmatch(pattern, first.get("action") or ""):
        return actor + "维持靠肩姿势"


def _priority(d, beats):
    """Choose one visual accent. A line or music alone cannot set the camera clock."""
    for kind, flag in (("主动作", "keyAction"), ("人物反应", "acting"), ("接触", "interaction")):
        matches = [i for i, beat in enumerate(beats) if beat.get(flag) and beat.get("action")]
        if len(matches) == 1:
            return kind, matches[0]
    return ("对白" if any(b.get("line") for b in beats) else
            "环境" if d.get("importance") == "ambient" else "叙事"), None


def _light(value):
    if light := light_state(value):
        return light["source"] + ("亮着" if light["state"] == "on" else "未亮")
    return ""


def prompt_affected(shot, *, still):
    """Scope the prompt revision to candidates, not the entire rendered library."""
    d = shot.get("direction") or {}
    if d.get("openingLight") or (shot.get("handoff") or {}).get("startContact"):
        return True
    if still:
        return bool(d.get("startExpression"))
    return bool(d.get("endLight") or (shot.get("cameraMovement") in ("push_in", "zoom_in")
                and any(isinstance(b, dict) and b.get("interaction") for b in d.get("beats") or ())))


def direct(intent, *, still=False, manual=False, offset=0):
    """Return the effective intent and a bounded record. Never mutate the board."""
    shot = intent.shot
    d = shot.get("direction") or {}
    cast = shot.get("characters") or ()
    stage = stage_for(shot)
    beats = timed_beats(shot, intent.seconds)
    locked = bool(manual or shot.get("locked") or shot.get("manualMotion") or intent.has_video
                  or d.get("locked") or (d.get("sceneView") or {}).get("authored"))
    role, accent = _priority(d, beats)
    focus = {"key": "剧情转折", "emotion": "人物情绪", "transition": "转场", "ambient": "环境留白"}
    purpose = focus.get(d.get("importance"), role)
    plan = {"shotId": shot.get("shotId") or "single", "purpose": purpose, "choices": []}
    if d.get("cutReason"):
        plan["cutReason"] = d["cutReason"]
    if accent is not None:
        beat = beats[accent]
        plan["accent"] = dict(kind=role, startSec=round(offset + beat["startSec"], 3),
                              endSec=round(offset + beat["endSec"], 3), action=beat["action"])
    if origin := (shot.get("handoff") or {}).get("fromShotId"):
        plan["fromShotId"] = origin
    opening = []
    if cue := opening_cue(shot):
        opening.append(cue)
    if contact := contact_caption(d.get("startContact")):
        opening.append(contact)
    if holding := holding_caption(d.get("startHoldings")):
        opening.append(holding)
    from little_crew.runtime.shot_handoff import state_facts
    opening.extend(state_facts(shot))
    expression = actor_note(d.get("startExpression"), cast)
    if expression and face_visible(shot, expression[0]) and not (shot.get("frameDecision") or {}).get("closeSubject"):
        plan["expression"] = "".join(expression)
        opening.append(plan["expression"])
    if lamp := _light(d.get("openingLight")):
        plan["openingLight"] = lamp
        opening.append(lamp)
    plan["opening"] = opening
    plan["axis"] = {"match": "沿轴", "reverse": "反打", "reset": "重建轴线"}.get(stage.axis, "")
    plan["framing"] = " · ".join(filter(None, (
        shot_size_prompt(shot["shotSize"], "zh").split("，")[0] if shot.get("shotSize") else "",
        angle_prompt(shot["cameraAngle"], "zh").split("，")[0] if shot.get("cameraAngle") else "",
        f"{shot['lensMm']} mm" if shot.get("lensMm") else "")))
    editable = not locked and len(beats) == len(d.get("beats") or ())
    continuation = _sustained(shot, d, beats) if editable else None
    if continuation and shot.get("description") == d["beats"][0]["action"]:
        shot = {**shot, "description": continuation}
        intent = replace(intent, shot=shot)
    if still:
        return intent, plan
    if lamp := _light(d.get("endLight")):
        plan["endLight"] = lamp
    ending = [contact_caption(d.get("endContact")), holding_caption(d.get("endHoldings")),
              *state_facts(shot, "endFacts"), plan.get("endLight")]
    if face := actor_note(d.get("endExpression"), cast):
        if face_visible(shot, face[0], opening=False):
            ending.append("".join(face))
    plan["ending"] = [item for item in ending if item and item not in opening]
    if (d.get("startContact") and d.get("endContact") == []):
        plan["ending"].append("接触解除")
    if lead := lead_seconds(shot, beats):
        plan["soundLeadSec"] = lead
    if not editable:
        return intent, plan
    if continuation:
        d = {**d, "beats": [{**d["beats"][0], "action": continuation}, *d["beats"][1:]]}
        plan["choices"].append("沿用上镜已完成的靠肩姿势，首拍不重复起势。")
        if accent == 0:
            plan["accent"]["action"] = continuation
    # Use the selected accent for an unmarked push. Explicit timing, lenses,
    # action tracking and reference choreography remain authoritative.
    if (accent is not None and role == "接触" and not intent.first_frame and not stage.duel
            and not (shot.get("special") or shot.get("cutOnAction") or d.get("moveOnBeat") or d.get("actionIntent"))
            and shot.get("cameraMovement") in ("push_in", "zoom_in")
            and not any(b.get("speed") or b.get("track") or b.get("focus") for b in beats)
            and beats[accent]["endSec"] - beats[accent]["startSec"] >= 1):
        d = {**d, "moveOnBeat": accent + 1}
        plan["choices"].append(f"等到第 {accent + 1} 拍接触时推进，给后续反应留稳镜。")
    return replace(intent, shot={**shot, "direction": d}), plan


def _opening_checks(shot):
    """Compare only visible, unambiguous marks at time zero with prior observations."""
    direction = shot.get("direction") or {}
    cast = shot.get("characters") or ()
    checks = {}
    for actor in cast:
        hands = {row.get("hand") for row in direction.get("startHoldings") or ()
                 if isinstance(row, dict) and row.get("character") == actor}
        if direction.get("startHoldings") == []:
            checks.setdefault(actor, {})["hand"] = "empty"
        elif len(hands) == 1:
            checks.setdefault(actor, {})["hand"] = next(iter(hands))
    for beat in direction.get("beats") or ():
        path = beat.get("bodyPath")
        if (beat.get("startSec") == 0 and isinstance(path, (tuple, list)) and len(path) == 5
                and path[0] in cast and path[3] in ("seat", "floor", "partner")):
            checks.setdefault(path[0], {})["support"] = path[3]
    return checks


def _cut_record(previous, raw, opened):
    """Keep editorial continuity distinct from compatibility of the actual pixels."""
    from little_crew.runtime.shot_handoff import continuous_boundary, cut_conflicts

    if not continuous_boundary(raw, previous):
        return None
    direction = raw.get("direction") or {}
    fields = (opened.get("handoff") or {}).keys()
    labels = {"startState": "动作", "startFacts": "场记状态", "startHoldings": "持物",
              "startContact": "接触", "openingLight": "光源", "stage": "站位",
              "eyeline": "视线", "startExpression": "表情", "incomingMotion": "动势"}
    carried = [name for key, name in labels.items() if key in fields]
    explicit = direction.get("continuesPrevious") is True
    if not explicit and not carried:
        return None
    conflicts = cut_conflicts(previous, raw)
    # A reverse angle may share the character state, but cannot reuse the composition.
    compatible = (explicit and not conflicts and not direction.get("continuityChange") and stage_for(raw).axis == "match"
                  and previous.get("transition", "cut") in ("cut", "", None)
                  and not raw.get("special") and not previous.get("special")
                  and not (raw.get("locked") or direction.get("locked") or direction.get("actionIntent"))
                  and not (stage_for(raw).duel or stage_for(previous).duel)
                  and bool(raw.get("shotSize"))
                  and all(previous.get(key) == raw.get(key) for key in ("shotSize", "cameraAngle", "lensMm"))
                  and set(previous.get("characters") or ()) == set(raw.get("characters") or ()))
    return dict(previousId=previous["shotId"], inherited=carried, conflicts=conflicts[:4],
                tailCompatible=compatible, expected=_opening_checks(opened) if compatible else {},
                openingState=str((opened.get("direction") or {}).get("startState") or "")[:300])


def storyboard(shots):
    """Project adjacent authored cuts. Never feed inferred states into a third shot."""
    from little_crew.runtime.generation_intent import ShotIntent
    from little_crew.runtime.shot_handoff import resolve_opening

    plans = []
    previous = None
    for raw in shots:
        try:
            shot = resolve_opening({}, raw, previous)
            intent, plan = direct(ShotIntent(shot, shot["durationSec"], ()))
            plan["warnings"] = intent.warnings()
            if cut := _cut_record(previous, raw, shot):
                plan["cut"] = cut
            plans.append(plan)
        except (TypeError, ValueError, KeyError, AttributeError, IndexError, OverflowError):
            plans.append({"shotId": raw.get("shotId") if isinstance(raw, dict) else None,
                          "warnings": ["本镜缺少有效调度信息，请核对分镜。"]})
            previous = None
        else:
            previous = raw
    return plans
