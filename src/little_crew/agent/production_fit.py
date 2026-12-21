"""Offline production estimates. Planning hints never grant permission to run media jobs."""
from __future__ import annotations

import math
import re

# Same density used by the video beat checker. This is not a measured TTS speed.
SPEECH_RATE = 5
PROSE_RATE = 4
_CONTACT = re.compile(r"搂|拥抱|抱住|靠在|贴着|牵手|牵着|挽住|搭肩|扶起|背起|握住|推开对方")
_FIGHT = re.compile(r"格挡|出拳|挥拳|击中|踢向|对打|交锋|过招|交手|拔剑|挥剑|闪避|打斗")
_OBSTACLE = re.compile(r"长椅|座椅|椅背|沙发|车内|桌边|门框|狭窄")


def units(text):
    return len(re.findall(r"[\u3400-\u9fff]|[A-Za-z0-9]+|[^\W\d_a-zA-Z]", str(text or "")))


def script_size(scenes):
    """Count spoken text once, even if the writer also placed it in the scene prose."""
    body = dialogue = 0
    seconds = 0.
    rows = []
    for i, scene in enumerate(scenes, 1):
        text = str(scene.get("text") or "")
        spoken = 0
        for line in scene.get("dialogue") or ():
            if isinstance(line, dict) and (words := str(line.get("line") or "").strip()):
                spoken += units(words)
                text = text.replace(words, "", 1)
        action = units(text)
        # Action and speech can overlap. Reserve at least one short establishing beat.
        span = max(2., spoken / SPEECH_RATE, action / PROSE_RATE)
        rows.append(dict(scene=i, seconds=round(span, 1), words=action + spoken,
                         spoken=spoken, action=action))
        seconds += span
        dialogue += spoken
        body += action + spoken
    return dict(words=body, spoken=dialogue, dialogueSec=round(dialogue / SPEECH_RATE, 1),
                estimatedSec=round(seconds, 1), scenes=rows)


def scene_pacing(scenes, seconds, shots, fixed=None):
    """Allocate once per episode. Missing or infeasible targets never become hard quotas."""
    from little_crew.governance.plan_alloc import DEFAULT_SINGLE_MIN, MAX_SHOTS_PER_SCENE

    if not scenes or not (seconds or shots):
        return {}
    ids = [str(s.get("scene_id") or s.get("id") or s.get("sceneId") or "") for s in scenes]
    if not all(ids) or len(set(ids)) != len(ids):
        return {}
    sizes = script_size(scenes)["scenes"]
    weights = [s["seconds"] for s in sizes]
    counts = [fixed.get(key) if fixed else 2 for key in ids]
    if fixed and not all(counts):
        return {}
    if not fixed and shots and len(ids) * 2 <= shots <= len(ids) * MAX_SHOTS_PER_SCENE:
        for _ in range(shots - sum(counts)):
            i = max((j for j, n in enumerate(counts) if n < MAX_SHOTS_PER_SCENE),
                    key=lambda j: weights[j] / (counts[j] + .5))
            counts[i] += 1
    elif not fixed:
        counts = [None] * len(ids)
    rows = {key: {"shotBudget": count} if count else {} for key, count in zip(ids, counts)}
    if not seconds:
        return rows
    # The producer's scene range is 8–45s. Respect dialogue first, even for fixed shots.
    spans = [max(8, math.ceil(s["spoken"] / SPEECH_RATE), int((n or 0) * DEFAULT_SINGLE_MIN))
             for s, n in zip(sizes, counts)]
    if sum(spans) <= seconds <= 45 * len(ids) and max(spans) <= 45:
        for _ in range(seconds - sum(spans)):
            i = max((j for j, n in enumerate(spans) if n < 45), key=lambda j: weights[j] / (spans[j] + .5))
            spans[i] += 1
        for key, span in zip(ids, spans):
            rows[key]["sceneSeconds"] = span
    return rows


