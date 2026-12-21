"""Small, derived production facts for handoffs and optional two-role consultations."""
from __future__ import annotations

from little_crew.agent.production_fit import PROSE_RATE, assess_shot, scene_pacing, script_size

# Each responsibility is only sent to the participating role during a consultation.
RESPONSIBILITY = {
    "producer": "核对目标时长、场数、镜数能否同时成立，优先保留关键场。",
    "screenwriter": "优先删重复叙述，保留原句、转折与结尾，指出具体可压缩的场次。",
    "script_planner": "分清必须保留的剧情与可省略的描写，检查对白能否说完。",
    "production_designer": "区分跨镜固定造型与当前场次的光色变化。",
    "scene_designer": "先核对地点版本与空间结构，昼夜天气单独调整。",
    "character_designer": "核对同一人物固定身份与当前服饰、发型的变化依据。",
    "prop_designer": "核对道具归属、用手与开合状态，避免交接时复位。",
    "storyboard_artist": "核对站位、支点、遮挡、表演及对白余量，优先借位和反应镜。",
    "previs": "按现有白模检查机位、视线、空间与遮挡，不臆测未渲染内容。",
    "first_frame_designer": "保留动作起势与运动空间，避免把动作结果提前到首帧。",
    "gaffer": "核对时段、主光方向和人物进出光区时的连续性。",
    "camera_operator": "在已启用的取材能力内核对景别、动作路径与收势。",
    "post_production": "核对合镜切点与对白落点，避免额外配音叠加原声。",
    "cover_designer": "核对主角和剧情焦点，避免把遮挡或过渡动作当封面。",
    "continuity_supervisor": "比对相邻镜头的持物手、支点、运动方向和场景版本。",
    "compliance_officer": "只报告材料覆盖和待核项，不推断缺失授权。",
    "review_board": "区分实测证据与分镜意图，看不清的地方留待复核。",
    "dialogue_editor": "按实际台词和时长检查断句、停顿和配音余量。",
    "composer": "按片长、对白和情绪落点安排音乐进出，给原声留空间。",
    "technical_reviewer": "核对音画时长、取样覆盖和缺失媒体，区分待核与退回。",
    "film_editor": "优先使用已有素材，保留关键动作、原声与反应镜。",
}


def _design_context(product, scenes):
    from little_crew.runtime.series_continuity import character_states, scene_binding

    if product == "character.sheet":
        rows = [{"id": str(i), "characters": row.get("characters") or (), "text": str(row.get("text") or "")}
                for i, row in enumerate(scenes, 1)]
        states = character_states(rows)
        changes = [i for i, state in states.items() if state != states.get(str(int(i) - 1), {})]
        return ("第" + "、".join(changes[:8]) + "场有人物状态变化，基础定妆保留身份，换装和临时状态只用于相应场次。"
                if changes else "")
    groups = {}
    for i, scene in enumerate(scenes, 1):
        binding = scene_binding(str(scene.get("heading") or ""), str(scene.get("text") or ""))
        if binding:
            groups.setdefault(binding["id"], []).append(i)
    repeated = ["第" + "、".join(map(str, group[:8])) + "场" for group in groups.values() if len(group) > 1]
    if not repeated:
        return ""
    strategy = {"art.bible": "保留材质和辨识物，用光色表达时段。",
                "scene.library": "共用门窗、通道和固定物位置，逐场记录可移动物。",
                "lighting.plan": "保持光源位置，按时段和天气设计明暗与色温。"}
    return "同一地点的场次分组为" + "，".join(repeated[:4]) + "。" + strategy[product]


def planning_context(node, payload):
    from little_crew.runtime.story_bible import production_brief
    return "\n".join(filter(None, (_planning_context(node, payload), production_brief(node))))


def _planning_context(node, payload):
    """Give existing planning calls numeric context without copying untrusted scene prose."""
    product = node.get("output")
    script = payload.get("script.final") or payload.get("script.draft")
    scenes = script.get("scenes") if isinstance(script, dict) else getattr(script, "scenes", None)
    if not scenes or node.get("freeCreation"):
        return ""
    if product in ("art.bible", "scene.library", "lighting.plan", "character.sheet"):
        return _design_context(product, scenes)
    if product not in ("episode.plan", "script.planning"):
        return ""
    seconds, shots = node.get("productionSeconds"), node.get("productionShotTarget")
    if product == "episode.plan":
        shots = node.get("params", {}).get("shotBudget") or shots
    if not (seconds or shots):
        return ""
    size = script_size(scenes)
    goals = ([f"{seconds} 秒"] if seconds else []) + ([f"{shots} 镜"] if shots else [])
    if product == "episode.plan":
        plan = scene_pacing(scenes, seconds, shots)
        parts = []
        for i, row in enumerate(plan.values(), 1):
            hints = ([f"{row['sceneSeconds']}秒"] if row.get("sceneSeconds") else []) + (
                [f"{row['shotBudget']}镜"] if row.get("shotBudget") else [])
            if hints:
                parts.append(f"第{i}场" + "、".join(hints))
        action = "按对白与动作建议分配 " + "，".join(parts) if parts else "场级目标有冲突，先保证对白与场次覆盖。"
    else:
        longest = max(size["scenes"], key=lambda s: s["action"])
        action = (f"第{longest['scene']}场叙述最多，指出可省的重复动作，保留对白与结尾。"
                  if seconds and size["estimatedSec"] > seconds and longest["action"] else "检查转折和对白有没有遗漏。")
    return (f"本集目标 {'、'.join(goals)}。上稿 {len(scenes)} 场，估时 {size['estimatedSec']:g} 秒，"
            f"其中对白约需 {size['dialogueSec']:g} 秒。" + action)


