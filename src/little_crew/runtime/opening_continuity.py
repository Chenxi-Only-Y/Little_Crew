"""Reconcile opening-frame evidence on a derived shot, without editing source artifacts."""
from __future__ import annotations

import re

from little_crew.agent.shot_direction import normalize_holdings
from little_crew.runtime.shot_handoff import HOOD_DOWN, HOOD_UP, POCKETS, state_facts

_GROUND = r"(?:立|靠|倒|摆|放|搁|落|躺)?在(?:她|他|其)?(?:脚边|地面|地上|桌面|桌上|椅上|长椅上)"
_PICK = r"(?:拿起|提起|拾起|捡起|拎起|抓起|抱起|握住|抓住)"


def grounded_prop(name: str, state: str) -> str:
    match = re.search(re.escape(name) + _GROUND, state)
    return match.group() if match else ""


def _picked_up_later(direction: dict, item: dict) -> bool:
    if not grounded_prop(item["prop"], direction.get("startState", "")):
        return False
    prop = re.escape(item["prop"])
    if item not in normalize_holdings(direction.get("endHoldings")):
        return False
    for beat in direction.get("beats") or ():
        if not isinstance(beat, dict) or type(beat.get("startSec")) not in (int, float) or beat["startSec"] <= 0:
            continue
        action = str(beat.get("action") or "")
        if re.search(r"未|不|没|试图|准备|想要|差点|放弃", action):
            continue
        if re.search(_PICK + r"(?:了|那只|那把|这只)?" + prop, action):
            return True
    return False


def _opening_text(shot: dict) -> str:
    return "，".join([str((shot.get("direction") or {}).get("startState") or ""), *state_facts(shot)]).strip("，")


def opening_sensitive(shot: dict) -> bool:
    """Scope the prompt revision to shots where an earlier cache could mask a conflict."""
    state = str((shot.get("direction") or {}).get("startState") or "")
    has_holdings = (shot.get("direction") or {}).get("startHoldings")
    return bool(len(shot.get("characters") or []) == 1
                and ((has_holdings and POCKETS.search(state)) or HOOD_DOWN.search(state) or HOOD_UP.search(state)))


def prepare_opening(node: dict, shot: dict) -> tuple[dict, list[str]]:
    """Only resolve unambiguous solo shots. Explicit edits always require human resolution."""
    direction = shot.get("direction") or {}
    state = _opening_text(shot)
    cast = shot.get("characters") or []
    if (not state or not isinstance(cast, (list, tuple)) or len(cast) != 1
            or node.get("freeCreation") or node.get("adoptReference")):
        return shot, []
    name = cast[0]
    label = shot.get("shotId") or "当前镜头"
    notes = []
    if POCKETS.search(state):
        edits = normalize_holdings((node.get("continuityEdits") or {}).get(shot.get("shotId")))
        manual = {item["propId"] for item in edits}
        holdings = normalize_holdings(direction.get("startHoldings"))
        keep = []
        for item in holdings:
            if item["character"] != name:
                keep.append(item)
            elif item["propId"] not in manual and _picked_up_later(direction, item):
                notes.append(f"{name}在镜中才拿起「{item['prop']}」，本次已移除开场持物，保留结束持物。")
            else:
                raise ValueError(f"{label} 的开场双手空闲或插兜，却要求{name}手持「{item['prop']}」。"
                                 "请核对镜头表的首帧状态和开场持物，或修改手动持物设置。")
        if notes:
            shot = {**shot, "direction": {**direction, "startHoldings": keep}}
    return shot, notes


def hood_rule(shot: dict, fields: dict) -> str:
    cast = shot.get("characters") or []
    if not isinstance(cast, (list, tuple)) or len(cast) != 1:
        return ""
    state = _opening_text(shot)
    explicit = "，".join(str(fields.get(key, "")) for key in ("服装", "状态"))
    down, up = HOOD_DOWN.search(state), HOOD_UP.search(state)
    if down and (up or HOOD_UP.search(explicit)) or up and HOOD_DOWN.search(explicit):
        label = shot.get("shotId") or "当前镜头"
        raise ValueError(f"{label} 的开场同时写了戴帽和摘帽，请核对{cast[0]}的镜头表与场次造型。")
    if down:
        return f"{cast[0]}开场放下帽兜，露出头发。定妆图只沿用身份和服装款式，戴帽状态以本镜为准。"
    if up:
        return f"{cast[0]}开场戴着帽子。定妆图只沿用身份和服装款式，戴帽状态以本镜为准。"
    return ""


def costume_fragment(sheet: dict, shot: dict) -> str:
    """Remove only conflicting wear-state phrases from the matched character's reference."""
    text = sheet.get("promptFragment") or ""
    cast = shot.get("characters") or []
    if len(cast) != 1 or cast[0] not in (sheet.get("name"), *(sheet.get("aliases") or ())):
        return text
    state = _opening_text(shot)
    conflict = HOOD_UP if HOOD_DOWN.search(state) else HOOD_DOWN if HOOD_UP.search(state) else None
    if not conflict or not conflict.search(text):
        return text
    text = conflict.sub("", text)
    text = re.sub(r"[、，,；;]+(?=[、，,；;。)）]|$)", "", text)
    return re.sub(r"（\s*）|\(\s*\)", "", text).strip("，、,；; ")
