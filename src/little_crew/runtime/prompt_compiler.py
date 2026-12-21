"""Compile storyboard constraints without calling a model or mutating the plan."""
from __future__ import annotations

import hashlib
import re
from dataclasses import replace

from little_crew.agent import body_blocking, directing
from little_crew.agent.shot_staging import opening_cue, recovery_window
from little_crew.agent.shot_direction import DIALOGUE_RULES, SOUND_RULES, first_frame_prompt, motion_segment, normalize_direction
from little_crew.ir.motion import VideoTask
from little_crew.ir.shot_lexicon import angle_prompt, shot_size_prompt
from little_crew.ir.visual_language import visual_bible_text
from little_crew.runtime.generation_intent import ShotIntent, original_brief
from little_crew.runtime.series_continuity import look_prompt
from little_crew.runtime.shot_execution import direct

VERSION = "shot-prompt/v4"
VIDEO_VERSION = "video-prompt/v8+" + directing.REVISION
COMPACT_VERSION = "shot-prompt/compact-v2"
SHARED = "跨集固定约束（仅外观、场地与持续动作，事件时序以本镜开场为准）："
_TIMES = {"清晨": "清晨|晨曦|朝阳|日出", "白天": "白天|正午|午后", "黄昏": "傍晚|黄昏|夕阳|日落|晚霞",
          "夜晚": "夜晚|深夜|夜间|夜幕"}
_CLOSE = {"medium_close", "close", "extreme_close"}
CREATIVE_PREFIX = "创意补充（遵守前面的全部约束）："


def resolve_brief(node: dict, brief: str) -> tuple[str, list[str]]:
    """Only resolve known, generated series notes. A scene time never rewrites a user edit."""
    time = (node.get("sceneBinding") or {}).get("time")
    if not brief.startswith(SHARED):
        return brief, []
    # A series summary may begin with a generated wardrobe list repeated in its prose.
    body = brief[len(SHARED):]
    head, _, tail = body.partition("。")
    if not tail:
        head, _, tail = body.partition("，")
    tokens = head.split("、")
    if len(tokens) > 1 and all(t and t in re.split("[、，,；;。]", tail) for t in tokens):
        brief = SHARED + tail
    if time not in _TIMES:
        return brief, []
    other = "|".join(v for k, v in _TIMES.items() if k != time)
    kept, dropped = [], []
    for item in re.split("[，,；;。]", brief[len(SHARED):]):
        # Restrict to complete time/light phrases or a temporal prefix on a location.
        match = re.fullmatch(rf"({other})(?:余光|余晖|低光|时分|时)?(?:的(.+))?", item)
        if match:
            dropped.append(match[1])
            item = match[2] or ""
        if item:
            kept.append(item)
    if not dropped:
        return brief, []
    return (SHARED + "，".join(kept) if kept else ""), [
        f"本镜绑定{time}，已移除跨集摘要中的{'、'.join(dict.fromkeys(dropped))}，保留地点和人物。"]


def _profile(model: str, video: bool) -> str:
    name = str(model or "").lower()
    if video:
        return "Seedance" if "seedance" in name else "MiniMax H3" if "h3" in name else "通用视频"
    if "gpt-image" in name:
        return "GPT Image"
    return "ComfyUI" if re.search(r"(?:^|[:/_-])comfy(?:ui)?(?:$|[:/_-])", name) else "通用图片"


def stamp(meta: dict, text: str) -> dict:
    return {**meta, "sha256": hashlib.sha256(text.encode()).hexdigest()}


def _assemble(profile, layers, decisions):
    seen, lines, sections = set(), [], []
    for title, values in layers:
        parts = []
        for value in values:
            if value and (line := value.strip()) and line not in seen:
                parts.append(line)
                seen.add(line)
        if parts:
            sections.append(title)
            lines.extend(parts)
    text = "\n".join(lines)
    meta = dict(version=VERSION, profile=profile, sections=sections, decisions=list(decisions))
    return text, stamp(meta, text)


