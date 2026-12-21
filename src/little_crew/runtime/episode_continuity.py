"""Read-only episode log. Authored cuts, last-known facts and observations stay distinct."""
from __future__ import annotations

from math import isfinite

from little_crew.agent.shot_direction import HAND_NAMES, contact_caption, shot_prop_refs
from little_crew.agent.shot_flow import actor_note, light_state
from little_crew.agent.shot_staging import stage_for
from little_crew.runtime import frame_state, shot_handoff
from little_crew.runtime.engine_node_cache import shot_signature


def hashes(shots):
    """The very same producer inputs as the storyboard layout, including one-hop carry."""
    values = {s["shotId"]: shot_signature(s, shots[i-1] if i else None) for i, s in enumerate(shots)}
    if len(values) != len(shots) or not all(isinstance(k, str) and k.strip() for k in values):
        raise ValueError("镜头编号缺失或重复，请先核对镜头表。")
    return values


def preflight(shot):
    """Block only contradictory instructions within one shot, never a subjective cut."""
    frame_state.check_opening(frame_state.endpoint(shot, "start"), shot.get("characters") or [])
    props = {}
    for ref in shot_prop_refs(shot):
        key, name = ref["propId"], ref["prop"]
        if props.setdefault(key, name) != name:
            raise ValueError(f"道具编号 {key} 同时对应「{props[key]}」和「{name}」，请先统一名称或拆分编号。")


def _facts(shot, phase):
    d = shot.get("direction") or {}
    cast = shot.get("characters") or []
    end = frame_state.endpoint(shot, phase)
    values = {}
    for item in end["facts"]:
        subject, key = shot_handoff._key(item)
        kind = "actor" if "character" in item else "prop" if "propId" in item else "scene"
        values[kind, subject, key] = item[key]
    for h in end["holdings"]:
        values["prop", h["propId"], "holder"] = h["character"] + " · " + HAND_NAMES[h["hand"]]
    if note := actor_note(d.get(phase+"Expression"), cast):
        values["actor", note[0], "expression"] = note[1]
    if light := light_state(d.get("endLight" if phase == "end" else "openingLight")):
        values["scene", light["source"], "light"] = "亮" if light["state"] == "on" else "灭"
    return values


_LABELS = {**shot_handoff._FIELDS, "expression": "表情", "holder": "持有人", "light": "光源"}
_STABLE = {"appearance", "hair", "wardrobe", "injury", "propState", "holder", "light"}
_SIDE = {"left": "左", "right": "右", "center": "中"}
_AXIS = {"match": "沿轴", "reverse": "反打", "reset": "重建轴线"}


def _camera(shot):
    stage = stage_for(shot)
    d = shot.get("direction") or {}
    eye = d.get("eyeline") or {}
    parts = [_AXIS.get(stage.axis), *(f"{m.who}居{_SIDE[m.side]}" for m in stage.marks if m.side in _SIDE)]
    if stage.travel:
        parts.append(f"{stage.travel[0]}向{_SIDE.get(stage.travel[1], stage.travel[1])}移动")
    if eye.get("character") and eye.get("target"):
        side = _SIDE.get(eye.get("side"))
        parts.append(f"{eye['character']}看向{eye['target']}" + (f"（画{side}）" if side else ""))
    parts.extend([d.get("blockingChange"), (d.get("sceneView") or {}).get("blockingChange")])
    return [str(item)[:180] for item in parts if item]


