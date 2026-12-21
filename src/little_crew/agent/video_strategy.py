"""Storyboard routing. A recommendation never creates another paid take."""
from __future__ import annotations

from little_crew.agent.production_fit import SPEECH_RATE, shot_load
from little_crew.agent.shot_direction import timed_beats

TEXT, FRAME, MOTION = "video.t2v", "video.i2v", "video.r2v"
REASONS = {
    "fight": "攻守交会需要对齐距离和受力反应",
    "contact": "人物接触或遮挡需要锁定起势",
    "match": "接戏或多人站位需要保持一致",
    "simple": "单一动作或环境镜头可直接拍摄",
}


def requirements(shot):
    """Only persist categorical needs and feasible beat boundaries, never prompt text."""
    d = shot.get("direction") or {}
    span = shot.get("durationSec")
    if type(span) not in (float, int) or not 0 < span <= 3600:
        raise ValueError("缺少有效的分镜时长，无法逐镜选择取材。")
    beats = timed_beats(shot, span)
    fight, contact, tight, words = shot_load(shot)
    cast = shot.get("characters") or []
    if fight or (d.get("stage") or {}).get("duel"):
        need = "fight"
    elif contact or d.get("startContact") or (tight and len(cast) > 1):
        need = "contact"
    elif (len(cast) > 1 or d.get("startHoldings") or d.get("eyeline") or
          (cast and (d.get("continuesPrevious") or shot.get("handoff") or (d.get("stage") or {}).get("marks")))):
        need = "match"
    else:
        need = "simple"
    loaded = sum(bool(b.get("action")) for b in beats) > span * 1.5
    exchanges = sum(bool(b.get("impact") or b.get("exchange")) for b in beats)
    pressure = "speech" if words > span * SPEECH_RATE else "action" if loaded or exchanges > 1 else ""
    cuts = []
    if not (shot.get("locked") or d.get("locked") or shot.get("manualMotion") or
            shot.get("special") == "long_take" or shot.get("cameraMovement") == "long_take"):
        for left, right in zip(beats, beats[1:]):
            # Never split a spoken passage or cut an impact away from its reaction.
            if (left.get("line") and right.get("line") or left.get("impact") or left.get("exchange")
                    or left.get("phase") in ("prepare", "strike", "contact") or right.get("phase") == "react"):
                continue
            if 0 < left["endSec"] < span:
                cuts.append(left["endSec"])
    return dict(need=need, pressure=pressure, cuts=cuts[:32], insert=d.get("shortInsert") is True)


def validate(value, span):
    return (isinstance(value, dict) and set(value) == {"need", "pressure", "cuts", "insert"}
            and type(value["insert"]) is bool
            and isinstance(value["need"], str) and value["need"] in REASONS
            and value["pressure"] in ("", "speech", "action")
            and type(span) in (int, float) and 0 < span <= 3600
            and isinstance(value["cuts"], list) and len(value["cuts"]) <= 32
            and all(type(t) in (int, float) and 0 < t < span for t in value["cuts"]))


def choose(needs, seconds, profile, *, frames, bind_cast=False):
    modes = profile["videoModes"]
    minimum, maximum = profile["minDurationS"], profile["maxDurationS"]
    need = needs["need"]
    if bind_cast and need == "simple":
        need = "match"
    use_frame = frames and FRAME in modes and (need != "simple" or TEXT not in modes)
    if not use_frame and TEXT not in modes:
        raise ValueError("该模型需要首帧，请选中镜头首帧或更换支持文生视频的模型。")
    source = "frame" if use_frame else "text"
    reason = REASONS[need]
    if use_frame and TEXT not in modes:
        reason = "所选模型需要起始画面"
    if not use_frame and need != "simple":
        reason += "，" + ("未选首帧" if not frames else "模型不支持首帧")
    motion = need == "fight" and MOTION in modes
    if motion:
        reason += "。可添加动作参考视频"
    result = dict(method=source, need=need, reason=reason, acceptsMotion=motion)
    result.update(timing(needs, seconds, minimum, maximum))
    return result


def timing(needs, seconds, minimum, maximum):
    result = {}
    if seconds > maximum or needs["pressure"]:
        label = (f"超过模型单条 {maximum:g} 秒上限" if seconds > maximum else
                 "对白时间不足，建议延长或跨镜配音" if needs["pressure"] == "speech" else "动作过密")
        cuts = [t for t in needs["cuts"] if minimum <= t <= maximum and minimum <= seconds - t <= maximum]
        if cuts and (seconds > maximum or needs["pressure"] == "action"):
            result["splitSec"] = min(cuts, key=lambda t: abs(t - seconds / 2))
            label += f"，可在第 {result['splitSec']:g} 秒分镜"
        elif seconds > maximum:
            label += "，请调整分镜或更换模型"
        result["notice"] = label
    elif seconds < minimum:
        result["notice"] = f"模型最短 {minimum:g} 秒，请核对提交时长或改用短镜合并"
    return result


def duration_error(needs, seconds, minimum, maximum):
    from little_crew.agent.messages import MIN_INSERT_SECONDS, MIN_SHOT_SECONDS

    if seconds > maximum:
        return timing(needs, seconds, minimum, maximum)["notice"]
    if seconds < minimum and not (needs["insert"] and MIN_INSERT_SECONDS <= seconds < MIN_SHOT_SECONDS):
        return f"单镜不足模型最短 {minimum:g} 秒，请调整时长、改用短镜合并或更换模型。"
    return ""