def compact_composition(decision: dict, size, opening: str) -> str:
    """Render only the structured facts. Never trim user prose to fit a length target."""
    parts = []
    if light := decision.get("light"):
        where = "画外" if light.get("offscreen") else ""
        parts.append(where + light["source"] + ("已亮" if light["state"] == "on" else "尚未点亮"))
    if gaze := decision.get("eyeline"):
        side = {"left": "左侧", "right": "右侧"}.get(gaze.get("side"), "")
        where = {"in": "画内", "out": "画外"}.get(gaze.get("visibility"), "")
        target = gaze["target"]
        axis = where + side
        if gaze.get("axis") == "down":
            parts.append(gaze["character"] + "低头看" + target)
        else:
            if axis and not target.startswith(where + side[:1]) and not (side and side in target and where in target):
                target = axis + "的" + target
            parts.append(gaze["character"] + "看向" + target)
    if facing := decision.get("propFacing"):
        from little_crew.runtime.frame_space import facing_caption
        parts.append(facing_caption(facing).rstrip("。"))
    for row in decision.get("placements", []):
        place = row.get("landmark", "") + row["relation"]
        if not (row["subject"] in opening and place in opening):
            parts.append(row["subject"] + "在" + place)
    layout = decision.get("layout") or {}
    if layers := layout.get("layers"):
        parts.append("从门外向内，近到远为" + "、".join(layers))
        if layout.get("gatePattern") == "regular/v1":
            parts.append("门杆等距连续，自然遮挡")
        elif layout.get("kind") == "gate":
            parts.append("脸部无遮挡")
    elif layout.get("kind") == "overlap":
        if not all(layout[k] in opening for k in ("occluder", "subject", "part")):
            parts.append(f"{layout['occluder']}遮住{layout['subject']}的{layout['part']}")
    elif layout.get("cue"):
        parts.append(layout["cue"].rstrip("。"))
    if decision.get("viewpoint") == "pov":
        parts.append("观察者不入镜")
    elif size == "medium_full":
        parts.append("取至膝下")
    return "，".join(parts) + "。" if parts else ""


def _effective_brief(brief, original, effective):
    """Drop only a superseded standalone synopsis. The contact and beat supply its replacement."""
    old = original.shot.get("description")
    if old and old != effective.shot.get("description"):
        return "\n".join(line for line in brief.split("\n") if line != old)
    return brief


