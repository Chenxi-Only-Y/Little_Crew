"""Bounded authored state at camera cuts. Observations never overwrite the plan."""
from __future__ import annotations

import json
import re

from little_crew.agent.shot_direction import normalize_facts, normalize_holdings, shot_prop_refs
from little_crew.runtime.shot_handoff import continuous_boundary

VERSION = "shot-state/v1"


def endpoint(shot, phase):
    direction = shot.get("direction") or {}
    cast = shot.get("characters") or []
    return dict(state=str(direction.get(phase+"State") or "")[:700],
                facts=normalize_facts(direction.get(phase+"Facts"), cast, shot_prop_refs(shot)),
                holdings=normalize_holdings(direction.get(phase+"Holdings"), cast),
                handsSpecified=phase+"Holdings" in direction)


def cut(shot, places):
    """Keep whole structured fields. Legacy prose alone is insufficient for automatic carry."""
    place = next((p for p in places if p.get("occurrenceId") == shot.get("sceneId")), None)
    if not place or not shot.get("shotId") or not place.get("id") or not place.get("version"):
        return None
    return dict(shotId=shot["shotId"], placeId=place["id"], version=place["version"],
                cast=list(shot.get("characters") or []), props=shot_prop_refs(shot),
                transition=shot.get("transition") or "", end=endpoint(shot, "end"),
                conditions={k: place[k] for k in ("time","weather") if place.get(k)})


def valid_cut(c):
    if not isinstance(c, dict) or set(c) != {"shotId", "placeId", "version", "cast", "props", "transition", "end", "conditions"}:
        return False
    if not (type(c["version"]) is int and c["version"] > 0 and isinstance(c["cast"], list)
            and len(c["cast"]) <= 64 and all(isinstance(s, str) and 0 < len(s) <= 100 for s in c["cast"])
            and all(isinstance(c[k], str) and len(c[k]) <= 150 for k in ("shotId","placeId","transition"))
            and c["shotId"] and c["placeId"] and isinstance(c["end"], dict)
            and isinstance(c["end"].get("state"), str) and type(c["end"].get("handsSpecified")) is bool
            and isinstance(c["conditions"], dict) and not set(c["conditions"]) - {"time","weather"}
            and all(isinstance(v, str) and 0 < len(v) <= 100 for v in c["conditions"].values())
            and len(json.dumps(c, ensure_ascii=False)) <= 16000):
        return False
    return cut(_previous(c, "scene"), [dict(occurrenceId="scene", id=c["placeId"], version=c["version"], **c["conditions"])]) == c


def _previous(c, scene):
    end = c["end"]
    direction = dict(endState=end["state"], endFacts=end.get("facts"), propRefs=c["props"])
    if end["handsSpecified"]:
        direction["endHoldings"] = end.get("holdings")
    return dict(shotId=c["shotId"], sceneId=scene, transition=c["transition"], characters=c["cast"],
                direction=direction)


def previous_episode(node, shot):
    c = node.get("previousCut")
    place = node.get("sceneBinding") or {}
    if not valid_cut(c) or (place.get("id"), place.get("version")) != (c["placeId"], c["version"]):
        return None
    prior = _previous(c, shot.get("sceneId"))
    if any(place.get(k) and place[k] != v for k,v in c["conditions"].items()):
        end = prior["direction"]
        end["endFacts"] = [r for r in end["endFacts"] if "environment" not in r]
        end["endState"] = ""
        prior["conditionsChanged"] = True
    return prior


def check_opening(start, cast):
    busy = {}
    for item in start["holdings"]:
        who, prop, hand = item["character"], item["prop"], item["hand"]
        for side in (("left", "right") if hand == "both" else (hand,)):
            busy[who, side] = prop
    for (actor, side), prop in busy.items():
        hand = "左手" if side == "left" else "右手"
        subject = re.escape(actor) + "的?"
        if len(cast) == 1:
            subject = "(?:" + subject + ")?"
        if re.search(r"(?:^|[，。；,;\n])" + subject + "(?:" + hand + "|双手)(?:仍然|仍|都)?(?:空着|空空|没有持物|未持物)",
                     start["state"]):
            raise ValueError(f"开场冲突：{actor}{hand}同时要求空手和持「{prop}」，请核对分镜。")


