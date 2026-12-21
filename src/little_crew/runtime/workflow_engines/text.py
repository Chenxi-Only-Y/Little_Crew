"""Text-domain workflow runners (screenplay, planning, direction, art, lighting, storyboard)."""

from __future__ import annotations

import re
from little_crew.agent.production_limits import MAX_SCENE_TARGET
from dataclasses import replace
from hashlib import sha256
from typing import TYPE_CHECKING, Any

from little_crew.agent.messages import ShotList
from little_crew.agent.roles.gaffer import normalize_lighting
from little_crew.agent.roles.producer_plan import normalize_plan
from little_crew.agent.roles.producer_schedule import normalize_schedule
from little_crew.agent.roles.production_designer import normalize_art
from little_crew.agent.roles.script_planner import REVIEW_CAPABILITIES, merge_feedback
from little_crew.agent.shot_direction import prop_refs_in_description
from little_crew.runtime.story_fidelity import check_story, inherit_props

if TYPE_CHECKING:
    from little_crew.runtime.node_workflow_roles import RoleRun


def _scene_count(instruction: str) -> int | None:
    # Only explicit count requests. Scene numbers, shot counts and story dialogue aren't targets.
    matches = re.findall(
        r"(?:压缩[到成至为]?|合并[到成至为]|缩[到成至为]|改[成为]|控制在|只(?:要|写|保留)|写成|共写|分成|场次目标为|^)"
        r"\s*([一二两三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九]|\d{1,3})\s*场(?:戏|景)?(?=$|[，。；,\s！!])", instruction.strip())
    if not matches:
        return None
    raw = matches[-1].replace("两", "二")
    digits = "〇一二三四五六七八九"
    if "十" in raw:
        tens, units = raw.split("十")
        count = 10 * digits.index(tens or "一") + digits.index(units or "〇")
    else:
        count = int(raw) if raw.isdecimal() else digits.index(raw)
    if not 1 <= count <= MAX_SCENE_TARGET:
        raise ValueError(f"编剧每次支持 1 至 {MAX_SCENE_TARGET} 场，请调整场次数。")
    return count


def check_action(brief, text, cast_size):
    """Stop explicit contradictory gestures before charging for a frame. Ambiguity stays with review."""
    if cast_size != 1 or not brief or not re.search(r"双手(?:始终|全程|一直)(?:自然)?(?:垂下|垂在|下垂)", brief):
        return
    for clause in re.split(r"[。；，,！\n]", text):
        if re.search(r"不要|不得|没有|禁止|避免|并未|不能|不曾|切勿|不再|别再|不可", clause):
            continue
        if re.search(r"(?:抬|举|扬)起(?:了)?(?:左|右|双)?手|(?:左|右|双)手(?:高举|举起|抬起|挥动)|挥手(?:告别|示意|回应)", clause):
            raise ValueError("动作与简报冲突：双手须始终自然垂下，出现抬手或挥手。请先修改对应动作。")


def check_opening(arc, opening, theme):
    """Only flag explicit reversals of the same subject at a continuous cut."""
    previous = arc.get("previous", "")
    if not previous or re.search(r"闪回|回忆|倒叙|重播|再次|重新|次日|翌日|另一天|熄灭|关灯|关门", theme + previous):
        return
    first = re.split(r"[。！？\n]", opening, maxsplit=3)[:3]
    if re.search(r"闪回|回忆|另一|另[艘盏]|别的|熄灭|次日|翌日", opening[:300]):
        return
    # Only explicit transitions with a repeated subject, never infer a reset from darkness alone.
    transitions = (
        (r"亮起|点亮|亮着|亮了", r"没有灯|无灯|还没亮|尚未亮|仍未亮", "已亮灯"),
        (r"已经打开|打开了|已开启", r"依然紧闭|尚未打开|还没打开|仍然关闭", "已打开"),
        (r"已关上|已经关闭|关上了", r"仍然敞开|尚未关闭|还没关上", "已关闭"),
    )
    for before in re.split(r"[，。；,]", previous):
        if re.search("不|没|未|等候|等待|将要", before):
            continue
        for event, reversal, state in transitions:
            match = re.search(event, before)
            if not match:
                continue
            subject = re.sub(r"(?:已经|已)$", "", before[:match.start()]).strip()
            if not subject:
                subject = re.split(r"[，。；,]", before[match.end():])[0].strip()
            if len(subject) < 2:
                continue
            for part in first:
                if not re.search(reversal, part):
                    continue
                if subject in part or (subject.startswith(("远处", "近处", "眼前")) and subject[2:] in part and len(subject) >= 4):
                    raise ValueError(f"跨集状态冲突：上集{subject}{state}，本集开场却恢复到此前状态。请核对开场或说明时间变化。")


