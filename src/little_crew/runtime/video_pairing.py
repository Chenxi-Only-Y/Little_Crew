"""Select at most two consecutive storyboard shots per text-to-video request."""
from collections.abc import Callable
from math import isfinite

from little_crew.agent.shot_staging import stage_for
from little_crew.runtime.shot_handoff import boundary_notes, continuous_boundary

Duration = Callable[[float], int]

SEPARATE = {
    "scene": "切换场景", "break": "跳时或转场", "solo": "分镜要求独立生成",
    "axis": "重建轴线", "conflict": "切点状态冲突", "cast": "出镜人物无关联",
}
JOIN = {"artist": "分镜师建议", "motion": "动作衔接", "reaction": "反应镜头",
        "detail": "局部细节", "group": "同组分镜", "same": "同场连续"}


def pair_boundary(previous: dict, shot: dict) -> str:
    """Classify the cut into this shot, never infer a time jump from prose."""
    before, after = previous.get("direction") or {}, shot.get("direction") or {}
    if previous.get("sceneId") != shot.get("sceneId"):
        return "scene"
    if (not continuous_boundary(shot, previous) or previous.get("transition", "cut") not in ("cut", "match_cut")
            or previous.get("special") == "jump_cut"):
        return "break"
    if after.get("pairWithPrevious") is False or any(
            "long_take" in (s.get("special"), s.get("cameraMovement")) or s.get("locked")
            or (s.get("direction") or {}).get("locked") for s in (previous, shot)):
        return "solo"
    if stage_for(shot).axis == "reset":
        return "axis"
    if boundary_notes(previous, {**shot, "direction": {**after, "continuesPrevious": True}}):
        return "conflict"
    if after.get("pairWithPrevious") is True:
        return "artist"
    sizes = (previous.get("shotSize"), shot.get("shotSize"))
    if "insert" in sizes:
        return "detail"
    if "reaction" in sizes or stage_for(shot).axis == "reverse":
        return "reaction"
    left, right = set(previous.get("characters") or []), set(shot.get("characters") or [])
    if left and right and left.isdisjoint(right) and not previous.get("cutOnAction"):
        return "cast"
    if previous.get("cutOnAction") or previous.get("transition") == "match_cut":
        return "motion"
    group = (before.get("sceneView") or {}).get("shotGroup")
    if group and group == (after.get("sceneView") or {}).get("shotGroup"):
        return "group"
    return "same"


def pair_saving(a: float, b: float, lo: float, hi: float, submit: Duration) -> int:
    if (not all(type(t) in (float, int) and isfinite(t) and t > 0 for t in (a, b))
            or min(a, b) >= max(lo, submit(0)) or a + b > hi + 1e-6):
        return 0
    together = submit(max(lo, round(a + b, 3)))
    if together > hi or together + 1e-6 < a + b:
        return 0
    return max(0, submit(max(lo, a)) + submit(max(lo, b)) - together)


def solo_reason(layout: list[dict], i: int, lo: float, hi: float, submit: Duration) -> str:
    """Explain only the extra seconds on short shots left out of a pair."""
    seconds = layout[i].get("durationSec", 0)
    if not 0 < seconds < max(lo, submit(0)):
        return ""
    reasons = []
    for j in (i - 1, i + 1):
        if not 0 <= j < len(layout):
            continue
        cut = layout[max(i, j)].get("pairBefore")
        if layout[i]["sceneId"] != layout[j]["sceneId"]:
            cut = "scene"
        duration = layout[j].get("durationSec", 0)
        if cut in SEPARATE:
            reasons.append(SEPARATE[cut])
        elif not duration:
            reasons.append("缺相邻镜长")
        elif submit(max(lo, round(seconds + duration, 3))) > hi:
            reasons.append("合并超时长上限")
        elif not pair_saving(seconds, duration, lo, hi, submit):
            reasons.append("合并不节省时长")
        else:
            reasons.append("邻镜已合并")
    return "、".join(dict.fromkeys(reasons)) or "没有相邻镜头"


def short_pairs(layout: list[dict], lo: float, hi: float, submit: Duration) -> dict[int, int]:
    """One-based first shot -> saved submission seconds. Missing lengths remain solo."""
    n = len(layout)
    # Best suffix score. For equal savings keep full-length shots independent,
    # prefer authored links and motivated cuts, then minimize joint reroll time.
    best = [(0, 0, 0, 0, 0)] * (n + 1)
    take = [0] * n
    for i in range(n - 2, -1, -1):
        best[i] = best[i + 1]
        left, right = layout[i], layout[i + 1]
        cut = right.get("pairBefore", "same")
        if not left.get("sceneId") or left["sceneId"] != right.get("sceneId") or cut not in JOIN:
            continue
        a, b = left.get("durationSec", 0), right.get("durationSec", 0)
        saving = pair_saving(a, b, lo, hi, submit)
        if not saving:
            continue
        saved, independent, artist, motivated, exposure = best[i + 2]
        score = (saved + saving, independent - (max(a, b) >= max(lo, submit(0))),
                 artist + (cut == "artist"), motivated + (cut != "same"),
                 exposure - submit(max(lo, round(a + b, 3))))
        if score > best[i]:
            best[i], take[i] = score, saving
    result = {}
    i = 0
    while i < n:
        if take[i]:
            result[i + 1] = take[i]
            i += 2
        else:
            i += 1
    return result