def writing_brief(seconds, shots, scenes, previous=None, *, word_limit=None):
    target = word_limit or (seconds or 0) * PROSE_RATE
    parts = [f"成片目标 {seconds} 秒。" if seconds else ""]
    if word_limit:
        parts.append(f"正文含对白最多 {word_limit} 字，不计标点与场头。")
    elif seconds:
        parts.append(f"正文含对白建议约 {target} 字，场头与结构化字段不计。")
    if target:
        parts.append("每场围绕一件事，先给原句和反应留时间，保留原作的起因、转折、伏笔和结尾。")
    else:
        parts.append("按原文顺序保留各段事件、对白、伏笔与人物反应。内心变化用动作或声音表达，不写成剧情摘要。")
    if shots:
        parts.append(f"全片约 {shots} 镜。")
    if not scenes and (seconds or shots):
        # A scene normally needs at least two shots, even when an insert is shorter.
        capacity = max(1, min(8, seconds // 8 if seconds else 8, shots // 2 if shots else 8))
        parts.append(f"建议不超过 {capacity} 场，不凑场次。")
    if previous and target:
        size = script_size(previous)
        if size["words"] > target:
            if size["spoken"] > target:
                parts.append(f"上稿对白已有 {size['spoken']} 字，超出篇幅。保留必留原句，不用删结尾来凑字数。")
            else:
                longest = max(size["scenes"], key=lambda s: s["action"])
                parts.append(f"上稿约 {size['words']} 字，保留对白后动作叙述可用 {target-size['spoken']} 字，"
                             f"优先精简第 {longest['scene']} 场（叙述约 {longest['action']} 字）。")
            if size["spoken"] < target and 1 < len(previous) <= 8 and (not scenes or scenes == len(previous)):
                # Reserve the actual lines first. Reduce the largest prose blocks
                # before squeezing a short reaction or the ending out of the script.
                remaining = target - size["spoken"]
                weights = [row["action"] for row in size["scenes"]]
                low, high = 0, max(weights)
                while low < high:
                    cap = (low + high + 1) // 2
                    if sum(min(cap, n) for n in weights) <= remaining:
                        low = cap
                    else:
                        high = cap - 1
                quotas = [min(low, n) for n in weights]
                for i in sorted(range(len(weights)), key=weights.__getitem__, reverse=True):
                    if sum(quotas) >= remaining:
                        break
                    if quotas[i] < weights[i]:
                        quotas[i] += 1
                parts.append("沿用原场次时，各场非对白叙述建议依次约 " + "、".join(map(str, quotas)) + " 字。")
    return "".join(parts)


def staging_choice(scene):
    """Use the author's direction first. Leave ambiguous scenes to storyboard."""
    from little_crew.agent.scene_intent import QUIET, scene_mode

    mode = scene_mode(scene)
    staging = scene.get("staging")
    if staging not in ("performance", "action"):
        if mode == "action" or (not mode and _FIGHT.search(str(scene.get("text") or ""))):
            staging = "action"
        elif mode in QUIET or (not mode and _CONTACT.search(str(scene.get("text") or ""))):
            staging = "performance"
        else:
            return {}
    return {"staging": staging}


def scene_strategy(scene):
    """One concrete alternative before the artist chooses the individual takes."""
    text = str(scene.get("text") or "")
    if _FIGHT.search(text):
        return "先让双方距离和落脚可读，单镜只排一次攻守与受力反应，复杂交会可借位。"
    if _CONTACT.search(text):
        if _OBSTACLE.search(text):
            return "接触处有遮挡风险，斜侧留出手臂路径，或用反应镜承接落手，不强求全程露出。"
        return "先交代彼此站位与空手，再安排接触和回应。"
    return ""


def shot_load(shot):
    """Shared blocking and pacing signals, independent of the selected model."""
    direction = shot.get("direction") or {}
    beats = direction.get("beats") or []
    text = " ".join([str(shot.get("description") or ""), str(direction.get("startState") or ""),
                     *(str(b.get("action") or "") for b in beats)])
    paths = [b["bodyPath"] for b in beats if isinstance(b.get("bodyPath"), (list, tuple)) and len(b["bodyPath"]) == 5]
    fight = (direction.get("actionIntent") in ("contact", "bind", "evade")
             or any(p[1] == "exchange" for p in paths) or bool(_FIGHT.search(text)))
    contact = (any(p[1] in ("embrace", "lean", "join") for p in paths)
               or any(b.get("interaction") for b in beats) or bool(_CONTACT.search(text)))
    tight = any(p[4] == "tight" or p[3] == "seat" for p in paths) or bool(_OBSTACLE.search(text))
    pressure = sum(units(b.get("line")) for b in beats)
    return fight, contact, tight, pressure


def assess_shot(shot, *, modes=(), anchored=False, referenced=False, locked=False):
    """Choose a recommendation from the actual shot, never switch inputs or add shots."""
    direction = shot.get("direction") or {}
    beats = direction.get("beats") or []
    seconds = float(shot.get("durationSec") or 0)
    fight, contact, tight, pressure = shot_load(shot)
    if seconds and pressure > seconds * SPEECH_RATE:
        return dict(kind="speech", advice=f"对白约需 {math.ceil(pressure / SPEECH_RATE)} 秒，本镜 {seconds:g} 秒。可让声音延续到反应镜。")
    if referenced:
        return dict(kind="reference", advice="沿用参考动作，核对交会和落脚时刻。" if fight else "沿用视频参考的动作节奏。")
    if anchored or locked or shot.get("manualMotion"):
        return dict(kind="preserve", advice="沿用已定构图，核对接触点的空间。" if fight or contact else "保留当前构图与运镜。")
    if fight:
        if "video.r2v" in modes:
            return dict(kind="motion", advice="可接动作参考对齐攻守，保留落脚和受力反应。")
        if "video.i2v" in modes:
            return dict(kind="frame", advice="可用双方起势图锁定距离，保留交手后的重心转移。")
        return dict(kind="stage", advice="用斜侧双人景交代攻守，交会处可借位，保留受力反应。")
    if contact and tight:
        return dict(kind="stage", advice="接触处空间有限，斜侧留出手臂路径，或用反应特写承接落手。")
    if seconds and sum(bool(b.get("action")) for b in beats) > seconds * 1.5:
        return dict(kind="simplify", advice="先保留主体动作和结果，把次要动作移至邻镜。")
    if "video.i2v" in modes and (direction.get("continuesPrevious") or len(shot.get("characters") or ()) > 1):
        return dict(kind="frame", advice="可用首帧锁定人物站位和外观。")
    return dict(kind="direct", advice="按现有节拍拍摄。")