def _rows(data, key):
    rows = data.get(key)
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, (list, tuple)) else []


def _seconds(duration, target, *, estimate=False):
    if not isinstance(duration, (int, float)) or duration <= 0:
        return ""
    label = "估时" if estimate else "时长"
    suffix = f" / 目标 {target} 秒" if target else ""
    return f"{label} {duration:g} 秒{suffix}"


def report(product, value, goal):
    """Read facts from the actual output. Never change its verdict or modify the work."""
    data = value if isinstance(value, dict) else {}
    target = goal.get("productionSeconds")
    shots = goal.get("productionShotTarget")
    facts, advice, pacing = [], [], []
    scenes = _rows(data, "scenes")
    if product in ("script.draft", "script.final") and scenes:
        size = script_size(scenes)
        facts.extend([f"{len(scenes)} 场 · 约 {size['words']} 字", _seconds(size["estimatedSec"], target, estimate=True)])
        if size["spoken"]:
            facts.append(f"对白约需 {size['dialogueSec']:g} 秒")
        if target and size["dialogueSec"] > target:
            advice.append("仅对白就超出目标时长，请核对必留台词或调整片长。")
        elif target and (size["words"] > PROSE_RATE * target or size["estimatedSec"] > target):
            longest = max(size["scenes"], key=lambda s: s["action"])
            if longest["action"]:
                advice.append(f"建议优先精简第 {longest['scene']} 场（叙述约 {longest['action']} 字），保留对白和结尾。")
        pacing.extend(advice)
    elif product == "shot.list":
        rows = _rows(data, "shots")
        if rows:
            total = sum(r.get("durationSec") or 0 for r in rows)
            facts.extend([f"{len(rows)} 镜", _seconds(total, target)])
            if target and abs(total - target) > .5:
                advice.append(f"比目标{'长' if total > target else '短'} {abs(total-target):g} 秒，核对各镜停顿。")
            if shots and shots != len(rows):
                advice.append(f"分镜目标为 {shots} 镜，请核对镜数。")
            pacing.extend(advice)
            for i, row in enumerate(rows, 1):
                choice = assess_shot(row)
                if choice["kind"] in ("stage", "speech", "simplify"):
                    advice.append(f"第 {i} 镜 · {choice['advice']}")
                    if choice["kind"] == "speech":
                        pacing.append(advice[-1])
    elif product == "production.schedule" and data.get("shots"):
        facts.append(f"排期 {data['shots']} 镜 · 风险镜头 {len(_rows(data, 'riskShots'))} 个")
    elif product == "episode.plan" and data.get("totalShotBudget"):
        actual = data["totalShotBudget"]
        facts.append(f"{len(scenes)} 场 · 计划 {actual} 镜")
        if shots and actual != shots:
            advice.append(f"目标 {shots} 镜，请核对各场配额。")
    elif product in ("scene.library", "lighting.plan", "art.bible") and scenes:
        facts.append(f"覆盖 {len(scenes)} 场")
        if goal.get("productionSceneTarget") and len(scenes) != goal["productionSceneTarget"]:
            advice.append("与计划场数不同，请核对是否有跨场复用或漏场。")
    elif product == "character.sheet" and data.get("sheets"):
        facts.append(f"{len(data['sheets'])} 份角色设定")
    elif product == "previs.layouts" and isinstance(value, list):
        facts.append(f"{len(value)} 个机位布局")
    elif product == "shot.voice":
        spans = _rows(data, "lineRanges")
        duration = max((r.get("end") or 0 for r in spans), default=data.get("seconds"))
        if spans:
            facts.append(f"{len(spans)} 句")
        facts.append(_seconds(duration, target))
        if duration and target and duration > target:
            advice.append("配音已超过片长，请检查停顿或调整台词安排。")
    elif product in ("shot.music", "episode.master"):
        facts.append(_seconds(data.get("seconds"), target))
    elif product == "shot.video":
        facts.append(_seconds(data.get("seconds"), None))
        for result in _rows(data, "generationDetails"):
            advice.extend(note for note in result.get("warnings") or [] if isinstance(note, str))
    elif product in ("shot.image", "scene.image", "character.anchor_set", "prop.image", "cover.image"):
        if count := data.get("candidateCount"):
            facts.append(f"{count} 张候选")
        for r in _rows(data, "generationDetails"):
            if refs := r.get("references"):
                facts.append(f"{len(refs)} 份参考")
    elif product in ("review.precompose", "review.verdict"):
        if "visualSampleCount" in data:
            facts.append(f"视觉抽检 {data['visualSampleCount']} 组")
    elif product == "continuity.report" and "pairs" in data:
        facts.append(f"对照 {len(_rows(data, 'pairs'))} 组相邻镜头")
    elif product == "compliance.report":
        facts.append(_seconds(data.get("reviewedSeconds"), None))
    elif product == "script.planning" and "issues" in data:
        facts.append(f"{len(_rows(data, 'issues'))} 条审读意见")
    elif product == "post.plan" and data.get("audioStrategy"):
        facts.append("保留视频原声" if data["audioStrategy"] == "native" else "独立配音")
    return dict(facts=[f for f in facts if f][:4], advice=list(dict.fromkeys(pacing + advice))[:4],
                pacing=bool(pacing))