def snapshot(shot, node, previous):
    start, end = endpoint(shot, "start"), endpoint(shot, "end")
    cast = shot.get("characters") or []
    check_opening(start, cast)
    place = node.get("sceneBinding") or {}
    assets = node.get("seriesFrame") or {}
    state = dict(version=VERSION, shotId=shot.get("shotId"), cast=cast,
                 place={k: place[k] for k in ("id","version","location","time","weather") if k in place},
                 wardrobe=assets.get("wardrobe", {}), style=assets.get("style", ""),
                 characterStates=node.get("characterStates", {}),
                 props=shot_prop_refs(shot), start=start, end=end, warnings=[])
    if continuous_boundary(shot, previous):
        prior = endpoint(previous, "end")
        if previous.get("conditionsChanged"):
            state["conditionsChanged"] = True
        state["fromShotId"] = previous["shotId"]
        state["inherited"] = sorted(set(shot.get("handoff", {})) - {"fromShotId"})
        held = {i["propId"]: i for i in prior["holdings"]}
        for row in start["holdings"]:
            before = held.get(row["propId"])
            if before and (row["character"],row["hand"]) != (before["character"],before["hand"]):
                state["warnings"].append(f"「{row['prop']}」与上一镜收镜持物不同，请核对是否有交接或换手。")
    state["unresolved"] = list(state["warnings"])
    return state


def opening_targets(start):
    """Only compare an explicit screen direction for an identifiable end of a prop."""
    items = []
    for row in start["holdings"]:
        text = "。".join(r["position"] for r in start.get("facts", [])
                        if r.get("propId") == row["propId"] and r.get("position"))
        if len(start["holdings"]) == 1:
            text += "。" + start["state"]
        tips = {(name, side) for name, side in re.findall(
            r"([一-龥]{1,4}(?:头|尖|口|柄|尾|前端))(?:朝向?|指向)(?:画面)?([左右])", text)
            if any(char in row["prop"] for char in name[:-1])}
        if len(tips) == 1:
            part, side = tips.pop()
            row = dict(row, tip=part, tipSide="left" if side == "左" else "right")
        items.append(row)
    return items


def prepare(shot, node, previous):
    """Compile one consistent opening for preview, rendering and review. Keep the author's original."""
    if node.get("inputMode") == "manual" or node.get("freeCreation"):
        return shot, None
    state = snapshot(shot, node, previous or previous_episode(node, shot))
    opening = state["start"]["state"]
    occupied = set()
    for fact in state["start"]["facts"]:
        pos = fact.get("position", "")
        if fact.get("propId") and not re.search("没有|空着|离开|移出|下方|下侧|台下|桌下|画外", pos):
            occupied.update(re.findall("(?:台面|桌面)(?=正中|中央|上|左侧|右侧|中心|边缘|$)", pos))
    revised = opening
    for surface in sorted(occupied):
        revised = re.sub(r"(^|[，。；,;])(?:工作|木)?" + surface + r"(?:空着|空无一物)(?=[，。；,;]|$)",
                         r"\1", revised)
    if revised != opening:
        revised = re.sub("[，,](?=[。；，,;])", "", revised).strip("，。；,;")
        state["warnings"].append("已按开场道具位置去除相冲突的空台面描述。")
        state["authoredOpening"] = opening
        state["start"]["state"] = revised
        shot = {**shot, "direction": {**shot["direction"], "startState": revised}}
    return shot, state


def attach(camera, node, state, first):
    if state:
        camera["continuityState"] = state
    same_cut = state and state.get("fromShotId") and not state.get("conditionsChanged")
    if first and node.get("openingState") and (not node.get("previousCut") or same_cut):
        camera["openingState"] = node["openingState"]


def compact(dynamic, facts, notes):
    """Only remove exact duplicate clauses in compiler-owned fields."""
    seen = set()
    for line in dynamic:
        seen.update(filter(None, re.split(r"[，。；,;]", line.removeprefix("首帧状态："))))
    kept = []
    for line in facts:
        body = line.partition("：")[2]
        duplicate = body and line.endswith("位置：" + body) and line.replace("位置：", "") in seen
        if line not in kept and line not in seen and not duplicate:
            kept.append(line)
    if len(kept) < len(facts):
        notes.append("已合并相同的开场事实。")
    return kept
