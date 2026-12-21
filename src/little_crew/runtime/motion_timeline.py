"""Separate the storyboard clock from locally measured cues and attributed observations."""
from __future__ import annotations

from little_crew.runtime import video_inspection as audit


def plan_for(compilation, *, sync=None, shot=None):
    """Small replayable subset, safe to keep with the original task receipt."""
    data = compilation or {}
    parts = data.get("task", {}).get("segments", [])
    recoveries = {row["shotId"]: row["recovery"] for row in data.get("segmentDirections", []) if row.get("recovery")}
    entries = []
    for part in parts:
        item = part["shot"]
        entries.append(dict(shotId=item["shotId"], startSec=part["startSec"], endSec=part["endSec"],
                            characters=item.get("characters", []), shotSize=item.get("shotSize", ""),
                            actionIntent=item.get("actionIntent", "")))
        if item["shotId"] in recoveries:
            entries[-1]["recovery"] = recoveries[item["shotId"]]
    if not shot and parts:
        shot = parts[0]["shot"]
    events = [dict(e, shotId=b["shotId"]) for b in data.get("blocking", []) for e in b["events"]]
    direction = (shot or {}).get("direction") or {}
    hands = {h["character"]: h["hand"] for h in direction.get("startHoldings") or []
             if isinstance(h, dict) and h.get("character") and h.get("hand")}
    supports = {e["actor"]: e["support"] for e in events
                if e.get("support") and e["startSec"] == 0}
    cast = (shot or {}).get("characters") or []
    if direction.get("startHoldings") == []:
        hands = {actor: "empty" for actor in cast}
    opening = dict(characters=cast, hand=hands, support=supports,
                   fromShotId=((shot or {}).get("handoff") or {}).get("fromShotId"),
                   continuesPrevious=direction.get("continuesPrevious") is True)
    return dict(segments=entries, events=events, syncSec=sync, opening=opening)


def _windows(plan):
    for event in plan["events"]:
        if event["kind"] not in ("exchange", "screen"):
            yield event["kind"], event["startSec"], event["endSec"]


def _plan_meta(clip, plan):
    parts = [dict(shot=p, startSec=p["startSec"], endSec=p["endSec"],
                  taskBeats=[b for b in (clip.get("soundPlan") or {}).get("lines", [])
                             if p["startSec"] <= b["startSec"] < p["endSec"]])
             for p in plan["segments"]]
    return dict(task=dict(segments=parts), blocking=[dict(events=plan["events"])])


def inspect(root, ffmpeg, clip, positions, *, visual=False):
    plan = clip.get("motionPlan") or plan_for(None)
    signals = audit.measure(root, ffmpeg, clip, list(_windows(plan)))
    if not signals:
        return clip, positions
    cuts = signals["cuts"]
    seconds, fps = clip["seconds"], clip["fps"]
    if plan["segments"] and plan.get("syncSec") is None:
        positions = audit.targets(_plan_meta(clip, plan), seconds, fps, positions, cuts, signals.get("motionPeaks", ()))
    signals.update(positions=list(positions), visualEnabled=visual)
    planned = clip.get("plannedCutSec")
    if cut := audit.trusted_cut(cuts, planned, seconds):
        signals["alignedCutSec"] = cut
    return {**clip, "motionAudit": signals}, positions


def refresh(root, ffmpeg, clip):
    """Read-only hydration for restored versions. No network or implicit model review."""
    signals = clip.get("motionAudit") or {}
    if not root or not ffmpeg or signals.get("version") == audit.VERSION:
        return clip
    plan = clip.get("motionPlan") or {}
    if not plan:
        # Older media may have the request preview but no compact motion receipt.
        details = clip.get("generationDetails") or []
        detail = next((d for d in details if isinstance(d, dict) and (d.get("compilation") or {}).get("task")), {})
        if detail:
            try:
                plan = plan_for(detail["compilation"], sync=(detail.get("motionReference") or {}).get("targetSec"))
            except (KeyError, TypeError, AttributeError):
                plan = {}
            if plan:
                clip = dict(clip, motionPlan=plan)
    fallback = plan.get("positions") or (0., .25, .5, .75, .9)
    result, _ = inspect(root, ffmpeg, clip, fallback, visual=bool(clip.get("visualReview")))
    if result is not clip and not result.get("visualReview"):
        result["motionAudit"]["notes"].append("该版本仅补做本机检查，未补发视觉请求。")
    return result


def boundaries(clip):
    cuts = (clip.get("motionAudit") or {}).get("cuts", [])
    return [*cuts, *([clip["plannedCutSec"]] if clip.get("plannedCutSec") else [])]


def map_time(clip, time):
    """Map planned timings for editing advice. Never trim the file or stretch recorded speech."""
    observed = (clip.get("motionAudit") or {}).get("alignedCutSec")
    cut, end = clip.get("plannedCutSec"), clip["seconds"]
    if not (cut and observed and 0 < cut < end and 0 < observed < end):
        return time
    mapped = time * observed / cut if time <= cut else observed + (time-cut)*(end-observed)/(end-cut)
    return round(mapped, 3)


def handoff(clip):
    signals = clip.get("motionAudit") or {}
    review = clip.get("visualReview") or {}
    plan = clip.get("motionPlan") or {}
    result = {k: signals[k] for k in ("candidateSec", "offsetFrames", "alignedCutSec", "motionPeaks") if signals.get(k) is not None}
    if plan.get("segments") and clip.get("seconds"):
        result["clock"] = "aligned" if result.get("alignedCutSec") else "planned"
        result["segments"] = [dict(shotId=p["shotId"], startSec=map_time(clip, p["startSec"]),
                                   endSec=map_time(clip, p["endSec"])) for p in plan["segments"]]
    if review.get("observedEnd") and review.get("verdict") == "pass":
        result["observedEnd"] = review["observedEnd"]
    return result


def previous_observation(prev, cur):
    """Use the last segment of a pair, and never jump over an omitted shot."""
    scene = (prev.get("sceneIds") or [prev.get("sceneId")])[-1]
    ids = prev.get("shotIds") or [prev.get("shotId")]
    opening = (cur.get("motionPlan") or {}).get("opening") or {}
    if (not scene or scene != cur.get("sceneId") or not opening.get("continuesPrevious")
            or prev.get("transition", "cut") not in ("cut", "match_cut")
            or not ids[-1] or ids[-1] == cur.get("shotId")
            or opening.get("fromShotId") and opening["fromShotId"] != ids[-1]):
        return {}
    if prev.get("shotNumber") and cur.get("shotNumber") and cur["shotNumber"] != prev["shotNumber"] + len(ids):
        return {}
    closing = handoff(prev).get("observedEnd") or {}
    known = {name: state for name, state in closing.items() if name in opening.get("characters", [])}
    return dict(fromShotId=ids[-1], actors=known) if known else {}


def continuity(clips):
    """Carry only visible observations between adjacent shots. Advisory, never rewrite a board."""
    notes = []
    for prev, cur in zip(clips, clips[1:]):
        prior = previous_observation(prev, cur)
        opening = (cur.get("motionPlan") or {}).get("opening") or {}
        for actor, fact in prior.get("actors", {}).items():
            for attr, label in (("support", "支点"), ("hand", "持物手")):
                expected = opening.get(attr, {}).get(actor)
                if expected and fact.get(attr) and expected != fact[attr]:
                    notes.append(f"{prior['fromShotId']} → {cur.get('shotId')} · {actor}{label}与上镜末帧观察不同，请核对动作衔接。")
    return notes