def _row(shot, raw, previous, number, memory, places, states):
    from little_crew.runtime.series_continuity import name_key

    d = shot.get("direction") or {}
    cast = shot.get("characters") or []
    scene = shot.get("sceneId")
    place = places.get(scene, {})
    props = {r["propId"]: r["prop"] for r in shot_prop_refs(shot)}
    incoming, ending = _facts(shot, "start"), _facts(shot, "end")
    issues, facts = [], []
    change = d.get("continuityChange")
    if previous and not change:
        for note in shot_handoff.cut_conflicts(previous, raw):
            issues.append(dict(level="check", owner="分镜师", reason=note, previous=number-1))
    try:
        preflight(shot)
    except ValueError as exc:
        issues.append(dict(level="block", owner="分镜师", reason=str(exc)))
    explicit = _facts(raw, "start")
    # Scene-local memory survives intervening inserts but never becomes a new prompt.
    for key in dict.fromkeys([*incoming, *ending, *memory]):
        group, subject, field = key
        if group == "actor" and subject not in cast or group == "prop" and subject not in props:
            continue
        if group == "scene" and key not in incoming and key not in ending:
            continue
        old, origin = memory.get(key, (None, None))
        start, end = incoming.get(key), ending.get(key)
        name = props.get(subject, subject) if group == "prop" else subject
        item = dict(group=group, subject=subject, name=name, field=field, label=_LABELS[field])
        if old is not None:
            item.update(last=old, origin=origin)
        if start is not None:
            item["start"] = start
            if key not in explicit:
                item["inherited"] = True
        if end is not None:
            item["end"] = end
        if group=="actor" and field=="position" and not change and shot_handoff.location_conflict(old,start):
            warning=shot_handoff.location_warning(subject,old,start)
            if not any(i["reason"]==warning for i in issues):
                issues.append(dict(level="check",owner="分镜师",previous=origin,reason=warning))
        if group=="actor" and field=="pose" and not change and origin and origin<number-1:
            a,b=shot_handoff.posture(old),shot_handoff.posture(start)
            if a and b and a!=b:
                issues.append(dict(level="check",owner="分镜师",previous=origin,
                                   reason=shot_handoff.posture_warning(subject,a,b)))
        if old and start and old != start and field in _STABLE and not change:
            owner = "角色设计师" if group == "actor" else "灯光师" if group == "scene" else "分镜师"
            if not (origin == number-1 and any(name in i["reason"] for i in issues)):
                issues.append(dict(level="check", owner=owner, previous=origin,
                                   reason=f"{name} · {_LABELS[field]}从「{old}」变为「{start}」，请核对剧情依据。"))
        if end or (start and (key in explicit or start != old)):
            memory[key] = (end or start, number)
        facts.append(item)
    if d.get("endHoldings") == [] or (d.get("startHoldings") == [] and not d.get("endHoldings")):
        for key in list(memory):
            if key[2] == "holder" and memory[key][0].split(" · ")[0] in cast:
                del memory[key]
    # A newly placed object no longer has a reliably known holder.
    for group, subject, field in ending:
        if group == "prop" and field == "position" and (group, subject, "holder") not in ending:
            memory.pop((group, subject, "holder"), None)
    for name in cast:
        for label, value in states.get(scene, {}).get(name_key(name), {}).items():
            facts.append(dict(group="actor", subject=name, name=name, field="design", label=label, design=value))
    view = d.get("sceneView") or {}
    story = [str(x)[:180] for x in (view.get("sceneArc"), d.get("reveal") or view.get("reveal"),
                                    d.get("keep") or view.get("keep"), d.get("cutReason")) if x]
    camera = _camera(shot)
    contacts = [contact_caption(d.get(k)) for k in ("startContact", "endContact")]
    if d.get("endContact") == [] and contacts[0]:
        contacts[1] = "解除接触"
    return dict(id=shot["shotId"], number=number, scene=scene, cast=cast, props=props, facts=facts, issues=issues,
                handsCleared=d.get("endHoldings") == [],
                place={k: place[k] for k in ("id", "location", "version", "time", "weather") if place.get(k)},
                opening=str(d.get("startState") or shot.get("description") or "")[:300],
                ending=str(d.get("endState") or "")[:300], contact=" → ".join(dict.fromkeys(filter(None, contacts))),
                camera=camera, story=story, change=change, continuous=bool(previous),
                inherited=sorted(set(shot.get("handoff", {})) - {"fromShotId"}))


def ledger(shots, *, places=None, states=None, edits=None):
    rows, memory, previous, elapsed = [], {}, None, 0.
    for number, raw in enumerate(shots, 1):
        if not shot_handoff.continuous_boundary(raw, previous):
            memory.clear()
            previous = None
        corrected = raw
        if edits and (items := edits.get(raw["shotId"])):
            from little_crew.agent.shot_direction import apply_opening_holdings
            corrected = apply_opening_holdings(raw, items)
        shot = shot_handoff.resolve_opening({}, corrected, previous)
        duration = shot.get("durationSec")
        if type(duration) not in (int,float) or not isfinite(duration) or duration <= 0:
            raise ValueError("镜头时长无效。")
        row = _row(shot, corrected, previous, number, memory, places or {}, states or {})
        row.update(at=round(elapsed, 4), duration=duration)
        rows.append(row)
        elapsed += duration
        previous = corrected
    return rows


def snapshot(body):
    from little_crew.runtime.engine_canvas import STORYBOARD_CAPACITY, engine_workflow
    plan, workflow = engine_workflow(body, validate_dispatch=False)
    shots = body.get("shots")
    if not isinstance(shots, list) or not 1 <= len(shots) <= STORYBOARD_CAPACITY:
        raise ValueError("需要有效的本集镜头表。")
    keys = hashes(shots)
    if plan.get("shotLayout") and [(r["id"], r["signature"]) for r in plan["shotLayout"]] != list(keys.items()):
        raise ValueError("镜头表与编排版本不一致，请先重新编排。")
    places = {p["occurrenceId"]: p for p in plan.get("sceneBindings", [])}
    for scene in body["plan"].get("productionScenes") or ():
        if scene.get("id") and scene.get("heading"):
            places.setdefault(scene["id"], {"location": scene["heading"]})
    states, edits = {}, {}
    for node in workflow["nodes"]:
        identity = node.get("shotIdentity") or {}
        if identity and node.get("characterStates"):
            states[identity["sceneId"]] = node["characterStates"]
        edits.update(node.get("continuityEdits") or {})
    rows = ledger(shots, places=places, states=states, edits=edits)
    return dict(planHash=plan["hash"], rows=rows, hashes=keys)