def still(intent: ShotIntent, node: dict, context: list[str], brief: str, decisions: list[str], *,
          previs=False) -> tuple[str, dict]:
    """Context contains only the connected assets, layout and static blocking, never later beats."""
    shot, params = intent.shot, node.get("params") or {}
    profile = _profile(f"{node.get('executionModel') or ''}:{params.get('imageService') or ''}", False)
    direction = shot.get("direction") or {}
    size = shot.get("shotSize")
    decision = shot.get("frameDecision") or {}
    edits = [node.get("sourceText"), params.get("prompt")]
    effective, plan = direct(intent, still=True, manual=any(edits))
    brief = _effective_brief(brief, intent, effective)
    if context and context[0] == shot.get("description") and effective.shot.get("description") != context[0]:
        context = context[1:]
    notes = list(decisions)
    if decision.get("gazeNote"):
        notes.append(decision["gazeNote"])
    edit = (params.get("prompt") or "").strip()
    if original_brief(edit) != edit:
        notes.append("已加入本镜返工要求，复核不引用上一轮意见。")
    from little_crew.agent.shot_direction import FIRST_FRAME_RULES
    from little_crew.runtime.frame_facts import select
    dynamic = first_frame_prompt("", direction).replace(FIRST_FRAME_RULES, "只画本镜开场单帧。").splitlines()
    if state := shot.get("continuityState"):
        notes.extend(state["warnings"])
    if shot.get("openingState") and not direction.get("startState"):
        dynamic.append("上集收场资料，仅同场续接时继承，以本镜开场为准：" + shot["openingState"])
    compact = node.get("framePromptMode") == "compact"
    if not compact and shot.get("firstInstant"):
        dynamic.append("区分反光和光源，保持地标相对位置。")
    framing = []
    if compact:
        if summary := compact_composition(decision, None if previs else size, direction.get("startState") or ""):
            framing.append(summary)
    elif composition := decision.get("composition"):
        framing.append("开场构图：" + composition.replace("完整保留膝部。", "完整保留膝部轮廓。"))
    if not previs:
        if (not any(edits) and not decision.get("placements") and not decision.get("viewpoint")
                and not decision.get("naturalOverlap") and (blocking := opening_cue(shot))):
            framing.append("开场调度：" + blocking)
        if size and decision.get("viewpoint") == "pov":
            if not compact:
                framing.append("按主观视野取景，景别约束观察目标，不要求观察者本人入镜。")
            if (shot.get("frameDecision") or {}).get("eyeline", {}).get("visibility") == "in":
                framing.append("观察目标景别：" + shot_size_prompt(size, language="zh"))
        elif subject := decision.get("closeSubject"):
            framing.append(f"特写，以「{subject}」为主体，保留开场动作所在局部。")
        elif size == "medium_full" and (compact or decision.get("naturalOverlap")
                                        or (decision.get("layout") or {}).get("gatePattern") == "regular/v1"):
            framing.append("中全景")
        elif size:
            framing.append(shot_size_prompt(size, language="zh"))
        if angle := decision.get("viewpoint") or shot.get("cameraAngle"):
            framing.append(angle_prompt(angle, language="zh", direction=direction))
        if lens := shot.get("lensMm"):
            framing.append(f"焦距 {int(lens)}mm")
    if not compact and size in _CLOSE and decision.get("viewpoint") != "pov":
        framing.append("保持指定裁切，不为画外细节拉远。")
    elif (not compact and size == "medium_full" and not previs and decision.get("viewpoint") != "pov"
          and not decision.get("naturalOverlap") and (decision.get("layout") or {}).get("kind") != "gate"):
        framing.append("下沿在膝盖稍下，完整保留膝部。")
    if not compact and direction.get("startHoldings"):
        framing.append("可见的持物按开场归属与左右手定位，勿互换或复制。")
    bible = node.get("visualBible") or {}
    style = visual_bible_text(*(params.get(k) or shot.get(k) or bible.get(k, "")
                                for k in ("stylePreset", "lighting", "colorPreset")))
    assets = [x for x in context if x and x != size]
    if len(shot.get("characters") or []) == 1:
        name = shot["characters"][0]
        if any(x.startswith(name + "：") for x in assets):
            assets = [x for x in assets if x != name]
    if location := (node.get("sceneBinding") or {}).get("location"):
        if any(x.startswith(location + " · v") for x in shot.get("continuityFacts", [])):
            assets = [x for x in assets if x != location]
    dynamic, facts, brief, assets = select(shot, edits, dynamic, shot.get("continuityFacts") or [],
                                            brief, assets, SHARED, notes)
    if shot.get("continuityState"):
        from little_crew.runtime.frame_state import compact as compact_facts
        facts = compact_facts(dynamic, facts, notes)
    if facts:
        dynamic.append(look_prompt(facts, compact=True))
    # Only the opening belongs in the still. The accent, ending and cut reason
    # remain production metadata, never additional prompt text.
    written = "\n".join([*dynamic, *framing, brief, *filter(None, edits)])
    if (expression := plan.get("expression")) and expression not in written and not node.get("sourceText"):
        dynamic.append("开场神态：" + expression)
    if (lamp := plan.get("openingLight")) and lamp not in written and not decision.get("light"):
        dynamic.append("开场光源：" + lamp)
    refs = [f"图片 {i}：{name}。" for i, name in enumerate(intent.bindings, 1)
            if not any(x.startswith(f"图片 {i} ") for x in assets)]
    guide = []
    if profile == "GPT Image" and intent.bindings:
        guide.append("按编号取材，单幅不拼贴。")
    sections = [
        ("本镜要求", edits),
        ("开场状态", dynamic),
        ("镜头与空间", framing),
        ("连续性与参考图", [brief, *assets, *refs]),
        ("美术风格", [style, node.get("projectStyle")]),
        ("输出方式", guide),
    ]
    if profile == "ComfyUI":
        # Put the subject and framing before lengthy reference notes for local text encoders.
        sections.insert(1, ("主体", ["、".join(shot.get("characters") or []), style,
                                      framing[0] if framing else ""]))
    text, meta = _assemble(profile, sections, notes)
    if shot.get("continuityState"):
        meta["continuityVersion"] = shot["continuityState"]["version"]
    if compact:
        meta["version"] = COMPACT_VERSION
    return text, dict(meta, bindings=list(intent.bindings), executionPlans=[plan])