def _screenwriter(run: RoleRun) -> Any:
    from little_crew.runtime import node_workflow_roles as _facade

    draft = run.payload.get("script.draft")
    brief = run.node.get("sourceText", "").strip()
    original = _facade.script_source(draft) if draft else run.params.get("text", "")
    source = run.payload.get("source.novel") or original
    if original and brief and source == brief and run.node.get("inputMode") != "manual":
        source = original
    llm_options = {}
    if run.params.get("model"):
        # A local instruction on a linked node is a revision request, never the whole story.
        instruction = brief if original and run.node.get("inputMode") != "manual" else ""
        prompt = run.params.get("prompt", "")
        override = _scene_count(instruction)
        count = override or _scene_count(prompt) or run.node.get("sceneTarget")
        if count is not None and (type(count) is not int or not 1 <= count <= MAX_SCENE_TARGET):
            raise ValueError(f"剧本场次目标须为 1 至 {MAX_SCENE_TARGET} 场。")
        if override:
            prompt = re.sub(r"剧本场次目标为\s*\d+\s*场。?", "", prompt)
            run = replace(run, node={**run.node, "params": {**run.params, "prompt": prompt}})
        if instruction:
            source = "【用户本轮改编要求】\n" + instruction + "\n【原稿】\n" + source
        # A long source may need more space, but an upper bound is not a quota.
        available = min(MAX_SCENE_TARGET, max(8, (len(source) + 479) // 480))
        llm_options = {"max_scenes": count or available, "scene_target": count}
        for field, key in (("productionSeconds", "seconds"), ("productionShotTarget", "shot_target")):
            if run.node.get(field):
                llm_options[key] = run.node[field]
        # Only explicit whole-script limits in instructions, never numbers in the story.
        for request in (instruction, prompt):
            limit = re.search(r"(?:^|[\n，,。；;])\s*(?:正文|剧本|篇幅|全文)?\s*(?:(?:不超过|最多)\s*([1-9]\d{0,5})\s*字|([1-9]\d{0,5})\s*字以内)(?=$|[\s，,。；;！!])", request)
            if limit:
                llm_options["word_limit"] = int(limit[1] or limit[2])
                break
    if not source.strip():
        raise ValueError("请连接原始故事、剧本草稿，或填写原始故事")
    run.payload.update({"source.novel": source, "title": run.params.get("title", "") or "未命名"})
    planning = run.payload.get("script.planning")
    if planning is not None:
        run.payload["script.critique"] = merge_feedback(planning)
    else:
        review = _facade.as_data(run.payload.get("script.critique")) or {}
        style = _facade.as_data(run.payload.get("style.guard")) or {}
        if review or style:
            run.payload["script.critique"] = {**review, **merge_feedback(review, style)}
    result = run.run("script.revise" if run.output == "script.final" else "script.draft",
                     "script.draft", introduce_flaw=False, llm_options=llm_options)
    # The rule writer keeps script lines in scene text. Populate the same dialogue
    # field that the model writer produces, for the downstream dialogue editor.
    if not run.params.get("model"):
        from little_crew.runtime.voice_track import parse_dialogue

        scenes = tuple({**row, "dialogue": [
            {"character": line["character"], "line": line["text"]}
            for line in parse_dialogue(row.get("text", ""))
        ]} for row in result.scenes)
        from little_crew.agent.production_fit import script_size
        result = replace(result, scenes=scenes, estimated_seconds=script_size(scenes)["estimatedSec"])
    if source_brief := run.node.get("storySource"):
        for index, scene in enumerate(result.scenes, 1):
            check_story(source_brief, scene.get("text", ""), f"第 {index} 场")
    if run.output == "script.final" and run.node.get("creationBrief"):
        if result.scenes and (arc := run.node.get("episodeArc")):
            check_opening(arc, result.scenes[0].get("text", ""), run.node.get("episodeTheme", ""))
        for scene in result.scenes:
            check_action(run.node["creationBrief"], scene.get("text", ""), len(scene.get("characters") or []))
    return result


def _script_planner(run: RoleRun) -> dict:
    checks = {key: run.run(key, key, actor=role) for role, key in REVIEW_CAPABILITIES.items()}
    run.payload.update(checks)
    return run.run("script.planning", "script.planning", variant="report", use_model=False)


def _director(run: RoleRun) -> dict:
    budget = run.params.get("shotBudget") or run.node.get("productionShotTarget") or 20
    if run.params.get("model"):
        return run.run("episode.direct", "episode.plan", llm_options={"total_shots": budget})
    rows = run.payload["script.final"].scenes
    per_scene = max(2, min(4, budget // max(1, len(rows))))
    from little_crew.agent.production_fit import scene_pacing, staging_choice
    targets = scene_pacing(rows, run.node.get("productionSeconds"),
                           run.params.get("shotBudget") or run.node.get("productionShotTarget"))
    scenes = []
    for row in rows:
        allocation = targets.get(row["id"], {})
        count = per_scene
        if allocation.get("sceneSeconds") and "shotBudget" not in allocation:
            count = max(2, min(per_scene, allocation["sceneSeconds"] // 4))
        scenes.append({"sceneId": row["id"], "shotBudget": count, "focus": row.get("sceneArc") or row.get("heading", ""),
                       **staging_choice(row), **allocation})
    plan = normalize_plan({"scenes": scenes}, total_shots=budget)
    # Feasible explicit quotas take precedence over the generic density cap.
    if targets and all("shotBudget" in row for row in targets.values()):
        for scene in plan["scenes"]:
            scene["shotBudget"] = targets[scene["sceneId"]]["shotBudget"]
        plan["totalShotBudget"] = sum(scene["shotBudget"] for scene in plan["scenes"])
    return plan


def _line_producer(run: RoleRun) -> dict:
    if run.params.get("model"):
        return run.run("production.schedule", "production.schedule")
    from little_crew.agent.production_fit import assess_shot
    shots = [shot.as_dict() for shot in run.payload["shot.list"].shots]
    risks = []
    for shot in shots:
        choice = assess_shot(shot)
        if choice["kind"] in ("speech", "stage", "simplify"):
            risks.append({"shotId": shot["shotId"], "why": choice["advice"]})
    return normalize_schedule({"note": "按单镜耗时估算，费用以实际账单为准",
                               "riskShots": risks}, shots=shots)


def _producer(run: RoleRun) -> Any:
    """制片主任：一个职业两个产物，按节点选的产物分派（2026-11-23 合并）。"""
    if run.output == "production.schedule":
        return _line_producer(run)
    return _director(run)


def _production_designer(run: RoleRun) -> dict:
    if run.params.get("model"):
        return run.run("art.direction", "art.bible")
    plan = run.payload.get("episode.plan") or {}
    return normalize_art({"throughLine": run.params.get("prompt") or plan.get("tone", ""),
                          "scenes": [{"sceneId": row["id"], "space": row.get("heading") or row.get("text", ""),
                                      "era": "架空"} for row in run.payload["script.final"].scenes]})


def _gaffer(run: RoleRun) -> Any:
    if run.params.get("model"):
        if "script.final" not in run.payload:
            raise ValueError("模型灯光设计需要连入终稿剧本")
        return run.run("lighting.plan", "lighting.plan", llm_options={"plan": run.payload.get("episode.plan")})
    from little_crew.runtime.series_continuity import scene_binding
    rows = run.payload["scene.library"].get("scenes", [])
    script = run.payload.get("script.final")
    source = script.get("scenes") if isinstance(script, dict) else getattr(script, "scenes", ())
    headings = {row.get("id") or row.get("scene_id") or row.get("sceneId"): row.get("heading")
                for row in source or ()}
    scenes = []
    for row in rows:
        sid = row.get("sceneId") or row.get("scene_id") or row.get("id")
        space = str(row.get("space", ""))
        binding = scene_binding(str(headings.get(sid) or row.get("heading") or space)) or {}
        time = binding.get("time")
        night = time == "夜晚" if time else any(word in space for word in ("夜", "暗", "月"))
        soft = binding.get("weather") in ("阴天", "雨天", "大雾")
        key = ("冷色漫射侧光" if night else "漫射天光") if soft else ("冷色侧光" if night else "柔和自然光")
        scenes.append({"sceneId": sid, "timeOfDay": time or ("夜间" if night else "日间"), "keyLight": key,
                       "colorTemp": "4300K" if night else "5600K", "contrast": "低" if soft else "高" if night else "中"})
    return normalize_lighting({"scenes": scenes})


def _shot_characters(run: RoleRun) -> list[dict]:
    from little_crew.runtime import node_workflow_roles as _facade

    preferred = _facade.as_data(run.payload.get("character.sheet"))
    anchors = run.payload.get("character.anchor_set", [])
    return (preferred or {}).get("sheets", []) + [asset["sheet"] for asset in anchors if "sheet" in asset]


def _stable_shot_ids(listing: ShotList) -> ShotList:
    # 分镜实现的默认编号按位置生成。画布用场次、原画面描述和同描述的出现次序保持镜头身份。
    counts: dict[str, int] = {}
    shots = []
    for shot in listing.shots:
        key = sha256(f"{shot.scene_id}\n{shot.description}".encode("utf-8")).hexdigest()[:20]
        counts[key] = counts.get(key, 0) + 1
        shots.append(replace(shot, shot_id=f"SH-{listing.episode_id}-{key}-{counts[key]:03d}"))
    return replace(listing, shots=tuple(shots))


def _fill_scene_cast(listing: Any, run: RoleRun) -> Any:
    """模型分镜漏填 `characters` 时，用场次剧本里的 `@角色` 兜底补齐。

    2026-12-05 两集样本实测：DeepSeek 生成的 E02 镜头表第一镜 `characters` 为空，
    独立审片因此判 major（consistency 维度）并给出 `update_binding` 返工指令。
    规则分镜路径本来就给每镜填场次角色（script_rules），模型路径漏填时用同一口径
    补齐，避免首帧/审片因为缺角色绑定而卡住。只补空值，不覆盖模型显式给出的角色。
    """
    from little_crew.runtime import node_workflow_roles as _facade

    if not isinstance(listing, ShotList):
        return listing
    script = _facade.as_data(run.payload.get("script.final")) if run.payload.get("script.final") is not None else {}
    cast_by_scene: dict[str, tuple[str, ...]] = {}
    for row in (script.get("scenes") or ()) if isinstance(script, dict) else ():
        if not isinstance(row, dict):
            continue
        names = row.get("characters")
        if not isinstance(names, list) or not names:
            names = re.findall(r"@([\w\u4e00-\u9fff]{1,12})", str(row.get("text") or ""))
        cast_by_scene[str(row.get("id") or "")] = tuple(dict.fromkeys(str(name) for name in names if name))
    if not cast_by_scene:
        return listing
    shots, changed = [], False
    for shot in listing.shots:
        cast = cast_by_scene.get(str(shot.scene_id))
        if not shot.characters and cast:
            shots.append(replace(shot, characters=cast))
            changed = True
        else:
            shots.append(shot)
    return replace(listing, shots=tuple(shots)) if changed else listing


def _apply_local_shot_context(shots: Any, run: RoleRun, sheets: list[dict]) -> Any:
    from little_crew.agent.roles.storyboard_artist import _breakdown

    def by_scene(key: str) -> dict:
        return {row["sceneId"]: row for row in (run.payload.get(key) or {}).get("scenes", []) if row.get("sceneId")}

    budgets = by_scene("episode.plan")
    spaces = by_scene("scene.library")
    lights = by_scene("lighting.plan")
    art = by_scene("art.bible")
    count_by_scene: dict[str, int] = {}
    result = []
    for shot in shots.shots:
        sid = shot.scene_id
        count_by_scene[sid] = count_by_scene.get(sid, 0) + 1
        requested = (run.payload.get("workflow.shotCounts") or {}).get(sid)
        if not run.node.get("storyboardCapacity") and count_by_scene[sid] > (
            requested or max(2, budgets.get(sid, {}).get("shotBudget", 4))
        ):
            continue
        names = tuple(sheet["name"] for sheet in sheets if sheet["name"] in shot.description)
        setting = art.get(sid, {}).get("space") or spaces.get(sid, {}).get("space", "")
        if len(setting) > 32 or shot.description in setting:
            setting = ""
        light = lights.get(sid, {}).get("keyLight")
        description = " · ".join(dict.fromkeys(part for part in (shot.description, setting, light) if part))
        direction = shot.direction
        if run.node.get("storyboardCapacity"):
            known = (art.get(sid, {}).get("props") or []) + (spaces.get(sid, {}).get("props") or [])
            refs = list(direction.get("propRefs", []))
            refs.extend(prop for prop in prop_refs_in_description(known, shot.description) if prop not in refs)
            if refs:
                direction = {**direction, "propRefs": refs}
        result.append(replace(shot, characters=names or shot.characters, description=description[:280], direction=direction))
    listing = replace(shots, shots=tuple(result), total_seconds=round(sum(shot.duration_sec for shot in result), 2))
    return listing if run.output == "shot.list" else _breakdown(listing, result)


def _scene_light(listing, run):
    """A generated camera preset must not randomly relight the same set on every cut."""
    if not run.node.get("matchSceneLight") or run.payload.get("lighting.plan"):
        return listing
    if re.search(r"换光|变光|灯光切换|色温变化|转为冷|转为暖|日转夜|昼夜切换|闪回|冷青|逆光|侧光|平光|暖金|冷调|暖调",
                 run.node.get("episodeTheme", "") + run.node.get("creationBrief", "").partition("跨集约束：")[2]):
        return listing
    settings = run.node.get("visualBible") or {}
    changed = []
    for shot in listing.shots:
        # Empty fields defer to the bound scene plate. Explicit art direction takes priority.
        changed.append(replace(shot, lighting=settings.get("lighting", ""),
                               color_preset=settings.get("colorPreset", "")))
    return replace(listing, shots=tuple(changed))


def _storyboard(run: RoleRun) -> Any:
    """分镜师（2026-11-24 合并白模预演师）：按节点产物分派。"""
    from little_crew.runtime import node_workflow_roles as _facade
    from little_crew.runtime.workflow_engines.image import _render_first_frame

    if run.output == "previs.layouts":
        return _facade._previs(run)
    sheets = _shot_characters(run)
    if sheets:
        run.payload["scene.subjects"] = [sheet["name"] for sheet in sheets]
        from little_crew.agent.manuscript import attributed_speech
        script = run.payload.get("script.final")
        if script and any(sc.get("heading", "").startswith("原文段落 ") for sc in script.scenes):
            run.payload["script.final"] = run.payload["script.draft"] = replace(script, scenes=tuple(
                {**sc, "dialogue": attributed_speech(sc["text"], run.payload["scene.subjects"])}
                if sc.get("heading", "").startswith("原文段落 ") and not sc.get("dialogue") else sc
                for sc in script.scenes))
    llm_options = {
        "plan": run.payload.get("episode.plan"), "lighting": run.payload.get("lighting.plan"),
        "art": run.payload.get("art.bible"), "visual": run.node.get("visualBible"),
        "strict_schema": bool(run.node.get("engine")),
    }
    if project_style := run.node.get("projectStyle"):
        llm_options["visual"] = {**(llm_options["visual"] or {}), "projectStyle": project_style}
    if run.node.get("productionSeconds") or run.node.get("productionShotTarget"):
        llm_options.update(seconds=run.node.get("productionSeconds"), shot_target=run.node.get("productionShotTarget"))
    if capacity := run.node.get("storyboardCapacity"):
        llm_options["max_shots"] = capacity
        llm_options["pace"] = run.node.get("storyboardPace", "")
    elif run.node.get("fixedShotCounts"):
        llm_options["fixed_counts"] = run.node["fixedShotCounts"]
    if run.output != "shot.image":
        if run.params.get("model"):
            listing = _fill_scene_cast(run.run("shot.list", run.output, llm_options=llm_options), run)
        else:
            shots = run.run("shot.list", "shot.list")
            listing = _facade._apply_local_shot_context(shots, run, sheets)
        if isinstance(listing, ShotList) and listing.shots and run.node.get("episodeArc"):
            check_opening(run.node["episodeArc"], listing.shots[0].description, run.node.get("episodeTheme", ""))
            listing = _scene_light(listing, run)
        if isinstance(listing, ShotList):
            if source_brief := run.node.get("storySource"):
                for index, shot in enumerate(listing.shots, 1):
                    check_story(source_brief, "\n".join([shot.description, shot.direction.get("startState", ""),
                                                         shot.direction.get("endState", "")]), f"第 {index} 镜")
            listing = inherit_props(listing, run.node.get("previousProps"))
        return _stable_shot_ids(listing) if capacity and isinstance(listing, ShotList) else listing
    # Old saved canvases could use a storyboard node to produce a frame directly from a script.
    shots = run.payload.get("shot.list") or run.run("shot.list", "shot.list", llm_options=llm_options)
    shots = _fill_scene_cast(shots, run)
    return _render_first_frame(run, shots, sheets)
