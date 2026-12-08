"""Text-domain workflow runners (screenplay, planning, direction, art, lighting, storyboard)."""

from __future__ import annotations

import re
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

if TYPE_CHECKING:
    from little_crew.runtime.node_workflow_roles import RoleRun


def _screenwriter(run: RoleRun) -> Any:
    from little_crew.runtime import node_workflow_roles as _facade

    draft = run.payload.get("script.draft")
    source = run.payload.get("source.novel") or (_facade.script_source(draft) if draft else run.params.get("text", ""))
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
                     "script.draft", introduce_flaw=False)
    # The rule writer keeps script lines in scene text. Populate the same dialogue
    # field that the model writer produces, for the downstream dialogue editor.
    if not run.params.get("model"):
        from little_crew.runtime.voice_track import parse_dialogue

        scenes = tuple({**row, "dialogue": [
            {"character": line["character"], "line": line["text"]}
            for line in parse_dialogue(row.get("text", ""))
        ]} for row in result.scenes)
        result = replace(result, scenes=scenes)
    return result


def _script_planner(run: RoleRun) -> dict:
    checks = {key: run.run(key, key, actor=role) for role, key in REVIEW_CAPABILITIES.items()}
    run.payload.update(checks)
    return run.run("script.planning", "script.planning", variant="report", use_model=False)


def _director(run: RoleRun) -> dict:
    if run.params.get("model"):
        return run.run("episode.direct", "episode.plan", llm_options={"total_shots": run.params.get("shotBudget", 20)})
    rows = run.payload["script.final"].scenes
    budget = run.params.get("shotBudget", 20)
    per_scene = max(2, min(4, budget // max(1, len(rows))))
    return normalize_plan({"scenes": [{"sceneId": row["id"], "shotBudget": per_scene, "focus": row.get("heading", "")}
                                      for row in rows]}, total_shots=budget)


def _line_producer(run: RoleRun) -> dict:
    if run.params.get("model"):
        return run.run("production.schedule", "production.schedule")
    return normalize_schedule({"note": "按单镜耗时估算，费用以实际账单为准"},
                              shots=[shot.as_dict() for shot in run.payload["shot.list"].shots])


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
    rows = run.payload["scene.library"].get("scenes", [])
    scenes = []
    for row in rows:
        space = str(row.get("space", ""))
        night = any(word in space for word in ("夜", "暗", "月"))
        scenes.append({"sceneId": row.get("sceneId") or row.get("scene_id") or row.get("id"),
                       "timeOfDay": "夜间" if night else "日间", "keyLight": "冷色侧光" if night else "柔和自然光",
                       "colorTemp": "4300K" if night else "5600K", "contrast": "高" if night else "中"})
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


def _storyboard(run: RoleRun) -> Any:
    """分镜师（2026-11-24 合并白模预演师）：按节点产物分派。"""
    from little_crew.runtime import node_workflow_roles as _facade
    from little_crew.runtime.workflow_engines.image import _render_first_frame
    from little_crew.runtime.workflow_engines.previs import _previs

    if run.output == "previs.layouts":
        return _previs(run)
    sheets = _shot_characters(run)
    if sheets:
        run.payload["scene.subjects"] = [sheet["name"] for sheet in sheets]
    llm_options = {
        "plan": run.payload.get("episode.plan"), "lighting": run.payload.get("lighting.plan"),
        "art": run.payload.get("art.bible"), "visual": run.node.get("visualBible"),
        "strict_schema": bool(run.node.get("engine")),
    }
    if capacity := run.node.get("storyboardCapacity"):
        llm_options["max_shots"] = capacity
        llm_options["pace"] = run.node.get("storyboardPace", "")
    if run.output != "shot.image":
        if run.params.get("model"):
            listing = _fill_scene_cast(run.run("shot.list", run.output, llm_options=llm_options), run)
        else:
            shots = run.run("shot.list", "shot.list")
            listing = _facade._apply_local_shot_context(shots, run, sheets)
        return _stable_shot_ids(listing) if capacity and isinstance(listing, ShotList) else listing
    # Old saved canvases could use a storyboard node to produce a frame directly from a script.
    shots = run.payload.get("shot.list") or run.run("shot.list", "shot.list", llm_options=llm_options)
    shots = _fill_scene_cast(shots, run)
    return _render_first_frame(run, shots, sheets)