def _check_transfer(text, task, *, audio):
    """Verify the compiled clock, not a parallel estimate. Fail before paid submission on dialogue loss."""
    # Preserve multiline dialogue. Authored notes before the timed sequence may
    # themselves contain timecodes, so read the generated cues in reverse order.
    checked = []
    cursor = len(text)
    for segment in reversed(task["segments"]):
        count = spoken = 0
        for b in reversed(segment["taskBeats"]):
            if not (b.get("action") or b.get("line") or (audio and b.get("sound"))):
                continue
            clock = f"{b['startSec']:g}–{b['endSec']:g} 秒："
            start = text.rfind("\n" + clock, 0, cursor)
            if start < 0:
                raise ValueError(f"{clock}节拍未按顺序写入视频提示词。")
            actual, cursor = text[start:cursor], start
            if b.get("action") and b["action"].rstrip("。，") not in actual:
                raise ValueError(f"{clock}动作未完整写入视频提示词。")
            if audio and b.get("sound") and "声音：" + b["sound"] not in actual:
                raise ValueError(f"{clock}音效未完整写入视频提示词。")
            if b.get("line"):
                spoken += 1
                if f"{b['speaker']}：「{b['line']}」" not in actual:
                    raise ValueError(f"{clock}说话人或对白发生变化，请核对分镜。")
            count += 1
        checked.append(dict(shotId=segment["shot"]["shotId"], beats=count, dialogue=spoken))
    return checked[::-1]


def _resolve_segment(intent: ShotIntent, offset=0):
    """Resolve camera conflicts on each shot before grouping requests."""
    intent, plan = direct(intent, offset=offset)
    direction = normalize_direction(intent.shot.get("direction"),
                                    intent.shot.get("durationSec", intent.seconds), intent.shot.get("characters") or ())
    cue = intent.motion(offset=offset)
    effective = {**intent.shot, "direction": direction}
    if cue:
        effective["cameraMovement"] = cue["move"]
    segment = motion_segment(effective, intent.seconds, direction=direction)
    route = directing.resolve(effective, cue, anchored=intent.first_frame, referenced=intent.has_video,
                              issues=intent.warnings(offset=offset))
    if route["suppressSpecial"]:
        intent = replace(intent, shot={**intent.shot, "special": ""})
    return segment, intent, effective, cue, route, plan


def _compile_segment(resolved, part, brief, model, duration, audio, *, paired=False, shared_style=False):
    _, intent, effective, cue, route, plan = resolved
    beats = part["taskBeats"]
    ref = intent.motion_reference or {}
    recovery = recovery_window(effective, beats, synced_performance=(
        intent.has_video and ref.get("mode") == "performance" and "targetSec" in ref))
    body = intent.video(brief, duration=duration, audio=audio, beats=beats, cue=cue, recovery=recovery,
                        interval=(part["startSec"], part["endSec"]) if paired else None,
                        lean=_profile(model, True) == "Seedance", shared_style=shared_style)
    blocking = body_blocking.plan(effective, part, anchored=intent.first_frame,
                                  referenced=intent.has_video, model=model)
    for key, label in (("openingLight", "开场光源"), ("endLight", "镜末光源")):
        lamp = plan.get(key)
        if lamp and lamp not in body and not effective.get("manualMotion") and not (key == "openingLight" and intent.first_frame):
            body += f"\n{label}：{lamp}"
    return body, blocking, recovery, [h for h in route["hints"] if h not in body]


