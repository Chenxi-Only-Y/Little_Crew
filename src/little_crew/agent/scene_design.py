"""Scene-level choices shared by the two storyboard paths. No rendering instructions."""
from __future__ import annotations

from collections.abc import Mapping
from little_crew.agent.scene_intent import QUIET, adaptation, scene_mode, scene_note


# These are dramatic beats, not a shot sequence. A beat can stay in the same frame.
PROGRESSION = {
    "action": "读出动势 → 看清转折与即时反应 → 看位置或主动权变化",
    "exchange": "建立关系 → 随视线揭示所见 → 留给对方反应",
    "performance": "辨认原状 → 看触发细节 → 等反应落稳",
    "space": "建立空间 → 让变化进入画面 → 留下结果",
}
LENGTH = {
    "single": "一镜内用走位、目光或焦点完成变化，保留停顿，不切镜",
    "pair": "两镜只选一次切点，给变化前因和结果各留时间",
}


def plan_scenes(scenes, budgets, fixed):
    """Plan across a whole scene before batching. Do not derive a new quota."""
    plans = {}
    for scene in scenes:
        sid = str(scene.get("scene_id") or scene.get("id") or "")
        if not sid:
            continue
        budget = budgets.get(sid) or {}
        cast = scene.get("characters") or ()
        mode = budget.get("staging") or scene.get("staging")
        if not mode and scene_mode(scene) == "action":
            mode = "action"
        if mode == "action":
            strategy = "action"
        elif cast and (mode == "performance" or scene_mode(scene) in QUIET):
            strategy = "performance"
        elif len(cast) > 1:
            strategy = "exchange"
        elif cast or scene.get("dialogue") or mode == "performance":
            strategy = "performance"
        else:
            strategy = "space"
        row = {"strategy": strategy, **adaptation(scene)}
        for key in ("focus", "sceneArc"):
            value = budget.get(key) or scene.get(key)
            if isinstance(value, str) and value.strip():
                row[key] = value.strip()[:160]
        count = fixed.get(sid)
        if count in (1, 2):
            row["length"] = "single" if count == 1 else "pair"
        plans[sid] = row
    return plans


def scene_notes(plans):
    """Share defaults between scenes. A specific arc replaces generic beat advice."""
    groups = {}
    for sid, plan in plans.items():
        if note := scene_note(plan, include_arc=False):
            groups.setdefault(note, []).append(sid)
        arc = plan.get("sceneArc") or PROGRESSION[plan["strategy"]]
        groups.setdefault(arc, []).append(sid)
        if plan["strategy"] == "action" and plan.get("length") == "single":
            groups.setdefault("一镜内以速度变化分拍，动作连续，不切镜", []).append(sid)
        elif "length" in plan:
            groups.setdefault(LENGTH[plan["length"]], []).append(sid)
    return [f"{'、'.join(ids)}　{note}" for note, ids in groups.items()]


def group_beats(text, count):
    """Partition in source order, keeping a short final reaction in the last shot."""
    sentences, start, quote = [], 0, ""
    pairs = {"“": "”", "「": "」", '"': '"'}
    for index, char in enumerate(text):
        if quote:
            if char != quote:
                continue
            quote = ""
            if not index or text[index - 1] not in "。！？!?":
                continue
        elif char in pairs:
            quote = pairs[char]
            continue
        elif char not in "。！？!?":
            continue
        if index + 1 < len(text) and text[index + 1] in "。！？!?":
            continue
        sentences.append(text[start:index + 1])
        start = index + 1
    if text[start:].strip():
        sentences.append(text[start:])
    if len(sentences) <= count:
        return sentences
    weights = [max(1, len(s.strip())) for s in sentences]
    remaining = sum(weights)
    start = 0
    groups = []
    for slots in range(count, 1, -1):
        target = remaining / slots
        end, size = start + 1, weights[start]
        while end <= len(sentences) - slots and abs(size + weights[end] - target) < abs(size - target):
            size += weights[end]
            end += 1
        groups.append("".join(sentences[start:end]))
        remaining -= size
        start = end
    return groups + ["".join(sentences[start:])]


def local_framing(plan, *, opening, closing, action, pace, cast):
    """Motivated defaults only. Explicit camera slates and motion are applied afterwards."""
    if action in {"walk", "run"}:
        return "medium_full", "follow"
    if plan["strategy"] == "action" and len(cast) == 2:
        if opening and closing:
            return "full", "steadicam"
        if closing:
            return "medium", "push_in"
        if not opening:
            return "medium_full", "steadicam"
    if plan["strategy"] == "space" or (opening and len(cast) > 1):
        return "full", "static"
    if plan["strategy"] == "action":
        return ("full" if opening or closing else "medium_full"), "static"
    if closing and not opening and plan["strategy"] == "performance":
        return {"fast": "close", "slow": "medium"}.get(pace, "medium_close"), "static"
    if pace == "fast" and not opening:
        return "medium_close", "static"
    return ("medium_full" if pace == "slow" else "medium"), "static"


def view_notes(value, scene_cast):
    """The viewpoint can belong to someone outside this shot, never an invented actor."""
    if not isinstance(value, Mapping):
        return {}
    if isinstance(value.get("sceneView"), Mapping):
        value = value["sceneView"]
    notes = {}
    observer = value.get("observer")
    if isinstance(observer, str) and observer.strip() and observer.strip() in scene_cast:
        notes["observer"] = observer.strip()
    for key in ("reveal", "blockingChange", "keep", "shotGroup", "visualMotif"):
        if isinstance(value.get(key), str) and value[key].strip():
            notes[key] = value[key].strip()[:80]
    if value.get("compositionIntent") in ("hold", "echo", "symmetry"):
        notes["compositionIntent"] = value["compositionIntent"]
    return notes