def video(intent: ShotIntent, original: str, model: str, *, duration: float, audio: bool):
    profile = _profile(model, True)
    resolved = _resolve_segment(intent)
    original = _effective_brief(original, intent, resolved[1])
    segment, intent, _, cue, route, plan = resolved
    task = VideoTask((segment,), duration).as_dict()
    guide = []
    if profile == "Seedance" and cue.get("move") != "fast_cut" and intent.shot.get("special") not in ("fast_cut", "jump_cut", "match_cut"):
        guide.append("按时间段连续拍摄，动作与机位同步。" if intent.first_frame
                     else "按时间段推进单一连续镜头。")
    body, blocking, recovery, hints = _compile_segment(
        resolved, task["segments"][0], original, model, duration, audio)
    text, meta = _assemble(profile, [("视频取材", guide), ("动作路径", [blocking.get("cue")]), ("镜头与节拍", [body]),
                                     ("表演落点", hints)], route["decisions"])
    if blocking:
        meta["blocking"] = [blocking]
    if intent.has_video or intent.shot.get("manualMotion"):
        meta["skipStagingReview"] = True
    if recovery:
        meta["recovery"] = recovery
    return text, dict(meta, version=VIDEO_VERSION, motion=cue, task=task, executionPlans=[plan],
                      transfer=_check_transfer(text, task, audio=audio),
                      directing={"version": route["version"], "skills": route["skills"]})


def paired_video(first: ShotIntent, second: ShotIntent, briefs, model, *, duration, audio):
    """Two storyboard entries share a single request clock, with one intended cut."""
    resolved = (_resolve_segment(first), _resolve_segment(second, round(first.seconds, 3)))
    briefs = tuple(_effective_brief(text, source, item[1])
                   for text, source, item in zip(briefs, (first, second), resolved))
    segments = tuple(r[0] for r in resolved)
    task = VideoTask(segments, duration, allow_multi=True, allow_scene_cut=True).as_dict()
    cut = task["segments"][0]["endSec"]
    switch = "换场" if first.shot["sceneId"] != second.shot["sceneId"] else "切换机位"
    transition = {"fade": "淡出转入", "dissolve": "叠化", "wipe": "划变", "match_cut": "匹配切换",
                  "jump_cut": "跳切"}.get(first.shot.get("transition"), "直接切换")
    lines = [f"一条视频，两个镜头，按全片秒数计时。仅在 {cut:g} 秒{transition}到第二镜（{switch}）。"
             "两镜保持人物身份、服饰与道具一致，按各镜指令表演和运镜。"]
    if audio:
        if any(beat.get("line") for part in task["segments"] for beat in part["taskBeats"]):
            lines.append(DIALOGUE_RULES)
        lines.append(SOUND_RULES)
        if lead := resolved[1][-1].get("soundLeadSec"):
            lines.append(f"第二镜首拍的环境声从 {cut - lead:g} 秒渐入，画面仍在 {cut:g} 秒切换。")
    # Project style is prepended to both briefs. Keep the two local descriptions intact.
    while True:
        shared, _, opening = briefs[0].partition("\n")
        other, _, following = briefs[1].partition("\n")
        if not opening or not following or not shared or shared != other:
            break
        lines.append(shared)
        briefs = (opening, following)
    shared_style = first.shot.get("stylePreset")
    common = bool(shared_style and shared_style == second.shot.get("stylePreset"))
    if common:
        from little_crew.ir.visual_language import style_fragment
        lines.append("画风：" + style_fragment(shared_style))
    blocks, decisions, routes = [], [], []
    for i, (item, part, brief) in enumerate(zip(resolved, task["segments"], briefs), 1):
        start, end = part["startSec"], part["endSec"]
        lines.append(f"【第{i}镜 {start:g}–{end:g} 秒】")
        _, intent, _, cue, route, plan = item
        body, block, recovery, hints = _compile_segment(item, part, brief, model, intent.seconds, audio,
                                                        paired=True, shared_style=common)
        decisions.extend(f"第{i}镜 · {s}" for s in route["decisions"])
        routes.append(dict(shotId=part["shot"]["shotId"], motion=cue, skills=route["skills"], recovery=recovery))
        if block:
            blocks.append(block)
            if block["cue"]:
                lines.append(block["cue"])
        lines.extend([body, *hints])
    if task["tailHoldSec"]:
        lines.append(f"{task['segments'][-1]['endSec']:g}–{duration:g} 秒保持收势，不再切镜。")
    text = "\n".join(lines)
    return text, stamp(dict(version=VIDEO_VERSION, task=task, profile=_profile(model, True),
                            transfer=_check_transfer(text, task, audio=audio),
                            sections=["第一镜", "第二镜"], decisions=decisions, motion={}, blocking=blocks,
                            executionPlans=[item[-1] for item in resolved], segmentDirections=routes), text)


def finish_video(base: str, proposed: str, meta: dict) -> tuple[str, dict]:
    """Only arbitrate the optimizer's optional suffix. Never edit the user's own wording."""
    prefix = base + "\n" + CREATIVE_PREFIX
    if not proposed.startswith(prefix):
        if proposed == base:
            return base, stamp(meta, base)
        return base, stamp({**meta, "creativeApplied": False, "decisions": [
            *meta["decisions"], "创意补充改写了分镜正文，已保留原节拍与对白。"]}, base)
    extra = proposed[len(prefix):]
    segments = meta["task"]["segments"]
    # Deliberately narrow. Ambiguous phrases go to normal review, not a new blocking gate.
    incompatible = {
        "static": ("镜头推进", "镜头拉远", "环绕拍摄", "手持晃动", "镜头震动"),
        "push_in": ("镜头拉远", "镜头后拉", "镜头固定"),
        "pull_out": ("镜头推进", "镜头推近", "镜头固定"),
        "long_take": ("切换机位", "快速切镜"),
    }
    conflicts = []
    for segment in segments:
        shot = segment["shot"]
        event = shot["actionIntent"]
        conflicts.extend(incompatible.get(shot["cameraMovement"], ()))
        if event in ("evade", "stop"):
            conflicts.extend(("双方相撞", "双袖相碰", "受击后退", "撞击火花"))
        if event in ("contact", "bind"):
            conflicts.extend(("双方没有接触", "两人没有接触", "两袖未碰"))
        if event == "bind":
            conflicts.extend(("瞬间弹开", "立即分开", "双双弹开"))
        if (shot.get("stage") or {}).get("duel"):
            conflicts.extend(effect for effect in ("冲击波", "能量光环", "爆闪", "撞击火花", "震屏")
                             if effect not in base)
        for b in segment["taskBeats"]:
            if b.get("line") and (f"「{b['line']}」" in extra or f"“{b['line']}”" in extra
                                  or (len(b["line"]) >= 3 and b["line"] in extra)):
                return base, stamp({**meta, "creativeApplied": False, "decisions": [
                    *meta["decisions"], "创意补充重复了分镜对白，已保留原对白和时间段。"]}, base)
    for phrase in conflicts:
        if re.search(r"(?<!避免)(?<!禁止)(?<!不要)(?<!取消)(?<!无)(?<!不)" + re.escape(phrase), extra):
            note = f"创意补充中的「{phrase}」与本镜调度冲突，已保留原镜头要求。"
            return base, stamp({**meta, "creativeApplied": False, "decisions": [*meta["decisions"], note]}, base)
    return proposed, stamp({**meta, "creativeApplied": True}, proposed)


def finish_creative(base: str, proposed: str, meta: dict, shot: dict) -> tuple[str, dict]:
    """Decline conflicting optional additions as a unit. Never strip clauses from authored text."""
    prefix = base + "\n" + CREATIVE_PREFIX
    if not proposed.startswith(prefix):
        return proposed, stamp(meta, proposed)
    extra = proposed[len(prefix):]
    notes = list(meta["decisions"])
    if re.search(r"(?<!不要)(?<!禁止)(?<!避免)(?:随后|接着|下一秒|镜末)", extra):
        notes.append("创意补充包含后续动作，首帧只保留开场。")
    elif ((shot.get("frameDecision") or {}).get("viewpoint") in ("over_shoulder", "pov")
          and re.search(r"(?<!不要)(?<!避免)(?<!不)(?:侧前方取景|正面取景|正对镜头|看向镜头|展示正脸)", extra)):
        notes.append("创意补充与指定观察机位冲突，已保留分镜机位。")
    elif shot.get("shotSize") in _CLOSE and re.search(r"(?:切到|改为|采用)(?:全景|远景)|拉远至全身", extra):
        notes.append("创意补充会改变指定近景，已保留分镜景别。")
    else:
        return proposed, stamp({**meta, "creativeApplied": True}, proposed)
    return base, stamp({**meta, "creativeApplied": False, "decisions": notes}, base)
